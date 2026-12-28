"""Hallmark Coral Studio design tokens (light + dark parity), icons, QSS, and Qt prefs."""

from __future__ import annotations

import json
import math
import tempfile
import uuid
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QGraphicsDropShadowEffect, QWidget

TOKENS: dict[str, dict[str, str]] = {
    "light": {
        "paper": "#F5F1EC",
        "paper_2": "#ECE6DE",
        "surface": "#FFFFFF",
        "ink": "#211C19",
        "ink_2": "#463E38",
        "muted": "#635A53",
        "rule": "#E3DDD4",
        "rule_2": "#C9C0B5",
        "accent": "#C24527",
        "accent_hover": "#A7381D",
        "accent_soft": "#FBE8E2",
        "accent_ink": "#FFFFFF",
        "focus": "#C24527",
        "status_ok": "#1F6B46",
        "status_warn": "#8D5512",
        "status_err": "#B42B26",
        "banner_ok_bg": "#E7F4ED",
        "banner_err_bg": "#FCE8E6",
        "banner_info_bg": "#EFEAE2",
        "diff_add_bg": "#E4F3EB",
        "diff_del_bg": "#FBE6E4",
    },
    "dark": {
        "paper": "#161413",
        "paper_2": "#1E1B19",
        "surface": "#25211F",
        "ink": "#F4EFEA",
        "ink_2": "#D5CBC2",
        "muted": "#A89E94",
        "rule": "#36302C",
        "rule_2": "#4E4640",
        "accent": "#E57858",
        "accent_hover": "#EE8B6D",
        "accent_soft": "#3D2721",
        "accent_ink": "#161413",
        "focus": "#E57858",
        "status_ok": "#6AC492",
        "status_warn": "#E2AF5E",
        "status_err": "#F27E76",
        "banner_ok_bg": "#1E3529",
        "banner_err_bg": "#3D2220",
        "banner_info_bg": "#2B2623",
        "diff_add_bg": "#20382B",
        "diff_del_bg": "#3F2321",
    },
}

PROVIDER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Custom (OpenAI Compatible)", "openai_compat"),
    ("Ollama (Local)", "ollama"),
    ("LM Studio (Local)", "lmstudio"),
    ("OpenAI", "openai"),
    ("Google Gemini", "gemini"),
    ("Anthropic Claude", "anthropic"),
    ("OpenRouter", "openrouter"),
)

_PROVIDER_LABELS: dict[str, str] = {key: label for label, key in PROVIDER_OPTIONS}

_FONT_SANS = '"Segoe UI Variable Text", "Segoe UI", "Yu Gothic UI", "Meiryo", "Noto Sans", sans-serif'
_FONT_MONO = '"Cascadia Mono", "Consolas", monospace'


def provider_label(key: str) -> str:
    return _PROVIDER_LABELS.get(key, key)


