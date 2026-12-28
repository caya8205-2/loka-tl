"""Abstract contract for game engine adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from loka.core.models import DetectionResult, ExtractedOccurrence


class EngineAdapter(ABC):
    """Uniform interface implemented by each supported game engine adapter."""

    engine_id: str
    display_name: str

    @abstractmethod
    def detect(self, game_dir: Path | str) -> DetectionResult | None:
        """Return a DetectionResult if *game_dir* matches this engine, else None."""

    @abstractmethod
    def extract(
        self,
        game_dir: Path | str,
        source_lang: str = "ja",
    ) -> list[ExtractedOccurrence]:
        """Extract ordered translatable occurrences from *game_dir*."""

    @abstractmethod
    def stage_patch(
        self,
        game_dir: Path | str,
        translations: Mapping[str, str],
        staging_dir: Path | str,
        source_lang: str = "ja",
        backup_dir: Path | str | None = None,
        **options: Any,
    ) -> dict[str, Any]:
        """Write patched files into *staging_dir* without modifying *game_dir*."""

    @abstractmethod
    def generate_readme(self, project_name: str, stats: Mapping[str, Any]) -> str:
        """Return Markdown README content for distributable patch archives."""
