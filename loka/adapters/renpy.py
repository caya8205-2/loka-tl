"""Ren'Py adapter with safe RPA reading and non-destructive `game/tl/` runtime hook."""

from __future__ import annotations

import io
import json
import pickle
import re
import zlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from loka.adapters.base import EngineAdapter
from loka.core.models import DetectionResult, ExtractedOccurrence
from loka.core.text import has_translatable_text, normalize_source

_CHOICE_RE = re.compile(r'^\s*"((?:\\.|[^"\\])*)"\s*(?:if\s+[^:]+)?:\s*$')
_UI_TEXT_RE = re.compile(r'^\s*(?:textbutton|text)\s+(?:_\(\s*)?"((?:\\.|[^"\\])*)"')
_UNDERSCORE_RE = re.compile(r'_\(\s*"((?:\\.|[^"\\])*)"\s*\)')
_SPEAKER_DIALOG_RE = re.compile(
    r'^\s*(?:([A-Za-z_]\w*)|"((?:\\.|[^"\\])*)")\s+"((?:\\.|[^"\\])*)"'
)
_NARRATOR_RE = re.compile(r'^\s*"((?:\\.|[^"\\])*)"(?:\s+with\s+.+|\s*\([^)]*\))?\s*$')

_NON_DIALOG_KEYWORDS = frozenset(
    {
        "image",
        "define",
        "default",
        "label",
        "jump",
        "call",
        "show",
        "scene",
        "play",
        "stop",
        "voice",
        "music",
        "sound",
        "return",
        "python",
        "if",
        "elif",
        "else",
        "while",
        "for",
        "with",
        "init",
        "transform",
        "screen",
        "style",
        "window",
        "pause",
        "nvl",
        "text",
        "textbutton",
        "tooltip",
        "add",
        "frame",
        "vbox",
        "hbox",
        "action",
        "key",
        "font",
        "color",
        "background",
        "hover_background",
        "idle_background",
        "insensitive_background",
        "selected_background",
    }
)

_HOOK_TEMPLATE = '''init -1 python:
    import io
    import json
    import os

    _loka_tl_dir = os.path.join(config.gamedir, "tl", "{target_lang}")
    _loka_map_path = os.path.join(_loka_tl_dir, "loka_translations.json")
    _loka_missing_path = os.path.join(_loka_tl_dir, "loka_missing.log")
    _loka_map = {{}}
    _loka_seen_missing = set()

    if os.path.isfile(_loka_map_path):
        try:
            with io.open(_loka_map_path, "r", encoding="utf-8") as _fh:
                _raw = json.load(_fh)
                if isinstance(_raw, dict):
                    _loka_map = _raw
        except Exception:
            _loka_map = {{}}

    def _loka_log_missing(src):
        if not src or src in _loka_seen_missing:
            return
        _loka_seen_missing.add(src)
        try:
            with io.open(_loka_missing_path, "a", encoding="utf-8") as _fh:
                _fh.write(src.replace("\\n", "\\\\n") + "\\n")
        except Exception:
            pass

    def _loka_translate(text):
        if not text:
            return text
        if text in _loka_map:
            return _loka_map[text]
        norm = text.replace("\\r\\n", "\\n")
        if norm in _loka_map:
            return _loka_map[norm]
        if "\\n" in norm:
            parts = norm.split("\\n")
            changed = False
            out = []
            for p in parts:
                if p in _loka_map:
                    out.append(_loka_map[p])
                    changed = True
                else:
                    out.append(p)
            if changed:
                return "\\n".join(out)
        if any(ord(c) > 127 for c in norm):
            _loka_log_missing(norm)
        return text

    config.say_menu_text_filter = _loka_translate
    config.replace_text = _loka_translate
'''


class _RestrictedUnpickler(pickle.Unpickler):
    """Safe unpickler that blocks every global class/function lookup."""

    def find_class(self, module: str, name: str) -> Any:
        raise pickle.UnpicklingError(f"Forbidden global in RPA index: {module}.{name}")


def _unescape_rpy(raw: str) -> str:
    return (
        raw.replace(r"\\", "\x00")
        .replace(r"\"", '"')
        .replace(r"\'", "'")
        .replace(r"\n", "\n")
        .replace(r"\t", "\t")
        .replace("\x00", "\\")
    )


