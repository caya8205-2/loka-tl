import json
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

from loka.core.db import ProjectDB
from loka.core.http import RequestCancelledError, cancellable_urlopen
from loka.core.models import STATUS_FAILED, STATUS_MANUAL_EDITED, STATUS_MTL_DONE, ExtractedOccurrence
from loka.server.api import LokaApiServer
from loka.server.jobs import JobManager
from loka.server.settings_store import (
    load_settings,
    save_llm_profiles,
    save_run_prefs,
    set_active_profile,
    set_theme,
)


def _make_sample_mv(game_dir: Path) -> None:
    data = game_dir / "www" / "data"
    js = game_dir / "www" / "js"
    (js / "plugins").mkdir(parents=True, exist_ok=True)
    data.mkdir(parents=True, exist_ok=True)
    (game_dir / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
    (game_dir / "Game.exe").write_bytes(b"")
    (data / "System.json").write_text(
        json.dumps({"gameTitle": "テスト", "terms": {"commands": ["戦う"]}}, ensure_ascii=False),
        encoding="utf-8",
    )
    (data / "Map001.json").write_text(
        json.dumps(
            {
                "displayName": "始まりの村",
                "events": [
                    None,
                    {
                        "id": 1,
                        "pages": [
                            {
                                "list": [
                                    {"code": 101, "indent": 0, "parameters": ["Actor1", 0, 0, 2]},
                                    {"code": 401, "indent": 0, "parameters": [r"\N[1]、こんにちは！"]},
                                    {"code": 0, "indent": 0, "parameters": []},
                                ]
                            }
                        ],
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (js / "plugins.js").write_text(
        "var $plugins =\n[\n"
        '{"name":"Base","status":true,"description":"","parameters":{}}\n'
        "];\n",
        encoding="utf-8",
    )


def _http_json(
    url: str,
    *,
    method: str = "GET",
    body: dict | None = None,
    token: str = "",
) -> tuple[int, dict]:
    headers = {"Accept": "application/json"}
    if token:
        headers["X-Loka-Token"] = token
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class TestServerApiAndSettings(unittest.TestCase):
    def test_settings_store_multiple_custom_profiles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "settings.json"
            with patch.dict(os.environ, {"LOKA_SETTINGS_PATH": str(cfg_path)}):
                initial = load_settings()
                self.assertEqual(initial["theme"], "light")
                self.assertEqual(len(initial["llm_profiles"]), 2)

                set_theme("dark")
                save_llm_profiles(
                    [
                        {
                            "id": "p-a",
                            "name": "Colab A",
                            "provider": "openai_compat",
                            "model": "gemma4-26b",
                            "base_url": "https://a.example.com/v1",
                            "api_key": "k-a",
                        },
                        {
                            "id": "p-b",
                            "name": "Runpod B",
                            "provider": "openai_compat",
                            "model": "qwen2.5-32b",
                            "base_url": "https://b.example.com/v1",
                            "api_key": "k-b",
                        },
                    ],
                    "p-a",
                )
                set_active_profile("p-b")
                save_run_prefs(
                    batch_size=15,
                    include_flagged=False,
                    ai_workers=3,
                    ai_delay_sec=1.5,
                    mtl_workers=2,
                    mtl_limit=50,
                )

                reloaded = load_settings()
                self.assertEqual(reloaded["theme"], "dark")
                self.assertEqual(reloaded["active_profile_id"], "p-b")
                self.assertEqual(len(reloaded["llm_profiles"]), 2)
                self.assertEqual(
                    reloaded["run_prefs"],
                    {
                        "batch_size": 15,
                        "include_flagged": False,
                        "ai_workers": 3,
                        "ai_delay_sec": 1.5,
                        "mtl_workers": 2,
                        "mtl_limit": 50,
                    },
                )

    def test_api_server_auth_and_end_to_end_routes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "settings.json"
            game_dir = root / "game"
            proj_dir = root / "workspace" / "demo-en"
            _make_sample_mv(game_dir)
            proj_dir.mkdir(parents=True)

            with ProjectDB(proj_dir / "project.db") as db:
                pid = db.create_or_update_project(
                    name="Demo MV",
                    game_path=game_dir,
                    engine_type="rpgm_mv",
                    source_lang="ja",
                    target_lang="en",
                )
                db.upsert_extracted(
                    pid,
                    [
                        ExtractedOccurrence("始まりの村", "Map001.json", "displayName", 0, "map_display_name"),
                        ExtractedOccurrence(r"\N[1]、こんにちは！", "Map001.json", "e1[1]", 1, "dialog", "Actor1"),
                    ],
                    engine_type="rpgm_mv",
                )
                units = db.get_pending_units(pid)
                db.save_mtl_results(
                    pid,
                    [
                        {"unit_id": units[0].id, "mtl_text": "Start village", "status": STATUS_MTL_DONE},
                        {"unit_id": units[1].id, "mtl_text": r"\N[1], hello!", "status": STATUS_MTL_DONE},
                    ],
                )

            with patch.dict(os.environ, {"LOKA_SETTINGS_PATH": str(cfg_path)}):
                server = LokaApiServer(host="127.0.0.1", port=0, require_token=True)
                base_url = server.start_background()
                tok = server.token
                try:
                    # Health stays open, protected endpoints require X-Loka-Token.
                    st, health = _http_json(f"{base_url}/api/health")
                    self.assertEqual(st, 200)
                    self.assertTrue(health["ok"])

                    st, _ = _http_json(f"{base_url}/api/settings")
                    self.assertEqual(st, 401)

                    st, settings = _http_json(f"{base_url}/api/settings", token=tok)
                    self.assertEqual(st, 200)
                    self.assertEqual(len(settings["provider_options"]), 7)

                    # Detect
                    st, det = _http_json(
                        f"{base_url}/api/detect",
                        method="POST",
                        body={"game_dir": str(game_dir)},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(det["engine_id"], "rpgm_mv")
                    self.assertTrue(det["supported"])

                    # Open & update languages
                    st, pstate = _http_json(
                        f"{base_url}/api/projects/open",
                        method="POST",
                        body={"project_dir": str(proj_dir)},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(pstate["stats"]["unique_units"], 2)

                    st, pstate2 = _http_json(
                        f"{base_url}/api/projects/languages",
                        method="PATCH",
                        body={"project_dir": str(proj_dir), "target_lang": "id"},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(pstate2["project"]["target_lang"], "id")

                    # Units list + manual edit + tag validation
                    st, ures = _http_json(
                        f"{base_url}/api/units?project_dir={urllib.parse.quote(str(proj_dir))}",
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(ures["total_matching"], 2)

                    # Mark one unit failed and verify state stats + /api/units?status=failed expose it
                    with ProjectDB(proj_dir / "project.db") as fdb:
                        fdb.mark_units_failed(pid, [units[0].id], "UnityRuntime chunk 7: timed out")
                    st, pstate_fail = _http_json(
                        f"{base_url}/api/projects/state?project_dir={urllib.parse.quote(str(proj_dir))}",
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(pstate_fail["stats"]["by_status"][STATUS_FAILED], 1)
                    st, failed_res = _http_json(
                        f"{base_url}/api/units?project_dir={urllib.parse.quote(str(proj_dir))}&status=failed",
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(failed_res["total_matching"], 1)
                    self.assertEqual(failed_res["units"][0]["error_note"], "UnityRuntime chunk 7: timed out")
                    # Restore unit 0 to mtl_done for subsequent dry-run assertion
                    with ProjectDB(proj_dir / "project.db") as fdb:
                        fdb.save_mtl_results(
                            pid,
                            [{"unit_id": units[0].id, "mtl_text": "Start village", "status": STATUS_MTL_DONE}],
                        )

                    st, mres = _http_json(
                        f"{base_url}/api/units/manual",
                        method="POST",
                        body={"project_dir": str(proj_dir), "unit_id": units[1].id, "final_text": r"Halo, \N[1]!"},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(mres["unit"]["status"], STATUS_MANUAL_EDITED)
                    self.assertEqual(mres["tag_errors"], [])

                    # Glossary CRUD + offline scan
                    st, off = _http_json(
                        f"{base_url}/api/glossary/scan-offline",
                        method="POST",
                        body={"project_dir": str(proj_dir)},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertGreaterEqual(off["added"], 1)

                    st, added = _http_json(
                        f"{base_url}/api/glossary",
                        method="POST",
                        body={
                            "project_dir": str(proj_dir),
                            "source_term": "エレノア",
                            "target_term": "Eleanor",
                            "category": "character",
                            "pronoun": "she/her",
                        },
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertTrue(any(e["source_term"] == "エレノア" for e in added["entries"]))

                    st, deleted = _http_json(
                        f"{base_url}/api/glossary",
                        method="DELETE",
                        body={"project_dir": str(proj_dir), "source_term": "エレノア"},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertTrue(deleted["deleted"])

                    # Dry run & MCP config
                    st, dry = _http_json(
                        f"{base_url}/api/ai/dry-run",
                        method="POST",
                        body={"project_dir": str(proj_dir), "batch_size": 10},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(dry["eligible_units"], 1)

                    st, mcp = _http_json(
                        f"{base_url}/api/mcp-config?project_dir={urllib.parse.quote(str(proj_dir))}",
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertIn("loka-tl", mcp["mcpServers"])

                    # Create a custom UI image override and verify force_default_menu + override roundtrip
                    ov_file = proj_dir / "overrides" / "www" / "img" / "pictures" / "menu_btn.png"
                    ov_file.parent.mkdir(parents=True, exist_ok=True)
                    ov_file.write_bytes(b"PATCHED_BTN")
                    orig_pic = game_dir / "www" / "img" / "pictures" / "menu_btn.png"
                    orig_pic.parent.mkdir(parents=True, exist_ok=True)
                    orig_pic.write_bytes(b"ORIGINAL_BTN")

                    # Deploy stage, apply, restore & export ZIP (verify patch status transitions)
                    st, pre_state = _http_json(
                        f"{base_url}/api/projects/state?project_dir={urllib.parse.quote(str(proj_dir))}",
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertFalse(pre_state["has_backup"])
                    self.assertFalse(pre_state["patch_installed"])
                    self.assertEqual(pre_state["overrides_count"], 1)

                    st, staged = _http_json(
                        f"{base_url}/api/deploy/stage",
                        method="POST",
                        body={"project_dir": str(proj_dir), "force_default_menu": True},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertGreater(staged["stage"]["files_written"], 0)
                    self.assertTrue(staged["stage"]["force_default_menu"])
                    self.assertEqual(staged["stage"]["overrides_applied"], 1)
                    staged_plugins_js = (proj_dir / "staging" / "www" / "js" / "plugins.js").read_text(encoding="utf-8")
                    self.assertIn("Loka_DefaultMenu", staged_plugins_js)
                    self.assertTrue((proj_dir / "staging" / "www" / "js" / "plugins" / "Loka_DefaultMenu.js").is_file())

                    st, applied = _http_json(
                        f"{base_url}/api/deploy/apply",
                        method="POST",
                        body={"project_dir": str(proj_dir), "force_default_menu": True},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertGreater(applied["install"]["installed_count"], 0)
                    self.assertEqual(orig_pic.read_bytes(), b"PATCHED_BTN")

                    st, post_apply_state = _http_json(
                        f"{base_url}/api/projects/state?project_dir={urllib.parse.quote(str(proj_dir))}",
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertTrue(post_apply_state["has_backup"])
                    self.assertTrue(post_apply_state["patch_installed"])

                    st, restored = _http_json(
                        f"{base_url}/api/deploy/restore",
                        method="POST",
                        body={"project_dir": str(proj_dir)},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertGreater(restored["restored"], 0)
                    self.assertEqual(orig_pic.read_bytes(), b"ORIGINAL_BTN")

                    st, post_restore_state = _http_json(
                        f"{base_url}/api/projects/state?project_dir={urllib.parse.quote(str(proj_dir))}",
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertTrue(post_restore_state["has_backup"])
                    self.assertFalse(post_restore_state["patch_installed"])

                    st, exported = _http_json(
                        f"{base_url}/api/deploy/export-zip",
                        method="POST",
                        body={"project_dir": str(proj_dir), "force_default_menu": True},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertTrue(Path(exported["zip_path"]).is_file())
                    import zipfile
                    with zipfile.ZipFile(exported["zip_path"]) as zf:
                        names = set(zf.namelist())
                    self.assertIn("www/img/pictures/menu_btn.png", names)
                    self.assertIn("www/js/plugins/Loka_DefaultMenu.js", names)

                    st, job = _http_json(f"{base_url}/api/jobs/current", token=tok)
                    self.assertEqual(st, 200)
                    self.assertEqual(job["status"], "idle")

                    # UI Assets endpoints: list, encrypted preview via ?token=, extract, render-overlay, draft accept/discard, replace, remove
                    import io
                    from PIL import Image
                    from loka.core.overrides import encrypt_rpgm_image

                    enc_key = bytes.fromhex("00112233445566778899aabbccddeeff")
                    sys_path = game_dir / "www" / "data" / "System.json"
                    sys_json = json.loads(sys_path.read_text(encoding="utf-8"))
                    sys_json["encryptionKey"] = enc_key.hex()
                    sys_path.write_text(json.dumps(sys_json), encoding="utf-8")

                    png_buf = io.BytesIO()
                    Image.new("RGBA", (180, 60), (35, 45, 65, 255)).save(png_buf, format="PNG")
                    plain_png = png_buf.getvalue()
                    enc_pic = game_dir / "www" / "img" / "pictures" / "stat_header.png_"
                    enc_pic.write_bytes(encrypt_rpgm_image(plain_png, enc_key))
                    plain_pic = game_dir / "www" / "img" / "pictures" / "plain_btn.png"
                    plain_pic.write_bytes(plain_png)

                    st, asset_list = _http_json(
                        f"{base_url}/api/assets/images?project_dir={urllib.parse.quote(str(proj_dir))}",
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertGreaterEqual(asset_list["total"], 2)
                    enc_item = next(x for x in asset_list["items"] if x["filename"] == "stat_header.png_")
                    self.assertTrue(enc_item["encrypted"])

                    # Image preview works with query token auth (for <img> tags) and returns decrypted PNG
                    preview_url = (
                        f"{base_url}/api/assets/image-preview"
                        f"?project_dir={urllib.parse.quote(str(proj_dir))}"
                        f"&path={urllib.parse.quote(enc_item['relative_path'])}"
                        f"&source=original&thumb=1&token={urllib.parse.quote(tok)}"
                    )
                    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                    with opener.open(preview_url, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(resp.headers.get("Content-Type"), "image/png")
                        self.assertTrue(resp.read().startswith(b"\x89PNG\r\n\x1a\n"))

                    # Extract decrypted PNG
                    st, ext = _http_json(
                        f"{base_url}/api/assets/extract",
                        method="POST",
                        body={"project_dir": str(proj_dir), "relative_paths": [enc_item["relative_path"]]},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(ext["extracted_count"], 1)
                    self.assertTrue(Path(ext["files"][0]["inspect_path"]).is_file())

                    # Render overlay draft -> accept draft -> remove override
                    st, ov_draft = _http_json(
                        f"{base_url}/api/assets/render-overlay",
                        method="POST",
                        body={
                            "project_dir": str(proj_dir),
                            "relative_path": enc_item["relative_path"],
                            "regions": [
                                {
                                    "source_text": "ステータス",
                                    "translated_text": "Stats",
                                    "box": [150, 150, 850, 850],
                                    "align": "center",
                                    "text_color": "#ffffff",
                                }
                            ],
                        },
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertTrue(Path(ov_draft["draft_path"]).is_file())

                    # Persisted overlay regions can be fetched back by path.
                    st, reg_res = _http_json(
                        f"{base_url}/api/assets/regions"
                        f"?project_dir={urllib.parse.quote(str(proj_dir))}"
                        f"&path={urllib.parse.quote(enc_item['relative_path'])}",
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(len(reg_res["regions"]), 1)
                    self.assertEqual(reg_res["regions"][0]["translated_text"], "Stats")

                    # Review triage: an image that already has a draft must NOT count as Needs edit.
                    st, rev_draft_q = _http_json(
                        f"{base_url}/api/assets/review",
                        method="POST",
                        body={
                            "project_dir": str(proj_dir),
                            "relative_paths": [enc_item["relative_path"]],
                            "review_status": "queued",
                        },
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(rev_draft_q["counts"]["queued"], 0)
                    self.assertEqual(rev_draft_q["counts"]["draft"], 1)

                    plain_item = next(x for x in asset_list["items"] if x["filename"] == "plain_btn.png")
                    st, rev_q = _http_json(
                        f"{base_url}/api/assets/review",
                        method="POST",
                        body={
                            "project_dir": str(proj_dir),
                            "relative_paths": [plain_item["relative_path"]],
                            "review_status": "queued",
                        },
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(rev_q["counts"]["queued"], 1)

                    st, rev_s = _http_json(
                        f"{base_url}/api/assets/review",
                        method="POST",
                        body={
                            "project_dir": str(proj_dir),
                            "relative_paths": [plain_item["relative_path"]],
                            "review_status": "skip",
                        },
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(rev_s["counts"]["queued"], 0)
                    self.assertEqual(rev_s["counts"]["skipped"], 1)

                    # Validation check on ai-edit-batch with empty selection.
                    st_bad, _ = _http_json(
                        f"{base_url}/api/assets/ai-edit-batch",
                        method="POST",
                        body={"project_dir": str(proj_dir), "relative_paths": [], "mode": "native"},
                        token=tok,
                    )
                    self.assertEqual(st_bad, 400)

                    st, accepted = _http_json(
                        f"{base_url}/api/assets/accept-draft",
                        method="POST",
                        body={"project_dir": str(proj_dir), "relative_path": enc_item["relative_path"]},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertTrue(accepted["encrypted"])

                    st, after_accept = _http_json(
                        f"{base_url}/api/assets/images?project_dir={urllib.parse.quote(str(proj_dir))}&filter=done",
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(after_accept["counts"]["done"], 1)
                    self.assertEqual(after_accept["counts"]["overridden"], 2)
                    self.assertEqual(after_accept["items"][0]["relative_path"], enc_item["relative_path"])

                    # Render another draft and discard it
                    st, _ = _http_json(
                        f"{base_url}/api/assets/render-overlay",
                        method="POST",
                        body={
                            "project_dir": str(proj_dir),
                            "relative_path": enc_item["relative_path"],
                            "regions": [],
                        },
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    st, disc = _http_json(
                        f"{base_url}/api/assets/draft",
                        method="DELETE",
                        body={"project_dir": str(proj_dir), "relative_path": enc_item["relative_path"]},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertTrue(disc["discarded"])

                    # Replace from extracted PNG file, then remove override
                    st, repl = _http_json(
                        f"{base_url}/api/assets/replace",
                        method="POST",
                        body={
                            "project_dir": str(proj_dir),
                            "relative_path": enc_item["relative_path"],
                            "source_file": ext["files"][0]["inspect_path"],
                        },
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertTrue(repl["encrypted"])

                    st, rem = _http_json(
                        f"{base_url}/api/assets/override",
                        method="DELETE",
                        body={"project_dir": str(proj_dir), "relative_path": enc_item["relative_path"]},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertTrue(rem["deleted"])

                    # Batch accept-drafts promotes drafted items and skips items without drafts.
                    st, _ = _http_json(
                        f"{base_url}/api/assets/render-overlay",
                        method="POST",
                        body={"project_dir": str(proj_dir), "relative_path": plain_item["relative_path"], "regions": []},
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    st, batch_acc = _http_json(
                        f"{base_url}/api/assets/accept-drafts-batch",
                        method="POST",
                        body={
                            "project_dir": str(proj_dir),
                            "relative_paths": [plain_item["relative_path"], enc_item["relative_path"]],
                        },
                        token=tok,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(batch_acc["applied"], 1)
                    self.assertEqual(batch_acc["skipped"], 1)
                    self.assertEqual(batch_acc["errors"], [])
                finally:
                    server.stop()

    def test_cancellable_urlopen_aborts_hanging_request_promptly(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        accepted: list[socket.socket] = []

        def accept_and_hang() -> None:
            try:
                conn, _ = srv.accept()
                accepted.append(conn)
                time.sleep(5.0)
            except OSError:
                pass

        t = threading.Thread(target=accept_and_hang, daemon=True)
        t.start()
        cancel_ev = threading.Event()
        timer = threading.Timer(0.15, cancel_ev.set)
        timer.start()
        req = urllib.request.Request(f"http://127.0.0.1:{port}/hang")
        start = time.monotonic()
        try:
            with patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
                with self.assertRaises(RequestCancelledError):
                    cancellable_urlopen(req, timeout=15, cancel_event=cancel_ev)
            elapsed = time.monotonic() - start
            self.assertLess(elapsed, 2.0)
        finally:
            timer.cancel()
            for conn in accepted:
                try:
                    conn.close()
                except OSError:
                    pass
            srv.close()

    def test_job_manager_cancel_resets_progress_to_zero(self) -> None:
        jobs = JobManager()
        started_progress = threading.Event()

        def worker(emit, _pause, cancel_ev):
            emit(3, 10, "step 3")
            started_progress.set()
            cancel_ev.wait(timeout=5.0)
            return {"cancelled": cancel_ev.is_set(), "done": 3}

        jobs.start("ai_edit", "Stage 2: AI post-edit", worker)
        self.assertTrue(started_progress.wait(timeout=2.0))
        mid = jobs.snapshot()
        self.assertEqual(mid["percent"], 30)
        self.assertEqual(mid["done"], 3)
        self.assertEqual(mid["total"], 10)

        cancelling = jobs.cancel()
        self.assertEqual(cancelling["status"], "cancelling")

        deadline = time.monotonic() + 2.0
        final = jobs.snapshot()
        while final["status"] in ("running", "paused", "cancelling") and time.monotonic() < deadline:
            time.sleep(0.02)
            final = jobs.snapshot()

        self.assertEqual(final["status"], "cancelled")
        self.assertEqual(final["done"], 0)
        self.assertEqual(final["total"], 0)
        self.assertEqual(final["percent"], 0)
        self.assertIsNone(final["eta_sec"])
        self.assertEqual(final["elapsed_sec"], 0)

    def test_job_manager_eta_and_pause_freeze(self) -> None:
        jobs = JobManager()
        progressed = threading.Event()
        release = threading.Event()

        def worker(emit, _pause, _cancel):
            time.sleep(0.1)
            emit(2, 10, "step 2")
            progressed.set()
            release.wait(timeout=5.0)
            return {"done": 10}

        jobs.start("ai_edit", "Stage 2: AI post-edit", worker)
        self.assertTrue(progressed.wait(timeout=2.0))
        mid = jobs.snapshot()
        self.assertIsInstance(mid["eta_sec"], int)
        self.assertGreater(mid["eta_sec"], 0)

        paused = jobs.pause_toggle()
        self.assertEqual(paused["status"], "paused")
        paused_eta = paused["eta_sec"]
        time.sleep(0.15)
        still_paused = jobs.snapshot()
        self.assertEqual(still_paused["eta_sec"], paused_eta)

        resumed = jobs.pause_toggle()
        self.assertEqual(resumed["status"], "running")

        release.set()
        deadline = time.monotonic() + 2.0
        final = jobs.snapshot()
        while final["status"] in ("running", "paused", "cancelling") and time.monotonic() < deadline:
            time.sleep(0.02)
            final = jobs.snapshot()

        self.assertEqual(final["status"], "done")
        self.assertEqual(final["percent"], 100)
        self.assertIsNone(final["eta_sec"])

    def test_project_metadata_rename_relink_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings_path = root / "settings.json"
            game1 = root / "game1"
            game2 = root / "game2"
            game1.mkdir()
            game2.mkdir()
            proj_dir = root / "workspace" / "demo-en"
            proj_dir.mkdir(parents=True)
            with ProjectDB(proj_dir / "project.db") as db:
                db.create_or_update_project(
                    name="Demo One",
                    game_path=game1,
                    engine_type="rpgm_mv",
                    source_lang="ja",
                    target_lang="en",
                )

            old_env = os.environ.get("LOKA_SETTINGS_PATH")
            os.environ["LOKA_SETTINGS_PATH"] = str(settings_path)
            server = LokaApiServer(host="127.0.0.1", port=0, require_token=True)
            base_url = server.start_background()
            tok = server.token
            try:
                st, _ = _http_json(
                    f"{base_url}/api/projects/open",
                    method="POST",
                    body={"project_dir": str(proj_dir)},
                    token=tok,
                )
                self.assertEqual(st, 200)

                # Rename + relink to moved game2 folder
                st, updated = _http_json(
                    f"{base_url}/api/projects/metadata",
                    method="PATCH",
                    body={"project_dir": str(proj_dir), "name": "Demo Renamed", "game_path": str(game2)},
                    token=tok,
                )
                self.assertEqual(st, 200)
                self.assertEqual(updated["project"]["name"], "Demo Renamed")
                self.assertEqual(Path(updated["project"]["game_path"]).resolve(), game2.resolve())

                # Reject missing game folder
                st, _ = _http_json(
                    f"{base_url}/api/projects/metadata",
                    method="PATCH",
                    body={"project_dir": str(proj_dir), "game_path": str(root / "nope")},
                    token=tok,
                )
                self.assertEqual(st, 400)

                # Remove from recent list only -> keeps workspace files intact
                st, rem = _http_json(
                    f"{base_url}/api/projects/delete",
                    method="POST",
                    body={"project_dir": str(proj_dir), "delete_files": False},
                    token=tok,
                )
                self.assertEqual(st, 200)
                self.assertFalse(rem["deleted_files"])
                self.assertEqual(rem["settings"]["recent_projects"], [])
                self.assertTrue((proj_dir / "project.db").is_file())

                # Refuse permanent delete on a non-workspace folder (no project.db)
                st, _ = _http_json(
                    f"{base_url}/api/projects/delete",
                    method="POST",
                    body={"project_dir": str(game2), "delete_files": True},
                    token=tok,
                )
                self.assertEqual(st, 400)
                self.assertTrue(game2.is_dir())

                # Permanent delete removes workspace folder cleanly
                st, gone = _http_json(
                    f"{base_url}/api/projects/delete",
                    method="POST",
                    body={"project_dir": str(proj_dir), "delete_files": True},
                    token=tok,
                )
                self.assertEqual(st, 200)
                self.assertTrue(gone["deleted_files"])
                self.assertFalse(proj_dir.exists())
                self.assertTrue(game2.is_dir())
            finally:
                server.stop()
                if old_env is None:
                    os.environ.pop("LOKA_SETTINGS_PATH", None)
                else:
                    os.environ["LOKA_SETTINGS_PATH"] = old_env


if __name__ == "__main__":
    unittest.main()
