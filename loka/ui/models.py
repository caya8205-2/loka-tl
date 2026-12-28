"""Virtualized Qt table model for translation units."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QColor

from loka.core.models import (
    STATUS_AI_REVIEWED,
    STATUS_FAILED,
    STATUS_FLAGGED,
    STATUS_MANUAL_EDITED,
    STATUS_MTL_DONE,
    STATUS_PENDING,
    TranslationUnit,
)
from loka.ui.theme import TOKENS

_COLUMNS = ("ID", "Source", "Google MT", "AI edited", "Final", "Status")

STATUS_LABELS: dict[str, str] = {
    STATUS_PENDING: "Untranslated",
    STATUS_MTL_DONE: "Google Translate",
    STATUS_AI_REVIEWED: "AI edited",
    STATUS_MANUAL_EDITED: "Manual edit",
    STATUS_FLAGGED: "Needs review",
    STATUS_FAILED: "Failed",
}


def format_status(status: str) -> str:
    """Return user-facing label for an internal unit status constant."""
    return STATUS_LABELS.get(status, status)


def _preview(text: str, limit: int = 120) -> str:
    if not text:
        return ""
    flat = text.replace("\r\n", "\n").replace("\n", " / ")
    if len(flat) <= limit:
        return flat
    return flat[: limit - 3] + "..."


class TranslationTableModel(QAbstractTableModel):
    """Read-only virtualized table model backing the Translations grid."""

    def __init__(self, parent: Any = None, theme_mode: str = "light") -> None:
        super().__init__(parent)
        self._units: list[TranslationUnit] = []
        self._theme_mode = theme_mode if theme_mode in TOKENS else "light"

    def set_units(self, units: list[TranslationUnit]) -> None:
        self.beginResetModel()
        self._units = list(units)
        self.endResetModel()

    def update_unit(self, unit: TranslationUnit) -> None:
        for row, existing in enumerate(self._units):
            if existing.id == unit.id:
                self._units[row] = unit
                left = self.index(row, 0)
                right = self.index(row, len(_COLUMNS) - 1)
                self.dataChanged.emit(left, right)
                return

    def set_theme_mode(self, mode: str) -> None:
        self._theme_mode = mode if mode in TOKENS else "light"
        if self._units:
            self.dataChanged.emit(
                self.index(0, 5),
                self.index(len(self._units) - 1, 5),
                [Qt.ItemDataRole.ForegroundRole],
            )

    def unit_at(self, row: int) -> TranslationUnit | None:
        if 0 <= row < len(self._units):
            return self._units[row]
        return None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._units)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(_COLUMNS)

    def headerData(  # noqa: N802
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            if 0 <= section < len(_COLUMNS):
                return _COLUMNS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        unit = self._units[index.row()]
        col = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return str(unit.id)
            if col == 1:
                return _preview(unit.source_text)
            if col == 2:
                return _preview(unit.mtl_text)
            if col == 3:
                return _preview(unit.ai_text)
            if col == 4:
                return _preview(unit.final_text)
            if col == 5:
                return format_status(unit.status)

        if role == Qt.ItemDataRole.ToolTipRole:
            if col == 1:
                return unit.source_text
            if col == 2:
                return unit.mtl_text
            if col == 3:
                return unit.ai_text
            if col == 4:
                return unit.final_text
            if col == 5 and unit.error_note:
                return unit.error_note

        if role == Qt.ItemDataRole.TextAlignmentRole and col == 0:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        if role == Qt.ItemDataRole.ForegroundRole and col == 5:
            t = TOKENS[self._theme_mode]
            if unit.status in (STATUS_AI_REVIEWED, STATUS_MANUAL_EDITED):
                return QColor(t["status_ok"])
            if unit.status == STATUS_MTL_DONE:
                return QColor(t["status_warn"])
            if unit.status in (STATUS_FLAGGED, STATUS_FAILED):
                return QColor(t["status_err"])
            return QColor(t["muted"])

        return None
