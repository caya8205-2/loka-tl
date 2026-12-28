import tempfile
import unittest
from pathlib import Path

from loka.core.db import ProjectDB
from loka.core.models import (
    STATUS_AI_REVIEWED,
    STATUS_FLAGGED,
    STATUS_MANUAL_EDITED,
    STATUS_MTL_DONE,
    ExtractedOccurrence,
)


class TestProjectDB(unittest.TestCase):
    def test_dedup_occurrences_and_reextract_preserves_edits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "project.db"
            with ProjectDB(db_path) as db:
                pid = db.create_or_update_project(
                    name="Demo",
                    game_path=tmp,
                    engine_type="rpgm_mv",
                )
                occs = [
                    ExtractedOccurrence("こんにちは", "Map001.json", "e1[0]", 0, "dialog", "Alice"),
                    ExtractedOccurrence("ありがとう", "Map001.json", "e1[1]", 1, "dialog", "Bob"),
                    ExtractedOccurrence("こんにちは", "Map002.json", "e2[0]", 0, "dialog", "Alice"),
                ]
                stats1 = db.upsert_extracted(pid, occs, engine_type="rpgm_mv")
                self.assertEqual(stats1["total_occurrences"], 3)
                self.assertEqual(stats1["unique_units"], 2)
                self.assertEqual(stats1["new_units"], 2)

                pending = db.get_pending_units(pid)
                self.assertEqual(len(pending), 2)
                db.save_mtl_results(
                    pid,
                    [
                        {"unit_id": pending[0].id, "mtl_text": "Hello", "status": STATUS_MTL_DONE},
                        {"unit_id": pending[1].id, "mtl_text": "Thanks", "status": STATUS_FLAGGED, "error_note": "bad"},
                    ],
                )

                # Effective map excludes flagged units.
                eff = db.get_effective_map(pid)
                self.assertEqual(eff, {"こんにちは": "Hello"})

                # Re-extract adds 1 new string, keeps existing translations intact.
                occs2 = occs + [
                    ExtractedOccurrence("さようなら", "Map002.json", "e2[1]", 1, "dialog", "Bob"),
                ]
                stats2 = db.upsert_extracted(pid, occs2, engine_type="rpgm_mv")
                self.assertEqual(stats2["unique_units"], 3)
                self.assertEqual(stats2["new_units"], 1)
                self.assertEqual(db.get_effective_map(pid), {"こんにちは": "Hello"})

                # Scene batch keeps chronological order.
                batch = db.get_scene_batch(pid, "Map001.json")
                self.assertEqual([b["order_index"] for b in batch], [0, 1])
                self.assertEqual(batch[0]["speaker"], "Alice")

    def test_revisions_precedence_and_glossary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ProjectDB(Path(tmp) / "project.db") as db:
                pid = db.create_or_update_project(name="Demo", game_path=tmp, engine_type="rpgm_mv")
                db.upsert_extracted(
                    pid,
                    [ExtractedOccurrence("剣", "Items.json", "[1].name", 0, "db.items")],
                    engine_type="rpgm_mv",
                )
                unit = db.get_pending_units(pid)[0]
                db.save_mtl_results(
                    pid,
                    [{"unit_id": unit.id, "mtl_text": "Blade", "status": STATUS_MTL_DONE}],
                )
                rev_id = db.create_revision(pid, "before-ai")

                with db.conn:
                    db.conn.execute(
                        "UPDATE translation_units SET ai_text = ?, status = ? WHERE id = ?",
                        ("Sword", STATUS_AI_REVIEWED, unit.id),
                    )
                self.assertEqual(db.get_effective_map(pid)["剣"], "Sword")

                with db.conn:
                    db.conn.execute(
                        "UPDATE translation_units SET final_text = ?, status = ? WHERE id = ?",
                        ("Iron Sword", STATUS_MANUAL_EDITED, unit.id),
                    )
                self.assertEqual(db.get_effective_map(pid)["剣"], "Iron Sword")

                db.restore_revision(pid, rev_id)
                self.assertEqual(db.get_effective_map(pid)["剣"], "Blade")

                db.upsert_glossary(pid, "白水", "Hakusui", category="place", notes="Village name")
                db.upsert_glossary(pid, "白水", "Hakusui Village", category="place", notes="Updated")
                glossary = db.list_glossary(pid)
                self.assertEqual(len(glossary), 1)
                self.assertEqual(glossary[0].target_term, "Hakusui Village")

    def test_update_project_languages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ProjectDB(Path(tmp) / "project.db") as db:
                pid = db.create_or_update_project(
                    name="Demo",
                    game_path=tmp,
                    engine_type="rpgm_mv",
                    source_lang="ja",
                    target_lang="en",
                )
                updated = db.update_project_languages(pid, target_lang="id")
                self.assertEqual(updated["source_lang"], "ja")
                self.assertEqual(updated["target_lang"], "id")
                reloaded = db.get_project(pid)
                self.assertEqual(reloaded["source_lang"], "ja")
                self.assertEqual(reloaded["target_lang"], "id")


if __name__ == "__main__":
    unittest.main()
