"""Scene-ordered Stage 2 AI post-editing pipeline."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from typing import Any

from loka.ai.glossary import format_glossary_prompt, match_glossary_for_batch
from loka.ai.providers import LlmClient
from loka.core.db import ProjectDB
from loka.core.http import RequestCancelledError
from loka.core.models import (
    STATUS_AI_REVIEWED,
    STATUS_FAILED,
    STATUS_FLAGGED,
    STATUS_MTL_DONE,
    GlossaryEntry,
)

ProgressFn = Callable[[int, int, dict[str, Any]], None]


def build_post_edit_prompts(
    source_lang: str,
    target_lang: str,
    context_file: str,
    prior_context: Sequence[dict[str, Any]],
    target_items: Sequence[dict[str, Any]],
    glossary_entries: Sequence[GlossaryEntry],
) -> tuple[str, str]:
    """Build `(system_prompt, user_prompt)` for contextual MTL post-editing."""
    system_prompt = (
        f"You are an expert game localization editor refining machine-translated "
        f"{source_lang} -> {target_lang} game text.\n"
        "Your job:\n"
        "1. Fix grammar errors, awkward literal phrasing, pronoun errors (using source + context + speaker), "
        "and inconsistent terminology.\n"
        "2. Strictly follow every glossary entry and rule provided.\n"
        "3. Preserve EVERY engine control code, escape sequence, and placeholder verbatim "
        "(e.g. \\N[1], \\C[2], \\I[5], {0}, <color=...>, %1). Do NOT add, drop, or translate tags.\n"
        "4. Preserve natural tone and conciseness suitable for in-game dialogue boxes.\n"
        "5. Respond with STRICT JSON ONLY matching this exact schema:\n"
        '{"edits": [{"unit_id": <int>, "text": "<revised string>"}]}\n'
        "Return one entry for every unit_id listed in TARGET_ITEMS."
    )

    glossary_block = format_glossary_prompt(glossary_entries)
    prior_block = (
        json.dumps(list(prior_context), ensure_ascii=False, indent=2)
        if prior_context
        else "[]"
    )
    items_block = json.dumps(list(target_items), ensure_ascii=False, indent=2)

    user_prompt = (
        f"SCENE_FILE: {context_file}\n\n"
        f"GLOSSARY_AND_RULES:\n{glossary_block}\n\n"
        f"PRIOR_CONTEXT (read-only lines immediately before this batch):\n{prior_block}\n\n"
        f"TARGET_ITEMS (revise and return JSON edits for each unit_id):\n{items_block}\n"
    )
    return system_prompt, user_prompt


def _pick_best_text(row: dict[str, Any]) -> str:
    for key in ("final_text", "ai_text", "mtl_text"):
        val = row.get(key)
        if val:
            return str(val)
    return ""


class AiPostEditor:
    """Runs contextual Stage 2 post-editing over a SQLite project in scene order."""

    def __init__(self, client: LlmClient) -> None:
        self.client = client

    def process_project(
        self,
        db: ProjectDB,
        project_id: int,
        *,
        context_file: str | None = None,
        batch_size: int = 25,
        context_window: int = 5,
        limit: int | None = None,
        include_flagged: bool = False,
        include_failed: bool = True,
        retranslate: bool = False,
        workers: int = 1,
        request_delay: float = 0.0,
        create_snapshot: bool = True,
        dry_run: bool = False,
        max_consecutive_errors: int = 3,
        cancel_event: threading.Event | None = None,
        pause_event: threading.Event | None = None,
        progress_cb: ProgressFn | None = None,
    ) -> dict[str, Any]:
        project = db.get_project(project_id)
        engine_type = project["engine_type"]
        source_lang = project["source_lang"]
        target_lang = project["target_lang"]
        glossary = db.list_glossary(project_id)

        eligible_statuses = {STATUS_MTL_DONE}
        if include_failed:
            eligible_statuses.add(STATUS_FAILED)
        if include_flagged:
            eligible_statuses.add(STATUS_FLAGGED)
        if retranslate:
            eligible_statuses.add(STATUS_AI_REVIEWED)

        if context_file:
            files = [context_file]
        else:
            files = [row["context_file"] for row in db.list_context_files(project_id)]

        seen_unit_ids: set[int] = set()
        planned_chunks: list[tuple[str, list[dict[str, Any]], list[dict[str, Any]], list[GlossaryEntry]]] = []
        eligible_count = 0

        for cf in files:
            if limit is not None and eligible_count >= limit:
                break
            all_rows = db.get_scene_batch(project_id, cf, offset=0, limit=1_000_000)
            file_items: list[tuple[int, dict[str, Any]]] = []
            for idx, row in enumerate(all_rows):
                uid = int(row["unit_id"])
                if uid in seen_unit_ids:
                    continue
                if row["status"] not in eligible_statuses:
                    continue
                if row["status"] == STATUS_FAILED and not row["mtl_text"]:
                    continue
                if limit is not None and eligible_count >= limit:
                    break
                seen_unit_ids.add(uid)
                file_items.append((idx, row))
                eligible_count += 1

            step = max(1, int(batch_size))
            for start in range(0, len(file_items), step):
                slice_items = file_items[start : start + step]
                first_idx = slice_items[0][0]
                ctx_start = max(0, first_idx - max(0, int(context_window)))
                prior_rows = all_rows[ctx_start:first_idx]
                prior_context = [
                    {
                        "speaker": r["speaker"],
                        "source": r["source_text"],
                        "current": _pick_best_text(r),
                    }
                    for r in prior_rows
                ]
                target_items = [
                    {
                        "unit_id": int(r["unit_id"]),
                        "speaker": r["speaker"],
                        "category": r["category"],
                        "source": r["source_text"],
                        "mtl": r["mtl_text"] or r["ai_text"] or "",
                        "tags": r["tags"],
                    }
                    for _, r in slice_items
                ]
                source_texts = [r["source_text"] for r in prior_rows] + [
                    r["source_text"] for _, r in slice_items
                ]
                speakers = [r["speaker"] for r in prior_rows] + [
                    r["speaker"] for _, r in slice_items
                ]
                matched_glossary = match_glossary_for_batch(glossary, source_texts, speakers)
                planned_chunks.append((cf, prior_context, target_items, matched_glossary))

        if dry_run:
            preview = None
            first_glossary_count = 0
            if planned_chunks:
                cf, prior, items, matched = planned_chunks[0]
                sys_p, usr_p = build_post_edit_prompts(
                    source_lang, target_lang, cf, prior, items, matched
                )
                first_glossary_count = len(matched)
                preview = {"system": sys_p, "user": usr_p}
            return {
                "dry_run": True,
                "eligible_units": eligible_count,
                "chunks": len(planned_chunks),
                "first_chunk_glossary": first_glossary_count,
                "prompt_preview": preview,
            }

        revision_id: int | None = None
        if create_snapshot and eligible_count > 0:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            revision_id = db.create_revision(project_id, f"before-ai-{stamp}")

        summary: dict[str, Any] = {
            "revision_id": revision_id,
            "chunks": len(planned_chunks),
            "processed": 0,
            "updated": 0,
            "flagged": 0,
            "failed": 0,
            "aborted": False,
            "cancelled": False,
            "last_error": "",
            "errors": [],
        }
        consecutive_errors = 0
        max_workers = max(1, min(8, int(workers)))
        delay_sec = max(0.0, float(request_delay))
        stop_event = threading.Event()
        pacing_lock = threading.Lock()
        next_slot = [0.0]

        def wait_if_paused() -> bool:
            while pause_event is not None and pause_event.is_set():
                if (cancel_event is not None and cancel_event.is_set()) or stop_event.is_set():
                    return True
                time.sleep(0.1)
            return bool((cancel_event is not None and cancel_event.is_set()) or stop_event.is_set())

        def run_chunk(
            cf: str,
            prior_context: list[dict[str, Any]],
            target_items: list[dict[str, Any]],
            matched_glossary: list[GlossaryEntry],
        ) -> tuple[str, Any]:
            if wait_if_paused():
                return ("cancelled" if cancel_event is not None and cancel_event.is_set() else "skipped"), None

            if delay_sec > 0:
                with pacing_lock:
                    slot = max(time.monotonic(), next_slot[0])
                    next_slot[0] = slot + delay_sec
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        return "cancelled", None
                    if stop_event.is_set():
                        return "skipped", None
                    if pause_event is not None and pause_event.is_set():
                        time.sleep(0.1)
                        continue
                    remaining = slot - time.monotonic()
                    if remaining <= 0:
                        break
                    time.sleep(min(0.05, remaining))

            if wait_if_paused():
                return ("cancelled" if cancel_event is not None and cancel_event.is_set() else "skipped"), None

            sys_p, usr_p = build_post_edit_prompts(
                source_lang, target_lang, cf, prior_context, target_items, matched_glossary
            )
            try:
                resp = self.client.complete_json(sys_p, usr_p, cancel_event=cancel_event)
                return "ok", resp
            except RequestCancelledError as exc:
                return "cancelled", exc
            except Exception as exc:  # noqa: BLE001
                return "error", exc

        next_idx = 0
        completed_chunks = 0
        unprocessed_skipped = 0
        in_flight: dict[Future[tuple[str, Any]], tuple[int, str, list[dict[str, Any]]]] = {}

        if planned_chunks:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                while next_idx < len(planned_chunks) or in_flight:
                    while (
                        len(in_flight) < max_workers
                        and next_idx < len(planned_chunks)
                        and not summary["aborted"]
                        and not summary["cancelled"]
                    ):
                        if pause_event is not None and pause_event.is_set():
                            if in_flight:
                                break
                            if wait_if_paused():
                                summary["cancelled"] = True
                                break
                        if cancel_event is not None and cancel_event.is_set():
                            summary["cancelled"] = True
                            break
                        cf, prior_context, target_items, matched_glossary = planned_chunks[next_idx]
                        chunk_idx = next_idx + 1
                        next_idx += 1
                        fut = pool.submit(run_chunk, cf, prior_context, target_items, matched_glossary)
                        in_flight[fut] = (chunk_idx, cf, target_items)

                    if not in_flight:
                        break

                    done_set, _ = wait(in_flight.keys(), return_when=FIRST_COMPLETED)
                    for fut in done_set:
                        chunk_idx, cf, target_items = in_flight.pop(fut)
                        allowed_ids = {int(item["unit_id"]) for item in target_items}
                        outcome, payload = fut.result()

                        if outcome == "cancelled":
                            summary["cancelled"] = True
                            stop_event.set()
                            continue
                        if outcome == "skipped":
                            unprocessed_skipped += len(target_items)
                            continue

                        if outcome == "error":
                            err_msg = f"{cf} chunk {chunk_idx}: {payload}"
                            db.mark_units_failed(project_id, sorted(allowed_ids), err_msg)
                            summary["failed"] += len(target_items)
                            summary["processed"] += len(target_items)
                            summary["last_error"] = err_msg
                            summary["errors"].append(err_msg)
                            consecutive_errors += 1
                        else:
                            try:
                                raw_edits = payload.get("edits", [])
                                if not isinstance(raw_edits, list):
                                    raise ValueError("'edits' field in LLM response must be a list")
                                filtered = [
                                    {"unit_id": int(e["unit_id"]), "text": str(e.get("text", ""))}
                                    for e in raw_edits
                                    if isinstance(e, dict) and "unit_id" in e and int(e["unit_id"]) in allowed_ids
                                ]
                                res = db.save_ai_edits(
                                    project_id,
                                    filtered,
                                    engine_type=engine_type,
                                    strict_tags=False,
                                    overwrite_manual=False,
                                )
                                summary["updated"] += res["updated"]
                                summary["flagged"] += res["flagged"]
                                returned_ids = {int(e["unit_id"]) for e in filtered}
                                omitted_ids = sorted(allowed_ids - returned_ids)
                                if omitted_ids:
                                    db.mark_units_failed(
                                        project_id,
                                        omitted_ids,
                                        f"{cf} chunk {chunk_idx}: LLM omitted unit from JSON response",
                                    )
                                    summary["failed"] += len(omitted_ids)
                                summary["processed"] += len(target_items)
                                summary["last_error"] = ""
                                consecutive_errors = 0
                            except Exception as exc:  # noqa: BLE001
                                err_msg = f"{cf} chunk {chunk_idx}: {exc}"
                                db.mark_units_failed(project_id, sorted(allowed_ids), err_msg)
                                summary["failed"] += len(target_items)
                                summary["processed"] += len(target_items)
                                summary["last_error"] = err_msg
                                summary["errors"].append(err_msg)
                                consecutive_errors += 1

                        completed_chunks += 1
                        if progress_cb is not None:
                            progress_cb(completed_chunks, len(planned_chunks), dict(summary))

                        if cancel_event is not None and cancel_event.is_set():
                            summary["cancelled"] = True
                            stop_event.set()
                        elif (
                            max_consecutive_errors > 0
                            and consecutive_errors >= max_consecutive_errors
                            and not summary["aborted"]
                        ):
                            summary["aborted"] = True
                            stop_event.set()

        if summary["aborted"]:
            remaining = unprocessed_skipped + sum(
                len(items) for _, _, items, _ in planned_chunks[next_idx:]
            )
            if remaining > 0:
                summary["failed"] += remaining
            summary["errors"].append(
                f"Aborted after {consecutive_errors} consecutive failed chunks."
            )

        return summary
