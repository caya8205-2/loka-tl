import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QLineEdit, QMessageBox, QPushButton

from loka.core.db import ProjectDB
from loka.core.models import (
    STATUS_AI_REVIEWED,
    STATUS_FLAGGED,
    STATUS_MANUAL_EDITED,
    STATUS_MTL_DONE,
    ExtractedOccurrence,
)
from loka.ui.main_window import LokaMainWindow
from loka.ui.theme import TOKENS, build_stylesheet, contrast_ratio, load_llm_profiles, save_llm_profiles


def _get_app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _make_sample_mv(game_dir: Path) -> None:
    data = game_dir / "www" / "data"
    js = game_dir / "www" / "js"
    (js / "plugins").mkdir(parents=True, exist_ok=True)
    data.mkdir(parents=True, exist_ok=True)
    (game_dir / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
    (game_dir / "Game.exe").write_bytes(b"")
    (data / "System.json").write_text(
        json.dumps({"gameTitle": "テスト", "terms": {"commands": ["戦う"]}}, ensure_ascii=False),
        encoding="utf-8",
    )
    (data / "Map001.json").write_text(
        json.dumps(
            {
                "displayName": "始まりの村",
                "events": [
                    None,
                    {
                        "id": 1,
                        "pages": [
                            {
                                "list": [
                                    {"code": 101, "indent": 0, "parameters": ["Actor1", 0, 0, 2]},
                                    {"code": 401, "indent": 0, "parameters": [r"\N[1]、こんにちは！"]},
                                    {"code": 401, "indent": 0, "parameters": [r"\C[2]警告\C[0]！"]},
                                    {"code": 0, "indent": 0, "parameters": []},
                                ]
                            }
                        ],
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (js / "plugins.js").write_text(
        "var $plugins =\n[\n"
        '{"name":"Base","status":true,"description":"","parameters":{}}\n'
        "];\n",
        encoding="utf-8",
    )


class TestUiThemeAndWorkflow(unittest.TestCase):
    def test_wcag_aa_contrast_both_modes(self) -> None:
        text_pairs = [
            ("ink", "paper"),
            ("ink", "paper_2"),
            ("ink", "surface"),
            ("ink_2", "surface"),
            ("muted", "paper"),
            ("muted", "paper_2"),
            ("muted", "surface"),
            ("accent_ink", "accent"),
            ("accent_ink", "accent_hover"),
            ("status_ok", "surface"),
            ("status_warn", "surface"),
            ("status_err", "surface"),
            ("ink", "banner_ok_bg"),
            ("ink", "banner_err_bg"),
            ("ink", "banner_info_bg"),
            ("status_ok", "diff_add_bg"),
            ("status_err", "diff_del_bg"),
        ]
        for mode, tokens in TOKENS.items():
            for fg, bg in text_pairs:
                ratio = contrast_ratio(tokens[fg], tokens[bg])
                self.assertGreaterEqual(
                    ratio,
                    4.5,
                    f"{mode} contrast failed for {fg} ({tokens[fg]}) on {bg} ({tokens[bg]}): {ratio:.2f}",
                )
            focus_ratio = contrast_ratio(tokens["focus"], tokens["surface"])
            self.assertGreaterEqual(focus_ratio, 3.0, f"{mode} focus contrast too low: {focus_ratio:.2f}")
            sheet = build_stylesheet(mode)
            self.assertIn("QScrollBar:vertical", sheet)
            self.assertIn("QScrollBar::handle:vertical", sheet)
            self.assertIn("QCheckBox::indicator:checked", sheet)

    def test_llm_profiles_migration_and_multiple_custom_providers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ini_path = Path(tmp) / "legacy.ini"
            with patch(
                "loka.ui.theme._settings",
                side_effect=lambda: QSettings(str(ini_path), QSettings.Format.IniFormat),
            ):
                s = QSettings(str(ini_path), QSettings.Format.IniFormat)
                s.setValue("llm/last_provider", "openai_compat")
                s.setValue("llm/providers/openai_compat/model", "gemma4-26b")
                s.setValue("llm/providers/openai_compat/base_url", "https://llm.caya.my.id/v1")
                s.setValue("llm/providers/openai_compat/api_key", "key-legacy")
                s.sync()

                profiles, active_id = load_llm_profiles()
                self.assertEqual(len(profiles), 1)
                self.assertEqual(profiles[0]["id"], active_id)
                self.assertEqual(profiles[0]["model"], "gemma4-26b")
                self.assertEqual(profiles[0]["base_url"], "https://llm.caya.my.id/v1")
                self.assertEqual(profiles[0]["api_key"], "key-legacy")

                # Add a second custom OpenAI-compatible server without overwriting the first.
                profiles.append(
                    {
                        "id": "p-custom-2",
                        "name": "Runpod Qwen 32B",
                        "provider": "openai_compat",
                        "model": "qwen2.5-32b",
                        "base_url": "https://runpod.example.com/v1",
                        "api_key": "key-2",
                    }
                )
                save_llm_profiles(profiles, "p-custom-2")

                reloaded, active2 = load_llm_profiles()
                self.assertEqual(len(reloaded), 2)
                self.assertEqual(active2, "p-custom-2")
                self.assertEqual(reloaded[0]["api_key"], "key-legacy")
                self.assertEqual(reloaded[1]["base_url"], "https://runpod.example.com/v1")

    def test_end_to_end_click_through_offscreen(self) -> None:
        app = _get_app()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir = root / "game"
            proj_dir = root / "workspace" / "demo"
            _make_sample_mv(game_dir)

            # Empty window check & zero em dashes
            # Isolate QSettings into temp INI so tests never alter user's saved config.
            ini_path = root / "test_prefs.ini"
            with patch(
                "loka.ui.theme._settings",
                side_effect=lambda: QSettings(str(ini_path), QSettings.Format.IniFormat),
            ):
                win = LokaMainWindow(theme_mode="light")
                try:
                    app.processEvents()
                    self.assertIsNone(win.findChild(QLabel, "wordmark"))
                    for idx in range(5):
                        win.switch_tab(idx)
                        app.processEvents()
                        self.assertEqual(win.stack.currentIndex(), idx)

                    for cls in (QLabel, QPushButton, QCheckBox):
                        for widget in win.findChildren(cls):
                            self.assertNotIn("\u2014", widget.text(), f"Em dash found in {widget.text()!r}")
                    for edit in win.findChildren(QLineEdit):
                        self.assertNotIn("\u2014", edit.placeholderText())

                    # ProjectView language combos must be non-editable dropdowns with ISO codes.
                    self.assertFalse(win.project_view.source_lang_combo.isEditable())
                    self.assertFalse(win.project_view.target_lang_combo.isEditable())
                    self.assertEqual(win.project_view.source_lang_combo.currentData(), "ja")
                    self.assertEqual(win.project_view.target_lang_combo.currentData(), "en")

                    # Light -> Dark -> Light toggle
                    self.assertEqual(win.theme_mode, "light")
                    self.assertEqual(win.theme_toggle_btn.text(), "Dark mode")
                    win.theme_toggle_btn.click()
                    self.assertEqual(win.theme_mode, "dark")
                    self.assertEqual(win.theme_toggle_btn.text(), "Light mode")
                    win.theme_toggle_btn.click()
                    self.assertEqual(win.theme_mode, "light")

                    # Detection on supported MV game and unsupported Unity IL2CPP game
                    win.switch_tab(0)
                    det = win.project_view.detect_path(game_dir)
                    assert det is not None and det.supported
                    self.assertTrue(win.project_view.init_btn.isEnabled())

                    unity_dir = root / "unity_il2cpp_fake"
                    (unity_dir / "Fake_Data" / "il2cpp_data").mkdir(parents=True)
                    (unity_dir / "GameAssembly.dll").write_bytes(b"")
                    det_u = win.project_view.detect_path(unity_dir)
                    assert det_u is not None and not det_u.supported
                    self.assertFalse(win.project_view.init_btn.isEnabled())

                    # Populate project DB directly & open in UI
                    proj_dir.mkdir(parents=True)
                    with ProjectDB(proj_dir / "project.db") as db:
                        pid = db.create_or_update_project(
                            name="Demo MV",
                            game_path=game_dir,
                            engine_type="rpgm_mv",
                            source_lang="ja",
                            target_lang="en",
                        )
                        db.upsert_extracted(
                            pid,
                            [
                                ExtractedOccurrence("始まりの村", "Map001.json", "displayName", 0, "map_display_name"),
                                ExtractedOccurrence(r"\N[1]、こんにちは！", "Map001.json", "e1[1]", 1, "dialog", "Actor1"),
                                ExtractedOccurrence(r"\C[2]警告\C[0]！", "Map001.json", "e1[2]", 2, "dialog", "Actor1"),
                            ],
                            engine_type="rpgm_mv",
                        )
                        units = db.get_pending_units(pid)
                        db.save_mtl_results(
                            pid,
                            [
                                {"unit_id": units[0].id, "mtl_text": "Start village", "status": STATUS_MTL_DONE},
                                {"unit_id": units[1].id, "mtl_text": r"\N[1], hello!", "status": STATUS_MTL_DONE},
                                {"unit_id": units[2].id, "mtl_text": r"\C[2]Warn!", "status": STATUS_FLAGGED, "error_note": "missing \\C[0]"},
                            ],
                        )
                        db.save_ai_edits(
                            pid,
                            [{"unit_id": units[1].id, "text": r"Hello there, \N[1]!"}],
                            engine_type="rpgm_mv",
                        )

                    self.assertTrue(win.open_project(proj_dir))
                    app.processEvents()
                    self.assertFalse(win.project_view.stats_card.isHidden())
                    self.assertEqual(win.project_view._stat_labels["unique_units"].text(), "3")

                    # Translations tab: filter, diff, live tag validation, manual save
                    win.switch_tab(1)
                    app.processEvents()
                    tv = win.translations_view
                    self.assertEqual(tv.model.rowCount(), 3)

                    idx_flagged = tv.status_combo.findData(STATUS_FLAGGED)
                    self.assertEqual(tv.status_combo.itemText(idx_flagged), "Needs review")
                    status_labels = [tv.status_combo.itemText(i) for i in range(tv.status_combo.count())]
                    self.assertEqual(
                        status_labels,
                        ["All statuses", "Untranslated", "Google Translate", "AI edited", "Manual edit", "Needs review", "Failed"],
                    )
                    self.assertEqual(tv.model.data(tv.model.index(0, 5)), "Google Translate")
                    self.assertEqual(tv.model.data(tv.model.index(2, 5)), "Needs review")
                    tv.status_combo.setCurrentIndex(idx_flagged)
                    self.assertEqual(tv.model.rowCount(), 1)
                    tv.clear_filter_btn.click()
                    self.assertEqual(tv.model.rowCount(), 3)

                    tv.table.selectRow(1)
                    app.processEvents()
                    self.assertIn("Hello there", tv.diff_box.toPlainText())
                    self.assertEqual(tv.tag_check_label.text(), "Tags OK")

                    tv.final_edit.setPlainText("Hello without tag!")
                    self.assertIn("Tag issue", tv.tag_check_label.text())

                    tv.final_edit.setPlainText(r"Hey, \N[1]!")
                    self.assertEqual(tv.tag_check_label.text(), "Tags OK")
                    tv.save_btn.click()
                    self.assertEqual(tv.model.data(tv.model.index(1, 5)), "Manual edit")

                    with ProjectDB(proj_dir / "project.db") as db:
                        saved = db.get_units_by_ids(pid, [units[1].id])[units[1].id]
                        self.assertEqual(saved.status, STATUS_MANUAL_EDITED)
                        self.assertEqual(saved.final_text, r"Hey, \N[1]!")

                    # Glossary tab: offline scan, add, and delete
                    win.switch_tab(2)
                    gv = win.glossary_view
                    gv.scan_offline_btn.click()
                    self.assertEqual(gv.table.rowCount(), 1)
                    gv.table.selectRow(0)
                    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                        gv.delete_btn.click()
                    self.assertEqual(gv.table.rowCount(), 0)
                    gv.source_input.setText("始まりの村")
                    gv.target_input.setText("Starting Village")
                    gv.save_btn.click()
                    self.assertEqual(gv.table.rowCount(), 1)

                    # AI & MCP tab: friendly labels, save/reload settings, pause/cancel idle state, dry-run & clipboard copy
                    win.switch_tab(3)
                    av = win.ai_mcp_view
                    self.assertIn("0 of 3", av.mtl_pending_label.text())
                    self.assertIn("ja -> en", av.mtl_pending_label.text())
                    self.assertFalse(av.retranslate_chk.isChecked())
                    idx_id = av.mtl_target_combo.findData("id")
                    self.assertGreaterEqual(idx_id, 0)
                    av.mtl_target_combo.setCurrentIndex(idx_id)
                    app.processEvents()
                    self.assertIn("ja -> id", win.project_indicator.text())
                    self.assertIn("ja -> id", av.mtl_pending_label.text())
                    with ProjectDB(proj_dir / "project.db") as db:
                        self.assertEqual(db.get_project(pid)["target_lang"], "id")
                    # Switch back to en before continuing.
                    av.mtl_target_combo.setCurrentIndex(av.mtl_target_combo.findData("en"))
                    self.assertFalse(av.pause_btn.isEnabled())
                    self.assertFalse(av.cancel_btn.isEnabled())
                    self.assertEqual(av.job_label.text(), "Idle")
                    self.assertEqual(av.progress_bar.parentWidget().objectName(), "jobBar")

                    # Open multi-profile modal, add 2 custom OpenAI-compatible providers, verify copy, and save.
                    dlg = av.create_profiles_dialog()
                    try:
                        for cls in (QLabel, QPushButton, QCheckBox):
                            for widget in dlg.findChildren(cls):
                                self.assertNotIn("\u2014", widget.text(), f"Em dash found in {widget.text()!r}")
                        for edit in dlg.findChildren(QLineEdit):
                            self.assertNotIn("\u2014", edit.placeholderText())

                        dlg.add_profile()
                        dlg.name_input.setText("Colab Server A")
                        dlg.model_input.setText("model-a")
                        dlg.base_url_input.setText("https://a.example.com/v1")
                        dlg.api_key_input.setText("secret-a")

                        dlg.add_profile()
                        dlg.name_input.setText("Colab Server B")
                        dlg.model_input.setText("model-b")
                        dlg.base_url_input.setText("https://b.example.com/v1")
                        dlg.api_key_input.setText("secret-b")
                        second_id = dlg._active_id
                        dlg.save_and_accept()
                    finally:
                        dlg.close()

                    av._reload_model_profiles()
                    labels = [av.model_profile_combo.itemText(i) for i in range(av.model_profile_combo.count())]
                    self.assertTrue(any("Colab Server A" in lbl for lbl in labels))
                    self.assertTrue(any("Colab Server B" in lbl for lbl in labels))
                    self.assertEqual(av.model_profile_combo.currentData(), second_id)

                    # New window must restore saved multi-profile list and active selection.
                    win2 = LokaMainWindow(theme_mode="light")
                    try:
                        av2 = win2.ai_mcp_view
                        self.assertEqual(av2.model_profile_combo.currentData(), second_id)
                        active_p = av2._current_profile()
                        self.assertEqual(active_p["name"], "Colab Server B")
                        self.assertEqual(active_p["model"], "model-b")
                        self.assertEqual(active_p["base_url"], "https://b.example.com/v1")
                        self.assertEqual(active_p["api_key"], "secret-b")
                        self.assertEqual(len(av2._profiles), 4)
                    finally:
                        win2.close()

                    av.dry_run_btn.click()
                    self.assertIn("Dry run:", av.log_box.toPlainText())
                    av.copy_mcp_btn.click()
                    copied = json.loads(app.clipboard().text())
                    self.assertIn("loka-tl", copied["mcpServers"])

                    # Deploy tab: stage only (no game files overwritten)
                    win.switch_tab(4)
                    dv = win.deploy_view
                    self.assertFalse(dv.restore_btn.isEnabled())
                    self.assertFalse(dv.word_wrap_chk.isHidden())
                    self.assertTrue(dv.unity_opts_wrap.isHidden())
                    dv.stage_btn.click()
                    self.assertIn("files_written", dv.output_box.toPlainText())
                    self.assertTrue((proj_dir / "staging" / "www" / "data" / "Map001.json").is_file())

                    # Verify Deploy tab switches controls for unity_mono projects
                    unity_proj = root / "workspace" / "unity_demo"
                    unity_proj.mkdir(parents=True)
                    unity_game = root / "unity_mono_fake"
                    (unity_game / "Demo_Data" / "Managed").mkdir(parents=True)
                    (unity_game / "Demo_Data" / "Managed" / "Assembly-CSharp.dll").write_bytes(b"")
                    with ProjectDB(unity_proj / "project.db") as db:
                        db.create_or_update_project(
                            name="Unity Demo",
                            game_path=unity_game,
                            engine_type="unity_mono",
                            source_lang="ja",
                            target_lang="en",
                            mode="runtime_plugin",
                        )
                    self.assertTrue(win.open_project(unity_proj))
                    win.switch_tab(4)
                    self.assertTrue(dv.word_wrap_chk.isHidden())
                    self.assertFalse(dv.unity_opts_wrap.isHidden())
                finally:
                    win.close()
                    app.processEvents()


if __name__ == "__main__":
    unittest.main()
