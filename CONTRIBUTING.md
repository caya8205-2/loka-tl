# Contributing to loka-tl

Thank you for contributing to `loka-tl`.

## Development Setup

Core localization, AI post-editing, MCP server, HTTP bridge, RPG Maker MV/MZ, and Ren'Py adapters run on **Python 3.11+ standard library only**.

Optional extras (install only what you need):

```powershell
pip install -e .
pip install PySide6-Essentials   # desktop UI
pip install UnityPy              # static Unity asset extraction
```

## Running Tests

Run the full unit and end-to-end test suite (always safe — uses synthetic temporary directories):

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
python -m unittest discover -s tests -v
```

Never test against or commit copyrighted game files.

## Repository Layout

- `loka/core/` — models, text helpers, tag masking, SQLite DB, backup/restore, ZIP packager
- `loka/adapters/` — `EngineAdapter` implementations and read-only detector
- `loka/translators/` — Stage 1 MTL backends (Google Translate public batcher)
- `loka/ai/` — glossary matching, LLM providers (cloud + local), Stage 2 post-editor
- `loka/mcp_server/` — dependency-free stdio JSON-RPC 2.0 MCP server
- `loka/bridge/` — stdlib HTTP live bridge for Unity runtime plugins
- `loka/ui/` — PySide6 desktop workbench (Hallmark Coral, light + dark parity)
- `loka/cli/` — `loka` CLI entrypoint
- `loka/runtime_assets/` — generic JS (`Loka_MessageWrap.js`) and Unity Mono Doorstop/Harmony assets
- `tests/` — `unittest` suite

## Pull Request Checklist

1. Keep core modules dependency-free unless strictly required.
2. Add or update unit/E2E tests using `tempfile.TemporaryDirectory()`.
3. Never modify user game directories without going through `BackupManager`.
4. Ensure new engine adapters include a tag masking profile and follow [docs/ADAPTER_GUIDE.md](docs/ADAPTER_GUIDE.md).
5. Run the full test suite before opening a PR.
