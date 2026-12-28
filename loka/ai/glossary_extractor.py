"""Offline and LLM-assisted glossary & pronoun auto-detection."""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from loka.ai.providers import LlmClient
from loka.core.db import ProjectDB
from loka.core.http import RequestCancelledError
from loka.core.text import has_translatable_text

_SPEAKER_BRACKET_RE = re.compile(r"^\s*(?:\\C\[\d+\])?[【\[]([^】\]]+)[】\]]\s*(?:\\C\[\d+\])?\s*$")
_KATA_FULL_NAME_RE = re.compile(r"([ァ-ヴー]{2,10})[・＝]([ァ-ヴー]{2,10})")
_JP_HONORIFIC_RE = re.compile(r"([ァ-ヴー]{2,10}|[一-龯々]{2,4})(?:様|さん|ちゃん|くん|殿|先生|姫|卿)")
_JP_DOUBLE_QUOTE_RE = re.compile(r"『([^』]{2,12})』")
_JP_BAD_TERM_RE = re.compile(r"[。！？、,.…\n\r]")
_PURE_KATA_RE = re.compile(r"^[ァ-ヴー]{3,}$")
_HONORIFIC_STOPLIST = frozenset(
    {
        "お姉",
        "お兄",
        "お嬢",
        "旦那",
        "ご主人",
        "貴方",
        "貴様",
        "皆",
        "お客",
        "お前",
        "奥",
        "神",
        "王",
        "お姫",
        "坊",
        "婆",
        "爺",
        "母",
        "父",
        "姉",
        "兄",
        "妹",
        "弟",
        "先帝",
        "今上",
        "陛下",
        "魔女",
        "騎士",
        "兵士",
        "衛兵",
        "勇者",
        "魔王",
    }
)
_OFFLINE_NOTE = "Detected offline (edit target/pronoun or run Auto-detect with AI)"
_VALID_CATEGORIES = frozenset({"character", "place", "term", "rule"})

ProgressFn = Callable[[int, int, str], None]


def _pick_translation(row: dict[str, Any]) -> str:
    for key in ("final_text", "ai_text", "mtl_text"):
        val = row.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def extract_glossary_offline(db: ProjectDB, project_id: int) -> dict[str, int]:
    """Scan extracted occurrences for character/speaker and place names without calling an LLM."""
    project = db.get_project(project_id)
    source_lang = project["source_lang"]
    existing = {g.source_term for g in db.list_glossary(project_id)}

    rows = db.conn.execute(
        """
        SELECT o.category, o.speaker, u.source_text, u.mtl_text, u.ai_text, u.final_text
          FROM occurrences o
          JOIN translation_units u ON u.id = o.unit_id
         WHERE o.project_id = ?
         ORDER BY o.context_file ASC, o.order_index ASC
        """,
        (project_id,),
    ).fetchall()

    exact_translations: dict[str, str] = {}
    unique_sources: set[str] = set()
    for raw_row in rows:
        src_clean = str(raw_row["source_text"] or "").strip()
        if src_clean:
            unique_sources.add(src_clean)
            if src_clean not in exact_translations:
                picked = _pick_translation(dict(raw_row))
                if picked:
                    exact_translations[src_clean] = picked

    candidates: dict[str, tuple[str, str, str]] = {}  # source_term -> (target_term, category, notes)

    def add_candidate(source_term: str, target_term: str, category: str, notes: str = "") -> None:
        src = source_term.strip()
        if not src or len(src) > 40 or "\n" in src:
            return
        if not has_translatable_text(src, source_lang):
            return
        if src not in candidates:
            candidates[src] = (target_term.strip(), category, notes)

    for raw_row in rows:
        row = dict(raw_row)
        cat = str(row["category"] or "")
        src = str(row["source_text"] or "")
        dst = _pick_translation(row)
        speaker = str(row["speaker"] or "").strip()

        if cat in ("speaker_name", "db.actors"):
            add_candidate(src, dst or src, "character")
        elif cat in ("map_display_name", "map_info"):
            add_candidate(src, dst or src, "place")
        else:
            m = _SPEAKER_BRACKET_RE.match(src)
            if m:
                inner = m.group(1).strip()
                clean_dst = dst.strip("[]【】 ") if dst else ""
                if clean_dst:
                    add_candidate(inner, clean_dst, "character")
                else:
                    add_candidate(inner, exact_translations.get(inner, ""), "character", _OFFLINE_NOTE)

        if speaker and has_translatable_text(speaker, source_lang):
            add_candidate(speaker, speaker, "character")

    if source_lang in ("ja", "auto") and unique_sources:
        first_name_stems: set[str] = set()
        hon_units: dict[str, set[str]] = {}
        quote_units: dict[str, set[str]] = {}

        for text in sorted(unique_sources):
            for m in _KATA_FULL_NAME_RE.finditer(text):
                full_name = m.group(0).strip()
                target = exact_translations.get(full_name, "")
                add_candidate(full_name, target, "character", "" if target else _OFFLINE_NOTE)
                first_name_stems.add(m.group(1))

            for m in _JP_HONORIFIC_RE.finditer(text):
                stem = m.group(1).strip()
                if not stem or stem in _HONORIFIC_STOPLIST or stem.startswith(("お", "ご")):
                    continue
                hon_units.setdefault(stem, set()).add(text)

            for m in _JP_DOUBLE_QUOTE_RE.finditer(text):
                term = m.group(1).strip()
                if not term or _JP_BAD_TERM_RE.search(term):
                    continue
                quote_units.setdefault(term, set()).add(text)

        for stem in sorted(first_name_stems):
            if sum(1 for t in unique_sources if stem in t) >= 3:
                target = exact_translations.get(stem, "")
                add_candidate(stem, target, "character", "" if target else _OFFLINE_NOTE)

        for stem, seen_texts in sorted(hon_units.items()):
            if _PURE_KATA_RE.fullmatch(stem) or len(seen_texts) >= 2:
                target = exact_translations.get(stem, "")
                add_candidate(stem, target, "character", "" if target else _OFFLINE_NOTE)

        for term, seen_texts in sorted(quote_units.items()):
            if len(seen_texts) >= 2:
                target = exact_translations.get(term, "")
                add_candidate(term, target, "term", "" if target else _OFFLINE_NOTE)

    added = 0
    skipped = 0
    for src, (dst, cat, note) in candidates.items():
        if src in existing:
            skipped += 1
            continue
        db.upsert_glossary(project_id, src, dst, category=cat, notes=note)
        added += 1

    return {
        "candidates": len(candidates),
        "added": added,
        "skipped_existing": skipped,
    }


