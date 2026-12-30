"""Stdlib HTTP/JSON API server and static SPA host for loka-tl."""

from __future__ import annotations

import hmac
import json
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from loka import __version__
from loka.adapters.detector import detect_game, get_adapter
from loka.adapters.unity_mono import UnityMonoAdapter
from loka.ai.glossary_extractor import extract_glossary_offline, extract_glossary_with_llm
from loka.ai.image_editor import (
    batch_ai_edit_ui_images,
    clear_layer_state,
    clear_overlay_regions,
    clear_queued_on_draft,
    edit_image_native_ai,
    edit_image_vision_overlay,
    list_ui_images_enriched,
    load_layer_state,
    load_overlay_regions,
    render_text_overlay,
    save_layer_state,
    save_overlay_regions,
    scan_ui_images_with_vision,
    set_ui_images_review,
)
from loka.ai.post_editor import AiPostEditor
from loka.ai.providers import PROVIDER_PRESETS, LlmClient, LlmConfig
from loka.bridge.server import RuntimeBridgeServer
from loka.cli.main import _slugify
from loka.core.backup import BackupManager
from loka.core.db import ProjectDB
from loka.core.masking import validate_unmasked_tags
from loka.core.overrides import (
    accept_draft_image,
    discard_draft_image,
    has_draft_image,
    list_overrides,
    load_decrypted_image_bytes,
    make_thumbnail_bytes,
    prepare_ui_image,
    remove_override,
    save_draft_image,
    save_image_override,
    stage_overrides,
)
from loka.core.packager import package_zip
from loka.mcp_server.harnesses import install_for_harnesses, list_harnesses
from loka.mcp_server.server import build_mcp_client_config, install_mcp_skill
from loka.server.jobs import JobManager
from loka.server.settings_store import (
    PROVIDER_OPTIONS,
    add_recent_project,
    remove_recent_project,
    get_active_profile,
    load_settings,
    provider_label,
    save_llm_profiles,
    save_run_prefs,
    set_active_profile,
    set_theme,
)
from loka.translators.google_public import GooglePublicTranslator

_DEFAULT_WEB_DIST = Path(__file__).resolve().parent.parent / "web_dist"
_ALLOWED_ORIGIN_RE = re.compile(
    r"^(https?://(127\.0\.0\.1|localhost)(:\d+)?|https?://tauri\.localhost|tauri://localhost)$"
)


def _open_project_db(project_dir: str | Path) -> tuple[Path, ProjectDB, dict[str, Any]]:
    proj_root = Path(project_dir).resolve()
    db_path = proj_root / "project.db"
    if not db_path.is_file():
        raise FileNotFoundError(f"Project database not found: {db_path}")
    db = ProjectDB(db_path)
    db.init_schema()
    project = db.get_project()
    return proj_root, db, project


def _serialize_unit(u: Any) -> dict[str, Any]:
    return {
        "id": u.id,
        "project_id": u.project_id,
        "source_text": u.source_text,
        "mtl_text": u.mtl_text,
        "ai_text": u.ai_text,
        "final_text": u.final_text,
        "status": u.status,
        "error_note": u.error_note,
        "tags": list(u.tags),
        "updated_at": u.updated_at,
    }


def _serialize_glossary(e: Any) -> dict[str, Any]:
    return {
        "id": e.id,
        "source_term": e.source_term,
        "target_term": e.target_term,
        "category": e.category,
        "pronoun": e.pronoun,
        "notes": e.notes,
    }


def _build_project_state(proj_root: Path, bridge: RuntimeBridgeServer | None) -> dict[str, Any]:
    _, db, project = _open_project_db(proj_root)
    try:
        pid = project["id"]
        stats = db.get_stats(pid)
        context_files = db.list_context_files(pid)
        revisions = db.list_revisions(pid)
    finally:
        db.close()
    bridge_running = bool(bridge is not None and bridge.is_running)
    bak_status = BackupManager.get_status(proj_root / "backup")
    ov_list = list_overrides(proj_root)
    return {
        "project_dir": str(proj_root),
        "project": project,
        "stats": stats,
        "context_files": context_files,
        "revisions": revisions,
        "has_backup": bak_status["has_backup"],
        "patch_installed": bak_status["patch_installed"],
        "backup_summary": bak_status,
        "overrides_count": len(ov_list),
        "overrides_dir": str(proj_root / "overrides"),
        "bridge_running": bridge_running,
        "bridge_url": bridge.url if bridge_running and bridge is not None else "",
    }


def _build_settings_payload() -> dict[str, Any]:
    data = load_settings()
    presets = {
        key: {
            "label": provider_label(key),
            "wire_format": wire,
            "default_base_url": url,
            "env_var": env_var,
            "default_model": default_model,
        }
        for key, (wire, url, env_var, default_model) in PROVIDER_PRESETS.items()
    }
    return {
        **data,
        "provider_options": [{"label": label, "key": key} for label, key in PROVIDER_OPTIONS],
        "provider_presets": presets,
    }


def _pick_folder_tk(initial_dir: str = "") -> str:
    try:
        import tkinter as tk
        from tkinter import filedialog
    except ImportError as exc:
        raise RuntimeError("Native folder dialog is unavailable in this Python environment.") from exc
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return filedialog.askdirectory(initialdir=initial_dir or str(Path.cwd()), title="Select folder") or ""
    finally:
        root.destroy()


def _save_zip_tk(default_name: str, initial_dir: str = "") -> str:
    try:
        import tkinter as tk
        from tkinter import filedialog
    except ImportError as exc:
        raise RuntimeError("Native save dialog is unavailable in this Python environment.") from exc
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return (
            filedialog.asksaveasfilename(
                initialdir=initial_dir or str(Path.cwd()),
                initialfile=default_name,
                defaultextension=".zip",
                filetypes=[("ZIP archives", "*.zip")],
                title="Export release ZIP",
            )
            or ""
        )
    finally:
        root.destroy()


def _pick_image_tk(initial_dir: str = "") -> str:
    try:
        import tkinter as tk
        from tkinter import filedialog
    except ImportError as exc:
        raise RuntimeError("Native file dialog is unavailable in this Python environment.") from exc
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return (
            filedialog.askopenfilename(
                initialdir=initial_dir or str(Path.cwd()),
                filetypes=[
                    ("UI images", "*.png *.jpg *.jpeg *.webp *.rpgmvp *.png_"),
                    ("All files", "*.*"),
                ],
                title="Select replacement image",
            )
            or ""
        )
    finally:
        root.destroy()


def _open_folder_os(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(str(folder))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(folder)])
    else:
        subprocess.Popen(["xdg-open", str(folder)])


