"""Static Unity asset pre-extractor (UnityPy assets/bundles, IL2CPP/Mono string literals, StreamingAssets)."""

from __future__ import annotations

import csv
import io
import json
import re
import struct
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from loka.core.models import ExtractedOccurrence
from loka.core.text import has_translatable_text

_ASSET_EXT_RE = re.compile(
    r"(?:^Assets/|\.(?:"
    r"png|jpg|jpeg|webp|tga|psd|exr|hdr|bmp|gif|tif|tiff|"
    r"wav|ogg|mp3|flac|aac|aiff|bank|mp4|webm|mov|avi|"
    r"prefab|shader|mat|asset|fbx|obj|mesh|anim|controller|overrideController|"
    r"unity|scene|spriteatlas|fontsettings|ttf|otf|ttc|cubemap|renderTexture|mixer|physicMaterial|"
    r"bytes|dll|exe|so|dylib|bundle|ab|"
    r"es3|sav|save|dat|bin|db|sqlite|sqlite3|json|xml|yaml|yml|csv|tsv|txt|ini|cfg|conf|log"
    r")$)",
    re.I,
)
_REL_FILE_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|(?:[^\s\\/]+[\\/])+[^\s\\/]+\.[A-Za-z0-9]{2,6})$")
_TMP_KINSOKU_RE = re.compile(r"[\u31F0-\u31FF]|ァィゥェォ|ぁぃぅぇぉ|あいうえおか|アイウエオカ")
_TMP_PUNCT_CHARS = frozenset(
    ")]｝〕〉》」』】〙〗〟’”｠»ヽヾー([{〔〈《「『【〘〖〝‘“｟«"
    "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~・。、！？…‥　‐゠–〜‼⁇⁈⁉¢°‡〆"
)
_CODE_LOG_RE = re.compile(
    r"^(?:"
    r"[A-Za-z][A-Za-z0-9_.\-]{2,}:\s|"
    r"\{\d+\}:\s|"
    r"--?[a-z][a-z0-9\-]*\b|"
    r"\[[A-Za-z][A-Za-z0-9_.\- ]{1,48}\]\s|"
    r"CUSTOM_RESOURCES:|"
    r"[A-Za-z0-9_]+/[ぁ-んァ-ヶ一-龯]+:"
    r")"
)
_IGNORED_TYPETREE_KEYS = frozenset(
    {
        "m_leadingCharacters",
        "m_followingCharacters",
        "defaultFilePath",
        "saveFilePath",
        "filePath",
        "m_Path",
        "m_AssetPath",
        "m_FontFilePath",
    }
)
_ASSET_FILE_RE = re.compile(
    r"^(?:level\d+|resources\.assets|sharedassets\d+\.assets|globalgamemanagers\.assets)$",
    re.I,
)
_BUNDLE_EXTS = frozenset({".bundle", ".unity3d", ".ab"})
_UNITY_BUNDLE_MAGICS = (b"UnityFS", b"UnityWeb", b"UnityRaw")
_IL2CPP_META_MAGIC = 0xFAB11BAF
_VERTICAL_TAG_RE = re.compile(r"</?(?:rotate|voffset)(?:=[^>]*)?>", re.I)


def is_vertical_typewriter_junk(text: str) -> bool:
    """Detect per-character TMP `<rotate=...>` typewriter fragments."""
    if not text or "<" not in text:
        return False
    lower = text.lower()
    if "<rotate=" not in lower and "<voffset=" not in lower:
        return False
    if lower.count("<rotate=") >= 2:
        return True
    stripped = _VERTICAL_TAG_RE.sub("", text).strip()
    return len(stripped) <= 1


def _is_noise_string(text: str) -> bool:
    if not text or not text.strip():
        return True
    stripped = text.strip()
    for ch in text:
        code = ord(ch)
        if code < 0x20 and ch not in ("\n", "\r", "\t"):
            return True
    if _ASSET_EXT_RE.search(stripped) or _REL_FILE_PATH_RE.match(stripped):
        return True
    if _TMP_KINSOKU_RE.search(stripped):
        return True
    if len(text) >= 12:
        punct_count = sum(1 for ch in text if ch in _TMP_PUNCT_CHARS)
        if punct_count / len(text) > 0.65:
            return True
    return False


