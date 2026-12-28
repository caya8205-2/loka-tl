"""Static Unity asset pre-extractor (UnityPy + stripped TypeTree + StreamingAssets)."""

from __future__ import annotations

import json
import re
import struct
from pathlib import Path
from typing import Any

from loka.core.models import ExtractedOccurrence
from loka.core.text import has_translatable_text

_ASSET_EXT_RE = re.compile(
    r"(?:^Assets/|\.(?:png|jpg|jpeg|webp|tga|wav|ogg|mp3|prefab|shader|mat|asset|fbx|bytes|dll)$)",
    re.I,
)
_TMP_PUNCT_CHARS = frozenset(")]｝〕〉》」』】〙〗〟’”｠»ヽヾー([{〔〈《「『【〘〖〝‘“｟«!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~・。、！？…‥　")
_ASSET_FILE_RE = re.compile(r"^(?:level\d+|resources\.assets|sharedassets\d+\.assets)$", re.I)


def _is_noise_string(text: str) -> bool:
    if not text or not text.strip():
        return True
    for ch in text:
        code = ord(ch)
        if code < 0x20 and ch not in ("\n", "\r", "\t"):
            return True
    if _ASSET_EXT_RE.search(text.strip()):
        return True
    if len(text) >= 12:
        punct_count = sum(1 for ch in text if ch in _TMP_PUNCT_CHARS)
        if punct_count / len(text) > 0.35:
            return True
    return False


def extract_aligned_utf8_strings(raw: bytes, source_lang: str = "ja") -> list[str]:
    """Scan 4-byte aligned Unity serialized UTF-8 strings from raw MonoBehaviour bytes."""
    found: list[str] = []
    seen: set[str] = set()
    limit = len(raw) - 4
    i = 0
    while i <= limit:
        n = struct.unpack_from("<I", raw, i)[0]
        if 2 <= n <= 4000:
            padded = (n + 3) & ~3
            end = i + 4 + n
            pad_end = i + 4 + padded
            if pad_end <= len(raw):
                pad_bytes = raw[end:pad_end]
                if not any(pad_bytes):
                    try:
                        text = raw[i + 4 : end].decode("utf-8")
                    except UnicodeDecodeError:
                        text = ""
                    if (
                        text
                        and not _is_noise_string(text)
                        and has_translatable_text(text, source_lang)
                        and text not in seen
                    ):
                        seen.add(text)
                        found.append(text)
                        i = pad_end
                        continue
        i += 4
    return found


def find_unity_data_dir(game_root: Path) -> Path | None:
    try:
        candidates = sorted(
            p for p in game_root.iterdir() if p.is_dir() and p.name.endswith("_Data")
        )
    except OSError:
        return None
    for cand in candidates:
        if (
            (cand / "Managed").is_dir()
            or (cand / "il2cpp_data").is_dir()
            or (cand / "globalgamemanagers").is_file()
        ):
            return cand
    return candidates[0] if candidates else None


def _collect_json_strings(obj: Any, source_lang: str, key_prefix: str = "") -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if isinstance(obj, str):
        if not _is_noise_string(obj) and has_translatable_text(obj, source_lang):
            out.append((key_prefix or "value", obj))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("m_Name", "name") and isinstance(v, str) and v.startswith("TMP "):
                continue
            child = f"{key_prefix}.{k}" if key_prefix else str(k)
            out.extend(_collect_json_strings(v, source_lang, child))
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            out.extend(_collect_json_strings(v, source_lang, f"{key_prefix}[{idx}]"))
    return out


def _read_text_asset_script(obj: Any) -> str:
    data = obj.read()
    script = getattr(data, "m_Script", "")
    if isinstance(script, bytes):
        return script.decode("utf-8-sig", errors="ignore")
    if isinstance(script, str):
        return script.lstrip("\ufeff")
    return ""


