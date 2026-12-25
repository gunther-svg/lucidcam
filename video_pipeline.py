"""
Thread-safe, low-latency video pipeline for LucidCam 2.0.

Components:
- CameraThread: Dedicated webcam capture thread with native resolution hints,
  aspect-ratio-preserving center-crop, live mirror/camera switching, frame_id
  tracking, and thread-safe access.
- LiveKitCameraSource: Dirty-frame-aware bridge to LiveKit VideoSource with
  buffer-size guards and keepalive heartbeats.
- VirtualCameraWorker: Dedicated thread driving pyvirtualcam independently of
  the Qt UI event loop so window resizing/dragging never stalls stream output.
- FrameEmitter: Thread-safe Qt signal emitter for sending frames to the canvas.
"""

from __future__ import annotations

import asyncio
import logging
import platform
import threading
import time
from typing import Optional

import cv2
import numpy as np
from livekit.rtc import LocalVideoTrack, VideoBufferType, VideoFrame, VideoSource
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtGui import QImage

logger = logging.getLogger(__name__)
_CAPTURE_OPEN_LOCK = threading.Lock()


def crop_and_resize(frame: np.ndarray, target_width: int, target_height: int) -> np.ndarray:
    """
    Resize a frame to (target_width, target_height) preserving aspect ratio
    via center-crop instead of stretching facial proportions.
    """
    h, w = frame.shape[:2]
    if w == target_width and h == target_height:
        return frame

    target_ratio = target_width / float(target_height)
    src_ratio = w / float(h)

    if src_ratio > target_ratio:
        crop_w = max(1, int(round(h * target_ratio)))
        x1 = (w - crop_w) // 2
        cropped = frame[:, x1 : x1 + crop_w]
    elif src_ratio < target_ratio:
        crop_h = max(1, int(round(w / target_ratio)))
        y1 = (h - crop_h) // 2
        cropped = frame[y1 : y1 + crop_h, :]
    else:
        cropped = frame

    interp = cv2.INTER_AREA if (cropped.shape[1] > target_width or cropped.shape[0] > target_height) else cv2.INTER_LINEAR
    return cv2.resize(cropped, (target_width, target_height), interpolation=interp)


def _open_video_capture(index: int) -> cv2.VideoCapture:
    """Open a cv2.VideoCapture using the platform's preferred backend with fallback."""
    system = platform.system()
    if system == "Windows":
        cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
        if cap.isOpened():
            return cap
        cap.release()
    elif system == "Darwin" and hasattr(cv2, "CAP_AVFOUNDATION"):
        cap = cv2.VideoCapture(index, cv2.CAP_AVFOUNDATION)
        if cap.isOpened():
            return cap
        cap.release()
    return cv2.VideoCapture(index)


def _probe_readable_frame(cap: cv2.VideoCapture, attempts: int = 5, delay: float = 0.04) -> bool:
    """Verify that an opened VideoCapture can actually deliver a non-empty frame."""
    for i in range(max(1, attempts)):
        ret, frame = cap.read()
        if ret and frame is not None and getattr(frame, "size", 0) > 0:
            return True
        if i + 1 < attempts and delay > 0:
            time.sleep(delay)
    return False


def list_available_cameras(max_index: int = 5) -> list[int]:
    """Probe camera indices 0..max_index-1 and return those that open and deliver frames."""
    available: list[int] = []
    with _CAPTURE_OPEN_LOCK:
        for idx in range(max_index):
            cap = _open_video_capture(idx)
            try:
                if cap.isOpened() and _probe_readable_frame(cap, attempts=2, delay=0.02):
                    available.append(idx)
            finally:
                cap.release()
    return available