def _escape_rpy(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def read_rpa_rpy_files(rpa_path: Path | str) -> list[tuple[str, str]]:
    """Safely extract UTF-8 `.rpy` scripts from RPA-2.0 or RPA-3.0 archives."""
    path = Path(rpa_path)
    results: list[tuple[str, str]] = []
    with path.open("rb") as fh:
        header = fh.readline().decode("ascii", errors="ignore").strip()
        parts = header.split()
        if not parts:
            return results
        version = parts[0]
        if version == "RPA-3.0" and len(parts) >= 3:
            offset = int(parts[1], 16)
            key = int(parts[2], 16)
        elif version == "RPA-2.0" and len(parts) >= 2:
            offset = int(parts[1], 16)
            key = 0
        else:
            return results

        fh.seek(offset)
        raw_index = zlib.decompress(fh.read())
        index = _RestrictedUnpickler(io.BytesIO(raw_index), encoding="bytes").load()
        if not isinstance(index, dict):
            return results

        for raw_name, entries in sorted(index.items(), key=lambda kv: str(kv[0])):
            name = raw_name.decode("utf-8", errors="ignore") if isinstance(raw_name, bytes) else str(raw_name)
            norm_name = name.replace("\\", "/").lstrip("/")
            if not norm_name.lower().endswith(".rpy") or norm_name.lower().startswith("tl/"):
                continue
            if not isinstance(entries, (list, tuple)) or not entries:
                continue
            chunks: list[bytes] = []
            for entry in entries:
                if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                    continue
                e_off = int(entry[0]) ^ key
                e_len = int(entry[1]) ^ key
                prefix = entry[2] if len(entry) >= 3 and isinstance(entry[2], bytes) else b""
                fh.seek(e_off)
                chunks.append(prefix + fh.read(e_len))
            content = b"".join(chunks).decode("utf-8-sig", errors="replace")
            results.append((norm_name, content))
    return results


def extract_rpy_text(
    content: str,
    context_file: str,
    source_lang: str = "ja",
) -> list[ExtractedOccurrence]:
    """Extract ordered dialogue, choices, and UI strings from a Ren'Py `.rpy` script."""
    occurrences: list[ExtractedOccurrence] = []
    order = 0
    in_translate_indent: int | None = None

    def emit(text: str, line_no: int, category: str, speaker: str = "") -> None:
        nonlocal order
        if text and has_translatable_text(text, source_lang):
            occurrences.append(
                ExtractedOccurrence(
                    source_text=text,
                    context_file=context_file,
                    context_key=f"L{line_no}",
                    order_index=order,
                    category=category,
                    speaker=speaker,
                    raw_text=text,
                )
            )
            order += 1

    for line_no, raw_line in enumerate(content.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if in_translate_indent is not None:
            if indent > in_translate_indent:
                continue
            in_translate_indent = None

        if stripped.startswith("translate ") and stripped.endswith(":"):
            in_translate_indent = indent
            continue

        m_choice = _CHOICE_RE.match(raw_line)
        if m_choice:
            emit(_unescape_rpy(m_choice.group(1)), line_no, "choice")
            continue

        m_ui = _UI_TEXT_RE.match(raw_line)
        if m_ui:
            emit(_unescape_rpy(m_ui.group(1)), line_no, "ui")
            continue

        u_hits = list(_UNDERSCORE_RE.finditer(raw_line))
        if u_hits:
            for hit in u_hits:
                emit(_unescape_rpy(hit.group(1)), line_no, "ui")
            continue

        m_spk = _SPEAKER_DIALOG_RE.match(raw_line)
        if m_spk:
            ident = m_spk.group(1) or ""
            quoted_spk = m_spk.group(2)
            if ident and ident in _NON_DIALOG_KEYWORDS:
                continue
            speaker = _unescape_rpy(quoted_spk) if quoted_spk is not None else ident
            emit(_unescape_rpy(m_spk.group(3)), line_no, "dialog", speaker=speaker)
            continue

        m_nar = _NARRATOR_RE.match(raw_line)
        if m_nar:
            emit(_unescape_rpy(m_nar.group(1)), line_no, "dialog")

    return occurrences


class RenpyAdapter(EngineAdapter):
    engine_id = "renpy"
    display_name = "Ren'Py"

    def detect(self, game_dir: Path | str) -> DetectionResult | None:
        root = Path(game_dir).resolve()
        if not ((root / "renpy").is_dir() and (root / "game").is_dir()):
            return None
        game_sub = root / "game"
        rpy_count = sum(1 for _ in game_sub.rglob("*.rpy"))
        rpa_count = sum(1 for _ in game_sub.glob("*.rpa"))
        return DetectionResult(
            engine_id=self.engine_id,
            display_name=self.display_name,
            game_dir=str(root),
            supported=True,
            mode="runtime_plugin",
            details={
                "rpy_files": rpy_count,
                "rpa_files": rpa_count,
            },
        )

    def extract(
        self,
        game_dir: Path | str,
        source_lang: str = "ja",
    ) -> list[ExtractedOccurrence]:
        root = Path(game_dir).resolve()
        game_sub = root / "game"
        if not game_sub.is_dir():
            raise FileNotFoundError(f"Ren'Py game/ folder not found in {root}")

        occurrences: list[ExtractedOccurrence] = []

        # 1. Loose game/**/*.rpy (excluding game/tl/)
        for rpy_path in sorted(game_sub.rglob("*.rpy")):
            rel = rpy_path.relative_to(game_sub).as_posix()
            if rel.lower().startswith("tl/"):
                continue
            try:
                content = rpy_path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError):
                continue
            occurrences.extend(extract_rpy_text(content, rel, source_lang=source_lang))

        # 2. Safe .rpa archive extraction
        for rpa_path in sorted(game_sub.glob("*.rpa")):
            try:
                entries = read_rpa_rpy_files(rpa_path)
            except (OSError, zlib.error, pickle.UnpicklingError, ValueError):
                continue
            for rel_name, content in entries:
                occurrences.extend(
                    extract_rpy_text(content, f"{rpa_path.name}:{rel_name}", source_lang=source_lang)
                )

        # 3. Runtime missing logs (if hook ran previously)
        tl_dir = game_sub / "tl"
        if tl_dir.is_dir():
            seen: set[str] = set()
            order = 0
            for missing_log in sorted(tl_dir.rglob("loka_missing.log")):
                try:
                    for line in missing_log.read_text(encoding="utf-8-sig").splitlines():
                        src = line.replace("\\n", "\n").strip()
                        if src and has_translatable_text(src, source_lang) and src not in seen:
                            seen.add(src)
                            occurrences.append(
                                ExtractedOccurrence(
                                    source_text=src,
                                    context_file="RenpyRuntime",
                                    context_key=f"missing[{order}]",
                                    order_index=order,
                                    category="runtime_capture",
                                )
                            )
                            order += 1
                except OSError:
                    continue

        return occurrences

    def stage_patch(
        self,
        game_dir: Path | str,
        translations: Mapping[str, str],
        staging_dir: Path | str,
        source_lang: str = "ja",
        backup_dir: Path | str | None = None,
        target_lang: str = "en",
        **options: Any,
    ) -> dict[str, Any]:
        stage_root = Path(staging_dir).resolve()
        tl_out = stage_root / "game" / "tl" / target_lang
        tl_out.mkdir(parents=True, exist_ok=True)

        clean_map: dict[str, str] = {
            normalize_source(k): v
            for k, v in translations.items()
            if isinstance(k, str) and isinstance(v, str) and v
        }

        # 1. Runtime JSON dictionary
        (tl_out / "loka_translations.json").write_text(
            json.dumps(clean_map, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        # 2. Non-destructive Ren'Py runtime hook
        (tl_out / "loka_hook.rpy").write_text(
            _HOOK_TEMPLATE.format(target_lang=target_lang),
            encoding="utf-8",
            newline="\n",
        )

        # 3. Native translate strings file (for UI strings and fallback lookups)
        str_lines = [f"translate {target_lang} strings:", ""]
        for src, dst in sorted(clean_map.items()):
            str_lines.append(f'    old "{_escape_rpy(src)}"')
            str_lines.append(f'    new "{_escape_rpy(dst)}"')
            str_lines.append("")
        (tl_out / "loka_strings.rpy").write_text(
            "\n".join(str_lines),
            encoding="utf-8",
            newline="\n",
        )

        return {
            "files_written": 3,
            "entries_exported": len(clean_map),
            "target_lang": target_lang,
        }

    def generate_readme(self, project_name: str, stats: Mapping[str, Any]) -> str:
        lang = stats.get("target_lang", "en")
        return (
            f"# {project_name} - Ren'Py Translation Patch\n\n"
            f"Generated by **loka-tl** (non-destructive `game/tl/{lang}/` hook).\n\n"
            f"## Summary\n\n"
            f"- Entries exported: {stats.get('entries_exported', 0)}\n"
            f"- Files created: {stats.get('files_written', 0)}\n\n"
            f"## Install\n\n"
            f"Extract `game/tl/{lang}/loka_*` into the game folder.\n\n"
            f"## Uninstall\n\n"
            f"Delete `game/tl/{lang}/loka_translations.json`, `loka_hook.rpy`, "
            f"`loka_strings.rpy` (and compiled `.rpyc` copies if created), "
            f"or run `loka restore <project_dir>`.\n"
        )
