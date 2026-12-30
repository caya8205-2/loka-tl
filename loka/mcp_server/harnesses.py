"""Multi-harness MCP server and Agent Skill installer for loka-tl.

Supports non-destructive, atomic installation of the global `loka-tl` MCP
server entry and the bundled `/loka-tl` Agent Skill (`SKILL.md`) across
popular AI coding harnesses using Python stdlib only.
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loka.mcp_server.server import (
    _find_bundled_skill_file,
    build_mcp_client_config,
)

SERVER_NAME = "loka-tl"


@dataclass(frozen=True)
class HarnessSpec:
    id: str
    name: str
    mcp_format: str  # "json" | "toml" | "yaml"
    mcp_style: str   # "mcpServers" | "claude_mcpServers" | "opencode" | "codex_toml" | "hermes_yaml"
    note: str = ""


HARNESS_SPECS: tuple[HarnessSpec, ...] = (
    HarnessSpec(
        id="antigravity",
        name="Antigravity",
        mcp_format="json",
        mcp_style="mcpServers",
    ),
    HarnessSpec(
        id="claude_code",
        name="Claude Code",
        mcp_format="json",
        mcp_style="claude_mcpServers",
    ),
    HarnessSpec(
        id="opencode",
        name="OpenCode",
        mcp_format="json",
        mcp_style="opencode",
    ),
    HarnessSpec(
        id="codex",
        name="Codex CLI",
        mcp_format="toml",
        mcp_style="codex_toml",
        note="Skill installs to shared ~/.agents/skills",
    ),
    HarnessSpec(
        id="hermes",
        name="Hermes Agent",
        mcp_format="yaml",
        mcp_style="hermes_yaml",
    ),
    HarnessSpec(
        id="pi",
        name="Pi",
        mcp_format="json",
        mcp_style="mcpServers",
    ),
    HarnessSpec(
        id="cursor",
        name="Cursor",
        mcp_format="json",
        mcp_style="mcpServers",
    ),
)

_SPEC_BY_ID: dict[str, HarnessSpec] = {s.id: s for s in HARNESS_SPECS}


def _resolve_paths(spec: HarnessSpec, home: Path) -> tuple[list[Path], Path, Path]:
    """Return (detect_paths, mcp_config_path, skill_file_path) for *spec*."""
    if spec.id == "antigravity":
        return (
            [home / ".gemini" / "config", home / ".gemini" / "antigravity"],
            home / ".gemini" / "config" / "mcp_config.json",
            home / ".gemini" / "config" / "skills" / SERVER_NAME / "SKILL.md",
        )
    if spec.id == "claude_code":
        return (
            [home / ".claude", home / ".claude.json"],
            home / ".claude.json",
            home / ".claude" / "skills" / SERVER_NAME / "SKILL.md",
        )
    if spec.id == "opencode":
        cfg_dir = home / ".config" / "opencode"
        return (
            [cfg_dir],
            cfg_dir / "opencode.json",
            cfg_dir / "skills" / SERVER_NAME / "SKILL.md",
        )
    if spec.id == "codex":
        codex_env = os.environ.get("CODEX_HOME", "").strip()
        codex_dir = Path(codex_env).expanduser() if codex_env and home == Path.home() else (home / ".codex")
        return (
            [codex_dir],
            codex_dir / "config.toml",
            home / ".agents" / "skills" / SERVER_NAME / "SKILL.md",
        )
    if spec.id == "hermes":
        hermes_dir = home / ".hermes"
        return (
            [hermes_dir],
            hermes_dir / "config.yaml",
            hermes_dir / "skills" / SERVER_NAME / "SKILL.md",
        )
    if spec.id == "pi":
        return (
            [home / ".pi" / "agent", home / ".pi"],
            home / ".pi" / "agent" / "mcp.json",
            home / ".pi" / "agent" / "skills" / SERVER_NAME / "SKILL.md",
        )
    if spec.id == "cursor":
        cursor_dir = home / ".cursor"
        return (
            [cursor_dir],
            cursor_dir / "mcp.json",
            cursor_dir / "skills" / SERVER_NAME / "SKILL.md",
        )
    raise ValueError(f"Unknown harness id: {spec.id}")


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".loka.tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


def _is_mcp_installed(spec: HarnessSpec, mcp_path: Path) -> bool:
    if not mcp_path.is_file():
        return False
    try:
        raw = mcp_path.read_text(encoding="utf-8")
    except OSError:
        return False

    if spec.mcp_format == "json":
        try:
            data = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            return False
        if not isinstance(data, dict):
            return False
        if spec.mcp_style == "opencode":
            mcp = data.get("mcp")
            if isinstance(mcp, dict):
                if SERVER_NAME in mcp:
                    return True
                servers = mcp.get("servers")
                if isinstance(servers, dict) and SERVER_NAME in servers:
                    return True
            return False
        servers = data.get("mcpServers")
        return isinstance(servers, dict) and SERVER_NAME in servers

    if spec.mcp_format == "toml":
        try:
            data = tomllib.loads(raw)
        except tomllib.TOMLDecodeError:
            return False
        servers = data.get("mcp_servers")
        return isinstance(servers, dict) and SERVER_NAME in servers

    if spec.mcp_format == "yaml":
        return _yaml_has_server(raw, SERVER_NAME)

    return False


def _base_server_entry(python_exe: str | None = None) -> dict[str, Any]:
    cfg = build_mcp_client_config(project_dir=None, python_exe=python_exe)
    return dict(cfg["mcpServers"][SERVER_NAME])


def _merge_json_mcp(mcp_path: Path, style: str, base_entry: dict[str, Any]) -> None:
    if mcp_path.is_file():
        raw = mcp_path.read_text(encoding="utf-8").strip()
        if raw:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError(f"{mcp_path.name} root must be a JSON object.")
        else:
            data = {}
    else:
        data = {}

    if style == "opencode":
        mcp = data.get("mcp")
        if not isinstance(mcp, dict):
            mcp = {}
            data["mcp"] = mcp
        cmd_list = [str(base_entry["command"]), *[str(a) for a in base_entry.get("args", [])]]
        oc_entry: dict[str, Any] = {
            "type": "local",
            "command": cmd_list,
            "enabled": True,
        }
        if isinstance(base_entry.get("env"), dict) and base_entry["env"]:
            oc_entry["environment"] = dict(base_entry["env"])
        if isinstance(mcp.get("servers"), dict):
            mcp["servers"][SERVER_NAME] = oc_entry
        else:
            mcp[SERVER_NAME] = oc_entry
    else:
        servers = data.get("mcpServers")
        if not isinstance(servers, dict):
            servers = {}
            data["mcpServers"] = servers
        entry = dict(base_entry)
        if style == "claude_mcpServers":
            entry = {"type": "stdio", **entry}
        servers[SERVER_NAME] = entry

    _atomic_write_text(mcp_path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


_TOML_HEADER_RE = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")


def _is_loka_toml_section(header: str) -> bool:
    norm = re.sub(r"[\s'\"]+", "", header)
    return norm in (
        f"mcp_servers.{SERVER_NAME}",
        f"mcp_servers.{SERVER_NAME}.env",
    )


def _format_toml_block(base_entry: dict[str, Any]) -> str:
    cmd = json.dumps(str(base_entry["command"]), ensure_ascii=False)
    args = ", ".join(json.dumps(str(a), ensure_ascii=False) for a in base_entry.get("args", []))
    lines = [
        f"[mcp_servers.{SERVER_NAME}]",
        f"command = {cmd}",
        f"args = [{args}]",
    ]
    env = base_entry.get("env")
    if isinstance(env, dict) and env:
        lines.append("")
        lines.append(f"[mcp_servers.{SERVER_NAME}.env]")
        for k, v in env.items():
            lines.append(f"{k} = {json.dumps(str(v), ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


def _merge_toml_mcp(mcp_path: Path, base_entry: dict[str, Any]) -> None:
    existing = mcp_path.read_text(encoding="utf-8") if mcp_path.is_file() else ""
    if existing.strip():
        # Validate existing TOML before modifying so we never corrupt broken files.
        tomllib.loads(existing)

    kept_lines: list[str] = []
    skipping = False
    for line in existing.splitlines():
        m = _TOML_HEADER_RE.match(line)
        if m:
            if _is_loka_toml_section(m.group(1)):
                skipping = True
                continue
            skipping = False
        if not skipping:
            kept_lines.append(line)

    prefix = "\n".join(kept_lines).rstrip()
    block = _format_toml_block(base_entry)
    merged = f"{prefix}\n\n{block}" if prefix else block

    # Verify the merged TOML parses cleanly before writing.
    parsed = tomllib.loads(merged)
    if SERVER_NAME not in parsed.get("mcp_servers", {}):
        raise RuntimeError("Merged Codex TOML did not register mcp_servers.loka-tl.")

    _atomic_write_text(mcp_path, merged)


_YAML_TOP_MCP_RE = re.compile(r"^mcp_servers\s*:(.*)$")


def _yaml_has_server(raw: str, name: str) -> bool:
    lines = raw.splitlines()
    in_section = False
    entry_re = re.compile(rf"^\s+['\"]?{re.escape(name)}['\"]?\s*:")
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            in_section = bool(_YAML_TOP_MCP_RE.match(line))
            continue
        if in_section and entry_re.match(line):
            return True
    return False


def _format_yaml_server_lines(base_entry: dict[str, Any], indent: int = 2) -> list[str]:
    pad = " " * indent
    pad2 = " " * (indent + 2)
    pad3 = " " * (indent + 4)
    lines = [
        f"{pad}{SERVER_NAME}:",
        f"{pad2}command: {json.dumps(str(base_entry['command']), ensure_ascii=False)}",
        f"{pad2}args:",
    ]
    for arg in base_entry.get("args", []):
        lines.append(f"{pad3}- {json.dumps(str(arg), ensure_ascii=False)}")
    env = base_entry.get("env")
    if isinstance(env, dict) and env:
        lines.append(f"{pad2}env:")
        for k, v in env.items():
            lines.append(f"{pad3}{k}: {json.dumps(str(v), ensure_ascii=False)}")
    return lines


def _merge_yaml_mcp(mcp_path: Path, base_entry: dict[str, Any]) -> None:
    existing = mcp_path.read_text(encoding="utf-8") if mcp_path.is_file() else ""
    lines = existing.splitlines()

    top_idx: int | None = None
    for idx, line in enumerate(lines):
        if _YAML_TOP_MCP_RE.match(line):
            top_idx = idx
            break

    if top_idx is None:
        prefix = "\n".join(lines).rstrip()
        block = "\n".join(["mcp_servers:", *_format_yaml_server_lines(base_entry, indent=2)])
        merged = f"{prefix}\n\n{block}\n" if prefix else f"{block}\n"
        _atomic_write_text(mcp_path, merged)
        return

    # Find the end of the top-level mcp_servers block.
    block_end = top_idx + 1
    while block_end < len(lines):
        ln = lines[block_end]
        stripped = ln.strip()
        if stripped and not stripped.startswith("#") and (len(ln) - len(ln.lstrip(" "))) == 0:
            break
        block_end += 1

    # Handle inline empty mapping like `mcp_servers: {}` or `mcp_servers: null`.
    top_rest = _YAML_TOP_MCP_RE.match(lines[top_idx]).group(1).strip()  # type: ignore[union-attr]
    if top_rest and not top_rest.startswith("#"):
        lines[top_idx] = "mcp_servers:"

    # Detect child indent and remove any existing `loka-tl:` sub-block.
    child_indent = 2
    sub_lines = lines[top_idx + 1 : block_end]
    for sl in sub_lines:
        stripped = sl.strip()
        if stripped and not stripped.startswith("#"):
            child_indent = len(sl) - len(sl.lstrip(" "))
            break

    entry_re = re.compile(rf"^\s{{{child_indent}}}['\"]?{re.escape(SERVER_NAME)}['\"]?\s*:")
    cleaned_sub: list[str] = []
    i = 0
    while i < len(sub_lines):
        sl = sub_lines[i]
        if entry_re.match(sl):
            i += 1
            while i < len(sub_lines):
                nxt = sub_lines[i]
                stripped = nxt.strip()
                if stripped and not stripped.startswith("#"):
                    nxt_indent = len(nxt) - len(nxt.lstrip(" "))
                    if nxt_indent <= child_indent:
                        break
                i += 1
            continue
        cleaned_sub.append(sl)
        i += 1

    # Trim trailing blank lines inside mcp_servers before appending our entry.
    while cleaned_sub and not cleaned_sub[-1].strip():
        cleaned_sub.pop()

    new_entry_lines = _format_yaml_server_lines(base_entry, indent=child_indent)
    rebuilt = lines[: top_idx + 1] + cleaned_sub + new_entry_lines
    if block_end < len(lines):
        rebuilt.append("")
        rebuilt.extend(lines[block_end:])

    _atomic_write_text(mcp_path, "\n".join(rebuilt).rstrip() + "\n")


def list_harnesses(home_dir: Path | str | None = None) -> list[dict[str, Any]]:
    """Return status for all supported AI harnesses, with detected ones sorted first."""
    home = Path(home_dir).expanduser().resolve() if home_dir is not None else Path.home()
    items: list[dict[str, Any]] = []
    for spec in HARNESS_SPECS:
        detect_paths, mcp_path, skill_path = _resolve_paths(spec, home)
        detected = any(p.exists() for p in detect_paths) or mcp_path.exists() or skill_path.exists()
        items.append(
            {
                "id": spec.id,
                "name": spec.name,
                "detected": detected,
                "mcp_path": str(mcp_path),
                "mcp_installed": _is_mcp_installed(spec, mcp_path),
                "mcp_format": spec.mcp_format,
                "skill_path": str(skill_path),
                "skill_installed": skill_path.is_file(),
                "note": spec.note,
            }
        )
    items.sort(key=lambda item: (not item["detected"],))
    return items


def install_for_harnesses(
    harness_ids: list[str],
    *,
    install_mcp: bool = True,
    install_skill: bool = True,
    home_dir: Path | str | None = None,
    python_exe: str | None = None,
) -> list[dict[str, Any]]:
    """Install MCP config and/or `/loka-tl` Skill for the requested harness IDs."""
    if not install_mcp and not install_skill:
        raise ValueError("Select at least one component to install (MCP server or Agent skill).")
    if not harness_ids:
        raise ValueError("Select at least one AI harness.")

    home = Path(home_dir).expanduser().resolve() if home_dir is not None else Path.home()
    base_entry = _base_server_entry(python_exe=python_exe) if install_mcp else {}
    skill_bytes = _find_bundled_skill_file().read_bytes() if install_skill else b""

    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw_id in harness_ids:
        hid = str(raw_id).strip()
        if not hid or hid in seen:
            continue
        seen.add(hid)
        spec = _SPEC_BY_ID.get(hid)
        if spec is None:
            results.append(
                {
                    "id": hid,
                    "name": hid,
                    "mcp_installed": False,
                    "skill_installed": False,
                    "mcp_path": "",
                    "skill_path": "",
                    "error": f"Unknown harness: {hid}",
                }
            )
            continue

        _, mcp_path, skill_path = _resolve_paths(spec, home)
        res: dict[str, Any] = {
            "id": spec.id,
            "name": spec.name,
            "mcp_installed": False,
            "skill_installed": False,
            "mcp_path": str(mcp_path),
            "skill_path": str(skill_path),
            "error": "",
        }
        try:
            if install_mcp:
                if spec.mcp_format == "json":
                    _merge_json_mcp(mcp_path, spec.mcp_style, base_entry)
                elif spec.mcp_format == "toml":
                    _merge_toml_mcp(mcp_path, base_entry)
                elif spec.mcp_format == "yaml":
                    _merge_yaml_mcp(mcp_path, base_entry)
                else:
                    raise ValueError(f"Unsupported MCP format: {spec.mcp_format}")
                res["mcp_installed"] = True

            if install_skill:
                _atomic_write_bytes(skill_path, skill_bytes)
                res["skill_installed"] = True
        except Exception as exc:  # noqa: BLE001
            res["error"] = str(exc)

        results.append(res)

    return results
