"""Unity (IL2CPP) runtime plugin adapter using a native Windows x64 version.dll proxy."""

from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from loka.adapters.base import EngineAdapter
from loka.adapters.unity_extractor import (
    extract_unity_assets,
    find_unity_data_dir,
    is_vertical_typewriter_junk,
)
from loka.adapters.unity_mono import read_pe_arch, sync_unity_runtime_captures
from loka.core.db import ProjectDB
from loka.core.models import DetectionResult, ExtractedOccurrence
from loka.core.text import normalize_source

_RUNTIME_DIR = Path(__file__).resolve().parent.parent / "runtime_assets" / "unity_il2cpp"
_PROXY_DLL_X64 = _RUNTIME_DIR / "version.dll"
_IL2CPP_META_MAGIC = b"\xaf\x1b\xb1\xfa"


def _inspect_metadata_encrypted(data_dir: Path | None) -> tuple[bool, bool]:
    if data_dir is None:
        return False, False
    meta = data_dir / "il2cpp_data" / "Metadata" / "global-metadata.dat"
    if not meta.is_file():
        return False, False
    try:
        with meta.open("rb") as fh:
            head = fh.read(4)
        return True, len(head) == 4 and head != _IL2CPP_META_MAGIC
    except OSError:
        return True, False


class UnityIl2CppAdapter(EngineAdapter):
    engine_id = "unity_il2cpp"
    display_name = "Unity (IL2CPP)"

    def detect(self, game_dir: Path | str) -> DetectionResult | None:
        root = Path(game_dir).resolve()
        unity_player = root / "UnityPlayer.dll"
        game_assembly = root / "GameAssembly.dll"
        data_dir = find_unity_data_dir(root)
        if not unity_player.is_file() and data_dir is None:
            return None

        has_il2cpp_dir = data_dir is not None and (data_dir / "il2cpp_data").is_dir()
        if not game_assembly.is_file() and not has_il2cpp_dir:
            return None

        arch = read_pe_arch(game_assembly) if game_assembly.is_file() else "unknown"
        if arch == "unknown" and unity_player.is_file():
            arch = read_pe_arch(unity_player)

        has_metadata, metadata_encrypted = _inspect_metadata_encrypted(data_dir)
        is_x64 = arch == "x64"
        details: dict[str, Any] = {
            "arch": arch,
            "data_dir": data_dir.name if data_dir else None,
            "has_game_assembly": game_assembly.is_file(),
            "has_metadata": has_metadata,
            "metadata_encrypted": metadata_encrypted,
            "has_version_proxy": (root / "version.dll").is_file(),
        }
        if not is_x64:
            details["note"] = (
                f"Unity IL2CPP ({arch}) is not supported yet; currently only 64-bit (x64) IL2CPP games are supported."
            )

        return DetectionResult(
            engine_id=self.engine_id,
            display_name=self.display_name,
            game_dir=str(root),
            supported=is_x64,
            mode="runtime_plugin" if is_x64 else "unsupported",
            details=details,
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
        dump_asset_bundles: bool = False,
        **options: Any,
    ) -> dict[str, Any]:
        det = self.detect(game_dir)
        if det is None or not det.supported:
            arch = det.details.get("arch", "unknown") if det else "unknown"
            raise ValueError(f"Not a supported 64-bit Unity (IL2CPP) game folder (arch={arch}): {game_dir}")

        if not _PROXY_DLL_X64.is_file():
            raise FileNotFoundError(f"Missing bundled IL2CPP runtime proxy: {_PROXY_DLL_X64}")

        game_root = Path(game_dir).resolve()
        stage_root = Path(staging_dir).resolve()
        tr_out = stage_root / "Translator"
        tr_out.mkdir(parents=True, exist_ok=True)

        files_written = 0

        # 1. Native version.dll proxy at game root (loaded automatically by UnityPlayer.dll)
        shutil.copy2(_PROXY_DLL_X64, stage_root / "version.dll")
        files_written += 1

        # 2. Translator/config.json (shared schema with unity_mono)
        cfg = {
            "sourceLanguage": source_lang,
            "targetLanguage": target_lang,
            "onlineFallback": bool(online_fallback),
            "bridgeUrl": str(bridge_url or "").strip(),
            "dumpAssetBundles": bool(dump_asset_bundles),
        }
        (tr_out / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        files_written += 1

        # 3. Merge existing game dictionary underneath SQLite translations (SQLite wins)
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
            "plugin_mode": "il2cpp_native_proxy",
            "bridge_url": cfg["bridgeUrl"],
            "target_lang": target_lang,
            "online_fallback": bool(online_fallback),
            "dump_asset_bundles": bool(dump_asset_bundles),
        }

    def sync_runtime_captures(
        self,
        game_dir: Path | str,
        db: ProjectDB,
        project_id: int,
    ) -> dict[str, int]:
        return sync_unity_runtime_captures(game_dir, db, project_id, engine_id=self.engine_id)

    def generate_readme(self, project_name: str, stats: Mapping[str, Any]) -> str:
        return (
            f"# {project_name} - Runtime Translation Plugin (IL2CPP)\n\n"
            f"Generated by **loka-tl** for 64-bit Unity (IL2CPP) using a native `version.dll` proxy.\n"
            f"No original game files are modified.\n\n"
            f"## Summary\n\n"
            f"- Plugin mode: {stats.get('plugin_mode', 'il2cpp_native_proxy')}\n"
            f"- Dictionary entries: {stats.get('entries_exported', 0)}\n"
            f"- Target language: {stats.get('target_lang', 'en')}\n"
            f"- Online fallback: {stats.get('online_fallback', True)}\n\n"
            f"## Install\n\n"
            f"Extract all files into the game folder (next to `UnityPlayer.dll` and `GameAssembly.dll`).\n\n"
            f"## Uninstall\n\n"
            f"Delete `version.dll` and the `Translator/` folder.\n"
        )
