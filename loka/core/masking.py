"""Engine-aware tag masking and round-trip validation."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

_RPGM_PATTERN = re.compile(
    r"\\[A-Za-z_]+(?:\[(?:[^\[\]]|\[[^\]]*\])*\])?|\\[\$\.\|\^!><\{\}\\]|%\d+"
)

_UNITY_PATTERN = re.compile(
    r"\{(?:\d+)(?::[^}]*)?\}|</?[A-Za-z][^>]*>"
)

ENGINE_TAG_PATTERNS: dict[str, re.Pattern[str]] = {
    "rpgm_mv": _RPGM_PATTERN,
    "rpgm_mz": _RPGM_PATTERN,
    "unity_mono": _UNITY_PATTERN,
    "unity_il2cpp": _UNITY_PATTERN,
    "renpy": re.compile(
        r"\{[^}]*\}|\[[^\]]+\]|%\([^)]+\)[sdif]|%[sdif]"
    ),
    "generic": re.compile(
        r"\{(?:\d+)(?::[^}]*)?\}|%[0-9]*[sdif]"
    ),
}

_PLACEHOLDER_RE = re.compile(r"\[\s*\[\s*[Tt]\s*(\d+)\s*\]\s*\]")


@dataclass(slots=True)
class MaskResult:
    masked: str
    tokens: list[str]


def mask_tags(text: str, engine: str = "generic") -> MaskResult:
    """Replace engine control codes/placeholders in *text* with `[[T{i}]]` tokens."""
    pattern = ENGINE_TAG_PATTERNS.get(engine, ENGINE_TAG_PATTERNS["generic"])
    tokens: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        idx = len(tokens)
        tokens.append(match.group(0))
        return f"[[T{idx}]]"

    masked = pattern.sub(_replace, text)
    return MaskResult(masked=masked, tokens=tokens)


def unmask_tags(translated_masked: str, tokens: list[str]) -> tuple[str, list[str]]:
    """Restore `[[T{i}]]` tokens and validate exact multiset equality.

    Returns `(restored_text, errors)`. An empty `errors` list means every expected
    tag index appeared once and no unknown/out-of-range indices were introduced.
    """
    found_indices: list[int] = [int(m.group(1)) for m in _PLACEHOLDER_RE.finditer(translated_masked)]
    errors: list[str] = []

    expected_count = len(tokens)
    counts = Counter(found_indices)

    missing = [i for i in range(expected_count) if counts.get(i, 0) == 0]
    duplicates = [i for i in range(expected_count) if counts.get(i, 0) > 1]
    extra = sorted(i for i in counts if i < 0 or i >= expected_count)

    if missing:
        errors.append(f"missing tag tokens: {missing}")
    if duplicates:
        errors.append(f"duplicate tag tokens: {duplicates}")
    if extra:
        errors.append(f"unknown tag tokens: {extra}")

    def _restore(match: re.Match[str]) -> str:
        idx = int(match.group(1))
        if 0 <= idx < expected_count:
            return tokens[idx]
        return match.group(0)

    restored = _PLACEHOLDER_RE.sub(_restore, translated_masked)
    return restored, errors


def validate_unmasked_tags(
    text: str,
    expected_tokens: list[str],
    engine: str = "generic",
) -> list[str]:
    """Validate that an unmasked/AI-edited string preserves *expected_tokens* exactly.

    Allows tag reordering (natural for target-language grammar) while rejecting missing
    or extra engine control codes and any leftover `[[T{i}]]` sentinel markers.
    """
    errors: list[str] = []

    leftover = [m.group(0) for m in _PLACEHOLDER_RE.finditer(text)]
    if leftover:
        errors.append(f"leftover sentinel markers: {leftover}")

    found_tokens = mask_tags(text, engine=engine).tokens
    expected_counts = Counter(expected_tokens)
    found_counts = Counter(found_tokens)

    missing = list((expected_counts - found_counts).elements())
    extra = list((found_counts - expected_counts).elements())

    if missing:
        errors.append(f"missing engine tags: {missing}")
    if extra:
        errors.append(f"unexpected engine tags: {extra}")

    return errors
