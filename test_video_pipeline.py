"""Unit tests for LucidCam 2.0 video pipeline, version comparison, and scalable canvas."""

import os
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from video_pipeline import CameraThread, VirtualCameraWorker, crop_and_resize, list_available_cameras
from ui_widgets import VideoCanvasWidget

# Reuse a single QApplication across widget tests
_APP = QApplication.instance() or QApplication([])


class TestCropAndResize(unittest.TestCase):
    def test_exact_size_returns_unchanged_shape(self):
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        out = crop_and_resize(frame, 1280, 720)
        self.assertEqual(out.shape, (720, 1280, 3))

    def test_wide_source_center_crops_without_stretching(self):
        # Put a bright vertical stripe in the exact center of a 2000x500 frame
        frame = np.zeros((500, 2000, 3), dtype=np.uint8)
        frame[:, 950:1050, :] = 255
        out = crop_and_resize(frame, 1000, 500)
        self.assertEqual(out.shape, (500, 1000, 3))
        # Center should still be bright
        self.assertGreater(out[:, 480:520, :].mean(), 200)

    def test_tall_source_center_crops_to_landscape(self):
        frame = np.zeros((1600, 900, 3), dtype=np.uint8)
        frame[750:850, :, :] = 255
        out = crop_and_resize(frame, 1280, 720)
        self.assertEqual(out.shape, (720, 1280, 3))
        self.assertGreater(out[340:380, :, :].mean(), 200)


class TestCameraThreadState(unittest.TestCase):
    def test_thread_safe_target_size_and_initial_frame(self):
        cam = CameraThread(camera_index=0, target_width=1280, target_height=720)
        self.assertEqual(cam.target_width, 1280)
        self.assertEqual(cam.target_height, 720)
        cam.set_target_size(1088, 624, fps=25)
        self.assertEqual(cam.target_width, 1088)
        self.assertEqual(cam.target_height, 624)
        fid, frame = cam.get_latest_frame()
        self.assertEqual(fid, 0)
        self.assertIsNone(frame)

    def test_open_capture_retries_without_hints_when_hinted_read_fails(self):
        hinted_cap = MagicMock()
        hinted_cap.isOpened.return_value = True
        hinted_cap.read.return_value = (False, None)

        default_cap = MagicMock()
        default_cap.isOpened.return_value = True
        default_cap.read.return_value = (True, np.zeros((480, 640, 3), dtype=np.uint8))

        cam = CameraThread(camera_index=0, target_width=1088, target_height=624, target_fps=30)
        with (
            patch("video_pipeline.platform.system", return_value="Darwin"),
            patch("video_pipeline.cv2.CAP_AVFOUNDATION", 1200, create=True),
            patch("video_pipeline.cv2.VideoCapture", side_effect=[hinted_cap, default_cap]) as vc_mock,
            patch("video_pipeline.time.sleep"),
        ):
            cap = cam._open_capture(0, 1088, 624, 30)

        self.assertIs(cap, default_cap)
        self.assertEqual(vc_mock.call_count, 2)
        hinted_cap.release.assert_called_once()
        default_cap.set.assert_not_called()

    def test_list_available_cameras_skips_unreadable_devices(self):
        dead_cap = MagicMock()
        dead_cap.isOpened.return_value = True
        dead_cap.read.return_value = (False, None)

        live_cap = MagicMock()
        live_cap.isOpened.return_value = True
        live_cap.read.return_value = (True, np.zeros((480, 640, 3), dtype=np.uint8))

        closed_cap = MagicMock()
        closed_cap.isOpened.return_value = False

        with (
            patch("video_pipeline.platform.system", return_value="Darwin"),
            patch("video_pipeline.cv2.CAP_AVFOUNDATION", 1200, create=True),
            patch("video_pipeline.cv2.VideoCapture", side_effect=[dead_cap, live_cap, closed_cap, closed_cap]),
            patch("video_pipeline.time.sleep"),
        ):
            found = list_available_cameras(max_index=3)

        self.assertEqual(found, [1])
        dead_cap.release.assert_called_once()
        live_cap.release.assert_called_once()
        self.assertEqual(closed_cap.release.call_count, 2)


class TestVirtualCameraWorker(unittest.TestCase):
    def test_submit_frame_tracks_dropped_frames(self):
        fake_cam = MagicMock()
        fake_cam.device = "FakeCam"
        with patch("pyvirtualcam.Camera", return_value=fake_cam):
            worker = VirtualCameraWorker(width=640, height=360, fps=30)
            frame = np.zeros((360, 640, 3), dtype=np.uint8)
            worker.submit_frame(1, frame)
            worker.submit_frame(2, frame)
            self.assertEqual(worker.dropped_frames, 1)


class TestVideoCanvasWidget(unittest.TestCase):
    def test_pip_scales_proportionally_and_stays_in_bounds(self):
        canvas = VideoCanvasWidget()
        canvas.resize(800, 450)
        small_pip = canvas.compute_pip_rect()

        canvas.resize(1600, 900)
        large_pip = canvas.compute_pip_rect()

        self.assertGreater(large_pip.width(), small_pip.width())
        self.assertAlmostEqual(large_pip.width() / float(large_pip.height()), 16.0 / 9.0, delta=0.1)
        self.assertTrue(canvas.rect().contains(large_pip))

    def test_pip_corners_anchor_properly(self):
        canvas = VideoCanvasWidget()
        canvas.resize(1000, 600)

        canvas.set_pip_corner("top-left")
        tl = canvas.compute_pip_rect()
        canvas.set_pip_corner("bottom-right")
        br = canvas.compute_pip_rect()

        self.assertLess(tl.x(), br.x())
        self.assertLess(tl.y(), br.y())

    def test_pip_visibility_toggle(self):
        canvas = VideoCanvasWidget()
        self.assertTrue(canvas.is_pip_visible())
        canvas.set_pip_visible(False)
        self.assertFalse(canvas.is_pip_visible())


class TestVersionParsing(unittest.TestCase):
    def test_semver_comparison(self):
        import app

        self.assertGreater(app.parse_version("1.10.0"), app.parse_version("1.2.0"))
        self.assertGreater(app.parse_version("2.0.0"), app.parse_version("1.9.9"))
        self.assertEqual(app.parse_version("1.0.1"), app.parse_version("v1.0.1"))


if __name__ == "__main__":
    unittest.main()
