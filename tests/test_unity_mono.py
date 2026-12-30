import json
import struct
import tempfile
import unittest
import urllib.request
import zipfile
from pathlib import Path

from loka.adapters.detector import detect_game
from loka.adapters.unity_extractor import (
    extract_aligned_utf8_strings,
    extract_mono_user_strings,
    extract_unity_assets,
)
from loka.adapters.unity_mono import UnityMonoAdapter
from loka.bridge.server import RuntimeBridgeServer
from loka.core.backup import BackupManager
from loka.core.db import ProjectDB
from loka.core.models import (
    STATUS_AI_REVIEWED,
    STATUS_MANUAL_EDITED,
    STATUS_MTL_DONE,
)
from loka.core.packager import package_zip
from loka.translators.base import BaseTranslator


def _pack_unity_str(text: str) -> bytes:
    raw = text.encode("utf-8")
    pad = ((len(raw) + 3) & ~3) - len(raw)
    return struct.pack("<I", len(raw)) + raw + (b"\x00" * pad)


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
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def translate_batch(
        self,
        texts: list[str],
        source_lang: str = "ja",
        target_lang: str = "en",
    ) -> list[str | None]:
        self.calls.append(list(texts))
        return [f"EN:{t}" for t in texts]


class TestUnityMono(unittest.TestCase):
    def test_extract_aligned_utf8_strings_filters_noise(self) -> None:
        tmp_kinsoku = (
            ")]} )》〉」』】〕〗〞’”｠»ヽヾーァィゥェォッャュョヮヵヶぁぃぅぇぉっゃゅょゎヵヶ"
            "ㇰㇱㇲㇳㇴㇵㇶㇷㇸㇹㇺㇻㇼㇽㇾㇿ々〻‐゠–〜?!‼⁇⁈⁉・、%,.;:。！？]）:;=}¢°”‡°C〆%, ."
        )
        blob = b"".join(
            [
                b"\x00\x00\x00\x00",
                _pack_unity_str("はじまりの森"),
                _pack_unity_str("Assets/Textures/森.png"),
                _pack_unity_str("せーぶ/せーぶふぁいる.es3"),
                _pack_unity_str("save/slot1.sav"),
                _pack_unity_str(tmp_kinsoku),
                _pack_unity_str("。、！？…‥（）「」『』【】・！"),
                _pack_unity_str("こんにちは\x01世界"),
                _pack_unity_str("ん、ん、ん、ん、ん、ん！"),
                _pack_unity_str("あっ、ちょっと待って！"),
                _pack_unity_str("選択肢A"),
            ]
        )
        found = extract_aligned_utf8_strings(blob, source_lang="ja")
        self.assertEqual(found, ["はじまりの森", "ん、ん、ん、ん、ん、ん！", "あっ、ちょっと待って！", "選択肢A"])

    def test_extract_streaming_xml_tsv_yaml_and_safe_empty_dll(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = Path(tmp) / "game"
            data_dir = game_dir / "Demo_Data"
            sa_dir = data_dir / "StreamingAssets"
            managed = data_dir / "Managed"
            sa_dir.mkdir(parents=True)
            managed.mkdir(parents=True)
            (managed / "Assembly-CSharp.dll").write_bytes(b"not-a-pe")
            (sa_dir / "dialog.xml").write_text(
                '<dialog><line speaker="ルナ">おはようございます</line></dialog>',
                encoding="utf-8",
            )
            (sa_dir / "table.tsv").write_text("id\ttext\n1\t秘密のノート\n", encoding="utf-8")
            (sa_dir / "labels.yaml").write_text("title: タイトル画面\n", encoding="utf-8")

            self.assertEqual(extract_mono_user_strings(data_dir, source_lang="ja"), [])
            occs = extract_unity_assets(game_dir, source_lang="ja")
            texts = {o.source_text for o in occs}
            self.assertIn("ルナ", texts)
            self.assertIn("おはようございます", texts)
            self.assertIn("秘密のノート", texts)
            self.assertIn("タイトル画面", texts)

    def test_unity_mono_e2e_stage_sync_export_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir = root / "game"
            proj_dir = root / "workspace" / "unity_demo"
            staging_dir = proj_dir / "staging"
            backup_dir = proj_dir / "backup"

            _make_fake_pe(game_dir / "UnityPlayer.dll", 0x8664)
            managed = game_dir / "Demo_Data" / "Managed"
            managed.mkdir(parents=True)
            (managed / "Assembly-CSharp.dll").write_bytes(b"")
            (managed / "Unity.TextMeshPro.dll").write_bytes(b"")

            sa_dir = game_dir / "Demo_Data" / "StreamingAssets"
            sa_dir.mkdir(parents=True)
            (sa_dir / "dialogue.json").write_text(
                json.dumps({"intro": "ようこそ！", "count": "{0}回"}, ensure_ascii=False),
                encoding="utf-8",
            )
            tr_dir = game_dir / "Translator"
            tr_dir.mkdir(parents=True)
            (tr_dir / "missing.log").write_text("新しいセリフ\n", encoding="utf-8")

            det = detect_game(game_dir)
            self.assertEqual(det.engine_id, "unity_mono")
            self.assertTrue(det.supported)
            self.assertEqual(det.mode, "runtime_plugin")
            self.assertEqual(det.details["arch"], "x64")
            self.assertTrue(det.details["has_tmp"])
            self.assertFalse(det.details["has_newtonsoft"])

            adapter = UnityMonoAdapter()
            occs = adapter.extract(game_dir, source_lang="ja")
            src_set = {o.source_text for o in occs}
            self.assertIn("ようこそ！", src_set)
            self.assertIn("{0}回", src_set)
            self.assertIn("新しいセリフ", src_set)

            proj_dir.mkdir(parents=True)
            with ProjectDB(proj_dir / "project.db") as db:
                pid = db.create_or_update_project(
                    name="Unity Demo",
                    game_path=game_dir,
                    engine_type="unity_mono",
                    source_lang="ja",
                    target_lang="en",
                    mode="runtime_plugin",
                )
                db.upsert_extracted(pid, occs, engine_type="unity_mono")
                units = db.get_pending_units(pid)
                by_src = {u.source_text: u for u in units}
                db.save_mtl_results(
                    pid,
                    [
                        {"unit_id": by_src["ようこそ！"].id, "mtl_text": "Welcome!", "status": STATUS_MTL_DONE},
                        {"unit_id": by_src["{0}回"].id, "mtl_text": "{0} times", "status": STATUS_MTL_DONE},
                    ],
                )
                db.save_ai_edits(
                    pid,
                    [{"unit_id": by_src["ようこそ！"].id, "text": "Welcome, traveler!"}],
                    engine_type="unity_mono",
                )
                db.set_manual_edit(pid, by_src["{0}回"].id, "{0}x")

                stage_stats = adapter.stage_patch(
                    game_dir,
                    db.get_effective_map(pid),
                    staging_dir,
                    source_lang="ja",
                    target_lang="en",
                    online_fallback=True,
                    bridge_url="http://127.0.0.1:17654",
                )
                self.assertEqual(stage_stats["plugin_mode"], "prebuilt")
                self.assertTrue(stage_stats["newtonsoft_bundled"])
                self.assertEqual(stage_stats["entries_exported"], 2)

                BackupManager.install_from_staging(game_dir, staging_dir, backup_dir)
                self.assertTrue((game_dir / "winhttp.dll").is_file())
                self.assertTrue((game_dir / "doorstop_config.ini").is_file())
                self.assertTrue((game_dir / "Translator" / "LokaUnityTranslator.dll").is_file())
                self.assertTrue((game_dir / "Translator" / "Newtonsoft.Json.dll").is_file())

                cfg = json.loads((game_dir / "Translator" / "config.json").read_text(encoding="utf-8"))
                self.assertEqual(cfg["bridgeUrl"], "http://127.0.0.1:17654")
                self.assertEqual(cfg["targetLanguage"], "en")

                # Simulate game capturing one new string + online MT result
                (game_dir / "Translator" / "translations_en.json").write_text(
                    json.dumps(
                        {
                            "ようこそ！": "Overwrite attempt",
                            "{0}回": "{0} tries",
                            "新しいセリフ": "New line",
                            "戦闘開始": "Battle Start",
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                sync_stats = adapter.sync_runtime_captures(game_dir, db, pid)
                self.assertEqual(sync_stats["added_units"], 1)
                self.assertEqual(sync_stats["imported_mtl"], 2)

                refreshed = db.get_units_by_ids(pid, [by_src["ようこそ！"].id, by_src["{0}回"].id])
                # AI and manual edits must NOT be clobbered by runtime sync
                self.assertEqual(refreshed[by_src["ようこそ！"].id].status, STATUS_AI_REVIEWED)
                self.assertEqual(refreshed[by_src["ようこそ！"].id].ai_text, "Welcome, traveler!")
                self.assertEqual(refreshed[by_src["{0}回"].id].status, STATUS_MANUAL_EDITED)
                self.assertEqual(refreshed[by_src["{0}回"].id].final_text, "{0}x")

                readme = adapter.generate_readme("Unity Demo", stage_stats)
                zip_path = package_zip(staging_dir, proj_dir / "dist" / "unity-demo.zip", readme_text=readme)
                with zipfile.ZipFile(zip_path, "r") as zf:
                    names = set(zf.namelist())
                    self.assertIn("README.md", names)
                    self.assertIn("winhttp.dll", names)
                    self.assertIn("Translator/LokaUnityTranslator.dll", names)

                BackupManager.restore_backup(game_dir, backup_dir)
                self.assertFalse((game_dir / "winhttp.dll").exists())
                self.assertFalse((game_dir / "Translator" / "LokaUnityTranslator.dll").exists())

    def test_runtime_bridge_cache_and_translate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir = Path(tmp) / "proj"
            proj_dir.mkdir()
            with ProjectDB(proj_dir / "project.db") as db:
                db.create_or_update_project(
                    name="Bridge Demo",
                    game_path=tmp,
                    engine_type="unity_mono",
                    source_lang="ja",
                    target_lang="en",
                )
            fake = _FakeTranslator()
            bridge = RuntimeBridgeServer(proj_dir, host="127.0.0.1", port=0, translator=fake)
            url = bridge.start_background()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(f"{url}/api/runtime/health", timeout=5) as resp:
                    health = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(health["status"], "ok")

                def post_tr(text: str) -> dict:
                    req = urllib.request.Request(
                        f"{url}/api/runtime/translate",
                        data=json.dumps({"text": text, "online_fallback": True}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with opener.open(req, timeout=5) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                first = post_tr("{0}個の薬草")
                self.assertFalse(first["cached"])
                self.assertEqual(first["translated"], "EN:{0}個の薬草")
                self.assertEqual(len(fake.calls), 1)

                second = post_tr("{0}個の薬草")
                self.assertTrue(second["cached"])
                self.assertEqual(second["translated"], first["translated"])
                self.assertEqual(len(fake.calls), 1)
            finally:
                bridge.stop()


if __name__ == "__main__":
    unittest.main()
