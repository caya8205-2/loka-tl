"""Main desktop window hosting the 5 loka-tl workbench views."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from loka.core.db import ProjectDB
from loka.ui.theme import (
    add_recent_project,
    build_stylesheet,
    get_icon,
    load_saved_theme,
    save_theme,
)
from loka.ui.views import (
    AiMcpView,
    DeployView,
    GlossaryView,
    ProjectView,
    TranslationsView,
)


def _format_project_indicator(project: dict[str, Any]) -> str:
    return f"{project['name']} ({project['engine_type']}, {project['source_lang']} -> {project['target_lang']})"


class LokaMainWindow(QMainWindow):
    """Top-bar workbench window with 5 views and live light/dark parity toggle."""

    TAB_NAMES = ("Project", "Translations", "Glossary", "AI & MCP", "Deploy")

    def __init__(
        self,
        project_dir: str | Path | None = None,
        *,
        theme_mode: str | None = None,
    ) -> None:
        super().__init__()
        self._theme_mode = theme_mode if theme_mode in ("light", "dark") else load_saved_theme()
        self._project_dir: Path | None = None
        self._db_path: Path | None = None
        self._project: dict[str, Any] | None = None

        self.setWindowTitle("loka")
        self.setMinimumSize(1000, 680)
        self.resize(1240, 800)

        root = QWidget()
        root.setObjectName("rootCanvas")
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # Top navigation bar (modern segmented pill nav, no duplicate wordmark)
        top_bar = QFrame()
        top_bar.setObjectName("topBar")
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(20, 10, 20, 10)
        top_layout.setSpacing(12)

        project_pill = QFrame()
        project_pill.setObjectName("projectPill")
        pill_layout = QHBoxLayout(project_pill)
        pill_layout.setContentsMargins(12, 5, 12, 5)
        pill_layout.setSpacing(0)
        self.project_indicator = QLabel("No project")
        self.project_indicator.setObjectName("projectIndicator")
        pill_layout.addWidget(self.project_indicator)
        top_layout.addWidget(project_pill)

        top_layout.addStretch(1)

        nav_track = QFrame()
        nav_track.setObjectName("navTrack")
        nav_layout = QHBoxLayout(nav_track)
        nav_layout.setContentsMargins(4, 4, 4, 4)
        nav_layout.setSpacing(4)

        self._tab_group = QButtonGroup(self)
        self._tab_group.setExclusive(True)
        self.tab_buttons: list[QPushButton] = []
        for idx, label in enumerate(self.TAB_NAMES):
            btn = QPushButton(label.replace("&", "&&"))
            btn.setObjectName("navTab")
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked, i=idx: self.switch_tab(i))
            self._tab_group.addButton(btn, idx)
            self.tab_buttons.append(btn)
            nav_layout.addWidget(btn)
        top_layout.addWidget(nav_track)

        top_layout.addStretch(1)

        self.theme_toggle_btn = QPushButton()
        self.theme_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_toggle_btn.clicked.connect(self.toggle_theme)
        top_layout.addWidget(self.theme_toggle_btn)

        root_layout.addWidget(top_bar)

        # Main stacked views
        self.stack = QStackedWidget()
        self.project_view = ProjectView()
        self.translations_view = TranslationsView(theme_mode=self._theme_mode)
        self.glossary_view = GlossaryView()
        self.ai_mcp_view = AiMcpView()
        self.deploy_view = DeployView()

        for view in (
            self.project_view,
            self.translations_view,
            self.glossary_view,
            self.ai_mcp_view,
            self.deploy_view,
        ):
            self.stack.addWidget(view)

        root_layout.addWidget(self.stack, 1)
        self.setCentralWidget(root)

        self.project_view.project_opened.connect(self.open_project)
        self.project_view.status_note.connect(lambda msg: self.statusBar().showMessage(msg, 4000))
        self.translations_view.data_changed.connect(self._on_data_changed)
        self.glossary_view.data_changed.connect(self._on_data_changed)
        self.ai_mcp_view.data_changed.connect(self._on_data_changed)
        self.deploy_view.data_changed.connect(self._on_data_changed)

        self._shortcuts = []
        for idx in range(len(self.TAB_NAMES)):
            sc = QShortcut(QKeySequence(f"Ctrl+{idx + 1}"), self)
            sc.activated.connect(lambda i=idx: self.switch_tab(i))
            self._shortcuts.append(sc)

        self.apply_theme(self._theme_mode, persist=False)
        self.switch_tab(0)
        self.statusBar().showMessage("Ready. Open or initialize a project to begin.")

        if project_dir is not None:
            self.open_project(project_dir)

    @property
    def theme_mode(self) -> str:
        return self._theme_mode

    def apply_theme(self, mode: str, *, persist: bool = True) -> None:
        self._theme_mode = mode if mode in ("light", "dark") else "light"
        self.setStyleSheet(build_stylesheet(self._theme_mode))
        self.theme_toggle_btn.setText("Dark mode" if self._theme_mode == "light" else "Light mode")
        self.theme_toggle_btn.setIcon(get_icon("moon" if self._theme_mode == "light" else "sun", self._theme_mode))
        self.translations_view.set_theme_mode(self._theme_mode)
        for view in (
            self.project_view,
            self.translations_view,
            self.glossary_view,
            self.ai_mcp_view,
            self.deploy_view,
        ):
            if hasattr(view, "apply_theme_visuals"):
                view.apply_theme_visuals(self._theme_mode)
        if persist:
            save_theme(self._theme_mode)

    def toggle_theme(self) -> None:
        self.apply_theme("dark" if self._theme_mode == "light" else "light")

    def switch_tab(self, index: int) -> None:
        if 0 <= index < self.stack.count():
            self.stack.setCurrentIndex(index)
            self.tab_buttons[index].setChecked(True)

    def open_project(self, project_dir: str | Path) -> bool:
        proj_root = Path(project_dir).resolve()
        db_path = proj_root / "project.db"
        if not db_path.is_file():
            self.project_view.banner.show_message(f"Project database not found: {db_path}", "error")
            return False
        try:
            with ProjectDB(db_path) as db:
                project = db.get_project()
                stats = db.get_stats(project["id"])
        except Exception as exc:  # noqa: BLE001
            self.project_view.banner.show_message(f"Failed to open project: {exc}", "error")
            return False

        self._project_dir = proj_root
        self._db_path = db_path
        self._project = project
        add_recent_project(proj_root)

        self.project_indicator.setText(_format_project_indicator(project))
        self.project_view.update_project_stats(project, stats)
        self.project_view.refresh_recent()
        self.translations_view.set_project(db_path, project)
        self.glossary_view.set_project(db_path, project)
        self.ai_mcp_view.set_project(proj_root, db_path, project)
        self.deploy_view.set_project(proj_root, db_path, project)
        self.statusBar().showMessage(f"Opened {project['name']} ({stats['unique_units']} unique units).")
        return True

    def closeEvent(self, event: Any) -> None:  # noqa: N802
        self.deploy_view.stop_bridge()
        super().closeEvent(event)

    def _on_data_changed(self) -> None:
        if not self._db_path or not self._project:
            return
        with ProjectDB(self._db_path) as db:
            self._project = db.get_project(self._project["id"])
            stats = db.get_stats(self._project["id"])
        self.project_indicator.setText(_format_project_indicator(self._project))
        self.project_view.update_project_stats(self._project, stats)
        self.translations_view.update_project_meta(self._project)
        self.glossary_view.update_project_meta(self._project)
        self.ai_mcp_view.update_project_meta(self._project)
        self.deploy_view.update_project_meta(self._project)
        if self.sender() is not self.translations_view:
            self.translations_view.reload_units()
        if self.sender() is not self.glossary_view:
            self.glossary_view.refresh()
        self.ai_mcp_view.refresh()
        self.deploy_view.refresh()


def run_app(project_dir: str | Path | None = None) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("loka-tl")
    window = LokaMainWindow(project_dir=project_dir)
    window.show()
    return int(app.exec())
