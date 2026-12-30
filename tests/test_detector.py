import struct
import tempfile
import unittest
from pathlib import Path

from loka.adapters.detector import detect_game


def _make_fake_pe(path: Path, machine: int) -> None:
    """Create a minimal file carrying a valid DOS/PE COFF machine field."""
    pe_offset = 0x80
    buf = bytearray(pe_offset + 16)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, pe_offset)
    buf[pe_offset : pe_offset + 4] = b"PE\x00\x00"
    struct.pack_into("<H", buf, pe_offset + 4, machine)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(buf))


class TestDetector(unittest.TestCase):
    def test_detect_rpgm_mv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "www" / "data").mkdir(parents=True)
            (root / "www" / "data" / "System.json").write_text("{}", encoding="utf-8")
            (root / "www" / "data" / "Map001.json").write_text("{}", encoding="utf-8")
            (root / "www" / "js").mkdir(parents=True)
            (root / "www" / "js" / "plugins.js").write_text("var $plugins = [];", encoding="utf-8")
            (root / "package.json").write_text("{}", encoding="utf-8")
            (root / "Game.exe").write_bytes(b"")

            res = detect_game(root)
            self.assertEqual(res.engine_id, "rpgm_mv")
            self.assertTrue(res.supported)
            self.assertEqual(res.mode, "direct_patch")
            self.assertEqual(res.details["map_count"], 1)
            self.assertTrue(res.details["has_plugins_js"])

    def test_detect_rpgm_mz(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir(parents=True)
            (root / "data" / "System.json").write_text("{}", encoding="utf-8")
            (root / "js").mkdir(parents=True)
            (root / "js" / "rmmz_core.js").write_text("", encoding="utf-8")

            res = detect_game(root)
            self.assertEqual(res.engine_id, "rpgm_mz")
            self.assertTrue(res.supported)

    def test_detect_unity_mono_x64_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_fake_pe(root / "UnityPlayer.dll", 0x8664)
            managed = root / "Sample_Data" / "Managed"
            managed.mkdir(parents=True)
            (managed / "Assembly-CSharp.dll").write_bytes(b"")
            (managed / "Unity.TextMeshPro.dll").write_bytes(b"")
            (managed / "Newtonsoft.Json.dll").write_bytes(b"")

            res = detect_game(root)
            self.assertEqual(res.engine_id, "unity_mono")
            self.assertTrue(res.supported)
            self.assertEqual(res.mode, "runtime_plugin")
            self.assertEqual(res.details["arch"], "x64")
            self.assertTrue(res.details["has_tmp"])
            self.assertTrue(res.details["has_newtonsoft"])

    def test_detect_unity_il2cpp_x64_supported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_fake_pe(root / "UnityPlayer.dll", 0x8664)
            _make_fake_pe(root / "GameAssembly.dll", 0x8664)
            meta_dir = root / "Sample_Data" / "il2cpp_data" / "Metadata"
            meta_dir.mkdir(parents=True)
            (meta_dir / "global-metadata.dat").write_bytes(b"\x1b\x81\xe1\x1f" + b"\x00" * 16)

            res = detect_game(root)
            self.assertEqual(res.engine_id, "unity_il2cpp")
            self.assertTrue(res.supported)
            self.assertEqual(res.mode, "runtime_plugin")
            self.assertEqual(res.details["arch"], "x64")
            self.assertTrue(res.details["has_metadata"])
            self.assertTrue(res.details["metadata_encrypted"])

    def test_detect_unity_il2cpp_x86_unsupported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_fake_pe(root / "UnityPlayer.dll", 0x014C)
            (root / "GameAssembly.dll").write_bytes(b"")
            (root / "Sample_Data" / "il2cpp_data").mkdir(parents=True)

            res = detect_game(root)
            self.assertEqual(res.engine_id, "unity_il2cpp")
            self.assertFalse(res.supported)
            self.assertEqual(res.mode, "unsupported")
            self.assertEqual(res.details["arch"], "x86")

    def test_detect_renpy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "renpy").mkdir()
            (root / "game").mkdir()
            (root / "game" / "script.rpy").write_text("", encoding="utf-8")

            res = detect_game(root)
            self.assertEqual(res.engine_id, "renpy")
            self.assertTrue(res.supported)
            self.assertEqual(res.details["rpy_files"], 1)

    def test_detect_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = detect_game(tmp)
            self.assertEqual(res.engine_id, "unknown")
            self.assertFalse(res.supported)


if __name__ == "__main__":
    unittest.main()
