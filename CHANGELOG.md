# Changelog

## v0.2.1

Fixes Windows in-app updater and installer file-lock errors on `loka-backend.exe`.

### Fixed
- Terminated the full `loka-backend.exe` process tree (`taskkill /PID <pid> /T /F`) on app exit and right before update installation so PyInstaller's child Python process is no longer left running as an orphan.
- Updated the in-app updater (`UpdateBanner`) to finish downloading first and terminate the backend immediately before launching the installer.
- Added NSIS `NSIS_HOOK_PREINSTALL` and `NSIS_HOOK_PREUNINSTALL` hooks (`desktop/src-tauri/nsis/hooks.nsh`) to stop any lingering `loka-backend.exe` process before overwriting or removing files (including upgrades from v0.1.0 and v0.2.0).

## v0.2.0

Adds 64-bit Unity (IL2CPP) runtime translation support, deeper offline Unity extraction, project management controls, Stage 2 re-translation, bundled `UnityPy` in release sidecars, and branded Windows NSIS installer assets.

### Added
- **Unity (IL2CPP x64) support:** native Rust `version.dll` proxy (`runtime_native/loka_il2cpp/`) hooking `il2cpp_init` / `il2cpp_runtime_invoke` on Unity's main thread (no BoehmGC off-thread crashes), translating `TMP_Text`, `UnityEngine.UI.Text`, `TextMesh`, and `TextElement`, plus live main-thread UI refresh for newly resolved online/bridge lines.
- **Encrypted AssetBundle dumper (Unity IL2CPP):** opt-in Deploy toggle (`Capture decrypted AssetBundles on launch`) and CLI `--dump-bundles` flag hooking `AssetBundle.LoadFromMemory*` and `LoadFromStream*` to dump decrypted `UnityFS` bundles into `Translator/dumped_bundles/` for one-shot extraction via `Import new text found while playing`.
- **Upgraded offline Unity static extractor:** scans `globalgamemanagers.assets`, unencrypted AssetBundles/Addressables, unencrypted IL2CPP `global-metadata.dat` `StringLiteral` tables, Mono `Assembly-CSharp.dll` `#US` strings, and `.xml` / `.tsv` / `.yaml` files in `StreamingAssets`, now bundled with `UnityPy` inside the release sidecar.
- **Project management:** `Edit` (rename project and relink game folder with engine-mismatch warning) and 2-option `Delete` (remove from Recent list only or delete workspace folder permanently, with installed-patch warning) in the Project tab.
- **Stage 2 re-translate toggle:** `Re-translate existing lines (overwrite AI edits)` option in AI & MCP and CLI `--retranslate` (creates a rollback snapshot and preserves manual edits).
- **Branded Windows NSIS installer:** custom `loka` icon, header BMP, and sidebar BMP configured in `tauri.conf.json`.

### Fixed
- Handled vertical TMP `<rotate=...>` / `<voffset=...>` tags, character-by-character `tmp.text += ...` typewriters, and full-width vs half-width alphanumeric mismatches (`４０`/`６０`/`ＮＧ`) in the IL2CPP proxy.
- Skipped `UnityCrashHandler64.exe` during `version.dll` bootstrap so `Translator/translator.log` is not overwritten on exit.
- Filtered TMP kinsoku line-breaking tables, save/asset paths (`.es3`, `.sav`), binary `TextAsset` fonts, and per-character `<rotate=90>` typewriter fragments during Unity extraction and runtime sync, while keeping short punctuated dialogue lines intact.
- Stopped publishing raw `.sig` files alongside installers in GitHub Release assets (signatures stay embedded in `latest.json` for the in-app updater).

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
