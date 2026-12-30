"""SQLite project store separating deduplicated units from scene occurrences."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from loka.core.masking import mask_tags, validate_unmasked_tags
from loka.core.models import (
    STATUS_AI_REVIEWED,
    STATUS_FAILED,
    STATUS_FLAGGED,
    STATUS_MANUAL_EDITED,
    STATUS_MTL_DONE,
    STATUS_PENDING,
    ExtractedOccurrence,
    GlossaryEntry,
    TranslationUnit,
)
from loka.core.text import hash_source, normalize_source

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    game_path TEXT NOT NULL UNIQUE,
    engine_type TEXT NOT NULL,
    source_lang TEXT NOT NULL DEFAULT 'ja',
    target_lang TEXT NOT NULL DEFAULT 'en',
    mode TEXT NOT NULL DEFAULT 'direct_patch',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS translation_units (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    source_hash TEXT NOT NULL,
    source_text TEXT NOT NULL,
    masked_source TEXT NOT NULL,
    tags_json TEXT NOT NULL DEFAULT '[]',
    mtl_text TEXT NOT NULL DEFAULT '',
    ai_text TEXT NOT NULL DEFAULT '',
    final_text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    error_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(project_id, source_hash),
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS occurrences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    unit_id INTEGER NOT NULL,
    context_file TEXT NOT NULL,
    context_key TEXT NOT NULL,
    speaker TEXT NOT NULL DEFAULT '',
    order_index INTEGER NOT NULL,
    category TEXT NOT NULL DEFAULT 'dialog',
    raw_text TEXT NOT NULL,
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE,
    FOREIGN KEY(unit_id) REFERENCES translation_units(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_occurrences_scene
    ON occurrences(project_id, context_file, order_index);

CREATE INDEX IF NOT EXISTS idx_occurrences_unit
    ON occurrences(project_id, unit_id);

CREATE TABLE IF NOT EXISTS revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    label TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    unit_count INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS glossary (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    source_term TEXT NOT NULL,
    target_term TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'term',
    pronoun TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(project_id, source_term),
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS backups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    backup_dir TEXT NOT NULL,
    manifest_path TEXT NOT NULL,
    file_count INTEGER NOT NULL DEFAULT 0,
    added_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
);
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row_to_unit(row: sqlite3.Row) -> TranslationUnit:
    return TranslationUnit(
        id=row["id"],
        project_id=row["project_id"],
        source_hash=row["source_hash"],
        source_text=row["source_text"],
        masked_source=row["masked_source"],
        tags=json.loads(row["tags_json"] or "[]"),
        mtl_text=row["mtl_text"],
        ai_text=row["ai_text"],
        final_text=row["final_text"],
        status=row["status"],
        error_note=row["error_note"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_glossary(row: sqlite3.Row) -> GlossaryEntry:
    return GlossaryEntry(
        id=row["id"],
        project_id=row["project_id"],
        source_term=row["source_term"],
        target_term=row["target_term"],
        category=row["category"],
        pronoun=row["pronoun"],
        notes=row["notes"],
    )


class ProjectDB:
    """SQLite storage wrapper for a single workspace database."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA foreign_keys = ON")

    def __enter__(self) -> ProjectDB:
        self.init_schema()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        self.conn.close()

    def init_schema(self) -> None:
        self.conn.executescript(_SCHEMA_SQL)
        self.conn.commit()

    def create_or_update_project(
        self,
        *,
        name: str,
        game_path: str | Path,
        engine_type: str,
        source_lang: str = "ja",
        target_lang: str = "en",
        mode: str = "direct_patch",
    ) -> int:
        now = _utc_now()
        norm_path = str(Path(game_path).resolve())
        existing = self.conn.execute(
            "SELECT id FROM projects WHERE game_path = ?",
            (norm_path,),
        ).fetchone()
        if existing:
            pid = int(existing["id"])
            self.conn.execute(
                """
                UPDATE projects
                   SET name = ?, engine_type = ?, source_lang = ?, target_lang = ?,
                       mode = ?, updated_at = ?
                 WHERE id = ?
                """,
                (name, engine_type, source_lang, target_lang, mode, now, pid),
            )
            self.conn.commit()
            return pid

        cur = self.conn.execute(
            """
            INSERT INTO projects (name, game_path, engine_type, source_lang, target_lang, mode, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (name, norm_path, engine_type, source_lang, target_lang, mode, now, now),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def get_project(self, project_id: int | None = None) -> dict[str, Any]:
        if project_id is None:
            row = self.conn.execute("SELECT * FROM projects ORDER BY id ASC LIMIT 1").fetchone()
        else:
            row = self.conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not row:
            raise KeyError(f"Project not found: {project_id}")
        return dict(row)

    def update_project_languages(
        self,
        project_id: int,
        *,
        source_lang: str | None = None,
        target_lang: str | None = None,
    ) -> dict[str, Any]:
        """Update source and/or target language codes for an existing project."""
        current = self.get_project(project_id)
        new_src = source_lang if source_lang is not None else current["source_lang"]
        new_tgt = target_lang if target_lang is not None else current["target_lang"]
        with self.conn:
            self.conn.execute(
                """
                UPDATE projects
                   SET source_lang = ?, target_lang = ?, updated_at = ?
                 WHERE id = ?
                """,
                (new_src, new_tgt, _utc_now(), project_id),
            )
        return self.get_project(project_id)

    def update_project_metadata(
        self,
        project_id: int,
        *,
        name: str | None = None,
        game_path: str | Path | None = None,
    ) -> dict[str, Any]:
        """Update display name and/or linked game directory for an existing project."""
        current = self.get_project(project_id)
        new_name = current["name"]
        if name is not None:
            cleaned = str(name).strip()
            if not cleaned:
                raise ValueError("Project name cannot be empty.")
            new_name = cleaned
        new_path = current["game_path"]
        if game_path is not None:
            cleaned_path = str(game_path).strip()
            if not cleaned_path:
                raise ValueError("Game folder path cannot be empty.")
            new_path = str(Path(cleaned_path).resolve())
        with self.conn:
            self.conn.execute(
                """
                UPDATE projects
                   SET name = ?, game_path = ?, updated_at = ?
                 WHERE id = ?
                """,
                (new_name, new_path, _utc_now(), project_id),
            )
        return self.get_project(project_id)

    def upsert_extracted(
        self,
        project_id: int,
        occurrences: Iterable[ExtractedOccurrence],
        engine_type: str = "generic",
    ) -> dict[str, int]:
        """Insert unique units (preserving existing translations) and refresh occurrences."""
        now = _utc_now()
        occ_list = list(occurrences)
        existing_rows = self.conn.execute(
            "SELECT id, source_hash FROM translation_units WHERE project_id = ?",
            (project_id,),
        ).fetchall()
        hash_to_id: dict[str, int] = {r["source_hash"]: int(r["id"]) for r in existing_rows}

        new_units = 0
        occ_rows: list[tuple[Any, ...]] = []
        with self.conn:
            for occ in occ_list:
                norm_src = normalize_source(occ.source_text)
                src_hash = hash_source(norm_src)
                unit_id = hash_to_id.get(src_hash)
                if unit_id is None:
                    masked = mask_tags(norm_src, engine=engine_type)
                    cur = self.conn.execute(
                        """
                        INSERT INTO translation_units
                            (project_id, source_hash, source_text, masked_source, tags_json, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            project_id,
                            src_hash,
                            norm_src,
                            masked.masked,
                            json.dumps(masked.tokens, ensure_ascii=False),
                            now,
                            now,
                        ),
                    )
                    unit_id = int(cur.lastrowid)
                    hash_to_id[src_hash] = unit_id
                    new_units += 1

                occ_rows.append(
                    (
                        project_id,
                        unit_id,
                        occ.context_file,
                        occ.context_key,
                        occ.speaker,
                        occ.order_index,
                        occ.category,
                        occ.raw_text,
                    )
                )

            self.conn.execute("DELETE FROM occurrences WHERE project_id = ?", (project_id,))
            if occ_rows:
                self.conn.executemany(
                    """
                    INSERT INTO occurrences
                        (project_id, unit_id, context_file, context_key, speaker, order_index, category, raw_text)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    occ_rows,
                )
            self.conn.execute(
                "UPDATE projects SET updated_at = ? WHERE id = ?",
                (now, project_id),
            )

        return {
            "total_occurrences": len(occ_rows),
            "unique_units": len(hash_to_id),
            "new_units": new_units,
        }

    def get_pending_units(
        self,
        project_id: int,
        limit: int | None = None,
    ) -> list[TranslationUnit]:
        sql = "SELECT * FROM translation_units WHERE project_id = ? AND status = ? ORDER BY id ASC"
        params: list[Any] = [project_id, STATUS_PENDING]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        rows = self.conn.execute(sql, params).fetchall()
        return [_row_to_unit(r) for r in rows]

    def get_units_for_mtl(
        self,
        project_id: int,
        *,
        retranslate: bool = False,
        limit: int | None = None,
    ) -> list[TranslationUnit]:
        """Return units eligible for Stage 1 MTL (skips manual edits when re-translating)."""
        if not retranslate:
            sql = (
                "SELECT * FROM translation_units "
                "WHERE project_id = ? AND (status = ? OR (status = ? AND mtl_text = '')) "
                "ORDER BY id ASC"
            )
            params: list[Any] = [project_id, STATUS_PENDING, STATUS_FAILED]
            if limit is not None:
                sql += " LIMIT ?"
                params.append(int(limit))
            rows = self.conn.execute(sql, params).fetchall()
            return [_row_to_unit(r) for r in rows]
        sql = "SELECT * FROM translation_units WHERE project_id = ? AND status != ? ORDER BY id ASC"
        params = [project_id, STATUS_MANUAL_EDITED]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        rows = self.conn.execute(sql, params).fetchall()
        return [_row_to_unit(r) for r in rows]

    def mark_units_failed(
        self,
        project_id: int,
        unit_ids: Iterable[int],
        error_note: str,
    ) -> int:
        """Mark units as failed with an error note, preserving existing texts and manual edits."""
        ids = sorted({int(uid) for uid in unit_ids})
        if not ids:
            return 0
        now = _utc_now()
        note = str(error_note)
        updated = 0
        with self.conn:
            for uid in ids:
                cur = self.conn.execute(
                    """
                    UPDATE translation_units
                       SET status = ?, error_note = ?, updated_at = ?
                     WHERE project_id = ? AND id = ? AND status != ?
                    """,
                    (STATUS_FAILED, note, now, project_id, uid, STATUS_MANUAL_EDITED),
                )
                updated += cur.rowcount
        return updated

    def save_mtl_results(
        self,
        project_id: int,
        rows: Iterable[Mapping[str, Any]],
        *,
        clear_ai: bool = False,
    ) -> int:
        """Persist Stage 1 MTL outputs for units in *project_id*."""
        now = _utc_now()
        updates = []
        for row in rows:
            updates.append(
                (
                    str(row.get("mtl_text", "")),
                    str(row.get("status", STATUS_MTL_DONE)),
                    str(row.get("error_note", "")),
                    now,
                    project_id,
                    int(row["unit_id"]),
                )
            )
        if not updates:
            return 0
        sql = (
            """
            UPDATE translation_units
               SET mtl_text = ?, ai_text = '', status = ?, error_note = ?, updated_at = ?
             WHERE project_id = ? AND id = ?
            """
            if clear_ai
            else """
            UPDATE translation_units
               SET mtl_text = ?, status = ?, error_note = ?, updated_at = ?
             WHERE project_id = ? AND id = ?
            """
        )
        with self.conn:
            self.conn.executemany(sql, updates)
        return len(updates)

    def get_effective_map(self, project_id: int) -> dict[str, str]:
        """Return `{normalized_source: best_translation}`, skipping flagged/empty entries."""
        rows = self.conn.execute(
            """
            SELECT source_text, mtl_text, ai_text, final_text, status
              FROM translation_units
             WHERE project_id = ? AND status != ?
            """,
            (project_id, STATUS_FLAGGED),
        ).fetchall()
        result: dict[str, str] = {}
        for r in rows:
            for col in ("final_text", "ai_text", "mtl_text"):
                val = r[col]
                if val:
                    result[r["source_text"]] = val
                    break
        return result

    def list_context_files(self, project_id: int) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT context_file, COUNT(*) AS occurrence_count
              FROM occurrences
             WHERE project_id = ?
             GROUP BY context_file
             ORDER BY context_file ASC
            """,
            (project_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_scene_batch(
        self,
        project_id: int,
        context_file: str,
        offset: int = 0,
        limit: int = 40,
    ) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT o.id AS occurrence_id, o.unit_id, o.context_file, o.context_key,
                   o.speaker, o.order_index, o.category, o.raw_text,
                   u.source_text, u.masked_source, u.tags_json,
                   u.mtl_text, u.ai_text, u.final_text, u.status, u.error_note
              FROM occurrences o
              JOIN translation_units u ON u.id = o.unit_id
             WHERE o.project_id = ? AND o.context_file = ?
             ORDER BY o.order_index ASC, o.id ASC
             LIMIT ? OFFSET ?
            """,
            (project_id, context_file, int(limit), int(offset)),
        ).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            d["tags"] = json.loads(d.pop("tags_json") or "[]")
            items.append(d)
        return items

    def get_stats(self, project_id: int) -> dict[str, Any]:
        status_rows = self.conn.execute(
            """
            SELECT status, COUNT(*) AS cnt
              FROM translation_units
             WHERE project_id = ?
             GROUP BY status
            """,
            (project_id,),
        ).fetchall()
        by_status = {
            STATUS_PENDING: 0,
            STATUS_MTL_DONE: 0,
            STATUS_AI_REVIEWED: 0,
            STATUS_MANUAL_EDITED: 0,
            STATUS_FLAGGED: 0,
            STATUS_FAILED: 0,
        }
        for r in status_rows:
            by_status[r["status"]] = int(r["cnt"])
        unique_units = sum(by_status.values())
        occ_count = int(
            self.conn.execute(
                "SELECT COUNT(*) FROM occurrences WHERE project_id = ?",
                (project_id,),
            ).fetchone()[0]
        )
        glossary_count = int(
            self.conn.execute(
                "SELECT COUNT(*) FROM glossary WHERE project_id = ?",
                (project_id,),
            ).fetchone()[0]
        )
        revision_count = int(
            self.conn.execute(
                "SELECT COUNT(*) FROM revisions WHERE project_id = ?",
                (project_id,),
            ).fetchone()[0]
        )
        return {
            "unique_units": unique_units,
            "occurrences": occ_count,
            "glossary_entries": glossary_count,
            "revisions": revision_count,
            "by_status": by_status,
        }

    def create_revision(self, project_id: int, label: str) -> int:
        rows = self.conn.execute(
            """
            SELECT source_hash, mtl_text, ai_text, final_text, status, error_note
              FROM translation_units
             WHERE project_id = ?
             ORDER BY id ASC
            """,
            (project_id,),
        ).fetchall()
        snapshot = [dict(r) for r in rows]
        now = _utc_now()
        cur = self.conn.execute(
            """
            INSERT INTO revisions (project_id, label, snapshot_json, unit_count, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (project_id, label, json.dumps(snapshot, ensure_ascii=False), len(snapshot), now),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def restore_revision(self, project_id: int, revision_id: int) -> int:
        row = self.conn.execute(
            "SELECT snapshot_json FROM revisions WHERE project_id = ? AND id = ?",
            (project_id, revision_id),
        ).fetchone()
        if not row:
            raise KeyError(f"Revision {revision_id} not found for project {project_id}")
        snapshot = json.loads(row["snapshot_json"])
        now = _utc_now()
        params = [
            (
                item["mtl_text"],
                item["ai_text"],
                item["final_text"],
                item["status"],
                item["error_note"],
                now,
                project_id,
                item["source_hash"],
            )
            for item in snapshot
        ]
        with self.conn:
            self.conn.executemany(
                """
                UPDATE translation_units
                   SET mtl_text = ?, ai_text = ?, final_text = ?, status = ?, error_note = ?, updated_at = ?
                 WHERE project_id = ? AND source_hash = ?
                """,
                params,
            )
        return len(params)

    def list_revisions(self, project_id: int) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT id, project_id, label, unit_count, created_at
              FROM revisions
             WHERE project_id = ?
             ORDER BY id DESC
            """,
            (project_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def upsert_glossary(
        self,
        project_id: int,
        source_term: str,
        target_term: str,
        category: str = "term",
        pronoun: str = "",
        notes: str = "",
    ) -> int:
        now = _utc_now()
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO glossary (project_id, source_term, target_term, category, pronoun, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id, source_term) DO UPDATE SET
                    target_term = excluded.target_term,
                    category = excluded.category,
                    pronoun = excluded.pronoun,
                    notes = excluded.notes,
                    updated_at = excluded.updated_at
                """,
                (project_id, source_term, target_term, category, pronoun, notes, now),
            )
        row = self.conn.execute(
            "SELECT id FROM glossary WHERE project_id = ? AND source_term = ?",
            (project_id, source_term),
        ).fetchone()
        return int(row["id"])

    def list_glossary(self, project_id: int) -> list[GlossaryEntry]:
        rows = self.conn.execute(
            "SELECT * FROM glossary WHERE project_id = ? ORDER BY category ASC, source_term ASC",
            (project_id,),
        ).fetchall()
        return [_row_to_glossary(r) for r in rows]

    def record_backup(
        self,
        project_id: int,
        backup_dir: str | Path,
        manifest_path: str | Path,
        file_count: int,
        added_count: int,
    ) -> int:
        now = _utc_now()
        cur = self.conn.execute(
            """
            INSERT INTO backups (project_id, backup_dir, manifest_path, file_count, added_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (project_id, str(backup_dir), str(manifest_path), file_count, added_count, now),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def get_latest_backup(self, project_id: int) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM backups WHERE project_id = ? ORDER BY id DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        return dict(row) if row else None

    def get_units_by_ids(
        self,
        project_id: int,
        unit_ids: Iterable[int],
    ) -> dict[int, TranslationUnit]:
        ids = sorted({int(uid) for uid in unit_ids})
        if not ids:
            return {}
        result: dict[int, TranslationUnit] = {}
        # Chunk to stay safely below SQLite's variable limit.
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = self.conn.execute(
                f"SELECT * FROM translation_units WHERE project_id = ? AND id IN ({placeholders})",
                [project_id, *chunk],
            ).fetchall()
            for r in rows:
                unit = _row_to_unit(r)
                result[unit.id] = unit
        return result

    def list_units(
        self,
        project_id: int,
        *,
        status: str | None = None,
        search: str | None = None,
        context_file: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[TranslationUnit]:
        where = ["u.project_id = ?"]
        params: list[Any] = [project_id]
        join = ""
        distinct = ""

        if context_file:
            join = "JOIN occurrences o ON o.unit_id = u.id AND o.project_id = u.project_id"
            where.append("o.context_file = ?")
            params.append(context_file)
            distinct = "DISTINCT "
        if status:
            where.append("u.status = ?")
            params.append(status)
        if search:
            like = f"%{search}%"
            where.append("(u.source_text LIKE ? OR u.mtl_text LIKE ? OR u.ai_text LIKE ? OR u.final_text LIKE ?)")
            params.extend([like, like, like, like])

        sql = (
            f"SELECT {distinct}u.* FROM translation_units u {join} "
            f"WHERE {' AND '.join(where)} "
            "ORDER BY u.id ASC LIMIT ? OFFSET ?"
        )
        params.extend([int(limit), int(offset)])
        rows = self.conn.execute(sql, params).fetchall()
        return [_row_to_unit(r) for r in rows]

    def get_context_files_summary(self, project_id: int) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT o.context_file,
                   COUNT(*) AS occurrence_count,
                   COUNT(DISTINCT o.unit_id) AS unique_units,
                   COUNT(DISTINCT CASE WHEN u.status = ? THEN u.id END) AS pending_count,
                   COUNT(DISTINCT CASE WHEN u.status = ? THEN u.id END) AS mtl_done_count,
                   COUNT(DISTINCT CASE WHEN u.status = ? THEN u.id END) AS ai_reviewed_count,
                   COUNT(DISTINCT CASE WHEN u.status = ? THEN u.id END) AS flagged_count,
                   COUNT(DISTINCT CASE WHEN u.status = ? THEN u.id END) AS failed_count
              FROM occurrences o
              JOIN translation_units u ON u.id = o.unit_id
             WHERE o.project_id = ?
             GROUP BY o.context_file
             ORDER BY o.context_file ASC
            """,
            (
                STATUS_PENDING,
                STATUS_MTL_DONE,
                STATUS_AI_REVIEWED,
                STATUS_FLAGGED,
                STATUS_FAILED,
                project_id,
            ),
        ).fetchall()
        return [dict(r) for r in rows]

    def save_ai_edits(
        self,
        project_id: int,
        edits: Iterable[Mapping[str, Any]],
        *,
        engine_type: str,
        strict_tags: bool = True,
        overwrite_manual: bool = False,
    ) -> dict[str, Any]:
        """Validate and persist AI post-edit outputs.

        When `strict_tags=True`, edits with tag errors are rejected without modifying the DB
        so external agents can self-correct. When `strict_tags=False`, damaged edits are
        stored and marked `flagged` with their exact `error_note`.
        """
        edit_list = list(edits)
        if not edit_list:
            return {
                "updated": 0,
                "flagged": 0,
                "rejected": [],
                "skipped": [],
                "skipped_manual": [],
            }

        target_ids = [int(e["unit_id"]) for e in edit_list]
        units = self.get_units_by_ids(project_id, target_ids)
        now = _utc_now()

        updated = 0
        flagged = 0
        rejected: list[dict[str, Any]] = []
        skipped: list[int] = []
        skipped_manual: list[int] = []
        sql_updates: list[tuple[Any, ...]] = []

        for item in edit_list:
            uid = int(item["unit_id"])
            new_text = str(item.get("text", ""))
            unit = units.get(uid)
            if unit is None:
                skipped.append(uid)
                continue
            if unit.status == STATUS_MANUAL_EDITED and not overwrite_manual:
                skipped_manual.append(uid)
                continue

            errors = validate_unmasked_tags(new_text, unit.tags, engine=engine_type)
            if errors:
                if strict_tags:
                    rejected.append({"unit_id": uid, "errors": errors})
                    continue
                sql_updates.append((new_text, STATUS_FLAGGED, "; ".join(errors), now, project_id, uid))
                flagged += 1
            else:
                sql_updates.append((new_text, STATUS_AI_REVIEWED, "", now, project_id, uid))
                updated += 1

        if sql_updates:
            with self.conn:
                self.conn.executemany(
                    """
                    UPDATE translation_units
                       SET ai_text = ?, status = ?, error_note = ?, updated_at = ?
                     WHERE project_id = ? AND id = ?
                    """,
                    sql_updates,
                )

        return {
            "updated": updated,
            "flagged": flagged,
            "rejected": rejected,
            "skipped": skipped,
            "skipped_manual": skipped_manual,
        }

    def set_manual_edit(self, project_id: int, unit_id: int, final_text: str) -> None:
        now = _utc_now()
        with self.conn:
            cur = self.conn.execute(
                """
                UPDATE translation_units
                   SET final_text = ?, status = ?, error_note = '', updated_at = ?
                 WHERE project_id = ? AND id = ?
                """,
                (final_text, STATUS_MANUAL_EDITED, now, project_id, int(unit_id)),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Translation unit {unit_id} not found for project {project_id}")

    def delete_glossary(self, project_id: int, source_term: str) -> bool:
        with self.conn:
            cur = self.conn.execute(
                "DELETE FROM glossary WHERE project_id = ? AND source_term = ?",
                (project_id, source_term),
            )
        return cur.rowcount > 0

    def add_runtime_occurrences(
        self,
        project_id: int,
        occurrences: Iterable[ExtractedOccurrence],
        engine_type: str = "unity_mono",
    ) -> dict[str, int]:
        """Append new runtime strings without removing previously extracted occurrences."""
        now = _utc_now()
        occ_list = list(occurrences)
        existing_units = self.conn.execute(
            "SELECT id, source_hash FROM translation_units WHERE project_id = ?",
            (project_id,),
        ).fetchall()
        hash_to_id: dict[str, int] = {r["source_hash"]: int(r["id"]) for r in existing_units}

        existing_occ_keys = {
            (r["context_file"], int(r["unit_id"]))
            for r in self.conn.execute(
                "SELECT context_file, unit_id FROM occurrences WHERE project_id = ?",
                (project_id,),
            ).fetchall()
        }
        next_order_rows = self.conn.execute(
            """
            SELECT context_file, COALESCE(MAX(order_index), -1) + 1 AS next_idx
              FROM occurrences
             WHERE project_id = ?
             GROUP BY context_file
            """,
            (project_id,),
        ).fetchall()
        next_order: dict[str, int] = {r["context_file"]: int(r["next_idx"]) for r in next_order_rows}

        added_units = 0
        added_occurrences = 0
        with self.conn:
            for occ in occ_list:
                norm_src = normalize_source(occ.source_text)
                src_hash = hash_source(norm_src)
                unit_id = hash_to_id.get(src_hash)
                if unit_id is None:
                    masked = mask_tags(norm_src, engine=engine_type)
                    cur = self.conn.execute(
                        """
                        INSERT INTO translation_units
                            (project_id, source_hash, source_text, masked_source, tags_json, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            project_id,
                            src_hash,
                            norm_src,
                            masked.masked,
                            json.dumps(masked.tokens, ensure_ascii=False),
                            now,
                            now,
                        ),
                    )
                    unit_id = int(cur.lastrowid)
                    hash_to_id[src_hash] = unit_id
                    added_units += 1

                key = (occ.context_file, unit_id)
                if key not in existing_occ_keys:
                    order_idx = next_order.get(occ.context_file, 0)
                    next_order[occ.context_file] = order_idx + 1
                    self.conn.execute(
                        """
                        INSERT INTO occurrences
                            (project_id, unit_id, context_file, context_key, speaker, order_index, category, raw_text)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            project_id,
                            unit_id,
                            occ.context_file,
                            occ.context_key or f"runtime[{order_idx}]",
                            occ.speaker,
                            order_idx,
                            occ.category,
                            occ.raw_text,
                        ),
                    )
                    existing_occ_keys.add(key)
                    added_occurrences += 1

            if added_units or added_occurrences:
                self.conn.execute(
                    "UPDATE projects SET updated_at = ? WHERE id = ?",
                    (now, project_id),
                )

        return {
            "added_units": added_units,
            "added_occurrences": added_occurrences,
            "total_units": len(hash_to_id),
        }