def _relative_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    if len(h) != 6:
        raise ValueError(f"Expected 6-digit hex color, got {hex_color!r}")
    channels = []
    for i in (0, 2, 4):
        c = int(h[i : i + 2], 16) / 255.0
        channels.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast_ratio(hex_fg: str, hex_bg: str) -> float:
    """Return WCAG 2.1 contrast ratio between two `#RRGGBB` colors."""
    l1 = _relative_luminance(hex_fg)
    l2 = _relative_luminance(hex_bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def _icon_path(icon_dir: Path, name: str, color_hex: str) -> Path:
    safe_hex = color_hex.lstrip("#").lower()
    return icon_dir / f"{name}_{safe_hex}.png"


def _render_icon(fp: Path, name: str, color_hex: str) -> None:
    size = 12 if name in ("down", "up", "check") else (14 if name == "plus" else 16)
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(color_hex))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)

    if name == "down":
        pen.setWidthF(1.6)
        painter.setPen(pen)
        painter.drawPolyline([QPointF(2.5, 4.2), QPointF(6.0, 7.8), QPointF(9.5, 4.2)])
    elif name == "up":
        pen.setWidthF(1.6)
        painter.setPen(pen)
        painter.drawPolyline([QPointF(2.5, 7.8), QPointF(6.0, 4.2), QPointF(9.5, 7.8)])
    elif name == "check":
        pen.setWidthF(1.9)
        painter.setPen(pen)
        painter.drawPolyline([QPointF(2.4, 6.2), QPointF(5.0, 8.9), QPointF(9.7, 3.4)])
    elif name == "plus":
        pen.setWidthF(1.7)
        painter.setPen(pen)
        painter.drawLine(QPointF(7.0, 2.8), QPointF(7.0, 11.2))
        painter.drawLine(QPointF(2.8, 7.0), QPointF(11.2, 7.0))
    elif name == "settings":
        # Minimal horizontal sliders mark
        pen.setWidthF(1.4)
        painter.setPen(pen)
        for y, knob_x in ((4.0, 5.5), (8.0, 10.5), (12.0, 6.5)):
            painter.drawLine(QPointF(2.2, y), QPointF(13.8, y))
            painter.setBrush(QColor(color_hex))
            painter.drawEllipse(QPointF(knob_x, y), 1.7, 1.7)
            painter.setBrush(Qt.BrushStyle.NoBrush)
    elif name == "sun":
        pen.setWidthF(1.4)
        painter.setPen(pen)
        painter.drawEllipse(QPointF(8.0, 8.0), 3.1, 3.1)
        for deg in range(0, 360, 45):
            rad = math.radians(deg)
            x1 = 8.0 + math.cos(rad) * 5.2
            y1 = 8.0 + math.sin(rad) * 5.2
            x2 = 8.0 + math.cos(rad) * 6.7
            y2 = 8.0 + math.sin(rad) * 6.7
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
    elif name == "moon":
        pen.setWidthF(1.4)
        painter.setPen(pen)
        painter.setBrush(QColor(color_hex))
        # Draw crescent using composition clear
        painter.drawEllipse(QRectF(2.6, 2.6, 10.8, 10.8))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        painter.drawEllipse(QRectF(6.2, 1.6, 9.6, 9.6))

    painter.end()
    pm.save(str(fp), "PNG")


def _ensure_control_icons(mode: str) -> dict[str, str]:
    """Generate cached antialiased PNG icons for QSS controls and action buttons."""
    if QGuiApplication.instance() is None:
        return {}
    t = TOKENS[mode if mode in TOKENS else "light"]
    icon_dir = Path(tempfile.gettempdir()) / "loka_ui_icons"
    icon_dir.mkdir(parents=True, exist_ok=True)
    specs = {
        "down": t["ink_2"],
        "up": t["ink_2"],
        "check": t["accent_ink"],
        "settings": t["ink_2"],
        "sun": t["ink_2"],
        "moon": t["ink_2"],
        "plus": t["ink_2"],
    }
    paths: dict[str, str] = {}
    for name, color_hex in specs.items():
        fp = _icon_path(icon_dir, name, color_hex)
        if not fp.is_file():
            _render_icon(fp, name, color_hex)
        paths[name] = fp.as_posix()
    return paths


def get_icon(name: str, mode: str = "light") -> QIcon:
    """Return a cached QIcon tinted for the active theme mode."""
    paths = _ensure_control_icons(mode)
    path = paths.get(name)
    return QIcon(path) if path else QIcon()


def apply_card_shadow(widget: QWidget, mode: str = "light") -> None:
    """Apply a subtle elevation shadow matching the current theme mode."""
    eff = widget.graphicsEffect()
    if not isinstance(eff, QGraphicsDropShadowEffect):
        eff = QGraphicsDropShadowEffect(widget)
        widget.setGraphicsEffect(eff)
    eff.setBlurRadius(18)
    eff.setOffset(0, 3)
    if mode == "dark":
        eff.setColor(QColor(0, 0, 0, 56))
    else:
        eff.setColor(QColor(35, 30, 27, 16))


