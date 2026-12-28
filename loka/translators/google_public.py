"""Google Translate public web endpoint batch translator (no API key)."""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any

from loka.core.db import ProjectDB
from loka.core.http import RequestCancelledError, cancellable_urlopen
from loka.core.masking import unmask_tags
from loka.core.models import STATUS_FAILED, STATUS_FLAGGED, STATUS_MTL_DONE, STATUS_PENDING
from loka.translators.base import BaseTranslator

ENDPOINT = "https://clients5.google.com/translate_a/t"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)

TransportFn = Callable[[list[str], str, str], Any]
ProgressFn = Callable[[int, int, dict[str, int]], None]


def build_batches(
    texts: list[str],
    max_batch: int = 14,
    max_url_chars: int = 2800,
) -> list[list[str]]:
    """Group strings into URL-safe batches for the GET translate endpoint."""
    batches: list[list[str]] = []
    cur: list[str] = []
    cur_len = 0
    for text in texts:
        encoded_len = len(urllib.parse.quote(text, safe="")) + 3
        if cur and (len(cur) >= max_batch or cur_len + encoded_len > max_url_chars):
            batches.append(cur)
            cur = []
            cur_len = 0
        cur.append(text)
        cur_len += encoded_len
    if cur:
        batches.append(cur)
    return batches


def _normalize_response(raw: Any, expected: int) -> list[str]:
    if isinstance(raw, str):
        items = [raw]
    elif isinstance(raw, list):
        items = []
        for entry in raw:
            if isinstance(entry, list) and entry:
                items.append(str(entry[0]))
            else:
                items.append(str(entry))
    else:
        raise ValueError(f"Unexpected translate response type: {type(raw).__name__}")

    if len(items) != expected:
        raise ValueError(f"Response length mismatch: expected {expected}, got {len(items)}")
    return items


def _wait_if_paused(
    pause_event: threading.Event | None,
    cancel_event: threading.Event | None,
) -> bool:
    """Sleep while paused; return True if cancellation was requested."""
    while pause_event is not None and pause_event.is_set():
        if cancel_event is not None and cancel_event.is_set():
            return True
        time.sleep(0.1)
    return bool(cancel_event is not None and cancel_event.is_set())


def _default_transport_cancellable(
    batch: list[str],
    source_lang: str,
    target_lang: str,
    cancel_event: threading.Event | None = None,
) -> Any:
    params = [("client", "dict-chrome-ex"), ("sl", source_lang), ("tl", target_lang)]
    params.extend(("q", text) for text in batch)
    url = f"{ENDPOINT}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    raw = cancellable_urlopen(req, timeout=40, cancel_event=cancel_event)
    return json.loads(raw.decode("utf-8"))


def _default_transport(batch: list[str], source_lang: str, target_lang: str) -> Any:
    return _default_transport_cancellable(batch, source_lang, target_lang, None)