class _ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class LokaApiServer:
    """Local HTTP/JSON API server with optional session token auth and SPA static hosting."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        token: str | None = None,
        require_token: bool = True,
        web_dist: Path | str | None = None,
        initial_project: str = "",
    ) -> None:
        self.host = host
        self.requested_port = int(port)
        self.token = token if token is not None else (secrets.token_urlsafe(24) if require_token else "")
        self.web_dist = Path(web_dist).resolve() if web_dist else _DEFAULT_WEB_DIST.resolve()
        self.initial_project = str(Path(initial_project).resolve()) if initial_project else ""
        self.jobs = JobManager()
        self._bridge_lock = threading.Lock()
        self._bridge: RuntimeBridgeServer | None = None
        self._bridge_project_dir: str = ""
        self._thread: threading.Thread | None = None

        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _apply_cors(self) -> None:
                origin = self.headers.get("Origin", "")
                if origin and _ALLOWED_ORIGIN_RE.match(origin):
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Loka-Token")

            def _send_json(self, status: int, payload: Any) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self._apply_cors()
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _send_static(self, raw_path: str) -> None:
                if not parent.web_dist.is_dir():
                    self._send_json(404, {"error": f"Frontend build not found at {parent.web_dist}"})
                    return
                rel = raw_path.lstrip("/") or "index.html"
                candidate = (parent.web_dist / rel).resolve()
                try:
                    candidate.relative_to(parent.web_dist)
                except ValueError:
                    self._send_json(403, {"error": "Forbidden path"})
                    return
                if not candidate.is_file():
                    if "." in Path(rel).name:
                        self._send_json(404, {"error": "Asset not found"})
                        return
                    candidate = parent.web_dist / "index.html"
                    if not candidate.is_file():
                        self._send_json(404, {"error": "index.html not found"})
                        return
                data = candidate.read_bytes()
                ctype, _ = mimetypes.guess_type(str(candidate))
                if not ctype:
                    ctype = "application/octet-stream"
                if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                    ctype = f"{ctype}; charset=utf-8"
                self.send_response(200)
                self._apply_cors()
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _read_json_body(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length <= 0:
                    return {}
                raw = self.rfile.read(length)
                if not raw:
                    return {}
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except json.JSONDecodeError as exc:
                    raise _ApiError(400, f"Invalid JSON body: {exc}") from exc
                if not isinstance(parsed, dict):
                    raise _ApiError(400, "JSON body must be an object")
                return parsed

            def _send_bytes(self, status: int, data: bytes, content_type: str) -> None:
                self.send_response(status)
                self._apply_cors()
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def _check_auth(self, path: str, query: dict[str, list[str]] | None = None) -> bool:
                if not parent.token or path == "/api/health":
                    return True
                supplied = self.headers.get("X-Loka-Token", "")
                if not supplied and query is not None and path == "/api/assets/image-preview":
                    supplied = parent._qstr(query, "token")
                if not hmac.compare_digest(supplied, parent.token):
                    self._send_json(401, {"error": "Unauthorized"})
                    return False
                return True

            def _dispatch(self, method: str) -> None:
                parsed_url = urllib.parse.urlparse(self.path)
                path = parsed_url.path
                query = urllib.parse.parse_qs(parsed_url.query, keep_blank_values=True)

                if not path.startswith("/api/"):
                    if method == "GET":
                        self._send_static(path)
                        return
                    self._send_json(405, {"error": "Method not allowed"})
                    return

                if method == "GET" and path == "/api/assets/image-preview":
                    if not self._check_auth(path, query):
                        return
                    try:
                        data, mime = parent._serve_image_preview(query)
                        self._send_bytes(200, data, mime)
                    except _ApiError as exc:
                        self._send_json(exc.status, {"error": exc.message})
                    except FileNotFoundError as exc:
                        self._send_json(404, {"error": str(exc)})
                    except ValueError as exc:
                        self._send_json(400, {"error": str(exc)})
                    except Exception as exc:  # noqa: BLE001
                        self._send_json(500, {"error": str(exc)})
                    return

                if not self._check_auth(path):
                    return

                try:
                    body = self._read_json_body() if method in ("POST", "PUT", "PATCH", "DELETE") else {}
                    res = parent._route(method, path, query, body)
                    self._send_json(200, res)
                except _ApiError as exc:
                    self._send_json(exc.status, {"error": exc.message})
                except FileNotFoundError as exc:
                    self._send_json(404, {"error": str(exc)})
                except KeyError as exc:
                    self._send_json(404, {"error": str(exc)})
                except RuntimeError as exc:
                    self._send_json(409, {"error": str(exc)})
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"error": str(exc)})

            def do_OPTIONS(self) -> None:  # noqa: N802
                self.send_response(204)
                self._apply_cors()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                self._dispatch("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._dispatch("POST")

            def do_PUT(self) -> None:  # noqa: N802
                self._dispatch("PUT")

            def do_PATCH(self) -> None:  # noqa: N802
                self._dispatch("PATCH")

            def do_DELETE(self) -> None:  # noqa: N802
                self._dispatch("DELETE")

        self._httpd = ThreadingHTTPServer((self.host, self.requested_port), Handler)
        self._httpd.daemon_threads = True

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start_background(self) -> str:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._httpd.serve_forever, name="loka-api", daemon=True)
            self._thread.start()
        return self.url

    def serve_forever(self) -> None:
        self._httpd.serve_forever()

    def _stop_bridge(self) -> None:
        with self._bridge_lock:
            if self._bridge is not None:
                self._bridge.stop()
                self._bridge = None
                self._bridge_project_dir = ""

    def stop(self) -> None:
        self._stop_bridge()
        self._httpd.shutdown()
        self._httpd.server_close()

    def _qstr(self, query: dict[str, list[str]], key: str, default: str = "") -> str:
        vals = query.get(key)
        return vals[0] if vals else default

    def _active_bridge_for(self, proj_root: Path) -> RuntimeBridgeServer | None:
        with self._bridge_lock:
            if self._bridge is not None and self._bridge.is_running:
                if self._bridge_project_dir == str(proj_root.resolve()):
                    return self._bridge
            return None

    def _serve_image_preview(self, query: dict[str, list[str]]) -> tuple[bytes, str]:
        raw_dir = self._qstr(query, "project_dir").strip()
        rel_path = self._qstr(query, "path").strip()
        source = self._qstr(query, "source", "original").strip() or "original"
        thumb = self._qstr(query, "thumb", "0").strip().lower() in ("1", "true", "yes")
        if not raw_dir or not rel_path:
            raise _ApiError(400, "project_dir and path query parameters are required.")
        proj_root, db, project = _open_project_db(raw_dir)
        try:
            game_path = project["game_path"]
            engine_type = project["engine_type"]
        finally:
            db.close()
        raw, mime = load_decrypted_image_bytes(
            proj_root,
            game_path,
            engine_type,
            rel_path,
            source=source,
        )
        if thumb:
            return make_thumbnail_bytes(raw, mime, max_side=320)
        return raw, mime

    def _route(
        self,
        method: str,
        path: str,
        query: dict[str, list[str]],
        body: dict[str, Any],
    ) -> Any:
        if method == "GET" and path == "/api/health":
            return {
                "ok": True,
                "version": __version__,
                "initial_project": self.initial_project,
                "default_workspace": str((Path.cwd() / "workspace").resolve()),
            }

        # Settings
        if method == "GET" and path == "/api/settings":
            return _build_settings_payload()
        if method == "PUT" and path == "/api/settings/theme":
            set_theme(str(body.get("theme", "light")))
            return _build_settings_payload()
        if method == "PUT" and path == "/api/settings/llm-profiles":
            profiles = body.get("profiles")
            if not isinstance(profiles, list):
                raise _ApiError(400, "'profiles' must be a list")
            active_id = str(body.get("active_profile_id", ""))
            save_llm_profiles(profiles, active_id)
            return _build_settings_payload()
        if method == "PUT" and path == "/api/settings/active-profile":
            set_active_profile(str(body.get("profile_id", "")))
            return _build_settings_payload()
        if method == "PUT" and path == "/api/settings/run-prefs":
            save_run_prefs(
                batch_size=body.get("batch_size"),
                include_flagged=body.get("include_flagged"),
                ai_workers=body.get("ai_workers"),
                ai_delay_sec=body.get("ai_delay_sec"),
                mtl_workers=body.get("mtl_workers"),
                mtl_limit=body.get("mtl_limit"),
            )
            return _build_settings_payload()

        # Dialog fallbacks for browser mode
        if method == "POST" and path == "/api/dialogs/pick-folder":
            return {"path": _pick_folder_tk(str(body.get("initial_dir", "")))}
        if method == "POST" and path == "/api/dialogs/save-zip":
            return {
                "path": _save_zip_tk(
                    str(body.get("default_name", "patch.zip")),
                    str(body.get("initial_dir", "")),
                )
            }
        if method == "POST" and path == "/api/dialogs/pick-image":
            return {"path": _pick_image_tk(str(body.get("initial_dir", "")))}

        # Jobs
        if method == "GET" and path == "/api/jobs/current":
            return self.jobs.snapshot()
        if method == "POST" and path == "/api/jobs/pause":
            return self.jobs.pause_toggle()
        if method == "POST" and path == "/api/jobs/cancel":
            return self.jobs.cancel()

        # Detection & projects
        if method == "POST" and path == "/api/detect":
            game_dir = str(body.get("game_dir", "")).strip()
            if not game_dir:
                raise _ApiError(400, "Enter a game folder path first.")
            det = detect_game(game_dir)
            return {
                "engine_id": det.engine_id,
                "display_name": det.display_name,
                "game_dir": det.game_dir,
                "supported": det.supported,
                "mode": det.mode,
                "details": det.details,
            }

        if method == "POST" and path == "/api/projects/init":
            game_dir = str(body.get("game_dir", "")).strip()
            if not game_dir:
                raise _ApiError(400, "Game folder is required.")
            det = detect_game(game_dir)
            if not det.supported:
                raise _ApiError(400, f"Engine '{det.display_name}' is not supported yet.")
            adapter = get_adapter(det.engine_id)
            if adapter is None:
                raise _ApiError(400, f"No adapter registered for '{det.engine_id}'.")

            name = str(body.get("name", "")).strip() or Path(det.game_dir).name
            source_lang = str(body.get("source_lang", "ja")).strip() or "ja"
            target_lang = str(body.get("target_lang", "en")).strip() or "en"
            ws_raw = str(body.get("workspace_dir", "")).strip()
            ws_root = Path(ws_raw).resolve() if ws_raw else (Path.cwd() / "workspace").resolve()
            project_dir = ws_root / f"{_slugify(name)}-{_slugify(target_lang)}"

            def run_init(emit: Any, _pause: Any, _cancel: Any) -> dict[str, Any]:
                emit(0, 1, f"Extracting strings from {name} ({det.display_name})...")
                project_dir.mkdir(parents=True, exist_ok=True)
                with ProjectDB(project_dir / "project.db") as db:
                    pid = db.create_or_update_project(
                        name=name,
                        game_path=det.game_dir,
                        engine_type=det.engine_id,
                        source_lang=source_lang,
                        target_lang=target_lang,
                        mode=det.mode,
                    )
                    occs = adapter.extract(det.game_dir, source_lang=source_lang)
                    stats = db.upsert_extracted(pid, occs, engine_type=det.engine_id)
                add_recent_project(project_dir)
                emit(
                    1,
                    1,
                    f"Extracted {stats['total_occurrences']} occurrences ({stats['unique_units']} unique units).",
                )
                return {"project_dir": str(project_dir), "extract": stats}

            return self.jobs.start("init", f"Initializing {name}", run_init, initial_log=f"Creating {project_dir}...")

        if method == "POST" and path == "/api/projects/open":
            raw_dir = str(body.get("project_dir", "")).strip()
            if not raw_dir:
                raise _ApiError(400, "Project folder is required.")
            proj_root = Path(raw_dir).resolve()
            state = _build_project_state(proj_root, self._active_bridge_for(proj_root))
            add_recent_project(proj_root)
            return state

        if method == "GET" and path == "/api/projects/state":
            raw_dir = self._qstr(query, "project_dir").strip()
            if not raw_dir:
                raise _ApiError(400, "project_dir query parameter is required.")
            proj_root = Path(raw_dir).resolve()
            return _build_project_state(proj_root, self._active_bridge_for(proj_root))

        if method == "PATCH" and path == "/api/projects/languages":
            raw_dir = str(body.get("project_dir", "")).strip()
            proj_root, db, project = _open_project_db(raw_dir)
            try:
                db.update_project_languages(
                    project["id"],
                    source_lang=body.get("source_lang"),
                    target_lang=body.get("target_lang"),
                )
            finally:
                db.close()
            return _build_project_state(proj_root, self._active_bridge_for(proj_root))

        if method == "PATCH" and path == "/api/projects/metadata":
            raw_dir = str(body.get("project_dir", "")).strip()
            proj_root, db, project = _open_project_db(raw_dir)
            try:
                new_name = body.get("name")
                new_game_path = body.get("game_path")
                if new_game_path is not None:
                    gp = str(new_game_path).strip()
                    if not gp or not Path(gp).resolve().is_dir():
                        raise _ApiError(400, f"Game folder not found: {gp}")
                db.update_project_metadata(
                    project["id"],
                    name=str(new_name) if new_name is not None else None,
                    game_path=str(new_game_path) if new_game_path is not None else None,
                )
            finally:
                db.close()
            return _build_project_state(proj_root, self._active_bridge_for(proj_root))

        if method == "POST" and path == "/api/projects/delete":
            raw_dir = str(body.get("project_dir", "")).strip()
            if not raw_dir:
                raise _ApiError(400, "Project folder is required.")
            delete_files = bool(body.get("delete_files", False))
            proj_root = Path(raw_dir).resolve()
            if delete_files:
                if self.jobs.is_active():
                    raise _ApiError(409, "Wait for or cancel the active background job before deleting a project.")
                if (
                    len(proj_root.parts) <= 2
                    or proj_root == Path.home().resolve()
                    or not proj_root.is_dir()
                    or not (proj_root / "project.db").is_file()
                ):
                    raise _ApiError(
                        400,
                        f"Refusing to delete: folder is not a valid loka workspace (missing project.db): {proj_root}",
                    )
                if self._active_bridge_for(proj_root) is not None:
                    self._stop_bridge()
                shutil.rmtree(proj_root)
            remove_recent_project(proj_root)
            return {
                "deleted_files": delete_files,
                "project_dir": str(proj_root),
                "settings": _build_settings_payload(),
            }

        # Translation units
        if method == "GET" and path == "/api/units":
            raw_dir = self._qstr(query, "project_dir").strip()
            status = self._qstr(query, "status").strip() or None
            context_file = self._qstr(query, "context_file").strip() or None
            search = self._qstr(query, "search").strip() or None
            limit = max(1, min(1000, int(self._qstr(query, "limit", "200") or 200)))
            offset = max(0, int(self._qstr(query, "offset", "0") or 0))
            _, db, project = _open_project_db(raw_dir)
            try:
                pid = project["id"]
                units = db.list_units(
                    pid,
                    status=status,
                    search=search,
                    context_file=context_file,
                    limit=limit,
                    offset=offset,
                )
                where = ["u.project_id = ?"]
                params: list[Any] = [pid]
                join = ""
                if context_file:
                    join = "JOIN occurrences o ON o.unit_id = u.id AND o.project_id = u.project_id"
                    where.append("o.context_file = ?")
                    params.append(context_file)
                if status:
                    where.append("u.status = ?")
                    params.append(status)
                if search:
                    like = f"%{search}%"
                    where.append("(u.source_text LIKE ? OR u.mtl_text LIKE ? OR u.ai_text LIKE ? OR u.final_text LIKE ?)")
                    params.extend([like, like, like, like])
                total_matching = int(
                    db.conn.execute(
                        f"SELECT COUNT(DISTINCT u.id) FROM translation_units u {join} WHERE {' AND '.join(where)}",
                        params,
                    ).fetchone()[0]
                )
                total_project = int(
                    db.conn.execute(
                        "SELECT COUNT(*) FROM translation_units WHERE project_id = ?",
                        (pid,),
                    ).fetchone()[0]
                )
                return {
                    "units": [_serialize_unit(u) for u in units],
                    "total_matching": total_matching,
                    "total_project": total_project,
                    "limit": limit,
                    "offset": offset,
                }
            finally:
                db.close()

        if method == "POST" and path == "/api/units/manual":
            raw_dir = str(body.get("project_dir", "")).strip()
            unit_id = int(body["unit_id"])
            final_text = str(body.get("final_text", ""))
            _, db, project = _open_project_db(raw_dir)
            try:
                existing = db.get_units_by_ids(project["id"], [unit_id]).get(unit_id)
                if existing is None:
                    raise KeyError(f"Unit #{unit_id} not found")
                errs = validate_unmasked_tags(final_text, existing.tags, engine=project["engine_type"])
                db.set_manual_edit(project["id"], unit_id, final_text)
                updated = db.get_units_by_ids(project["id"], [unit_id])[unit_id]
                return {"unit": _serialize_unit(updated), "tag_errors": errs}
            finally:
                db.close()

        if method == "POST" and path == "/api/units/validate-tags":
            raw_dir = str(body.get("project_dir", "")).strip()
            text = str(body.get("text", ""))
            tags = body.get("tags", [])
            _, db, project = _open_project_db(raw_dir)
            try:
                errs = validate_unmasked_tags(text, list(tags), engine=project["engine_type"])
                return {"errors": errs}
            finally:
                db.close()

        # Glossary
        if method == "GET" and path == "/api/glossary":
            raw_dir = self._qstr(query, "project_dir").strip()
            _, db, project = _open_project_db(raw_dir)
            try:
                return {"entries": [_serialize_glossary(e) for e in db.list_glossary(project["id"])]}
            finally:
                db.close()

        if method == "POST" and path == "/api/glossary":
            raw_dir = str(body.get("project_dir", "")).strip()
            src = str(body.get("source_term", "")).strip()
            dst = str(body.get("target_term", "")).strip()
            if not src or not dst:
                raise _ApiError(400, "Both source term and target term are required.")
            _, db, project = _open_project_db(raw_dir)
            try:
                gid = db.upsert_glossary(
                    project["id"],
                    src,
                    dst,
                    category=str(body.get("category", "term")).strip() or "term",
                    pronoun=str(body.get("pronoun", "")).strip(),
                    notes=str(body.get("notes", "")).strip(),
                )
                return {"id": gid, "entries": [_serialize_glossary(e) for e in db.list_glossary(project["id"])]}
            finally:
                db.close()

        if method == "DELETE" and path == "/api/glossary":
            raw_dir = str(body.get("project_dir", "")).strip()
            src = str(body.get("source_term", "")).strip()
            if not src:
                raise _ApiError(400, "source_term is required.")
            _, db, project = _open_project_db(raw_dir)
            try:
                deleted = db.delete_glossary(project["id"], src)
                return {"deleted": deleted, "entries": [_serialize_glossary(e) for e in db.list_glossary(project["id"])]}
            finally:
                db.close()

        if method == "POST" and path == "/api/glossary/scan-offline":
            raw_dir = str(body.get("project_dir", "")).strip()
            _, db, project = _open_project_db(raw_dir)
            try:
                res = extract_glossary_offline(db, project["id"])
                return {**res, "entries": [_serialize_glossary(e) for e in db.list_glossary(project["id"])]}
            finally:
                db.close()

        if method == "POST" and path == "/api/glossary/scan-ai":
            raw_dir = str(body.get("project_dir", "")).strip()
            proj_root, db, project = _open_project_db(raw_dir)
            pid = project["id"]
            db.close()
            profile = get_active_profile(body.get("profile_id") or None)
            batch_size = max(5, min(100, int(body.get("batch_size", 40) or 40)))
            workers = max(1, min(8, int(body.get("workers", 1) or 1)))
            request_delay = max(0.0, min(60.0, float(body.get("request_delay", 0.0) or 0.0)))
            client = LlmClient(
                LlmConfig(
                    provider=profile["provider"],
                    model=profile["model"],
                    base_url=profile["base_url"],
                    api_key=profile["api_key"],
                )
            )

            def run_gloss(emit: Any, pause_ev: threading.Event, cancel_ev: threading.Event) -> dict[str, Any]:
                with ProjectDB(proj_root / "project.db") as gdb:
                    return extract_glossary_with_llm(
                        gdb,
                        pid,
                        client,
                        batch_size=batch_size,
                        workers=workers,
                        request_delay=request_delay,
                        pause_event=pause_ev,
                        cancel_event=cancel_ev,
                        progress_cb=lambda done, total, msg: emit(done, total, msg),
                    )

            return self.jobs.start(
                "glossary_ai",
                f"AI glossary scan ({profile['name']})",
                run_gloss,
                initial_log=(
                    f"Scanning dialogue with {profile['name']} "
                    f"(lines/req={batch_size}, parallel={workers}, delay={request_delay:g}s)..."
                ),
            )

        # Stage 1 MTL
        if method == "POST" and path == "/api/mtl/run":
            raw_dir = str(body.get("project_dir", "")).strip()
            proj_root, db, project = _open_project_db(raw_dir)
            pid = project["id"]
            src_lang = project["source_lang"]
            tgt_lang = project["target_lang"]
            db.close()

            workers = max(1, min(8, int(body.get("workers", 4) or 4)))
            raw_limit = int(body.get("limit", 0) or 0)
            limit = raw_limit if raw_limit > 0 else None
            retranslate = bool(body.get("retranslate", False))
            save_run_prefs(mtl_workers=workers, mtl_limit=raw_limit)

            def run_mtl(emit: Any, pause_ev: threading.Event, cancel_ev: threading.Event) -> dict[str, Any]:
                translator = GooglePublicTranslator()
                with ProjectDB(proj_root / "project.db") as mdb:
                    return translator.translate_project(
                        mdb,
                        pid,
                        workers=workers,
                        limit=limit,
                        retranslate=retranslate,
                        pause_event=pause_ev,
                        cancel_event=cancel_ev,
                        progress_cb=lambda done, total, s: emit(
                            done,
                            total,
                            f"MTL {done}/{total}: ok={s['translated']} flagged={s['flagged']} failed={s['failed']}",
                        ),
                    )

            return self.jobs.start(
                "mtl",
                "Stage 1: Google Translate",
                run_mtl,
                initial_log=f"Starting Stage 1 Google Translate ({src_lang} -> {tgt_lang})...",
            )

        # Stage 2 AI post-editor
        if method == "POST" and path == "/api/ai/dry-run":
            raw_dir = str(body.get("project_dir", "")).strip()
            _, db, project = _open_project_db(raw_dir)
            try:
                profile = get_active_profile(body.get("profile_id") or None)
                client = LlmClient(
                    LlmConfig(
                        provider=profile["provider"],
                        model=profile["model"],
                        base_url=profile["base_url"],
                        api_key=profile["api_key"],
                    )
                )
                return AiPostEditor(client).process_project(
                    db,
                    project["id"],
                    context_file=str(body.get("context_file", "")).strip() or None,
                    batch_size=max(1, min(100, int(body.get("batch_size", 25) or 25))),
                    include_flagged=bool(body.get("include_flagged", False)),
                    retranslate=bool(body.get("retranslate", False)),
                    dry_run=True,
                )
            finally:
                db.close()

        if method == "POST" and path == "/api/ai/run":
            raw_dir = str(body.get("project_dir", "")).strip()
            proj_root, db, project = _open_project_db(raw_dir)
            pid = project["id"]
            db.close()

            profile = get_active_profile(body.get("profile_id") or None)
            client = LlmClient(
                LlmConfig(
                    provider=profile["provider"],
                    model=profile["model"],
                    base_url=profile["base_url"],
                    api_key=profile["api_key"],
                )
            )
            context_file = str(body.get("context_file", "")).strip() or None
            batch_size = max(1, min(100, int(body.get("batch_size", 25) or 25)))
            include_flagged = bool(body.get("include_flagged", False))
            retranslate_ai = bool(body.get("retranslate", False))
            workers = max(1, min(8, int(body.get("workers", 1) or 1)))
            request_delay = round(max(0.0, min(60.0, float(body.get("request_delay", 0.0) or 0.0))), 2)
            save_run_prefs(
                batch_size=batch_size,
                include_flagged=include_flagged,
                ai_workers=workers,
                ai_delay_sec=request_delay,
            )

            def run_ai(emit: Any, pause_ev: threading.Event, cancel_ev: threading.Event) -> dict[str, Any]:
                editor = AiPostEditor(client)
                with ProjectDB(proj_root / "project.db") as adb:
                    return editor.process_project(
                        adb,
                        pid,
                        context_file=context_file,
                        batch_size=batch_size,
                        include_flagged=include_flagged,
                        retranslate=retranslate_ai,
                        workers=workers,
                        request_delay=request_delay,
                        create_snapshot=True,
                        pause_event=pause_ev,
                        cancel_event=cancel_ev,
                        progress_cb=lambda done, total, s: emit(
                            done,
                            total,
                            (
                                f"AI chunk {done}/{total}: updated={s['updated']} "
                                f"flagged={s['flagged']} failed={s['failed']}"
                                + (f" | {s['last_error']}" if s.get("last_error") else "")
                            ),
                        ),
                    )

            return self.jobs.start(
                "ai_edit",
                "Stage 2: AI post-edit",
                run_ai,
                initial_log=(
                    f"Starting Stage 2 ({profile['name']}, lines/req={batch_size}, "
                    f"parallel={workers}, delay={request_delay:g}s)..."
                ),
            )

        # Revisions & MCP config
        if method == "POST" and path == "/api/revisions/restore":
            raw_dir = str(body.get("project_dir", "")).strip()
            rev_id = int(body["revision_id"])
            _, db, project = _open_project_db(raw_dir)
            try:
                count = db.restore_revision(project["id"], rev_id)
                return {"revision_id": rev_id, "restored_units": count}
            finally:
                db.close()

        if method == "GET" and path == "/api/mcp-config":
            raw_dir = self._qstr(query, "project_dir").strip()
            return build_mcp_client_config(raw_dir or None)

        if method == "POST" and path == "/api/mcp-skill/install":
            return install_mcp_skill()

        if method == "GET" and path == "/api/mcp/harnesses":
            return {"harnesses": list_harnesses()}

        if method == "POST" and path == "/api/mcp/install":
            raw_harnesses = body.get("harnesses")
            if not isinstance(raw_harnesses, list) or not raw_harnesses:
                raise _ApiError(400, "Select at least one AI harness.")
            install_mcp = bool(body.get("install_mcp", False))
            install_skill = bool(body.get("install_skill", False))
            if not install_mcp and not install_skill:
                raise _ApiError(400, "Select at least one component to install (MCP server or Agent skill).")
            results = install_for_harnesses(
                [str(h) for h in raw_harnesses],
                install_mcp=install_mcp,
                install_skill=install_skill,
            )
            return {
                "results": results,
                "harnesses": list_harnesses(),
            }

        # Deploy
        if method == "POST" and path in ("/api/deploy/stage", "/api/deploy/apply", "/api/deploy/export-zip"):
            raw_dir = str(body.get("project_dir", "")).strip()
            proj_root, db, project = _open_project_db(raw_dir)
            try:
                adapter = get_adapter(project["engine_type"])
                if adapter is None:
                    raise _ApiError(400, f"No adapter for {project['engine_type']}.")
                staging_dir = proj_root / "staging"
                backup_dir = proj_root / "backup"
                if staging_dir.exists():
                    shutil.rmtree(staging_dir)
                translations = db.get_effective_map(project["id"])
                bridge = self._active_bridge_for(proj_root)
                bridge_url = bridge.url if bridge is not None else ""
                stage_stats = adapter.stage_patch(
                    project["game_path"],
                    translations,
                    staging_dir,
                    source_lang=project["source_lang"],
                    target_lang=project["target_lang"],
                    backup_dir=backup_dir if backup_dir.is_dir() else None,
                    enable_word_wrap=bool(body.get("enable_word_wrap", True)),
                    force_default_menu=bool(body.get("force_default_menu", False)),
                    online_fallback=bool(body.get("online_fallback", True)),
                    bridge_url=bridge_url,
                    compile_fallback=bool(body.get("compile_fallback", False)),
                    dump_asset_bundles=bool(body.get("dump_asset_bundles", False)),
                )
                ov_stats = stage_overrides(proj_root / "overrides", staging_dir)
                stage_stats["overrides_applied"] = ov_stats["overrides_applied"]
                stage_stats["override_files"] = ov_stats["override_files"]
                if "files_written" in stage_stats and ov_stats["overrides_applied"]:
                    stage_stats["files_written"] = int(stage_stats["files_written"]) + ov_stats["overrides_applied"]
                if path == "/api/deploy/stage":
                    return {"stage": stage_stats, "staging_dir": str(staging_dir)}
                if path == "/api/deploy/apply":
                    bak_stats = BackupManager.install_from_staging(
                        project["game_path"],
                        staging_dir,
                        backup_dir,
                    )
                    db.record_backup(
                        project["id"],
                        bak_stats["backup_dir"],
                        bak_stats["manifest_path"],
                        bak_stats["total_backed_up"],
                        bak_stats["total_added"],
                    )
                    return {"stage": stage_stats, "staging_dir": str(staging_dir), "install": bak_stats}

                out_raw = str(body.get("out_path", "")).strip()
                out_path = (
                    Path(out_raw).resolve()
                    if out_raw
                    else (proj_root / "dist" / f"{_slugify(project['name'])}-patch.zip")
                )
                readme = adapter.generate_readme(project["name"], stage_stats)
                zip_path = package_zip(staging_dir, out_path, readme_text=readme)
                return {
                    "zip_path": str(zip_path),
                    "size_bytes": zip_path.stat().st_size,
                    "stage": stage_stats,
                }
            finally:
                db.close()

        if method == "POST" and path == "/api/deploy/restore":
            raw_dir = str(body.get("project_dir", "")).strip()
            proj_root, db, project = _open_project_db(raw_dir)
            try:
                return BackupManager.restore_backup(project["game_path"], proj_root / "backup")
            finally:
                db.close()

        if method == "POST" and path == "/api/deploy/sync-runtime":
            raw_dir = str(body.get("project_dir", "")).strip()
            _, db, project = _open_project_db(raw_dir)
            try:
                engine = project["engine_type"]
                if engine not in ("unity_mono", "unity_il2cpp"):
                    raise _ApiError(400, "Runtime import is only available for Unity (Mono / IL2CPP) projects.")
                adapter = get_adapter(engine)
                if adapter is None or not hasattr(adapter, "sync_runtime_captures"):
                    raise _ApiError(400, f"No runtime sync handler for '{engine}'.")
                return adapter.sync_runtime_captures(
                    project["game_path"],
                    db,
                    project["id"],
                )
            finally:
                db.close()

        if method == "POST" and path == "/api/deploy/bridge/toggle":
            raw_dir = str(body.get("project_dir", "")).strip()
            proj_root = Path(raw_dir).resolve()
            with self._bridge_lock:
                if self._bridge is not None and self._bridge.is_running:
                    self._bridge.stop()
                    self._bridge = None
                    self._bridge_project_dir = ""
                    return {"running": False, "url": ""}
                bridge = RuntimeBridgeServer(proj_root, host="127.0.0.1", port=17654)
                url = bridge.start_background()
                self._bridge = bridge
                self._bridge_project_dir = str(proj_root)
                return {"running": True, "url": url}

        # UI Assets & AI Image Editor
        if method == "GET" and path == "/api/assets/images":
            raw_dir = self._qstr(query, "project_dir").strip()
            subdir = self._qstr(query, "subdir").strip()
            search = self._qstr(query, "search").strip()
            filter_mode = self._qstr(query, "filter", "all").strip() or "all"
            limit = max(1, min(500, int(self._qstr(query, "limit", "60") or 60)))
            offset = max(0, int(self._qstr(query, "offset", "0") or 0))
            proj_root, db, project = _open_project_db(raw_dir)
            try:
                game_path = project["game_path"]
                engine_type = project["engine_type"]
            finally:
                db.close()
            return list_ui_images_enriched(
                proj_root,
                game_path,
                engine_type,
                subdir=subdir,
                search=search,
                filter_mode=filter_mode,
                limit=limit,
                offset=offset,
            )

        if method == "POST" and path == "/api/assets/extract":
            raw_dir = str(body.get("project_dir", "")).strip()
            proj_root, db, project = _open_project_db(raw_dir)
            try:
                game_path = project["game_path"]
                engine_type = project["engine_type"]
            finally:
                db.close()
            req_paths = body.get("relative_paths")
            from_override = bool(body.get("from_override", False))
            if isinstance(req_paths, list) and req_paths:
                targets = [str(p) for p in req_paths[:200] if str(p).strip()]
            else:
                listing = list_ui_images_enriched(
                    proj_root,
                    game_path,
                    engine_type,
                    subdir=str(body.get("subdir", "")).strip(),
                    search=str(body.get("search", "")).strip(),
                    filter_mode=str(body.get("filter", "all")).strip() or "all",
                    limit=200,
                    offset=0,
                )
                targets = [str(x["relative_path"]) for x in listing["items"]]
            files: list[dict[str, Any]] = []
            for rel in targets:
                info = prepare_ui_image(
                    proj_root,
                    game_path,
                    engine_type,
                    rel,
                    from_override=from_override,
                )
                files.append(info)
            return {
                "extracted_count": len(files),
                "inspect_dir": str(proj_root / "ui_inspect"),
                "files": files,
            }

        if method == "POST" and path == "/api/assets/open-folder":
            raw_dir = str(body.get("project_dir", "")).strip()
            kind = str(body.get("kind", "inspect")).strip().lower()
            if kind not in ("inspect", "overrides"):
                raise _ApiError(400, "Folder kind must be 'inspect' or 'overrides'.")
            proj_root, db, _project = _open_project_db(raw_dir)
            db.close()
            target = proj_root / ("ui_inspect" if kind == "inspect" else "overrides")
            _open_folder_os(target)
            return {"opened": str(target)}

        if method == "POST" and path == "/api/assets/replace":
            raw_dir = str(body.get("project_dir", "")).strip()
            rel_path = str(body.get("relative_path", "")).strip()
            source_file = str(body.get("source_file", "")).strip()
            if not rel_path or not source_file:
                raise _ApiError(400, "relative_path and source_file are required.")
            proj_root, db, project = _open_project_db(raw_dir)
            try:
                game_path = project["game_path"]
                engine_type = project["engine_type"]
            finally:
                db.close()
            info = save_image_override(proj_root, game_path, engine_type, rel_path, source_file)
            discard_draft_image(proj_root, rel_path)
            set_ui_images_review(proj_root, [rel_path], "done")
            return {**info, "overrides_count": len(list_overrides(proj_root))}

        if method == "DELETE" and path == "/api/assets/override":
            raw_dir = str(body.get("project_dir", "")).strip()
            rel_path = str(body.get("relative_path", "")).strip()
            if not rel_path:
                raise _ApiError(400, "relative_path is required.")
            proj_root, db, _project = _open_project_db(raw_dir)
            db.close()
            deleted = remove_override(proj_root, rel_path)
            return {"deleted": deleted, "overrides_count": len(list_overrides(proj_root))}

        if method == "POST" and path == "/api/assets/scan-text":
            raw_dir = str(body.get("project_dir", "")).strip()
            proj_root, db, project = _open_project_db(raw_dir)
            try:
                game_path = project["game_path"]
                engine_type = project["engine_type"]
                source_lang = project["source_lang"]
            finally:
                db.close()
            profile = get_active_profile(body.get("profile_id") or None)
            model_override = str(body.get("model_override", "")).strip()
            subdir = str(body.get("subdir", "")).strip()
            raw_paths = body.get("relative_paths")
            relative_paths = (
                [str(p) for p in raw_paths if str(p).strip()]
                if isinstance(raw_paths, list) and raw_paths
                else None
            )
            rescan = bool(body.get("rescan", False))
            workers = max(1, min(8, int(body.get("workers", 2) or 2)))
            request_delay = max(0.0, min(60.0, float(body.get("request_delay", 0.0) or 0.0)))
            client = LlmClient(
                LlmConfig(
                    provider=profile["provider"],
                    model=model_override or profile["model"],
                    base_url=profile["base_url"],
                    api_key=profile["api_key"],
                    timeout=90,
                )
            )

            def run_scan(emit: Any, pause_ev: threading.Event, cancel_ev: threading.Event) -> dict[str, Any]:
                return scan_ui_images_with_vision(
                    proj_root,
                    game_path,
                    engine_type,
                    source_lang,
                    client,
                    subdir=subdir,
                    relative_paths=relative_paths,
                    rescan=rescan,
                    workers=workers,
                    request_delay=request_delay,
                    pause_event=pause_ev,
                    cancel_event=cancel_ev,
                    progress_cb=lambda done, total, msg: emit(done, total, msg),
                )

            used_model = model_override or profile["model"] or profile["name"]
            scope_note = f"{len(relative_paths)} selected" if relative_paths else "UI image scan"
            return self.jobs.start(
                "assets_scan",
                f"{scope_note} ({used_model})",
                run_scan,
                initial_log=(
                    f"Scanning UI images with {profile['name']} "
                    f"(parallel={workers}, delay={request_delay:g}s)..."
                ),
            )

        if method == "POST" and path == "/api/assets/review":
            raw_dir = str(body.get("project_dir", "")).strip()
            rel_paths = body.get("relative_paths")
            review_status = str(body.get("review_status", "")).strip().lower()
            if not isinstance(rel_paths, list) or not rel_paths:
                raise _ApiError(400, "relative_paths list is required.")
            proj_root, db, project = _open_project_db(raw_dir)
            try:
                game_path = project["game_path"]
                engine_type = project["engine_type"]
            finally:
                db.close()
            res = set_ui_images_review(proj_root, [str(p) for p in rel_paths], review_status)
            listing = list_ui_images_enriched(proj_root, game_path, engine_type, limit=1, offset=0)
            return {**res, "counts": listing["counts"]}

        if method == "GET" and path == "/api/assets/regions":
            raw_dir = self._qstr(query, "project_dir").strip()
            rel_path = self._qstr(query, "path").strip()
            if not rel_path:
                raise _ApiError(400, "path query parameter is required.")
            proj_root, db, _project = _open_project_db(raw_dir)
            db.close()
            return {
                "relative_path": rel_path,
                "regions": load_overlay_regions(proj_root, rel_path),
                "layer_state": load_layer_state(proj_root, rel_path),
            }

        if method == "POST" and path == "/api/assets/ai-edit-batch":
            raw_dir = str(body.get("project_dir", "")).strip()
            rel_paths = body.get("relative_paths")
            mode = str(body.get("mode", "native")).strip().lower()
            if not isinstance(rel_paths, list) or not rel_paths:
                raise _ApiError(400, "Select at least one image first.")
            if mode not in ("native", "overlay"):
                raise _ApiError(400, "mode must be 'native' or 'overlay'.")
            proj_root, db, project = _open_project_db(raw_dir)
            try:
                game_path = project["game_path"]
                engine_type = project["engine_type"]
                source_lang = project["source_lang"]
                target_lang = project["target_lang"]
            finally:
                db.close()
            profile = get_active_profile(body.get("profile_id") or None)
            model_override = str(body.get("model_override", "")).strip()
            instruction = str(body.get("instruction", "")).strip()
            workers = max(1, min(8, int(body.get("workers", 1) or 1)))
            request_delay = max(0.0, min(60.0, float(body.get("request_delay", 0.0) or 0.0)))
            clean_paths = [str(p).strip() for p in rel_paths if str(p).strip()]
            client = LlmClient(
                LlmConfig(
                    provider=profile["provider"],
                    model=model_override or profile["model"],
                    base_url=profile["base_url"],
                    api_key=profile["api_key"],
                    timeout=180 if mode == "native" else 90,
                )
            )

            def run_batch(emit: Any, pause_ev: threading.Event, cancel_ev: threading.Event) -> dict[str, Any]:
                return batch_ai_edit_ui_images(
                    proj_root,
                    game_path,
                    engine_type,
                    clean_paths,
                    source_lang,
                    target_lang,
                    client,
                    mode=mode,
                    instruction=instruction,
                    workers=workers,
                    request_delay=request_delay,
                    pause_event=pause_ev,
                    cancel_event=cancel_ev,
                    progress_cb=lambda done, total, msg: emit(done, total, msg),
                )

            used_model = model_override or profile["model"] or profile["name"]
            return self.jobs.start(
                "assets_edit",
                f"AI image edit: {len(clean_paths)} ({used_model})",
                run_batch,
                initial_log=(
                    f"Editing {len(clean_paths)} selected image(s) with {used_model} "
                    f"({mode}, parallel={workers}, delay={request_delay:g}s)..."
                ),
            )

        if method == "POST" and path == "/api/assets/ai-edit":
            raw_dir = str(body.get("project_dir", "")).strip()
            rel_path = str(body.get("relative_path", "")).strip()
            mode = str(body.get("mode", "native")).strip().lower()
            if not rel_path:
                raise _ApiError(400, "relative_path is required.")
            if mode not in ("native", "overlay"):
                raise _ApiError(400, "mode must be 'native' or 'overlay'.")
            proj_root, db, project = _open_project_db(raw_dir)
            try:
                game_path = project["game_path"]
                engine_type = project["engine_type"]
                source_lang = project["source_lang"]
                target_lang = project["target_lang"]
            finally:
                db.close()
            profile = get_active_profile(body.get("profile_id") or None)
            model_override = str(body.get("model_override", "")).strip()
            instruction = str(body.get("instruction", "")).strip()
            use_override = bool(body.get("use_override", False))
            client = LlmClient(
                LlmConfig(
                    provider=profile["provider"],
                    model=model_override or profile["model"],
                    base_url=profile["base_url"],
                    api_key=profile["api_key"],
                    timeout=180 if mode == "native" else 90,
                )
            )
            if mode == "native":
                return edit_image_native_ai(
                    proj_root,
                    game_path,
                    engine_type,
                    rel_path,
                    source_lang,
                    target_lang,
                    client,
                    instruction=instruction,
                    use_override=use_override,
                )
            return edit_image_vision_overlay(
                proj_root,
                game_path,
                engine_type,
                rel_path,
                source_lang,
                target_lang,
                client,
                instruction=instruction,
                use_override=use_override,
            )

        if method == "POST" and path == "/api/assets/render-overlay":
            raw_dir = str(body.get("project_dir", "")).strip()
            rel_path = str(body.get("relative_path", "")).strip()
            regions = body.get("regions")
            use_override = bool(body.get("use_override", False))
            if not rel_path or not isinstance(regions, list):
                raise _ApiError(400, "relative_path and regions list are required.")
            proj_root, db, project = _open_project_db(raw_dir)
            try:
                game_path = project["game_path"]
                engine_type = project["engine_type"]
            finally:
                db.close()
            orig_bytes, _mime = load_decrypted_image_bytes(
                proj_root,
                game_path,
                engine_type,
                rel_path,
                source="override" if use_override else "original",
            )
            saved_regions = save_overlay_regions(proj_root, rel_path, regions)
            raw_layer = body.get("layer_state")
            if isinstance(raw_layer, dict):
                active_layer = save_layer_state(proj_root, rel_path, raw_layer)
            else:
                active_layer = load_layer_state(proj_root, rel_path)
            show_text = bool(body.get("show_text", True))
            draft_png = render_text_overlay(
                orig_bytes,
                saved_regions,
                hide_base=active_layer["hide_base"],
                show_text=show_text,
                erase_strokes=active_layer["erase_strokes"],
                canvas_scale=active_layer["canvas_scale"],
                pad_x=active_layer["pad_x"],
                pad_y=active_layer["pad_y"],
            )
            draft_path = save_draft_image(proj_root, rel_path, draft_png)
            clear_queued_on_draft(proj_root, rel_path)
            return {
                "relative_path": rel_path,
                "draft_path": str(draft_path),
                "regions": saved_regions,
                "layer_state": active_layer,
            }

        if method == "POST" and path == "/api/assets/accept-draft":
            raw_dir = str(body.get("project_dir", "")).strip()
            rel_path = str(body.get("relative_path", "")).strip()
            if not rel_path:
                raise _ApiError(400, "relative_path is required.")
            proj_root, db, project = _open_project_db(raw_dir)
            try:
                game_path = project["game_path"]
                engine_type = project["engine_type"]
            finally:
                db.close()
            info = accept_draft_image(proj_root, game_path, engine_type, rel_path)
            set_ui_images_review(proj_root, [rel_path], "done")
            return {**info, "overrides_count": len(list_overrides(proj_root))}

        if method == "POST" and path == "/api/assets/accept-drafts-batch":
            raw_dir = str(body.get("project_dir", "")).strip()
            rel_paths = body.get("relative_paths")
            if not isinstance(rel_paths, list) or not rel_paths:
                raise _ApiError(400, "Select at least one image first.")
            proj_root, db, project = _open_project_db(raw_dir)
            try:
                game_path = project["game_path"]
                engine_type = project["engine_type"]
            finally:
                db.close()
            applied: list[str] = []
            skipped = 0
            errors: list[str] = []
            for rel_path in dict.fromkeys(str(p).strip() for p in rel_paths if str(p).strip()):
                if not has_draft_image(proj_root, rel_path):
                    skipped += 1
                    continue
                try:
                    accept_draft_image(proj_root, game_path, engine_type, rel_path)
                    applied.append(rel_path)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{rel_path}: {exc}")
            if applied:
                set_ui_images_review(proj_root, applied, "done")
            return {
                "applied": len(applied),
                "skipped": skipped,
                "errors": errors,
                "overrides_count": len(list_overrides(proj_root)),
            }

        if method == "DELETE" and path == "/api/assets/draft":
            raw_dir = str(body.get("project_dir", "")).strip()
            rel_path = str(body.get("relative_path", "")).strip()
            if not rel_path:
                raise _ApiError(400, "relative_path is required.")
            clear_regions_flag = bool(body.get("clear_regions", True))
            proj_root, db, _project = _open_project_db(raw_dir)
            db.close()
            discarded = discard_draft_image(proj_root, rel_path)
            if clear_regions_flag:
                clear_overlay_regions(proj_root, rel_path)
                clear_layer_state(proj_root, rel_path)
            return {"discarded": discarded}

        raise _ApiError(404, f"Unknown API route: {method} {path}")
