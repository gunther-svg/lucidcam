"""Integration tests for DecartApp UI, lifecycle, security, and widget behavior."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QMimeData, QUrl
from PyQt6.QtWidgets import QApplication
from PIL import Image

import app as lucidcam_app
from ref_store import ReferenceStore
from ui_widgets import ElidedLabel, VideoCanvasWidget
from vision_describer import VisionAnchors

_APP = QApplication.instance() or QApplication([])


class FakeSettings:
    """In-memory stand-in for QSettings so tests never pollute host registry."""

    def __init__(self, *_args, **_kwargs):
        self.data = {}

    def value(self, key, default=None, type=None):  # noqa: A002
        val = self.data.get(key, default)
        if type is bool and isinstance(val, str):
            return val.lower() in ("true", "1", "yes")
        return val

    def setValue(self, key, val):  # noqa: N802
        self.data[key] = val

    def remove(self, key):
        self.data.pop(key, None)


class TestDecartAppIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)

        self.cam_patch = patch("app.CameraThread")
        self.list_cam_patch = patch("app.list_available_cameras", return_value=[0])
        self.settings_patch = patch("app.QSettings", FakeSettings)
        self.ref_store_patch = patch(
            "app.ReferenceStore",
            side_effect=lambda *a, **kw: ReferenceStore(self.tmp_path / "ref_store"),
        )
        self.msg_info_patch = patch("app.QMessageBox.information")
        self.msg_warn_patch = patch("app.QMessageBox.warning")

        mock_cam_cls = self.cam_patch.start()
        self.mock_cam = MagicMock()
        self.mock_cam.get_latest_frame.return_value = (0, None)
        self.mock_cam.get_fps.return_value = 30.0
        self.mock_cam.is_alive.return_value = True
        mock_cam_cls.return_value = self.mock_cam

        self.list_cam_patch.start()
        self.settings_patch.start()
        self.ref_store_patch.start()
        self.msg_info_patch.start()
        self.msg_warn_patch.start()

        self.window = lucidcam_app.DecartApp()

    def tearDown(self):
        self.window.close()
        self.cam_patch.stop()
        self.list_cam_patch.stop()
        self.settings_patch.stop()
        self.ref_store_patch.stop()
        self.msg_info_patch.stop()
        self.msg_warn_patch.stop()
        self.tmp.cleanup()

    def _create_image(self, name="ref.png", size=(640, 480), color=(120, 140, 160)) -> str:
        p = self.tmp_path / name
        Image.new("RGB", size, color=color).save(p)
        return str(p)

    def test_minimum_size_fits_small_laptop_screen(self):
        self.assertLessEqual(self.window.minimumWidth(), 800)
        self.assertLessEqual(self.window.minimumHeight(), 600)

    def test_reference_upload_and_clear_toggle_enhance_default(self):
        self.assertTrue(self.window.enhance_cb.isChecked())
        ref_path = self._create_image()

        self.window.load_reference_image(ref_path)
        self.assertEqual(self.window.reference_image_path, ref_path)
        self.assertIsNotNone(self.window._get_reference_image_bytes())
        self.assertFalse(self.window.enhance_cb.isChecked())
        self.assertTrue(self.window.clear_image_btn.isEnabled())

        self.window.clear_reference_image()
        self.assertIsNone(self.window._get_reference_image_bytes())
        self.assertTrue(self.window.enhance_cb.isChecked())
        self.assertFalse(self.window.clear_image_btn.isEnabled())

    def test_save_api_key_prefers_keyring_and_clears_plaintext(self):
        self.window.settings.setValue("api_key", "old-plaintext-key")
        self.window.api_key_input.setText("new-secret-key")
        fake_keyring = MagicMock()
        with patch("app.keyring", fake_keyring):
            self.window.save_api_key()
        fake_keyring.set_password.assert_called_once_with("DecartApp", "API_KEY", "new-secret-key")
        self.assertNotIn("api_key", self.window.settings.data)

    def test_save_api_key_falls_back_when_keyring_unavailable(self):
        self.window.api_key_input.setText("fallback-key")
        with patch("app.keyring", None):
            self.window.save_api_key()
        self.assertEqual(self.window.settings.data.get("api_key"), "fallback-key")

    def test_disconnect_cancels_both_receive_and_output_tasks(self):
        async def run():
            never_ends_1 = asyncio.create_task(asyncio.sleep(60))
            never_ends_2 = asyncio.create_task(asyncio.sleep(60))
            self.window.receive_task = never_ends_1
            self.window.output_task = never_ends_2
            self.window.realtime_client = AsyncMock()
            self.window.camera_source = AsyncMock()
            self.window.vcam_worker = MagicMock()

            await self.window.disconnect()

            self.assertTrue(never_ends_1.cancelled())
            self.assertTrue(never_ends_2.cancelled())
            self.assertIsNone(self.window.receive_task)
            self.assertIsNone(self.window.output_task)
            self.assertIsNone(self.window.realtime_client)
            self.assertIsNone(self.window.camera_source)
            self.assertIsNone(self.window.vcam_worker)

        asyncio.run(run())

    def test_reanchor_respects_cooldown_and_sends_cached_bytes(self):
        ref_path = self._create_image()
        self.window.load_reference_image(ref_path)
        self.window.prompt_input.setText("short curly hair, green jacket")

        fake_client = MagicMock()
        fake_client.is_connected.return_value = True
        fake_client.set = AsyncMock()
        self.window.realtime_client = fake_client

        # Simulate cooldown active
        import time
        self.window._last_reanchor_ts = time.monotonic()
        asyncio.run(self.window._reanchor_identity_async())
        fake_client.set.assert_not_called()

        # Expire cooldown -> should call set() with cached bytes
        self.window._last_reanchor_ts = time.monotonic() - (lucidcam_app.REANCHOR_COOLDOWN_S + 1.0)
        asyncio.run(self.window._reanchor_identity_async())
        fake_client.set.assert_called_once()
        sent_input = fake_client.set.call_args.args[0]
        self.assertEqual(sent_input.image, self.window._get_reference_image_bytes())
        self.assertFalse(sent_input.enhance)
        self.window.realtime_client = None

    def test_framing_mode_switch_repreprocesses_and_persists(self):
        ref_path = self._create_image(size=(800, 1200))
        self.window.load_reference_image(ref_path)
        self.assertEqual(self.window.preprocessed_ref.report.framing_mode, "upper_body")
        self.assertIn("Upper Body", self.window.image_info_label.fullText())
        self.assertTrue(self.window.check_framing_btn.isEnabled())

        # Switch to Character Sheet (No Crop)
        idx = self.window.framing_combo.findData("original")
        self.window.framing_combo.setCurrentIndex(idx)
        self.assertEqual(self.window.preprocessed_ref.report.framing_mode, "original")
        self.assertIn("Sheet (No Crop)", self.window.image_info_label.fullText())
        self.assertEqual(self.window.settings.data.get("framing_mode"), "original")

        # Switch to Close Portrait
        idx_p = self.window.framing_combo.findData("portrait")
        self.window.framing_combo.setCurrentIndex(idx_p)
        self.assertEqual(self.window.preprocessed_ref.report.framing_mode, "portrait")
        self.assertIn("Portrait", self.window.image_info_label.fullText())

        self.window.clear_reference_image()
        self.assertFalse(self.window.check_framing_btn.isEnabled())

    def test_identity_anchors_update_preview_and_send_structured_prompt(self):
        ref_path = self._create_image()
        self.window.load_reference_image(ref_path)
        self.window.prompt_input.setText("")
        self.window.anchors_toggle_btn.setChecked(True)
        self.assertFalse(self.window.anchors_frame.isHidden())

        self.window.face_anchor_input.setText("sharp jawline, brown eyes")
        self.window.build_anchor_input.setText("broad-shouldered athletic build")
        self.window.outfit_anchor_input.setText("fitted matte-black jacket")

        preview = self.window.prompt_preview_label.fullText()
        self.assertIn("sharp jawline, brown eyes", preview)
        self.assertIn("broad-shouldered athletic build", preview)
        self.assertIn("fitted matte-black jacket", preview)

        fake_client = MagicMock()
        fake_client.is_connected.return_value = True
        fake_client.set = AsyncMock()
        self.window.realtime_client = fake_client

        asyncio.run(self.window._send_state_update(force_image=False))
        fake_client.set.assert_called_once()
        sent_input = fake_client.set.call_args.args[0]
        self.assertIn("exact facial identity (sharp jawline, brown eyes)", sent_input.prompt)
        self.assertIn("broad-shouldered athletic build", sent_input.prompt)
        self.assertIn("wearing fitted matte-black jacket", sent_input.prompt)
        self.window.realtime_client = None

    def test_enhance_ab_tooltip_and_override_persistence(self):
        self.assertIn("A/B tip", self.window.enhance_cb.toolTip())
        # Explicit user override persists and isn't overwritten by upload/clear
        self.window.enhance_cb.setChecked(True)
        self.window._on_enhance_clicked()
        self.assertTrue(self.window.settings.data.get("enhance_prompt_override"))

        ref_path = self._create_image()
        self.window.load_reference_image(ref_path)
        self.assertTrue(self.window.enhance_cb.isChecked())

    def test_check_framing_match_updates_status_states(self):
        import numpy as np

        ref_path = self._create_image()
        self.window.load_reference_image(ref_path)
        # Force known ref face ratio and live webcam frame
        self.window.preprocessed_ref.report.face_area_ratio = 0.10
        fake_cam = np.zeros((480, 640, 3), dtype=np.uint8)
        self.mock_cam.get_latest_frame.return_value = (1, fake_cam)

        with patch("app.detect_face_area_ratio_bgr", return_value=(True, 0.11)):
            self.window.check_framing_match()
        self.assertEqual(self.window.framing_status_label.property("state"), "matched")
        self.assertIn("matched", self.window.framing_status_label.fullText().lower())

        with patch("app.detect_face_area_ratio_bgr", return_value=(True, 0.25)):
            self.window.check_framing_match()
        self.assertEqual(self.window.framing_status_label.property("state"), "adjust")
        self.assertIn("back", self.window.framing_status_label.fullText().lower())

        with patch("app.detect_face_area_ratio_bgr", return_value=(True, 0.03)):
            self.window.check_framing_match()
        self.assertEqual(self.window.framing_status_label.property("state"), "adjust")
        self.assertIn("closer", self.window.framing_status_label.fullText().lower())

        # Character sheet mode shows guidance without ratio mismatch
        idx = self.window.framing_combo.findData("original")
        self.window.framing_combo.setCurrentIndex(idx)
        self.window.check_framing_match()
        self.assertIn("character sheet", self.window.framing_status_label.fullText().lower())

    def test_mode_aware_prompt_and_context_presets(self):
        self.assertIn("Describe target", self.window.prompt_input.placeholderText())
        self.assertIn("Albert Einstein", self.window.presets)
        self.assertNotIn("Identity Only", self.window.presets)

        ref_path = self._create_image()
        self.window.load_reference_image(ref_path)
        self.assertIn("Extra direction", self.window.prompt_input.placeholderText())
        self.assertIn("Identity Only", self.window.presets)
        self.assertNotIn("Albert Einstein", self.window.presets)
        self.assertTrue(self.window.reanalyze_btn.isEnabled())

        self.window.clear_reference_image()
        self.assertIn("Describe target", self.window.prompt_input.placeholderText())
        self.assertIn("Albert Einstein", self.window.presets)
        self.assertFalse(self.window.reanalyze_btn.isEnabled())

    def test_recent_refs_selector_restores_cached_anchors(self):
        ref_path = self._create_image(name="hero.png")
        self.window.load_reference_image(ref_path)
        sha = self.window.current_ref_sha256
        self.assertIsNotNone(sha)

        self.window.ref_store.update_anchors(
            sha,
            face="oval face, emerald eyes",
            build="slender build",
            outfit="navy trench coat",
            provider="gemini",
            model="gemini-2.5-flash",
        )
        self.window.clear_reference_image()
        self.assertEqual(self.window.face_anchor_input.text(), "")

        idx = self.window.recent_refs_combo.findData(sha)
        self.assertGreater(idx, 0)
        self.window.recent_refs_combo.setCurrentIndex(idx)

        self.assertEqual(self.window.face_anchor_input.text(), "oval face, emerald eyes")
        self.assertEqual(self.window.build_anchor_input.text(), "slender build")
        self.assertEqual(self.window.outfit_anchor_input.text(), "navy trench coat")

    def test_vision_settings_provider_switch_and_keyring_storage(self):
        self.window.vision_toggle_btn.setChecked(True)
        self.assertFalse(self.window.vision_frame.isHidden())
        self.assertTrue(self.window.vision_base_url_input.isHidden())

        self.window.vision_api_key_input.setText("gem-secret")
        fake_keyring = MagicMock()
        with patch("app.keyring", fake_keyring):
            self.window.save_vision_api_key()
        fake_keyring.set_password.assert_called_once_with("DecartApp", "VISION_API_KEY_gemini", "gem-secret")

        idx = self.window.vision_provider_combo.findData("openai_compatible")
        self.window.vision_provider_combo.setCurrentIndex(idx)
        self.assertFalse(self.window.vision_base_url_input.isHidden())

        self.window.vision_api_key_input.setText("oai-fallback")
        with patch("app.keyring", None):
            self.window.save_vision_api_key()
        self.assertEqual(self.window.settings.data.get("vision_api_key_openai_compatible"), "oai-fallback")

    def test_vision_analyze_uses_cache_and_reanalyze_forces_refresh(self):
        ref_path = self._create_image(name="portrait.png")
        self.window.load_reference_image(ref_path)
        self.window.vision_api_key_input.setText("test-vision-key")

        first_anchors = VisionAnchors(
            face="freckles, blue eyes",
            build="average build",
            outfit="denim jacket",
            provider="gemini",
            model="gemini-2.5-flash",
        )
        second_anchors = VisionAnchors(
            face="freckles, blue eyes, short hair",
            build="athletic build",
            outfit="black leather jacket",
            provider="gemini",
            model="gemini-2.5-flash",
        )

        with patch("app.describe_reference_image", new_callable=AsyncMock) as mock_desc:
            mock_desc.return_value = first_anchors
            ran = asyncio.run(self.window._analyze_current_reference(force=False))
            self.assertTrue(ran)
            mock_desc.assert_awaited_once()
            self.assertEqual(self.window.face_anchor_input.text(), "freckles, blue eyes")

            # Cache hit: force=False should NOT call Vision again
            ran_cached = asyncio.run(self.window._analyze_current_reference(force=False))
            self.assertFalse(ran_cached)
            mock_desc.assert_awaited_once()

            # Re-analyze: force=True SHOULD call Vision again and update cache
            mock_desc.return_value = second_anchors
            ran_forced = asyncio.run(self.window._analyze_current_reference(force=True))
            self.assertTrue(ran_forced)
            self.assertEqual(mock_desc.await_count, 2)
            self.assertEqual(self.window.outfit_anchor_input.text(), "black leather jacket")
            cached = self.window.ref_store.get(self.window.current_ref_sha256)
            self.assertIsNotNone(cached)
            self.assertEqual(cached.outfit, "black leather jacket")


class TestWidgets(unittest.TestCase):
    def test_elided_label_keeps_full_text_in_tooltip(self):
        lbl = ElidedLabel()
        lbl.resize(120, 24)
        long_text = "A very long status message that should definitely be elided cleanly"
        lbl.setText(long_text)
        self.assertEqual(lbl.fullText(), long_text)
        self.assertEqual(lbl.toolTip(), long_text)
        self.assertLess(len(lbl.text()), len(long_text))

    def test_canvas_extract_dropped_image_filters_extensions(self):
        canvas = VideoCanvasWidget()
        mime_bad = QMimeData()
        mime_bad.setUrls([QUrl.fromLocalFile("C:/tmp/file.txt")])
        self.assertIsNone(canvas._extract_dropped_image(mime_bad))

        mime_good = QMimeData()
        mime_good.setUrls([QUrl.fromLocalFile("C:/tmp/avatar.webp")])
        self.assertTrue(canvas._extract_dropped_image(mime_good).endswith("avatar.webp"))


if __name__ == "__main__":
    unittest.main()
