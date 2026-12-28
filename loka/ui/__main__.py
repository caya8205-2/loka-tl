"""Allow launching the desktop UI via `python -m loka.ui [project_dir]`."""

from __future__ import annotations

import sys

from loka.ui.main_window import run_app


def main() -> int:
    proj = sys.argv[1] if len(sys.argv) > 1 else None
    return run_app(proj)


if __name__ == "__main__":
    raise SystemExit(main())