def build_stylesheet(mode: str = "light") -> str:
    """Build complete Qt stylesheet strictly from `TOKENS[mode]`."""
    t = TOKENS[mode if mode in TOKENS else "light"]
    icons = _ensure_control_icons(mode)
    down_rule = f'image: url("{icons["down"]}"); width: 10px; height: 10px;' if "down" in icons else ""
    up_rule = f'image: url("{icons["up"]}"); width: 9px; height: 9px;' if "up" in icons else ""
    spin_down_rule = f'image: url("{icons["down"]}"); width: 9px; height: 9px;' if "down" in icons else ""
    check_rule = f'image: url("{icons["check"]}");' if "check" in icons else ""
    return f"""/* Hallmark · shape: app screen · genre: modern-minimal · theme: coral · deal: manual · modes: light+dark · v2.0.0 */
QMainWindow, QWidget#rootCanvas, QDialog {{
    background-color: {t['paper']};
    color: {t['ink']};
    font-family: {_FONT_SANS};
    font-size: 13px;
}}

QWidget {{
    color: {t['ink']};
    font-family: {_FONT_SANS};
    font-size: 13px;
}}

QFrame#topBar {{
    background-color: {t['surface']};
    border-bottom: 1px solid {t['rule']};
}}

QFrame#projectPill {{
    background-color: {t['paper_2']};
    border: 1px solid {t['rule']};
    border-radius: 8px;
}}

QLabel#projectIndicator {{
    color: {t['ink_2']};
    font-size: 12px;
    font-weight: 500;
    background-color: transparent;
}}

QFrame#navTrack {{
    background-color: {t['paper_2']};
    border: 1px solid {t['rule']};
    border-radius: 10px;
}}

QPushButton#navTab {{
    background-color: transparent;
    color: {t['muted']};
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 6px 14px;
    min-height: 22px;
    font-weight: 500;
}}

QPushButton#navTab:hover {{
    color: {t['ink']};
    background-color: transparent;
}}

QPushButton#navTab:checked {{
    background-color: {t['surface']};
    color: {t['accent']};
    border: 1px solid {t['rule_2']};
    font-weight: 600;
}}

QPushButton#navTab:focus {{
    outline: none;
    border: 2px solid {t['focus']};
}}

QFrame#jobBar {{
    background-color: {t['surface']};
    border-top: 1px solid {t['rule']};
}}

QLabel#viewTitle {{
    font-size: 21px;
    font-weight: 600;
    color: {t['ink']};
}}

QLabel#sectionTitle {{
    font-size: 14px;
    font-weight: 600;
    color: {t['ink']};
}}

QLabel#fieldLabel {{
    font-size: 12px;
    font-weight: 500;
    color: {t['muted']};
}}

QLabel#mutedText {{
    font-size: 12px;
    color: {t['muted']};
}}

QLabel#monoMeta {{
    font-family: {_FONT_MONO};
    font-size: 12px;
    color: {t['ink_2']};
}}

QLabel#statValue {{
    font-size: 20px;
    font-weight: 600;
    color: {t['ink']};
}}

QLabel#statLabel {{
    font-size: 12px;
    color: {t['muted']};
}}

QLabel#tagCheckOk {{
    font-size: 12px;
    font-weight: 500;
    color: {t['status_ok']};
}}

QLabel#tagCheckErr {{
    font-size: 12px;
    font-weight: 500;
    color: {t['status_err']};
}}

QFrame[card="true"] {{
    background-color: {t['surface']};
    border: 1px solid {t['rule']};
    border-radius: 12px;
}}

QFrame[statTile="true"] {{
    background-color: {t['paper']};
    border: 1px solid {t['rule']};
    border-radius: 9px;
}}

QFrame[dropzone="true"] {{
    background-color: {t['paper']};
    border: 1px dashed {t['rule_2']};
    border-radius: 10px;
}}

QFrame[role="banner"][tone="info"] {{
    background-color: {t['banner_info_bg']};
    border: 1px solid {t['rule_2']};
    border-radius: 8px;
}}

QFrame[role="banner"][tone="ok"] {{
    background-color: {t['banner_ok_bg']};
    border: 1px solid {t['status_ok']};
    border-radius: 8px;
}}

QFrame[role="banner"][tone="error"] {{
    background-color: {t['banner_err_bg']};
    border: 1px solid {t['status_err']};
    border-radius: 8px;
}}

QLabel#bannerText {{
    color: {t['ink']};
    font-size: 13px;
}}

QPushButton {{
    background-color: {t['surface']};
    color: {t['ink']};
    border: 1px solid {t['rule_2']};
    border-radius: 8px;
    padding: 6px 14px;
    min-height: 26px;
    font-weight: 500;
}}

QPushButton:hover {{
    background-color: {t['paper_2']};
    border-color: {t['ink_2']};
}}

QPushButton:pressed {{
    background-color: {t['rule']};
}}

QPushButton:disabled {{
    background-color: {t['paper_2']};
    color: {t['muted']};
    border-color: {t['rule']};
}}

QPushButton:focus {{
    border: 2px solid {t['focus']};
}}

QPushButton[primary="true"] {{
    background-color: {t['accent']};
    color: {t['accent_ink']};
    border: 1px solid {t['accent']};
    font-weight: 600;
}}

QPushButton[primary="true"]:hover {{
    background-color: {t['accent_hover']};
    border-color: {t['accent_hover']};
}}

QPushButton[primary="true"]:disabled {{
    background-color: {t['paper_2']};
    color: {t['muted']};
    border-color: {t['rule']};
}}

QPushButton[primary="true"]:focus {{
    border: 2px solid {t['ink']};
}}

QPushButton[danger="true"] {{
    color: {t['status_err']};
    border-color: {t['status_err']};
    background-color: {t['surface']};
}}

QPushButton[danger="true"]:hover {{
    background-color: {t['banner_err_bg']};
}}

QPushButton[danger="true"]:disabled {{
    background-color: {t['paper_2']};
    color: {t['muted']};
    border-color: {t['rule']};
}}

QLineEdit, QComboBox, QSpinBox {{
    background-color: {t['surface']};
    color: {t['ink']};
    border: 1px solid {t['rule_2']};
    border-radius: 8px;
    padding: 6px 11px;
    min-height: 26px;
    selection-background-color: {t['accent_soft']};
    selection-color: {t['ink']};
}}

QLineEdit:hover, QComboBox:hover, QSpinBox:hover {{
    border-color: {t['ink_2']};
}}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border: 2px solid {t['focus']};
}}

QPlainTextEdit, QTextEdit {{
    background-color: {t['surface']};
    color: {t['ink']};
    border: 1px solid {t['rule_2']};
    border-radius: 8px;
    padding: 8px 10px;
    selection-background-color: {t['accent_soft']};
    selection-color: {t['ink']};
}}

QPlainTextEdit[mono="true"], QTextEdit[mono="true"] {{
    font-family: {_FONT_MONO};
    font-size: 12px;
}}

QComboBox {{
    padding-right: 30px;
}}

QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 26px;
    border-left: 1px solid {t['rule']};
    border-top-right-radius: 7px;
    border-bottom-right-radius: 7px;
    background-color: transparent;
}}

QComboBox::down-arrow {{
    {down_rule}
}}

QSpinBox {{
    padding-right: 24px;
}}

QSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 20px;
    border-left: 1px solid {t['rule']};
    border-bottom: 1px solid {t['rule']};
    border-top-right-radius: 7px;
    background-color: {t['paper_2']};
}}

QSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 20px;
    border-left: 1px solid {t['rule']};
    border-bottom-right-radius: 7px;
    background-color: {t['paper_2']};
}}

QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
    background-color: {t['rule']};
}}

QSpinBox::up-arrow {{
    {up_rule}
}}

QSpinBox::down-arrow {{
    {spin_down_rule}
}}

QComboBox QAbstractItemView {{
    background-color: {t['surface']};
    color: {t['ink']};
    border: 1px solid {t['rule_2']};
    border-radius: 8px;
    padding: 4px;
    outline: none;
    selection-background-color: {t['accent_soft']};
    selection-color: {t['ink']};
}}

QTableView, QTableWidget, QListWidget {{
    background-color: {t['surface']};
    alternate-background-color: {t['paper']};
    color: {t['ink']};
    border: 1px solid {t['rule']};
    border-radius: 10px;
    gridline-color: transparent;
    outline: none;
    selection-background-color: {t['accent_soft']};
    selection-color: {t['ink']};
}}

QTableView::item, QTableWidget::item {{
    padding: 6px 10px;
    border: none;
    border-bottom: 1px solid {t['rule']};
}}

QListWidget::item {{
    padding: 8px 10px;
    border-radius: 6px;
    margin: 2px 4px;
}}

QTableView::item:selected, QTableWidget::item:selected, QListWidget::item:selected {{
    background-color: {t['accent_soft']};
    color: {t['ink']};
}}

QHeaderView::section {{
    background-color: {t['paper_2']};
    color: {t['muted']};
    border: none;
    border-bottom: 1px solid {t['rule_2']};
    padding: 8px 10px;
    font-weight: 600;
    font-size: 12px;
}}

QProgressBar {{
    background-color: {t['paper_2']};
    border: none;
    border-radius: 4px;
    height: 8px;
    max-height: 8px;
    text-align: center;
    color: {t['ink']};
}}

QProgressBar::chunk {{
    background-color: {t['accent']};
    border-radius: 4px;
}}

QCheckBox {{
    color: {t['ink']};
    spacing: 9px;
}}

QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 5px;
    border: 1px solid {t['rule_2']};
    background-color: {t['surface']};
}}

QCheckBox::indicator:hover {{
    border-color: {t['accent']};
}}

QCheckBox::indicator:checked {{
    background-color: {t['accent']};
    border-color: {t['accent']};
    {check_rule}
}}

QCheckBox::indicator:disabled {{
    background-color: {t['paper_2']};
    border-color: {t['rule']};
}}

QCheckBox::indicator:focus {{
    border: 2px solid {t['focus']};
}}

QSplitter::handle {{
    background-color: {t['rule']};
    height: 2px;
}}

QScrollArea {{
    border: none;
    background-color: transparent;
}}

QScrollArea > QWidget > QWidget {{
    background-color: transparent;
}}

QScrollBar:vertical {{
    background-color: {t['paper_2']};
    border-left: 1px solid {t['rule']};
    width: 12px;
    margin: 0px;
}}

QScrollBar::handle:vertical {{
    background-color: {t['muted']};
    border-radius: 4px;
    min-height: 36px;
    margin: 2px;
}}

QScrollBar::handle:vertical:hover {{
    background-color: {t['ink_2']};
}}

QScrollBar::handle:vertical:pressed {{
    background-color: {t['ink']};
}}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
    width: 0px;
    background: none;
    border: none;
}}

QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
}}

QScrollBar:horizontal {{
    background-color: {t['paper_2']};
    border-top: 1px solid {t['rule']};
    height: 12px;
    margin: 0px;
}}

QScrollBar::handle:horizontal {{
    background-color: {t['muted']};
    border-radius: 4px;
    min-width: 36px;
    margin: 2px;
}}

QScrollBar::handle:horizontal:hover {{
    background-color: {t['ink_2']};
}}

QScrollBar::handle:horizontal:pressed {{
    background-color: {t['ink']};
}}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
    height: 0px;
    background: none;
    border: none;
}}

QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: none;
}}

QAbstractScrollArea::corner {{
    background-color: {t['paper_2']};
    border: none;
}}

QStatusBar {{
    background-color: {t['surface']};
    color: {t['muted']};
    border-top: 1px solid {t['rule']};
    font-size: 12px;
}}

QMessageBox {{
    background-color: {t['surface']};
    color: {t['ink']};
}}
"""


