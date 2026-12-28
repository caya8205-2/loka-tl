"""Thread-safe background job runner with cooperative pause, cancel, and ETA."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

EmitFn = Callable[[int, int, str], None]
JobFn = Callable[[EmitFn, threading.Event, threading.Event], dict[str, Any]]

_ACTIVE_STATUSES = frozenset({"running", "paused", "cancelling"})
_MAX_LOGS = 500


class JobManager:
    """Runs one background job at a time (init, mtl, ai_edit, glossary_ai)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pause_event = threading.Event()
        self._cancel_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at: float = 0.0
        self._paused_at: float | None = None
        self._paused_total: float = 0.0
        self._base_eta_sec: float | None = None
        self._base_eta_elapsed: float = 0.0
        self._state: dict[str, Any] = {
            "id": "",
            "kind": "",
            "label": "Idle",
            "status": "idle",
            "done": 0,
            "total": 0,
            "percent": 0,
            "elapsed_sec": 0,
            "eta_sec": None,
            "logs": [],
            "summary": None,
            "error": "",
            "seq": 0,
        }

    def is_active(self) -> bool:
        with self._lock:
            return self._state["status"] in _ACTIVE_STATUSES

    def _active_elapsed_unlocked(self) -> float:
        if self._started_at <= 0.0:
            return 0.0
        now = self._paused_at if self._paused_at is not None else time.monotonic()
        return max(0.0, now - self._started_at - self._paused_total)

    def _snapshot_unlocked(self) -> dict[str, Any]:
        status = self._state["status"]
        if status in _ACTIVE_STATUSES:
            active_elapsed = self._active_elapsed_unlocked()
            elapsed_sec = int(round(active_elapsed))
        else:
            active_elapsed = 0.0
            elapsed_sec = int(self._state.get("elapsed_sec", 0) or 0)

        if status in ("running", "paused") and self._base_eta_sec is not None:
            since = max(0.0, active_elapsed - self._base_eta_elapsed)
            eta_sec: int | None = max(1, int(round(self._base_eta_sec - since)))
        else:
            eta_sec = None

        return {
            **self._state,
            "elapsed_sec": elapsed_sec,
            "eta_sec": eta_sec,
            "logs": list(self._state["logs"]),
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_unlocked()

    def _append_log_unlocked(self, line: str) -> None:
        if not line:
            return
        logs: list[str] = self._state["logs"]
        logs.append(line)
        if len(logs) > _MAX_LOGS:
            del logs[: len(logs) - _MAX_LOGS]

    def start(self, kind: str, label: str, fn: JobFn, *, initial_log: str = "") -> dict[str, Any]:
        with self._lock:
            if self._state["status"] in _ACTIVE_STATUSES:
                raise RuntimeError(f"Another job is already running: {self._state['label']}")
            self._pause_event = threading.Event()
            self._cancel_event = threading.Event()
            pause_ev = self._pause_event
            cancel_ev = self._cancel_event
            job_id = uuid.uuid4().hex[:10]
            self._started_at = time.monotonic()
            self._paused_at = None
            self._paused_total = 0.0
            self._base_eta_sec = None
            self._base_eta_elapsed = 0.0
            self._state = {
                "id": job_id,
                "kind": kind,
                "label": label,
                "status": "running",
                "done": 0,
                "total": 0,
                "percent": 0,
                "elapsed_sec": 0,
                "eta_sec": None,
                "logs": [initial_log] if initial_log else [],
                "summary": None,
                "error": "",
                "seq": self._state["seq"] + 1,
            }

        def emit(done: int, total: int, msg: str) -> None:
            with self._lock:
                if self._state["id"] != job_id or self._state["status"] == "cancelling":
                    return
                self._state["done"] = int(done)
                self._state["total"] = int(total)
                self._state["percent"] = int((done / total) * 100) if total > 0 else 0
                elapsed = self._active_elapsed_unlocked()
                if done > 0 and total > done and elapsed > 0:
                    self._base_eta_sec = (elapsed / float(done)) * float(total - done)
                    self._base_eta_elapsed = elapsed
                else:
                    self._base_eta_sec = None
                if msg:
                    self._append_log_unlocked(str(msg))
                self._state["seq"] += 1

        def runner() -> None:
            try:
                summary = fn(emit, pause_ev, cancel_ev) or {}
                with self._lock:
                    if self._state["id"] != job_id:
                        return
                    self._state["summary"] = summary
                    if summary.get("cancelled") or cancel_ev.is_set():
                        self._state["status"] = "cancelled"
                        self._state["done"] = 0
                        self._state["total"] = 0
                        self._state["percent"] = 0
                        self._state["elapsed_sec"] = 0
                        self._state["eta_sec"] = None
                        self._started_at = 0.0
                        self._paused_at = None
                        self._paused_total = 0.0
                        self._base_eta_sec = None
                        self._append_log_unlocked(
                            "Cancelled. Progress reset to 0% (completed batches were saved)."
                        )
                    elif summary.get("aborted"):
                        self._state["status"] = "stopped"
                        self._state["elapsed_sec"] = int(round(self._active_elapsed_unlocked()))
                        self._state["eta_sec"] = None
                        self._base_eta_sec = None
                    else:
                        self._state["status"] = "done"
                        self._state["elapsed_sec"] = int(round(self._active_elapsed_unlocked()))
                        self._state["eta_sec"] = None
                        self._base_eta_sec = None
                        if self._state["total"] > 0:
                            self._state["percent"] = 100
                        elif summary.get("total", 0) == 0 and kind == "mtl":
                            self._state["percent"] = 0
                    self._state["seq"] += 1
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    if self._state["id"] != job_id:
                        return
                    if cancel_ev.is_set():
                        self._state["status"] = "cancelled"
                        self._state["done"] = 0
                        self._state["total"] = 0
                        self._state["percent"] = 0
                        self._state["elapsed_sec"] = 0
                        self._state["eta_sec"] = None
                        self._started_at = 0.0
                        self._paused_at = None
                        self._paused_total = 0.0
                        self._base_eta_sec = None
                        self._state["error"] = ""
                        self._append_log_unlocked(
                            "Cancelled. Progress reset to 0% (completed batches were saved)."
                        )
                    else:
                        self._state["error"] = str(exc)
                        self._state["status"] = "failed"
                        self._state["elapsed_sec"] = int(round(self._active_elapsed_unlocked()))
                        self._state["eta_sec"] = None
                        self._base_eta_sec = None
                        self._append_log_unlocked(f"Failed: {exc}")
                    self._state["seq"] += 1

        self._thread = threading.Thread(target=runner, name=f"loka-job-{kind}", daemon=True)
        self._thread.start()
        return self.snapshot()

    def pause_toggle(self) -> dict[str, Any]:
        with self._lock:
            status = self._state["status"]
            if status == "running":
                self._pause_event.set()
                self._paused_at = time.monotonic()
                self._state["status"] = "paused"
                self._append_log_unlocked("Paused after the current batch finishes.")
                self._state["seq"] += 1
            elif status == "paused":
                self._pause_event.clear()
                if self._paused_at is not None:
                    self._paused_total += max(0.0, time.monotonic() - self._paused_at)
                    self._paused_at = None
                self._state["status"] = "running"
                self._append_log_unlocked("Resumed.")
                self._state["seq"] += 1
            return self._snapshot_unlocked()

    def cancel(self) -> dict[str, Any]:
        with self._lock:
            if self._state["status"] in ("running", "paused"):
                if self._paused_at is not None:
                    self._paused_total += max(0.0, time.monotonic() - self._paused_at)
                    self._paused_at = None
                self._base_eta_sec = None
                self._cancel_event.set()
                self._pause_event.clear()
                self._state["status"] = "cancelling"
                self._append_log_unlocked("Cancelling active request...")
                self._state["seq"] += 1
            return self._snapshot_unlocked()
