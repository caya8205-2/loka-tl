"""Unity (Mono) runtime plugin adapter using Doorstop + Harmony."""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from loka.adapters.base import EngineAdapter
from loka.adapters.unity_extractor import (
    extract_dumped_bundles,
    extract_unity_assets,
    find_unity_data_dir,
    is_vertical_typewriter_junk,
)
from loka.core.db import ProjectDB
from loka.core.masking import validate_unmasked_tags
from loka.core.models import (
    STATUS_FLAGGED,
    STATUS_MTL_DONE,
    STATUS_PENDING,
    DetectionResult,
    ExtractedOccurrence,
)
from loka.core.text import has_translatable_text, hash_source, normalize_source

_PE_MACHINE_MAP = {
    0x8664: "x64",
    0x014C: "x86",
    0xAA64: "arm64",
}

_RUNTIME_DIR = Path(__file__).resolve().parent.parent / "runtime_assets" / "unity_mono"
_DEPS_DIR = _RUNTIME_DIR / "deps"
_PREBUILT_DLL = _RUNTIME_DIR / "LokaUnityTranslator.dll"
_PLUGIN_SOURCE = _RUNTIME_DIR / "LokaUnityTranslator.cs"

_BASE_RUNTIME_DEPS = (
    "0Harmony.dll",
    "MonoMod.RuntimeDetour.dll",
    "MonoMod.Utils.dll",
    "Mono.Cecil.dll",
)

_DOORSTOP_CONFIG = """[General]
enabled = true
target_assembly = Translator\\LokaUnityTranslator.dll
redirect_output_log = false
boot_config_override =
ignore_disable_switch = false

[UnityMono]
dll_search_path_override = "Translator"
debug_enabled = false
debug_address = 127.0.0.1:10000
debug_suspend = false
"""


def read_pe_arch(path: Path) -> str:
    """Read PE COFF machine field from a Windows executable or DLL."""
    try:
        with path.open("rb") as fh:
            dos = fh.read(64)
            if len(dos) < 64 or dos[:2] != b"MZ":
                return "unknown"
            pe_offset = struct.unpack_from("<I", dos, 0x3C)[0]
            fh.seek(pe_offset)
            header = fh.read(6)
            if len(header) < 6 or header[:4] != b"PE\x00\x00":
                return "unknown"
            machine = struct.unpack_from("<H", header, 4)[0]
            return _PE_MACHINE_MAP.get(machine, f"0x{machine:04x}")
    except OSError:
        return "unknown"