def _is_code_literal_noise(text: str) -> bool:
    stripped = text.strip()
    if len(stripped) <= 1 or len(stripped) > 1200:
        return True
    if _is_noise_string(stripped):
        return True
    if _CODE_LOG_RE.search(stripped):
        return True
    # Filter unassigned codepoints or Unicode range boundary constants (e.g. "\u3040゠", "䷀一")
    for ch in stripped:
        if unicodedata.category(ch) == "Cn":
            return True
    if len(stripped) <= 3 and any(0x4DC0 <= ord(ch) <= 0x4DFF or 0xA000 <= ord(ch) <= 0xA4CF for ch in stripped):
        return True
    # Filter charset/Unicode tables (high count of exotic non-ASCII non-CJK symbols)
    if len(stripped) >= 20:
        exotic = sum(
            1
            for ch in stripped
            if 0x00A0 <= ord(ch) < 0x2000 or 0x0370 <= ord(ch) <= 0x05FF
        )
        if exotic / len(stripped) > 0.20:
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


def extract_il2cpp_string_literals(
    data_dir: Path,
    source_lang: str = "ja",
) -> list[ExtractedOccurrence]:
    """Extract C# string literals from an unencrypted `global-metadata.dat` file."""
    meta_path = data_dir / "il2cpp_data" / "Metadata" / "global-metadata.dat"
    if not meta_path.is_file():
        return []
    try:
        blob = meta_path.read_bytes()
    except OSError:
        return []
    if len(blob) < 24:
        return []
    magic, version = struct.unpack_from("<II", blob, 0)
    if magic != _IL2CPP_META_MAGIC or not (16 <= version <= 40):
        return []
    sl_off, sl_size, sld_off, sld_size = struct.unpack_from("<IIII", blob, 8)
    if sl_off + sl_size > len(blob) or sld_off + sld_size > len(blob):
        return []

    occurrences: list[ExtractedOccurrence] = []
    seen: set[str] = set()
    order = 0
    count = sl_size // 8
    for idx in range(count):
        length, data_idx = struct.unpack_from("<II", blob, sl_off + idx * 8)
        if length == 0 or length > 4000:
            continue
        start = sld_off + data_idx
        end = start + length
        if end > sld_off + sld_size:
            continue
        try:
            text = blob[start:end].decode("utf-8")
        except UnicodeDecodeError:
            continue
        if (
            text not in seen
            and has_translatable_text(text, source_lang)
            and not _is_code_literal_noise(text)
        ):
            seen.add(text)
            occurrences.append(
                ExtractedOccurrence(
                    source_text=text,
                    context_file="global-metadata.dat",
                    context_key=f"StringLiteral[{idx}]",
                    order_index=order,
                    category="il2cpp_literal",
                )
            )
            order += 1
    return occurrences


def _pe_rva_to_offset(sections: list[tuple[int, int, int, int]], rva: int) -> int | None:
    for va, vs, raw_s, raw_p in sections:
        if va <= rva < va + max(vs, raw_s):
            return raw_p + (rva - va)
    return None


