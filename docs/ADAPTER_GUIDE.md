# Adapter Authoring Guide

Every supported game engine implements the `EngineAdapter` contract in `loka/adapters/base.py`.

## 1. Implement `EngineAdapter`

Create `loka/adapters/<engine_id>.py` subclassing `EngineAdapter`:

- `engine_id`: short lowercase identifier (e.g. `"renpy"`, `"rpgm_mz"`).
- `display_name`: human-readable name shown in CLI and UI.
- `detect(game_dir) -> DetectionResult | None`: read-only check. Return `None` if the folder does not match; otherwise return `DetectionResult(supported=True, mode="direct_patch" | "runtime_plugin", details={...})`.
- `extract(game_dir, source_lang="ja") -> list[ExtractedOccurrence]`: extract strings in chronological story order with `context_file`, `context_key`, `order_index`, `category`, and optional `speaker`.
- `stage_patch(game_dir, translations, staging_dir, source_lang="ja", backup_dir=None, **options) -> dict`: write all patched or plugin files strictly into `staging_dir` (never mutate `game_dir` directly). Read original files from `backup_dir/files/` when available so re-applies stay idempotent.
- `generate_readme(project_name, stats) -> str`: concise install and uninstall Markdown included in exported ZIP archives.

## 2. Add a Tag Masking Profile

In `loka/core/masking.py`, add an entry for your `engine_id` in `ENGINE_TAG_PATTERNS` so engine placeholders, rich-text tags, and escape codes are protected during Stage 1 MTL and validated after Stage 2 AI edits.

## 3. Register the Adapter

In `loka/adapters/detector.py`, add an instance to `_ADAPTERS` (order matters if one layout is a subset of another, e.g. `rpgm_mv` before `rpgm_mz`). Export it in `loka/adapters/__init__.py`.

## 4. Test End-to-End With Synthetic Fixtures

Write a test in `tests/` using `tempfile.TemporaryDirectory()` covering:

1. `detect_game(game_dir)` returns your `engine_id` with `supported=True`.
2. `extract(...)` yields ordered occurrences with speaker hints and preserves tags.
3. `stage_patch(...)` -> `BackupManager.install_from_staging(...)` produces valid game/plugin files without corrupting existing content.
4. `package_zip(...)` produces a clean release archive.
5. `BackupManager.restore_backup(...)` restores originals byte-for-byte and removes added files cleanly.
