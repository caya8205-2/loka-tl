"""Entrypoint for `python -m loka.mcp_server --project <project_dir>`."""

from __future__ import annotations

import argparse
import sys

from loka.mcp_server.server import LokaMcpServer


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="loka-mcp", description="Run loka-tl MCP server over stdio.")
    parser.add_argument("--project", required=True, help="Path to the loka-tl project directory.")
    args = parser.parse_args(argv)
    server = LokaMcpServer(args.project)
    try:
        server.serve_stdio()
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"MCP server error: {exc}", file=sys.stderr)
        return 1
    finally:
        server.close()


if __name__ == "__main__":
    raise SystemExit(main())