def extract_mono_user_strings(
    data_dir: Path,
    source_lang: str = "ja",
) -> list[ExtractedOccurrence]:
    """Extract C# `#US` (UserString) UTF-16LE literals from `Managed/Assembly-CSharp.dll`."""
    asm_path = data_dir / "Managed" / "Assembly-CSharp.dll"
    if not asm_path.is_file():
        return []
    try:
        blob = asm_path.read_bytes()
    except OSError:
        return []
    if len(blob) < 0x100 or blob[:2] != b"MZ":
        return []
    pe_off = struct.unpack_from("<I", blob, 0x3C)[0]
    if pe_off + 24 > len(blob) or blob[pe_off : pe_off + 4] != b"PE\x00\x00":
        return []
    n_sec = struct.unpack_from("<H", blob, pe_off + 6)[0]
    opt_size = struct.unpack_from("<H", blob, pe_off + 20)[0]
    opt_off = pe_off + 24
    magic = struct.unpack_from("<H", blob, opt_off)[0]
    dd_off = opt_off + (112 if magic == 0x20B else 96)
    # Data directory #14 = CLR Runtime Header (each entry is 8 bytes)
    if dd_off + 15 * 8 > len(blob):
        return []
    clr_rva, _clr_size = struct.unpack_from("<II", blob, dd_off + 14 * 8)
    if not clr_rva:
        return []
    sec_off = opt_off + opt_size
    sections: list[tuple[int, int, int, int]] = []
    for i in range(n_sec):
        vs, va, rs, rp = struct.unpack_from("<IIII", blob, sec_off + i * 40 + 8)
        sections.append((va, vs, rs, rp))

    clr_off = _pe_rva_to_offset(sections, clr_rva)
    if clr_off is None or clr_off + 16 > len(blob):
        return []
    meta_rva, _meta_size = struct.unpack_from("<II", blob, clr_off + 8)
    meta_off = _pe_rva_to_offset(sections, meta_rva)
    if meta_off is None or meta_off + 20 > len(blob) or blob[meta_off : meta_off + 4] != b"BSJB":
        return []

    ver_len = struct.unpack_from("<I", blob, meta_off + 12)[0]
    hdr_pos = meta_off + 16 + ver_len
    if hdr_pos + 4 > len(blob):
        return []
    n_streams = struct.unpack_from("<H", blob, hdr_pos + 2)[0]
    pos = hdr_pos + 4
    us_off = us_size = 0
    for _ in range(n_streams):
        if pos + 8 > len(blob):
            break
        s_off, s_size = struct.unpack_from("<II", blob, pos)
        pos += 8
        end_name = blob.find(b"\x00", pos)
        if end_name < 0:
            break
        s_name = blob[pos:end_name].decode("ascii", "ignore")
        pos = ((end_name + 1) + 3) & ~3
        if s_name == "#US":
            us_off = meta_off + s_off
            us_size = s_size
            break

    if not us_off or us_off + us_size > len(blob):
        return []

    occurrences: list[ExtractedOccurrence] = []
    seen: set[str] = set()
    order = 0
    cur = us_off + 1
    end_us = us_off + us_size
    while cur < end_us:
        first = blob[cur]
        if (first & 0x80) == 0:
            byte_len = first
            cur += 1
        elif (first & 0xC0) == 0x80 and cur + 1 < end_us:
            byte_len = ((first & 0x3F) << 8) | blob[cur + 1]
            cur += 2
        elif (first & 0xE0) == 0xC0 and cur + 3 < end_us:
            byte_len = (
                ((first & 0x1F) << 24)
                | (blob[cur + 1] << 16)
                | (blob[cur + 2] << 8)
                | blob[cur + 3]
            )
            cur += 4
        else:
            break
        if byte_len == 0:
            continue
        if cur + byte_len > end_us:
            break
        str_bytes = blob[cur : cur + (byte_len - 1 if byte_len % 2 == 1 else byte_len)]
        cur += byte_len
        if len(str_bytes) < 2 or len(str_bytes) > 8000:
            continue
        try:
            text = str_bytes.decode("utf-16-le")
        except UnicodeDecodeError:
            continue
        if (
            text not in seen
            and has_translatable_text(text, source_lang)
            and not _is_code_literal_noise(text)
        ):
            seen.add(text)
            occurrences.append(
                ExtractedOccurrence(
                    source_text=text,
                    context_file="Assembly-CSharp.dll",
                    context_key=f"UserString[{order}]",
                    order_index=order,
                    category="mono_literal",
                )
            )
            order += 1
    return occurrences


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
            if k in _IGNORED_TYPETREE_KEYS:
                continue
            if k in ("m_Name", "name") and isinstance(v, str) and v.startswith("TMP "):
                continue
            child = f"{key_prefix}.{k}" if key_prefix else str(k)
            out.extend(_collect_json_strings(v, source_lang, child))
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            out.extend(_collect_json_strings(v, source_lang, f"{key_prefix}[{idx}]"))
    return out


def _read_text_asset_script(obj: Any) -> tuple[str, str]:
    """Return `(asset_name, script_text)` or `("", "")` for binary TextAssets (e.g. fonts)."""
    data = obj.read()
    name = str(getattr(data, "m_Name", "") or "")
    if name and _ASSET_EXT_RE.search(name):
        # Allow .json/.txt/.csv/.tsv/.xml/.yaml TextAssets, skip fonts/images/audio/etc.
        ext = Path(name).suffix.lower()
        if ext not in {".json", ".txt", ".csv", ".tsv", ".xml", ".yaml", ".yml"}:
            return "", ""
    script = getattr(data, "m_Script", "")
    if isinstance(script, bytes):
        if b"\x00" in script[:4096]:
            return "", ""
        return name, script.decode("utf-8-sig", errors="ignore")
    if isinstance(script, str):
        if "\x00" in script[:4096]:
            return "", ""
        return name, script.lstrip("\ufeff")
    return "", ""