class CameraThread(threading.Thread):
    """
    Dedicated thread for capturing frames from the webcam using OpenCV.

    Keeps the latest frame in memory behind a lock with a monotonic frame_id
    so consumers never re-process stale frames or race against resize updates.
    """

    def __init__(
        self,
        camera_index: int = 0,
        target_width: int = 1280,
        target_height: int = 720,
        target_fps: int = 30,
        mirror: bool = False,
    ):
        super().__init__(daemon=True)
        self._lock = threading.Lock()
        self._camera_index = camera_index
        self._target_width = target_width
        self._target_height = target_height
        self._target_fps = target_fps
        self._mirror = mirror
        self._switch_requested = False

        self.latest_frame: Optional[np.ndarray] = None
        self.frame_id: int = 0
        self.measured_fps: float = 0.0
        self.running = False
        self._stop_event = threading.Event()
        self.frame_ready_event = threading.Event()
        self.cap: Optional[cv2.VideoCapture] = None

    # --- Thread-safe properties ---
    @property
    def target_width(self) -> int:
        with self._lock:
            return self._target_width

    @target_width.setter
    def target_width(self, value: int) -> None:
        with self._lock:
            self._target_width = int(value)

    @property
    def target_height(self) -> int:
        with self._lock:
            return self._target_height

    @target_height.setter
    def target_height(self, value: int) -> None:
        with self._lock:
            self._target_height = int(value)

    @property
    def camera_index(self) -> int:
        with self._lock:
            return self._camera_index

    def set_target_size(self, width: int, height: int, fps: Optional[int] = None) -> None:
        with self._lock:
            self._target_width = int(width)
            self._target_height = int(height)
            if fps is not None:
                self._target_fps = int(fps)

    def set_mirror(self, mirror: bool) -> None:
        with self._lock:
            self._mirror = bool(mirror)

    def switch_camera(self, camera_index: int) -> None:
        with self._lock:
            if int(camera_index) != self._camera_index:
                self._camera_index = int(camera_index)
                self._switch_requested = True

    def get_latest_frame(self) -> tuple[int, Optional[np.ndarray]]:
        """Atomically return (frame_id, latest_bgr_frame)."""
        with self._lock:
            return self.frame_id, self.latest_frame

    def get_fps(self) -> float:
        with self._lock:
            return self.measured_fps

    # --- Capture helpers ---
    def _open_capture(self, index: int, width: int, height: int, fps: int) -> Optional[cv2.VideoCapture]:
        with _CAPTURE_OPEN_LOCK:
            cap = _open_video_capture(index)
            if not cap.isOpened():
                cap.release()
                return None

            # Hint native capture parameters to minimize software rescaling & buffering
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
            cap.set(cv2.CAP_PROP_FPS, fps)
            if platform.system() != "Darwin":
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

            if _probe_readable_frame(cap, attempts=6, delay=0.05):
                return cap

            # Some drivers (notably macOS AVFoundation) fail to stream when forced to
            # non-native width/height/fps; fall back to the camera's default format.
            logger.warning(
                "Camera %d failed to deliver frames with hinted %dx%d@%dfps; retrying with camera defaults",
                index,
                width,
                height,
                fps,
            )
            cap.release()
            cap = _open_video_capture(index)
            if not cap.isOpened():
                cap.release()
                return None

            if _probe_readable_frame(cap, attempts=6, delay=0.05):
                return cap

            cap.release()
            return None

    def run(self) -> None:
        with self._lock:
            idx, tw, th, tfps = self._camera_index, self._target_width, self._target_height, self._target_fps

        self.cap = self._open_capture(idx, tw, th, tfps)
        if self.cap is None:
            logger.error("Could not open camera %d", idx)
            return

        self.running = True
        last_ts = time.monotonic()
        consecutive_failures = 0
        try:
            while not self._stop_event.is_set():
                with self._lock:
                    switch = self._switch_requested
                    idx = self._camera_index
                    tw = self._target_width
                    th = self._target_height
                    tfps = self._target_fps
                    mirror = self._mirror
                    if switch:
                        self._switch_requested = False

                if switch:
                    if self.cap is not None:
                        self.cap.release()
                    self.cap = self._open_capture(idx, tw, th, tfps)
                    consecutive_failures = 0
                    if self.cap is None:
                        logger.error("Failed to switch to camera %d", idx)
                        time.sleep(0.2)
                        continue
                    logger.info("Switched capture to camera %d", idx)

                if self.cap is None or not self.cap.isOpened():
                    time.sleep(0.1)
                    continue

                ret, frame = self.cap.read()
                if not ret or frame is None:
                    consecutive_failures += 1
                    if consecutive_failures >= 50:
                        logger.warning("Camera %d stalled (%d failed reads); reopening", idx, consecutive_failures)
                        self.cap.release()
                        self.cap = self._open_capture(idx, tw, th, tfps)
                        consecutive_failures = 0
                        if self.cap is None:
                            time.sleep(0.2)
                            continue
                    time.sleep(0.01)
                    continue
                consecutive_failures = 0

                if mirror:
                    frame = cv2.flip(frame, 1)

                # Aspect-ratio-preserving crop & resize (no facial stretching)
                processed = crop_and_resize(frame, tw, th)

                now = time.monotonic()
                dt = now - last_ts
                last_ts = now

                with self._lock:
                    self.latest_frame = processed
                    self.frame_id += 1
                    if dt > 0:
                        inst_fps = min(120.0, 1.0 / dt)
                        self.measured_fps = inst_fps if self.measured_fps == 0.0 else (self.measured_fps * 0.85 + inst_fps * 0.15)
                self.frame_ready_event.set()
        finally:
            self.running = False
            if self.cap is not None:
                self.cap.release()
                self.cap = None

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        self.running = False
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=timeout)


