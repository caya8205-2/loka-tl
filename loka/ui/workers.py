"""Reusable background worker thread with cooperative pause and cancel."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QThread, Signal

ProgressCb = Callable[[int, int, str], None]


class FunctionWorker(QThread):
    """Runs `fn(emit_progress)` off the Qt main thread and emits signals back."""

    progress = Signal(int, int, str)
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable[[ProgressCb], Any], parent: Any = None) -> None:
        super().__init__(parent)
        self._fn = fn
        self.cancel_event = threading.Event()
        self.pause_event = threading.Event()

    @property
    def is_paused(self) -> bool:
        return self.pause_event.is_set()

    @property
    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def pause(self) -> None:
        self.pause_event.set()

    def resume(self) -> None:
        self.pause_event.clear()

    def cancel(self) -> None:
        self.cancel_event.set()
        self.pause_event.clear()

    def run(self) -> None:
        try:
            result = self._fn(lambda done, total, msg: self.progress.emit(done, total, msg))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))
            return
        self.succeeded.emit(result)
