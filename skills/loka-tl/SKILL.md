---
name: loka-tl
description: Translate and review game localization projects via the loka-tl MCP server (global multi-project mode, glossary, scene batches, revisions, and RPG Maker UI image overrides).
---

# loka-tl MCP Workflow

Use the `loka-tl` MCP server tools to inspect, translate, post-edit, and manage game localization projects.

## 1. Check or Switch Project
- Call `list_projects` to see available projects (and which one is active). Pass `workspace_dir` if scanning another folder.
- Call `select_project` with a project name, folder slug, full path containing `project.db`, or `"auto"` (follows the latest project opened in `loka`).
- Call `get_project_status` to check engine type, languages (`source_lang` -> `target_lang`), `project_dir`, and translation counts.

## 2. Read Glossary & Context Files
- Call `glossary_list` before editing lines so character names, pronouns, and style rules stay consistent.
- Use `glossary_upsert` when adding or fixing recurring terms/names/pronouns.
- Call `list_context_files` to see scene/data files and their status breakdown.

## 3. Safe Editing Workflow
- Before large bulk edits, call `create_revision` with a descriptive label (can roll back with `list_revisions` / `restore_revision`).
- Fetch dialogue in chronological order with `fetch_scene_batch` (use `context_window` and `only_status` as needed), or target specific lines with `search_units`.
- Submit revisions via `submit_ai_edits`:
  - Keep `strict_tags: true` so damaged control codes (`\N[1]`, `\C[2]`, `{0}`, `<color=...>`, etc.) are rejected for self-correction.
  - Leave `overwrite_manual: false` unless the user explicitly asks to overwrite manual edits.
- If any entries are rejected in `submit_ai_edits`, fix the tags and resubmit only those units.

## 4. UI Image Overrides (RPG Maker MV / MZ)
- Use `list_ui_images` to browse candidate UI assets and see existing overrides.
- Use `prepare_ui_image` to export a decrypted PNG copy into `workspace/ui_inspect/`.
- After editing the image, use `save_image_override` to save (and auto re-encrypt) it into `workspace/overrides/`.
- Use `list_overrides` / `remove_override` to inspect or remove overrides.

## Rules
- Never modify original game files directly; always go through `loka-tl` MCP tools.
- Confirm with the user before overwriting manual edits or restoring an older revision.
