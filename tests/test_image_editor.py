import base64
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path

from PIL import Image

from loka.ai.image_editor import (
    batch_ai_edit_ui_images,
    clear_layer_state,
    clear_overlay_regions,
    clear_queued_on_draft,
    edit_image_native_ai,
    edit_image_vision_overlay,
    list_ui_images_enriched,
    load_layer_state,
    load_overlay_regions,
    load_scan_cache,
    render_text_overlay,
    save_layer_state,
    save_overlay_regions,
    save_scan_cache,
    scan_ui_images_with_vision,
    set_ui_images_review,
)
from loka.ai.providers import LlmClient, LlmConfig
from loka.core.db import ProjectDB
from loka.core.overrides import (
    accept_draft_image,
    decrypt_rpgm_image,
    encrypt_rpgm_image,
    load_decrypted_image_bytes,
)

_TEST_KEY = bytes.fromhex("0123456789abcdef0123456789abcdef")


def _png_bytes(size: tuple[int, int], color: tuple[int, ...], mode: str = "RGBA") -> bytes:
    img = Image.new(mode, size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _setup_rpgm_mz_project(root: Path) -> tuple[Path, Path]:
    game_dir = root / "game"
    proj_dir = root / "workspace" / "demo-en"
    (game_dir / "data").mkdir(parents=True, exist_ok=True)
    (game_dir / "img" / "pictures").mkdir(parents=True, exist_ok=True)
    (game_dir / "img" / "titles1").mkdir(parents=True, exist_ok=True)
    (game_dir / "data" / "System.json").write_text(
        json.dumps({"encryptionKey": _TEST_KEY.hex()}),
        encoding="utf-8",
    )

    # Encrypted RPG Maker MZ .png_ banner
    banner_png = _png_bytes((240, 80), (40, 50, 70, 255), "RGBA")
    (game_dir / "img" / "pictures" / "ui_banner.png_").write_bytes(
        encrypt_rpgm_image(banner_png, _TEST_KEY)
    )
    # Plain sprite with transparent background
    sprite_png = _png_bytes((160, 60), (0, 0, 0, 0), "RGBA")
    (game_dir / "img" / "titles1" / "bg_plain.png").write_bytes(sprite_png)

    proj_dir.mkdir(parents=True, exist_ok=True)
    with ProjectDB(proj_dir / "project.db") as db:
        db.create_or_update_project(
            name="Demo MZ",
            game_path=game_dir,
            engine_type="rpgm_mz",
            source_lang="ja",
            target_lang="en",
            mode="direct_patch",
        )
    return proj_dir, game_dir


class TestImageEditor(unittest.TestCase):
    def test_render_text_overlay_opaque_and_transparent(self) -> None:
        opaque_raw = _png_bytes((240, 80), (30, 40, 60, 255), "RGBA")
        out_opaque = render_text_overlay(
            opaque_raw,
            [
                {
                    "source_text": "回想",
                    "translated_text": "Replay",
                    "box": [150, 150, 850, 850],
                    "align": "center",
                    "text_color": "#ffffff",
                }
            ],
        )
        with Image.open(io.BytesIO(out_opaque)) as img:
            self.assertEqual(img.size, (240, 80))
            self.assertNotEqual(out_opaque, opaque_raw)

        alpha_raw = _png_bytes((200, 60), (0, 0, 0, 0), "RGBA")
        out_alpha = render_text_overlay(
            alpha_raw,
            [
                {
                    "source_text": "開始",
                    "translated_text": "Start",
                    "box": [100, 200, 900, 800],
                    "align": "center",
                    "text_color": "#ffffff",
                }
            ],
        )
        with Image.open(io.BytesIO(out_alpha)) as img:
            self.assertEqual(img.size, (200, 60))
            # Corner outside box must stay fully transparent.
            self.assertEqual(img.getpixel((2, 2))[3], 0)
            self.assertNotEqual(out_alpha, alpha_raw)

    def test_vision_overlay_draft_and_accept_reencrypts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir, game_dir = _setup_rpgm_mz_project(Path(tmp))
            seen_urls: list[str] = []

            def fake_transport(url, _headers, payload, _timeout):
                seen_urls.append(url)
                self.assertIn("messages", payload)
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "regions": [
                                            {
                                                "source_text": "回想",
                                                "translated_text": "Gallery",
                                                "box": [180, 120, 820, 880],
                                                "align": "center",
                                                "text_color": "#ffffff",
                                            }
                                        ]
                                    }
                                )
                            }
                        }
                    ]
                }

            client = LlmClient(
                LlmConfig(provider="openai_compat", model="vision-test", base_url="http://localhost:1234/v1"),
                http_transport=fake_transport,
            )
            res = edit_image_vision_overlay(
                proj_dir,
                game_dir,
                "rpgm_mz",
                "img/pictures/ui_banner.png_",
                "ja",
                "en",
                client,
            )
            self.assertEqual(res["mode"], "overlay")
            self.assertEqual(len(res["regions"]), 1)
            self.assertTrue(Path(res["draft_path"]).is_file())
            self.assertTrue(seen_urls[0].endswith("/chat/completions"))

            # Accepting draft into an encrypted .png_ target must re-encrypt cleanly.
            ov = accept_draft_image(proj_dir, game_dir, "rpgm_mz", "img/pictures/ui_banner.png_")
            self.assertTrue(ov["encrypted"])
            self.assertFalse(Path(res["draft_path"]).exists())
            enc_bytes = Path(ov["override_path"]).read_bytes()
            dec = decrypt_rpgm_image(enc_bytes, _TEST_KEY)
            self.assertTrue(dec.startswith(b"\x89PNG\r\n\x1a\n"))
            loaded, mime = load_decrypted_image_bytes(
                proj_dir, game_dir, "rpgm_mz", "img/pictures/ui_banner.png_", source="override"
            )
            self.assertEqual(mime, "image/png")
            self.assertEqual(loaded, dec)

    def test_native_image_edit_gemini_and_openai_resize_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir, game_dir = _setup_rpgm_mz_project(Path(tmp))
            big_png = _png_bytes((512, 512), (20, 120, 90, 255), "RGBA")
            b64_big = base64.b64encode(big_png).decode("ascii")

            gemini_client = LlmClient(
                LlmConfig(provider="gemini", model="gemini-2.5-flash-image", api_key="test-key"),
                http_transport=lambda _u, _h, _p, _t: {
                    "candidates": [
                        {"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b64_big}}]}}
                    ]
                },
            )
            res_gem = edit_image_native_ai(
                proj_dir,
                game_dir,
                "rpgm_mz",
                "img/pictures/ui_banner.png_",
                "ja",
                "en",
                gemini_client,
            )
            self.assertEqual(res_gem["mode"], "native")
            self.assertEqual((res_gem["width"], res_gem["height"]), (240, 80))
            with Image.open(res_gem["draft_path"]) as img:
                self.assertEqual(img.size, (240, 80))

            # OpenAI /images/edits multipart route
            seen_raw: list[str] = []

            def fake_raw(url, headers, body, _timeout):
                seen_raw.append(url)
                self.assertIn("multipart/form-data", headers["Content-Type"])
                self.assertIn(b"gpt-image-1", body)
                return {"data": [{"b64_json": b64_big}]}

            openai_client = LlmClient(
                LlmConfig(provider="openai", model="gpt-image-1", api_key="sk-test"),
                raw_transport=fake_raw,
            )
            res_oai = edit_image_native_ai(
                proj_dir,
                game_dir,
                "rpgm_mz",
                "img/titles1/bg_plain.png",
                "ja",
                "en",
                openai_client,
            )
            self.assertTrue(seen_raw[0].endswith("/images/edits"))
            with Image.open(res_oai["draft_path"]) as img:
                self.assertEqual(img.size, (160, 60))

    def test_scan_ui_images_cache_and_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir, game_dir = _setup_rpgm_mz_project(Path(tmp))
            calls = {"n": 0}

            def fake_scan(_url, _headers, _payload, _timeout):
                calls["n"] += 1
                is_first = calls["n"] == 1
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "has_text": is_first,
                                        "category": "ui_menu" if is_first else "background",
                                        "texts": ["回想"] if is_first else [],
                                    }
                                )
                            }
                        }
                    ]
                }

            client = LlmClient(
                LlmConfig(provider="openai_compat", model="vision-test", base_url="http://localhost:1234/v1"),
                http_transport=fake_scan,
            )
            s1 = scan_ui_images_with_vision(
                proj_dir, game_dir, "rpgm_mz", "ja", client, workers=1
            )
            self.assertEqual(s1["scanned"], 2)
            self.assertEqual(s1["has_text"], 1)
            self.assertEqual(s1["no_text"], 1)
            self.assertEqual(len(load_scan_cache(proj_dir)), 2)

            enriched = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="has_text")
            self.assertEqual(enriched["total"], 1)
            self.assertEqual(enriched["counts"]["all"], 2)
            self.assertEqual(enriched["counts"]["has_text"], 1)
            self.assertEqual(enriched["counts"]["no_text"], 1)

            # Second run should hit cache and skip both files.
            s2 = scan_ui_images_with_vision(
                proj_dir, game_dir, "rpgm_mz", "ja", client, workers=1
            )
            self.assertEqual(s2["scanned"], 0)
            self.assertEqual(s2["skipped_cached"], 2)

            # Cancelled run with rescan=True exits promptly without scanning.
            cancel_ev = threading.Event()
            cancel_ev.set()
            s3 = scan_ui_images_with_vision(
                proj_dir,
                game_dir,
                "rpgm_mz",
                "ja",
                client,
                rescan=True,
                cancel_event=cancel_ev,
            )
            self.assertTrue(s3["cancelled"])
            self.assertEqual(s3["scanned"], 0)

    def test_review_triage_survives_rescan_and_filters_has_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir, game_dir = _setup_rpgm_mz_project(Path(tmp))
            calls = {"paths": 0}

            def fake_scan(_url, _headers, _payload, _timeout):
                calls["paths"] += 1
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {"has_text": True, "category": "background", "texts": ["hallucinated"]}
                                )
                            }
                        }
                    ]
                }

            client = LlmClient(
                LlmConfig(provider="openai_compat", model="vision-test", base_url="http://localhost:1234/v1"),
                http_transport=fake_scan,
            )
            # Scan only one chosen path.
            s_one = scan_ui_images_with_vision(
                proj_dir,
                game_dir,
                "rpgm_mz",
                "ja",
                client,
                relative_paths=["img/titles1/bg_plain.png"],
                workers=1,
            )
            self.assertEqual(s_one["scanned"], 1)
            self.assertEqual(calls["paths"], 1)

            # Mark bg_plain.png as skip -> disappears from has_text and appears in skipped.
            set_ui_images_review(proj_dir, ["img/titles1/bg_plain.png"], "skip")
            after_skip = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="has_text")
            self.assertEqual(after_skip["counts"]["has_text"], 0)
            self.assertEqual(after_skip["counts"]["skipped"], 1)
            self.assertEqual(after_skip["total"], 0)

            # Mark ui_banner.png_ as queued -> review_status survives rescan.
            set_ui_images_review(proj_dir, ["img/pictures/ui_banner.png_"], "queued")
            scan_ui_images_with_vision(
                proj_dir,
                game_dir,
                "rpgm_mz",
                "ja",
                client,
                rescan=True,
                workers=1,
            )
            q_list = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="queued")
            self.assertEqual(q_list["total"], 1)
            self.assertEqual(q_list["items"][0]["relative_path"], "img/pictures/ui_banner.png_")
            skip_list = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="skipped")
            self.assertEqual(skip_list["total"], 1)
            self.assertEqual(skip_list["items"][0]["relative_path"], "img/titles1/bg_plain.png")

    def test_regions_persistence_bg_modes_and_batch_edit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir, game_dir = _setup_rpgm_mz_project(Path(tmp))
            saved = save_overlay_regions(
                proj_dir,
                "img/pictures/ui_banner.png_",
                [
                    {
                        "source_text": "開始",
                        "translated_text": "PLAY",
                        "box": [150, 150, 850, 850],
                        "align": "center",
                        "text_color": "#ffffff",
                        "bg_color": "#cc2244",
                        "bg_mode": "solid",
                        "font_size": 24,
                        "outline_width": 0,
                    }
                ],
            )
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["bg_mode"], "solid")
            self.assertEqual(load_overlay_regions(proj_dir, "img/pictures/ui_banner.png_")[0]["translated_text"], "PLAY")

            raw = _png_bytes((240, 80), (20, 30, 50, 255), "RGBA")
            solid_out = render_text_overlay(raw, saved)
            with Image.open(io.BytesIO(solid_out)) as img:
                # Inside box near corner should carry the explicit solid fill color (#cc2244).
                px = img.getpixel((40, 18))
                self.assertEqual(px[:3], (0xCC, 0x22, 0x44))

            none_out = render_text_overlay(
                raw,
                [{**saved[0], "bg_mode": "none"}],
            )
            with Image.open(io.BytesIO(none_out)) as img:
                # Outside glyphs in bg_mode=none, original background stays intact.
                self.assertEqual(img.getpixel((40, 18))[:3], (20, 30, 50))

            clear_overlay_regions(proj_dir, "img/pictures/ui_banner.png_")
            self.assertEqual(load_overlay_regions(proj_dir, "img/pictures/ui_banner.png_"), [])

            # Batch edit should process only requested paths and respect cancel_event.
            big_png = _png_bytes((120, 60), (20, 120, 90, 255), "RGBA")
            b64_big = base64.b64encode(big_png).decode("ascii")
            gem_client = LlmClient(
                LlmConfig(provider="gemini", model="gemini-2.5-flash-image", api_key="k"),
                http_transport=lambda _u, _h, _p, _t: {
                    "candidates": [
                        {"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b64_big}}]}}
                    ]
                },
            )
            batch_res = batch_ai_edit_ui_images(
                proj_dir,
                game_dir,
                "rpgm_mz",
                ["img/pictures/ui_banner.png_"],
                "ja",
                "en",
                gem_client,
                mode="native",
                workers=1,
            )
            self.assertEqual(batch_res["edited"], 1)
            self.assertEqual(batch_res["failed"], 0)
            self.assertFalse(batch_res["cancelled"])

            cancel_ev = threading.Event()
            cancel_ev.set()
            batch_cancel = batch_ai_edit_ui_images(
                proj_dir,
                game_dir,
                "rpgm_mz",
                ["img/titles1/bg_plain.png"],
                "ja",
                "en",
                gem_client,
                mode="native",
                cancel_event=cancel_ev,
            )
            self.assertTrue(batch_cancel["cancelled"])
            self.assertEqual(batch_cancel["edited"], 0)

    def test_done_status_auto_leaves_needs_edit_and_applied_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir, game_dir = _setup_rpgm_mz_project(Path(tmp))
            # Mark both queued; editing ui_banner into a draft must drop it out of Needs edit.
            set_ui_images_review(
                proj_dir,
                ["img/pictures/ui_banner.png_", "img/titles1/bg_plain.png"],
                "queued",
            )
            before = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="queued")
            self.assertEqual(before["counts"]["queued"], 2)
            self.assertEqual(before["counts"]["draft"], 0)
            self.assertEqual(before["counts"]["done"], 0)

            big_png = _png_bytes((240, 80), (20, 120, 90, 255), "RGBA")
            b64_big = base64.b64encode(big_png).decode("ascii")
            gem_client = LlmClient(
                LlmConfig(provider="gemini", model="gemini-2.5-flash-image", api_key="k"),
                http_transport=lambda _u, _h, _p, _t: {
                    "candidates": [
                        {"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b64_big}}]}}
                    ]
                },
            )
            edit_image_native_ai(
                proj_dir, game_dir, "rpgm_mz", "img/pictures/ui_banner.png_", "ja", "en", gem_client
            )
            after_draft = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="draft")
            self.assertEqual(after_draft["counts"]["queued"], 1)
            self.assertEqual(after_draft["counts"]["draft"], 1)
            self.assertEqual(after_draft["total"], 1)
            self.assertEqual(after_draft["items"][0]["relative_path"], "img/pictures/ui_banner.png_")

            # Even if cache still says "queued" on an item that already has a draft, Needs edit must exclude it.
            set_ui_images_review(proj_dir, ["img/pictures/ui_banner.png_"], "queued")
            retro = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="queued")
            self.assertEqual(retro["counts"]["queued"], 1)
            self.assertEqual(retro["items"][0]["relative_path"], "img/titles1/bg_plain.png")
            clear_queued_on_draft(proj_dir, "img/pictures/ui_banner.png_")

            # Marking a draft as Done hides it from Draft count/filter while preserving the draft file.
            set_ui_images_review(proj_dir, ["img/pictures/ui_banner.png_"], "done")
            done_draft = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="draft")
            self.assertEqual(done_draft["counts"]["draft"], 0)
            self.assertEqual(done_draft["counts"]["done"], 1)
            self.assertEqual(done_draft["total"], 0)
            done_view = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="done")
            self.assertTrue(done_view["items"][0]["has_draft"])
            set_ui_images_review(proj_dir, ["img/pictures/ui_banner.png_"], "")

            # Accept draft -> applied filter & legacy overridden alias both return it.
            accept_draft_image(proj_dir, game_dir, "rpgm_mz", "img/pictures/ui_banner.png_")
            applied = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="applied")
            legacy = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="overridden")
            self.assertEqual(applied["total"], 1)
            self.assertEqual(legacy["total"], 1)
            self.assertEqual(applied["counts"]["overridden"], 1)

            # Done status survives vision rescan and filters cleanly.
            set_ui_images_review(proj_dir, ["img/pictures/ui_banner.png_"], "done")
            scan_client = LlmClient(
                LlmConfig(provider="openai_compat", model="vision-test", base_url="http://localhost:1234/v1"),
                http_transport=lambda _u, _h, _p, _t: {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps({"has_text": True, "category": "ui_menu", "texts": ["回想"]})
                            }
                        }
                    ]
                },
            )
            scan_ui_images_with_vision(
                proj_dir, game_dir, "rpgm_mz", "ja", scan_client, rescan=True, workers=1
            )
            done_list = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="done")
            self.assertEqual(done_list["counts"]["done"], 1)
            self.assertEqual(done_list["total"], 1)
            self.assertEqual(done_list["items"][0]["relative_path"], "img/pictures/ui_banner.png_")

    def test_manual_triage_leaves_unscanned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir, game_dir = _setup_rpgm_mz_project(Path(tmp))
            initial = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="unscanned")
            self.assertEqual(initial["counts"]["unscanned"], 2)
            self.assertEqual(initial["total"], 2)

            set_ui_images_review(proj_dir, ["img/pictures/ui_banner.png_"], "queued")
            after_q = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="unscanned")
            self.assertEqual(after_q["counts"]["unscanned"], 1)
            self.assertEqual(after_q["total"], 1)
            self.assertEqual(after_q["items"][0]["relative_path"], "img/titles1/bg_plain.png")

            set_ui_images_review(proj_dir, ["img/titles1/bg_plain.png"], "skip")
            after_s = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="unscanned")
            self.assertEqual(after_s["counts"]["unscanned"], 0)
            self.assertEqual(after_s["total"], 0)

            set_ui_images_review(proj_dir, ["img/pictures/ui_banner.png_"], "")
            after_clear = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="unscanned")
            self.assertEqual(after_clear["counts"]["unscanned"], 1)
            self.assertEqual(after_clear["items"][0]["relative_path"], "img/pictures/ui_banner.png_")

            # AI no_text items stay visible in Unscanned until the user triages them.
            save_scan_cache(
                proj_dir,
                {
                    "img/titles1/bg_plain.png": {"review_status": "skip"},
                    "img/pictures/ui_banner.png_": {
                        "has_text": False,
                        "category": "background",
                        "texts": [],
                        "size_bytes": (game_dir / "img" / "pictures" / "ui_banner.png_").stat().st_size,
                    },
                },
            )
            after_no_text = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="unscanned")
            self.assertEqual(after_no_text["counts"]["unscanned"], 1)
            self.assertEqual(after_no_text["counts"]["no_text"], 1)

    def test_manual_has_text_alias_and_scan_pacing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir, game_dir = _setup_rpgm_mz_project(Path(tmp))
            set_ui_images_review(proj_dir, ["img/pictures/ui_banner.png_"], "has_text")
            merged = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="has_text")
            self.assertEqual(merged["counts"]["has_text"], 1)
            self.assertEqual(merged["counts"]["queued"], 1)
            self.assertEqual(merged["counts"]["unscanned"], 1)
            self.assertEqual(merged["items"][0]["relative_path"], "img/pictures/ui_banner.png_")

            scan_client = LlmClient(
                LlmConfig(provider="openai_compat", model="vision-test", base_url="http://localhost:1234/v1"),
                http_transport=lambda _u, _h, _p, _t: {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps({"has_text": True, "category": "button", "texts": ["OK"]})
                            }
                        }
                    ]
                },
            )
            stats = scan_ui_images_with_vision(
                proj_dir,
                game_dir,
                "rpgm_mz",
                "ja",
                scan_client,
                workers=2,
                request_delay=0.02,
            )
            self.assertEqual(stats["scanned"], 2)
            self.assertEqual(stats["failed"], 0)

    def test_batch_ai_edit_parallel_and_delay_clears_queued(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir, game_dir = _setup_rpgm_mz_project(Path(tmp))
            set_ui_images_review(
                proj_dir,
                ["img/pictures/ui_banner.png_", "img/titles1/bg_plain.png"],
                "has_text",
            )
            big_png = _png_bytes((120, 60), (20, 120, 90, 255), "RGBA")
            b64_big = base64.b64encode(big_png).decode("ascii")
            gem_client = LlmClient(
                LlmConfig(provider="gemini", model="gemini-2.5-flash-image", api_key="k"),
                http_transport=lambda _u, _h, _p, _t: {
                    "candidates": [
                        {"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b64_big}}]}}
                    ]
                },
            )
            res = batch_ai_edit_ui_images(
                proj_dir,
                game_dir,
                "rpgm_mz",
                ["img/pictures/ui_banner.png_", "img/titles1/bg_plain.png"],
                "ja",
                "en",
                gem_client,
                mode="native",
                workers=2,
                request_delay=0.02,
            )
            self.assertEqual(res["edited"], 2)
            self.assertEqual(res["failed"], 0)
            after = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz", filter_mode="draft")
            self.assertEqual(after["counts"]["draft"], 2)
            self.assertEqual(after["counts"]["has_text"], 0)
            # Both queued entries must be cleared atomically without lost updates.
            self.assertEqual(load_scan_cache(proj_dir), {})

    def test_blend_erase_box_hide_base_and_brush_strokes(self) -> None:
        # 1. Row-blend preserves a horizontal ruled line across an erase box.
        img = Image.new("RGBA", (200, 80), (255, 255, 255, 255))
        for x in range(200):
            img.putpixel((x, 40), (120, 120, 120, 255))
        # Paint dark ink blob right over the ruled line inside box [250..750, 250..750].
        for y in range(28, 52):
            for x in range(70, 130):
                img.putpixel((x, y), (10, 10, 10, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        blended = render_text_overlay(
            buf.getvalue(),
            [{"kind": "erase", "box": [250, 250, 750, 750], "bg_mode": "blend"}],
        )
        with Image.open(io.BytesIO(blended)) as out:
            # Ruled line pixel at center (100, 40) restored to ~120, background pixel (100, 30) restored to ~255.
            self.assertAlmostEqual(out.getpixel((100, 40))[0], 120, delta=2)
            self.assertAlmostEqual(out.getpixel((100, 30))[0], 255, delta=2)

        # 2. hide_base renders pure transparent canvas under text with bg_mode="none".
        hidden_out = render_text_overlay(
            buf.getvalue(),
            [{"kind": "text", "translated_text": "Clean", "box": [200, 200, 800, 800], "bg_mode": "none"}],
            hide_base=True,
        )
        with Image.open(io.BytesIO(hidden_out)) as out:
            self.assertEqual(out.getpixel((2, 2))[3], 0)

        # 3. Erase and restore brush strokes modify base alpha channel precisely.
        brushed = render_text_overlay(
            buf.getvalue(),
            [],
            erase_strokes=[
                {"mode": "erase", "size": 30, "points": [[250, 500], [750, 500]]},
                {"mode": "restore", "size": 24, "points": [[500, 500]]},
            ],
        )
        with Image.open(io.BytesIO(brushed)) as out:
            self.assertEqual(out.getpixel((60, 40))[3], 0)
            self.assertEqual(out.getpixel((100, 40))[3], 255)
            self.assertEqual(out.getpixel((10, 10))[3], 255)

        # 4. Layer state persistence & clearing.
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir, _game_dir = _setup_rpgm_mz_project(Path(tmp))
            saved = save_layer_state(
                proj_dir,
                "img/pictures/ui_banner.png_",
                {"hide_base": True, "erase_strokes": [{"mode": "erase", "size": 20, "points": [[100, 100]]}]},
            )
            self.assertTrue(saved["hide_base"])
            self.assertEqual(len(saved["erase_strokes"]), 1)
            loaded = load_layer_state(proj_dir, "img/pictures/ui_banner.png_")
            self.assertTrue(loaded["hide_base"])
            clear_layer_state(proj_dir, "img/pictures/ui_banner.png_")
            self.assertEqual(
                load_layer_state(proj_dir, "img/pictures/ui_banner.png_"),
                {"hide_base": False, "erase_strokes": [], "canvas_scale": 1.0, "pad_x": 0, "pad_y": 0},
            )

            # Canvas scale + symmetric transparent padding produces exact output size and transparent border.
            expanded_png = render_text_overlay(
                buf.getvalue(),
                [],
                canvas_scale=2.0,
                pad_x=50,
                pad_y=25,
            )
            with Image.open(io.BytesIO(expanded_png)) as exp_img:
                # Base (200x80) + pad_x=50% (100px each side -> 400) + pad_y=25% (20px each side -> 120), x2 => 800x240.
                self.assertEqual(exp_img.size, (800, 240))
                self.assertEqual(exp_img.getpixel((5, 5))[3], 0)
                self.assertEqual(exp_img.getpixel((400, 120))[3], 255)

            saved_exp = save_layer_state(
                proj_dir,
                "img/pictures/ui_banner.png_",
                {"canvas_scale": 2.0, "pad_x": 50, "pad_y": 0},
            )
            self.assertEqual(saved_exp["canvas_scale"], 2.0)
            self.assertEqual(load_layer_state(proj_dir, "img/pictures/ui_banner.png_")["pad_x"], 50)

    def test_original_image_reads_from_backup_when_patch_installed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj_dir, game_dir = _setup_rpgm_mz_project(Path(tmp))
            rel = "img/titles1/bg_plain.png"
            orig_bytes = _png_bytes((160, 60), (10, 20, 30, 255), "RGBA")
            patched_bytes = _png_bytes((160, 60), (200, 100, 50, 255), "RGBA")
            (game_dir / "img" / "titles1" / "bg_plain.png").write_bytes(patched_bytes)
            bak_file = proj_dir / "backup" / "files" / "img" / "titles1" / "bg_plain.png"
            bak_file.parent.mkdir(parents=True, exist_ok=True)
            bak_file.write_bytes(orig_bytes)

            loaded, _mime = load_decrypted_image_bytes(proj_dir, game_dir, "rpgm_mz", rel, source="original")
            self.assertEqual(loaded, orig_bytes)
            listing = list_ui_images_enriched(proj_dir, game_dir, "rpgm_mz")
            entry = next(x for x in listing["items"] if x["relative_path"] == rel)
            self.assertEqual(entry["size_bytes"], len(orig_bytes))

    def test_clear_bg_outlined_text_stays_horizontally_centered(self) -> None:
        raw = _png_bytes((240, 80), (0, 0, 0, 0), "RGBA")
        out = render_text_overlay(
            raw,
            [
                {
                    "translated_text": "Recollection",
                    "box": [0, 0, 1000, 1000],
                    "align": "center",
                    "bg_mode": "transparent",
                    "text_color": "#ffffff",
                    "outline_width": 3,
                    "font_size": 24,
                }
            ],
        )
        with Image.open(io.BytesIO(out)) as img:
            bbox = img.getbbox()
            self.assertIsNotNone(bbox)
            left_margin = bbox[0]
            right_margin = 240 - bbox[2]
            self.assertLessEqual(abs(left_margin - right_margin), 2)


if __name__ == "__main__":
    unittest.main()
