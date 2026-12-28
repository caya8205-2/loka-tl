"""Read-only game engine detector and adapter registry."""

from __future__ import annotations

import struct
from pathlib import Path

from loka.adapters.base import EngineAdapter
from loka.adapters.renpy import RenpyAdapter
from loka.adapters.rpgm_mv import RpgmMvAdapter
from loka.adapters.rpgm_mz import RpgmMzAdapter
from loka.adapters.unity_mono import UnityMonoAdapter, read_pe_arch
from loka.core.models import DetectionResult

_ADAPTERS: dict[str, EngineAdapter] = {
    "rpgm_mv": RpgmMvAdapter(),
    "rpgm_mz": RpgmMzAdapter(),
    "unity_mono": UnityMonoAdapter(),
    "renpy": RenpyAdapter(),
}


def get_adapter(engine_id: str) -> EngineAdapter | None:
    """Return the registered adapter instance for *engine_id*, or None."""
    return _ADAPTERS.get(engine_id)


def _find_unity_data_dir(game_root: Path) -> Path | None:
    try:
        candidates = sorted(
            p for p in game_root.iterdir() if p.is_dir() and p.name.endswith("_Data")
        )
    except OSError:
        return None
    for cand in candidates:
        if (cand / "Managed").is_dir() or (cand / "il2cpp_data").is_dir() or (cand / "globalgamemanagers").is_file():
            return cand
    return candidates[0] if candidates else None


def _detect_unity(game_root: Path) -> DetectionResult | None:
    unity_player = game_root / "UnityPlayer.dll"
    data_dir = _find_unity_data_dir(game_root)
    if not unity_player.is_file() and data_dir is None:
        return None

    arch = read_pe_arch(unity_player) if unity_player.is_file() else "unknown"
    game_assembly = game_root / "GameAssembly.dll"

    if game_assembly.is_file() or (data_dir is not None and (data_dir / "il2cpp_data").is_dir()):
        return DetectionResult(
            engine_id="unity_il2cpp",
            display_name="Unity (IL2CPP)",
            game_dir=str(game_root),
            supported=False,
            mode="unsupported",
            details={
                "arch": arch,
                "data_dir": data_dir.name if data_dir else None,
                "has_game_assembly": game_assembly.is_file(),
                "note": "Unity IL2CPP support is planned for M5.",
            },
        )

    return None


def detect_game(game_dir: Path | str) -> DetectionResult:
    """Inspect *game_dir* (read-only) and return engine detection metadata."""
    game_root = Path(game_dir).resolve()
    if not game_root.is_dir():
        raise FileNotFoundError(f"Game directory not found: {game_root}")

    for adapter in _ADAPTERS.values():
        res = adapter.detect(game_root)
        if res is not None:
            return res

    res = _detect_unity(game_root)
    if res is not None:
        return res

    return DetectionResult(
        engine_id="unknown",
        display_name="Unknown Engine",
        game_dir=str(game_root),
        supported=False,
        mode="unsupported",
        details={},
    )