def extract_unity_assets(
    game_dir: Path | str,
    source_lang: str = "ja",
    *,
    include_runtime_files: bool = True,
) -> list[ExtractedOccurrence]:
    """Extract translatable text from Unity assets, StreamingAssets, and runtime logs."""
    game_root = Path(game_dir).resolve()
    data_dir = find_unity_data_dir(game_root)
    if data_dir is None:
        raise FileNotFoundError(f"Unity *_Data directory not found in: {game_root}")

    occurrences: list[ExtractedOccurrence] = []

    # 1. Binary Unity assets via UnityPy (optional dependency)
    try:
        import UnityPy  # type: ignore[import-not-found]
    except ImportError:
        UnityPy = None

    if UnityPy is not None:
        asset_files = sorted(
            p for p in data_dir.iterdir() if p.is_file() and _ASSET_FILE_RE.match(p.name)
        )
        for asset_path in asset_files:
            order = 0
            try:
                env = UnityPy.load(str(asset_path))
            except Exception:  # noqa: BLE001
                continue
            for obj in env.objects:
                if obj.type.name == "TextAsset":
                    try:
                        script = _read_text_asset_script(obj)
                    except Exception:  # noqa: BLE001
                        continue
                    if not script or _is_noise_string(script[:200]):
                        continue
                    stripped = script.strip()
                    if stripped.startswith(("{", "[")):
                        try:
                            parsed = json.loads(stripped)
                            for key_path, val in _collect_json_strings(parsed, source_lang):
                                occurrences.append(
                                    ExtractedOccurrence(
                                        source_text=val,
                                        context_file=asset_path.name,
                                        context_key=f"TextAsset.{obj.path_id}.{key_path}",
                                        order_index=order,
                                        category="text_asset",
                                    )
                                )
                                order += 1
                            continue
                        except json.JSONDecodeError:
                            pass
                    for line_idx, line in enumerate(script.splitlines()):
                        text = line.strip()
                        if (
                            text
                            and not _is_noise_string(text)
                            and has_translatable_text(text, source_lang)
                        ):
                            occurrences.append(
                                ExtractedOccurrence(
                                    source_text=text,
                                    context_file=asset_path.name,
                                    context_key=f"TextAsset.{obj.path_id}[{line_idx}]",
                                    order_index=order,
                                    category="text_asset",
                                )
                            )
                            order += 1
                elif obj.type.name == "MonoBehaviour":
                    has_nodes = bool(getattr(getattr(obj, "serialized_type", None), "nodes", None))
                    if has_nodes:
                        try:
                            tree = obj.read_typetree()
                            pairs = _collect_json_strings(tree, source_lang)
                        except Exception:  # noqa: BLE001
                            pairs = []
                        for key_path, val in pairs:
                            occurrences.append(
                                ExtractedOccurrence(
                                    source_text=val,
                                    context_file=asset_path.name,
                                    context_key=f"MonoBehaviour.{obj.path_id}.{key_path}",
                                    order_index=order,
                                    category="unity_scene",
                                )
                            )
                            order += 1
                    else:
                        # Stripped TypeTree fallback (common in Unity 6 release builds).
                        try:
                            raw = obj.get_raw_data()
                        except Exception:  # noqa: BLE001
                            continue
                        for str_idx, val in enumerate(extract_aligned_utf8_strings(raw, source_lang)):
                            occurrences.append(
                                ExtractedOccurrence(
                                    source_text=val,
                                    context_file=asset_path.name,
                                    context_key=f"MonoBehaviour.{obj.path_id}.s[{str_idx}]",
                                    order_index=order,
                                    category="unity_scene",
                                )
                            )
                            order += 1

    # 2. StreamingAssets text files
    sa_dir = data_dir / "StreamingAssets"
    if sa_dir.is_dir():
        for file_path in sorted(p for p in sa_dir.rglob("*") if p.is_file()):
            ext = file_path.suffix.lower()
            if ext not in {".json", ".txt", ".csv"}:
                continue
            rel = file_path.relative_to(data_dir).as_posix()
            try:
                content = file_path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError):
                continue
            order = 0
            if ext == ".json":
                try:
                    parsed = json.loads(content)
                except json.JSONDecodeError:
                    continue
                for key_path, val in _collect_json_strings(parsed, source_lang):
                    occurrences.append(
                        ExtractedOccurrence(
                            source_text=val,
                            context_file=rel,
                            context_key=key_path,
                            order_index=order,
                            category="streaming_asset",
                        )
                    )
                    order += 1
            else:
                for line_idx, line in enumerate(content.splitlines()):
                    text = line.strip()
                    if (
                        text
                        and not _is_noise_string(text)
                        and has_translatable_text(text, source_lang)
                    ):
                        occurrences.append(
                            ExtractedOccurrence(
                                source_text=text,
                                context_file=rel,
                                context_key=f"line[{line_idx}]",
                                order_index=order,
                                category="streaming_asset",
                            )
                        )
                        order += 1

    # 3. Existing runtime captures (Translator/missing.log & translations_*.json)
    if include_runtime_files:
        tr_dir = game_root / "Translator"
        seen_rt: set[str] = set()
        order = 0
        missing_log = tr_dir / "missing.log"
        if missing_log.is_file():
            try:
                for line in missing_log.read_text(encoding="utf-8-sig").splitlines():
                    text = line.replace("\\n", "\n").strip()
                    if text and has_translatable_text(text, source_lang) and text not in seen_rt:
                        seen_rt.add(text)
                        occurrences.append(
                            ExtractedOccurrence(
                                source_text=text,
                                context_file="UnityRuntime",
                                context_key=f"missing[{order}]",
                                order_index=order,
                                category="runtime_capture",
                            )
                        )
                        order += 1
            except OSError:
                pass
        if tr_dir.is_dir():
            for dict_path in sorted(tr_dir.glob("translations_*.json")):
                try:
                    raw_map = json.loads(dict_path.read_text(encoding="utf-8-sig"))
                except (OSError, json.JSONDecodeError):
                    continue
                if not isinstance(raw_map, dict):
                    continue
                for key in raw_map:
                    if isinstance(key, str) and has_translatable_text(key, source_lang) and key not in seen_rt:
                        seen_rt.add(key)
                        occurrences.append(
                            ExtractedOccurrence(
                                source_text=key,
                                context_file="UnityRuntime",
                                context_key=f"{dict_path.name}[{order}]",
                                order_index=order,
                                category="runtime_capture",
                            )
                        )
                        order += 1

    return occurrences
