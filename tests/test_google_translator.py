import tempfile
import threading
import unittest
from pathlib import Path

from loka.core.db import ProjectDB
from loka.core.models import STATUS_FAILED, STATUS_FLAGGED, STATUS_MTL_DONE, ExtractedOccurrence
from loka.translators.google_public import GooglePublicTranslator, build_batches


class TestGoogleTranslator(unittest.TestCase):
    def test_build_batches_respects_count_and_url_limit(self) -> None:
        items = [f"短い文{i}" for i in range(30)]
        batches = build_batches(items, max_batch=14, max_url_chars=2800)
        self.assertEqual([len(b) for b in batches], [14, 14, 2])

        long_items = ["あ" * 200 for _ in range(4)]
        url_batches = build_batches(long_items, max_batch=14, max_url_chars=2000)
        self.assertEqual(len(url_batches), 4)

    def test_retry_fallback_and_tag_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ProjectDB(Path(tmp) / "project.db") as db:
                pid = db.create_or_update_project(name="Demo", game_path=tmp, engine_type="rpgm_mv")
                db.upsert_extracted(
                    pid,
                    [
                        ExtractedOccurrence(r"\N[1]は元気だ。", "Map001.json", "e1[0]", 0),
                        ExtractedOccurrence(r"\C[2]警告\C[0]", "Map001.json", "e1[1]", 1),
                        ExtractedOccurrence("失敗テスト", "Map001.json", "e1[2]", 2),
                    ],
                    engine_type="rpgm_mv",
                )

                calls = []

                def fake_transport(batch: list[str], sl: str, tl: str):
                    calls.append((list(batch), sl, tl))
                    # Fail multi-item batch to force single-item fallback.
                    if len(batch) > 1:
                        raise RuntimeError("HTTP 429")
                    text = batch[0]
                    if "失敗テスト" in text:
                        raise RuntimeError("persistent error")
                    if "元気" in text:
                        return [["[[T0]] is feeling great.", "ja"]]
                    # Intentionally drop [[T1]] to trigger flagged status.
                    return ["[[T0]] Warning"]

                translator = GooglePublicTranslator(
                    max_batch=10,
                    retries=2,
                    base_delay=0.0,
                    item_delay=0.0,
                    transport=fake_transport,
                    sleep_fn=lambda _: None,
                )
                summary = translator.translate_project(db, pid, workers=2)
                self.assertEqual(summary["total"], 3)
                self.assertEqual(summary["translated"], 1)
                self.assertEqual(summary["flagged"], 1)
                self.assertEqual(summary["failed"], 1)

                stats = db.get_stats(pid)
                self.assertEqual(stats["by_status"][STATUS_MTL_DONE], 1)
                self.assertEqual(stats["by_status"][STATUS_FLAGGED], 1)
                # Failed item is persisted as failed with error_note and excluded from effective map.
                self.assertEqual(stats["by_status"][STATUS_FAILED], 1)
                self.assertEqual(stats["by_status"]["pending"], 0)
                failed_units = db.list_units(pid, status=STATUS_FAILED)
                self.assertEqual(len(failed_units), 1)
                self.assertTrue(failed_units[0].error_note)

                eff = db.get_effective_map(pid)
                self.assertEqual(eff, {r"\N[1]は元気だ。": r"\N[1] is feeling great."})
                self.assertTrue(len(calls) >= 5)

                # Rerunning Stage 1 automatically retries Stage 1 failed units (empty mtl_text).
                retry_translator = GooglePublicTranslator(
                    max_batch=10,
                    retries=1,
                    base_delay=0.0,
                    item_delay=0.0,
                    transport=lambda batch, sl, tl: ["Failure test recovered"],
                    sleep_fn=lambda _: None,
                )
                retry_summary = retry_translator.translate_project(db, pid, workers=1)
                self.assertEqual(retry_summary["total"], 1)
                self.assertEqual(retry_summary["translated"], 1)
                stats_after = db.get_stats(pid)
                self.assertEqual(stats_after["by_status"][STATUS_FAILED], 0)
                self.assertEqual(stats_after["by_status"][STATUS_MTL_DONE], 2)
                recovered = db.get_units_by_ids(pid, [failed_units[0].id])[failed_units[0].id]
                self.assertEqual(recovered.error_note, "")
                self.assertEqual(recovered.mtl_text, "Failure test recovered")

    def test_cancel_event_stops_and_keeps_resumable_progress(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ProjectDB(Path(tmp) / "project.db") as db:
                pid = db.create_or_update_project(name="Demo", game_path=tmp, engine_type="rpgm_mv")
                db.upsert_extracted(
                    pid,
                    [ExtractedOccurrence(f"テスト{i}", "Map001.json", f"e[{i}]", i) for i in range(6)],
                    engine_type="rpgm_mv",
                )
                cancel_ev = threading.Event()

                def fake_transport(batch: list[str], sl: str, tl: str):
                    cancel_ev.set()
                    return [f"EN:{x}" for x in batch]

                translator = GooglePublicTranslator(
                    max_batch=2,
                    retries=1,
                    item_delay=0.0,
                    transport=fake_transport,
                    sleep_fn=lambda _: None,
                )
                summary = translator.translate_project(db, pid, workers=1, cancel_event=cancel_ev)
                self.assertTrue(summary["cancelled"])
                self.assertEqual(summary["translated"], 2)
                stats = db.get_stats(pid)
                self.assertEqual(stats["by_status"][STATUS_MTL_DONE], 2)
                self.assertEqual(stats["by_status"]["pending"], 4)

    def test_retranslate_overwrites_mtl_clears_stale_ai_and_keeps_manual(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ProjectDB(Path(tmp) / "project.db") as db:
                pid = db.create_or_update_project(
                    name="Demo",
                    game_path=tmp,
                    engine_type="rpgm_mv",
                    source_lang="ja",
                    target_lang="id",
                )
                db.upsert_extracted(
                    pid,
                    [
                        ExtractedOccurrence("こんにちは", "Map001.json", "e[0]", 0),
                        ExtractedOccurrence("ありがとう", "Map001.json", "e[1]", 1),
                    ],
                    engine_type="rpgm_mv",
                )
                units = db.get_pending_units(pid)
                db.save_mtl_results(
                    pid,
                    [
                        {"unit_id": units[0].id, "mtl_text": "Hello", "status": STATUS_MTL_DONE},
                        {"unit_id": units[1].id, "mtl_text": "Thanks", "status": STATUS_MTL_DONE},
                    ],
                )
                db.save_ai_edits(
                    pid,
                    [{"unit_id": units[0].id, "text": "Hello there!"}],
                    engine_type="rpgm_mv",
                )
                db.set_manual_edit(pid, units[1].id, "Terima kasih manual")

                translator = GooglePublicTranslator(
                    max_batch=10,
                    retries=1,
                    item_delay=0.0,
                    transport=lambda batch, sl, tl: [f"{tl.upper()}:{x}" for x in batch],
                    sleep_fn=lambda _: None,
                )

                skipped_summary = translator.translate_project(db, pid, workers=1, retranslate=False)
                self.assertEqual(skipped_summary["total"], 0)
                self.assertEqual(skipped_summary["skipped_already_translated"], 2)
                self.assertIsNone(skipped_summary["revision_id"])

                re_summary = translator.translate_project(db, pid, workers=1, retranslate=True)
                self.assertEqual(re_summary["total"], 1)
                self.assertEqual(re_summary["translated"], 1)
                self.assertIsNotNone(re_summary["revision_id"])

                revs = db.list_revisions(pid)
                self.assertEqual(len(revs), 1)
                self.assertTrue(revs[0]["label"].startswith("before-retranslate-"))

                refreshed = db.get_units_by_ids(pid, [units[0].id, units[1].id])
                self.assertEqual(refreshed[units[0].id].mtl_text, "ID:こんにちは")
                self.assertEqual(refreshed[units[0].id].ai_text, "")
                self.assertEqual(refreshed[units[0].id].status, STATUS_MTL_DONE)
                self.assertEqual(refreshed[units[1].id].final_text, "Terima kasih manual")

                eff = db.get_effective_map(pid)
                self.assertEqual(
                    eff,
                    {
                        "こんにちは": "ID:こんにちは",
                        "ありがとう": "Terima kasih manual",
                    },
                )


if __name__ == "__main__":
    unittest.main()
