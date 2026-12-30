"""Engine adapters and multi-engine detector."""

from loka.adapters.base import EngineAdapter
from loka.adapters.detector import detect_game, get_adapter
from loka.adapters.renpy import RenpyAdapter
from loka.adapters.rpgm_mv import RpgmMvAdapter
from loka.adapters.rpgm_mz import RpgmMzAdapter
from loka.adapters.unity_il2cpp import UnityIl2CppAdapter
from loka.adapters.unity_mono import UnityMonoAdapter

__all__ = [
    "EngineAdapter",
    "RenpyAdapter",
    "RpgmMvAdapter",
    "RpgmMzAdapter",
    "UnityIl2CppAdapter",
    "UnityMonoAdapter",
    "detect_game",
    "get_adapter",
]