def _is_unity_bundle_file(path: Path) -> bool:
    if path.suffix.lower() in _BUNDLE_EXTS:
        return True
    if path.suffix.lower() in {".ress", ".resource", ".dll", ".exe", ".dat", ".png", ".jpg", ".wav", ".ogg", ".mp3"}:
        return False
    try:
        with path.open("rb") as fh:
            head = fh.read(16)
        return any(head.startswith(m) for m in _UNITY_BUNDLE_MAGICS)
    except OSError:
        return False


def _extract_from_unitypy_file(
    unity_py: Any,
    asset_path: Path,
    context_label: str,
    source_lang: str,
) -> list[ExtractedOccurrence]:
    occurrences: list[ExtractedOccurrence] = []
    order = 0
    try:
        env = unity_py.load(str(asset_path))
    except Exception:  # noqa: BLE001
        return occurrences

    for obj in env.objects:
        if obj.type.name == "TextAsset":
            try:
                _name, script = _read_text_asset_script(obj)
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
                                context_file=context_label,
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
                            context_file=context_label,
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
                            context_file=context_label,
                            context_key=f"MonoBehaviour.{obj.path_id}.{key_path}",
                            order_index=order,
                            category="unity_scene",
                        )
                    )
                    order += 1
            else:
                # Stripped TypeTree fallback (common in Unity 6 / IL2CPP release builds).
                try:
                    raw = obj.get_raw_data()
                except Exception:  # noqa: BLE001
                    continue
                for str_idx, val in enumerate(extract_aligned_utf8_strings(raw, source_lang)):
                    occurrences.append(
                        ExtractedOccurrence(
                            source_text=val,
                            context_file=context_label,
                            context_key=f"MonoBehaviour.{obj.path_id}.s[{str_idx}]",
                            order_index=order,
                            category="unity_scene",
                        )
                    )
                    order += 1
    return occurrences


def extract_dumped_bundles(
    game_dir: Path | str,
    source_lang: str = "ja",
) -> tuple[list[ExtractedOccurrence], int]:
    """Extract text from decrypted AssetBundles dumped into `Translator/dumped_bundles/`."""
    dump_dir = Path(game_dir).resolve() / "Translator" / "dumped_bundles"
    if not dump_dir.is_dir():
        return [], 0
    try:
        import UnityPy  # type: ignore[import-not-found]
    except ImportError:
        return [], 0

    bundles = sorted(
        p for p in dump_dir.iterdir() if p.is_file() and p.suffix.lower() in _BUNDLE_EXTS
    )
    out: list[ExtractedOccurrence] = []
    for bundle_path in bundles:
        out.extend(
            _extract_from_unitypy_file(
                UnityPy,
                bundle_path,
                f"dumped_bundles/{bundle_path.name}",
                source_lang,
            )
        )
    return out, len(bundles)


