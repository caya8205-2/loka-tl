import io
import json
import tempfile
import unittest
from pathlib import Path

from loka.core.db import ProjectDB
from loka.core.models import (
    STATUS_AI_REVIEWED,
    STATUS_MANUAL_EDITED,
    STATUS_MTL_DONE,
    ExtractedOccurrence,
)
from loka.core.overrides import decrypt_rpgm_image, encrypt_rpgm_image
from loka.mcp_server.server import LokaMcpServer, build_mcp_client_config


class TestMcpServer(unittest.TestCase):
    def _call(self, server: LokaMcpServer, req_id: int, tool: str, args: dict | None = None) -> dict:
        resp = server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": tool, "arguments": args or {}},
            }
        )
        assert resp is not None
        self.assertFalse(resp["result"]["isError"], resp["result"]["content"][0]["text"])
        return json.loads(resp["result"]["content"][0]["text"])

    def test_stdio_lifecycle_and_agent_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir = Path(tmp) / "proj"
            proj_dir.mkdir()
            with ProjectDB(proj_dir / "project.db") as db:
                pid = db.create_or_update_project(name="Demo", game_path=tmp, engine_type="rpgm_mv")
                db.upsert_extracted(
                    pid,
                    [
                        ExtractedOccurrence("おはよう。", "Map001.json", "e1[0]", 0, "dialog", "ミカ"),
                        ExtractedOccurrence(r"\N[1]、行くよ！", "Map001.json", "e1[1]", 1, "dialog", "ミカ"),
                        ExtractedOccurrence("ありがとう。", "Map001.json", "e1[2]", 2, "dialog", "ミカ"),
                    ],
                    engine_type="rpgm_mv",
                )
                units = db.get_pending_units(pid)
                db.save_mtl_results(
                    pid,
                    [
                        {"unit_id": units[0].id, "mtl_text": "Morning.", "status": STATUS_MTL_DONE},
                        {"unit_id": units[1].id, "mtl_text": r"\N[1], go!", "status": STATUS_MTL_DONE},
                        {"unit_id": units[2].id, "mtl_text": "Thanks.", "status": STATUS_MTL_DONE},
                    ],
                )
                db.set_manual_edit(pid, units[2].id, "Thank you so much!")

            server = LokaMcpServer(proj_dir)
            try:
                # Protocol handshake via serve_stdio
                in_buf = io.StringIO(
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
                    + "\n"
                    + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
                    + "\n"
                    + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"})
                    + "\n"
                    + json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
                    + "\n"
                    + json.dumps({"jsonrpc": "2.0", "id": 4, "method": "unknown/method"})
                    + "\n"
                )
                out_buf = io.StringIO()
                server.serve_stdio(stdin=in_buf, stdout=out_buf)
                lines = [json.loads(ln) for ln in out_buf.getvalue().splitlines() if ln.strip()]
                # notifications/initialized produces no response
                self.assertEqual([ln["id"] for ln in lines], [1, 2, 3, 4])
                self.assertEqual(len(lines[2]["result"]["tools"]), 15)
                self.assertEqual(lines[3]["error"]["code"], -32601)

                # Agent workflow tools
                status = self._call(server, 10, "get_project_status")
                self.assertEqual(status["unique_units"], 3)

                files = self._call(server, 11, "list_context_files")
                self.assertEqual(files["files"][0]["context_file"], "Map001.json")

                up = self._call(
                    server,
                    12,
                    "glossary_upsert",
                    {
                        "entries": [
                            {
                                "source_term": "ミカ",
                                "target_term": "Mika",
                                "category": "character",
                                "pronoun": "she/her",
                            }
                        ]
                    },
                )
                self.assertEqual(up["upserted"], 1)

                batch = self._call(
                    server,
                    13,
                    "fetch_scene_batch",
                    {"context_file": "Map001.json", "offset": 1, "limit": 2, "context_window": 1},
                )
                self.assertEqual(len(batch["prior_context"]), 1)
                self.assertEqual(batch["prior_context"][0]["source_text"], "おはよう。")
                self.assertEqual(batch["matched_glossary"][0]["pronoun"], "she/her")

                rev = self._call(server, 14, "create_revision", {"label": "agent-pass-1"})
                rev_id = rev["revision_id"]

                # Submit mix: valid edit, broken-tag edit (rejected), manual edit (skipped).
                submit = self._call(
                    server,
                    15,
                    "submit_ai_edits",
                    {
                        "edits": [
                            {"unit_id": units[0].id, "text": "Good morning."},
                            {"unit_id": units[1].id, "text": "Let's go!"},
                            {"unit_id": units[2].id, "text": "Should not overwrite"},
                        ]
                    },
                )
                self.assertEqual(submit["updated"], 1)
                self.assertEqual(len(submit["rejected"]), 1)
                self.assertEqual(submit["rejected"][0]["unit_id"], units[1].id)
                self.assertEqual(submit["skipped_manual"], [units[2].id])

                # Agent self-corrects unit 1 with preserved \N[1]
                retry = self._call(
                    server,
                    16,
                    "submit_ai_edits",
                    {"edits": [{"unit_id": units[1].id, "text": r"Let's go, \N[1]!"}]},
                )
                self.assertEqual(retry["updated"], 1)

                found = self._call(server, 17, "search_units", {"status": STATUS_AI_REVIEWED})
                self.assertEqual(len(found["units"]), 2)

                revs = self._call(server, 18, "list_revisions")
                self.assertEqual(revs["revisions"][0]["id"], rev_id)

                restored = self._call(server, 19, "restore_revision", {"revision_id": rev_id})
                self.assertEqual(restored["restored_units"], 3)

                check = server.db.get_units_by_ids(server.project_id, [units[0].id, units[2].id])
                self.assertEqual(check[units[0].id].status, STATUS_MTL_DONE)
                self.assertEqual(check[units[2].id].status, STATUS_MANUAL_EDITED)

                cfg = build_mcp_client_config(proj_dir)
                self.assertIn("loka-tl", cfg["mcpServers"])
                self.assertIn("loka.mcp_server", cfg["mcpServers"]["loka-tl"]["args"])
            finally:
                server.close()

    def test_mcp_ui_image_overrides_plain_and_encrypted_rpgm(self) -> None:
        key_hex = "00112233445566778899aabbccddeeff"
        key_bytes = bytes.fromhex(key_hex)
        png_orig = b"\x89PNG\r\n\x1a\n" + b"ORIGINAL_IMAGE_DATA_0123456789"
        png_edit = b"\x89PNG\r\n\x1a\n" + b"EDITED_ENGLISH_IMAGE_0123456789"

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir = root / "game"
            proj_dir = root / "proj"
            (game_dir / "data").mkdir(parents=True)
            (game_dir / "img" / "pictures").mkdir(parents=True)
            proj_dir.mkdir(parents=True)
            (game_dir / "data" / "System.json").write_text(
                json.dumps({"gameTitle": "Demo", "encryptionKey": key_hex}),
                encoding="utf-8",
            )
            (game_dir / "img" / "pictures" / "status_ui.png").write_bytes(png_orig)
            (game_dir / "img" / "pictures" / "cg_menu.png_").write_bytes(
                encrypt_rpgm_image(png_orig, key_bytes)
            )
            edited_file = root / "edited_cg.png"
            edited_file.write_bytes(png_edit)

            with ProjectDB(proj_dir / "project.db") as db:
                db.create_or_update_project(name="MZ", game_path=game_dir, engine_type="rpgm_mz")

            server = LokaMcpServer(proj_dir)
            try:
                listed = self._call(server, 1, "list_ui_images")
                self.assertEqual(listed["total"], 2)
                by_rel = {item["relative_path"]: item for item in listed["items"]}
                self.assertFalse(by_rel["img/pictures/status_ui.png"]["encrypted"])
                self.assertTrue(by_rel["img/pictures/cg_menu.png_"]["encrypted"])

                inspected = self._call(
                    server,
                    2,
                    "prepare_ui_image",
                    {"relative_path": "img/pictures/cg_menu.png_"},
                )
                inspect_path = Path(inspected["inspect_path"])
                self.assertTrue(inspect_path.is_file())
                self.assertEqual(inspect_path.suffix, ".png")
                self.assertEqual(inspect_path.read_bytes(), png_orig)

                saved = self._call(
                    server,
                    3,
                    "save_image_override",
                    {
                        "relative_path": "img/pictures/cg_menu.png_",
                        "source_file": str(edited_file),
                    },
                )
                self.assertTrue(saved["encrypted"])
                ov_path = Path(saved["override_path"])
                self.assertEqual(decrypt_rpgm_image(ov_path.read_bytes(), key_bytes), png_edit)

                ov_list = self._call(server, 4, "list_overrides")
                self.assertEqual(len(ov_list["overrides"]), 1)
                self.assertEqual(ov_list["overrides"][0]["relative_path"], "img/pictures/cg_menu.png_")

                removed = self._call(
                    server,
                    5,
                    "remove_override",
                    {"relative_path": "img/pictures/cg_menu.png_"},
                )
                self.assertTrue(removed["deleted"])
                self.assertEqual(self._call(server, 6, "list_overrides")["overrides"], [])
            finally:
                server.close()


if __name__ == "__main__":
    unittest.main()
