"""RPG Maker MV (NW.js) engine adapter."""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from loka.adapters.base import EngineAdapter
from loka.core.models import DetectionResult, ExtractedOccurrence
from loka.core.text import (
    has_translatable_text,
    normalize_punctuation,
    normalize_source,
    preserve_whitespace,
)

_MAP_FILE_RE = re.compile(r"^Map\d+\.json$")
_ESCAPE_RE = re.compile(r"(\\[A-Za-z_]+(?:\[(?:[^\[\]]|\[[^\]]*\])*\])?|\\[\s\S])")
_ACTIVE_MSG_RE = re.compile(r"(<ActiveMessage\s*[:：]\s*[「『\"])(.*?)([」』\"]\s*>)")
_SPEAKER_BRACKET_RE = re.compile(r"^\s*(?:\\C\[\d+\])?[【\[]([^】\]]+)[】\]]\s*(?:\\C\[\d+\])?\s*$")
_DTEXT_PREFIX_RE = re.compile(r"^(D_TEXT\s+)(.*?)(\s+\d+)?$")
_PLUGINS_JS_RE = re.compile(r"^(.*?var\s+\$plugins\s*=\s*)(\[.*\])(\s*;?\s*)$", re.S)

_DB_FIELDS: dict[str, tuple[str, ...]] = {
    "Actors.json": ("name", "profile"),
    "Classes.json": ("name",),
    "Skills.json": ("name", "description", "message1", "message2"),
    "Items.json": ("name", "description"),
    "Weapons.json": ("name", "description"),
    "Armors.json": ("name", "description"),
    "Enemies.json": ("name",),
    "States.json": ("name", "message1", "message2", "message3", "message4"),
    "Tilesets.json": ("name",),
    "Animations.json": ("name",),
}

_SYSTEM_TOP_KEYS = (
    "elements",
    "armorTypes",
    "equipTypes",
    "weaponTypes",
    "skillTypes",
    "currencyUnit",
    "gameTitle",
    "magicSkills",
)

_WORD_WRAP_ASSET = (
    Path(__file__).resolve().parent.parent
    / "runtime_assets"
    / "rpgm_mv"
    / "Loka_MessageWrap.js"
)

_DEFAULT_MENU_ASSET = (
    Path(__file__).resolve().parent.parent
    / "runtime_assets"
    / "rpgm_mv"
    / "Loka_DefaultMenu.js"
)

_PLUGIN_NAME_NORM_RE = re.compile(r"[^a-z0-9]+")
_CUSTOM_MENU_UI_PLUGINS: frozenset[str] = frozenset(
    {
        "mogtitlecommands",
        "mogtittlecommands",
        "mogtitlepicturecom",
        "mogtittlepicturecom",
        "mogscenemenu",
        "mogscenemenufilerename",
        "titlepicturecom",
        "titlecommandpicture",
        "titlepicturecommands",
        "srdtitlecommandcustomizer",
        "galvcustomtitle",
        "galvtitlepicturecom",
        "dktitlepicturecommands",
        "dktoolstitlepicturecommands",
        "pkdtitlepicturecom",
        "menupicturecom",
    }
)


def _is_custom_menu_ui_plugin(name: Any) -> bool:
    if not isinstance(name, str) or not name:
        return False
    return _PLUGIN_NAME_NORM_RE.sub("", name.lower()) in _CUSTOM_MENU_UI_PLUGINS


def _compact_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        fh.write(_compact_json(data))


def _iter_command_lists(obj: Any, path_prefix: str = "") -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """Yield `(context_path, command_list)` pairs while preserving game order."""
    if isinstance(obj, dict):
        lst = obj.get("list")
        if isinstance(lst, list) and lst and all(isinstance(x, dict) and "code" in x for x in lst):
            yield (path_prefix or "list"), lst
        for key, val in obj.items():
            if key == "list" and val is lst:
                continue
            child_path = f"{path_prefix}.{key}" if path_prefix else str(key)
            yield from _iter_command_lists(val, child_path)
    elif isinstance(obj, list):
        for idx, val in enumerate(obj):
            child_path = f"{path_prefix}[{idx}]"
            yield from _iter_command_lists(val, child_path)


