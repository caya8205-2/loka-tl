import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from loka.ai.glossary import format_glossary_prompt, match_glossary_for_batch
from loka.ai.glossary_extractor import extract_glossary_offline, extract_glossary_with_llm
from loka.ai.post_editor import AiPostEditor
from loka.ai.providers import LlmClient, LlmConfig, extract_json_object
from loka.core.db import ProjectDB
from loka.core.http import RequestCancelledError
from loka.core.models import (
    STATUS_AI_REVIEWED,
    STATUS_FAILED,
    STATUS_FLAGGED,
    STATUS_MANUAL_EDITED,
    STATUS_MTL_DONE,
    ExtractedOccurrence,
    GlossaryEntry,
)


class TestAiPostEditor(unittest.TestCase):
    def test_glossary_matching_and_formatting(self) -> None:
        glossary = [
            GlossaryEntry(1, 1, "rule", "Keep honorifics minimal", category="rule"),
            GlossaryEntry(2, 1, "アリス", "Alice", category="character", pronoun="she/her", notes="MC"),
            GlossaryEntry(3, 1, "ボブ", "Bob", category="character", pronoun="he/him"),
            GlossaryEntry(4, 1, "白水", "Hakusui", category="place"),
        ]
        matched = match_glossary_for_batch(glossary, ["白水へ向かう"], speakers=["Alice"])
        terms = [g.source_term for g in matched]
        self.assertIn("rule", terms)
        self.assertIn("アリス", terms)
        self.assertIn("白水", terms)
        self.assertNotIn("ボブ", terms)

        rendered = format_glossary_prompt(matched)
        self.assertIn("pronoun: she/her", rendered)
        self.assertIn("Hakusui", rendered)

    def test_llm_client_wire_formats_and_fence_stripping(self) -> None:
        seen: list[tuple[str, dict[str, str], dict[str, Any]]] = []

        def fake_http(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
            seen.append((url, headers, payload))
            if "generativelanguage.googleapis.com" in url:
                return {"candidates": [{"content": {"parts": [{"text": '```json\n{"edits": []}\n```'}]}}]}
            if "api.anthropic.com" in url:
                return {"content": [{"type": "text", "text": '{"edits": []}'}]}
            return {"choices": [{"message": {"content": '{"edits": []}'}}]}

        # Local ollama works without API key and omits Authorization header.
        ollama = LlmClient(LlmConfig(provider="ollama"), http_transport=fake_http)
        self.assertEqual(ollama.complete_json("sys", "usr"), {"edits": []})
        self.assertTrue(seen[-1][0].endswith("/chat/completions"))
        self.assertNotIn("Authorization", seen[-1][1])
        self.assertNotIn("response_format", seen[-1][2])

        # OpenAI sets Bearer header and response_format.
        openai = LlmClient(LlmConfig(provider="openai", api_key="sk-test"), http_transport=fake_http)
        self.assertEqual(openai.complete_json("sys", "usr"), {"edits": []})
        self.assertEqual(seen[-1][1]["Authorization"], "Bearer sk-test")
        self.assertEqual(seen[-1][2]["response_format"], {"type": "json_object"})

        # Gemini strips markdown code fence.
        gemini = LlmClient(LlmConfig(provider="gemini", api_key="gem-key"), http_transport=fake_http)
        self.assertEqual(gemini.complete_json("sys", "usr"), {"edits": []})
        self.assertIn("key=gem-key", seen[-1][0])

        # Anthropic sets x-api-key and anthropic-version.
        anthropic = LlmClient(LlmConfig(provider="anthropic", api_key="ant-key"), http_transport=fake_http)
        self.assertEqual(anthropic.complete_json("sys", "usr"), {"edits": []})
        self.assertEqual(seen[-1][1]["x-api-key"], "ant-key")
        self.assertEqual(seen[-1][1]["anthropic-version"], "2023-06-01")

    def test_post_editor_context_glossary_flagging_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ProjectDB(Path(tmp) / "project.db") as db:
                pid = db.create_or_update_project(name="Demo", game_path=tmp, engine_type="rpgm_mv")
                db.upsert_glossary(pid, "アリス", "Alice", category="character", pronoun="she/her")
                db.upsert_glossary(pid, "style", "Use contractions", category="rule")

                occs = [
                    ExtractedOccurrence("こんにちは。", "Map001.json", "e1[0]", 0, "dialog", "アリス"),
                    ExtractedOccurrence(r"\N[1]はここへ来た。", "Map001.json", "e1[1]", 1, "dialog", "アリス"),
                    ExtractedOccurrence(r"\C[2]危険\C[0]だ！", "Map001.json", "e1[2]", 2, "dialog", "Bob"),
                ]
                db.upsert_extracted(pid, occs, engine_type="rpgm_mv")
                units = db.get_pending_units(pid)
                db.save_mtl_results(
                    pid,
                    [
                        {"unit_id": units[0].id, "mtl_text": "Hello.", "status": STATUS_MTL_DONE},
                        {"unit_id": units[1].id, "mtl_text": r"\N[1] came to here.", "status": STATUS_MTL_DONE},
                        {"unit_id": units[2].id, "mtl_text": r"\C[2]Danger\C[0]!", "status": STATUS_MTL_DONE},
                    ],
                )
                # Lock unit 0 as manual_edited — AI must NOT touch it.
                db.set_manual_edit(pid, units[0].id, "Hi there!")

                captured_prompts: list[str] = []

                def fake_http(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
                    captured_prompts.append(payload["messages"][1]["content"])
                    return {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "edits": [
                                                {"unit_id": units[1].id, "text": r"\N[1] arrived here."},
                                                # Drop \C[0] intentionally to verify flagging.
                                                {"unit_id": units[2].id, "text": r"\C[2]Watch out!"},
                                            ]
                                        }
                                    )
                                }
                            }
                        ]
                    }

                editor = AiPostEditor(LlmClient(LlmConfig(provider="ollama"), http_transport=fake_http))

                dry = editor.process_project(db, pid, dry_run=True, context_window=2)
                self.assertTrue(dry["dry_run"])
                self.assertEqual(dry["eligible_units"], 2)
                self.assertEqual(dry["chunks"], 1)
                self.assertEqual(len(captured_prompts), 0)
                self.assertIn("Hi there!", dry["prompt_preview"]["user"])
                self.assertIn("pronoun: she/her", dry["prompt_preview"]["user"])

                summary = editor.process_project(db, pid, context_window=2)
                self.assertIsNotNone(summary["revision_id"])
                self.assertEqual(summary["updated"], 1)
                self.assertEqual(summary["flagged"], 1)
                self.assertEqual(summary["failed"], 0)

                refreshed = db.get_units_by_ids(pid, [u.id for u in units])
                self.assertEqual(refreshed[units[0].id].status, STATUS_MANUAL_EDITED)
                self.assertEqual(refreshed[units[0].id].final_text, "Hi there!")
                self.assertEqual(refreshed[units[1].id].status, STATUS_AI_REVIEWED)
                self.assertEqual(refreshed[units[1].id].ai_text, r"\N[1] arrived here.")
                self.assertEqual(refreshed[units[2].id].status, STATUS_FLAGGED)
                self.assertTrue(refreshed[units[2].id].error_note)

                # Rollback restores pre-AI state.
                db.restore_revision(pid, summary["revision_id"])
                rolled = db.get_units_by_ids(pid, [u.id for u in units])
                self.assertEqual(rolled[units[1].id].status, STATUS_MTL_DONE)
                self.assertEqual(rolled[units[1].id].ai_text, "")
                self.assertEqual(rolled[units[2].id].status, STATUS_MTL_DONE)

    def test_reasoning_block_stripping_and_remote_openai_compat(self) -> None:
        raw = '<thought>Let me check grammar and pronouns.</thought>\n```json\n{"edits": [{"unit_id": 1, "text": "Hi"}]}\n```'
        self.assertEqual(extract_json_object(raw), {"edits": [{"unit_id": 1, "text": "Hi"}]})

        raw2 = '<think>hmm</think>{"edits": []}'
        self.assertEqual(extract_json_object(raw2), {"edits": []})

        raw3 = '<|thought|>notes<|thought|>{"edits": []}'
        self.assertEqual(extract_json_object(raw3), {"edits": []})

        # Remote self-hosted openai_compat endpoint should not require an API key.
        def fake_http(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
            self.assertEqual(url, "https://example.com/v1/chat/completions")
            self.assertNotIn("Authorization", headers)
            return {"choices": [{"message": {"content": '<thought>ok</thought>{"edits": []}'}}]}

        client = LlmClient(
            LlmConfig(provider="openai_compat", base_url="https://example.com/v1", model="local"),
            http_transport=fake_http,
        )
        self.assertEqual(client.complete_json("sys", "usr"), {"edits": []})

    def test_post_editor_fail_fast_aborts_after_consecutive_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ProjectDB(Path(tmp) / "project.db") as db:
                pid = db.create_or_update_project(name="Demo", game_path=tmp, engine_type="rpgm_mv")
                occs = [
                    ExtractedOccurrence(f"行{i}", "Map001.json", f"e[{i}]", i, "dialog")
                    for i in range(6)
                ]
                db.upsert_extracted(pid, occs, engine_type="rpgm_mv")
                units = db.get_pending_units(pid)
                db.save_mtl_results(
                    pid,
                    [{"unit_id": u.id, "mtl_text": f"Line {i}", "status": STATUS_MTL_DONE} for i, u in enumerate(units)],
                )

                calls = 0

                def failing_http(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
                    nonlocal calls
                    calls += 1
                    raise RuntimeError("LLM HTTP 403: forbidden")

                editor = AiPostEditor(
                    LlmClient(LlmConfig(provider="openai_compat", base_url="https://example.com/v1"), http_transport=failing_http)
                )
                summary = editor.process_project(db, pid, batch_size=1, max_consecutive_errors=3)
                self.assertEqual(calls, 3)
                self.assertTrue(summary["aborted"])
                self.assertEqual(summary["failed"], 6)
                self.assertIn("403", summary["last_error"])
                # Only the 3 chunks that actually ran and errored are marked failed; remaining stay mtl_done.
                stats = db.get_stats(pid)
                self.assertEqual(stats["by_status"][STATUS_FAILED], 3)
                self.assertEqual(stats["by_status"][STATUS_MTL_DONE], 3)

    def test_post_editor_persists_failed_chunks_and_omitted_units_and_retries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ProjectDB(Path(tmp) / "project.db") as db:
                pid = db.create_or_update_project(name="Demo", game_path=tmp, engine_type="rpgm_mv")
                occs = [
                    ExtractedOccurrence(f"台詞{i}", "UnityRuntime", f"r[{i}]", i, "runtime_capture")
                    for i in range(4)
                ]
                db.upsert_extracted(pid, occs, engine_type="rpgm_mv")
                units = db.get_pending_units(pid)
                db.save_mtl_results(
                    pid,
                    [{"unit_id": u.id, "mtl_text": f"MT {i}", "status": STATUS_MTL_DONE} for i, u in enumerate(units)],
                )

                # Chunk 1 times out (units 0 & 1 -> failed), Chunk 2 omits unit 3 (unit 2 -> ai_reviewed, unit 3 -> failed).
                call_idx = 0

                def flaky_http(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
                    nonlocal call_idx
                    call_idx += 1
                    if call_idx == 1:
                        raise TimeoutError("timed out")
                    return {
                        "choices": [
                            {"message": {"content": json.dumps({"edits": [{"unit_id": units[2].id, "text": "AI 2"}]})}}
                        ]
                    }

                editor = AiPostEditor(LlmClient(LlmConfig(provider="ollama"), http_transport=flaky_http))
                summary = editor.process_project(db, pid, batch_size=2, max_consecutive_errors=3)
                self.assertEqual(summary["updated"], 1)
                self.assertEqual(summary["failed"], 3)

                stats = db.get_stats(pid)
                self.assertEqual(stats["by_status"][STATUS_FAILED], 3)
                self.assertEqual(stats["by_status"][STATUS_AI_REVIEWED], 1)

                refreshed = db.get_units_by_ids(pid, [u.id for u in units])
                self.assertIn("timed out", refreshed[units[0].id].error_note)
                self.assertIn("timed out", refreshed[units[1].id].error_note)
                self.assertEqual(refreshed[units[0].id].mtl_text, "MT 0")
                self.assertIn("omitted", refreshed[units[3].id].error_note)

                # Stage 2 failures still keep working Stage 1 mtl_text in effective map.
                eff = db.get_effective_map(pid)
                self.assertEqual(eff["台詞0"], "MT 0")
                self.assertEqual(eff["台詞2"], "AI 2")

                # Rerun automatically retries only the 3 failed units (not unit 2 which is ai_reviewed).
                retried_ids: list[int] = []

                def healthy_http(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
                    text = payload["messages"][1]["content"]
                    marker = "TARGET_ITEMS (revise and return JSON edits for each unit_id):\n"
                    items = json.loads(text.split(marker, 1)[1])
                    for it in items:
                        retried_ids.append(int(it["unit_id"]))
                    return {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {"edits": [{"unit_id": it["unit_id"], "text": f"Fixed {it['unit_id']}"} for it in items]}
                                    )
                                }
                            }
                        ]
                    }

                retry_editor = AiPostEditor(LlmClient(LlmConfig(provider="ollama"), http_transport=healthy_http))
                retry_summary = retry_editor.process_project(db, pid, batch_size=2)
                self.assertEqual(sorted(retried_ids), [units[0].id, units[1].id, units[3].id])
                self.assertEqual(retry_summary["updated"], 3)
                self.assertEqual(retry_summary["failed"], 0)
                self.assertEqual(db.get_stats(pid)["by_status"][STATUS_FAILED], 0)
                self.assertEqual(db.get_stats(pid)["by_status"][STATUS_AI_REVIEWED], 4)
                final_units = db.get_units_by_ids(pid, [u.id for u in units])
                self.assertEqual(final_units[units[0].id].error_note, "")

    def test_extract_json_object_wraps_top_level_list(self) -> None:
        raw = '[{"unit_id": 10, "text": "Hello"}, {"unit_id": 11, "text": "World"}]'
        self.assertEqual(
            extract_json_object(raw),
            {"edits": [{"unit_id": 10, "text": "Hello"}, {"unit_id": 11, "text": "World"}]},
        )
        prosed = 'Here you go:\n[{"unit_id": 1, "text": "Hi"}]\nDone.'
        self.assertEqual(extract_json_object(prosed), {"edits": [{"unit_id": 1, "text": "Hi"}]})

    def test_extract_json_object_repairs_invalid_escapes(self) -> None:
        raw = (
            '{"edits": ['
            '{"unit_id": 1, "text": "Hai \\N[1], \\C[2]peringatan\\C[0] \\{stop\\} \\."},'
            '{"unit_id": 2, "text": "Mixed \\\\N[1] and \\C[0]"},'
            '{"unit_id": 3, "text": "Hari Jum\\\'at\\nBaris \\"dua\\" \\u3042"},'
            '],}'
        )
        parsed = extract_json_object(raw)
        edits = {e["unit_id"]: e["text"] for e in parsed["edits"]}
        self.assertEqual(edits[1], r"Hai \N[1], \C[2]peringatan\C[0] \{stop\} \.")
        self.assertEqual(edits[2], r"Mixed \N[1] and \C[0]")
        self.assertEqual(edits[3], 'Hari Jum\'at\nBaris "dua" あ')

    def test_post_editor_cancel_preserves_completed_chunks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ProjectDB(Path(tmp) / "project.db") as db:
                pid = db.create_or_update_project(name="Demo", game_path=tmp, engine_type="rpgm_mv")
                occs = [ExtractedOccurrence(f"文{i}", "Map001.json", f"e[{i}]", i) for i in range(4)]
                db.upsert_extracted(pid, occs, engine_type="rpgm_mv")
                units = db.get_pending_units(pid)
                db.save_mtl_results(
                    pid,
                    [{"unit_id": u.id, "mtl_text": f"Text {i}", "status": STATUS_MTL_DONE} for i, u in enumerate(units)],
                )

                cancel_ev = threading.Event()
                calls = 0

                def fake_http(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
                    nonlocal calls
                    calls += 1
                    cancel_ev.set()
                    return {
                        "choices": [
                            {"message": {"content": json.dumps([{"unit_id": units[0].id, "text": "Edited 0"}])}}
                        ]
                    }

                editor = AiPostEditor(
                    LlmClient(LlmConfig(provider="ollama"), http_transport=fake_http)
                )
                summary = editor.process_project(db, pid, batch_size=1, cancel_event=cancel_ev)
                self.assertTrue(summary["cancelled"])
                self.assertEqual(calls, 1)
                self.assertEqual(summary["updated"], 1)
                saved = db.get_units_by_ids(pid, [units[0].id, units[1].id])
                self.assertEqual(saved[units[0].id].status, STATUS_AI_REVIEWED)
                self.assertEqual(saved[units[1].id].status, STATUS_MTL_DONE)

    def test_post_editor_and_glossary_request_cancelled_error_do_not_mark_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ProjectDB(Path(tmp) / "project.db") as db:
                pid = db.create_or_update_project(name="Demo", game_path=tmp, engine_type="rpgm_mv")
                occs = [ExtractedOccurrence(f"文{i}", "Map001.json", f"e[{i}]", i) for i in range(2)]
                db.upsert_extracted(pid, occs, engine_type="rpgm_mv")
                units = db.get_pending_units(pid)
                db.save_mtl_results(
                    pid,
                    [{"unit_id": u.id, "mtl_text": f"Text {i}", "status": STATUS_MTL_DONE} for i, u in enumerate(units)],
                )

                cancel_ev = threading.Event()

                def cancelled_http(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
                    cancel_ev.set()
                    raise RequestCancelledError("Cancelled by user")

                editor = AiPostEditor(LlmClient(LlmConfig(provider="ollama"), http_transport=cancelled_http))
                ai_sum = editor.process_project(db, pid, batch_size=2, cancel_event=cancel_ev)
                self.assertTrue(ai_sum["cancelled"])
                self.assertEqual(ai_sum["failed"], 0)
                stats = db.get_stats(pid)
                self.assertEqual(stats["by_status"][STATUS_FAILED], 0)
                self.assertEqual(stats["by_status"][STATUS_MTL_DONE], 2)

                cancel_ev2 = threading.Event()

                def cancelled_gloss(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
                    cancel_ev2.set()
                    raise RequestCancelledError("Cancelled by user")

                gl_sum = extract_glossary_with_llm(
                    db,
                    pid,
                    LlmClient(LlmConfig(provider="ollama"), http_transport=cancelled_gloss),
                    cancel_event=cancel_ev2,
                )
                self.assertTrue(gl_sum["cancelled"])
                self.assertEqual(gl_sum["errors"], [])

    def test_post_editor_parallel_workers_and_request_delay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ProjectDB(Path(tmp) / "project.db") as db:
                pid = db.create_or_update_project(name="Demo", game_path=tmp, engine_type="rpgm_mv")
                occs = [ExtractedOccurrence(f"台詞{i}", "Map001.json", f"e[{i}]", i) for i in range(6)]
                db.upsert_extracted(pid, occs, engine_type="rpgm_mv")
                units = db.get_pending_units(pid)
                db.save_mtl_results(
                    pid,
                    [{"unit_id": u.id, "mtl_text": f"Line {i}", "status": STATUS_MTL_DONE} for i, u in enumerate(units)],
                )

                lock = threading.Lock()
                active = 0
                peak_active = 0

                def concurrent_http(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
                    nonlocal active, peak_active
                    with lock:
                        active += 1
                        if active > peak_active:
                            peak_active = active
                    try:
                        time.sleep(0.06)
                        text = payload["messages"][1]["content"]
                        marker = "TARGET_ITEMS (revise and return JSON edits for each unit_id):\n"
                        items = json.loads(text.split(marker, 1)[1])
                        return {
                            "choices": [
                                {
                                    "message": {
                                        "content": json.dumps(
                                            {"edits": [{"unit_id": it["unit_id"], "text": f"AI {it['unit_id']}"} for it in items]}
                                        )
                                    }
                                }
                            ]
                        }
                    finally:
                        with lock:
                            active -= 1

                editor = AiPostEditor(LlmClient(LlmConfig(provider="ollama"), http_transport=concurrent_http))
                par_sum = editor.process_project(db, pid, batch_size=1, workers=3)
                self.assertEqual(par_sum["updated"], 6)
                self.assertEqual(par_sum["failed"], 0)
                self.assertGreaterEqual(peak_active, 2)
                self.assertEqual(db.get_stats(pid)["by_status"][STATUS_AI_REVIEWED], 6)

                # Reset 3 units back to mtl_done to test request delay pacing.
                db.save_mtl_results(
                    pid,
                    [{"unit_id": u.id, "mtl_text": f"Line {i}", "status": STATUS_MTL_DONE} for i, u in enumerate(units[:3])],
                )
                t0 = time.monotonic()
                delay_sum = editor.process_project(db, pid, batch_size=1, workers=1, request_delay=0.08)
                elapsed = time.monotonic() - t0
                self.assertEqual(delay_sum["updated"], 3)
                self.assertGreaterEqual(elapsed, 0.14)

                # Long delay cancels promptly without marking remaining units failed.
                db.save_mtl_results(
                    pid,
                    [{"unit_id": u.id, "mtl_text": f"Line {i}", "status": STATUS_MTL_DONE} for i, u in enumerate(units[:3])],
                )
                cancel_ev = threading.Event()
                timer = threading.Timer(0.15, cancel_ev.set)
                timer.start()
                t1 = time.monotonic()
                try:
                    can_sum = editor.process_project(
                        db,
                        pid,
                        batch_size=1,
                        workers=1,
                        request_delay=10.0,
                        cancel_event=cancel_ev,
                    )
                finally:
                    timer.cancel()
                can_elapsed = time.monotonic() - t1
                self.assertTrue(can_sum["cancelled"])
                self.assertEqual(can_sum["failed"], 0)
                self.assertLess(can_elapsed, 1.5)
                self.assertEqual(db.get_stats(pid)["by_status"][STATUS_FAILED], 0)

    def test_glossary_auto_detect_offline_and_llm_preserves_existing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ProjectDB(Path(tmp) / "project.db") as db:
                pid = db.create_or_update_project(name="Demo", game_path=tmp, engine_type="rpgm_mv")
                occs = [
                    ExtractedOccurrence("ルナ", "Map001.json", "e[0]", 0, category="speaker_name", speaker="ルナ"),
                    ExtractedOccurrence("王都", "Map001.json", "displayName", 1, category="map_display_name"),
                    ExtractedOccurrence("私はルナ。よろしくね。", "Map001.json", "e[2]", 2, category="dialog", speaker="ルナ"),
                ]
                db.upsert_extracted(pid, occs, engine_type="rpgm_mv")
                units = db.get_pending_units(pid)
                db.save_mtl_results(
                    pid,
                    [
                        {"unit_id": units[0].id, "mtl_text": "Luna", "status": STATUS_MTL_DONE},
                        {"unit_id": units[1].id, "mtl_text": "Royal Capital", "status": STATUS_MTL_DONE},
                        {"unit_id": units[2].id, "mtl_text": "I am Luna.", "status": STATUS_MTL_DONE},
                    ],
                )
                # Pre-existing manual target must not be overwritten by auto-detect.
                db.upsert_glossary(pid, "王都", "The Capital", category="place")

                off = extract_glossary_offline(db, pid)
                self.assertEqual(off["added"], 1)
                self.assertEqual(off["skipped_existing"], 1)

                def fake_http(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
                    return {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "entries": [
                                                {
                                                    "source_term": "ルナ",
                                                    "target_term": "Runa",
                                                    "category": "character",
                                                    "pronoun": "she/her",
                                                    "notes": "Uses female self-pronoun",
                                                },
                                                {
                                                    "source_term": "王都",
                                                    "target_term": "King City",
                                                    "category": "place",
                                                    "pronoun": "",
                                                    "notes": "",
                                                },
                                                {
                                                    "source_term": "聖剣",
                                                    "target_term": "Holy Sword",
                                                    "category": "term",
                                                    "pronoun": "",
                                                    "notes": "Key weapon",
                                                },
                                            ]
                                        }
                                    )
                                }
                            }
                        ]
                    }

                res = extract_glossary_with_llm(
                    db,
                    pid,
                    LlmClient(LlmConfig(provider="ollama"), http_transport=fake_http),
                )
                self.assertEqual(res["added"], 1)
                self.assertEqual(res["updated_pronouns"], 1)
                by_src = {g.source_term: g for g in db.list_glossary(pid)}
                # Existing target_term preserved, missing pronoun filled in!
                self.assertEqual(by_src["ルナ"].target_term, "Luna")
                self.assertEqual(by_src["ルナ"].pronoun, "she/her")
                self.assertEqual(by_src["王都"].target_term, "The Capital")
                self.assertEqual(by_src["聖剣"].target_term, "Holy Sword")

    def test_offline_glossary_detects_unity_japanese_names_and_llm_fills_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ProjectDB(Path(tmp) / "project.db") as db:
                pid = db.create_or_update_project(name="UnityDemo", game_path=tmp, engine_type="unity_mono")
                occs = [
                    ExtractedOccurrence("「エレノア・ヴァルディスです。」", "sharedassets0.assets", "t[0]", 0, category="text_asset"),
                    ExtractedOccurrence("エレノア様、こちらへ。", "UnityRuntime", "r[0]", 1, category="runtime_capture"),
                    ExtractedOccurrence("エレノアは静かに頷いた。", "UnityRuntime", "r[1]", 2, category="runtime_capture"),
                    ExtractedOccurrence("それは『魔女狩り』だった。", "UnityRuntime", "r[2]", 3, category="runtime_capture"),
                    ExtractedOccurrence("『魔女狩り』という名の粛清。", "UnityRuntime", "r[3]", 4, category="runtime_capture"),
                    ExtractedOccurrence("【騎士】", "UnityRuntime", "r[4]", 5, category="runtime_capture"),
                    ExtractedOccurrence("お姉さん、待って！", "UnityRuntime", "r[5]", 6, category="runtime_capture"),
                ]
                db.upsert_extracted(pid, occs, engine_type="unity_mono")
                db.upsert_glossary(pid, "エレノア・ヴァルディス", "Eleanor Valdis", category="character")

                off = extract_glossary_offline(db, pid)
                self.assertGreaterEqual(off["added"], 3)
                by_src = {g.source_term: g for g in db.list_glossary(pid)}
                self.assertIn("エレノア・ヴァルディス", by_src)
                self.assertIn("エレノア", by_src)
                self.assertIn("魔女狩り", by_src)
                self.assertIn("騎士", by_src)
                self.assertNotIn("お姉", by_src)
                self.assertEqual(by_src["エレノア"].target_term, "")

                # Empty-target & empty-pronoun offline placeholders must not pollute Stage 2 prompt.
                self.assertEqual(format_glossary_prompt([by_src["エレノア"]]), "(none)")
                pronoun_only = GlossaryEntry(99, pid, "エレノア", "", category="character", pronoun="she/her")
                self.assertEqual(format_glossary_prompt([pronoun_only]), "- エレノア [character] (pronoun: she/her)")

                def fake_http(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
                    return {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "entries": [
                                                {
                                                    "source_term": "エレノア",
                                                    "target_term": "Eleanor",
                                                    "category": "character",
                                                    "pronoun": "she/her",
                                                    "notes": "Female mage",
                                                },
                                                {
                                                    "source_term": "エレノア・ヴァルディス",
                                                    "target_term": "Wrong Name",
                                                    "category": "character",
                                                    "pronoun": "she/her",
                                                    "notes": "Full name",
                                                },
                                            ]
                                        }
                                    )
                                }
                            }
                        ]
                    }

                res = extract_glossary_with_llm(
                    db,
                    pid,
                    LlmClient(LlmConfig(provider="ollama"), http_transport=fake_http),
                )
                self.assertEqual(res["updated_targets"], 1)
                self.assertEqual(res["updated_pronouns"], 2)
                updated = {g.source_term: g for g in db.list_glossary(pid)}
                self.assertEqual(updated["エレノア"].target_term, "Eleanor")
                self.assertEqual(updated["エレノア"].pronoun, "she/her")
                self.assertEqual(updated["エレノア"].notes, "Female mage")
                self.assertEqual(updated["エレノア・ヴァルディス"].target_term, "Eleanor Valdis")
                self.assertEqual(updated["エレノア・ヴァルディス"].pronoun, "she/her")

    def test_glossary_llm_parallel_workers_and_delay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ProjectDB(Path(tmp) / "project.db") as db:
                pid = db.create_or_update_project(name="GlossPar", game_path=tmp, engine_type="rpgm_mz")
                occs = [
                    ExtractedOccurrence(f"セリフ{i}だ。", "Map001.json", f"e[{i}]", i)
                    for i in range(12)
                ]
                db.upsert_extracted(pid, occs, engine_type="rpgm_mz")
                calls: list[int] = []
                lock = threading.Lock()

                def fake_http(_u: str, _h: dict[str, str], _p: dict[str, Any], _t: int) -> dict[str, Any]:
                    with lock:
                        idx = len(calls) + 1
                        calls.append(idx)
                    return {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "entries": [
                                                {
                                                    "source_term": f"用語{idx}",
                                                    "target_term": f"Term{idx}",
                                                    "category": "term",
                                                    "pronoun": "",
                                                    "notes": "",
                                                }
                                            ]
                                        }
                                    )
                                }
                            }
                        ]
                    }

                res = extract_glossary_with_llm(
                    db,
                    pid,
                    LlmClient(LlmConfig(provider="ollama"), http_transport=fake_http),
                    batch_size=5,
                    workers=2,
                    request_delay=0.02,
                )
                self.assertEqual(len(calls), 3)
                self.assertEqual(res["added"], 3)
                self.assertEqual(res["errors"], [])
                self.assertEqual(len(db.list_glossary(pid)), 3)

    def test_post_editor_retranslate_overwrites_ai_preserves_manual(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with ProjectDB(Path(tmp) / "project.db") as db:
                pid = db.create_or_update_project(
                    name="RetranslateAI",
                    game_path=tmp,
                    engine_type="unity_il2cpp",
                    source_lang="ja",
                    target_lang="en",
                )
                db.upsert_extracted(
                    pid,
                    [
                        ExtractedOccurrence("こんにちは", "UnityRuntime", "r[0]", 0, "runtime_capture"),
                        ExtractedOccurrence("ありがとう", "UnityRuntime", "r[1]", 1, "runtime_capture"),
                    ],
                    engine_type="unity_il2cpp",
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
                    [{"unit_id": units[0].id, "text": "Hi (v1)"}],
                    engine_type="unity_il2cpp",
                )
                db.set_manual_edit(pid, units[1].id, "Thank you (manual)")

                def fake_http(_url: str, _hdrs: dict[str, str], _payload: dict[str, Any], _timeout: int) -> dict[str, Any]:
                    return {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {"edits": [{"unit_id": units[0].id, "text": "Hello there (v2)"}]}
                                    )
                                }
                            }
                        ]
                    }

                editor = AiPostEditor(LlmClient(LlmConfig(provider="ollama"), http_transport=fake_http))
                # Default (retranslate=False): skips already AI-edited and manual units.
                dry_off = editor.process_project(db, pid, retranslate=False, dry_run=True)
                self.assertEqual(dry_off["eligible_units"], 0)
                res_off = editor.process_project(db, pid, retranslate=False)
                self.assertEqual(res_off["updated"], 0)

                # With retranslate=True: re-edits AI-edited unit, keeps manual edit untouched, creates snapshot.
                dry_on = editor.process_project(db, pid, retranslate=True, dry_run=True)
                self.assertEqual(dry_on["eligible_units"], 1)
                res_on = editor.process_project(db, pid, retranslate=True)
                self.assertEqual(res_on["updated"], 1)
                self.assertIsNotNone(res_on["revision_id"])

                after = db.get_units_by_ids(pid, [units[0].id, units[1].id])
                self.assertEqual(after[units[0].id].ai_text, "Hello there (v2)")
                self.assertEqual(after[units[1].id].final_text, "Thank you (manual)")


if __name__ == "__main__":
    unittest.main()
