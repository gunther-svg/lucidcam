"""Unit tests for image_preprocessor module."""

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image

from image_preprocessor import (
    FRAMING_MODES,
    MAX_UPLOAD_BYTES,
    FramingComparison,
    _YUNET_PATH,
    _detect_faces,
    compare_framing,
    compute_crop_box,
    detect_face_area_ratio_bgr,
    encode_jpeg_under_limit,
    letterbox_to_target,
    match_lighting_mild,
    preprocess_reference_image,
)


class TestImagePreprocessor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _save_test_image(self, name: str, size: tuple[int, int], color=(128, 128, 128), mode="RGB") -> Path:
        path = self.tmp_path / name
        img = Image.new(mode, size, color=color)
        img.save(path)
        return path

    def test_missing_file_raises(self):
        with self.assertRaises(ValueError):
            preprocess_reference_image(self.tmp_path / "does_not_exist.png")

    def test_unsupported_format_raises(self):
        bad = self.tmp_path / "notes.txt"
        bad.write_text("not an image")
        with self.assertRaises(ValueError):
            preprocess_reference_image(bad)

    def test_oversized_file_raises(self):
        path = self._save_test_image("big.png", (64, 64))
        with patch("image_preprocessor.MAX_IMAGE_SIZE_MB", 0):
            with self.assertRaises(ValueError):
                preprocess_reference_image(path)

    def test_compute_crop_box_preserves_ratio_and_bounds(self):
        # Wide image cropped to 16:9
        x1, y1, x2, y2 = compute_crop_box(2000, 1000, 1280, 720)
        self.assertGreaterEqual(x1, 0)
        self.assertGreaterEqual(y1, 0)
        self.assertLessEqual(x2, 2000)
        self.assertLessEqual(y2, 1000)
        ratio = (x2 - x1) / float(y2 - y1)
        self.assertAlmostEqual(ratio, 16.0 / 9.0, places=2)

        # Tall portrait image cropped to 16:9 anchored on face near top
        x1, y1, x2, y2 = compute_crop_box(900, 1600, 1280, 720, face_box=(300, 120, 300, 300))
        self.assertEqual(x1, 0)
        self.assertEqual(x2, 900)
        self.assertLess(y1, 200)
        self.assertAlmostEqual((x2 - x1) / float(y2 - y1), 16.0 / 9.0, places=2)

    def test_encode_jpeg_under_limit_compresses_noisy_image(self):
        rng = np.random.default_rng(42)
        noisy = rng.integers(0, 255, size=(720, 1280, 3), dtype=np.uint8)
        data = encode_jpeg_under_limit(noisy, max_bytes=MAX_UPLOAD_BYTES)
        self.assertGreater(len(data), 0)
        self.assertTrue(data.startswith(b"\xff\xd8"))

    def test_match_lighting_mild_shifts_brightness_toward_webcam(self):
        dark_ref = np.full((120, 160, 3), 40, dtype=np.uint8)
        bright_cam = np.full((120, 160, 3), 200, dtype=np.uint8)
        rng = np.random.default_rng(7)
        dark_ref = np.clip(dark_ref + rng.integers(-15, 16, dark_ref.shape), 0, 255).astype(np.uint8)
        matched = match_lighting_mild(dark_ref, bright_cam, strength=0.5)
        self.assertGreater(matched.mean(), dark_ref.mean())

    def test_preprocess_without_detector_avoids_false_face_warning(self):
        path = self._save_test_image("dark_rgba.png", (800, 1200), color=(20, 20, 20, 255), mode="RGBA")
        with patch("image_preprocessor._detect_faces", return_value=(False, [])):
            result = preprocess_reference_image(path, target_width=1280, target_height=720)
        self.assertEqual(result.report.output_width, 1280)
        self.assertEqual(result.report.output_height, 720)
        self.assertFalse(result.report.face_check_available)
        self.assertFalse(any("face" in w.lower() for w in result.report.warnings))
        self.assertTrue(any("dark" in w.lower() for w in result.report.warnings))

    def test_preprocess_with_detector_reports_missing_and_multiple_faces(self):
        path = self._save_test_image("mid.png", (800, 800), color=(140, 140, 140))

        with patch("image_preprocessor._detect_faces", return_value=(True, [])):
            no_face = preprocess_reference_image(path, target_width=1280, target_height=720)
        self.assertTrue(no_face.report.face_check_available)
        self.assertFalse(no_face.report.face_detected)
        self.assertTrue(any("face" in w.lower() for w in no_face.report.warnings))

        with patch("image_preprocessor._detect_faces", return_value=(True, [(200, 200, 220, 220), (50, 50, 60, 60)])):
            multi = preprocess_reference_image(path, target_width=1280, target_height=720)
        self.assertTrue(multi.report.face_detected)
        self.assertEqual(multi.report.face_count, 2)
        self.assertTrue(any("multiple faces" in w.lower() for w in multi.report.warnings))

    def test_yunet_model_loads_and_detect_faces_executes(self):
        self.assertTrue(_YUNET_PATH.exists(), f"Missing YuNet model at {_YUNET_PATH}")
        self.assertGreater(_YUNET_PATH.stat().st_size, 100 * 1024)
        self.assertTrue(hasattr(cv2, "FaceDetectorYN"))

        detector = cv2.FaceDetectorYN.create(str(_YUNET_PATH), "", (320, 240), score_threshold=0.6)
        self.assertIsNotNone(detector)

        rgb = np.full((240, 320, 3), 128, dtype=np.uint8)
        with patch("image_preprocessor._get_face_cascade", side_effect=AssertionError("Unexpected Haar fallback")):
            available, faces = _detect_faces(rgb)

        self.assertTrue(available)
        self.assertIsInstance(faces, list)

    def test_invalid_framing_mode_raises(self):
        path = self._save_test_image("valid.png", (640, 480))
        with self.assertRaises(ValueError):
            preprocess_reference_image(path, framing_mode="invalid_mode")
        with self.assertRaises(ValueError):
            compute_crop_box(640, 480, 1280, 720, framing_mode="invalid_mode")

    def test_compute_crop_box_framing_modes(self):
        self.assertEqual(FRAMING_MODES, ("upper_body", "portrait", "original"))
        img_w, img_h = 1200, 1200
        face = (500, 200, 200, 200)

        # original preserves full frame
        self.assertEqual(
            compute_crop_box(img_w, img_h, 1280, 720, face_box=face, framing_mode="original"),
            (0, 0, img_w, img_h),
        )

        # portrait produces a tighter crop around the face than upper_body
        px1, py1, px2, py2 = compute_crop_box(img_w, img_h, 1280, 720, face_box=face, framing_mode="portrait")
        ux1, uy1, ux2, uy2 = compute_crop_box(img_w, img_h, 1280, 720, face_box=face, framing_mode="upper_body")

        portrait_area = (px2 - px1) * (py2 - py1)
        upper_area = (ux2 - ux1) * (uy2 - uy1)
        self.assertLess(portrait_area, upper_area)
        self.assertGreater(uy2, py2)
        self.assertAlmostEqual((px2 - px1) / float(py2 - py1), 16.0 / 9.0, places=2)
        self.assertAlmostEqual((ux2 - ux1) / float(uy2 - uy1), 16.0 / 9.0, places=2)
        self.assertGreaterEqual(px1, 0)
        self.assertGreaterEqual(py1, 0)
        self.assertLessEqual(px2, img_w)
        self.assertLessEqual(py2, img_h)

        # portrait mode without face falls back cleanly to full-span crop
        self.assertEqual(
            compute_crop_box(img_w, img_h, 1280, 720, face_box=None, framing_mode="portrait"),
            compute_crop_box(img_w, img_h, 1280, 720, face_box=None, framing_mode="upper_body"),
        )

    def test_letterbox_to_target_preserves_full_content_with_neutral_padding(self):
        # Tall bright red image letterboxed into 16:9 canvas
        tall = np.full((800, 400, 3), (220, 40, 40), dtype=np.uint8)
        out = letterbox_to_target(tall, 1280, 720, bg_color=(128, 128, 128))
        self.assertEqual(out.shape, (720, 1280, 3))
        # Left and right margins should be neutral gray padding
        self.assertTrue(np.all(out[:, 0] == 128))
        self.assertTrue(np.all(out[:, -1] == 128))
        # Top and bottom center pixels should preserve red image content
        self.assertGreater(int(out[0, 640, 0]), 200)
        self.assertGreater(int(out[-1, 640, 0]), 200)

        # Ultra-wide image letterboxed into 16:9 canvas
        wide = np.full((300, 1800, 3), (40, 200, 40), dtype=np.uint8)
        out_w = letterbox_to_target(wide, 1280, 720, bg_color=(128, 128, 128))
        self.assertEqual(out_w.shape, (720, 1280, 3))
        self.assertTrue(np.all(out_w[0, :] == 128))
        self.assertTrue(np.all(out_w[-1, :] == 128))
        self.assertGreater(int(out_w[360, 0, 1]), 180)
        self.assertGreater(int(out_w[360, -1, 1]), 180)

    def test_preprocess_original_mode_letterboxes_and_skips_small_face_warning(self):
        # Tall image with distinct color so we can verify letterboxing survived JPEG encode
        path = self._save_test_image("sheet.png", (400, 800), color=(220, 60, 60))
        small_face = (180, 100, 40, 40)  # ratio = 1600 / 320000 = 0.005 (< 0.03)

        with patch("image_preprocessor._detect_faces", return_value=(True, [small_face])):
            orig_res = preprocess_reference_image(path, target_width=1280, target_height=720, framing_mode="original")
            upper_res = preprocess_reference_image(path, target_width=1280, target_height=720, framing_mode="upper_body")

        self.assertEqual(orig_res.report.framing_mode, "original")
        self.assertEqual(upper_res.report.framing_mode, "upper_body")
        self.assertFalse(any("small" in w.lower() for w in orig_res.report.warnings))
        self.assertTrue(any("small" in w.lower() for w in upper_res.report.warnings))

        decoded = np.array(Image.open(io.BytesIO(orig_res.image_bytes)).convert("RGB"))
        self.assertEqual(decoded.shape, (720, 1280, 3))
        # Neutral gray padding on left/right edges
        left_edge = decoded[:, 10]
        right_edge = decoded[:, -10]
        self.assertTrue(np.allclose(left_edge, 128, atol=5))
        self.assertTrue(np.allclose(right_edge, 128, atol=5))
        # Full top & bottom preserved in center column
        self.assertGreater(float(decoded[10, 640, 0]), 190.0)
        self.assertGreater(float(decoded[-10, 640, 0]), 190.0)

    def test_compare_framing_statuses(self):
        matched = compare_framing(0.08, 0.10)
        self.assertIsInstance(matched, FramingComparison)
        self.assertEqual(matched.status, "matched")
        self.assertAlmostEqual(matched.ratio, 1.25, places=2)
        self.assertEqual(matched.message, "Framing matched")

        too_close = compare_framing(0.05, 0.105)
        self.assertEqual(too_close.status, "too_close")
        self.assertAlmostEqual(too_close.ratio, 2.1, places=2)
        self.assertIn("2.1x", too_close.message)
        self.assertIn("back", too_close.message.lower())

        too_far = compare_framing(0.115, 0.05)
        self.assertEqual(too_far.status, "too_far")
        self.assertAlmostEqual(too_far.ratio, 0.05 / 0.115, places=3)
        self.assertIn("2.3x", too_far.message)
        self.assertIn("closer", too_far.message.lower())

        unavail_ref = compare_framing(0.0, 0.10)
        self.assertEqual(unavail_ref.status, "unavailable")
        self.assertIsNone(unavail_ref.ratio)
        self.assertIn("unavailable", unavail_ref.message.lower())

        unavail_cam = compare_framing(0.10, -0.02)
        self.assertEqual(unavail_cam.status, "unavailable")
        self.assertIsNone(unavail_cam.ratio)

    def test_detect_face_area_ratio_bgr_executes_unmocked(self):
        empty_avail, empty_ratio = detect_face_area_ratio_bgr(np.empty((0, 0, 3), dtype=np.uint8))
        self.assertFalse(empty_avail)
        self.assertEqual(empty_ratio, 0.0)

        none_avail, none_ratio = detect_face_area_ratio_bgr(None)  # type: ignore[arg-type]
        self.assertFalse(none_avail)
        self.assertEqual(none_ratio, 0.0)

        bgr = np.full((240, 320, 3), 128, dtype=np.uint8)
        with patch("image_preprocessor._get_face_cascade", side_effect=AssertionError("Unexpected Haar fallback")):
            available, ratio = detect_face_area_ratio_bgr(bgr)
        self.assertTrue(available)
        self.assertIsInstance(ratio, float)
        self.assertGreaterEqual(ratio, 0.0)
        self.assertLessEqual(ratio, 1.0)


if __name__ == "__main__":
    unittest.main()
