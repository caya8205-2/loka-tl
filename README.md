<p align="center">
  <img src="desktop/src-tauri/icons/128x128@2x.png" width="84" height="84" alt="loka-tl app icon" />
</p>

<h1 align="center">loka-tl</h1>

<p align="center">
  Local game translation workbench for RPG Maker MV, RPG Maker MZ, Unity (Mono), and Ren'Py.<br />
  Detects the engine, masks control tags, batches Google Translate, and hands the database to an LLM or MCP agent for editing.
</p>

## Screenshots

![loka-tl Project tab showing engine detection, active RPG Maker MZ stats, and recent workspaces](desktop/public/Screenshot%202026-12-28%20093142.png)

*Project setup detects game folders read-only and tracks per-status translation counts.*

| Translations | Glossary |
| --- | --- |
| ![Translations tab with scene and status filters, MT vs AI diff view, and live tag check](desktop/public/Screenshot%202026-12-28%20093203.png) | ![Glossary tab with category filters, offline and AI scanning, and character pronoun presets](desktop/public/Screenshot%202026-12-28%20093315.png) |
| Filter by scene file or status, inspect diffs, check control tags live, and save manual edits. | Scan names offline or with AI, set pronouns for characters, and keep global style rules. |

| AI & MCP | Deploy |
| --- | --- |
| ![AI and MCP tab with Stage 1 Google Translate controls and Stage 2 lines per request, parallel workers, and request delay](desktop/public/Screenshot%202026-12-28%20095322.png) | ![Deploy tab with stage, apply, export ZIP, uninstall translation, default RPG Maker menu toggle, and custom UI image overrides](desktop/public/Screenshot%202026-12-28%20093338.png) |
| Set Stage 1 language and workers, configure Stage 2 lines per request, parallel calls, and delay, switch saved LLM profiles, and restore snapshots. | Stage output first, install with automatic backups, toggle default RPG Maker menus, link custom UI overrides, export a ZIP, or uninstall cleanly. |

| UI Assets (Gallery) | UI Assets (Compare & Editor) |
| --- | --- |
| ![UI Assets tab showing the full-width image gallery, status filter chips, selection mode, and quick triage actions](desktop/public/ui-assets-showcase.jpg) | ![UI Assets detail view comparing original Japanese button art against the rendered English draft alongside text region and AI edit controls](desktop/public/ui-assets-editor.png) |
| Browse images in a 6-column grid with `All`, `Unscanned`, `Skipped`, `Has text`, `Draft`, `Done`, and `Applied` filters, quick triage buttons, batch extraction, and AI scan/edit modals. | Compare original vs draft side by side, tweak text region boxes, alignment, size, background, and outline locally with 0 API calls, run Vision Overlay or Native Image Edit, and save as applied. |

![Stage 2 running in parallel with live chunk logs, MCP config, progress percentage, ETA, Pause, and Cancel](desktop/public/stage2-parallel-progress.png)

*Stage 2 running 2 parallel requests (`lines/req=35`, `delay=1s`) with live chunk logs, ready-to-copy MCP config, failed-unit retry indicator, and progress bar with ETA (`16% ~12m 3s`).*

## How it works

Machine translation on games breaks in two predictable ways: control codes get mangled (`\N[1]`, `\C[2]`, `{0}`, `<color=...>`, `[var]`), and sentences lose pronoun or name consistency because lines are translated out of order. `loka-tl` splits translation into four steps backed by one SQLite database per project:

1. Engine detection scans a game folder without modifying it. Extraction deduplicates identical strings into `translation_units` while preserving chronological scene order in `occurrences`, and masks engine control codes before anything leaves your machine.
2. Stage 1 sends masked batches to Google Translate's public endpoint in parallel with retries, checkpoints, and optional `--retranslate` when you change the target language.
3. You build a glossary through offline name scanning, AI auto-detection, or manual entries (character pronouns only apply to `character` entries; `rule` entries are always injected). Stage 2 then runs a built-in LLM post-editor (`OpenAI`, `OpenRouter`, `Gemini`, `Anthropic`, `Ollama`, `LM Studio`, or custom OpenAI-compatible endpoints) or lets an external AI agent connect over stdio MCP with 10 tools. Failed chunks and lines omitted from an LLM response are saved with status `failed` and retried automatically on the next run.
4. Deploy stages the patched output, installs it into the game folder while copying original files into `backup/`, exports a standalone ZIP, or restores the game folder from that backup.

## Supported engines

| Engine | Mode | Notes |
| --- | --- | --- |
| RPG Maker MV | `direct_patch` | Extracts `www/data/*.json`, writes patched JSON and `Loka_MessageWrap.js`. |
| RPG Maker MZ | `direct_patch` | Extracts `data/*.json` including `code 101` speaker names, writes patched JSON and `Loka_MessageWrap.js`. |
| Unity (Mono) | `runtime_plugin` | Pre-extracts text assets with optional `UnityPy` (including stripped TypeTree fallback), deploys a Doorstop and Harmony reflection plugin (`LokaUnityTranslator.dll` plus optional Roslyn fallback), syncs runtime captures, and serves a local HTTP live bridge. |
| Ren'Py | `direct_patch` | Reads `.rpy` and `.rpa` archives safely with a restricted unpickler, then writes non-destructive `game/tl/<lang>/loka_strings.rpy` and runtime hooks. |
| Unity (IL2CPP) | `runtime_plugin` | Windows x64 support via native `version.dll` proxy hooking runtime `il2cpp_*` exports (`TMP_Text`, `UI.Text`, `TextMesh`, `UIElements.TextElement`), compatible with encrypted `global-metadata.dat`, shared `Translator/` sync and live bridge. 32-bit x86 IL2CPP is reported as unsupported. |

