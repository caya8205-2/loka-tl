import json
import struct
import tempfile
import unittest
import urllib.request
import zipfile
from pathlib import Path

from loka.adapters.detector import detect_game, get_adapter
from loka.adapters.unity_extractor import extract_il2cpp_string_literals, is_vertical_typewriter_junk
from loka.adapters.unity_il2cpp import UnityIl2CppAdapter
from loka.bridge.server import RuntimeBridgeServer
from loka.core.backup import BackupManager
from loka.core.db import ProjectDB
from loka.core.models import STATUS_MTL_DONE
from loka.core.packager import package_zip
from loka.translators.base import BaseTranslator


def _make_fake_pe(path: Path, machine: int = 0x8664) -> None:
    pe_offset = 0x80
    buf = bytearray(pe_offset + 16)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, pe_offset)
    buf[pe_offset : pe_offset + 4] = b"PE\x00\x00"
    struct.pack_into("<H", buf, pe_offset + 4, machine)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(buf))


class _FakeTranslator(BaseTranslator):
    def translate_batch(
        self,
        texts: list[str],
        source_lang: str = "ja",
        target_lang: str = "en",
    ) -> list[str | None]:
        return [f"EN:{t}" for t in texts]


class TestUnityIl2Cpp(unittest.TestCase):
    def test_unity_il2cpp_e2e_stage_sync_bridge_export_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir = root / "game"
            proj_dir = root / "workspace" / "il2cpp_demo"
            staging_dir = proj_dir / "staging"
            backup_dir = proj_dir / "backup"

            _make_fake_pe(game_dir / "UnityPlayer.dll", 0x8664)
            _make_fake_pe(game_dir / "GameAssembly.dll", 0x8664)
            meta_dir = game_dir / "Demo_Data" / "il2cpp_data" / "Metadata"
            meta_dir.mkdir(parents=True)
            (meta_dir / "global-metadata.dat").write_bytes(b"\x1b\x81\xe1\x1f" + b"\x00" * 16)

            sa_dir = game_dir / "Demo_Data" / "StreamingAssets"
            sa_dir.mkdir(parents=True)
            (sa_dir / "story.json").write_text(
                json.dumps({"line1": "はじめまして", "fmt": "<color=#fff>{0}</color>を手に入れた！"}, ensure_ascii=False),
                encoding="utf-8",
            )
            tr_dir = game_dir / "Translator"
            tr_dir.mkdir(parents=True)
            (tr_dir / "missing.log").write_text("新しいダイアログ\n", encoding="utf-8")

            det = detect_game(game_dir)
            self.assertEqual(det.engine_id, "unity_il2cpp")
            self.assertTrue(det.supported)
            self.assertEqual(det.mode, "runtime_plugin")
            self.assertEqual(det.details["arch"], "x64")
            self.assertTrue(det.details["metadata_encrypted"])

            adapter = get_adapter("unity_il2cpp")
            self.assertIsInstance(adapter, UnityIl2CppAdapter)
            assert isinstance(adapter, UnityIl2CppAdapter)

            occs = adapter.extract(game_dir, source_lang="ja")
            src_set = {o.source_text for o in occs}
            self.assertIn("はじめまして", src_set)
            self.assertIn("<color=#fff>{0}</color>を手に入れた！", src_set)
            self.assertIn("新しいダイアログ", src_set)

            proj_dir.mkdir(parents=True)
            with ProjectDB(proj_dir / "project.db") as db:
                pid = db.create_or_update_project(
                    name="IL2CPP Demo",
                    game_path=game_dir,
                    engine_type="unity_il2cpp",
                    source_lang="ja",
                    target_lang="en",
                    mode="runtime_plugin",
                )
                db.upsert_extracted(pid, occs, engine_type="unity_il2cpp")
                units = db.get_pending_units(pid)
                db.save_mtl_results(
                    pid,
                    [
                        {
                            "unit_id": u.id,
                            "mtl_text": "Nice to meet you" if u.source_text == "はじめまして" else u.source_text,
                            "status": STATUS_MTL_DONE,
                        }
                        for u in units
                        if u.source_text == "はじめまして"
                    ],
                )
                translations = db.get_effective_map(pid)

            stage_stats = adapter.stage_patch(
                game_dir,
                translations,
                staging_dir,
                source_lang="ja",
                target_lang="en",
                online_fallback=True,
                bridge_url="http://127.0.0.1:17654",
                dump_asset_bundles=True,
            )
            self.assertEqual(stage_stats["plugin_mode"], "il2cpp_native_proxy")
            self.assertEqual(stage_stats["files_written"], 3)
            self.assertTrue(stage_stats["dump_asset_bundles"])
            self.assertTrue((staging_dir / "version.dll").is_file())
            self.assertTrue((staging_dir / "Translator" / "config.json").is_file())
            self.assertTrue((staging_dir / "Translator" / "translations_en.json").is_file())

            cfg = json.loads((staging_dir / "Translator" / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["sourceLanguage"], "ja")
            self.assertEqual(cfg["targetLanguage"], "en")
            self.assertEqual(cfg["bridgeUrl"], "http://127.0.0.1:17654")
            self.assertTrue(cfg["dumpAssetBundles"])

            # Install + verify version.dll deployed and uninstall cleanly removes it.
            BackupManager.install_from_staging(game_dir, staging_dir, backup_dir)
            self.assertTrue((game_dir / "version.dll").is_file())

            # Runtime capture sync
            (game_dir / "Translator" / "missing.log").write_text("ランタイム文字列\n", encoding="utf-8")
            with ProjectDB(proj_dir / "project.db") as db:
                proj = db.get_project()
                sync_res = adapter.sync_runtime_captures(game_dir, db, proj["id"])
                self.assertEqual(sync_res["added_units"], 1)
                self.assertEqual(sync_res["dumped_bundles"], 0)

            # Live bridge works with unity_il2cpp DB
            bridge = RuntimeBridgeServer(proj_dir, host="127.0.0.1", port=0, translator=_FakeTranslator())
            url = bridge.start_background()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                req = urllib.request.Request(
                    f"{url}/api/runtime/translate",
                    data=json.dumps({"text": "こんにちは", "online_fallback": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with opener.open(req, timeout=5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(payload["translated"], "EN:こんにちは")
            finally:
                bridge.stop()

            # Package ZIP
            readme = adapter.generate_readme("IL2CPP Demo", stage_stats)
            zip_path = package_zip(staging_dir, proj_dir / "dist" / "il2cpp-patch.zip", readme_text=readme)
            with zipfile.ZipFile(zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("version.dll", names)
                self.assertIn("Translator/config.json", names)
                self.assertIn("Translator/translations_en.json", names)
                self.assertIn("README.md", names)

            # Restore removes version.dll and added Translator files
            BackupManager.restore_backup(game_dir, backup_dir)
            self.assertFalse((game_dir / "version.dll").exists())

    def test_extract_il2cpp_string_literals_filters_code_noise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "Demo_Data"
            meta_dir = data_dir / "il2cpp_data" / "Metadata"
            meta_dir.mkdir(parents=True)

            literals = [
                "未開放",
                "新しい物語が始まる",
                "DebugHelper: エラーが発生しました",
                "[Encrypter] キーデータがNullです",
                "{0}: materialSlot={1} が範囲外です",
                "\u3040゠",
                "--enable-debug 日本語",
                "アイウエオカキクケコサシスセソタチツテトナニヌネノ",
            ]
            raw_data = bytearray()
            table = bytearray()
            for item in literals:
                enc = item.encode("utf-8")
                table.extend(struct.pack("<II", len(enc), len(raw_data)))
                raw_data.extend(enc)

            sl_off = 24
            sl_size = len(table)
            sld_off = sl_off + sl_size
            sld_size = len(raw_data)
            header = struct.pack("<IIIIII", 0xFAB11BAF, 31, sl_off, sl_size, sld_off, sld_size)
            (meta_dir / "global-metadata.dat").write_bytes(header + bytes(table) + bytes(raw_data))

            occs = extract_il2cpp_string_literals(data_dir, source_lang="ja")
            self.assertEqual([o.source_text for o in occs], ["未開放", "新しい物語が始まる"])

    def test_vertical_typewriter_junk_filter(self) -> None:
        self.assertTrue(is_vertical_typewriter_junk("<rotate=90>気</rotate>"))
        self.assertTrue(is_vertical_typewriter_junk("<rotate=90>気</rotate><rotate=90>持</rotate>"))
        self.assertFalse(is_vertical_typewriter_junk("<rotate=90>それ以上近寄らないでください。</rotate>"))
        self.assertFalse(is_vertical_typewriter_junk("気持ちが悪いですね…"))


if __name__ == "__main__":
    unittest.main()