def _settings() -> QSettings:
    return QSettings("loka-tl", "desktop")


def load_saved_theme() -> str:
    val = str(_settings().value("theme_mode", "light"))
    return val if val in TOKENS else "light"


def save_theme(mode: str) -> None:
    _settings().setValue("theme_mode", mode if mode in TOKENS else "light")


def load_recent_projects() -> list[str]:
    raw = _settings().value("recent_projects", [])
    if isinstance(raw, str):
        items = [raw] if raw else []
    elif isinstance(raw, (list, tuple)):
        items = [str(x) for x in raw if x]
    else:
        items = []
    return [p for p in items if (Path(p) / "project.db").is_file()][:10]


def add_recent_project(project_dir: str | Path) -> list[str]:
    norm = str(Path(project_dir).resolve())
    items = [norm] + [p for p in load_recent_projects() if Path(p).resolve() != Path(norm)]
    items = items[:10]
    _settings().setValue("recent_projects", items)
    return items


def _normalize_profile(raw: dict[str, Any]) -> dict[str, str]:
    pid = str(raw.get("id") or f"p-{uuid.uuid4().hex[:8]}").strip()
    prov = str(raw.get("provider") or "openai_compat").strip()
    if prov not in _PROVIDER_LABELS:
        prov = "openai_compat"
    name = str(raw.get("name") or provider_label(prov)).strip()
    return {
        "id": pid,
        "name": name or provider_label(prov),
        "provider": prov,
        "model": str(raw.get("model") or "").strip(),
        "base_url": str(raw.get("base_url") or "").strip(),
        "api_key": str(raw.get("api_key") or "").strip(),
    }


