"""Read-only game engine detector and adapter registry."""

from __future__ import annotations

import struct
from pathlib import Path

from loka.adapters.base import EngineAdapter
from loka.adapters.renpy import RenpyAdapter
from loka.adapters.rpgm_mv import RpgmMvAdapter
from loka.adapters.rpgm_mz import RpgmMzAdapter
from loka.adapters.unity_il2cpp import UnityIl2CppAdapter
from loka.adapters.unity_mono import UnityMonoAdapter
from loka.core.models import DetectionResult

_ADAPTERS: dict[str, EngineAdapter] = {
    "rpgm_mv": RpgmMvAdapter(),
    "rpgm_mz": RpgmMzAdapter(),
    "unity_mono": UnityMonoAdapter(),
    "unity_il2cpp": UnityIl2CppAdapter(),
    "renpy": RenpyAdapter(),
}


def get_adapter(engine_id: str) -> EngineAdapter | None:
    """Return the registered adapter instance for *engine_id*, or None."""
    return _ADAPTERS.get(engine_id)


def detect_game(game_dir: Path | str) -> DetectionResult:
    """Inspect *game_dir* (read-only) and return engine detection metadata."""
    game_root = Path(game_dir).resolve()
    if not game_root.is_dir():
        raise FileNotFoundError(f"Game directory not found: {game_root}")

    for adapter in _ADAPTERS.values():
        res = adapter.detect(game_root)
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
