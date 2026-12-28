"""Shared data models and status constants."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

STATUS_PENDING = "pending"
STATUS_MTL_DONE = "mtl_done"
STATUS_AI_REVIEWED = "ai_reviewed"
STATUS_MANUAL_EDITED = "manual_edited"
STATUS_FLAGGED = "flagged"
STATUS_FAILED = "failed"

VALID_STATUSES = frozenset(
    {
        STATUS_PENDING,
        STATUS_MTL_DONE,
        STATUS_AI_REVIEWED,
        STATUS_MANUAL_EDITED,
        STATUS_FLAGGED,
        STATUS_FAILED,
    }
)


@dataclass(slots=True)
class DetectionResult:
    engine_id: str
    display_name: str
    game_dir: str
    supported: bool
    mode: str  # "direct_patch" | "runtime_plugin" | "unsupported"
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ExtractedOccurrence:
    source_text: str
    context_file: str
    context_key: str
    order_index: int
    category: str = "dialog"
    speaker: str = ""
    raw_text: str = ""

    def __post_init__(self) -> None:
        if not self.raw_text:
            self.raw_text = self.source_text


@dataclass(slots=True)
class TranslationUnit:
    id: int
    project_id: int
    source_hash: str
    source_text: str
    masked_source: str
    tags: list[str] = field(default_factory=list)
    mtl_text: str = ""
    ai_text: str = ""
    final_text: str = ""
    status: str = STATUS_PENDING
    error_note: str = ""
    created_at: str = ""
    updated_at: str = ""

    @property
    def effective_text(self) -> str:
        if self.status == STATUS_FLAGGED:
            return ""
        for candidate in (self.final_text, self.ai_text, self.mtl_text):
            if candidate:
                return candidate
        return ""


@dataclass(slots=True)
class GlossaryEntry:
    id: int
    project_id: int
    source_term: str
    target_term: str
    category: str = "term"
    pronoun: str = ""
    notes: str = ""
