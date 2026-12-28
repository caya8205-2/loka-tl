"""Abstract interface for Stage 1 translation backends."""

from __future__ import annotations

from abc import ABC, abstractmethod


class BaseTranslator(ABC):
    """Translates batches of plain or tag-masked strings."""

    @abstractmethod
    def translate_batch(
        self,
        texts: list[str],
        source_lang: str = "ja",
        target_lang: str = "en",
    ) -> list[str | None]:
        """Translate *texts* in order; return None for entries that failed."""
