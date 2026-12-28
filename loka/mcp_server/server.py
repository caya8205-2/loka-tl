"""Dependency-free JSON-RPC 2.0 MCP stdio server for external AI agents."""

from __future__ import annotations

import json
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


def build_mcp_client_config(project_dir: Path | str, python_exe: str | None = None) -> dict[str, Any]:
    """Return a ready-to-paste `mcpServers` JSON config snippet for AI agents."""
    resolved = str(Path(project_dir).resolve())
    if python_exe is None and getattr(sys, "frozen", False):
        return {
            "mcpServers": {
                "loka-tl": {
                    "command": sys.executable,
                    "args": ["mcp", resolved],
                }
            }
        }
    return {
        "mcpServers": {
            "loka-tl": {
                "command": python_exe or sys.executable,
                "args": [
                    "-m",
                    "loka.mcp_server",
                    "--project",
                    resolved,
                ],
            }
        }
    }


def _glossary_to_dict(entry: Any) -> dict[str, Any]:
    return {
        "id": entry.id,
        "source_term": entry.source_term,
        "target_term": entry.target_term,
        "category": entry.category,
        "pronoun": entry.pronoun,
        "notes": entry.notes,
    }


class LokaMcpServer:
    """Line-delimited JSON-RPC 2.0 MCP server backed by a loka-tl ProjectDB."""

    def __init__(self, project_dir: Path | str) -> None:
        self.project_dir = Path(project_dir).resolve()
        db_path = self.project_dir / "project.db"
        if not db_path.is_file():
            raise FileNotFoundError(f"Project database not found: {db_path}")
        self.db = ProjectDB(db_path)
        self.db.init_schema()
        self.project = self.db.get_project()
        self.project_id = int(self.project["id"])

    def close(self) -> None:
        self.db.close()

    def _call_tool(self, name: str, args: dict[str, Any]) -> Any:
        pid = self.project_id

        if name == "get_project_status":
            stats = self.db.get_stats(pid)
            stats["project"] = {
                "id": pid,
                "name": self.project["name"],
                "engine_type": self.project["engine_type"],
                "source_lang": self.project["source_lang"],
                "target_lang": self.project["target_lang"],
                "game_path": self.project["game_path"],
            }
            return stats

        if name == "list_context_files":
            return {"files": self.db.get_context_files_summary(pid)}

        if name == "fetch_scene_batch":
            context_file = str(args["context_file"])
            offset = int(args.get("offset", 0))
            limit = int(args.get("limit", 40))
            context_window = int(args.get("context_window", 5))
            only_status = args.get("only_status")

            all_rows = self.db.get_scene_batch(pid, context_file, offset=0, limit=1_000_000)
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

            glossary = self.db.list_glossary(pid)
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
            units = self.db.list_units(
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
            return {"entries": [_glossary_to_dict(e) for e in self.db.list_glossary(pid)]}

        if name == "glossary_upsert":
            saved = []
            for entry in args.get("entries", []):
                gid = self.db.upsert_glossary(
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
            rev_id = self.db.create_revision(pid, str(args["label"]))
            return {"revision_id": rev_id, "label": str(args["label"])}

        if name == "list_revisions":
            return {"revisions": self.db.list_revisions(pid)}

        if name == "restore_revision":
            count = self.db.restore_revision(pid, int(args["revision_id"]))
            return {"revision_id": int(args["revision_id"]), "restored_units": count}

        if name == "submit_ai_edits":
            return self.db.save_ai_edits(
                pid,
                args.get("edits", []),
                engine_type=self.project["engine_type"],
                strict_tags=bool(args.get("strict_tags", True)),
                overwrite_manual=bool(args.get("overwrite_manual", False)),
            )

        if name == "list_ui_images":
            return list_ui_images(
                self.project_dir,
                self.project["game_path"],
                self.project["engine_type"],
                subdir=str(args.get("subdir", "")),
                search=str(args.get("search", "")),
                limit=int(args.get("limit", 100)),
                offset=int(args.get("offset", 0)),
            )

        if name == "prepare_ui_image":
            return prepare_ui_image(
                self.project_dir,
                self.project["game_path"],
                self.project["engine_type"],
                str(args["relative_path"]),
                from_override=bool(args.get("from_override", False)),
            )

        if name == "save_image_override":
            return save_image_override(
                self.project_dir,
                self.project["game_path"],
                self.project["engine_type"],
                str(args["relative_path"]),
                str(args["source_file"]),
            )

        if name == "list_overrides":
            return {
                "overrides_dir": str(self.project_dir / "overrides"),
                "overrides": list_overrides(self.project_dir),
            }

        if name == "remove_override":
            deleted = remove_override(self.project_dir, str(args["relative_path"]))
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