def _default_profiles() -> tuple[list[dict[str, str]], str]:
    profiles = [
        {
            "id": "p-custom-default",
            "name": "Custom OpenAI Compatible",
            "provider": "openai_compat",
            "model": "",
            "base_url": "",
            "api_key": "",
        },
        {
            "id": "p-ollama-default",
            "name": "Ollama (Local)",
            "provider": "ollama",
            "model": "qwen2.5:14b",
            "base_url": "http://localhost:11434/v1",
            "api_key": "",
        },
    ]
    return profiles, profiles[0]["id"]


def load_llm_profiles() -> tuple[list[dict[str, str]], str]:
    """Load saved LLM profiles, auto-migrating legacy per-provider QSettings keys."""
    s = _settings()
    raw_json = s.value("llm/profiles_json", "")
    if isinstance(raw_json, str) and raw_json.strip():
        try:
            loaded = json.loads(raw_json)
            if isinstance(loaded, list):
                profiles = [_normalize_profile(item) for item in loaded if isinstance(item, dict)]
                if profiles:
                    active_id = str(s.value("llm/active_profile_id", "") or "")
                    if not any(p["id"] == active_id for p in profiles):
                        active_id = profiles[0]["id"]
                    return profiles, active_id
        except json.JSONDecodeError:
            pass

    # Migrate legacy llm/providers/<key> entries so existing user config is preserved.
    legacy_last = str(s.value("llm/last_provider", "openai_compat") or "openai_compat")
    migrated: list[dict[str, str]] = []
    active_id = ""
    for label, key in PROVIDER_OPTIONS:
        prefix = f"llm/providers/{key}"
        model = str(s.value(f"{prefix}/model", "") or "").strip()
        base_url = str(s.value(f"{prefix}/base_url", "") or "").strip()
        api_key = str(s.value(f"{prefix}/api_key", "") or "").strip()
        if model or base_url or api_key:
            pid = f"p-legacy-{key}"
            migrated.append(
                {
                    "id": pid,
                    "name": f"{label} ({model})" if model else label,
                    "provider": key,
                    "model": model,
                    "base_url": base_url,
                    "api_key": api_key,
                }
            )
            if key == legacy_last:
                active_id = pid

    if migrated:
        if not active_id:
            active_id = migrated[0]["id"]
        save_llm_profiles(migrated, active_id)
        return migrated, active_id

    return _default_profiles()


