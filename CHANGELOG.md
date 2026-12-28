# Changelog

## v0.1.0

Initial public release of `loka-tl` as a standalone desktop workbench (Windows NSIS installer, Linux `.deb` and `.AppImage`) with bundled Python backend sidecar.

### Added
- Read-only engine detection and extraction for RPG Maker MV, RPG Maker MZ, Unity (Mono), and Ren'Py (Unity IL2CPP is detected as unsupported).
- Per-project SQLite workspace with scene-ordered `occurrences` deduplicated into `translation_units`.
- Control-tag masking and validation before Stage 1 parallel Google Translate batches, with pause/cancel controls and re-translate support.
- Glossary workbench with offline name scanning, AI auto-detection, character pronoun presets, and global style rules.
- Stage 2 LLM post-editor supporting saved provider profiles, drag-and-drop model ordering, configurable lines per request, parallel requests, request delay, ETA progress bar, rollback snapshots, and automatic retry of failed units.
- Built-in 10-tool stdio MCP server for external AI agents.
- RPG Maker UI Assets workbench with offline decryption, folder rescanning, optional AI Vision scanning, Vision Overlay and Native Image Edit modes, manual editor with live local Pillow preview, row-by-row background blending, brush erasing, layer visibility, canvas scaling/padding, zoom/pan, 8-point resizing, arrow-key nudging, and batch draft apply.
- Safe deployment with staging, automatic baseline backups, idempotent re-patching, standalone ZIP export, clean uninstall, dialogue word-wrapping (`Loka_MessageWrap.js`), and optional default RPG Maker menu restoration (`Loka_DefaultMenu.js`).
- Unity (Mono) Doorstop/Harmony runtime plugin deployment, capture sync, and local HTTP live bridge.

### Fixed
- `Loka_MessageWrap.js` overflow handling for custom offset message frames (`NRP_MessageWindow`) via visible-width measurement, single-newline reflow, and font-size fallback.
- `Loka_MessageWrap.js` RPG Maker MZ `Window_Help` crash on Save/Help menus (`standardFontSize` removed in MZ) and MZ `createTextState`/`processAllText` drawing.
- Hidden RPG Maker-only Custom UI image overrides card on non-RPGM projects in Deploy tab, plus clear Unity empty state in UI Assets.
- Preserved original unpatched images in `Original`/`Compare`/`Extract PNG` views by reading from `backup/files/` when a patch is installed.
- Included AI `no_text` results under `Unscanned` until triaged manually so false negatives stay easy to review.
