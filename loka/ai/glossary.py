"""Glossary matching and prompt formatting helpers."""

from __future__ import annotations

from collections.abc import Sequence

from loka.core.models import GlossaryEntry


def match_glossary_for_batch(
    glossary: Sequence[GlossaryEntry],
    source_texts: Sequence[str],
    speakers: Sequence[str] | None = None,
) -> list[GlossaryEntry]:
    """Select glossary entries relevant to a batch of scene lines.

    Always includes `rule` entries, plus any entry whose `source_term` appears in
    `source_texts`/`speakers` or whose `target_term` matches a speaker hint.
    """
    if not glossary:
        return []

    combined_source = "\n".join(s for s in source_texts if s)
    speaker_list = [s.strip() for s in (speakers or ()) if s and s.strip()]
    combined_speakers = "\n".join(speaker_list)
    speakers_lower = {s.lower() for s in speaker_list}

    matched: list[GlossaryEntry] = []
    for entry in glossary:
        if entry.category == "rule":
            matched.append(entry)
            continue
        if entry.source_term and (
            entry.source_term in combined_source or entry.source_term in combined_speakers
        ):
            matched.append(entry)
            continue
        if entry.target_term and entry.target_term.lower() in speakers_lower:
            matched.append(entry)
            continue
        if (
            entry.category == "character"
            and entry.pronoun
            and entry.target_term
            and any(entry.target_term.lower() in sp.lower() for sp in speaker_list)
        ):
            matched.append(entry)
    return matched


def format_glossary_prompt(entries: Sequence[GlossaryEntry]) -> str:
    """Render matched glossary entries as a compact bullet list for LLM prompts."""
    if not entries:
        return "(none)"
    lines: list[str] = []
    for entry in entries:
        if not entry.target_term and not entry.pronoun:
            continue
        meta = f"[{entry.category}]"
        if entry.pronoun:
            meta += f" (pronoun: {entry.pronoun})"
        if entry.target_term:
            line = f"- {entry.source_term} -> {entry.target_term} {meta}"
        else:
            line = f"- {entry.source_term} {meta}"
        if entry.notes:
            line += f": {entry.notes}"
        lines.append(line)
    return "\n".join(lines) if lines else "(none)"