def save_llm_profiles(profiles: list[dict[str, str]], active_id: str) -> None:
    """Persist the multi-profile LLM list and selected profile ID."""
    clean = [_normalize_profile(p) for p in profiles]
    if not clean:
        clean, active_id = _default_profiles()
    if not any(p["id"] == active_id for p in clean):
        active_id = clean[0]["id"]
    s = _settings()
    s.setValue("llm/profiles_json", json.dumps(clean, ensure_ascii=False))
    s.setValue("llm/active_profile_id", active_id)
    s.sync()


def set_active_llm_profile(profile_id: str) -> None:
    s = _settings()
    s.setValue("llm/active_profile_id", profile_id)
    s.sync()


def load_active_llm_profile() -> dict[str, str]:
    profiles, active_id = load_llm_profiles()
    for profile in profiles:
        if profile["id"] == active_id:
            return dict(profile)
    return dict(profiles[0])


def load_run_prefs() -> dict[str, Any]:
    s = _settings()
    return {
        "batch_size": int(s.value("llm/batch_size", 25) or 25),
        "include_flagged": str(s.value("llm/include_flagged", "true")).lower() == "true",
        "mtl_workers": int(s.value("mtl/workers", 4) or 4),
        "mtl_limit": int(s.value("mtl/limit", 0) or 0),
    }


