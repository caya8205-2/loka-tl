"""Core layer for loka-tl."""

from loka.core.backup import BackupManager
from loka.core.db import ProjectDB
from loka.core.masking import MaskResult, mask_tags, unmask_tags, validate_unmasked_tags
from loka.core.models import (
    STATUS_AI_REVIEWED,
    STATUS_FAILED,
    STATUS_FLAGGED,
    STATUS_MANUAL_EDITED,
    STATUS_MTL_DONE,
    STATUS_PENDING,
    VALID_STATUSES,
    DetectionResult,
    ExtractedOccurrence,
    GlossaryEntry,
    TranslationUnit,
)
from loka.core.packager import package_zip

__all__ = [
    "BackupManager",
    "DetectionResult",
    "ExtractedOccurrence",
    "GlossaryEntry",
    "MaskResult",
    "ProjectDB",
    "STATUS_AI_REVIEWED",
    "STATUS_FAILED",
    "STATUS_FLAGGED",
    "STATUS_MANUAL_EDITED",
    "STATUS_MTL_DONE",
    "STATUS_PENDING",
    "TranslationUnit",
    "VALID_STATUSES",
    "mask_tags",
    "package_zip",
    "unmask_tags",
    "validate_unmasked_tags",
]