## Getting started

The Python backend, CLI, HTTP API server, Google Translate batcher, LLM client, MCP server, live bridge, and RPG Maker / Ren'Py adapters use Python 3.11+ stdlib only. Optional dependencies cover Unity static extraction (`UnityPy`) and the legacy Qt desktop UI (`PySide6-Essentials`).

Install from the repo root (optional; you can also invoke `python -m loka` directly):

```powershell
pip install -e .
```

Open the workbench UI:

```powershell
# Opens the Tauri desktop binary if built, otherwise opens the React UI in your browser
loka ui

# Always open the React UI in your default browser
loka ui --browser

# Launch the legacy PySide6 desktop UI (requires PySide6-Essentials)
loka ui --qt
```

To build the native Tauri desktop binary yourself (requires Node.js and Rust):

```powershell
Set-Location desktop
npm install
npm run build
Set-Location ..
cargo build --manifest-path desktop/src-tauri/Cargo.toml --release --features custom-protocol
```

## CLI usage

RPG Maker MV, RPG Maker MZ, or Ren'Py workflow:

```powershell
# 1. Inspect engine metadata (read-only)
loka detect "C:\Path\To\Game"

# 2. Create a workspace DB and extract strings (defaults to workspace/<slug>-<target-lang>)
loka init "C:\Path\To\Game" --source-lang ja --target-lang en

# 3. Print counts by status
loka stats ".\workspace\<project-slug>"

# 4. Run Stage 1 Google Translate (resumable; add --retranslate after changing target language)
loka mtl ".\workspace\<project-slug>" --workers 4

# 5. Scan or edit glossary entries
loka glossary ".\workspace\<project-slug>" auto-detect --offline
loka glossary ".\workspace\<project-slug>" add "白水" "Hakusui" --category place
loka glossary ".\workspace\<project-slug>" list
loka glossary ".\workspace\<project-slug>" remove "白水"

# 6. Preview or run Stage 2 AI post-editing
loka ai-edit ".\workspace\<project-slug>" --provider ollama --model qwen2.5:14b --dry-run
loka ai-edit ".\workspace\<project-slug>" --provider gemini --model gemini-2.5-flash

# 7. List or restore revision snapshots
loka revision ".\workspace\<project-slug>" list
loka revision ".\workspace\<project-slug>" restore 1

# 8. Print global MCP client config or run the stdio MCP server
#    (omit project path for global multi-project mode, or pass a folder to pin one project)
loka mcp-config
loka mcp

#    Optional companion agent skill (for /loka-tl slash command): skills/loka-tl/SKILL.md

# 9. Apply patch to the game folder, export a ZIP, or restore the original files
loka apply ".\workspace\<project-slug>"
loka export ".\workspace\<project-slug>"
loka restore ".\workspace\<project-slug>"
```

Unity (Mono) workflow with the live HTTP bridge:

```powershell
loka init "C:\Path\To\UnityGame" --source-lang ja --target-lang en
loka apply ".\workspace\<project-slug>" --bridge-url http://127.0.0.1:17654
loka bridge ".\workspace\<project-slug>"
loka sync ".\workspace\<project-slug>"
```

## Project layout

```text
desktop/              React 19 + Vite + Tailwind + Hugeicons UI and Tauri v2 wrapper
loka/
├── core/             Models, tag masking, cancellable HTTP, SQLite store, backups, ZIP packager
├── adapters/         Engine detector and RPGM MV/MZ, Unity Mono, and Ren'Py adapters
├── bridge/           Local HTTP live runtime bridge for Unity plugins
├── translators/      Base translator interface and Google Translate batcher
├── ai/               Glossary matching, auto-detection, LLM providers, Stage 2 post-editor
├── mcp_server/       Stdio JSON-RPC 2.0 MCP server (10 tools)
├── server/           Local HTTP/JSON API server, job manager, and JSON settings store
├── ui/               Legacy PySide6 workbench (fallback via --qt)
├── cli/              argparse CLI (`loka`)
└── runtime_assets/   RPG Maker message-wrap JS and Doorstop/Harmony Unity Mono plugin + DLL
docs/                 Architecture notes and adapter authoring guide
tests/                Unit and end-to-end tests
```

## Backup and tag safety

- `apply` copies original files into `backup/` inside the project workspace, records `backup/manifest.json`, and tracks newly added files so `restore` returns the game folder to its original state.
- Subsequent `apply` runs read from the baseline backup when present, so re-patching does not double-patch already modified files.
- Translations whose masked control codes are broken during translation are marked `flagged` and skipped during patching.
- Stage 2 failures keep their Stage 1 Google Translate text in patches and retry automatically on the next AI post-edit run.
- `workspace/` and `*.db` files are ignored by `.gitignore` so local project databases stay out of version control.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md), and [ADAPTER_GUIDE.md](docs/ADAPTER_GUIDE.md) before adding a new engine adapter or changing core storage.

## License

[MIT](LICENSE)