def save_run_prefs(
    *,
    batch_size: int = 25,
    include_flagged: bool = True,
    mtl_workers: int = 4,
    mtl_limit: int = 0,
) -> None:
    s = _settings()
    s.setValue("llm/batch_size", int(batch_size))
    s.setValue("llm/include_flagged", "true" if include_flagged else "false")
    s.setValue("mtl/workers", int(mtl_workers))
    s.setValue("mtl/limit", int(mtl_limit))
    s.sync()


def load_llm_settings(provider: str | None = None) -> dict[str, Any]:
    """Return active LLM profile merged with persisted Stage 1/Stage 2 run options."""
    profile = load_active_llm_profile()
    if provider is not None:
        profiles, _active = load_llm_profiles()
        for item in profiles:
            if item["provider"] == provider:
                profile = dict(item)
                break
    prefs = load_run_prefs()
    return {**profile, **prefs}


def save_llm_settings(
    provider: str,
    *,
    model: str,
    base_url: str,
    api_key: str,
    batch_size: int = 25,
    include_flagged: bool = True,
    mtl_workers: int = 4,
    mtl_limit: int = 0,
) -> None:
    """Update the active matching profile (or append one) and save run prefs."""
    profiles, active_id = load_llm_profiles()
    updated = False
    for item in profiles:
        if item["id"] == active_id and item["provider"] == provider:
            item["model"] = model
            item["base_url"] = base_url
            item["api_key"] = api_key
            updated = True
            break
    if not updated:
        new_id = f"p-{uuid.uuid4().hex[:8]}"
        profiles.append(
            _normalize_profile(
                {
                    "id": new_id,
                    "name": f"{provider_label(provider)} ({model})" if model else provider_label(provider),
                    "provider": provider,
                    "model": model,
                    "base_url": base_url,
                    "api_key": api_key,
                }
            )
        )
        active_id = new_id
    save_llm_profiles(profiles, active_id)
    save_run_prefs(
        batch_size=batch_size,
        include_flagged=include_flagged,
        mtl_workers=mtl_workers,
        mtl_limit=mtl_limit,
    )