def _collect_sample_rows(
    db: ProjectDB,
    project_id: int,
    sample_limit: int,
) -> list[dict[str, Any]]:
    """Select priority names/speakers plus evenly spaced dialogue lines for LLM analysis."""
    priority = [
        dict(r)
        for r in db.conn.execute(
            """
            SELECT DISTINCT u.id AS unit_id, o.speaker, o.category,
                   u.source_text, u.mtl_text, u.ai_text, u.final_text
              FROM occurrences o
              JOIN translation_units u ON u.id = o.unit_id
             WHERE o.project_id = ?
               AND (o.category IN ('speaker_name', 'db.actors', 'map_display_name', 'map_info')
                    OR o.speaker != '')
             ORDER BY o.context_file ASC, o.order_index ASC
             LIMIT ?
            """,
            (project_id, max(1, sample_limit // 2)),
        ).fetchall()
    ]
    seen = {int(r["unit_id"]) for r in priority}

    remaining_budget = max(0, sample_limit - len(priority))
    if remaining_budget == 0:
        return priority

    all_dialog = [
        dict(r)
        for r in db.conn.execute(
            """
            SELECT DISTINCT u.id AS unit_id, o.speaker, o.category,
                   u.source_text, u.mtl_text, u.ai_text, u.final_text
              FROM occurrences o
              JOIN translation_units u ON u.id = o.unit_id
             WHERE o.project_id = ?
             ORDER BY o.context_file ASC, o.order_index ASC
            """,
            (project_id,),
        ).fetchall()
        if int(r["unit_id"]) not in seen
    ]
    if len(all_dialog) <= remaining_budget:
        return priority + all_dialog

    step = len(all_dialog) / float(remaining_budget)
    sampled = [all_dialog[int(i * step)] for i in range(remaining_budget)]
    return priority + sampled


def extract_glossary_with_llm(
    db: ProjectDB,
    project_id: int,
    client: LlmClient,
    *,
    sample_limit: int = 160,
    batch_size: int = 40,
    pause_event: threading.Event | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: ProgressFn | None = None,
) -> dict[str, Any]:
    """Use an LLM to infer character names, gender/pronouns, places, and recurring terms."""
    project = db.get_project(project_id)
    source_lang = project["source_lang"]
    target_lang = project["target_lang"]
    existing_map = {g.source_term: g for g in db.list_glossary(project_id)}

    samples = _collect_sample_rows(db, project_id, max(10, int(sample_limit)))
    if not samples:
        return {"sampled": 0, "added": 0, "updated_pronouns": 0, "skipped_existing": 0, "cancelled": False}

    step = max(10, int(batch_size))
    chunks = [samples[i : i + step] for i in range(0, len(samples), step)]

    added = 0
    updated_pronouns = 0
    updated_targets = 0
    skipped_existing = 0
    cancelled = False
    errors: list[str] = []

    system_prompt = (
        f"You are analyzing {source_lang} -> {target_lang} game text to build a localization glossary.\n"
        "Extract ONLY high-confidence entries:\n"
        "- Characters (infer gender/pronoun carefully from names, honorifics, self-pronouns like "
        "私/あたし/彼女/僕/俺/彼, dialogue cues, and scene context; use she/her, he/him, or they/them)\n"
        "- Places, factions, key items, or recurring world terms\n"
        "Skip ordinary generic words and full sentences.\n"
        "Respond with STRICT JSON ONLY:\n"
        '{"entries": [{"source_term": "...", "target_term": "...", "category": "character|place|term|rule", '
        '"pronoun": "she/her|he/him|they/them|", "notes": "brief reason"}]}'
    )

    for idx, chunk in enumerate(chunks, start=1):
        while pause_event is not None and pause_event.is_set():
            if cancel_event is not None and cancel_event.is_set():
                break
            time.sleep(0.1)
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        payload_items = [
            {
                "speaker": r["speaker"],
                "category": r["category"],
                "source": r["source_text"],
                "current": _pick_translation(r),
            }
            for r in chunk
        ]
        user_prompt = (
            f"Analyze these {len(payload_items)} game lines and return glossary entries "
            f"(with pronouns for characters whenever inferable):\n"
            f"{json.dumps(payload_items, ensure_ascii=False, indent=2)}"
        )
        try:
            resp = client.complete_json(system_prompt, user_prompt, cancel_event=cancel_event)
            raw_entries = resp.get("entries")
            if raw_entries is None:
                raw_entries = resp.get("edits")
            if not isinstance(raw_entries, list):
                raise ValueError("LLM response missing 'entries' list")

            for item in raw_entries:
                if not isinstance(item, dict):
                    continue
                src = str(item.get("source_term", "")).strip()
                dst = str(item.get("target_term", "")).strip()
                if not src or not dst:
                    continue
                cat = str(item.get("category", "term")).strip().lower()
                if cat not in _VALID_CATEGORIES:
                    cat = "term"
                pronoun = str(item.get("pronoun", "")).strip()
                notes = str(item.get("notes", "")).strip()

                prev = existing_map.get(src)
                if prev is None:
                    db.upsert_glossary(project_id, src, dst, category=cat, pronoun=pronoun, notes=notes)
                    existing_map = {g.source_term: g for g in db.list_glossary(project_id)}
                    added += 1
                elif not prev.target_term or (not prev.pronoun and pronoun):
                    # Preserve non-empty user/MTL target_term; fill missing target or pronoun.
                    new_target = prev.target_term or dst
                    new_pronoun = prev.pronoun or pronoun
                    new_notes = (
                        notes
                        if prev.notes == _OFFLINE_NOTE and notes
                        else (prev.notes or notes)
                    )
                    db.upsert_glossary(
                        project_id,
                        prev.source_term,
                        new_target,
                        category=prev.category,
                        pronoun=new_pronoun,
                        notes=new_notes,
                    )
                    existing_map = {g.source_term: g for g in db.list_glossary(project_id)}
                    if not prev.target_term and dst:
                        updated_targets += 1
                    if not prev.pronoun and pronoun:
                        updated_pronouns += 1
                else:
                    skipped_existing += 1
        except RequestCancelledError:
            cancelled = True
            break
        except Exception as exc:  # noqa: BLE001
            errors.append(f"batch {idx}: {exc}")

        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break

        if progress_cb is not None:
            progress_cb(
                idx,
                len(chunks),
                f"Glossary scan {idx}/{len(chunks)}: added={added} pronouns={updated_pronouns}",
            )

    return {
        "sampled": len(samples),
        "added": added,
        "updated_pronouns": updated_pronouns,
        "updated_targets": updated_targets,
        "skipped_existing": skipped_existing,
        "cancelled": cancelled,
        "errors": errors,
    }
