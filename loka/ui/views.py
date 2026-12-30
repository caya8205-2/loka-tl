"""Five workbench views for the loka-tl PySide6 desktop app."""

from __future__ import annotations

import difflib
import html
import json
import shutil
import uuid
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStackedLayout,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from loka.adapters.detector import detect_game, get_adapter
from loka.adapters.unity_mono import UnityMonoAdapter
from loka.ai.glossary_extractor import extract_glossary_offline, extract_glossary_with_llm
from loka.ai.post_editor import AiPostEditor
from loka.ai.providers import PROVIDER_PRESETS, LlmClient, LlmConfig
from loka.bridge.server import RuntimeBridgeServer
from loka.cli.main import _slugify
from loka.core.backup import BackupManager
from loka.core.db import ProjectDB
from loka.core.masking import validate_unmasked_tags
from loka.core.models import (
    STATUS_AI_REVIEWED,
    STATUS_FAILED,
    STATUS_FLAGGED,
    STATUS_MANUAL_EDITED,
    STATUS_MTL_DONE,
    STATUS_PENDING,
    DetectionResult,
    TranslationUnit,
)
from loka.core.packager import package_zip
from loka.mcp_server.server import build_mcp_client_config
from loka.translators.google_public import GooglePublicTranslator
from loka.ui.models import TranslationTableModel, format_status
from loka.ui.theme import (
    PROVIDER_OPTIONS,
    TOKENS,
    apply_card_shadow,
    get_icon,
    load_llm_profiles,
    load_llm_settings,
    load_recent_projects,
    load_run_prefs,
    provider_label,
    save_llm_profiles,
    save_run_prefs,
    set_active_llm_profile,
)
from loka.ui.workers import FunctionWorker

_SOURCE_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("Japanese (ja)", "ja"),
    ("Chinese Simplified (zh-CN)", "zh-CN"),
    ("Chinese Traditional (zh-TW)", "zh-TW"),
    ("Korean (ko)", "ko"),
    ("English (en)", "en"),
    ("Indonesian (id)", "id"),
    ("Auto-detect (auto)", "auto"),
)

_TARGET_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("English (en)", "en"),
    ("Indonesian (id)", "id"),
    ("Japanese (ja)", "ja"),
    ("Chinese Simplified (zh-CN)", "zh-CN"),
    ("Korean (ko)", "ko"),
)


def _set_combo_by_data(combo: QComboBox, code: str) -> None:
    idx = combo.findData(code)
    if idx < 0:
        combo.addItem(code, code)
        idx = combo.count() - 1
    combo.setCurrentIndex(idx)


def _repolish(widget: QWidget) -> None:
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def _make_card(object_name: str = "") -> QFrame:
    card = QFrame()
    if object_name:
        card.setObjectName(object_name)
    card.setProperty("card", "true")
    return card


def _make_label(text: str, object_name: str = "", word_wrap: bool = False) -> QLabel:
    lbl = QLabel(text)
    if object_name:
        lbl.setObjectName(object_name)
    lbl.setWordWrap(word_wrap)
    return lbl


def _render_diff_html(mtl_text: str, ai_text: str, theme_mode: str) -> str:
    """Render an inline word-level diff between Google MT and AI edited text."""
    t = TOKENS[theme_mode if theme_mode in TOKENS else "light"]
    if not mtl_text and not ai_text:
        return f'<span style="color:{t["muted"]};">No translation yet. Run Google Translate in the AI &amp; MCP tab.</span>'
    if not ai_text:
        escaped = html.escape(mtl_text).replace("\n", "<br>")
        return f'<span style="color:{t["muted"]};">No AI edit yet. Current MT:</span><br>{escaped}'
    if mtl_text == ai_text:
        escaped = html.escape(ai_text).replace("\n", "<br>")
        return f'<span style="color:{t["muted"]};">Unchanged from MT:</span><br>{escaped}'

    # Split keeping whitespace so spacing survives intact.
    a_tokens = mtl_text.splitlines(keepends=True)
    b_tokens = ai_text.splitlines(keepends=True)
    if len(a_tokens) == 1 and len(b_tokens) == 1:
        a_tokens = mtl_text.split(" ")
        b_tokens = ai_text.split(" ")
        sep = " "
    else:
        sep = ""

    parts: list[str] = []
    sm = difflib.SequenceMatcher(a=a_tokens, b=b_tokens)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            chunk = html.escape(sep.join(a_tokens[i1:i2])).replace("\n", "<br>")
            parts.append(chunk)
        elif op in ("delete", "replace"):
            del_chunk = html.escape(sep.join(a_tokens[i1:i2])).replace("\n", "<br>")
            if del_chunk:
                parts.append(
                    f'<span style="background-color:{t["diff_del_bg"]};'
                    f'color:{t["status_err"]};text-decoration:line-through;">{del_chunk}</span>'
                )
            if op == "replace":
                add_chunk = html.escape(sep.join(b_tokens[j1:j2])).replace("\n", "<br>")
                if add_chunk:
                    parts.append(
                        f'<span style="background-color:{t["diff_add_bg"]};'
                        f'color:{t["status_ok"]};">{add_chunk}</span>'
                    )
        elif op == "insert":
            add_chunk = html.escape(sep.join(b_tokens[j1:j2])).replace("\n", "<br>")
            if add_chunk:
                parts.append(
                    f'<span style="background-color:{t["diff_add_bg"]};'
                    f'color:{t["status_ok"]};">{add_chunk}</span>'
                )
    return sep.join(parts) if sep else "".join(parts)


