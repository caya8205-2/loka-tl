"""Dependency-free ThreadingHTTPServer runtime bridge for Unity plugins."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from loka.core.db import ProjectDB
from loka.core.masking import mask_tags, unmask_tags
from loka.core.models import (
    STATUS_FLAGGED,
    STATUS_MTL_DONE,
    STATUS_PENDING,
    ExtractedOccurrence,
)
from loka.core.text import hash_source, normalize_source
from loka.translators.base import BaseTranslator
from loka.translators.google_public import GooglePublicTranslator


class RuntimeBridgeServer:
    """Local HTTP bridge serving cached/translated strings from a loka-tl SQLite DB."""

    def __init__(
        self,
        project_dir: Path | str,
        *,
        host: str = "127.0.0.1",
        port: int = 17654,
        translator: BaseTranslator | None = None,
    ) -> None:
        self.project_dir = Path(project_dir).resolve()
        self.db_path = self.project_dir / "project.db"
        if not self.db_path.is_file():
            raise FileNotFoundError(f"Project database not found: {self.db_path}")

        self.host = host
        self.port = int(port)
        self._translator = translator or GooglePublicTranslator(item_delay=0.0)
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

        with ProjectDB(self.db_path) as db:
            proj = db.get_project()
            self._project_id = int(proj["id"])
            self._project_name = str(proj["name"])
            self._engine_type = str(proj["engine_type"])
            self._source_lang = str(proj["source_lang"])
            self._target_lang = str(proj["target_lang"])

    @property
    def url(self) -> str:
        if self._server is None:
            return f"http://{self.host}:{self.port}"
        actual_port = self._server.server_address[1]
        return f"http://{self.host}:{actual_port}"

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._thread is not None and self._thread.is_alive()

    def _lookup_or_translate(self, text: str, online_fallback: bool) -> dict[str, Any]:
        norm = normalize_source(text)
        if not norm:
            return {"translated": "", "cached": True, "status": "empty"}

        src_hash = hash_source(norm)
        with self._lock:
            with ProjectDB(self.db_path) as db:
                row = db.conn.execute(
                    """
                    SELECT id, mtl_text, ai_text, final_text, status, tags_json
                      FROM translation_units
                     WHERE project_id = ? AND source_hash = ?
                    """,
                    (self._project_id, src_hash),
                ).fetchone()

                if row is not None:
                    best = row["final_text"] or row["ai_text"] or row["mtl_text"]
                    if best and row["status"] != STATUS_FLAGGED:
                        return {
                            "translated": str(best),
                            "cached": True,
                            "status": str(row["status"]),
                        }
                    unit_id = int(row["id"])
                    tags = json.loads(row["tags_json"] or "[]")
                    status = str(row["status"])
                else:
                    db.add_runtime_occurrences(
                        self._project_id,
                        [
                            ExtractedOccurrence(
                                source_text=norm,
                                context_file="UnityRuntime",
                                context_key="bridge",
                                order_index=0,
                                category="runtime_capture",
                            )
                        ],
                        engine_type=self._engine_type,
                    )
                    row2 = db.conn.execute(
                        "SELECT id, tags_json, status FROM translation_units WHERE project_id = ? AND source_hash = ?",
                        (self._project_id, src_hash),
                    ).fetchone()
                    unit_id = int(row2["id"])
                    tags = json.loads(row2["tags_json"] or "[]")
                    status = str(row2["status"])

        if not online_fallback or status != STATUS_PENDING:
            return {"translated": "", "cached": False, "status": status}

        masked = mask_tags(norm, engine=self._engine_type).masked
        res = self._translator.translate_batch(
            [masked],
            source_lang=self._source_lang,
            target_lang=self._target_lang,
        )
        translated_masked = res[0] if res else None
        if not translated_masked:
            return {"translated": "", "cached": False, "status": STATUS_PENDING}

        restored, errs = unmask_tags(translated_masked, tags)
        new_status = STATUS_FLAGGED if errs else STATUS_MTL_DONE
        with self._lock:
            with ProjectDB(self.db_path) as db:
                db.save_mtl_results(
                    self._project_id,
                    [
                        {
                            "unit_id": unit_id,
                            "mtl_text": restored,
                            "status": new_status,
                            "error_note": "; ".join(errs),
                        }
                    ],
                )
        return {
            "translated": "" if errs else restored,
            "cached": False,
            "status": new_status,
        }

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/api/runtime/health":
                    self._send_json(
                        200,
                        {
                            "status": "ok",
                            "project": bridge._project_name,
                            "engine_type": bridge._engine_type,
                        },
                    )
                    return
                self._send_json(404, {"error": "not_found"})

            def do_POST(self) -> None:  # noqa: N802
                if self.path != "/api/runtime/translate":
                    self._send_json(404, {"error": "not_found"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    body = self.rfile.read(length) if length > 0 else b"{}"
                    data = json.loads(body.decode("utf-8"))
                    text = str(data.get("text", ""))
                    online_fallback = bool(data.get("online_fallback", True))
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                try:
                    result = bridge._lookup_or_translate(text, online_fallback)
                    self._send_json(200, result)
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"error": str(exc)})

        return Handler

    def start_background(self) -> str:
        if self.is_running:
            return self.url
        server = ThreadingHTTPServer((self.host, self.port), self._make_handler())
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._thread.start()
        return self.url

    def serve_forever(self) -> None:
        server = ThreadingHTTPServer((self.host, self.port), self._make_handler())
        self._server = server
        try:
            server.serve_forever()
        finally:
            server.server_close()
            self._server = None

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