def find_roslyn_csc() -> Path | None:
    """Locate Roslyn `csc.dll` via `dotnet --list-sdks`."""
    try:
        proc = subprocess.run(
            ["dotnet", "--list-sdks"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None

    candidates: list[tuple[tuple[int, ...], Path]] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line or "[" not in line or not line.endswith("]"):
            continue
        ver_str, rest = line.split("[", 1)
        sdk_root = Path(rest[:-1].strip())
        ver = ver_str.strip()
        csc = sdk_root / ver / "Roslyn" / "bincore" / "csc.dll"
        if csc.is_file():
            key = tuple(int(p) for p in ver.split(".") if p.isdigit())
            candidates.append((key, csc))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def compile_plugin_roslyn(game_dir: Path | str, output_dll: Path | str) -> Path:
    """Fallback compiler invoking Roslyn `csc.dll` against target game's Managed BCL."""
    csc = find_roslyn_csc()
    if csc is None:
        raise RuntimeError("Roslyn csc.dll not found. Install .NET SDK or use prebuilt DLL.")
    game_root = Path(game_dir).resolve()
    data_dir = find_unity_data_dir(game_root)
    if data_dir is None:
        raise FileNotFoundError(f"Unity *_Data folder not found in {game_root}")
    managed = data_dir / "Managed"
    out_path = Path(output_dll).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    refs = []
    for dll_name in ("mscorlib.dll", "System.dll", "System.Core.dll", "netstandard.dll"):
        p = managed / dll_name
        if p.is_file():
            refs.append(f"-r:{p}")
    harmony_dll = _DEPS_DIR / "0Harmony.dll"
    if not harmony_dll.is_file():
        raise FileNotFoundError(f"Missing bundled dependency: {harmony_dll}")
    refs.append(f"-r:{harmony_dll}")

    ns_game = managed / "Newtonsoft.Json.dll"
    ns_bundled = _DEPS_DIR / "Newtonsoft.Json.dll"
    ns_ref = ns_game if ns_game.is_file() else ns_bundled
    if not ns_ref.is_file():
        raise FileNotFoundError("Newtonsoft.Json.dll not found in game or bundled deps.")
    refs.append(f"-r:{ns_ref}")

    cmd = [
        "dotnet",
        str(csc),
        "-nologo",
        "-nostdlib",
        "-target:library",
        "-langversion:latest",
        f"-out:{out_path}",
        *refs,
        str(_PLUGIN_SOURCE),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Roslyn compile failed:\n{proc.stdout}\n{proc.stderr}")
    return out_path


def sync_unity_runtime_captures(
    game_dir: Path | str,
    db: ProjectDB,
    project_id: int,
    *,
    engine_id: str = "unity_mono",
) -> dict[str, int]:
    """Import `Translator/missing.log` and `translations_<lang>.json` into SQLite."""
    project = db.get_project(project_id)
    source_lang = project["source_lang"]
    target_lang = project["target_lang"]
    tr_dir = Path(game_dir).resolve() / "Translator"

    captured_texts: list[str] = []
    seen: set[str] = set()
    dict_map: dict[str, str] = {}

    missing_log = tr_dir / "missing.log"
    if missing_log.is_file():
        for line in missing_log.read_text(encoding="utf-8-sig").splitlines():
            src = normalize_source(line.replace("\\n", "\n").strip())
            if (
                src
                and not is_vertical_typewriter_junk(src)
                and has_translatable_text(src, source_lang)
                and src not in seen
            ):
                seen.add(src)
                captured_texts.append(src)

    dict_path = tr_dir / f"translations_{target_lang}.json"
    if dict_path.is_file():
        raw = json.loads(dict_path.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            for k, v in raw.items():
                if not isinstance(k, str):
                    continue
                src = normalize_source(k)
                if is_vertical_typewriter_junk(src) or not has_translatable_text(src, source_lang):
                    continue
                if isinstance(v, str) and v:
                    dict_map[src] = v
                if src not in seen:
                    seen.add(src)
                    captured_texts.append(src)

    occs = [
        ExtractedOccurrence(
            source_text=src,
            context_file="UnityRuntime",
            context_key=f"runtime[{idx}]",
            order_index=idx,
            category="runtime_capture",
        )
        for idx, src in enumerate(captured_texts)
    ]
    dumped_occs, dumped_bundles = extract_dumped_bundles(game_dir, source_lang=source_lang)
    occs.extend(dumped_occs)
    add_stats = db.add_runtime_occurrences(project_id, occs, engine_type=engine_id)

    # Import dictionary translations only for still-pending units (never clobber AI/manual).
    pending = db.get_pending_units(project_id)
    mtl_rows = []
    flagged = 0
    for unit in pending:
        val = dict_map.get(unit.source_text)
        if not val:
            continue
        errs = validate_unmasked_tags(val, unit.tags, engine=engine_id)
        if errs:
            mtl_rows.append(
                {
                    "unit_id": unit.id,
                    "mtl_text": val,
                    "status": STATUS_FLAGGED,
                    "error_note": "; ".join(errs),
                }
            )
            flagged += 1
        else:
            mtl_rows.append(
                {
                    "unit_id": unit.id,
                    "mtl_text": val,
                    "status": STATUS_MTL_DONE,
                    "error_note": "",
                }
            )

    imported_mtl = db.save_mtl_results(project_id, mtl_rows)
    return {
        "added_units": add_stats["added_units"],
        "added_occurrences": add_stats["added_occurrences"],
        "imported_mtl": imported_mtl - flagged,
        "flagged": flagged,
        "dumped_bundles": dumped_bundles,
    }


class UnityMonoAdapter(EngineAdapter):
    engine_id = "unity_mono"
    display_name = "Unity (Mono)"

    def detect(self, game_dir: Path | str) -> DetectionResult | None:
        root = Path(game_dir).resolve()
        unity_player = root / "UnityPlayer.dll"
        data_dir = find_unity_data_dir(root)
        if not unity_player.is_file() and data_dir is None:
            return None
        if (root / "GameAssembly.dll").is_file() or (data_dir is not None and (data_dir / "il2cpp_data").is_dir()):
            return None
        managed_dir = data_dir / "Managed" if data_dir is not None else None
        if managed_dir is None or not (managed_dir / "Assembly-CSharp.dll").is_file():
            return None
        return DetectionResult(
            engine_id=self.engine_id,
            display_name=self.display_name,
            game_dir=str(root),
            supported=True,
            mode="runtime_plugin",
            details={
                "arch": read_pe_arch(unity_player) if unity_player.is_file() else "unknown",
                "data_dir": data_dir.name if data_dir else None,
                "managed_dir": str(managed_dir),
                "has_tmp": (managed_dir / "Unity.TextMeshPro.dll").is_file(),
                "has_newtonsoft": (managed_dir / "Newtonsoft.Json.dll").is_file(),
                "has_doorstop": (root / "winhttp.dll").is_file()
                and (root / "doorstop_config.ini").is_file(),
            },
        )

    def extract(
        self,
        game_dir: Path | str,
        source_lang: str = "ja",
    ) -> list[ExtractedOccurrence]:
        return extract_unity_assets(game_dir, source_lang=source_lang, include_runtime_files=True)

    def stage_patch(
        self,
        game_dir: Path | str,
        translations: Mapping[str, str],
        staging_dir: Path | str,
        source_lang: str = "ja",
        backup_dir: Path | str | None = None,
        target_lang: str = "en",
        online_fallback: bool = True,
        bridge_url: str = "",
        compile_fallback: bool = False,
        **options: Any,
    ) -> dict[str, Any]:
        det = self.detect(game_dir)
        if det is None:
            raise ValueError(f"Not a supported Unity (Mono) game folder: {game_dir}")

        game_root = Path(game_dir).resolve()
        stage_root = Path(staging_dir).resolve()
        tr_out = stage_root / "Translator"
        tr_out.mkdir(parents=True, exist_ok=True)

        files_written = 0

        # 1. Doorstop loader at game root
        for fn in ("winhttp.dll", ".doorstop_version"):
            src = _DEPS_DIR / fn
            if not src.is_file():
                raise FileNotFoundError(f"Missing bundled Doorstop asset: {src}")
            shutil.copy2(src, stage_root / fn)
            files_written += 1

        (stage_root / "doorstop_config.ini").write_text(_DOORSTOP_CONFIG, encoding="utf-8", newline="\n")
        files_written += 1

        # 2. Harmony & MonoMod deps
        for fn in _BASE_RUNTIME_DEPS:
            src = _DEPS_DIR / fn
            if not src.is_file():
                raise FileNotFoundError(f"Missing bundled runtime dependency: {src}")
            shutil.copy2(src, tr_out / fn)
            files_written += 1

        newtonsoft_bundled = False
        if not det.details.get("has_newtonsoft"):
            ns_src = _DEPS_DIR / "Newtonsoft.Json.dll"
            if not ns_src.is_file():
                raise FileNotFoundError(f"Missing bundled dependency: {ns_src}")
            shutil.copy2(ns_src, tr_out / "Newtonsoft.Json.dll")
            files_written += 1
            newtonsoft_bundled = True

        # 3. Universal reflection DLL (default) or Roslyn dynamic compile fallback
        target_dll = tr_out / "LokaUnityTranslator.dll"
        if compile_fallback or not _PREBUILT_DLL.is_file():
            compile_plugin_roslyn(game_root, target_dll)
            plugin_mode = "roslyn_fallback"
        else:
            shutil.copy2(_PREBUILT_DLL, target_dll)
            plugin_mode = "prebuilt"
        files_written += 1

        # 4. config.json
        cfg = {
            "sourceLanguage": source_lang,
            "targetLanguage": target_lang,
            "onlineFallback": bool(online_fallback),
            "bridgeUrl": str(bridge_url or "").strip(),
        }
        (tr_out / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        files_written += 1

        # 5. Merge existing game dictionary underneath SQLite translations (SQLite wins)
        merged: dict[str, str] = {}
        dict_name = f"translations_{target_lang}.json"
        existing_sources = []
        if backup_dir is not None:
            existing_sources.append(Path(backup_dir).resolve() / "files" / "Translator" / dict_name)
        existing_sources.append(game_root / "Translator" / dict_name)
        for cand in existing_sources:
            if cand.is_file():
                try:
                    raw = json.loads(cand.read_text(encoding="utf-8-sig"))
                    if isinstance(raw, dict):
                        for k, v in raw.items():
                            if isinstance(k, str) and isinstance(v, str) and v and not is_vertical_typewriter_junk(k):
                                merged[normalize_source(k)] = v
                except (OSError, json.JSONDecodeError):
                    pass
                break

        for k, v in translations.items():
            if isinstance(k, str) and isinstance(v, str) and v:
                merged[normalize_source(k)] = v

        (tr_out / dict_name).write_text(
            json.dumps(merged, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        files_written += 1

        return {
            "files_written": files_written,
            "entries_exported": len(merged),
            "plugin_mode": plugin_mode,
            "newtonsoft_bundled": newtonsoft_bundled,
            "bridge_url": cfg["bridgeUrl"],
            "target_lang": target_lang,
            "online_fallback": bool(online_fallback),
        }

    def sync_runtime_captures(
        self,
        game_dir: Path | str,
        db: ProjectDB,
        project_id: int,
    ) -> dict[str, int]:
        """Import `Translator/missing.log` and `translations_<lang>.json` into SQLite."""
        return sync_unity_runtime_captures(game_dir, db, project_id, engine_id=self.engine_id)

    def generate_readme(self, project_name: str, stats: Mapping[str, Any]) -> str:
        return (
            f"# {project_name} - Runtime Translation Plugin\n\n"
            f"Generated by **loka-tl** for Unity (Mono) using Doorstop + Harmony.\n"
            f"No original game files are modified.\n\n"
            f"## Summary\n\n"
            f"- Plugin mode: {stats.get('plugin_mode', 'prebuilt')}\n"
            f"- Dictionary entries: {stats.get('entries_exported', 0)}\n"
            f"- Target language: {stats.get('target_lang', 'en')}\n"
            f"- Online fallback: {stats.get('online_fallback', True)}\n\n"
            f"## Install\n\n"
            f"Extract all files into the game folder (next to `UnityPlayer.dll` and the game `.exe`).\n\n"
            f"## Uninstall\n\n"
            f"Delete `winhttp.dll`, `doorstop_config.ini`, `.doorstop_version`, and the `Translator/` folder.\n\n"
            f"## Credits\n\n"
            f"- Unity Doorstop 4.6.0 (MIT)\n"
            f"- HarmonyX / MonoMod / Mono.Cecil (MIT)\n"
            f"- Newtonsoft.Json (MIT)\n"
        )