class StatusBanner(QFrame):
    """Inline status notice used across views for empty, loading, ok, and error states."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "banner")
        self.setProperty("tone", "info")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        self._label = _make_label("", "bannerText", word_wrap=True)
        layout.addWidget(self._label, 1)
        self.hide()

    def show_message(self, text: str, tone: str = "info") -> None:
        self._label.setText(text)
        self.setProperty("tone", tone)
        _repolish(self)
        self.show()

    def clear(self) -> None:
        self._label.setText("")
        self.hide()

    def message(self) -> str:
        return self._label.text()


def _make_empty_state(title: str, detail: str) -> QFrame:
    card = _make_card()
    layout = QVBoxLayout(card)
    layout.setContentsMargins(24, 28, 24, 28)
    layout.setSpacing(6)
    layout.addWidget(_make_label(title, "sectionTitle"))
    layout.addWidget(_make_label(detail, "mutedText", word_wrap=True))
    layout.addStretch(1)
    return card


def _wrap_scroll(inner: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidget(inner)
    return area


def _wrap_centered_scroll(inner: QWidget, max_width: int = 960) -> QScrollArea:
    host = QWidget()
    host_layout = QHBoxLayout(host)
    host_layout.setContentsMargins(0, 0, 0, 0)
    host_layout.addStretch(1)
    inner.setMaximumWidth(max_width)
    host_layout.addWidget(inner, 100)
    host_layout.addStretch(1)
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidget(host)
    return area


def _apply_card_shadows(root: QWidget, mode: str) -> None:
    for frame in root.findChildren(QFrame):
        if frame.property("card") == "true" and frame.parentWidget() is not None:
            if frame.parentWidget().property("card") == "true":
                continue
            apply_card_shadow(frame, mode)


class ProjectView(QWidget):
    """Game folder detection (with drag-and-drop), project initialization, and recent projects."""

    project_opened = Signal(str)
    status_note = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._detection: DetectionResult | None = None
        self._worker: FunctionWorker | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(16)

        header = QVBoxLayout()
        header.setSpacing(4)
        header.addWidget(_make_label("Project setup", "viewTitle"))
        header.addWidget(
            _make_label(
                "Drop or browse a game folder to detect the engine, extract strings into SQLite, or reopen a workspace.",
                "mutedText",
                word_wrap=True,
            )
        )
        layout.addLayout(header)

        self.banner = StatusBanner()
        layout.addWidget(self.banner)

        # Detection & setup card
        setup_card = _make_card("setupCard")
        setup_layout = QVBoxLayout(setup_card)
        setup_layout.setContentsMargins(18, 16, 18, 16)
        setup_layout.setSpacing(12)
        setup_layout.addWidget(_make_label("Create new project (detect game folder)", "sectionTitle"))

        drop_zone = QFrame()
        drop_zone.setProperty("dropzone", "true")
        drop_row = QHBoxLayout(drop_zone)
        drop_row.setContentsMargins(12, 10, 12, 10)
        drop_row.setSpacing(10)
        self.game_path_input = QLineEdit()
        self.game_path_input.setPlaceholderText("Drop a game folder here or enter path (e.g. C:\\Games\\MyGame)")
        self.game_path_input.editingFinished.connect(self._on_game_path_edited)
        self.browse_game_btn = QPushButton("Browse folder")
        self.browse_game_btn.clicked.connect(self._browse_game_dir)
        self.detect_btn = QPushButton("Detect")
        self.detect_btn.clicked.connect(self._run_detect)
        drop_row.addWidget(self.game_path_input, 1)
        drop_row.addWidget(self.detect_btn)
        drop_row.addWidget(self.browse_game_btn)
        setup_layout.addWidget(drop_zone)

        self.detect_summary = _make_label(
            "No folder inspected yet. Choose a game folder to check engine support.",
            "mutedText",
            word_wrap=True,
        )
        setup_layout.addWidget(self.detect_summary)

        self.detect_details = _make_label("", "monoMeta", word_wrap=True)
        self.detect_details.hide()
        setup_layout.addWidget(self.detect_details)

        form = QGridLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        form.addWidget(_make_label("Project name", "fieldLabel"), 0, 0)
        form.addWidget(_make_label("Source lang", "fieldLabel"), 0, 1)
        form.addWidget(_make_label("Target lang", "fieldLabel"), 0, 2)

        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("Defaults to game folder name")
        self.source_lang_combo = QComboBox()
        self.source_lang_combo.setEditable(False)
        for label, code in _SOURCE_LANGUAGES:
            self.source_lang_combo.addItem(label, code)
        self.target_lang_combo = QComboBox()
        self.target_lang_combo.setEditable(False)
        for label, code in _TARGET_LANGUAGES:
            self.target_lang_combo.addItem(label, code)
        form.addWidget(self.name_input, 1, 0)
        form.addWidget(self.source_lang_combo, 1, 1)
        form.addWidget(self.target_lang_combo, 1, 2)
        form.setColumnStretch(0, 3)
        form.setColumnStretch(1, 1)
        form.setColumnStretch(2, 1)
        setup_layout.addLayout(form)
        setup_layout.addWidget(
            _make_label(
                "These languages apply when creating a new project with Initialize and extract. "
                "To change the active project's language, use the AI & MCP tab.",
                "mutedText",
                word_wrap=True,
            )
        )

        ws_row = QHBoxLayout()
        ws_row.setSpacing(10)
        ws_label = _make_label("Workspace folder", "fieldLabel")
        self.workspace_input = QLineEdit(str((Path.cwd() / "workspace").resolve()))
        self.browse_ws_btn = QPushButton("Browse")
        self.browse_ws_btn.clicked.connect(self._browse_workspace)
        self.init_btn = QPushButton("Initialize and extract")
        self.init_btn.setProperty("primary", "true")
        self.init_btn.setEnabled(False)
        self.init_btn.clicked.connect(self._initialize_project)
        ws_row.addWidget(ws_label)
        ws_row.addWidget(self.workspace_input, 1)
        ws_row.addWidget(self.browse_ws_btn)
        ws_row.addWidget(self.init_btn)
        setup_layout.addLayout(ws_row)

        layout.addWidget(setup_card)

        # Active project stats card (hidden until a project is loaded)
        self.stats_card = _make_card("statsCard")
        stats_layout = QVBoxLayout(self.stats_card)
        stats_layout.setContentsMargins(18, 14, 18, 14)
        stats_layout.setSpacing(10)
        self.active_title = _make_label("Active project", "sectionTitle")
        self.active_meta = _make_label("", "monoMeta", word_wrap=True)
        stats_layout.addWidget(self.active_title)
        stats_layout.addWidget(self.active_meta)

        self._stat_labels: dict[str, QLabel] = {}
        stat_grid = QGridLayout()
        stat_grid.setHorizontalSpacing(10)
        stat_grid.setVerticalSpacing(10)
        stat_defs = [
            ("unique_units", "Unique units"),
            ("occurrences", "Occurrences"),
            ("pending", "Untranslated"),
            ("mtl_done", "Google Translate"),
            ("ai_reviewed", "AI edited"),
            ("manual_edited", "Manual edit"),
            ("flagged", "Needs review"),
            ("failed", "Failed"),
            ("glossary_entries", "Glossary"),
        ]
        for idx, (key, title) in enumerate(stat_defs):
            col = idx % 4
            row = idx // 4
            tile = QFrame()
            tile.setProperty("statTile", "true")
            tile_l = QVBoxLayout(tile)
            tile_l.setContentsMargins(12, 10, 12, 10)
            tile_l.setSpacing(2)
            val_lbl = _make_label("0", "statValue")
            cap_lbl = _make_label(title, "statLabel")
            tile_l.addWidget(val_lbl)
            tile_l.addWidget(cap_lbl)
            stat_grid.addWidget(tile, row, col)
            self._stat_labels[key] = val_lbl
        stats_layout.addLayout(stat_grid)
        self.stats_card.hide()
        layout.addWidget(self.stats_card)

        # Recent / open project card
        recent_card = _make_card("recentCard")
        recent_layout = QVBoxLayout(recent_card)
        recent_layout.setContentsMargins(18, 14, 18, 14)
        recent_layout.setSpacing(10)

        recent_header = QHBoxLayout()
        recent_header.addWidget(_make_label("Recent projects", "sectionTitle"))
        recent_header.addStretch(1)
        self.open_existing_btn = QPushButton("Open project folder")
        self.open_existing_btn.clicked.connect(self._open_existing_dialog)
        recent_header.addWidget(self.open_existing_btn)
        recent_layout.addLayout(recent_header)

        self.recent_empty = _make_label(
            "No recent projects yet. Initialize a game folder above or open an existing project directory.",
            "mutedText",
            word_wrap=True,
        )
        recent_layout.addWidget(self.recent_empty)

        self.recent_list = QListWidget()
        self.recent_list.setMaximumHeight(160)
        self.recent_list.itemActivated.connect(self._open_recent_item)
        recent_layout.addWidget(self.recent_list)

        self.open_selected_btn = QPushButton("Open selected")
        self.open_selected_btn.setEnabled(False)
        self.open_selected_btn.clicked.connect(self._open_selected_recent)
        self.recent_list.currentRowChanged.connect(
            lambda row: self.open_selected_btn.setEnabled(row >= 0)
        )
        open_row = QHBoxLayout()
        open_row.addStretch(1)
        open_row.addWidget(self.open_selected_btn)
        recent_layout.addLayout(open_row)

        layout.addWidget(recent_card)
        layout.addStretch(1)
        outer.addWidget(_wrap_centered_scroll(body, 960))
        self.refresh_recent()

    def apply_theme_visuals(self, mode: str) -> None:
        _apply_card_shadows(self, mode)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and Path(url.toLocalFile()).is_dir():
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        for url in event.mimeData().urls():
            if url.isLocalFile():
                local = Path(url.toLocalFile())
                if local.is_dir():
                    self.game_path_input.setText(str(local))
                    self._run_detect()
                    event.acceptProposedAction()
                    return

    def refresh_recent(self) -> None:
        self.recent_list.clear()
        items = load_recent_projects()
        if not items:
            self.recent_empty.show()
            self.recent_list.hide()
            self.open_selected_btn.setEnabled(False)
            return
        self.recent_empty.hide()
        self.recent_list.show()
        for path in items:
            item = QListWidgetItem(path)
            item.setData(Qt.ItemDataRole.UserRole, path)
            self.recent_list.addItem(item)

    def update_project_stats(self, project: dict[str, Any] | None, stats: dict[str, Any] | None) -> None:
        if not project or not stats:
            self.stats_card.hide()
            return
        self.stats_card.show()
        self.active_title.setText(f"Active project: {project['name']}")
        self.active_meta.setText(
            f"{project['engine_type']} | {project['source_lang']} -> {project['target_lang']} | {project['game_path']}"
        )
        by_status = stats.get("by_status", {})
        self._stat_labels["unique_units"].setText(str(stats.get("unique_units", 0)))
        self._stat_labels["occurrences"].setText(str(stats.get("occurrences", 0)))
        self._stat_labels["pending"].setText(str(by_status.get(STATUS_PENDING, 0)))
        self._stat_labels["mtl_done"].setText(str(by_status.get(STATUS_MTL_DONE, 0)))
        self._stat_labels["ai_reviewed"].setText(str(by_status.get(STATUS_AI_REVIEWED, 0)))
        self._stat_labels["manual_edited"].setText(str(by_status.get(STATUS_MANUAL_EDITED, 0)))
        self._stat_labels["flagged"].setText(str(by_status.get(STATUS_FLAGGED, 0)))
        self._stat_labels["failed"].setText(str(by_status.get(STATUS_FAILED, 0)))
        self._stat_labels["glossary_entries"].setText(str(stats.get("glossary_entries", 0)))

    def _browse_game_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select game folder", self.game_path_input.text())
        if folder:
            self.game_path_input.setText(folder)
            self._run_detect()

    def _browse_workspace(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select workspace folder", self.workspace_input.text())
        if folder:
            self.workspace_input.setText(folder)

    def _on_game_path_edited(self) -> None:
        text = self.game_path_input.text().strip()
        if text and Path(text).is_dir():
            self._run_detect()

    def detect_path(self, path: str | Path) -> DetectionResult | None:
        """Programmatically detect a game folder and update the UI state."""
        self.game_path_input.setText(str(path))
        return self._run_detect()

    def _run_detect(self) -> DetectionResult | None:
        raw = self.game_path_input.text().strip()
        if not raw:
            self.banner.show_message("Enter or browse a game folder path first.", "error")
            self.init_btn.setEnabled(False)
            self._detection = None
            return None
        try:
            res = detect_game(raw)
        except Exception as exc:  # noqa: BLE001
            self.banner.show_message(f"Detection failed: {exc}", "error")
            self.detect_summary.setText("Could not inspect folder.")
            self.detect_details.hide()
            self.init_btn.setEnabled(False)
            self._detection = None
            return None

        self._detection = res
        if not self.name_input.text().strip():
            self.name_input.setText(Path(res.game_dir).name)

        details_str = json.dumps(res.details, ensure_ascii=False)
        self.detect_details.setText(details_str)
        self.detect_details.show()

        if res.supported:
            self.detect_summary.setText(
                f"Detected {res.display_name} ({res.engine_id}), mode: {res.mode}. Ready to initialize."
            )
            self.init_btn.setEnabled(True)
            self.banner.show_message(f"Ready: {res.display_name} is supported.", "ok")
        else:
            note = str(res.details.get("note", "Not supported in this milestone yet."))
            self.detect_summary.setText(
                f"Detected {res.display_name} ({res.engine_id}), mode: {res.mode}. {note}"
            )
            self.init_btn.setEnabled(False)
            self.banner.show_message(
                f"{res.display_name} was detected, but patching is not available yet. {note}",
                "info",
            )
        return res

    def _initialize_project(self) -> None:
        if self._detection is None or not self._detection.supported:
            self.banner.show_message("Select a supported game folder first.", "error")
            return
        if self._worker is not None and self._worker.isRunning():
            return

        det = self._detection
        adapter = get_adapter(det.engine_id)
        if adapter is None:
            self.banner.show_message(f"No adapter registered for {det.engine_id}.", "error")
            return

        name = self.name_input.text().strip() or Path(det.game_dir).name
        source_lang = str(self.source_lang_combo.currentData() or "ja")
        target_lang = str(self.target_lang_combo.currentData() or "en")
        ws_root = Path(self.workspace_input.text().strip() or (Path.cwd() / "workspace")).resolve()
        project_dir = ws_root / f"{_slugify(name)}-{_slugify(target_lang)}"

        self.init_btn.setEnabled(False)
        self.banner.show_message(f"Extracting strings from {name}...", "info")
        self.status_note.emit(f"Initializing {name}...")

        def job(_progress: Any) -> dict[str, Any]:
            project_dir.mkdir(parents=True, exist_ok=True)
            db_path = project_dir / "project.db"
            with ProjectDB(db_path) as db:
                pid = db.create_or_update_project(
                    name=name,
                    game_path=det.game_dir,
                    engine_type=det.engine_id,
                    source_lang=source_lang,
                    target_lang=target_lang,
                    mode=det.mode,
                )
                occs = adapter.extract(det.game_dir, source_lang=source_lang)
                stats = db.upsert_extracted(pid, occs, engine_type=det.engine_id)
            return {"project_dir": str(project_dir), "extract": stats}

        worker = FunctionWorker(job, self)
        worker.succeeded.connect(self._on_init_done)
        worker.failed.connect(self._on_init_failed)
        self._worker = worker
        worker.start()

    def _on_init_done(self, result: dict[str, Any]) -> None:
        self.init_btn.setEnabled(bool(self._detection and self._detection.supported))
        proj_dir = result["project_dir"]
        stats = result["extract"]
        self.banner.show_message(
            f"Extracted {stats['total_occurrences']} occurrences ({stats['unique_units']} unique units).",
            "ok",
        )
        self.project_opened.emit(proj_dir)
        self.refresh_recent()

    def _on_init_failed(self, err: str) -> None:
        self.init_btn.setEnabled(bool(self._detection and self._detection.supported))
        self.banner.show_message(f"Initialization failed: {err}", "error")

    def _open_existing_dialog(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Open loka-tl project folder", str(Path.cwd()))
        if not folder:
            return
        if not (Path(folder) / "project.db").is_file():
            self.banner.show_message(
                f"No project.db found in {folder}. Select a workspace project directory created by loka-tl.",
                "error",
            )
            return
        self.project_opened.emit(folder)

    def _open_recent_item(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
        if path:
            self.project_opened.emit(str(path))

    def _open_selected_recent(self) -> None:
        item = self.recent_list.currentItem()
        if item is not None:
            self._open_recent_item(item)


class TranslationsView(QWidget):
    """Virtualized translation table with inline MT vs AI diff and manual override editor."""

    data_changed = Signal()

    def __init__(self, theme_mode: str = "light", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme_mode = theme_mode
        self._db_path: Path | None = None
        self._project: dict[str, Any] | None = None
        self._selected_unit: TranslationUnit | None = None

        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)

        self._empty_wrap = QWidget()
        empty_l = QVBoxLayout(self._empty_wrap)
        empty_l.setContentsMargins(24, 20, 24, 16)
        self._empty_project = _make_empty_state(
            "No project loaded",
            "Initialize a game folder or open a project in the Project tab to inspect and edit translations.",
        )
        empty_l.addWidget(self._empty_project)
        self._stack.addWidget(self._empty_wrap)

        self._main = QWidget()
        main_layout = QVBoxLayout(self._main)
        main_layout.setContentsMargins(24, 20, 24, 16)
        main_layout.setSpacing(12)

        main_layout.addWidget(_make_label("Translations", "viewTitle"))
        self.banner = StatusBanner()
        main_layout.addWidget(self.banner)

        # Filter bar
        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(8)
        self.file_combo = QComboBox()
        self.file_combo.setMinimumWidth(180)
        self.file_combo.currentIndexChanged.connect(self.reload_units)
        self.status_combo = QComboBox()
        self.status_combo.addItem("All statuses", "")
        for st in (
            STATUS_PENDING,
            STATUS_MTL_DONE,
            STATUS_AI_REVIEWED,
            STATUS_MANUAL_EDITED,
            STATUS_FLAGGED,
            STATUS_FAILED,
        ):
            self.status_combo.addItem(format_status(st), st)
        self.status_combo.currentIndexChanged.connect(self.reload_units)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search source, MT, AI, or final text")
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self.reload_units)
        self.search_input.textChanged.connect(lambda _: self._search_timer.start())
        self.search_input.returnPressed.connect(self.reload_units)

        self.clear_filter_btn = QPushButton("Clear")
        self.clear_filter_btn.clicked.connect(self._clear_filters)
        self.reload_btn = QPushButton("Reload")
        self.reload_btn.clicked.connect(self.refresh_all)

        filter_bar.addWidget(self.file_combo)
        filter_bar.addWidget(self.status_combo)
        filter_bar.addWidget(self.search_input, 1)
        filter_bar.addWidget(self.clear_filter_btn)
        filter_bar.addWidget(self.reload_btn)
        main_layout.addLayout(filter_bar)

        self.count_label = _make_label("", "mutedText")
        main_layout.addWidget(self.count_label)

        splitter = QSplitter(Qt.Orientation.Vertical)

        # Table area with filtered empty state
        table_container = QWidget()
        self._table_stack = QStackedLayout(table_container)
        self._table_stack.setContentsMargins(0, 0, 0, 0)

        self.model = TranslationTableModel(self, theme_mode=theme_mode)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(34)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        self._table_stack.addWidget(self.table)

        self._empty_filtered = _make_empty_state(
            "No units match this filter",
            "Clear the search text or switch the status and file filters to see more entries.",
        )
        self._table_stack.addWidget(self._empty_filtered)
        splitter.addWidget(table_container)

        # Bottom line inspector & diff pane
        inspector = _make_card("inspectorCard")
        insp_layout = QVBoxLayout(inspector)
        insp_layout.setContentsMargins(14, 12, 14, 12)
        insp_layout.setSpacing(8)

        meta_row = QHBoxLayout()
        self.insp_meta = _make_label("Select a row above to inspect source, diff, and manual override.", "monoMeta")
        meta_row.addWidget(self.insp_meta, 1)
        self.tag_check_label = _make_label("", "tagCheckOk")
        meta_row.addWidget(self.tag_check_label)
        insp_layout.addLayout(meta_row)

        self.insp_error = _make_label("", "tagCheckErr", word_wrap=True)
        self.insp_error.hide()
        insp_layout.addWidget(self.insp_error)

        panes = QGridLayout()
        panes.setHorizontalSpacing(10)
        panes.setVerticalSpacing(4)
        panes.addWidget(_make_label("Source", "fieldLabel"), 0, 0)
        panes.addWidget(_make_label("MT vs AI diff", "fieldLabel"), 0, 1)
        panes.addWidget(_make_label("Final (manual override)", "fieldLabel"), 0, 2)

        self.src_box = QPlainTextEdit()
        self.src_box.setReadOnly(True)
        self.src_box.setMinimumHeight(88)
        self.diff_box = QTextEdit()
        self.diff_box.setReadOnly(True)
        self.diff_box.setMinimumHeight(88)
        self.final_edit = QPlainTextEdit()
        self.final_edit.setPlaceholderText("Edit final translation here (Ctrl+S to save)")
        self.final_edit.setMinimumHeight(88)
        self.final_edit.textChanged.connect(self._update_live_tag_check)

        panes.addWidget(self.src_box, 1, 0)
        panes.addWidget(self.diff_box, 1, 1)
        panes.addWidget(self.final_edit, 1, 2)
        panes.setColumnStretch(0, 1)
        panes.setColumnStretch(1, 1)
        panes.setColumnStretch(2, 1)
        insp_layout.addLayout(panes)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.copy_mt_btn = QPushButton("Copy MT")
        self.copy_mt_btn.clicked.connect(self._copy_mt)
        self.copy_ai_btn = QPushButton("Copy AI")
        self.copy_ai_btn.clicked.connect(self._copy_ai)
        self.save_btn = QPushButton("Save manual edit")
        self.save_btn.setProperty("primary", "true")
        self.save_btn.clicked.connect(self.save_manual_edit)
        self.copy_mt_btn.setEnabled(False)
        self.copy_ai_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        btn_row.addStretch(1)
        btn_row.addWidget(self.copy_mt_btn)
        btn_row.addWidget(self.copy_ai_btn)
        btn_row.addWidget(self.save_btn)
        insp_layout.addLayout(btn_row)

        splitter.addWidget(inspector)
        splitter.setSizes([380, 220])
        main_layout.addWidget(splitter, 1)

        self._stack.addWidget(self._main)
        self._stack.setCurrentWidget(self._empty_wrap)

        self._save_shortcut = QShortcut(QKeySequence("Ctrl+S"), self)
        self._save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._save_shortcut.activated.connect(self.save_manual_edit)

    def set_theme_mode(self, mode: str) -> None:
        self._theme_mode = mode
        self.model.set_theme_mode(mode)
        if self._selected_unit is not None:
            self.diff_box.setHtml(
                _render_diff_html(self._selected_unit.mtl_text, self._selected_unit.ai_text, self._theme_mode)
            )

    def apply_theme_visuals(self, mode: str) -> None:
        _apply_card_shadows(self, mode)

    def set_project(self, db_path: Path | None, project: dict[str, Any] | None) -> None:
        self._db_path = db_path
        self._project = project
        self._selected_unit = None
        if not db_path or not project:
            self._stack.setCurrentWidget(self._empty_wrap)
            return
        self._stack.setCurrentWidget(self._main)
        self.refresh_all()

    def update_project_meta(self, project: dict[str, Any]) -> None:
        self._project = project

    def refresh_all(self) -> None:
        if not self._db_path or not self._project:
            return
        prev_file = self.file_combo.currentData() or ""
        self.file_combo.blockSignals(True)
        self.file_combo.clear()
        self.file_combo.addItem("All files", "")
        with ProjectDB(self._db_path) as db:
            for item in db.list_context_files(self._project["id"]):
                cf = item["context_file"]
                self.file_combo.addItem(f"{cf} ({item['occurrence_count']})", cf)
        idx = self.file_combo.findData(prev_file)
        self.file_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.file_combo.blockSignals(False)
        self.reload_units()

    def reload_units(self) -> None:
        if not self._db_path or not self._project:
            return
        context_file = self.file_combo.currentData() or None
        status = self.status_combo.currentData() or None
        search = self.search_input.text().strip() or None
        try:
            with ProjectDB(self._db_path) as db:
                # shortcut: caps table fetch at 5000 rows per filter, add pagination when games exceed 50k strings
                units = db.list_units(
                    self._project["id"],
                    status=status,
                    search=search,
                    context_file=context_file,
                    limit=5000,
                    offset=0,
                )
        except Exception as exc:  # noqa: BLE001
            self.banner.show_message(f"Failed to load units: {exc}", "error")
            return

        self.model.set_units(units)
        self.count_label.setText(f"Showing {len(units)} unique units")
        if units:
            self._table_stack.setCurrentWidget(self.table)
            self.banner.clear()
            self.table.selectRow(0)
        else:
            self._table_stack.setCurrentWidget(self._empty_filtered)
            self._show_unit(None)

    def _clear_filters(self) -> None:
        self.file_combo.blockSignals(True)
        self.status_combo.blockSignals(True)
        self.search_input.blockSignals(True)
        self.file_combo.setCurrentIndex(0)
        self.status_combo.setCurrentIndex(0)
        self.search_input.clear()
        self.file_combo.blockSignals(False)
        self.status_combo.blockSignals(False)
        self.search_input.blockSignals(False)
        self.reload_units()

    def _on_selection_changed(self) -> None:
        indexes = self.table.selectionModel().selectedRows()
        if not indexes:
            self._show_unit(None)
            return
        self._show_unit(self.model.unit_at(indexes[0].row()))

    def _show_unit(self, unit: TranslationUnit | None) -> None:
        self._selected_unit = unit
        if unit is None:
            self.insp_meta.setText("Select a row above to inspect source, diff, and manual override.")
            self.insp_error.hide()
            self.tag_check_label.setText("")
            self.src_box.clear()
            self.diff_box.clear()
            self.final_edit.blockSignals(True)
            self.final_edit.clear()
            self.final_edit.blockSignals(False)
            self.copy_mt_btn.setEnabled(False)
            self.copy_ai_btn.setEnabled(False)
            self.save_btn.setEnabled(False)
            return

        tags_str = ", ".join(unit.tags) if unit.tags else "none"
        self.insp_meta.setText(f"unit #{unit.id} | status: {format_status(unit.status)} | tags: {tags_str}")
        if unit.error_note:
            self.insp_error.setText(f"Error note: {unit.error_note}")
            self.insp_error.show()
        else:
            self.insp_error.hide()

        self.src_box.setPlainText(unit.source_text)
        self.diff_box.setHtml(_render_diff_html(unit.mtl_text, unit.ai_text, self._theme_mode))
        self.final_edit.blockSignals(True)
        self.final_edit.setPlainText(unit.final_text or unit.ai_text or unit.mtl_text)
        self.final_edit.blockSignals(False)
        self.copy_mt_btn.setEnabled(bool(unit.mtl_text))
        self.copy_ai_btn.setEnabled(bool(unit.ai_text))
        self.save_btn.setEnabled(True)
        self._update_live_tag_check()

    def _update_live_tag_check(self) -> None:
        unit = self._selected_unit
        if unit is None or self._project is None:
            self.tag_check_label.setText("")
            return
        text = self.final_edit.toPlainText()
        if not text:
            self.tag_check_label.setText("Empty override")
            self.tag_check_label.setObjectName("mutedText")
            _repolish(self.tag_check_label)
            return
        errs = validate_unmasked_tags(text, unit.tags, engine=self._project["engine_type"])
        if errs:
            self.tag_check_label.setText(f"Tag issue: {'; '.join(errs)}")
            self.tag_check_label.setObjectName("tagCheckErr")
        else:
            self.tag_check_label.setText("Tags OK")
            self.tag_check_label.setObjectName("tagCheckOk")
        _repolish(self.tag_check_label)

    def _copy_mt(self) -> None:
        if self._selected_unit and self._selected_unit.mtl_text:
            self.final_edit.setPlainText(self._selected_unit.mtl_text)

    def _copy_ai(self) -> None:
        if self._selected_unit and self._selected_unit.ai_text:
            self.final_edit.setPlainText(self._selected_unit.ai_text)

    def save_manual_edit(self) -> None:
        if self._selected_unit is None or not self._db_path or not self._project:
            return
        new_text = self.final_edit.toPlainText()
        errs = validate_unmasked_tags(new_text, self._selected_unit.tags, engine=self._project["engine_type"])
        try:
            with ProjectDB(self._db_path) as db:
                db.set_manual_edit(self._project["id"], self._selected_unit.id, new_text)
                refreshed = db.get_units_by_ids(self._project["id"], [self._selected_unit.id]).get(
                    self._selected_unit.id
                )
        except Exception as exc:  # noqa: BLE001
            self.banner.show_message(f"Failed to save manual edit: {exc}", "error")
            return
        if refreshed is not None:
            self._selected_unit = refreshed
            self.model.update_unit(refreshed)
            self._show_unit(refreshed)
        msg = f"Saved manual edit for unit #{self._selected_unit.id}."
        if errs:
            msg += f" Warning: {'; '.join(errs)}"
            self.banner.show_message(msg, "error")
        else:
            self.banner.show_message(msg, "ok")
        self.data_changed.emit()


class GlossaryView(QWidget):
    """CRUD table and inline form for character pronouns, names, and terminology."""

    data_changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._db_path: Path | None = None
        self._project: dict[str, Any] | None = None
        self._worker: FunctionWorker | None = None

        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)

        self._empty_wrap = QWidget()
        empty_l = QVBoxLayout(self._empty_wrap)
        empty_l.setContentsMargins(24, 20, 24, 20)
        self._empty_project = _make_empty_state(
            "No project loaded",
            "Open a project in the Project tab to manage its glossary and pronoun rules.",
        )
        empty_l.addWidget(self._empty_project)
        self._stack.addWidget(self._empty_wrap)

        self._main = QWidget()
        layout = QVBoxLayout(self._main)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        top_row.addWidget(_make_label("Glossary and pronouns", "viewTitle"))
        top_row.addStretch(1)
        self.scan_offline_btn = QPushButton("Scan names (offline)")
        self.scan_offline_btn.clicked.connect(self._scan_offline)
        self.auto_ai_btn = QPushButton("Auto-detect with AI")
        self.auto_ai_btn.setProperty("primary", "true")
        self.auto_ai_btn.clicked.connect(self._auto_detect_ai)
        self.cancel_scan_btn = QPushButton("Cancel")
        self.cancel_scan_btn.setEnabled(False)
        self.cancel_scan_btn.clicked.connect(self._cancel_scan)
        top_row.addWidget(self.scan_offline_btn)
        top_row.addWidget(self.auto_ai_btn)
        top_row.addWidget(self.cancel_scan_btn)
        layout.addLayout(top_row)
        layout.addWidget(
            _make_label(
                "Automatically detect character names, pronouns (she/her, he/him), and places so AI edits stay consistent.",
                "mutedText",
                word_wrap=True,
            )
        )
        self.banner = StatusBanner()
        layout.addWidget(self.banner)

        table_wrap = QWidget()
        self._table_stack = QStackedLayout(table_wrap)
        self._table_stack.setContentsMargins(0, 0, 0, 0)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Source term", "Target term", "Category", "Pronoun", "Notes"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(34)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.cellClicked.connect(self._on_row_clicked)
        self._table_stack.addWidget(self.table)

        self._empty_list = _make_empty_state(
            "No glossary entries yet",
            "Add character names, pronouns, or terms below to keep AI edits consistent.",
        )
        self._table_stack.addWidget(self._empty_list)
        layout.addWidget(table_wrap, 1)

        form_card = _make_card()
        form_wrap = QVBoxLayout(form_card)
        form_wrap.setContentsMargins(16, 14, 16, 14)
        form_wrap.setSpacing(10)
        form_wrap.addWidget(_make_label("Add or edit entry", "sectionTitle"))

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        grid.addWidget(_make_label("Source term", "fieldLabel"), 0, 0)
        grid.addWidget(_make_label("Target term", "fieldLabel"), 0, 1)
        grid.addWidget(_make_label("Category", "fieldLabel"), 0, 2)
        grid.addWidget(_make_label("Pronoun", "fieldLabel"), 0, 3)

        self.source_input = QLineEdit()
        self.source_input.setPlaceholderText("e.g. 白水")
        self.target_input = QLineEdit()
        self.target_input.setPlaceholderText("e.g. Hakusui")
        self.category_combo = QComboBox()
        self.category_combo.addItems(["term", "character", "place", "rule"])
        self.pronoun_input = QLineEdit()
        self.pronoun_input.setPlaceholderText("e.g. she/her")

        grid.addWidget(self.source_input, 1, 0)
        grid.addWidget(self.target_input, 1, 1)
        grid.addWidget(self.category_combo, 1, 2)
        grid.addWidget(self.pronoun_input, 1, 3)
        grid.addWidget(_make_label("Notes", "fieldLabel"), 2, 0, 1, 4)
        self.notes_input = QLineEdit()
        self.notes_input.setPlaceholderText("Context, tone, or usage rule")
        grid.addWidget(self.notes_input, 3, 0, 1, 4)
        form_wrap.addLayout(grid)

        actions = QHBoxLayout()
        self.delete_btn = QPushButton("Delete selected")
        self.delete_btn.setProperty("danger", "true")
        self.delete_btn.clicked.connect(self.delete_selected)
        self.clear_btn = QPushButton("Clear form")
        self.clear_btn.clicked.connect(self.clear_form)
        self.save_btn = QPushButton("Save entry")
        self.save_btn.setProperty("primary", "true")
        self.save_btn.clicked.connect(self.save_entry)
        actions.addWidget(self.delete_btn)
        actions.addStretch(1)
        actions.addWidget(self.clear_btn)
        actions.addWidget(self.save_btn)
        form_wrap.addLayout(actions)
        layout.addWidget(form_card)

        self._stack.addWidget(self._main)
        self._stack.setCurrentWidget(self._empty_wrap)

    def set_project(self, db_path: Path | None, project: dict[str, Any] | None) -> None:
        self._db_path = db_path
        self._project = project
        if not db_path or not project:
            self._stack.setCurrentWidget(self._empty_wrap)
            return
        self._stack.setCurrentWidget(self._main)
        self.refresh()

    def update_project_meta(self, project: dict[str, Any]) -> None:
        self._project = project

    def apply_theme_visuals(self, mode: str) -> None:
        _apply_card_shadows(self, mode)

    def refresh(self) -> None:
        if not self._db_path or not self._project:
            return
        with ProjectDB(self._db_path) as db:
            entries = db.list_glossary(self._project["id"])
        self.table.setRowCount(len(entries))
        for r, entry in enumerate(entries):
            vals = (entry.source_term, entry.target_term, entry.category, entry.pronoun, entry.notes)
            for c, val in enumerate(vals):
                self.table.setItem(r, c, QTableWidgetItem(val))
        if entries:
            self._table_stack.setCurrentWidget(self.table)
            self.delete_btn.setEnabled(True)
        else:
            self._table_stack.setCurrentWidget(self._empty_list)
            self.delete_btn.setEnabled(False)

    def _on_row_clicked(self, row: int, _col: int) -> None:
        self.source_input.setText(self.table.item(row, 0).text())
        self.target_input.setText(self.table.item(row, 1).text())
        idx = self.category_combo.findText(self.table.item(row, 2).text())
        if idx >= 0:
            self.category_combo.setCurrentIndex(idx)
        self.pronoun_input.setText(self.table.item(row, 3).text())
        self.notes_input.setText(self.table.item(row, 4).text())

    def clear_form(self) -> None:
        self.source_input.clear()
        self.target_input.clear()
        self.category_combo.setCurrentIndex(0)
        self.pronoun_input.clear()
        self.notes_input.clear()

    def _scan_offline(self) -> None:
        if not self._db_path or not self._project:
            return
        try:
            with ProjectDB(self._db_path) as db:
                res = extract_glossary_offline(db, self._project["id"])
            if res["added"] == 0 and res["candidates"] == 0:
                self.banner.show_message(
                    "Offline scan finished: no structured names or recurring terms found. "
                    "Try 'Auto-detect with AI' to analyze dialogue.",
                    "info",
                )
            else:
                self.banner.show_message(
                    f"Offline scan finished: added {res['added']} entries "
                    f"(candidates={res['candidates']}, skipped={res['skipped_existing']}).",
                    "ok",
                )
            self.refresh()
            self.data_changed.emit()
        except Exception as exc:  # noqa: BLE001
            self.banner.show_message(f"Offline scan failed: {exc}", "error")

    def _auto_detect_ai(self) -> None:
        if not self._db_path or not self._project:
            return
        if self._worker is not None and self._worker.isRunning():
            return
        cfg = load_llm_settings()
        provider = cfg["provider"]
        profile_name = str(cfg.get("name") or provider_label(provider))
        client = LlmClient(
            LlmConfig(
                provider=provider,
                model=cfg["model"],
                base_url=cfg["base_url"],
                api_key=cfg["api_key"],
            )
        )
        db_path = self._db_path
        pid = self._project["id"]

        self.scan_offline_btn.setEnabled(False)
        self.auto_ai_btn.setEnabled(False)
        self.cancel_scan_btn.setEnabled(True)
        self.banner.show_message(
            f"Scanning dialogue with AI ({profile_name}) to detect characters, pronouns, and terms...",
            "info",
        )

        worker = FunctionWorker(
            lambda emit: self._run_ai_glossary_job(db_path, pid, client, emit),
            self,
        )
        worker.progress.connect(lambda _d, _t, msg: self.banner.show_message(msg, "info"))
        worker.succeeded.connect(self._on_ai_glossary_done)
        worker.failed.connect(self._on_ai_glossary_failed)
        self._worker = worker
        worker.start()

    def _run_ai_glossary_job(
        self,
        db_path: Path,
        pid: int,
        client: LlmClient,
        emit: Any,
    ) -> dict[str, Any]:
        cancel_ev = self._worker.cancel_event if self._worker is not None else None
        with ProjectDB(db_path) as db:
            return extract_glossary_with_llm(
                db,
                pid,
                client,
                cancel_event=cancel_ev,
                progress_cb=lambda done, total, msg: emit(done, total, msg),
            )

    def _cancel_scan(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self.cancel_scan_btn.setEnabled(False)
            self.banner.show_message("Stopping glossary scan after current batch...", "info")

    def _on_ai_glossary_done(self, res: dict[str, Any]) -> None:
        self.scan_offline_btn.setEnabled(True)
        self.auto_ai_btn.setEnabled(True)
        self.cancel_scan_btn.setEnabled(False)
        errors = res.get("errors", [])
        msg = (
            f"AI glossary scan {'cancelled' if res.get('cancelled') else 'finished'}: "
            f"added={res['added']}, updated_pronouns={res['updated_pronouns']}, "
            f"skipped={res['skipped_existing']}."
        )
        if errors:
            first = str(errors[0])[:160]
            msg += f" First error: {first}. Configure and save LLM settings in AI & MCP tab."
            self.banner.show_message(msg, "error")
        else:
            self.banner.show_message(msg, "ok" if not res.get("cancelled") else "info")
        self.refresh()
        self.data_changed.emit()

    def _on_ai_glossary_failed(self, err: str) -> None:
        self.scan_offline_btn.setEnabled(True)
        self.auto_ai_btn.setEnabled(True)
        self.cancel_scan_btn.setEnabled(False)
        self.banner.show_message(
            f"AI glossary scan failed: {err}. Configure and save your LLM in AI & MCP tab.",
            "error",
        )

    def save_entry(self) -> None:
        if not self._db_path or not self._project:
            return
        src = self.source_input.text().strip()
        dst = self.target_input.text().strip()
        if not src or not dst:
            self.banner.show_message("Both source term and target term are required.", "error")
            return
        with ProjectDB(self._db_path) as db:
            db.upsert_glossary(
                self._project["id"],
                src,
                dst,
                category=self.category_combo.currentText(),
                pronoun=self.pronoun_input.text().strip(),
                notes=self.notes_input.text().strip(),
            )
        self.banner.show_message(f"Saved glossary entry: {src} -> {dst}", "ok")
        self.refresh()
        self.data_changed.emit()

    def delete_selected(self) -> None:
        if not self._db_path or not self._project:
            return
        row = self.table.currentRow()
        if row < 0:
            self.banner.show_message("Select a glossary row first before deleting.", "error")
            return
        term = self.table.item(row, 0).text()
        ans = QMessageBox.question(
            self,
            "Delete glossary entry",
            f"Remove '{term}' from this project glossary?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        with ProjectDB(self._db_path) as db:
            db.delete_glossary(self._project["id"], term)
        self.banner.show_message(f"Deleted glossary entry: {term}", "ok")
        self.clear_form()
        self.refresh()
        self.data_changed.emit()


class LlmProfilesDialog(QDialog):
    """Modal manager for adding, editing, duplicating, and deleting LLM model profiles."""

    def __init__(
        self,
        profiles: list[dict[str, str]],
        active_id: str,
        *,
        theme_mode: str = "light",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("AI provider and model settings")
        self.setMinimumSize(740, 460)
        self._theme_mode = theme_mode
        self._profiles: list[dict[str, str]] = [dict(p) for p in profiles]
        self._active_id = active_id
        self._loading_form = False

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        root.addWidget(_make_label("AI provider and model settings", "viewTitle"))
        root.addWidget(
            _make_label(
                "Add as many custom OpenAI-compatible endpoints or cloud models as you need, "
                "then pick one from the Stage 2 model selector.",
                "mutedText",
                word_wrap=True,
            )
        )

        body = QHBoxLayout()
        body.setSpacing(14)

        # Left column: profile list + CRUD buttons
        left_col = QVBoxLayout()
        left_col.setSpacing(8)
        left_col.addWidget(_make_label("Saved models", "fieldLabel"))
        self.profile_list = QListWidget()
        self.profile_list.setFixedWidth(240)
        self.profile_list.currentRowChanged.connect(self._on_row_changed)
        left_col.addWidget(self.profile_list, 1)

        list_btns = QHBoxLayout()
        list_btns.setSpacing(6)
        self.add_btn = QPushButton("Add")
        self.add_btn.setIcon(get_icon("plus", self._theme_mode))
        self.add_btn.clicked.connect(self.add_profile)
        self.dup_btn = QPushButton("Duplicate")
        self.dup_btn.clicked.connect(self.duplicate_profile)
        self.del_btn = QPushButton("Delete")
        self.del_btn.setProperty("danger", "true")
        self.del_btn.clicked.connect(self.delete_profile)
        list_btns.addWidget(self.add_btn)
        list_btns.addWidget(self.dup_btn)
        list_btns.addWidget(self.del_btn)
        left_col.addLayout(list_btns)
        body.addLayout(left_col)

        # Right column: profile editor form
        editor_card = _make_card("profileEditorCard")
        ed_layout = QVBoxLayout(editor_card)
        ed_layout.setContentsMargins(18, 16, 18, 16)
        ed_layout.setSpacing(12)
        ed_layout.addWidget(_make_label("Profile details", "sectionTitle"))

        form = QFormLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(10)
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("e.g. Colab Gemma4 26B")
        self.name_input.textChanged.connect(self._on_form_edited)

        self.provider_combo = QComboBox()
        self.provider_combo.setEditable(False)
        for label, key in PROVIDER_OPTIONS:
            self.provider_combo.addItem(label, key)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)

        self.model_input = QLineEdit()
        self.model_input.textChanged.connect(self._on_form_edited)

        self.base_url_input = QLineEdit()
        self.base_url_input.textChanged.connect(self._on_form_edited)

        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        self.api_key_input = QLineEdit()
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_input.textChanged.connect(self._on_form_edited)
        self.show_key_btn = QPushButton("Show")
        self.show_key_btn.setCheckable(True)
        self.show_key_btn.toggled.connect(self._toggle_key_visibility)
        key_row.addWidget(self.api_key_input, 1)
        key_row.addWidget(self.show_key_btn)

        form.addRow(_make_label("Profile name", "fieldLabel"), self.name_input)
        form.addRow(_make_label("Provider type", "fieldLabel"), self.provider_combo)
        form.addRow(_make_label("Model ID", "fieldLabel"), self.model_input)
        form.addRow(_make_label("Base URL", "fieldLabel"), self.base_url_input)
        form.addRow(_make_label("API key", "fieldLabel"), key_row)
        ed_layout.addLayout(form)
        ed_layout.addStretch(1)
        body.addWidget(editor_card, 1)
        root.addLayout(body, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addStretch(1)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        self.save_btn = QPushButton("Save changes")
        self.save_btn.setProperty("primary", "true")
        self.save_btn.clicked.connect(self.save_and_accept)
        footer.addWidget(self.cancel_btn)
        footer.addWidget(self.save_btn)
        root.addLayout(footer)

        self._rebuild_list(select_id=self._active_id)

    def _profile_display(self, p: dict[str, str]) -> str:
        name = p.get("name") or provider_label(p.get("provider", "openai_compat"))
        return name

    def _rebuild_list(self, select_id: str | None = None) -> None:
        self.profile_list.blockSignals(True)
        self.profile_list.clear()
        target_row = 0
        for idx, p in enumerate(self._profiles):
            item = QListWidgetItem(self._profile_display(p))
            item.setData(Qt.ItemDataRole.UserRole, p["id"])
            self.profile_list.addItem(item)
            if p["id"] == select_id:
                target_row = idx
        self.profile_list.blockSignals(False)
        if self._profiles:
            self.profile_list.setCurrentRow(target_row)
            self._load_row_into_form(target_row)
        self.del_btn.setEnabled(len(self._profiles) > 1)

    def _on_row_changed(self, row: int) -> None:
        if 0 <= row < len(self._profiles):
            self._active_id = self._profiles[row]["id"]
            self._load_row_into_form(row)

    def _load_row_into_form(self, row: int) -> None:
        p = self._profiles[row]
        self._loading_form = True
        self.name_input.setText(p["name"])
        idx = self.provider_combo.findData(p["provider"])
        self.provider_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.model_input.setText(p["model"])
        self.base_url_input.setText(p["base_url"])
        self.api_key_input.setText(p["api_key"])
        self._update_placeholders(p["provider"])
        self._loading_form = False

    def _update_placeholders(self, provider: str) -> None:
        preset = PROVIDER_PRESETS.get(provider)
        if not preset:
            return
        _wire, base_url, env_var, default_model = preset
        self.model_input.setPlaceholderText(f"Default: {default_model}")
        self.base_url_input.setPlaceholderText(f"Default: {base_url}")
        if env_var:
            self.api_key_input.setPlaceholderText(f"Optional if {env_var} is set in environment")
        else:
            self.api_key_input.setPlaceholderText("Not required for local endpoint")

    def _on_provider_changed(self) -> None:
        if self._loading_form:
            return
        prov = str(self.provider_combo.currentData() or "openai_compat")
        self._update_placeholders(prov)
        self._on_form_edited()

    def _on_form_edited(self) -> None:
        if self._loading_form:
            return
        row = self.profile_list.currentRow()
        if not (0 <= row < len(self._profiles)):
            return
        p = self._profiles[row]
        prov = str(self.provider_combo.currentData() or "openai_compat")
        p["provider"] = prov
        p["name"] = self.name_input.text().strip() or provider_label(prov)
        p["model"] = self.model_input.text().strip()
        p["base_url"] = self.base_url_input.text().strip()
        p["api_key"] = self.api_key_input.text().strip()
        item = self.profile_list.item(row)
        if item is not None:
            item.setText(self._profile_display(p))

    def _toggle_key_visibility(self, visible: bool) -> None:
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password)
        self.show_key_btn.setText("Hide" if visible else "Show")

    def add_profile(self) -> None:
        new_id = f"p-{uuid.uuid4().hex[:8]}"
        count = len(self._profiles) + 1
        self._profiles.append(
            {
                "id": new_id,
                "name": f"Custom model {count}",
                "provider": "openai_compat",
                "model": "",
                "base_url": "",
                "api_key": "",
            }
        )
        self._active_id = new_id
        self._rebuild_list(select_id=new_id)
        self.name_input.setFocus()
        self.name_input.selectAll()

    def duplicate_profile(self) -> None:
        row = self.profile_list.currentRow()
        if not (0 <= row < len(self._profiles)):
            return
        orig = self._profiles[row]
        new_id = f"p-{uuid.uuid4().hex[:8]}"
        clone = dict(orig)
        clone["id"] = new_id
        clone["name"] = f"{orig['name']} (copy)"
        self._profiles.insert(row + 1, clone)
        self._active_id = new_id
        self._rebuild_list(select_id=new_id)

    def delete_profile(self) -> None:
        if len(self._profiles) <= 1:
            return
        row = self.profile_list.currentRow()
        if not (0 <= row < len(self._profiles)):
            return
        self._profiles.pop(row)
        next_row = min(row, len(self._profiles) - 1)
        self._active_id = self._profiles[next_row]["id"]
        self._rebuild_list(select_id=self._active_id)

    def save_and_accept(self) -> None:
        self._on_form_edited()
        save_llm_profiles(self._profiles, self._active_id)
        self.accept()


class AiMcpView(QWidget):
    """Stage 1 Google Translate, Stage 2 LLM Post-Edit, revisions, and MCP client config."""

    data_changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project_dir: Path | None = None
        self._db_path: Path | None = None
        self._project: dict[str, Any] | None = None
        self._worker: FunctionWorker | None = None
        self._bridge: RuntimeBridgeServer | None = None
        self._active_job_name = ""
        self._theme_mode = "light"
        self._profiles: list[dict[str, str]] = []
        self._active_profile_id = ""

        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)

        empty_wrap = QWidget()
        el = QVBoxLayout(empty_wrap)
        el.setContentsMargins(24, 20, 24, 20)
        el.addWidget(
            _make_empty_state(
                "No project loaded",
                "Open a project in the Project tab to run Google Translate, LLM post-editing, or copy MCP config.",
            )
        )
        self._stack.addWidget(empty_wrap)

        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(14)

        layout.addWidget(_make_label("AI and MCP hub", "viewTitle"))
        self.banner = StatusBanner()
        layout.addWidget(self.banner)

        # Stage 1 card
        mtl_card = _make_card()
        mtl_layout = QVBoxLayout(mtl_card)
        mtl_layout.setContentsMargins(16, 14, 16, 14)
        mtl_layout.setSpacing(10)
        mtl_layout.addWidget(_make_label("Stage 1: Google Translate batch", "sectionTitle"))
        lang_row = QHBoxLayout()
        lang_row.setSpacing(10)
        lang_row.addWidget(_make_label("Source", "fieldLabel"))
        self.mtl_source_combo = QComboBox()
        self.mtl_source_combo.setEditable(False)
        for label, code in _SOURCE_LANGUAGES:
            self.mtl_source_combo.addItem(label, code)
        self.mtl_source_combo.currentIndexChanged.connect(self._on_project_lang_changed)
        lang_row.addWidget(self.mtl_source_combo)
        lang_row.addWidget(_make_label("Target", "fieldLabel"))
        self.mtl_target_combo = QComboBox()
        self.mtl_target_combo.setEditable(False)
        for label, code in _TARGET_LANGUAGES:
            self.mtl_target_combo.addItem(label, code)
        self.mtl_target_combo.currentIndexChanged.connect(self._on_project_lang_changed)
        lang_row.addWidget(self.mtl_target_combo)
        lang_row.addStretch(1)
        mtl_layout.addLayout(lang_row)
        self.mtl_pending_label = _make_label("", "mutedText", word_wrap=True)
        mtl_layout.addWidget(self.mtl_pending_label)

        mtl_row = QHBoxLayout()
        mtl_row.setSpacing(10)
        mtl_row.addWidget(_make_label("Parallel requests", "fieldLabel"))
        self.mtl_workers = QSpinBox()
        self.mtl_workers.setRange(1, 8)
        self.mtl_workers.setValue(4)
        mtl_row.addWidget(self.mtl_workers)
        mtl_row.addWidget(_make_label("Max lines per run (0 = all)", "fieldLabel"))
        self.mtl_limit = QSpinBox()
        self.mtl_limit.setRange(0, 100000)
        self.mtl_limit.setValue(0)
        mtl_row.addWidget(self.mtl_limit)
        mtl_row.addStretch(1)
        self.run_mtl_btn = QPushButton("Run Google Translate")
        self.run_mtl_btn.setProperty("primary", "true")
        self.run_mtl_btn.clicked.connect(self._run_mtl)
        mtl_row.addWidget(self.run_mtl_btn)
        mtl_layout.addLayout(mtl_row)

        mtl_layout.addWidget(
            _make_label(
                "Parallel requests: how many batches run at once (2-4 is safe against rate limits). "
                "Max lines: stop after N lines to test first (0 translates everything).",
                "mutedText",
                word_wrap=True,
            )
        )
        self.retranslate_chk = QCheckBox("Re-translate existing lines (overwrite Google MT)")
        self.retranslate_chk.setChecked(False)
        mtl_layout.addWidget(self.retranslate_chk)
        mtl_layout.addWidget(
            _make_label(
                "Normally skipped so finished lines are not sent again. "
                "Check this to re-run Google Translate after changing target language "
                "(creates a snapshot and keeps manual edits).",
                "mutedText",
                word_wrap=True,
            )
        )
        layout.addWidget(mtl_card)

        # Stage 2 card
        ai_card = _make_card()
        ai_layout = QVBoxLayout(ai_card)
        ai_layout.setContentsMargins(16, 14, 16, 14)
        ai_layout.setSpacing(10)

        ai_head = QHBoxLayout()
        ai_head.setSpacing(8)
        ai_head.addWidget(_make_label("Stage 2: AI post-editor", "sectionTitle"))
        ai_head.addStretch(1)
        self.manage_models_btn = QPushButton("Provider settings")
        self.manage_models_btn.setIcon(get_icon("settings", self._theme_mode))
        self.manage_models_btn.clicked.connect(self._open_profiles_dialog)
        ai_head.addWidget(self.manage_models_btn)
        ai_layout.addLayout(ai_head)

        model_row = QHBoxLayout()
        model_row.setSpacing(10)
        model_row.addWidget(_make_label("Model", "fieldLabel"))
        self.model_profile_combo = QComboBox()
        self.model_profile_combo.setEditable(False)
        self.model_profile_combo.currentIndexChanged.connect(self._on_model_profile_changed)
        model_row.addWidget(self.model_profile_combo, 1)
        ai_layout.addLayout(model_row)

        self.active_model_meta = _make_label("", "monoMeta", word_wrap=True)
        ai_layout.addWidget(self.active_model_meta)

        opts_row = QHBoxLayout()
        opts_row.setSpacing(10)
        opts_row.addWidget(_make_label("Scene file", "fieldLabel"))
        self.ai_file_combo = QComboBox()
        self.ai_file_combo.setMinimumWidth(160)
        opts_row.addWidget(self.ai_file_combo)
        opts_row.addWidget(_make_label("Batch size", "fieldLabel"))
        self.ai_batch_spin = QSpinBox()
        self.ai_batch_spin.setRange(1, 100)
        self.ai_batch_spin.setValue(25)
        opts_row.addWidget(self.ai_batch_spin)
        self.include_flagged_chk = QCheckBox("Include flagged units")
        opts_row.addWidget(self.include_flagged_chk)
        opts_row.addStretch(1)
        ai_layout.addLayout(opts_row)

        ai_btns = QHBoxLayout()
        ai_btns.setSpacing(8)
        ai_btns.addStretch(1)
        self.dry_run_btn = QPushButton("Preview prompt (dry run)")
        self.dry_run_btn.clicked.connect(self._run_ai_dry_run)
        self.run_ai_btn = QPushButton("Run AI post-edit")
        self.run_ai_btn.setProperty("primary", "true")
        self.run_ai_btn.clicked.connect(self._run_ai_edit)
        ai_btns.addWidget(self.dry_run_btn)
        ai_btns.addWidget(self.run_ai_btn)
        ai_layout.addLayout(ai_btns)

        rev_row = QHBoxLayout()
        rev_row.setSpacing(8)
        rev_row.addWidget(_make_label("Rollback snapshot", "fieldLabel"))
        self.rev_combo = QComboBox()
        self.rev_combo.setMinimumWidth(240)
        rev_row.addWidget(self.rev_combo, 1)
        self.restore_rev_btn = QPushButton("Restore revision")
        self.restore_rev_btn.clicked.connect(self._restore_revision)
        rev_row.addWidget(self.restore_rev_btn)
        ai_layout.addLayout(rev_row)

        layout.addWidget(ai_card)

        # Output log
        log_card = _make_card()
        log_layout = QVBoxLayout(log_card)
        log_layout.setContentsMargins(16, 12, 16, 12)
        log_layout.setSpacing(6)
        log_layout.addWidget(_make_label("Run output", "sectionTitle"))
        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setProperty("mono", "true")
        self.log_box.setMinimumHeight(110)
        self.log_box.setPlaceholderText("Stage 1 / Stage 2 progress and prompt previews appear here.")
        log_layout.addWidget(self.log_box)
        layout.addWidget(log_card)

        # MCP config card
        mcp_card = _make_card()
        mcp_layout = QVBoxLayout(mcp_card)
        mcp_layout.setContentsMargins(16, 14, 16, 14)
        mcp_layout.setSpacing(8)
        mcp_head = QHBoxLayout()
        mcp_head.addWidget(_make_label("External AI agent (MCP stdio)", "sectionTitle"))
        mcp_head.addStretch(1)
        self.copy_mcp_btn = QPushButton("Copy MCP config")
        self.copy_mcp_btn.clicked.connect(self._copy_mcp_config)
        mcp_head.addWidget(self.copy_mcp_btn)
        mcp_layout.addLayout(mcp_head)
        self.mcp_box = QPlainTextEdit()
        self.mcp_box.setReadOnly(True)
        self.mcp_box.setProperty("mono", "true")
        self.mcp_box.setMinimumHeight(120)
        mcp_layout.addWidget(self.mcp_box)
        layout.addWidget(mcp_card)

        layout.addStretch(1)
        main_wrap = QWidget()
        main_layout = QVBoxLayout(main_wrap)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        main_layout.addWidget(_wrap_centered_scroll(body, 960), 1)

        job_bar = QFrame()
        job_bar.setObjectName("jobBar")
        ctrl_row = QHBoxLayout(job_bar)
        ctrl_row.setContentsMargins(24, 10, 24, 10)
        ctrl_row.setSpacing(10)
        self.job_label = _make_label("Idle", "fieldLabel")
        self.job_label.setMinimumWidth(160)
        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_pct_label = _make_label("0%", "monoMeta")
        self.progress_pct_label.setMinimumWidth(36)
        self.progress_pct_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.progress_bar.valueChanged.connect(lambda v: self.progress_pct_label.setText(f"{v}%"))
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self._toggle_pause)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setProperty("danger", "true")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel_job)
        ctrl_row.addWidget(self.job_label)
        ctrl_row.addWidget(self.progress_bar, 1)
        ctrl_row.addWidget(self.progress_pct_label)
        ctrl_row.addWidget(self.pause_btn)
        ctrl_row.addWidget(self.cancel_btn)
        main_layout.addWidget(job_bar)

        self._stack.addWidget(main_wrap)
        self._stack.setCurrentIndex(0)
        prefs = load_run_prefs()
        self.ai_batch_spin.setValue(prefs["batch_size"])
        self.include_flagged_chk.setChecked(prefs["include_flagged"])
        self.mtl_workers.setValue(prefs["mtl_workers"])
        self.mtl_limit.setValue(prefs["mtl_limit"])
        self._reload_model_profiles()

    def apply_theme_visuals(self, mode: str) -> None:
        self._theme_mode = mode
        self.manage_models_btn.setIcon(get_icon("settings", mode))
        _apply_card_shadows(self, mode)

    def _reload_model_profiles(self) -> None:
        self._profiles, self._active_profile_id = load_llm_profiles()
        self.model_profile_combo.blockSignals(True)
        self.model_profile_combo.clear()
        selected_idx = 0
        for idx, p in enumerate(self._profiles):
            label = f"{p['name']} ({p['model']})" if p["model"] and p["model"] not in p["name"] else p["name"]
            self.model_profile_combo.addItem(label, p["id"])
            if p["id"] == self._active_profile_id:
                selected_idx = idx
        self.model_profile_combo.setCurrentIndex(selected_idx)
        self.model_profile_combo.blockSignals(False)
        self._update_active_model_meta()

    def _current_profile(self) -> dict[str, str]:
        pid = str(self.model_profile_combo.currentData() or self._active_profile_id)
        for p in self._profiles:
            if p["id"] == pid:
                return dict(p)
        return dict(self._profiles[0]) if self._profiles else {
            "id": "p-fallback",
            "name": "Custom OpenAI Compatible",
            "provider": "openai_compat",
            "model": "",
            "base_url": "",
            "api_key": "",
        }

    def _update_active_model_meta(self) -> None:
        p = self._current_profile()
        preset = PROVIDER_OPTIONS and PROVIDER_PRESETS.get(p["provider"])
        default_url = preset[1] if preset else ""
        endpoint = p["base_url"] or default_url
        self.active_model_meta.setText(f"{provider_label(p['provider'])} | {endpoint}")

    def _on_model_profile_changed(self) -> None:
        pid = self.model_profile_combo.currentData()
        if not pid:
            return
        self._active_profile_id = str(pid)
        set_active_llm_profile(self._active_profile_id)
        self._update_active_model_meta()

    def _save_run_prefs(self) -> None:
        save_run_prefs(
            batch_size=self.ai_batch_spin.value(),
            include_flagged=self.include_flagged_chk.isChecked(),
            mtl_workers=self.mtl_workers.value(),
            mtl_limit=self.mtl_limit.value(),
        )

    def create_profiles_dialog(self) -> LlmProfilesDialog:
        profiles, active_id = load_llm_profiles()
        return LlmProfilesDialog(profiles, active_id, theme_mode=self._theme_mode, parent=self)

    def _open_profiles_dialog(self) -> None:
        dlg = self.create_profiles_dialog()
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._reload_model_profiles()
            self.banner.show_message("Saved AI model profiles.", "ok")

    def set_project(self, project_dir: Path | None, db_path: Path | None, project: dict[str, Any] | None) -> None:
        self._project_dir = project_dir
        self._db_path = db_path
        self._project = project
        if self._worker is None or not self._worker.isRunning():
            self._active_job_name = ""
            self.job_label.setText("Idle")
            self.progress_bar.setValue(0)
        if not project_dir or not db_path or not project:
            self._stack.setCurrentIndex(0)
            return
        self._stack.setCurrentIndex(1)
        self.mcp_box.setPlainText(json.dumps(build_mcp_client_config(project_dir), indent=2))
        self.refresh()

    def update_project_meta(self, project: dict[str, Any]) -> None:
        self._project = project

    def _on_project_lang_changed(self) -> None:
        if not self._db_path or not self._project:
            return
        if self._worker is not None and self._worker.isRunning():
            return
        new_src = str(self.mtl_source_combo.currentData() or self._project["source_lang"])
        new_tgt = str(self.mtl_target_combo.currentData() or self._project["target_lang"])
        if new_src == self._project["source_lang"] and new_tgt == self._project["target_lang"]:
            return
        with ProjectDB(self._db_path) as db:
            updated = db.update_project_languages(
                self._project["id"],
                source_lang=new_src,
                target_lang=new_tgt,
            )
            stats = db.get_stats(updated["id"])
        self._project = updated
        pending = stats.get("by_status", {}).get(STATUS_PENDING, 0)
        if pending == 0:
            tgt_label = self.mtl_target_combo.currentText()
            self.banner.show_message(
                f"Target language updated to {tgt_label}. Check 'Re-translate existing lines' "
                "and click 'Run Google Translate' to translate existing lines.",
                "info",
            )
        else:
            self.banner.show_message(f"Project languages updated to {new_src} -> {new_tgt}.", "ok")
        self.refresh()
        self.data_changed.emit()

    def refresh(self) -> None:
        if not self._db_path or not self._project:
            return
        self.mtl_source_combo.blockSignals(True)
        self.mtl_target_combo.blockSignals(True)
        _set_combo_by_data(self.mtl_source_combo, str(self._project.get("source_lang", "ja")))
        _set_combo_by_data(self.mtl_target_combo, str(self._project.get("target_lang", "en")))
        self.mtl_source_combo.blockSignals(False)
        self.mtl_target_combo.blockSignals(False)
        self.ai_file_combo.clear()
        self.ai_file_combo.addItem("All files", "")
        self.rev_combo.clear()
        with ProjectDB(self._db_path) as db:
            stats = db.get_stats(self._project["id"])
            for item in db.list_context_files(self._project["id"]):
                self.ai_file_combo.addItem(item["context_file"], item["context_file"])
            revs = db.list_revisions(self._project["id"])
        total = stats.get("unique_units", 0)
        pending = stats.get("by_status", {}).get(STATUS_PENDING, 0)
        src = self._project.get("source_lang", "")
        tgt = self._project.get("target_lang", "")
        if total == 0:
            self.mtl_pending_label.setText(
                f"Language: {src} -> {tgt} | Untranslated lines waiting: 0 (no text extracted yet)."
            )
        elif pending == 0:
            self.mtl_pending_label.setText(
                f"Language: {src} -> {tgt} | Untranslated lines waiting: 0 of {total} (all lines already translated)."
            )
        else:
            self.mtl_pending_label.setText(
                f"Language: {src} -> {tgt} | Untranslated lines waiting: {pending} of {total}."
            )
        for rev in revs:
            self.rev_combo.addItem(f"#{rev['id']} {rev['label']} ({rev['unit_count']} units)", rev["id"])
        self.restore_rev_btn.setEnabled(bool(revs))

    def _set_busy(self, busy: bool) -> None:
        for btn in (
            self.run_mtl_btn,
            self.dry_run_btn,
            self.run_ai_btn,
            self.restore_rev_btn,
            self.manage_models_btn,
        ):
            btn.setEnabled(not busy)
        self.mtl_source_combo.setEnabled(not busy)
        self.mtl_target_combo.setEnabled(not busy)
        self.model_profile_combo.setEnabled(not busy)
        self.retranslate_chk.setEnabled(not busy)
        self.pause_btn.setEnabled(busy)
        self.cancel_btn.setEnabled(busy)
        self.pause_btn.setText("Pause")
        if not busy:
            self.restore_rev_btn.setEnabled(self.rev_combo.count() > 0)

    def _toggle_pause(self) -> None:
        if self._worker is None or not self._worker.isRunning():
            return
        if self._worker.is_paused:
            self._worker.resume()
            self.pause_btn.setText("Pause")
            self.job_label.setText(self._active_job_name)
            self.banner.show_message("Resumed job.", "info")
        else:
            self._worker.pause()
            self.pause_btn.setText("Resume")
            self.job_label.setText(f"{self._active_job_name} (paused)")
            self.banner.show_message("Paused after the current batch finishes.", "info")

    def _cancel_job(self) -> None:
        if self._worker is None or not self._worker.isRunning():
            return
        self._worker.cancel()
        self.pause_btn.setEnabled(False)
        self.cancel_btn.setEnabled(False)
        self.job_label.setText(f"{self._active_job_name} (cancelling...)")
        self.banner.show_message("Cancelling after the current batch finishes (progress is saved)...", "info")

    def _run_mtl(self) -> None:
        if not self._db_path or not self._project:
            return
        if self._worker is not None and self._worker.isRunning():
            return
        workers = self.mtl_workers.value()
        limit_val = self.mtl_limit.value()
        limit = limit_val if limit_val > 0 else None
        retranslate = self.retranslate_chk.isChecked()
        db_path = self._db_path
        pid = self._project["id"]

        self._save_run_prefs()
        self._set_busy(True)
        self._active_job_name = "Stage 1: Google Translate"
        self.job_label.setText(self._active_job_name)
        self.progress_bar.setValue(0)
        self.banner.show_message("Running Google Translate batch...", "info")
        self.log_box.clear()
        self._append_log(
            f"Starting Stage 1 Google Translate ({self._project['source_lang']} -> {self._project['target_lang']})..."
        )

        def job(emit: Any) -> dict[str, Any]:
            translator = GooglePublicTranslator()
            cancel_ev = self._worker.cancel_event if self._worker is not None else None
            pause_ev = self._worker.pause_event if self._worker is not None else None
            with ProjectDB(db_path) as db:
                return translator.translate_project(
                    db,
                    pid,
                    workers=workers,
                    limit=limit,
                    retranslate=retranslate,
                    cancel_event=cancel_ev,
                    pause_event=pause_ev,
                    progress_cb=lambda done, total, s: emit(
                        done,
                        total,
                        f"MTL {done}/{total}: ok={s['translated']} flagged={s['flagged']} failed={s['failed']}",
                    ),
                )

        worker = FunctionWorker(job, self)
        worker.progress.connect(self._on_progress)
        worker.succeeded.connect(self._on_mtl_done)
        worker.failed.connect(self._on_job_failed)
        self._worker = worker
        worker.start()

    def _append_log(self, msg: str) -> None:
        self.log_box.appendPlainText(msg)
        bar = self.log_box.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _on_progress(self, done: int, total: int, msg: str) -> None:
        pct = int((done / total) * 100) if total > 0 else 0
        self.progress_bar.setValue(pct)
        self._append_log(msg)

    def _on_mtl_done(self, summary: dict[str, Any]) -> None:
        self._set_busy(False)
        if summary.get("total", 0) == 0:
            self.progress_bar.setValue(0)
            self.job_label.setText("Idle")
            text = (
                "Nothing to translate: 0 untranslated lines left. "
                "Check 'Re-translate existing lines' to run Google Translate again, "
                "or initialize a new project for another target language."
            )
            self._append_log(text)
            self.banner.show_message(text, "info")
            self.refresh()
            self.data_changed.emit()
            return
        if summary.get("cancelled"):
            self.job_label.setText(f"{self._active_job_name} (cancelled)")
        else:
            self.progress_bar.setValue(100)
            self.job_label.setText(f"{self._active_job_name} (done)")
        verb = "cancelled (progress saved)" if summary.get("cancelled") else "finished"
        snap = f", snapshot={summary['revision_id']}" if summary.get("revision_id") is not None else ""
        text = (
            f"Google Translate {verb}: translated={summary['translated']}, "
            f"flagged={summary['flagged']}, failed={summary['failed']}{snap}."
        )
        self._append_log(text)
        self.banner.show_message(text, "ok" if (summary["failed"] == 0 and not summary.get("cancelled")) else "info")
        self.refresh()
        self.data_changed.emit()

    def _build_llm_client(self) -> LlmClient:
        p = self._current_profile()
        return LlmClient(
            LlmConfig(
                provider=p["provider"],
                model=p["model"],
                base_url=p["base_url"],
                api_key=p["api_key"],
            )
        )

    def _run_ai_dry_run(self) -> None:
        if not self._db_path or not self._project:
            return
        try:
            editor = AiPostEditor(self._build_llm_client())
            with ProjectDB(self._db_path) as db:
                res = editor.process_project(
                    db,
                    self._project["id"],
                    context_file=self.ai_file_combo.currentData() or None,
                    batch_size=self.ai_batch_spin.value(),
                    include_flagged=self.include_flagged_chk.isChecked(),
                    dry_run=True,
                )
        except Exception as exc:  # noqa: BLE001
            self.banner.show_message(f"Dry run failed: {exc}", "error")
            return
        lines = [
            f"Dry run: eligible_units={res['eligible_units']}, chunks={res['chunks']}, "
            f"first_chunk_glossary={res['first_chunk_glossary']}"
        ]
        if res.get("prompt_preview"):
            lines.append("--- Prompt preview (user) ---")
            lines.append(res["prompt_preview"]["user"])
        self.log_box.setPlainText("\n".join(lines))
        self.banner.show_message("Prompt preview generated without calling the LLM.", "ok")

    def _run_ai_edit(self) -> None:
        if not self._db_path or not self._project:
            return
        if self._worker is not None and self._worker.isRunning():
            return
        try:
            client = self._build_llm_client()
        except Exception as exc:  # noqa: BLE001
            self.banner.show_message(f"Invalid LLM config: {exc}", "error")
            return

        db_path = self._db_path
        pid = self._project["id"]
        context_file = self.ai_file_combo.currentData() or None
        batch_size = self.ai_batch_spin.value()
        include_flagged = self.include_flagged_chk.isChecked()

        profile_name = self._current_profile()["name"]
        self._save_run_prefs()
        self._set_busy(True)
        self._active_job_name = "Stage 2: AI post-edit"
        self.job_label.setText(self._active_job_name)
        self.progress_bar.setValue(0)
        self.banner.show_message("Running Stage 2 LLM post-editor...", "info")
        self.log_box.clear()
        self._append_log(f"Starting Stage 2 ({profile_name})...")

        def job(emit: Any) -> dict[str, Any]:
            editor = AiPostEditor(client)
            cancel_ev = self._worker.cancel_event if self._worker is not None else None
            pause_ev = self._worker.pause_event if self._worker is not None else None
            with ProjectDB(db_path) as db:
                return editor.process_project(
                    db,
                    pid,
                    context_file=context_file,
                    batch_size=batch_size,
                    include_flagged=include_flagged,
                    create_snapshot=True,
                    cancel_event=cancel_ev,
                    pause_event=pause_ev,
                    progress_cb=lambda done, total, s: emit(
                        done,
                        total,
                        (
                            f"AI chunk {done}/{total}: updated={s['updated']} "
                            f"flagged={s['flagged']} failed={s['failed']}"
                            + (f" | {s['last_error']}" if s.get("last_error") else "")
                        ),
                    ),
                )

        worker = FunctionWorker(job, self)
        worker.progress.connect(self._on_progress)
        worker.succeeded.connect(self._on_ai_done)
        worker.failed.connect(self._on_job_failed)
        self._worker = worker
        worker.start()

    def _on_ai_done(self, summary: dict[str, Any]) -> None:
        self._set_busy(False)
        if summary.get("cancelled"):
            self.job_label.setText(f"{self._active_job_name} (cancelled)")
        elif summary.get("aborted"):
            self.job_label.setText(f"{self._active_job_name} (stopped)")
        else:
            self.progress_bar.setValue(100)
            self.job_label.setText(f"{self._active_job_name} (done)")
        verb = (
            "cancelled (progress saved)"
            if summary.get("cancelled")
            else ("stopped" if summary.get("aborted") else "finished")
        )
        msg = (
            f"AI post-edit {verb}: updated={summary['updated']}, "
            f"flagged={summary['flagged']}, failed={summary['failed']}, "
            f"snapshot={summary['revision_id']}."
        )
        self._append_log(msg)
        errors = summary.get("errors", [])
        for err in errors:
            self._append_log(f"Error: {err}")
        if errors:
            first_err = str(errors[0])
            if len(first_err) > 180:
                first_err = first_err[:177] + "..."
            banner_msg = f"{msg} First error: {first_err}"
            self.banner.show_message(banner_msg, "error")
        else:
            self.banner.show_message(msg, "ok" if not summary.get("cancelled") else "info")
        self.refresh()
        self.data_changed.emit()

    def _on_job_failed(self, err: str) -> None:
        self._set_busy(False)
        self.job_label.setText(f"{self._active_job_name} (failed)" if self._active_job_name else "Failed")
        self._append_log(f"Failed: {err}")
        self.banner.show_message(f"Job failed: {err}", "error")

    def _restore_revision(self) -> None:
        if not self._db_path or not self._project:
            return
        rev_id = self.rev_combo.currentData()
        if rev_id is None:
            return
        ans = QMessageBox.question(
            self,
            "Restore revision",
            f"Restore translation units to snapshot #{rev_id}? Current AI/manual text not in that snapshot will be replaced.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        with ProjectDB(self._db_path) as db:
            count = db.restore_revision(self._project["id"], int(rev_id))
        self.banner.show_message(f"Restored {count} units from revision #{rev_id}.", "ok")
        self.data_changed.emit()

    def _copy_mcp_config(self) -> None:
        text = self.mcp_box.toPlainText()
        if not text:
            return
        QApplication.clipboard().setText(text)
        self.banner.show_message("Copied MCP client configuration to clipboard.", "ok")


class DeployView(QWidget):
    """Stage, apply with baseline backup, restore original game files, and export ZIP."""

    data_changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._project_dir: Path | None = None
        self._db_path: Path | None = None
        self._project: dict[str, Any] | None = None
        self._worker: FunctionWorker | None = None
        self._bridge: RuntimeBridgeServer | None = None

        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)

        self._empty_wrap = QWidget()
        empty_l = QVBoxLayout(self._empty_wrap)
        empty_l.setContentsMargins(24, 20, 24, 20)
        self._empty_project = _make_empty_state(
            "No project loaded",
            "Open a project in the Project tab to stage, apply, restore, or package patch files.",
        )
        empty_l.addWidget(self._empty_project)
        self._stack.addWidget(self._empty_wrap)

        self._main = QWidget()
        layout = QVBoxLayout(self._main)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)

        layout.addWidget(_make_label("Deploy and export", "viewTitle"))
        self.banner = StatusBanner()
        layout.addWidget(self.banner)

        card = _make_card()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 16, 18, 16)
        card_layout.setSpacing(12)
        self.target_label = _make_label("", "monoMeta", word_wrap=True)
        card_layout.addWidget(self.target_label)

        self.word_wrap_chk = QCheckBox("Auto-wrap long dialogue lines (recommended)")
        self.word_wrap_chk.setChecked(True)
        self.word_wrap_help = _make_label(
            "Prevents translated text from overflowing outside RPG Maker dialogue boxes.",
            "mutedText",
            word_wrap=True,
        )
        card_layout.addWidget(self.word_wrap_chk)
        card_layout.addWidget(self.word_wrap_help)

        self.unity_opts_wrap = QWidget()
        u_layout = QVBoxLayout(self.unity_opts_wrap)
        u_layout.setContentsMargins(0, 0, 0, 0)
        u_layout.setSpacing(6)

        self.online_fallback_chk = QCheckBox("Translate unseen lines on the fly (Google Translate)")
        self.online_fallback_chk.setChecked(True)
        u_layout.addWidget(self.online_fallback_chk)
        u_layout.addWidget(
            _make_label(
                "Automatically translates new text while playing if it is not in your dictionary yet.",
                "mutedText",
                word_wrap=True,
            )
        )

        u_row = QHBoxLayout()
        u_row.setSpacing(8)
        self.sync_btn = QPushButton("Import new text found while playing")
        self.sync_btn.clicked.connect(self._sync_runtime)
        self.bridge_btn = QPushButton("Start live game connection")
        self.bridge_btn.clicked.connect(self._toggle_bridge)
        self.bridge_label = _make_label("Live connection stopped", "monoMeta")
        u_row.addWidget(self.sync_btn)
        u_row.addWidget(self.bridge_btn)
        u_row.addWidget(self.bridge_label, 1)
        u_layout.addLayout(u_row)
        u_layout.addWidget(
            _make_label(
                "Import pulls lines saved during gameplay into your project so AI can refine them. "
                "Live connection sends new text into this app immediately while the game runs.",
                "mutedText",
                word_wrap=True,
            )
        )

        u_layout.addSpacing(6)
        u_layout.addWidget(_make_label("Advanced (troubleshooting)", "fieldLabel"))
        self.compile_fallback_chk = QCheckBox(
            "Rebuild plugin for this specific Unity version (requires .NET SDK)"
        )
        self.compile_fallback_chk.setChecked(False)
        u_layout.addWidget(self.compile_fallback_chk)
        u_layout.addWidget(
            _make_label(
                "Leave unchecked in most cases. Only enable if the default plugin fails to load in an older or unusual Unity game.",
                "mutedText",
                word_wrap=True,
            )
        )
        self.unity_opts_wrap.hide()
        card_layout.addWidget(self.unity_opts_wrap)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.stage_btn = QPushButton("Stage patch only")
        self.stage_btn.clicked.connect(lambda: self._run_apply(stage_only=True))
        self.apply_btn = QPushButton("Apply patch to game")
        self.apply_btn.setProperty("primary", "true")
        self.apply_btn.clicked.connect(self._confirm_and_apply)
        self.restore_btn = QPushButton("Restore original backup")
        self.restore_btn.setProperty("danger", "true")
        self.restore_btn.clicked.connect(self._confirm_and_restore)
        self.export_btn = QPushButton("Export release ZIP")
        self.export_btn.clicked.connect(self._export_zip)
        btn_row.addWidget(self.stage_btn)
        btn_row.addWidget(self.apply_btn)
        btn_row.addWidget(self.export_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.restore_btn)
        card_layout.addLayout(btn_row)
        layout.addWidget(card)

        out_card = _make_card()
        out_layout = QVBoxLayout(out_card)
        out_layout.setContentsMargins(16, 12, 16, 12)
        out_layout.setSpacing(6)
        out_layout.addWidget(_make_label("Operation log", "sectionTitle"))
        self.output_box = QPlainTextEdit()
        self.output_box.setReadOnly(True)
        self.output_box.setProperty("mono", "true")
        self.output_box.setPlaceholderText("Stage, apply, restore, and export results appear here.")
        out_layout.addWidget(self.output_box, 1)
        layout.addWidget(out_card, 1)

        self._main_scroll = _wrap_centered_scroll(self._main, 960)
        self._stack.addWidget(self._main_scroll)
        self._stack.setCurrentWidget(self._empty_wrap)

    def apply_theme_visuals(self, mode: str) -> None:
        _apply_card_shadows(self, mode)

    def stop_bridge(self) -> None:
        if self._bridge is not None:
            self._bridge.stop()
            self._bridge = None
        self.bridge_btn.setText("Start live game connection")
        self.bridge_label.setText("Live connection stopped")

    def set_project(self, project_dir: Path | None, db_path: Path | None, project: dict[str, Any] | None) -> None:
        self.stop_bridge()
        self._project_dir = project_dir
        self._db_path = db_path
        self._project = project
        if not project_dir or not db_path or not project:
            self._stack.setCurrentWidget(self._empty_wrap)
            return
        self._stack.setCurrentWidget(self._main_scroll)
        self.refresh()

    def update_project_meta(self, project: dict[str, Any]) -> None:
        self._project = project

    def refresh(self) -> None:
        if not self._project_dir or not self._project:
            return
        self.target_label.setText(f"Target game folder: {self._project['game_path']}")
        engine = self._project.get("engine_type", "")
        is_rpgm = engine in ("rpgm_mv", "rpgm_mz")
        self.word_wrap_chk.setVisible(is_rpgm)
        self.word_wrap_help.setVisible(is_rpgm)
        self.unity_opts_wrap.setVisible(engine in ("unity_mono", "unity_il2cpp"))
        has_backup = (self._project_dir / "backup" / "manifest.json").is_file()
        self.restore_btn.setEnabled(has_backup)

    def _toggle_bridge(self) -> None:
        if self._project_dir is None:
            return
        if self._bridge is not None and self._bridge.is_running:
            self.stop_bridge()
            self.banner.show_message("Stopped runtime bridge server.", "info")
            return
        try:
            bridge = RuntimeBridgeServer(self._project_dir, host="127.0.0.1", port=17654)
            url = bridge.start_background()
            self._bridge = bridge
            self.bridge_btn.setText("Stop live game connection")
            self.bridge_label.setText(f"Listening at {url}")
            self.banner.show_message(f"Live connection running at {url}. Apply patch to connect the game.", "ok")
        except Exception as exc:  # noqa: BLE001
            self.banner.show_message(f"Failed to start live bridge: {exc}", "error")

    def _sync_runtime(self) -> None:
        if not self._db_path or not self._project:
            return
        try:
            adapter = get_adapter(self._project.get("engine_type", "")) or UnityMonoAdapter()
            with ProjectDB(self._db_path) as db:
                stats = adapter.sync_runtime_captures(
                    self._project["game_path"],
                    db,
                    self._project["id"],
                )
            self.output_box.setPlainText(json.dumps(stats, ensure_ascii=False, indent=2))
            self.banner.show_message(
                f"Synced runtime captures: +{stats['added_units']} units, imported={stats['imported_mtl']}.",
                "ok",
            )
            self.data_changed.emit()
        except Exception as exc:  # noqa: BLE001
            self.banner.show_message(f"Runtime sync failed: {exc}", "error")

    def _set_busy(self, busy: bool) -> None:
        self.stage_btn.setEnabled(not busy)
        self.apply_btn.setEnabled(not busy)
        self.export_btn.setEnabled(not busy)
        if busy:
            self.restore_btn.setEnabled(False)
        else:
            self.refresh()

    def _confirm_and_apply(self) -> None:
        if not self._project:
            return
        ans = QMessageBox.question(
            self,
            "Apply patch",
            f"Write patched files into:\n{self._project['game_path']}\n\nA baseline backup will be preserved automatically.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._run_apply(stage_only=False)

    def _run_apply(self, *, stage_only: bool) -> None:
        if not self._project_dir or not self._db_path or not self._project:
            return
        adapter = get_adapter(self._project["engine_type"])
        if adapter is None:
            self.banner.show_message(f"No adapter for {self._project['engine_type']}.", "error")
            return

        staging_dir = self._project_dir / "staging"
        backup_dir = self._project_dir / "backup"
        try:
            if staging_dir.exists():
                shutil.rmtree(staging_dir)
            with ProjectDB(self._db_path) as db:
                translations = db.get_effective_map(self._project["id"])
            bridge_url = self._bridge.url if (self._bridge is not None and self._bridge.is_running) else ""
            stage_stats = adapter.stage_patch(
                self._project["game_path"],
                translations,
                staging_dir,
                source_lang=self._project["source_lang"],
                target_lang=self._project["target_lang"],
                backup_dir=backup_dir if backup_dir.is_dir() else None,
                enable_word_wrap=self.word_wrap_chk.isChecked(),
                online_fallback=self.online_fallback_chk.isChecked(),
                bridge_url=bridge_url,
                compile_fallback=self.compile_fallback_chk.isChecked(),
            )
            result: dict[str, Any] = {"stage": stage_stats, "staging_dir": str(staging_dir)}
            if not stage_only:
                bak_stats = BackupManager.install_from_staging(
                    self._project["game_path"],
                    staging_dir,
                    backup_dir,
                )
                with ProjectDB(self._db_path) as db:
                    db.record_backup(
                        self._project["id"],
                        bak_stats["backup_dir"],
                        bak_stats["manifest_path"],
                        bak_stats["total_backed_up"],
                        bak_stats["total_added"],
                    )
                result["install"] = bak_stats
                self.banner.show_message(
                    f"Applied {bak_stats['installed_count']} files with baseline backup updated.",
                    "ok",
                )
            else:
                self.banner.show_message(
                    f"Staged {stage_stats['files_written']} files into {staging_dir}.",
                    "ok",
                )
            self.output_box.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))
            self.refresh()
            self.data_changed.emit()
        except Exception as exc:  # noqa: BLE001
            self.banner.show_message(f"Patch operation failed: {exc}", "error")

    def _confirm_and_restore(self) -> None:
        if not self._project_dir or not self._project:
            return
        ans = QMessageBox.question(
            self,
            "Restore backup",
            f"Restore original game files in:\n{self._project['game_path']}\n\nAdded plugin files will be removed.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            res = BackupManager.restore_backup(self._project["game_path"], self._project_dir / "backup")
            self.output_box.setPlainText(json.dumps(res, ensure_ascii=False, indent=2))
            self.banner.show_message(
                f"Restored {res['restored']} original files and removed {res['removed']} added files.",
                "ok",
            )
            self.data_changed.emit()
        except Exception as exc:  # noqa: BLE001
            self.banner.show_message(f"Restore failed: {exc}", "error")

    def _export_zip(self) -> None:
        if not self._project_dir or not self._db_path or not self._project:
            return
        adapter = get_adapter(self._project["engine_type"])
        if adapter is None:
            self.banner.show_message(f"No adapter for {self._project['engine_type']}.", "error")
            return
        default_out = str(self._project_dir / "dist" / f"{_slugify(self._project['name'])}-patch.zip")
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export patch archive",
            default_out,
            "ZIP archives (*.zip)",
        )
        if not out_path:
            return
        try:
            staging_dir = self._project_dir / "staging"
            backup_dir = self._project_dir / "backup"
            if staging_dir.exists():
                shutil.rmtree(staging_dir)
            with ProjectDB(self._db_path) as db:
                translations = db.get_effective_map(self._project["id"])
            bridge_url = self._bridge.url if (self._bridge is not None and self._bridge.is_running) else ""
            stage_stats = adapter.stage_patch(
                self._project["game_path"],
                translations,
                staging_dir,
                source_lang=self._project["source_lang"],
                target_lang=self._project["target_lang"],
                backup_dir=backup_dir if backup_dir.is_dir() else None,
                enable_word_wrap=self.word_wrap_chk.isChecked(),
                online_fallback=self.online_fallback_chk.isChecked(),
                bridge_url=bridge_url,
                compile_fallback=self.compile_fallback_chk.isChecked(),
            )
            readme = adapter.generate_readme(self._project["name"], stage_stats)
            zip_path = package_zip(staging_dir, out_path, readme_text=readme)
            info = {"zip_path": str(zip_path), "size_bytes": zip_path.stat().st_size, "stage": stage_stats}
            self.output_box.setPlainText(json.dumps(info, ensure_ascii=False, indent=2))
            self.banner.show_message(f"Exported patch ZIP: {zip_path.name}", "ok")
        except Exception as exc:  # noqa: BLE001
            self.banner.show_message(f"Export failed: {exc}", "error")