class LiveKitCameraSource:
    """
    Bridges CameraThread to a LiveKit VideoSource with dirty-frame gating so
    identical stale frames are not repeatedly converted from BGR to RGBA.
    """

    def __init__(self, camera_thread: CameraThread, fps: int = 30, width: Optional[int] = None, height: Optional[int] = None):
        self.camera_thread = camera_thread
        self.fps = max(1, int(fps))
        self.width = int(width if width is not None else camera_thread.target_width)
        self.height = int(height if height is not None else camera_thread.target_height)

        self.video_source = VideoSource(self.width, self.height)
        self.track = LocalVideoTrack.create_video_track("camera", self.video_source)

        self._running = False
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._push_frames())

    async def _push_frames(self) -> None:
        frame_interval = 1.0 / self.fps
        keepalive_interval = 0.5  # Push duplicate at least every 500ms if camera stalls
        start_time = time.monotonic()
        last_sent_id = -1
        last_push_time = 0.0
        cached_lk_bytes: Optional[bytes] = None

        while self._running:
            loop_start = time.monotonic()
            frame_id, frame_bgr = self.camera_thread.get_latest_frame()

            if frame_bgr is not None:
                is_new = frame_id != last_sent_id
                need_keepalive = (loop_start - last_push_time) >= keepalive_interval

                if is_new:
                    if frame_bgr.shape[1] != self.width or frame_bgr.shape[0] != self.height:
                        frame_bgr = crop_and_resize(frame_bgr, self.width, self.height)
                    frame_rgba = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGBA)
                    cached_lk_bytes = frame_rgba.tobytes()
                    last_sent_id = frame_id

                if (is_new or need_keepalive) and cached_lk_bytes is not None:
                    lk_frame = VideoFrame(
                        self.width,
                        self.height,
                        VideoBufferType.RGBA,
                        cached_lk_bytes,
                    )
                    timestamp_us = int((time.monotonic() - start_time) * 1_000_000)
                    self.video_source.capture_frame(lk_frame, timestamp_us=timestamp_us)
                    last_push_time = loop_start

            elapsed = time.monotonic() - loop_start
            await asyncio.sleep(max(0.001, frame_interval - elapsed))

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None


class VirtualCameraWorker(threading.Thread):
    """
    Dedicated background thread pushing RGB frames to pyvirtualcam.

    Decoupled from the Qt event loop so dragging/resizing the main window
    cannot stall or freeze the virtual camera feed sent to OBS/Zoom/Discord.
    """

    def __init__(self, width: int, height: int, fps: int):
        super().__init__(daemon=True)
        import pyvirtualcam

        self.width = int(width)
        self.height = int(height)
        self.fps = max(1, int(fps))
        self.vcam = pyvirtualcam.Camera(width=self.width, height=self.height, fps=self.fps)
        self.device = self.vcam.device

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._latest_rgb: Optional[np.ndarray] = None
        self._latest_frame_id: int = -1
        self._last_sent_id: int = -1
        self._measured_fps: float = 0.0
        self.dropped_frames: int = 0

    def submit_frame(self, frame_id: int, img_rgb: np.ndarray) -> None:
        with self._lock:
            if self._latest_frame_id > self._last_sent_id:
                self.dropped_frames += 1
            self._latest_rgb = img_rgb
            self._latest_frame_id = frame_id

    def get_fps(self) -> float:
        with self._lock:
            return self._measured_fps

    def run(self) -> None:
        last_ts = time.monotonic()
        cached_frame: Optional[np.ndarray] = None
        try:
            while not self._stop_event.is_set():
                with self._lock:
                    fid = self._latest_frame_id
                    frame = self._latest_rgb
                    is_new = fid != self._last_sent_id and frame is not None
                    if is_new:
                        self._last_sent_id = fid

                if is_new and frame is not None:
                    if frame.shape[1] != self.width or frame.shape[0] != self.height:
                        frame = crop_and_resize(frame, self.width, self.height)
                    cached_frame = np.ascontiguousarray(frame)

                    now = time.monotonic()
                    dt = now - last_ts
                    last_ts = now
                    if dt > 0:
                        inst = min(120.0, 1.0 / dt)
                        with self._lock:
                            self._measured_fps = inst if self._measured_fps == 0.0 else (self._measured_fps * 0.85 + inst * 0.15)

                if cached_frame is not None:
                    try:
                        self.vcam.send(cached_frame)
                    except Exception as exc:
                        logger.error("Virtual camera send error: %s", exc)
                        time.sleep(0.05)

                try:
                    self.vcam.sleep_until_next_frame()
                except Exception:
                    time.sleep(1.0 / self.fps)
        finally:
            try:
                self.vcam.close()
            except Exception as exc:
                logger.warning("Error closing virtual camera: %s", exc)

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout=timeout)


class FrameEmitter(QObject):
    """Thread-safe emitter to send frames from the WebRTC background task to the UI."""

    frame_received = pyqtSignal(QImage)

    def emit_frame(self, av_frame) -> None:
        try:
            if hasattr(av_frame, "to_ndarray"):
                img_data = av_frame.to_ndarray(format="rgb24")
            elif hasattr(av_frame, "data") and hasattr(av_frame, "width"):
                data = bytes(av_frame.data)
                img_data = np.frombuffer(data, dtype=np.uint8).reshape(
                    av_frame.height, av_frame.width, 4
                )
                img_data = np.ascontiguousarray(img_data[:, :, :3])
            else:
                img_data = np.ascontiguousarray(av_frame)

            height, width, _ = img_data.shape
            bytes_per_line = 3 * width
            q_img = QImage(img_data.data, width, height, bytes_per_line, QImage.Format.Format_RGB888)
            self.frame_received.emit(q_img.copy())
        except Exception as exc:
            logger.error("Error in FrameEmitter.emit_frame: %s", exc)
