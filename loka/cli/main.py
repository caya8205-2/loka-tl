"""Command-line interface for loka-tl."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from loka import __version__
from loka.adapters.detector import detect_game, get_adapter
from loka.adapters.unity_mono import UnityMonoAdapter
from loka.ai.glossary_extractor import extract_glossary_offline, extract_glossary_with_llm
from loka.ai.post_editor import AiPostEditor
from loka.ai.providers import PROVIDER_PRESETS, LlmClient, LlmConfig
from loka.bridge.server import RuntimeBridgeServer
from loka.core.backup import BackupManager
from loka.core.db import ProjectDB
from loka.core.overrides import stage_overrides
from loka.core.packager import package_zip
from loka.mcp_server.server import LokaMcpServer, build_mcp_client_config
from loka.translators.google_public import GooglePublicTranslator, build_batches

_SLUG_RE = re.compile(r"[^a-zA-Z0-9]+")


def _slugify(name: str) -> str:
    slug = _SLUG_RE.sub("-", name).strip("-").lower()
    if slug:
        return slug[:48]
    digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:10]
    return f"game-{digest}"


def _open_project(project_dir: str | Path) -> tuple[Path, ProjectDB, dict[str, Any]]:
    proj_root = Path(project_dir).resolve()
    db_path = proj_root / "project.db"
    if not db_path.is_file():
        raise FileNotFoundError(f"Project database not found: {db_path}")
    db = ProjectDB(db_path)
    db.init_schema()
    project = db.get_project()
    return proj_root, db, project


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _cmd_detect(args: argparse.Namespace) -> int:
    result = detect_game(args.game_dir)
    _print_json(
        {
            "engine_id": result.engine_id,
            "display_name": result.display_name,
            "game_dir": result.game_dir,
            "supported": result.supported,
            "mode": result.mode,
            "details": result.details,
        }
    )
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    detection = detect_game(args.game_dir)
    if not detection.supported:
        print(
            f"Engine '{detection.display_name}' ({detection.engine_id}) is not supported in M1 yet.",
            file=sys.stderr,
        )
        return 2

    adapter = get_adapter(detection.engine_id)
    if adapter is None:
        print(f"No adapter registered for engine '{detection.engine_id}'.", file=sys.stderr)
        return 2

    name = args.name or Path(detection.game_dir).name
    workspace_root = Path(args.workspace).resolve() if args.workspace else (Path.cwd() / "workspace")
    folder_slug = _slugify(args.name) if args.name else f"{_slugify(name)}-{_slugify(args.target_lang)}"
    project_dir = workspace_root / folder_slug
    project_dir.mkdir(parents=True, exist_ok=True)
    db_path = project_dir / "project.db"

    with ProjectDB(db_path) as db:
        project_id = db.create_or_update_project(
            name=name,
            game_path=detection.game_dir,
            engine_type=detection.engine_id,
            source_lang=args.source_lang,
            target_lang=args.target_lang,
            mode=detection.mode,
        )
        occurrences = adapter.extract(detection.game_dir, source_lang=args.source_lang)
        extract_stats = db.upsert_extracted(project_id, occurrences, engine_type=detection.engine_id)

    _print_json(
        {
            "project_dir": str(project_dir),
            "db_path": str(db_path),
            "engine_type": detection.engine_id,
            "source_lang": args.source_lang,
            "target_lang": args.target_lang,
            "extract": extract_stats,
        }
    )
    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    _, db, project = _open_project(args.project_dir)
    try:
        adapter = get_adapter(project["engine_type"])
        if adapter is None:
            print(f"No adapter registered for '{project['engine_type']}'.", file=sys.stderr)
            return 2
        occurrences = adapter.extract(project["game_path"], source_lang=project["source_lang"])
        stats = db.upsert_extracted(project["id"], occurrences, engine_type=project["engine_type"])
        _print_json(stats)
        return 0
    finally:
        db.close()


def _cmd_mtl(args: argparse.Namespace) -> int:
    _, db, project = _open_project(args.project_dir)
    try:
        if args.dry_run:
            pending = db.get_units_for_mtl(project["id"], retranslate=args.retranslate, limit=args.limit)
            batches = build_batches([u.masked_source for u in pending])
            _print_json(
                {
                    "dry_run": True,
                    "retranslate": args.retranslate,
                    "pending_units": len(pending),
                    "total_chars": sum(len(u.masked_source) for u in pending),
                    "estimated_batches": len(batches),
                }
            )
            return 0

        translator = GooglePublicTranslator()

        def on_progress(done: int, total: int, summary: dict[str, int]) -> None:
            if done == total or done % 100 == 0:
                print(
                    f"[mtl] {done}/{total} (ok={summary['translated']} flagged={summary['flagged']} failed={summary['failed']})",
                    flush=True,
                )

        summary = translator.translate_project(
            db,
            project["id"],
            workers=args.workers,
            limit=args.limit,
            retranslate=args.retranslate,
            progress_cb=on_progress,
        )
        _print_json(summary)
        return 0
    finally:
        db.close()


def _cmd_stats(args: argparse.Namespace) -> int:
    _, db, project = _open_project(args.project_dir)
    try:
        stats = db.get_stats(project["id"])
        stats["project"] = {
            "name": project["name"],
            "engine_type": project["engine_type"],
            "game_path": project["game_path"],
            "source_lang": project["source_lang"],
            "target_lang": project["target_lang"],
        }
        _print_json(stats)
        return 0
    finally:
        db.close()


def _cmd_apply(args: argparse.Namespace) -> int:
    proj_root, db, project = _open_project(args.project_dir)
    try:
        adapter = get_adapter(project["engine_type"])
        if adapter is None:
            print(f"No adapter registered for '{project['engine_type']}'.", file=sys.stderr)
            return 2

        staging_dir = proj_root / "staging"
        backup_dir = proj_root / "backup"
        if staging_dir.exists():
            shutil.rmtree(staging_dir)

        translations = db.get_effective_map(project["id"])
        stage_stats = adapter.stage_patch(
            project["game_path"],
            translations,
            staging_dir,
            source_lang=project["source_lang"],
            target_lang=project["target_lang"],
            backup_dir=backup_dir if backup_dir.is_dir() else None,
            enable_word_wrap=not args.no_word_wrap,
            force_default_menu=args.force_default_menu,
            online_fallback=not args.no_online_fallback,
            bridge_url=args.bridge_url,
            compile_fallback=args.compile_fallback,
            dump_asset_bundles=args.dump_bundles,
        )
        ov_stats = stage_overrides(proj_root / "overrides", staging_dir)
        stage_stats["overrides_applied"] = ov_stats["overrides_applied"]
        stage_stats["override_files"] = ov_stats["override_files"]
        if "files_written" in stage_stats and ov_stats["overrides_applied"]:
            stage_stats["files_written"] = int(stage_stats["files_written"]) + ov_stats["overrides_applied"]
        result: dict[str, Any] = {"stage": stage_stats, "staging_dir": str(staging_dir)}

        if not args.stage_only:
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
            result["install"] = bak_stats

        _print_json(result)
        return 0
    finally:
        db.close()


def _cmd_restore(args: argparse.Namespace) -> int:
    proj_root, _, project = _open_project(args.project_dir)
    backup_dir = proj_root / "backup"
    res = BackupManager.restore_backup(project["game_path"], backup_dir)
    _print_json(res)
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    proj_root, db, project = _open_project(args.project_dir)
    try:
        adapter = get_adapter(project["engine_type"])
        if adapter is None:
            print(f"No adapter registered for '{project['engine_type']}'.", file=sys.stderr)
            return 2

        staging_dir = proj_root / "staging"
        backup_dir = proj_root / "backup"
        if staging_dir.exists():
            shutil.rmtree(staging_dir)

        translations = db.get_effective_map(project["id"])
        stage_stats = adapter.stage_patch(
            project["game_path"],
            translations,
            staging_dir,
            source_lang=project["source_lang"],
            target_lang=project["target_lang"],
            backup_dir=backup_dir if backup_dir.is_dir() else None,
            enable_word_wrap=not args.no_word_wrap,
            force_default_menu=args.force_default_menu,
            online_fallback=not args.no_online_fallback,
            bridge_url=args.bridge_url,
            compile_fallback=args.compile_fallback,
            dump_asset_bundles=args.dump_bundles,
        )
        ov_stats = stage_overrides(proj_root / "overrides", staging_dir)
        stage_stats["overrides_applied"] = ov_stats["overrides_applied"]
        stage_stats["override_files"] = ov_stats["override_files"]
        if "files_written" in stage_stats and ov_stats["overrides_applied"]:
            stage_stats["files_written"] = int(stage_stats["files_written"]) + ov_stats["overrides_applied"]
        readme = adapter.generate_readme(project["name"], stage_stats)
        out_zip = (
            Path(args.out).resolve()
            if args.out
            else (proj_root / "dist" / f"{_slugify(project['name'])}-patch.zip")
        )
        zip_path = package_zip(staging_dir, out_zip, readme_text=readme)
        _print_json(
            {
                "zip_path": str(zip_path),
                "size_bytes": zip_path.stat().st_size,
                "stage": stage_stats,
            }
        )
        return 0
    finally:
        db.close()


def _cmd_glossary(args: argparse.Namespace) -> int:
    _, db, project = _open_project(args.project_dir)
    try:
        if args.glossary_action == "list":
            entries = db.list_glossary(project["id"])
            _print_json(
                [
                    {
                        "id": e.id,
                        "source_term": e.source_term,
                        "target_term": e.target_term,
                        "category": e.category,
                        "pronoun": e.pronoun,
                        "notes": e.notes,
                    }
                    for e in entries
                ]
            )
            return 0
        if args.glossary_action == "add":
            gid = db.upsert_glossary(
                project["id"],
                args.source,
                args.target,
                category=args.category,
                pronoun=args.pronoun,
                notes=args.notes,
            )
            _print_json({"id": gid, "source_term": args.source, "target_term": args.target})
            return 0
        if args.glossary_action == "remove":
            deleted = db.delete_glossary(project["id"], args.source)
            _print_json({"source_term": args.source, "deleted": deleted})
            return 0
        if args.glossary_action == "auto-detect":
            if args.offline:
                res = extract_glossary_offline(db, project["id"])
                _print_json(res)
                return 0
            client = LlmClient(
                LlmConfig(
                    provider=args.provider,
                    model=args.model,
                    api_key=args.api_key,
                    base_url=args.base_url,
                )
            )
            res = extract_glossary_with_llm(
                db,
                project["id"],
                client,
                sample_limit=args.sample_limit,
                progress_cb=lambda done, total, msg: print(f"[glossary] {msg}", flush=True),
            )
            _print_json(res)
            return 0
        return 1
    finally:
        db.close()


def _cmd_revision(args: argparse.Namespace) -> int:
    _, db, project = _open_project(args.project_dir)
    try:
        if args.revision_action == "list":
            _print_json(db.list_revisions(project["id"]))
            return 0
        if args.revision_action == "create":
            rev_id = db.create_revision(project["id"], args.label)
            _print_json({"revision_id": rev_id, "label": args.label})
            return 0
        if args.revision_action == "restore":
            count = db.restore_revision(project["id"], args.revision_id)
            _print_json({"revision_id": args.revision_id, "restored_units": count})
            return 0
        return 1
    finally:
        db.close()


def _cmd_ai_edit(args: argparse.Namespace) -> int:
    _, db, project = _open_project(args.project_dir)
    try:
        config = LlmConfig(
            provider=args.provider,
            model=args.model,
            api_key=args.api_key,
            base_url=args.base_url,
        )
        client = LlmClient(config)
        editor = AiPostEditor(client)

        def on_progress(done: int, total: int, summary: dict[str, Any]) -> None:
            print(
                f"[ai-edit] chunk {done}/{total} "
                f"(updated={summary['updated']} flagged={summary['flagged']} failed={summary['failed']})",
                flush=True,
            )

        summary = editor.process_project(
            db,
            project["id"],
            context_file=args.file or None,
            batch_size=args.batch_size,
            context_window=args.context_window,
            limit=args.limit,
            include_flagged=args.include_flagged,
            retranslate=args.retranslate,
            workers=args.workers,
            request_delay=args.delay,
            create_snapshot=not args.no_snapshot,
            dry_run=args.dry_run,
            progress_cb=on_progress if not args.dry_run else None,
        )
        _print_json(summary)
        return 0
    finally:
        db.close()


def _cmd_mcp(args: argparse.Namespace) -> int:
    server = LokaMcpServer(args.project_dir or None)
    try:
        server.serve_stdio()
        return 0
    finally:
        server.close()


def _cmd_mcp_config(args: argparse.Namespace) -> int:
    _print_json(build_mcp_client_config(args.project_dir or None))
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    from loka.server.api import LokaApiServer

    server = LokaApiServer(
        host=args.host,
        port=args.port,
        require_token=not args.no_token,
        web_dist=args.web_dist or None,
        initial_project=args.project_dir or "",
    )
    url = server.start_background()
    if args.ready_json:
        print(json.dumps({"url": url, "port": server.port, "token": server.token}), flush=True)
    else:
        print(f"loka-tl API server listening on {url} (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0


def _find_tauri_binary() -> Path | None:
    repo_root = Path(__file__).resolve().parent.parent.parent
    for rel in (
        Path("desktop/src-tauri/target/release/loka-desktop.exe"),
        Path("desktop/src-tauri/target/debug/loka-desktop.exe"),
        Path("desktop/src-tauri/target/release/loka-desktop"),
        Path("desktop/src-tauri/target/debug/loka-desktop"),
    ):
        cand = repo_root / rel
        if cand.is_file():
            return cand
    return None


def _cmd_ui(args: argparse.Namespace) -> int:
    if args.qt:
        try:
            from loka.ui.main_window import run_app
        except ImportError:
            print(
                "PySide6-Essentials is required for the legacy Qt UI. Install it with: pip install PySide6-Essentials",
                file=sys.stderr,
            )
            return 2
        return run_app(args.project_dir or None)

    if not args.browser:
        tauri_bin = _find_tauri_binary()
        if tauri_bin is not None:
            import os
            import subprocess

            env = os.environ.copy()
            env["LOKA_REPO_DIR"] = str(Path(__file__).resolve().parent.parent.parent)
            env["LOKA_PYTHON"] = sys.executable
            if args.project_dir:
                env["LOKA_INITIAL_PROJECT"] = str(Path(args.project_dir).resolve())
            proc = subprocess.run([str(tauri_bin)], env=env, check=False)
            return int(proc.returncode)

    import webbrowser

    from loka.server.api import LokaApiServer

    server = LokaApiServer(
        host="127.0.0.1",
        port=0,
        require_token=False,
        initial_project=args.project_dir or "",
    )
    url = server.start_background()
    print(f"loka-tl web workbench running at {url} (Ctrl+C to stop)", flush=True)
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0


def _cmd_sync(args: argparse.Namespace) -> int:
    _, db, project = _open_project(args.project_dir)
    try:
        engine = project["engine_type"]
        if engine not in ("unity_mono", "unity_il2cpp"):
            print("sync is only supported for Unity (Mono / IL2CPP) projects.", file=sys.stderr)
            return 2
        adapter = get_adapter(engine)
        if adapter is None or not hasattr(adapter, "sync_runtime_captures"):
            print(f"No runtime sync handler for '{engine}'.", file=sys.stderr)
            return 2
        stats = adapter.sync_runtime_captures(project["game_path"], db, project["id"])
        _print_json(stats)
        return 0
    finally:
        db.close()


def _cmd_bridge(args: argparse.Namespace) -> int:
    proj_root, db, _ = _open_project(args.project_dir)
    db.close()
    bridge = RuntimeBridgeServer(proj_root, host=args.host, port=args.port)
    print(f"Runtime bridge listening on {bridge.url} (Ctrl+C to stop)", flush=True)
    try:
        bridge.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        bridge.stop()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="loka",
        description="Hybrid game localization tool (detect, extract, MTL, patch, export).",
    )
    parser.add_argument("--version", action="version", version=f"loka-tl {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_det = sub.add_parser("detect", help="Detect game engine (read-only).")
    p_det.add_argument("game_dir")
    p_det.set_defaults(func=_cmd_detect)

    p_init = sub.add_parser("init", help="Create project workspace and extract game text.")
    p_init.add_argument("game_dir")
    p_init.add_argument("--name", default="")
    p_init.add_argument("--workspace", default="")
    p_init.add_argument("--source-lang", default="ja")
    p_init.add_argument("--target-lang", default="en")
    p_init.set_defaults(func=_cmd_init)

    p_ext = sub.add_parser("extract", help="Re-extract game text into existing project DB.")
    p_ext.add_argument("project_dir")
    p_ext.set_defaults(func=_cmd_extract)

    p_mtl = sub.add_parser("mtl", help="Run Stage 1 Google Translate batch pass.")
    p_mtl.add_argument("project_dir")
    p_mtl.add_argument("--workers", type=int, default=4)
    p_mtl.add_argument("--limit", type=int, default=None)
    p_mtl.add_argument(
        "--retranslate",
        action="store_true",
        help="Re-translate existing lines (creates a snapshot and keeps manual edits).",
    )
    p_mtl.add_argument("--dry-run", action="store_true")
    p_mtl.set_defaults(func=_cmd_mtl)

    p_stats = sub.add_parser("stats", help="Show project translation statistics.")
    p_stats.add_argument("project_dir")
    p_stats.set_defaults(func=_cmd_stats)

    p_apply = sub.add_parser("apply", help="Stage and install patch into the game folder.")
    p_apply.add_argument("project_dir")
    p_apply.add_argument("--no-word-wrap", action="store_true")
    p_apply.add_argument(
        "--force-default-menu",
        action="store_true",
        help="Restore standard RPG Maker MV/MZ title and main menu text command windows.",
    )
    p_apply.add_argument("--no-online-fallback", action="store_true")
    p_apply.add_argument("--bridge-url", default="")
    p_apply.add_argument("--compile-fallback", action="store_true")
    p_apply.add_argument(
        "--dump-bundles",
        action="store_true",
        help="Unity IL2CPP: capture decrypted AssetBundles into Translator/dumped_bundles on launch.",
    )
    p_apply.add_argument("--stage-only", action="store_true")
    p_apply.set_defaults(func=_cmd_apply)

    p_restore = sub.add_parser("restore", help="Restore game folder from baseline backup.")
    p_restore.add_argument("project_dir")
    p_restore.set_defaults(func=_cmd_restore)

    p_exp = sub.add_parser("export", help="Stage patch and package distributable ZIP.")
    p_exp.add_argument("project_dir")
    p_exp.add_argument("--out", default="")
    p_exp.add_argument("--no-word-wrap", action="store_true")
    p_exp.add_argument(
        "--force-default-menu",
        action="store_true",
        help="Restore standard RPG Maker MV/MZ title and main menu text command windows.",
    )
    p_exp.add_argument("--no-online-fallback", action="store_true")
    p_exp.add_argument("--bridge-url", default="")
    p_exp.add_argument("--compile-fallback", action="store_true")
    p_exp.add_argument(
        "--dump-bundles",
        action="store_true",
        help="Unity IL2CPP: capture decrypted AssetBundles into Translator/dumped_bundles on launch.",
    )
    p_exp.set_defaults(func=_cmd_export)

    p_gloss = sub.add_parser("glossary", help="Manage project glossary entries.")
    p_gloss.add_argument("project_dir")
    gsub = p_gloss.add_subparsers(dest="glossary_action", required=True)
    p_glist = gsub.add_parser("list", help="List glossary entries.")
    p_glist.set_defaults(func=_cmd_glossary)
    p_gadd = gsub.add_parser("add", help="Add or update a glossary entry.")
    p_gadd.add_argument("source")
    p_gadd.add_argument("target")
    p_gadd.add_argument("--category", default="term")
    p_gadd.add_argument("--pronoun", default="")
    p_gadd.add_argument("--notes", default="")
    p_gadd.set_defaults(func=_cmd_glossary)
    p_grm = gsub.add_parser("remove", help="Remove a glossary entry by source term.")
    p_grm.add_argument("source")
    p_grm.set_defaults(func=_cmd_glossary)
    p_gauto = gsub.add_parser("auto-detect", help="Auto-detect character names, pronouns, and terms.")
    p_gauto.add_argument("--offline", action="store_true")
    p_gauto.add_argument("--provider", default="openai_compat", choices=sorted(PROVIDER_PRESETS))
    p_gauto.add_argument("--model", default="")
    p_gauto.add_argument("--base-url", default="")
    p_gauto.add_argument("--api-key", default="")
    p_gauto.add_argument("--sample-limit", type=int, default=160)
    p_gauto.set_defaults(func=_cmd_glossary)

    p_rev = sub.add_parser("revision", help="Manage rollback snapshots.")
    p_rev.add_argument("project_dir")
    rsub = p_rev.add_subparsers(dest="revision_action", required=True)
    p_rlist = rsub.add_parser("list", help="List saved revisions.")
    p_rlist.set_defaults(func=_cmd_revision)
    p_rcreate = rsub.add_parser("create", help="Create a named snapshot.")
    p_rcreate.add_argument("label")
    p_rcreate.set_defaults(func=_cmd_revision)
    p_rrestore = rsub.add_parser("restore", help="Restore units from a snapshot ID.")
    p_rrestore.add_argument("revision_id", type=int)
    p_rrestore.set_defaults(func=_cmd_revision)

    p_ai = sub.add_parser("ai-edit", help="Run Stage 2 LLM post-editing with glossary and scene context.")
    p_ai.add_argument("project_dir")
    p_ai.add_argument("--provider", default="openai", choices=sorted(PROVIDER_PRESETS))
    p_ai.add_argument("--model", default="")
    p_ai.add_argument("--base-url", default="")
    p_ai.add_argument("--api-key", default="")
    p_ai.add_argument("--file", default="", help="Restrict to a single context file (e.g. Map001.json).")
    p_ai.add_argument("--batch-size", type=int, default=25)
    p_ai.add_argument("--workers", type=int, default=1, help="Parallel LLM requests (1-8).")
    p_ai.add_argument(
        "--delay",
        type=float,
        default=0.0,
        help="Minimum delay in seconds between LLM requests.",
    )
    p_ai.add_argument("--context-window", type=int, default=5)
    p_ai.add_argument("--limit", type=int, default=None)
    p_ai.add_argument("--include-flagged", action="store_true")
    p_ai.add_argument(
        "--retranslate",
        action="store_true",
        help="Re-run AI post-editing on already AI-edited lines (preserves manual edits).",
    )
    p_ai.add_argument("--no-snapshot", action="store_true")
    p_ai.add_argument("--dry-run", action="store_true")
    p_ai.set_defaults(func=_cmd_ai_edit)

    p_mcp = sub.add_parser("mcp", help="Run the stdio MCP server for external AI agents.")
    p_mcp.add_argument("project_dir", nargs="?", default="")
    p_mcp.set_defaults(func=_cmd_mcp)

    p_mcp_cfg = sub.add_parser("mcp-config", help="Print ready-to-paste MCP client JSON config.")
    p_mcp_cfg.add_argument("project_dir", nargs="?", default="")
    p_mcp_cfg.set_defaults(func=_cmd_mcp_config)

    p_serve = sub.add_parser("serve", help="Run the local HTTP/JSON API server for the React/Tauri UI.")
    p_serve.add_argument("project_dir", nargs="?", default="")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=0)
    p_serve.add_argument("--ready-json", action="store_true")
    p_serve.add_argument("--no-token", action="store_true")
    p_serve.add_argument("--web-dist", default="")
    p_serve.set_defaults(func=_cmd_serve)

    p_ui = sub.add_parser("ui", help="Launch the desktop workbench UI (Tauri/React default, --qt for legacy).")
    p_ui.add_argument("project_dir", nargs="?", default="")
    p_ui.add_argument("--browser", action="store_true", help="Open the React UI in your default browser.")
    p_ui.add_argument("--qt", action="store_true", help="Launch the legacy PySide6 desktop UI.")
    p_ui.set_defaults(func=_cmd_ui)

    p_sync = sub.add_parser("sync", help="Sync Unity runtime captures (missing.log/JSON) into SQLite.")
    p_sync.add_argument("project_dir")
    p_sync.set_defaults(func=_cmd_sync)

    p_br = sub.add_parser("bridge", help="Run the local HTTP live bridge for Unity plugins.")
    p_br.add_argument("project_dir")
    p_br.add_argument("--host", default="127.0.0.1")
    p_br.add_argument("--port", type=int, default=17654)
    p_br.set_defaults(func=_cmd_bridge)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {exc}", file=sys.stderr)
        return 1
