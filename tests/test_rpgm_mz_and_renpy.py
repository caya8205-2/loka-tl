import io
import json
import os
import pickle
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

from loka.adapters.detector import detect_game, get_adapter
from loka.adapters.renpy import _RestrictedUnpickler, read_rpa_rpy_files
from loka.core.backup import BackupManager
from loka.core.db import ProjectDB
from loka.core.packager import package_zip


def _build_rpa3(path: Path, files: dict[str, str], key: int = 0x12345678) -> None:
    blobs: list[bytes] = []
    index: dict[str, list[tuple[int, int]]] = {}
    cursor = 64
    header_pad = b" " * cursor
    for name, text in files.items():
        raw = text.encode("utf-8")
        index[name] = [(cursor ^ key, len(raw) ^ key)]
        blobs.append(raw)
        cursor += len(raw)

    compressed = zlib.compress(pickle.dumps(index, protocol=2))
    header = f"RPA-3.0 {cursor:016x} {key:08x}\n".encode("ascii")
    assert len(header) <= 64
    padded_header = header + header_pad[: 64 - len(header)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(padded_header + b"".join(blobs) + compressed)


class _MaliciousPickle:
    def __reduce__(self):
        return (os.system, ("echo should_never_run",))


class TestRpgmMzAndRenpy(unittest.TestCase):
    def test_rpgm_mz_e2e_with_speaker_101_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir = root / "mz_game"
            proj_dir = root / "workspace" / "mz"
            staging_dir = proj_dir / "staging"
            backup_dir = proj_dir / "backup"

            (game_dir / "data").mkdir(parents=True)
            (game_dir / "js" / "plugins").mkdir(parents=True)
            (game_dir / "js" / "rmmz_core.js").write_text("", encoding="utf-8")
            (game_dir / "package.json").write_text('{"name":"mz"}', encoding="utf-8")
            (game_dir / "data" / "System.json").write_text(
                json.dumps({"gameTitle": "MZテスト"}, ensure_ascii=False),
                encoding="utf-8",
            )
            (game_dir / "data" / "Map001.json").write_text(
                json.dumps(
                    {
                        "displayName": "王都",
                        "events": [
                            None,
                            {
                                "id": 1,
                                "pages": [
                                    {
                                        "list": [
                                            {"code": 101, "indent": 0, "parameters": ["Actor1", 0, 0, 2, "ルナ"]},
                                            {"code": 401, "indent": 0, "parameters": [r"\N[1]、準備はいい？"]},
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
            (game_dir / "js" / "plugins.js").write_text(
                "var $plugins =\n[\n"
                '{"name":"MzBase","status":true,"description":"","parameters":{}}\n'
                "];\n",
                encoding="utf-8",
            )

            originals = {
                p.relative_to(game_dir).as_posix(): p.read_bytes()
                for p in game_dir.rglob("*")
                if p.is_file()
            }

            det = detect_game(game_dir)
            self.assertEqual(det.engine_id, "rpgm_mz")
            self.assertTrue(det.supported)
            adapter = get_adapter("rpgm_mz")
            assert adapter is not None

            occs = adapter.extract(game_dir, source_lang="ja")
            self.assertTrue(any(o.category == "speaker_name" and o.source_text == "ルナ" for o in occs))
            self.assertTrue(any(o.speaker == "ルナ" and o.category == "dialog" for o in occs))

            translations = {
                "MZテスト": "MZ Test",
                "王都": "Royal Capital",
                "ルナ": "Luna",
                r"\N[1]、準備はいい？": r"Are you ready, \N[1]?",
            }
            stats = adapter.stage_patch(
                game_dir,
                translations,
                staging_dir,
                source_lang="ja",
                enable_word_wrap=True,
            )
            self.assertTrue(stats["word_wrap_enabled"])
            BackupManager.install_from_staging(game_dir, staging_dir, backup_dir)

            map1 = json.loads((game_dir / "data" / "Map001.json").read_text(encoding="utf-8"))
            cmds = map1["events"][1]["pages"][0]["list"]
            self.assertEqual(cmds[0]["parameters"][4], "Luna")
            self.assertEqual(cmds[1]["parameters"][0], r"Are you ready, \N[1]?")
            self.assertTrue((game_dir / "js" / "plugins" / "Loka_MessageWrap.js").is_file())

            zip_path = package_zip(
                staging_dir,
                proj_dir / "dist" / "mz-patch.zip",
                readme_text=adapter.generate_readme("MZ Demo", stats),
            )
            with zipfile.ZipFile(zip_path, "r") as zf:
                self.assertIn("data/Map001.json", zf.namelist())
                self.assertIn("js/plugins/Loka_MessageWrap.js", zf.namelist())

            BackupManager.restore_backup(game_dir, backup_dir)
            after = {
                p.relative_to(game_dir).as_posix(): p.read_bytes()
                for p in game_dir.rglob("*")
                if p.is_file()
            }
            self.assertEqual(after, originals)

    def test_renpy_e2e_rpy_and_rpa_non_destructive_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir = root / "renpy_game"
            proj_dir = root / "workspace" / "renpy"
            staging_dir = proj_dir / "staging"
            backup_dir = proj_dir / "backup"

            (game_dir / "renpy").mkdir(parents=True)
            (game_dir / "game").mkdir(parents=True)
            script_text = (
                "label start:\n"
                '    e "{color=#fff}[player]{/color}、ようこそ！"\n'
                '    "ナレーションです。"\n'
                "    menu:\n"
                '        "進む":\n'
                "            jump next\n"
                "screen my_ui:\n"
                '    textbutton _("開始")\n'
            )
            script_path = game_dir / "game" / "script.rpy"
            script_path.write_text(script_text, encoding="utf-8")
            script_bytes = script_path.read_bytes()

            _build_rpa3(
                game_dir / "game" / "extra.rpa",
                {
                    "bonus.rpy": 'e "隠しシーンだよ！"\n',
                    "tl/old/skip.rpy": 'e "無視して"\n',
                },
            )

            det = detect_game(game_dir)
            self.assertEqual(det.engine_id, "renpy")
            self.assertTrue(det.supported)
            adapter = get_adapter("renpy")
            assert adapter is not None

            occs = adapter.extract(game_dir, source_lang="ja")
            by_src = {o.source_text: o for o in occs}
            self.assertIn("{color=#fff}[player]{/color}、ようこそ！", by_src)
            self.assertEqual(by_src["{color=#fff}[player]{/color}、ようこそ！"].speaker, "e")
            self.assertEqual(by_src["進む"].category, "choice")
            self.assertEqual(by_src["開始"].category, "ui")
            self.assertIn("隠しシーンだよ！", by_src)
            self.assertNotIn("無視して", by_src)

            proj_dir.mkdir(parents=True)
            with ProjectDB(proj_dir / "project.db") as db:
                pid = db.create_or_update_project(
                    name="RenPy Demo",
                    game_path=game_dir,
                    engine_type="renpy",
                    source_lang="ja",
                    target_lang="en",
                    mode="runtime_plugin",
                )
                db.upsert_extracted(pid, occs, engine_type="renpy")
                units = {u.source_text: u for u in db.get_pending_units(pid)}
                self.assertEqual(
                    units["{color=#fff}[player]{/color}、ようこそ！"].tags,
                    ["{color=#fff}", "[player]", "{/color}"],
                )

            translations = {
                "{color=#fff}[player]{/color}、ようこそ！": "Welcome, {color=#fff}[player]{/color}!",
                "ナレーションです。": "This is narration.",
                "進む": "Continue",
                "開始": "Start",
                "隠しシーンだよ！": "Hidden scene!",
            }
            stats = adapter.stage_patch(game_dir, translations, staging_dir, target_lang="en")
            self.assertEqual(stats["files_written"], 3)
            BackupManager.install_from_staging(game_dir, staging_dir, backup_dir)

            # Original script must remain untouched
            self.assertEqual(script_path.read_bytes(), script_bytes)
            tl_dir = game_dir / "game" / "tl" / "en"
            self.assertTrue((tl_dir / "loka_translations.json").is_file())
            self.assertTrue((tl_dir / "loka_hook.rpy").is_file())
            self.assertTrue((tl_dir / "loka_strings.rpy").is_file())
            hook_src = (tl_dir / "loka_hook.rpy").read_text(encoding="utf-8")
            self.assertIn("config.say_menu_text_filter", hook_src)
            self.assertIn("config.replace_text", hook_src)

            zip_path = package_zip(
                staging_dir,
                proj_dir / "dist" / "renpy-patch.zip",
                readme_text=adapter.generate_readme("RenPy Demo", stats),
            )
            with zipfile.ZipFile(zip_path, "r") as zf:
                self.assertIn("game/tl/en/loka_hook.rpy", zf.namelist())

            BackupManager.restore_backup(game_dir, backup_dir)
            self.assertFalse((game_dir / "game" / "tl").exists())

    def test_rpa_rejects_malicious_pickle(self) -> None:
        evil = pickle.dumps(_MaliciousPickle(), protocol=2)
        with self.assertRaises(pickle.UnpicklingError):
            _RestrictedUnpickler(io.BytesIO(evil), encoding="bytes").load()

        with tempfile.TemporaryDirectory() as tmp:
            rpa = Path(tmp) / "bad.rpa"
            compressed = zlib.compress(evil)
            header = f"RPA-3.0 {64:016x} {0:08x}\n".encode("ascii").ljust(64, b" ")
            rpa.write_bytes(header + compressed)
            with self.assertRaises(pickle.UnpicklingError):
                read_rpa_rpy_files(rpa)


if __name__ == "__main__":
    unittest.main()