def extract_unity_assets(
    game_dir: Path | str,
    source_lang: str = "ja",
    *,
    include_runtime_files: bool = True,
) -> list[ExtractedOccurrence]:
    """Extract translatable text from Unity assets, bundles, C# literals, StreamingAssets, and runtime captures."""
    game_root = Path(game_dir).resolve()
    data_dir = find_unity_data_dir(game_root)
    if data_dir is None:
        raise FileNotFoundError(f"Unity *_Data directory not found in: {game_root}")

    occurrences: list[ExtractedOccurrence] = []

    # 1. Binary Unity assets & unencrypted AssetBundles via UnityPy (optional dependency)
    try:
        import UnityPy  # type: ignore[import-not-found]
    except ImportError:
        UnityPy = None

    if UnityPy is not None:
        asset_files = sorted(
            p for p in data_dir.iterdir() if p.is_file() and _ASSET_FILE_RE.match(p.name)
        )
        seen_paths: set[Path] = set()
        for asset_path in asset_files:
            seen_paths.add(asset_path.resolve())
            occurrences.extend(
                _extract_from_unitypy_file(UnityPy, asset_path, asset_path.name, source_lang)
            )

        # Scan unencrypted AssetBundles / Addressables under *_Data/StreamingAssets and *_Data
        for cand in sorted(p for p in data_dir.rglob("*") if p.is_file()):
            resolved = cand.resolve()
            if resolved in seen_paths:
                continue
            if _is_unity_bundle_file(cand):
                seen_paths.add(resolved)
                rel = cand.relative_to(data_dir).as_posix()
                occurrences.extend(
                    _extract_from_unitypy_file(UnityPy, cand, rel, source_lang)
                )

    # 2. Hardcoded C# string literals (IL2CPP global-metadata.dat or Mono Assembly-CSharp.dll)
    occurrences.extend(extract_il2cpp_string_literals(data_dir, source_lang=source_lang))
    occurrences.extend(extract_mono_user_strings(data_dir, source_lang=source_lang))

    # 3. StreamingAssets text/data files
    sa_dir = data_dir / "StreamingAssets"
    if sa_dir.is_dir():
        for file_path in sorted(p for p in sa_dir.rglob("*") if p.is_file()):
            ext = file_path.suffix.lower()
            if ext not in {".json", ".txt", ".csv", ".tsv", ".xml", ".yaml", ".yml"}:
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
            elif ext in {".csv", ".tsv"}:
                delim = "\t" if ext == ".tsv" else ","
                for r_idx, row in enumerate(csv.reader(io.StringIO(content), delimiter=delim)):
                    for c_idx, cell in enumerate(row):
                        text = cell.strip()
                        if (
                            text
                            and not _is_noise_string(text)
                            and has_translatable_text(text, source_lang)
                        ):
                            occurrences.append(
                                ExtractedOccurrence(
                                    source_text=text,
                                    context_file=rel,
                                    context_key=f"r{r_idx}c{c_idx}",
                                    order_index=order,
                                    category="streaming_asset",
                                )
                            )
                            order += 1
            elif ext == ".xml":
                try:
                    root_el = ET.fromstring(content)
                except ET.ParseError:
                    continue
                for el in root_el.iter():
                    for attr_k, attr_v in el.attrib.items():
                        text = (attr_v or "").strip()
                        if (
                            text
                            and not _is_noise_string(text)
                            and has_translatable_text(text, source_lang)
                        ):
                            occurrences.append(
                                ExtractedOccurrence(
                                    source_text=text,
                                    context_file=rel,
                                    context_key=f"{el.tag}.@{attr_k}[{order}]",
                                    order_index=order,
                                    category="streaming_asset",
                                )
                            )
                            order += 1
                    for candidate in (el.text, el.tail):
                        text = (candidate or "").strip()
                        if (
                            text
                            and not _is_noise_string(text)
                            and has_translatable_text(text, source_lang)
                        ):
                            occurrences.append(
                                ExtractedOccurrence(
                                    source_text=text,
                                    context_file=rel,
                                    context_key=f"{el.tag}[{order}]",
                                    order_index=order,
                                    category="streaming_asset",
                                )
                            )
                            order += 1
            else:
                is_yaml = ext in {".yaml", ".yml"}
                for line_idx, line in enumerate(content.splitlines()):
                    text = line.strip()
                    if is_yaml:
                        if not text or text.startswith("#"):
                            continue
                        m_yaml = re.match(r"^(?:-\s+)?[A-Za-z0-9_.\-]+:\s+(.*)$", text)
                        if m_yaml:
                            text = m_yaml.group(1).strip()
                            if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
                                text = text[1:-1].strip()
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

    # 4. Existing runtime captures (Translator/missing.log, translations_*.json, and dumped_bundles/*.bundle)
    if include_runtime_files:
        dumped_occs, _ = extract_dumped_bundles(game_root, source_lang=source_lang)
        occurrences.extend(dumped_occs)

        tr_dir = game_root / "Translator"
        seen_rt: set[str] = set()
        order = 0
        missing_log = tr_dir / "missing.log"
        if missing_log.is_file():
            try:
                for line in missing_log.read_text(encoding="utf-8-sig").splitlines():
                    text = line.replace("\\n", "\n").strip()
                    if (
                        text
                        and not is_vertical_typewriter_junk(text)
                        and has_translatable_text(text, source_lang)
                        and text not in seen_rt
                    ):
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
                    if (
                        isinstance(key, str)
                        and not is_vertical_typewriter_junk(key)
                        and has_translatable_text(key, source_lang)
                        and key not in seen_rt
                    ):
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
