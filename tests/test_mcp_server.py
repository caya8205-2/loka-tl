import io
import json
import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from loka.core.db import ProjectDB
from loka.core.models import (
    STATUS_AI_REVIEWED,
    STATUS_MANUAL_EDITED,
    STATUS_MTL_DONE,
    ExtractedOccurrence,
)
from loka.core.overrides import decrypt_rpgm_image, encrypt_rpgm_image
from loka.mcp_server.harnesses import install_for_harnesses, list_harnesses
from loka.mcp_server.server import LokaMcpServer, build_mcp_client_config, install_mcp_skill
from loka.server.settings_store import add_recent_project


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
                self.assertEqual(len(lines[2]["result"]["tools"]), 17)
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

    def test_global_multi_project_auto_follow_and_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings_file = root / "settings.json"
            proj_a = root / "ws" / "alpha-en"
            proj_b = root / "ws" / "beta-en"
            proj_a.mkdir(parents=True)
            proj_b.mkdir(parents=True)

            with ProjectDB(proj_a / "project.db") as db:
                pid = db.create_or_update_project(name="Alpha", game_path=root / "g1", engine_type="rpgm_mv")
                db.upsert_extracted(
                    pid,
                    [ExtractedOccurrence("こんにちは", "Map001.json", "e1[0]", 0, "dialog")],
                    engine_type="rpgm_mv",
                )
            with ProjectDB(proj_b / "project.db") as db:
                pid = db.create_or_update_project(name="Beta", game_path=root / "g2", engine_type="unity_il2cpp")
                db.upsert_extracted(
                    pid,
                    [
                        ExtractedOccurrence("おはよう", "level1", "s[0]", 0, "dialog"),
                        ExtractedOccurrence("おやすみ", "level1", "s[1]", 1, "dialog"),
                    ],
                    engine_type="unity_il2cpp",
                )

            with mock.patch.dict(os.environ, {"LOKA_SETTINGS_PATH": str(settings_file)}):
                global_cfg = build_mcp_client_config()
                self.assertEqual(global_cfg["mcpServers"]["loka-tl"]["args"], ["-m", "loka.mcp_server"])

                server = LokaMcpServer()
                try:
                    empty = self._call(server, 1, "list_projects")
                    self.assertEqual(empty["mode"], "auto")
                    self.assertEqual(empty["projects"], [])

                    # User opens Alpha in desktop app -> auto-follows Alpha
                    add_recent_project(proj_a)
                    st_a = self._call(server, 2, "get_project_status")
                    self.assertEqual(st_a["project"]["name"], "Alpha")
                    self.assertEqual(st_a["unique_units"], 1)

                    # User switches to Beta in desktop app -> auto-follows Beta automatically
                    add_recent_project(proj_b)
                    st_b = self._call(server, 3, "get_project_status")
                    self.assertEqual(st_b["project"]["name"], "Beta")
                    self.assertEqual(st_b["unique_units"], 2)

                    listed = self._call(server, 4, "list_projects")
                    self.assertEqual(len(listed["projects"]), 2)
                    by_name = {p["name"]: p for p in listed["projects"]}
                    self.assertTrue(by_name["Beta"]["active"])
                    self.assertFalse(by_name["Alpha"]["active"])

                    # Agent explicitly selects Alpha by name
                    sel = self._call(server, 5, "select_project", {"project": "alpha"})
                    self.assertEqual(sel["mode"], "selected")
                    self.assertEqual(sel["project"]["name"], "Alpha")
                    self.assertEqual(self._call(server, 6, "get_project_status")["project"]["name"], "Alpha")

                    # Return to auto-follow -> snaps back to Beta (latest active project)
                    auto = self._call(server, 7, "select_project", {"project": "auto"})
                    self.assertEqual(auto["mode"], "auto")
                    self.assertEqual(auto["project"]["name"], "Beta")
                finally:
                    server.close()

    def test_install_mcp_skill_copies_bundled_skill_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest_dir = Path(tmp) / "skills" / "loka-tl"
            res = install_mcp_skill(dest_dir)
            installed = Path(res["installed_path"])
            self.assertEqual(installed, dest_dir.resolve() / "SKILL.md")
            self.assertTrue(installed.is_file())
            content = installed.read_text(encoding="utf-8")
            self.assertIn("name: loka-tl", content)
            self.assertIn("select_project", content)
            self.assertEqual(res["size_bytes"], installed.stat().st_size)

    def test_harnesses_detect_and_separate_install_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            # Pre-create Claude Code and OpenCode dirs with existing configs
            (home / ".claude").mkdir()
            (home / ".claude.json").write_text(
                json.dumps({"numStartups": 3, "mcpServers": {"other": {"command": "other-cli"}}}),
                encoding="utf-8",
            )
            oc_dir = home / ".config" / "opencode"
            oc_dir.mkdir(parents=True)
            (oc_dir / "opencode.json").write_text(
                json.dumps({"theme": "dark", "mcp": {"existing": {"type": "local", "command": ["foo"]}}}),
                encoding="utf-8",
            )

            listed = list_harnesses(home_dir=home)
            # Detected harnesses should sort first
            self.assertTrue(listed[0]["detected"])
            self.assertTrue(listed[1]["detected"])
            by_id = {h["id"]: h for h in listed}
            self.assertTrue(by_id["claude_code"]["detected"])
            self.assertTrue(by_id["opencode"]["detected"])
            self.assertFalse(by_id["pi"]["detected"])
            self.assertFalse(by_id["claude_code"]["mcp_installed"])
            self.assertFalse(by_id["claude_code"]["skill_installed"])

            # Install MCP only for Claude Code + OpenCode
            res_mcp = install_for_harnesses(
                ["claude_code", "opencode"],
                install_mcp=True,
                install_skill=False,
                home_dir=home,
            )
            self.assertTrue(all(r["mcp_installed"] and not r["skill_installed"] and not r["error"] for r in res_mcp))

            claude_cfg = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
            self.assertEqual(claude_cfg["numStartups"], 3)
            self.assertIn("other", claude_cfg["mcpServers"])
            self.assertEqual(claude_cfg["mcpServers"]["loka-tl"]["type"], "stdio")
            self.assertFalse((home / ".claude" / "skills" / "loka-tl" / "SKILL.md").exists())

            oc_cfg = json.loads((oc_dir / "opencode.json").read_text(encoding="utf-8"))
            self.assertEqual(oc_cfg["theme"], "dark")
            self.assertIn("existing", oc_cfg["mcp"])
            self.assertEqual(oc_cfg["mcp"]["loka-tl"]["type"], "local")
            self.assertIsInstance(oc_cfg["mcp"]["loka-tl"]["command"], list)

            # Install Skill only for Pi (even when not pre-detected)
            res_skill = install_for_harnesses(
                ["pi"],
                install_mcp=False,
                install_skill=True,
                home_dir=home,
            )
            self.assertEqual(len(res_skill), 1)
            self.assertFalse(res_skill[0]["mcp_installed"])
            self.assertTrue(res_skill[0]["skill_installed"])
            self.assertFalse((home / ".pi" / "agent" / "mcp.json").exists())
            self.assertTrue((home / ".pi" / "agent" / "skills" / "loka-tl" / "SKILL.md").is_file())

            # Verify updated status flags
            after = {h["id"]: h for h in list_harnesses(home_dir=home)}
            self.assertTrue(after["claude_code"]["mcp_installed"])
            self.assertFalse(after["claude_code"]["skill_installed"])
            self.assertFalse(after["pi"]["mcp_installed"])
            self.assertTrue(after["pi"]["skill_installed"])

    def test_harnesses_toml_and_yaml_non_destructive_and_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            # Codex existing config.toml
            codex_dir = home / ".codex"
            codex_dir.mkdir()
            (codex_dir / "config.toml").write_text(
                'model = "gpt-5"\n\n[mcp_servers.other]\ncommand = "other"\nargs = ["--flag"]\n',
                encoding="utf-8",
            )
            # Hermes existing config.yaml
            hermes_dir = home / ".hermes"
            hermes_dir.mkdir()
            (hermes_dir / "config.yaml").write_text(
                "model: nous/hermes\nmcp_servers:\n  other:\n    command: other-bin\n    args:\n      - run\nlogging:\n  level: info\n",
                encoding="utf-8",
            )

            # Install both MCP + Skill twice to verify idempotency
            for _ in range(2):
                res = install_for_harnesses(
                    ["codex", "hermes"],
                    install_mcp=True,
                    install_skill=True,
                    home_dir=home,
                )
                self.assertTrue(all(r["mcp_installed"] and r["skill_installed"] and not r["error"] for r in res))

            parsed_toml = tomllib.loads((codex_dir / "config.toml").read_text(encoding="utf-8"))
            self.assertEqual(parsed_toml["model"], "gpt-5")
            self.assertIn("other", parsed_toml["mcp_servers"])
            self.assertIn("loka-tl", parsed_toml["mcp_servers"])
            self.assertTrue((home / ".agents" / "skills" / "loka-tl" / "SKILL.md").is_file())

            yaml_text = (hermes_dir / "config.yaml").read_text(encoding="utf-8")
            self.assertIn("model: nous/hermes", yaml_text)
            self.assertIn("other:", yaml_text)
            self.assertIn("logging:", yaml_text)
            self.assertEqual(yaml_text.count("  loka-tl:"), 1)
            self.assertTrue((hermes_dir / "skills" / "loka-tl" / "SKILL.md").is_file())

            after = {h["id"]: h for h in list_harnesses(home_dir=home)}
            self.assertTrue(after["codex"]["mcp_installed"])
            self.assertTrue(after["codex"]["skill_installed"])
            self.assertTrue(after["hermes"]["mcp_installed"])
            self.assertTrue(after["hermes"]["skill_installed"])


if __name__ == "__main__":
    unittest.main()