def _split_dtext_command(cmd_text: str) -> tuple[str, list[str], str]:
    """Split `D_TEXT <body> [fontSize]` into `(prefix, body_parts, suffix)`."""
    m = _DTEXT_PREFIX_RE.match(cmd_text)
    if not m:
        return "", _ESCAPE_RE.split(cmd_text), ""
    prefix = m.group(1) or ""
    body = m.group(2) or ""
    suffix = m.group(3) or ""
    return prefix, _ESCAPE_RE.split(body), suffix


def _is_speaker_header(text: str) -> str | None:
    m = _SPEAKER_BRACKET_RE.match(text)
    if not m:
        return None
    return m.group(1).strip()


class RpgmMvAdapter(EngineAdapter):
    engine_id = "rpgm_mv"
    display_name = "RPG Maker MV (NW.js)"
    _asset_prefix: str = "www"
    _extract_101_speaker: bool = False

    def _rel(self, subpath: str) -> str:
        return f"{self._asset_prefix}/{subpath}" if self._asset_prefix else subpath

    def detect(self, game_dir: Path | str) -> DetectionResult | None:
        root = Path(game_dir).resolve()
        data_dir = root / Path(*self._rel("data").split("/"))
        sys_json = data_dir / "System.json"
        if not sys_json.is_file():
            return None
        map_count = sum(1 for p in data_dir.iterdir() if _MAP_FILE_RE.match(p.name))
        return DetectionResult(
            engine_id=self.engine_id,
            display_name=self.display_name,
            game_dir=str(root),
            supported=True,
            mode="direct_patch",
            details={
                "data_dir": str(data_dir),
                "has_package_json": (root / "package.json").is_file(),
                "has_nw_exe": (root / "nw.exe").is_file(),
                "has_game_exe": (root / "Game.exe").is_file(),
                "has_plugins_js": (root / Path(*self._rel("js/plugins.js").split("/"))).is_file(),
                "map_count": map_count,
            },
        )

    def extract(
        self,
        game_dir: Path | str,
        source_lang: str = "ja",
    ) -> list[ExtractedOccurrence]:
        root = Path(game_dir).resolve()
        data_dir = root / Path(*self._rel("data").split("/"))
        if not data_dir.is_dir():
            raise FileNotFoundError(f"{self.display_name} data folder not found: {data_dir}")

        occurrences: list[ExtractedOccurrence] = []

        def emit(
            text: Any,
            *,
            context_file: str,
            context_key: str,
            order_index: int,
            category: str,
            speaker: str = "",
        ) -> None:
            if isinstance(text, str) and has_translatable_text(text, source_lang):
                occurrences.append(
                    ExtractedOccurrence(
                        source_text=text,
                        context_file=context_file,
                        context_key=context_key,
                        order_index=order_index,
                        category=category,
                        speaker=speaker,
                        raw_text=text,
                    )
                )

        # 1. Command-bearing files: Map*.json, CommonEvents.json, Troops.json
        map_files = sorted(p.name for p in data_dir.iterdir() if _MAP_FILE_RE.match(p.name))
        cmd_files = map_files + [
            fn for fn in ("CommonEvents.json", "Troops.json") if (data_dir / fn).is_file()
        ]
        for fn in cmd_files:
            data = _read_json(data_dir / fn)
            order = 0
            if fn.startswith("Map") and isinstance(data, dict):
                dn = data.get("displayName")
                if isinstance(dn, str) and has_translatable_text(dn, source_lang):
                    emit(
                        dn,
                        context_file=fn,
                        context_key="displayName",
                        order_index=order,
                        category="map_display_name",
                    )
                    order += 1

            for list_path, commands in _iter_command_lists(data):
                active_speaker = ""
                for cmd_idx, cmd in enumerate(commands):
                    code = cmd.get("code")
                    par = cmd.get("parameters", [])
                    key_base = f"{list_path}[{cmd_idx}]"

                    if code == 101:
                        speaker_name = (
                            par[4]
                            if self._extract_101_speaker
                            and len(par) >= 5
                            and isinstance(par[4], str)
                            and par[4]
                            else ""
                        )
                        if speaker_name:
                            emit(
                                speaker_name,
                                context_file=fn,
                                context_key=f"{key_base}.speaker",
                                order_index=order,
                                category="speaker_name",
                                speaker=speaker_name,
                            )
                            order += 1
                            active_speaker = speaker_name
                        else:
                            active_speaker = par[0] if par and isinstance(par[0], str) else ""
                    elif code in (401, 405):
                        text = par[0] if par and isinstance(par[0], str) else ""
                        header = _is_speaker_header(text) if code == 401 else None
                        if header:
                            active_speaker = header
                        emit(
                            text,
                            context_file=fn,
                            context_key=key_base,
                            order_index=order,
                            category="dialog" if code == 401 else "scroll_text",
                            speaker=active_speaker,
                        )
                        order += 1
                    elif code == 102 and par and isinstance(par[0], list):
                        for choice_idx, choice in enumerate(par[0]):
                            emit(
                                choice,
                                context_file=fn,
                                context_key=f"{key_base}.choice[{choice_idx}]",
                                order_index=order,
                                category="choice",
                                speaker=active_speaker,
                            )
                            order += 1
                    elif code == 108 and par and isinstance(par[0], str) and "<ActiveMessage" in par[0]:
                        m = _ACTIVE_MSG_RE.search(par[0])
                        target = m.group(2) if m else par[0]
                        emit(
                            target,
                            context_file=fn,
                            context_key=key_base,
                            order_index=order,
                            category="active_message",
                        )
                        order += 1
                    elif code in (356, 655) and par and isinstance(par[0], str) and _DTEXT_PREFIX_RE.match(par[0]):
                        _, parts, _ = _split_dtext_command(par[0])
                        for part_idx, part in enumerate(parts):
                            if not part or _ESCAPE_RE.fullmatch(part):
                                continue
                            piece = part.strip()
                            if has_translatable_text(piece, source_lang):
                                emit(
                                    piece,
                                    context_file=fn,
                                    context_key=f"{key_base}.dtext[{part_idx}]",
                                    order_index=order,
                                    category="dtext",
                                )
                                order += 1
                    elif code in (122, 320, 324):
                        for p_idx, val in enumerate(par):
                            if isinstance(val, str) and has_translatable_text(val, source_lang):
                                emit(
                                    val,
                                    context_file=fn,
                                    context_key=f"{key_base}.p[{p_idx}]",
                                    order_index=order,
                                    category="var_string",
                                )
                                order += 1

        # 2. Database JSON files
        for fn, keys in _DB_FIELDS.items():
            fp = data_dir / fn
            if not fp.is_file():
                continue
            items = _read_json(fp)
            order = 0
            for idx, item in enumerate(items):
                if not isinstance(item, dict):
                    continue
                for k in keys:
                    val = item.get(k)
                    if isinstance(val, str) and has_translatable_text(val, source_lang):
                        emit(
                            val,
                            context_file=fn,
                            context_key=f"[{idx}].{k}",
                            order_index=order,
                            category=f"db.{fn[:-5].lower()}",
                        )
                        order += 1

        # 3. MapInfos.json
        map_infos_path = data_dir / "MapInfos.json"
        if map_infos_path.is_file():
            items = _read_json(map_infos_path)
            order = 0
            for idx, item in enumerate(items):
                if isinstance(item, dict) and isinstance(item.get("name"), str):
                    emit(
                        item["name"],
                        context_file="MapInfos.json",
                        context_key=f"[{idx}].name",
                        order_index=order,
                        category="map_info",
                    )
                    order += 1

        # 4. System.json
        sys_path = data_dir / "System.json"
        if sys_path.is_file():
            sys_data = _read_json(sys_path)
            order = 0

            def walk_terms(obj: Any, key_path: str) -> None:
                nonlocal order
                if isinstance(obj, str):
                    if has_translatable_text(obj, source_lang):
                        emit(
                            obj,
                            context_file="System.json",
                            context_key=key_path,
                            order_index=order,
                            category="system",
                        )
                        order += 1
                elif isinstance(obj, dict):
                    for k, v in obj.items():
                        walk_terms(v, f"{key_path}.{k}")
                elif isinstance(obj, list):
                    for i, v in enumerate(obj):
                        walk_terms(v, f"{key_path}[{i}]")

            walk_terms(sys_data.get("terms", {}), "terms")
            for k in _SYSTEM_TOP_KEYS:
                if k in sys_data:
                    walk_terms(sys_data[k], k)

        return occurrences

    def stage_patch(
        self,
        game_dir: Path | str,
        translations: Mapping[str, str],
        staging_dir: Path | str,
        source_lang: str = "ja",
        backup_dir: Path | str | None = None,
        enable_word_wrap: bool = True,
        force_default_menu: bool = False,
        **options: Any,
    ) -> dict[str, Any]:
        game_root = Path(game_dir).resolve()
        stage_root = Path(staging_dir).resolve()
        data_rel = self._rel("data")
        out_data = stage_root / Path(*data_rel.split("/"))
        out_data.mkdir(parents=True, exist_ok=True)

        backup_files_root: Path | None = None
        if backup_dir is not None:
            candidate = Path(backup_dir).resolve() / "files"
            if candidate.is_dir():
                backup_files_root = candidate

        def resolve_source(rel_posix: str) -> Path:
            if backup_files_root is not None:
                bak_file = backup_files_root / Path(*rel_posix.split("/"))
                if bak_file.is_file():
                    return bak_file
            return game_root / Path(*rel_posix.split("/"))

        norm_map: dict[str, str] = {
            normalize_source(k): normalize_punctuation(v)
            for k, v in translations.items()
            if isinstance(k, str) and isinstance(v, str) and v
        }

        strings_replaced = 0
        missing: set[str] = set()
        files_written = 0

        def tr(text: str, strip_single_u3000: bool = False) -> str:
            nonlocal strings_replaced
            if not isinstance(text, str) or not has_translatable_text(text, source_lang):
                if (
                    strip_single_u3000
                    and isinstance(text, str)
                    and text.startswith("\u3000")
                    and not text.startswith("\u3000\u3000")
                ):
                    return text[1:]
                return text
            key = normalize_source(text)
            if key not in norm_map:
                missing.add(key)
                return text
            out = preserve_whitespace(text, norm_map[key], strip_single_u3000=strip_single_u3000)
            if out != text:
                strings_replaced += 1
            return out

        def apply_dtext(cmd_text: str) -> str:
            prefix, parts, suffix = _split_dtext_command(cmd_text)
            rebuilt: list[str] = []
            for part in parts:
                if not part:
                    continue
                if _ESCAPE_RE.fullmatch(part) or not has_translatable_text(part, source_lang):
                    rebuilt.append(part)
                    continue
                piece = part.strip()
                lead = part[: len(part) - len(part.lstrip())]
                trail = part[len(part.rstrip()) :]
                rebuilt.append(lead + tr(piece) + trail)
            return prefix + "".join(rebuilt) + suffix

        # Gather union of data filenames from baseline backup and game folder.
        data_names: set[str] = set()
        for base in (
            game_root / Path(*data_rel.split("/")),
            backup_files_root / Path(*data_rel.split("/")) if backup_files_root else None,
        ):
            if base is not None and base.is_dir():
                for p in base.iterdir():
                    if p.is_file() and p.suffix.lower() == ".json":
                        data_names.add(p.name)

        # 1. Command-bearing files
        cmd_names = sorted(fn for fn in data_names if _MAP_FILE_RE.match(fn)) + [
            fn for fn in ("CommonEvents.json", "Troops.json") if fn in data_names
        ]
        for fn in cmd_names:
            src_file = resolve_source(f"{data_rel}/{fn}")
            data = _read_json(src_file)
            before = _compact_json(data)

            if fn.startswith("Map") and isinstance(data, dict) and isinstance(data.get("displayName"), str):
                data["displayName"] = tr(data["displayName"])

            for _, commands in _iter_command_lists(data):
                for cmd in commands:
                    code = cmd.get("code")
                    par = cmd.get("parameters", [])
                    if code == 101 and self._extract_101_speaker and len(par) >= 5 and isinstance(par[4], str):
                        par[4] = tr(par[4])
                    elif code in (401, 405):
                        if par and isinstance(par[0], str):
                            par[0] = tr(par[0], strip_single_u3000=True)
                    elif code == 102 and par and isinstance(par[0], list):
                        par[0] = [tr(x) if isinstance(x, str) else x for x in par[0]]
                    elif code == 108 and par and isinstance(par[0], str) and "<ActiveMessage" in par[0]:
                        par[0] = _ACTIVE_MSG_RE.sub(
                            lambda m: m.group(1) + tr(m.group(2)) + m.group(3),
                            par[0],
                            count=1,
                        )
                    elif code in (356, 655) and par and isinstance(par[0], str) and _DTEXT_PREFIX_RE.match(par[0]):
                        par[0] = apply_dtext(par[0])
                    elif code in (122, 320, 324):
                        for i, val in enumerate(par):
                            if isinstance(val, str):
                                par[i] = tr(val)

            if _compact_json(data) != before:
                _write_json(out_data / fn, data)
                files_written += 1

        # 2. Database files
        for fn, keys in _DB_FIELDS.items():
            if fn not in data_names:
                continue
            data = _read_json(resolve_source(f"{data_rel}/{fn}"))
            before = _compact_json(data)
            for item in data:
                if not isinstance(item, dict):
                    continue
                for k in keys:
                    if isinstance(item.get(k), str):
                        item[k] = tr(item[k])
            if _compact_json(data) != before:
                _write_json(out_data / fn, data)
                files_written += 1

        # 3. MapInfos.json
        if "MapInfos.json" in data_names:
            data = _read_json(resolve_source(f"{data_rel}/MapInfos.json"))
            before = _compact_json(data)
            for item in data:
                if isinstance(item, dict) and isinstance(item.get("name"), str):
                    item["name"] = tr(item["name"])
            if _compact_json(data) != before:
                _write_json(out_data / "MapInfos.json", data)
                files_written += 1

        # 4. System.json
        if "System.json" in data_names:
            sys_data = _read_json(resolve_source(f"{data_rel}/System.json"))
            before = _compact_json(sys_data)

            def walk_replace(obj: Any) -> Any:
                if isinstance(obj, str):
                    return tr(obj)
                if isinstance(obj, dict):
                    for k in list(obj.keys()):
                        obj[k] = walk_replace(obj[k])
                    return obj
                if isinstance(obj, list):
                    for i in range(len(obj)):
                        obj[i] = walk_replace(obj[i])
                    return obj
                return obj

            if "terms" in sys_data:
                sys_data["terms"] = walk_replace(sys_data["terms"])
            for k in _SYSTEM_TOP_KEYS:
                if k in sys_data:
                    sys_data[k] = walk_replace(sys_data[k])

            if _compact_json(sys_data) != before:
                _write_json(out_data / "System.json", sys_data)
                files_written += 1

        # 5. Optional generic JS plugins (word-wrap and default menu fallback)
        word_wrap_enabled = False
        default_menu_enabled = False
        disabled_menu_plugins: list[str] = []
        js_rel = self._rel("js")
        plugins_js_src = resolve_source(f"{js_rel}/plugins.js")
        want_wrap = bool(enable_word_wrap and _WORD_WRAP_ASSET.is_file())
        want_menu = bool(force_default_menu and _DEFAULT_MENU_ASSET.is_file())
        if (want_wrap or want_menu) and plugins_js_src.is_file():
            raw_js = plugins_js_src.read_text(encoding="utf-8-sig")
            match = _PLUGINS_JS_RE.match(raw_js)
            if not match:
                raise ValueError(f"Could not parse plugins.js structure: {plugins_js_src}")
            prefix, body, suffix = match.group(1), match.group(2), match.group(3)
            plugins = json.loads(body)

            out_js_dir = stage_root / Path(*js_rel.split("/"))
            out_plugins_dir = out_js_dir / "plugins"
            out_plugins_dir.mkdir(parents=True, exist_ok=True)

            if want_wrap:
                existing_wrap = next(
                    (p for p in plugins if isinstance(p, dict) and p.get("name") == "Loka_MessageWrap"),
                    None,
                )
                if existing_wrap is None:
                    plugins.append(
                        {
                            "name": "Loka_MessageWrap",
                            "status": True,
                            "description": "Generic escape-aware word-wrap for Window_Message and optional Window_Help auto-fit.",
                            "parameters": {
                                "LeftMarginNoFace": "24",
                                "RightMargin": "24",
                                "EnableHelpAutoFit": "true",
                            },
                        }
                    )
                else:
                    existing_wrap["status"] = True
                shutil.copy2(_WORD_WRAP_ASSET, out_plugins_dir / "Loka_MessageWrap.js")
                files_written += 1
                word_wrap_enabled = True

            if want_menu:
                # Disable known picture/custom-layout title & menu plugins so their update hooks do not crash or hide the window.
                for p in plugins:
                    if isinstance(p, dict) and p.get("status") and _is_custom_menu_ui_plugin(p.get("name")):
                        p["status"] = False
                        disabled_menu_plugins.append(str(p["name"]))
                # Always place Loka_DefaultMenu last so it wraps custom title/menu plugins safely.
                plugins = [
                    p for p in plugins if not (isinstance(p, dict) and p.get("name") == "Loka_DefaultMenu")
                ]
                plugins.append(
                    {
                        "name": "Loka_DefaultMenu",
                        "status": True,
                        "description": "Restore standard RPG Maker MV/MZ title and main menu command windows.",
                        "parameters": {
                            "RestoreTitleMenu": "true",
                            "RestoreInGameMenu": "true",
                        },
                    }
                )
                shutil.copy2(_DEFAULT_MENU_ASSET, out_plugins_dir / "Loka_DefaultMenu.js")
                files_written += 1
                default_menu_enabled = True

            lines = [_compact_json(p) for p in plugins]
            out_plugins_js = prefix + "[\n" + ",\n".join(lines) + "\n]" + suffix
            with (out_js_dir / "plugins.js").open("w", encoding="utf-8", newline="") as fh:
                fh.write(out_plugins_js)
            files_written += 1

        return {
            "files_written": files_written,
            "strings_replaced": strings_replaced,
            "missing_count": len(missing),
            "word_wrap_enabled": word_wrap_enabled,
            "force_default_menu": default_menu_enabled,
            "disabled_menu_plugins": disabled_menu_plugins,
        }

    def generate_readme(self, project_name: str, stats: Mapping[str, Any]) -> str:
        word_wrap = "Included (`www/js/plugins/Loka_MessageWrap.js`)" if stats.get("word_wrap_enabled") else "Disabled"
        default_menu = (
            "Enabled (`www/js/plugins/Loka_DefaultMenu.js`)"
            if stats.get("force_default_menu")
            else "Disabled"
        )
        overrides_line = (
            f"- Custom asset overrides: {stats.get('overrides_applied', 0)}\n"
            if stats.get("overrides_applied", 0)
            else ""
        )
        return (
            f"# {project_name} - Translation Patch\n\n"
            f"Generated by **loka-tl** for RPG Maker MV (NW.js).\n\n"
            f"## Summary\n\n"
            f"- Files patched: {stats.get('files_written', 0)}\n"
            f"- Strings replaced: {stats.get('strings_replaced', 0)}\n"
            f"- Missing strings: {stats.get('missing_count', 0)}\n"
            f"- Word-wrap plugin: {word_wrap}\n"
            f"- Default menu fallback: {default_menu}\n"
            f"{overrides_line}\n"
            f"## Install\n\n"
            f"1. Back up your game's `www/` folder first.\n"
            f"2. Extract this archive into the game folder (the folder containing `Game.exe` / `nw.exe` and `www/`).\n"
            f"3. Merge and overwrite files when prompted.\n\n"
            f"## Uninstall\n\n"
            f"Restore the original `www/` folder from your backup (or run `loka restore <project_dir>` if installed via CLI).\n"
        )
