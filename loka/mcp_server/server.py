"""Dependency-free JSON-RPC 2.0 MCP stdio server for external AI agents."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, TextIO

from loka import __version__
from loka.ai.glossary import match_glossary_for_batch
from loka.core.db import ProjectDB
from loka.core.overrides import (
    list_overrides,
    list_ui_images,
    prepare_ui_image,
    remove_override,
    save_image_override,
)

PROTOCOL_VERSION = "2024-11-05"

_TOOL_DEFS: list[dict[str, Any]] = [
    {
        "name": "list_projects",
        "description": "List available loka-tl projects (from recent projects and an optional workspace folder) and show which project is active in this MCP session.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_dir": {"type": "string", "default": ""},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "select_project",
        "description": "Switch the active project for this MCP session by project_dir path, folder slug, or project name (from list_projects). Pass 'auto' to automatically follow the latest project opened in loka-tl.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
            },
            "required": ["project"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_project_status",
        "description": "Return project metadata and translation status counts.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "list_context_files",
        "description": "List scene/data files with occurrence counts and status breakdown.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "fetch_scene_batch",
        "description": "Fetch chronological lines from one scene file with prior context and matched glossary entries.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "context_file": {"type": "string"},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 40},
                "context_window": {"type": "integer", "minimum": 0, "maximum": 30, "default": 5},
                "only_status": {"type": "string"},
            },
            "required": ["context_file"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_units",
        "description": "Search unique translation units by text, status, or context file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "status": {"type": "string"},
                "context_file": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "glossary_list",
        "description": "List all glossary terms, character pronoun rules, and style notes.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "glossary_upsert",
        "description": "Add or update one or more glossary entries (names, pronouns, terms, rules).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entries": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "source_term": {"type": "string"},
                            "target_term": {"type": "string"},
                            "category": {"type": "string", "default": "term"},
                            "pronoun": {"type": "string", "default": ""},
                            "notes": {"type": "string", "default": ""},
                        },
                        "required": ["source_term", "target_term"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["entries"],
            "additionalProperties": False,
        },
    },
    {
        "name": "create_revision",
        "description": "Create a named rollback snapshot before bulk edits.",
        "inputSchema": {
            "type": "object",
            "properties": {"label": {"type": "string"}},
            "required": ["label"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_revisions",
        "description": "List saved revision snapshots for rollback.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "restore_revision",
        "description": "Restore translation units from a saved revision snapshot.",
        "inputSchema": {
            "type": "object",
            "properties": {"revision_id": {"type": "integer"}},
            "required": ["revision_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "submit_ai_edits",
        "description": "Validate engine control tags and save AI post-edits. By default rejects damaged tags so the agent can self-correct.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "edits": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "unit_id": {"type": "integer"},
                            "text": {"type": "string"},
                        },
                        "required": ["unit_id", "text"],
                        "additionalProperties": False,
                    },
                },
                "strict_tags": {"type": "boolean", "default": True},
                "overwrite_manual": {"type": "boolean", "default": False},
            },
            "required": ["edits"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_ui_images",
        "description": "List candidate UI image assets in the game folder and whether an override exists.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "subdir": {"type": "string", "default": ""},
                "search": {"type": "string", "default": ""},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "prepare_ui_image",
        "description": "Export a readable image copy into workspace/ui_inspect/, decrypting RPG Maker .rpgmvp/.png_ files to PNG.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "relative_path": {"type": "string"},
                "from_override": {"type": "boolean", "default": False},
            },
            "required": ["relative_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "save_image_override",
        "description": "Save a translated image into workspace/overrides/, automatically re-encrypting for RPG Maker .rpgmvp/.png_ targets.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "relative_path": {"type": "string"},
                "source_file": {"type": "string"},
            },
            "required": ["relative_path", "source_file"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_overrides",
        "description": "List all custom asset override files saved in this workspace.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "remove_override",
        "description": "Delete a custom asset override file by its relative path.",
        "inputSchema": {
            "type": "object",
            "properties": {"relative_path": {"type": "string"}},
            "required": ["relative_path"],
            "additionalProperties": False,
        },
    },
]


def build_mcp_client_config(
    project_dir: Path | str | None = None,
    python_exe: str | None = None,
) -> dict[str, Any]:
    """Return a ready-to-paste `mcpServers` JSON config snippet for AI agents.

    When *project_dir* is omitted/None, returns a global multi-project config that
    auto-follows the active project in loka-tl and exposes `list_projects` / `select_project`.
    """
    resolved = str(Path(project_dir).resolve()) if project_dir else ""
    if python_exe is None and getattr(sys, "frozen", False):
        args = ["mcp", resolved] if resolved else ["mcp"]
        return {
            "mcpServers": {
                "loka-tl": {
                    "command": sys.executable,
                    "args": args,
                }
            }
        }
    args = ["-m", "loka.mcp_server"]
    if resolved:
        args.extend(["--project", resolved])
    repo_root = str(Path(__file__).resolve().parent.parent.parent)
    return {
        "mcpServers": {
            "loka-tl": {
                "command": python_exe or sys.executable,
                "args": args,
                "env": {
                    "PYTHONPATH": repo_root,
                },
            }
        }
    }


def _find_bundled_skill_file() -> Path:
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "skills" / "loka-tl" / "SKILL.md")
    candidates.append(Path(__file__).resolve().parent.parent.parent / "skills" / "loka-tl" / "SKILL.md")
    for cand in candidates:
        if cand.is_file():
            return cand
    raise FileNotFoundError("Bundled loka-tl SKILL.md not found.")


def install_mcp_skill(target_dir: Path | str | None = None) -> dict[str, Any]:
    """Install the bundled `loka-tl` Agent Skill (`SKILL.md`) for Antigravity / compatible clients."""
    src = _find_bundled_skill_file()
    dest_dir = (
        Path(target_dir).expanduser().resolve()
        if target_dir is not None
        else (Path.home() / ".gemini" / "config" / "skills" / "loka-tl")
    )
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "SKILL.md"
    data = src.read_bytes()
    tmp = dest.with_suffix(".md.tmp")
    tmp.write_bytes(data)
    tmp.replace(dest)
    return {"installed_path": str(dest), "size_bytes": len(data)}


def _glossary_to_dict(entry: Any) -> dict[str, Any]:
    return {
        "id": entry.id,
        "source_term": entry.source_term,
        "target_term": entry.target_term,
        "category": entry.category,
        "pronoun": entry.pronoun,
        "notes": entry.notes,
    }


def _load_recent_projects() -> list[str]:
    from loka.server.settings_store import load_settings

    return list(load_settings().get("recent_projects", []))


def _read_project_summary(project_dir: Path) -> dict[str, Any] | None:
    db_path = project_dir / "project.db"
    if not db_path.is_file():
        return None
    try:
        with ProjectDB(db_path) as db:
            db.init_schema()
            proj = db.get_project()
            if not proj:
                return None
            return {
                "project_dir": str(project_dir.resolve()),
                "folder": project_dir.name,
                "name": str(proj["name"]),
                "engine_type": str(proj["engine_type"]),
                "source_lang": str(proj["source_lang"]),
                "target_lang": str(proj["target_lang"]),
                "game_path": str(proj["game_path"]),
            }
    except Exception:  # noqa: BLE001
        return None


class LokaMcpServer:
    """Line-delimited JSON-RPC 2.0 MCP server backed by a loka-tl ProjectDB.

    Supports both global multi-project mode (`project_dir=None`, auto-following the latest
    opened project in `~/.loka-tl/settings.json` with `list_projects` / `select_project`)
    and pinned single-project mode (`project_dir=...`).
    """

    def __init__(self, project_dir: Path | str | None = None) -> None:
        self._pinned_dir: Path | None = None
        self._selected_dir: Path | None = None
        self.project_dir: Path | None = None
        self.db: ProjectDB | None = None
        self.project: dict[str, Any] | None = None
        self.project_id: int = 0
        if project_dir:
            target = Path(project_dir).resolve()
            self._open_project(target)
            self._pinned_dir = target

    def _open_project(self, target: Path) -> None:
        resolved = target.resolve()
        if (
            self.db is not None
            and self.project_dir is not None
            and os.path.normcase(str(self.project_dir)) == os.path.normcase(str(resolved))
        ):
            self.project = self.db.get_project()
            self.project_id = int(self.project["id"])
            return
        db_path = resolved / "project.db"
        if not db_path.is_file():
            raise FileNotFoundError(f"Project database not found: {db_path}")
        new_db = ProjectDB(db_path)
        try:
            new_db.init_schema()
            proj = new_db.get_project()
            if not proj:
                raise ValueError(f"No project record found in database: {db_path}")
        except Exception:
            new_db.close()
            raise
        if self.db is not None:
            self.db.close()
        self.project_dir = resolved
        self.db = new_db
        self.project = proj
        self.project_id = int(proj["id"])

    def _resolve_target_dir(self) -> Path | None:
        if self._selected_dir is not None:
            return self._selected_dir
        if self._pinned_dir is not None:
            return self._pinned_dir
        recent = _load_recent_projects()
        if recent:
            return Path(recent[0]).resolve()
        return None

    def _ensure_active_project(self) -> tuple[Path, ProjectDB, dict[str, Any], int]:
        target = self._resolve_target_dir()
        if target is None:
            raise ValueError(
                "No active loka-tl project found. Open a project in loka-tl or call "
                "`list_projects` / `select_project` with a project path."
            )
        self._open_project(target)
        assert self.project_dir is not None and self.db is not None and self.project is not None
        return self.project_dir, self.db, self.project, self.project_id

    def _discover_projects(self, workspace_dir: str = "") -> list[dict[str, Any]]:
        candidates: list[Path] = []
        seen: set[str] = set()

        def add_cand(p: Path) -> None:
            try:
                resolved = p.resolve()
            except OSError:
                return
            key = os.path.normcase(str(resolved))
            if key in seen:
                return
            if (resolved / "project.db").is_file():
                seen.add(key)
                candidates.append(resolved)

        if self._selected_dir is not None:
            add_cand(self._selected_dir)
        if self._pinned_dir is not None:
            add_cand(self._pinned_dir)
        for item in _load_recent_projects():
            add_cand(Path(item))
        if workspace_dir.strip():
            ws = Path(workspace_dir.strip()).expanduser()
            if ws.is_dir():
                add_cand(ws)
                for child in sorted(ws.iterdir()):
                    if child.is_dir():
                        add_cand(child)

        active_target = self._resolve_target_dir()
        active_key = os.path.normcase(str(active_target)) if active_target else ""
        items: list[dict[str, Any]] = []
        for cand in candidates:
            info = _read_project_summary(cand)
            if info is not None:
                info["active"] = os.path.normcase(info["project_dir"]) == active_key
                items.append(info)
        return items

    def close(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None

    def _call_tool(self, name: str, args: dict[str, Any]) -> Any:
        if name == "list_projects":
            ws_dir = str(args.get("workspace_dir", "") or "")
            projects = self._discover_projects(ws_dir)
            active_target = self._resolve_target_dir()
            if self._selected_dir is not None:
                mode = "selected"
            elif self._pinned_dir is not None:
                mode = "pinned"
            else:
                mode = "auto"
            return {
                "mode": mode,
                "active_project_dir": str(active_target) if active_target else None,
                "projects": projects,
            }

        if name == "select_project":
            raw_sel = str(args.get("project", "")).strip()
            if not raw_sel or raw_sel.lower() == "auto":
                self._selected_dir = None
                self._pinned_dir = None
                target = self._resolve_target_dir()
                if target is None:
                    return {
                        "mode": "auto",
                        "active_project_dir": None,
                        "project": None,
                    }
                self._open_project(target)
                assert self.project is not None and self.project_dir is not None
                return {
                    "mode": "auto",
                    "active_project_dir": str(self.project_dir),
                    "project": {
                        "name": self.project["name"],
                        "engine_type": self.project["engine_type"],
                        "source_lang": self.project["source_lang"],
                        "target_lang": self.project["target_lang"],
                        "game_path": self.project["game_path"],
                    },
                }

            cand_path = Path(raw_sel).expanduser()
            chosen: Path | None = None
            if (cand_path / "project.db").is_file():
                chosen = cand_path.resolve()
            else:
                q = raw_sel.lower()
                for item in self._discover_projects():
                    if (
                        item["name"].lower() == q
                        or item["folder"].lower() == q
                        or os.path.normcase(item["project_dir"]) == os.path.normcase(raw_sel)
                    ):
                        chosen = Path(item["project_dir"])
                        break
            if chosen is None:
                raise FileNotFoundError(
                    f"Project '{raw_sel}' not found. Call `list_projects` to see available projects "
                    "or pass a full folder path containing project.db."
                )
            self._open_project(chosen)
            self._selected_dir = chosen
            assert self.project is not None and self.project_dir is not None
            return {
                "mode": "selected",
                "active_project_dir": str(self.project_dir),
                "project": {
                    "name": self.project["name"],
                    "engine_type": self.project["engine_type"],
                    "source_lang": self.project["source_lang"],
                    "target_lang": self.project["target_lang"],
                    "game_path": self.project["game_path"],
                },
            }

        project_dir, db, project, pid = self._ensure_active_project()

        if name == "get_project_status":
            stats = db.get_stats(pid)
            stats["project"] = {
                "id": pid,
                "name": project["name"],
                "project_dir": str(project_dir),
                "engine_type": project["engine_type"],
                "source_lang": project["source_lang"],
                "target_lang": project["target_lang"],
                "game_path": project["game_path"],
            }
            return stats

        if name == "list_context_files":
            return {"files": db.get_context_files_summary(pid)}

        if name == "fetch_scene_batch":
            context_file = str(args["context_file"])
            offset = int(args.get("offset", 0))
            limit = int(args.get("limit", 40))
            context_window = int(args.get("context_window", 5))
            only_status = args.get("only_status")

            all_rows = db.get_scene_batch(pid, context_file, offset=0, limit=1_000_000)
            if only_status:
                indexed = [(i, r) for i, r in enumerate(all_rows) if r["status"] == only_status]
                selected_pairs = indexed[offset : offset + limit]
                items = [r for _, r in selected_pairs]
                first_idx = selected_pairs[0][0] if selected_pairs else 0
            else:
                items = all_rows[offset : offset + limit]
                first_idx = offset

            ctx_start = max(0, first_idx - max(0, context_window))
            prior_context = all_rows[ctx_start:first_idx]

            glossary = db.list_glossary(pid)
            source_texts = [r["source_text"] for r in prior_context] + [r["source_text"] for r in items]
            speakers = [r["speaker"] for r in prior_context] + [r["speaker"] for r in items]
            matched = match_glossary_for_batch(glossary, source_texts, speakers)

            return {
                "context_file": context_file,
                "total_in_file": len(all_rows),
                "prior_context": [
                    {
                        "order_index": r["order_index"],
                        "speaker": r["speaker"],
                        "source_text": r["source_text"],
                        "current_text": r["final_text"] or r["ai_text"] or r["mtl_text"],
                    }
                    for r in prior_context
                ],
                "items": items,
                "matched_glossary": [_glossary_to_dict(g) for g in matched],
            }

        if name == "search_units":
            units = db.list_units(
                pid,
                status=args.get("status"),
                search=args.get("query") or None,
                context_file=args.get("context_file"),
                limit=int(args.get("limit", 50)),
                offset=int(args.get("offset", 0)),
            )
            return {
                "units": [
                    {
                        "unit_id": u.id,
                        "source_text": u.source_text,
                        "mtl_text": u.mtl_text,
                        "ai_text": u.ai_text,
                        "final_text": u.final_text,
                        "status": u.status,
                        "tags": u.tags,
                        "error_note": u.error_note,
                    }
                    for u in units
                ]
            }

        if name == "glossary_list":
            return {"entries": [_glossary_to_dict(e) for e in db.list_glossary(pid)]}

        if name == "glossary_upsert":
            saved = []
            for entry in args.get("entries", []):
                gid = db.upsert_glossary(
                    pid,
                    str(entry["source_term"]),
                    str(entry["target_term"]),
                    category=str(entry.get("category", "term")),
                    pronoun=str(entry.get("pronoun", "")),
                    notes=str(entry.get("notes", "")),
                )
                saved.append({"id": gid, "source_term": entry["source_term"]})
            return {"upserted": len(saved), "entries": saved}

        if name == "create_revision":
            rev_id = db.create_revision(pid, str(args["label"]))
            return {"revision_id": rev_id, "label": str(args["label"])}

        if name == "list_revisions":
            return {"revisions": db.list_revisions(pid)}

        if name == "restore_revision":
            count = db.restore_revision(pid, int(args["revision_id"]))
            return {"revision_id": int(args["revision_id"]), "restored_units": count}

        if name == "submit_ai_edits":
            return db.save_ai_edits(
                pid,
                args.get("edits", []),
                engine_type=project["engine_type"],
                strict_tags=bool(args.get("strict_tags", True)),
                overwrite_manual=bool(args.get("overwrite_manual", False)),
            )

        if name == "list_ui_images":
            return list_ui_images(
                project_dir,
                project["game_path"],
                project["engine_type"],
                subdir=str(args.get("subdir", "")),
                search=str(args.get("search", "")),
                limit=int(args.get("limit", 100)),
                offset=int(args.get("offset", 0)),
            )

        if name == "prepare_ui_image":
            return prepare_ui_image(
                project_dir,
                project["game_path"],
                project["engine_type"],
                str(args["relative_path"]),
                from_override=bool(args.get("from_override", False)),
            )

        if name == "save_image_override":
            return save_image_override(
                project_dir,
                project["game_path"],
                project["engine_type"],
                str(args["relative_path"]),
                str(args["source_file"]),
            )

        if name == "list_overrides":
            return {
                "overrides_dir": str(project_dir / "overrides"),
                "overrides": list_overrides(project_dir),
            }

        if name == "remove_override":
            deleted = remove_override(project_dir, str(args["relative_path"]))
            return {"relative_path": str(args["relative_path"]), "deleted": deleted}

        raise KeyError(f"Unknown tool: {name}")

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """Process a single JSON-RPC 2.0 message and return a response dict or None."""
        msg_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}

        if method == "notifications/initialized":
            return None

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "loka-tl", "version": __version__},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": _TOOL_DEFS}}

        if method == "tools/call":
            tool_name = str(params.get("name", ""))
            tool_args = params.get("arguments") or {}
            try:
                payload = self._call_tool(tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(payload, ensure_ascii=False),
                            }
                        ],
                        "isError": False,
                    },
                }
            except Exception as exc:  # noqa: BLE001
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Error: {exc}"}],
                        "isError": True,
                    },
                }

        if msg_id is None:
            return None

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(
        self,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
    ) -> None:
        in_stream = stdin if stdin is not None else sys.stdin
        out_stream = stdout if stdout is not None else sys.stdout
        if stdin is None and hasattr(in_stream, "reconfigure"):
            in_stream.reconfigure(encoding="utf-8", errors="replace")
        if stdout is None and hasattr(out_stream, "reconfigure"):
            out_stream.reconfigure(encoding="utf-8", errors="replace")
        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                out_stream.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
                out_stream.flush()
                continue
            resp = self.handle_message(msg)
            if resp is not None:
                out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out_stream.flush()