class GooglePublicTranslator(BaseTranslator):
    """Batched Stage 1 translator using Google's public `clients5` endpoint."""

    def __init__(
        self,
        *,
        max_batch: int = 14,
        max_url_chars: int = 2800,
        retries: int = 4,
        base_delay: float = 1.0,
        item_delay: float = 0.05,
        transport: TransportFn | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.max_batch = max_batch
        self.max_url_chars = max_url_chars
        self.retries = retries
        self.base_delay = base_delay
        self.item_delay = item_delay
        self._transport = transport or _default_transport
        self._sleep = sleep_fn

    def _call_with_retry(
        self,
        batch: list[str],
        source_lang: str,
        target_lang: str,
        cancel_event: threading.Event | None = None,
    ) -> list[str]:
        last_exc: Exception | None = None
        for attempt in range(self.retries):
            if cancel_event is not None and cancel_event.is_set():
                raise RequestCancelledError("Cancelled by user")
            try:
                if self._transport is _default_transport:
                    raw = _default_transport_cancellable(batch, source_lang, target_lang, cancel_event)
                else:
                    raw = self._transport(batch, source_lang, target_lang)
                return _normalize_response(raw, len(batch))
            except RequestCancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt + 1 < self.retries:
                    if cancel_event is not None and cancel_event.is_set():
                        raise RequestCancelledError("Cancelled by user") from None
                    self._sleep(self.base_delay * (attempt + 1))
        raise RuntimeError(f"Batch translation failed after {self.retries} attempts: {last_exc}")

    def translate_batch(
        self,
        texts: list[str],
        source_lang: str = "ja",
        target_lang: str = "en",
        *,
        cancel_event: threading.Event | None = None,
    ) -> list[str | None]:
        if not texts:
            return []
        try:
            res = self._call_with_retry(texts, source_lang, target_lang, cancel_event=cancel_event)
            if self.item_delay > 0 and not (cancel_event is not None and cancel_event.is_set()):
                self._sleep(self.item_delay)
            return list(res)
        except RequestCancelledError:
            raise
        except Exception:  # noqa: BLE001
            # Fallback: translate each item individually so one bad line does not kill the batch.
            out: list[str | None] = []
            for item in texts:
                if cancel_event is not None and cancel_event.is_set():
                    raise RequestCancelledError("Cancelled by user")
                try:
                    out.append(
                        self._call_with_retry([item], source_lang, target_lang, cancel_event=cancel_event)[0]
                    )
                except RequestCancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    out.append(None)
                if self.item_delay > 0 and not (cancel_event is not None and cancel_event.is_set()):
                    self._sleep(self.item_delay)
            return out

    def translate_project(
        self,
        db: ProjectDB,
        project_id: int,
        *,
        workers: int = 4,
        limit: int | None = None,
        retranslate: bool = False,
        checkpoint_size: int = 50,
        cancel_event: threading.Event | None = None,
        pause_event: threading.Event | None = None,
        progress_cb: ProgressFn | None = None,
    ) -> dict[str, Any]:
        """Translate pending units (or re-translate non-manual units) with tag validation."""
        project = db.get_project(project_id)
        source_lang = project["source_lang"]
        target_lang = project["target_lang"]
        pending = db.get_units_for_mtl(project_id, retranslate=retranslate, limit=limit)
        total = len(pending)

        summary: dict[str, Any] = {
            "total": total,
            "translated": 0,
            "flagged": 0,
            "failed": 0,
            "batches": 0,
            "cancelled": False,
            "retranslate": retranslate,
            "revision_id": None,
            "skipped_already_translated": 0,
        }
        if not pending:
            if not retranslate:
                stats = db.get_stats(project_id)
                summary["skipped_already_translated"] = stats["unique_units"] - stats["by_status"].get(
                    STATUS_PENDING, 0
                )
            return summary

        if retranslate:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            summary["revision_id"] = db.create_revision(project_id, f"before-retranslate-{stamp}")

        # Group unit objects following exact URL-safe batch splits on masked_source.
        masked_list = [u.masked_source for u in pending]
        text_batches = build_batches(masked_list, self.max_batch, self.max_url_chars)
        unit_batches = []
        cursor = 0
        for tb in text_batches:
            unit_batches.append(pending[cursor : cursor + len(tb)])
            cursor += len(tb)
        summary["batches"] = len(unit_batches)

        buffer: list[dict[str, Any]] = []
        failed_ids: list[int] = []
        processed = 0

        def flush() -> None:
            if buffer:
                db.save_mtl_results(project_id, buffer, clear_ai=retranslate)
                buffer.clear()
            if failed_ids:
                db.mark_units_failed(
                    project_id,
                    failed_ids,
                    "Google Translate failed (network or rate limit)",
                )
                failed_ids.clear()

        def run_one(units_chunk: list[Any]) -> tuple[list[Any], list[str | None] | None]:
            if _wait_if_paused(pause_event, cancel_event):
                return units_chunk, None
            texts = [u.masked_source for u in units_chunk]
            try:
                return units_chunk, self.translate_batch(
                    texts,
                    source_lang,
                    target_lang,
                    cancel_event=cancel_event,
                )
            except RequestCancelledError:
                return units_chunk, None

        max_workers = max(1, min(int(workers), len(unit_batches)))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [pool.submit(run_one, chunk) for chunk in unit_batches]
            for fut in as_completed(futures):
                if cancel_event is not None and cancel_event.is_set():
                    summary["cancelled"] = True
                    for pending_fut in futures:
                        pending_fut.cancel()
                units_chunk, translated_chunk = fut.result()
                if translated_chunk is None:
                    summary["cancelled"] = True
                    continue
                for unit, translated_masked in zip(units_chunk, translated_chunk):
                    processed += 1
                    if translated_masked is None:
                        failed_ids.append(unit.id)
                        summary["failed"] += 1
                        if len(failed_ids) >= checkpoint_size:
                            flush()
                        continue
                    restored, errors = unmask_tags(translated_masked, unit.tags)
                    if errors:
                        buffer.append(
                            {
                                "unit_id": unit.id,
                                "mtl_text": restored,
                                "status": STATUS_FLAGGED,
                                "error_note": "; ".join(errors),
                            }
                        )
                        summary["flagged"] += 1
                    else:
                        buffer.append(
                            {
                                "unit_id": unit.id,
                                "mtl_text": restored,
                                "status": STATUS_MTL_DONE,
                                "error_note": "",
                            }
                        )
                        summary["translated"] += 1

                    if len(buffer) >= checkpoint_size:
                        flush()
                if progress_cb is not None:
                    progress_cb(processed, total, dict(summary))
                if cancel_event is not None and cancel_event.is_set():
                    summary["cancelled"] = True
                    for pending_fut in futures:
                        pending_fut.cancel()
                    break

        flush()
        if cancel_event is not None and cancel_event.is_set():
            summary["cancelled"] = True
        return summary
