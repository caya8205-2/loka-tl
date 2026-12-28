"""Text detection, normalization, hashing, and whitespace helpers."""

from __future__ import annotations

import hashlib
import re

_JA_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uff66-\uff9f]")
_ZH_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_KO_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")
_ALPHA_RE = re.compile(r"[^\W\d_]", re.UNICODE)

_LEAD_WS_RE = re.compile(r"^([ \t\u3000]+)")
_TRAIL_WS_RE = re.compile(r"([ \t\u3000]+)$")


def has_translatable_text(text: str, source_lang: str = "ja") -> bool:
    """Return True if *text* contains characters worth translating in *source_lang*."""
    if not isinstance(text, str) or not text:
        return False
    lang = (source_lang or "ja").lower().split("-")[0]
    if lang == "ja":
        return bool(_JA_RE.search(text))
    if lang == "zh":
        return bool(_ZH_RE.search(text))
    if lang == "ko":
        return bool(_KO_RE.search(text))
    return bool(_ALPHA_RE.search(text))


def normalize_source(text: str) -> str:
    """Normalize line endings and non-breaking spaces for consistent lookup."""
    return text.replace("\r\n", "\n").replace("\u00a0", " ")


def hash_source(text: str) -> str:
    """Return SHA-256 hex digest of a normalized source string."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_punctuation(text: str) -> str:
    """Normalize typographic punctuation that often breaks bitmap/game fonts."""
    out = text.replace("\u200b", "")
    out = out.replace("\u201c", '"').replace("\u201d", '"')
    out = out.replace("\u2018", "'").replace("\u2019", "'")
    out = out.replace("\u2026", "...")
    out = out.replace("\u2014", "-").replace("\u2013", "-")
    return out


def preserve_whitespace(
    source: str,
    translated: str,
    strip_single_u3000: bool = False,
) -> str:
    """Preserve intentional leading/trailing horizontal whitespace from *source*."""
    out = translated
    lead_match = _LEAD_WS_RE.match(source)
    if lead_match:
        lead = lead_match.group(1)
        body = out.lstrip(" \t\u3000")
        if (
            strip_single_u3000
            and lead.startswith("\u3000")
            and not lead.startswith("\u3000\u3000")
        ):
            out = lead[1:] + body
        else:
            out = lead + body
    elif (
        strip_single_u3000
        and out.startswith("\u3000")
        and not out.startswith("\u3000\u3000")
    ):
        out = out[1:]

    trail_match = _TRAIL_WS_RE.search(source)
    if trail_match and not _TRAIL_WS_RE.search(out):
        out = out + trail_match.group(1)
    return out
