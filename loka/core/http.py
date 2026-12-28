"""Cancellable stdlib HTTP request helpers."""

from __future__ import annotations

import http.client
import socket
import threading
import urllib.request
from typing import Any


class RequestCancelledError(RuntimeError):
    """Raised when an active HTTP request is aborted by a cancel event."""


def cancellable_urlopen(
    req: urllib.request.Request,
    *,
    timeout: float = 40,
    cancel_event: threading.Event | None = None,
) -> bytes:
    """Open *req* and read its full body, aborting promptly when *cancel_event* is set."""
    if cancel_event is None:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    if cancel_event.is_set():
        raise RequestCancelledError("Cancelled by user")

    lock = threading.Lock()
    active_conns: set[http.client.HTTPConnection] = set()
    active_socks: set[socket.socket] = set()
    aborted = False

    def _abort_sock(sock: socket.socket) -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def _abort_conn(conn: http.client.HTTPConnection) -> None:
        sock = getattr(conn, "sock", None)
        if sock is not None:
            _abort_sock(sock)
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass

    def register_conn(conn: http.client.HTTPConnection) -> None:
        with lock:
            active_conns.add(conn)
            is_aborted = aborted
        if is_aborted or cancel_event.is_set():
            _abort_conn(conn)

    def register_sock(sock: socket.socket | None) -> None:
        if sock is None:
            return
        with lock:
            active_socks.add(sock)
            is_aborted = aborted
        if is_aborted or cancel_event.is_set():
            _abort_sock(sock)

    def abort_all() -> None:
        nonlocal aborted
        with lock:
            aborted = True
            socks = list(active_socks)
            conns = list(active_conns)
        for sock in socks:
            _abort_sock(sock)
        for conn in conns:
            _abort_conn(conn)

    class _TrackingHTTPConnection(http.client.HTTPConnection):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            register_conn(self)

        def connect(self) -> None:
            super().connect()
            register_sock(self.sock)

    class _TrackingHTTPSConnection(http.client.HTTPSConnection):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            register_conn(self)

        def connect(self) -> None:
            super().connect()
            register_sock(self.sock)

    class _TrackingHTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, r: urllib.request.Request) -> http.client.HTTPResponse:
            return self.do_open(_TrackingHTTPConnection, r)

    class _TrackingHTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, r: urllib.request.Request) -> http.client.HTTPResponse:
            return self.do_open(
                _TrackingHTTPSConnection,
                r,
                context=self._context,
                check_hostname=self._check_hostname,
            )

    done = threading.Event()
    result: list[bytes] = []
    error: list[BaseException] = []
    opener = urllib.request.build_opener(_TrackingHTTPHandler(), _TrackingHTTPSHandler())

    def fetch() -> None:
        try:
            with opener.open(req, timeout=timeout) as resp:
                register_sock(getattr(resp.fp, "raw", None) and getattr(resp.fp.raw, "_sock", None))
                data = resp.read()
            result.append(data)
        except BaseException as exc:  # noqa: BLE001
            error.append(exc)
        finally:
            done.set()

    worker = threading.Thread(target=fetch, name="loka-http-fetch", daemon=True)
    worker.start()

    while not done.wait(0.05):
        if cancel_event.is_set():
            abort_all()
            raise RequestCancelledError("Cancelled by user")

    if cancel_event.is_set():
        abort_all()
        raise RequestCancelledError("Cancelled by user")
    if error:
        raise error[0]
    return result[0]
