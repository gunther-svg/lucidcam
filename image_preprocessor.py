"""
Cloud-ready reference image preprocessor for LucidCam.

Validates, analyzes, smart-crops, optionally lighting-matches, and compresses
reference images before sending them to the Decart Realtime API. This avoids
uploading multi-megabyte uncropped images over the WebRTC signaling channel and
improves facial/character identity retention.
"""

from __future__ import annotations

import io
import logging
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

SUPPORTED_IMAGE_FORMATS = (".jpg", ".jpeg", ".png", ".bmp", ".webp")
MAX_IMAGE_SIZE_MB = 10
MAX_UPLOAD_BYTES = 500 * 1024  # Target <500 KB for fast signaling updates
FRAMING_MODES = ("upper_body", "portrait", "original")


@dataclass
class FramingComparison:
    """Comparison between reference and live webcam face framing ratios."""

    status: str  # "matched" | "too_close" | "too_far" | "unavailable"
    ratio: Optional[float]  # cam_face_ratio / ref_face_ratio when both > 0
    message: str


@dataclass
class ReferenceQualityReport:
    """Quality diagnostics for a loaded reference image."""

    original_width: int
    original_height: int
    output_width: int
    output_height: int
    original_bytes: int
    output_bytes: int
    face_detected: bool = False
    face_check_available: bool = False
    face_count: int = 0
    face_area_ratio: float = 0.0
    blur_score: float = 0.0
    brightness: float = 0.0
    lighting_matched: bool = False
    framing_mode: str = "upper_body"
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.warnings) == 0


@dataclass
class PreprocessedReference:
    """Result of preprocessing a reference image for Decart."""

    path: str
    image_bytes: bytes
    preview_rgb: np.ndarray  # Compact RGB array for UI thumbnail
    report: ReferenceQualityReport


_FACE_CASCADE: Optional[object] = None
_FACE_CASCADE_CHECKED: bool = False
_YUNET_PATH = (
    Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    / "models"
    / "face_detection_yunet_2023mar.onnx"
)


def _get_face_cascade():
    """Lazily load legacy OpenCV 4.x Haar cascade if available."""
    global _FACE_CASCADE, _FACE_CASCADE_CHECKED
    if _FACE_CASCADE_CHECKED:
        return _FACE_CASCADE
    _FACE_CASCADE_CHECKED = True
    if not hasattr(cv2, "CascadeClassifier"):
        return None
    try:
        cascade_path = str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml")
        if not Path(cascade_path).exists():
            return None
        cascade = cv2.CascadeClassifier(cascade_path)
        if cascade.empty():
            return None
        _FACE_CASCADE = cascade
        return _FACE_CASCADE
    except Exception as exc:
        logger.warning("Face cascade unavailable: %s", exc)
        return None


def _detect_faces(rgb: np.ndarray) -> tuple[bool, list[tuple[int, int, int, int]]]:
    """
    Detect frontal faces in an RGB image.

    Returns (detector_available, [(x, y, w, h), ...]).
    Uses OpenCV 5.x FaceDetectorYN (YuNet) when the ONNX model file is present,
    falling back to OpenCV 4.x Haar cascade if installed.
    """
    h, w = rgb.shape[:2]

    # Preferred: OpenCV 5.x YuNet DNN detector when model file exists
    if hasattr(cv2, "FaceDetectorYN") and _YUNET_PATH.exists():
        try:
            scale = min(1.0, 640.0 / float(max(h, w)))
            sw = max(1, int(round(w * scale)))
            sh = max(1, int(round(h * scale)))
            bgr_small = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
            if scale < 1.0:
                bgr_small = cv2.resize(bgr_small, (sw, sh), interpolation=cv2.INTER_AREA)
            detector = cv2.FaceDetectorYN.create(str(_YUNET_PATH), "", (sw, sh), score_threshold=0.6)
            _, raw_faces = detector.detect(bgr_small)
            if raw_faces is None or len(raw_faces) == 0:
                return True, []
            inv = 1.0 / scale
            boxes = [
                (int(row[0] * inv), int(row[1] * inv), int(row[2] * inv), int(row[3] * inv))
                for row in raw_faces
            ]
            return True, boxes
        except Exception as exc:
            logger.warning("YuNet face detector failed: %s", exc)

    # Legacy fallback: OpenCV 4.x Haar cascade
    cascade = _get_face_cascade()
    if cascade is None:
        return False, []

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    scale = 1.0
    max_dim = max(h, w)
    if max_dim > 800:
        scale = 800.0 / max_dim
        gray_small = cv2.resize(gray, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    else:
        gray_small = gray

    min_size = max(24, int(min(gray_small.shape[:2]) * 0.08))
    faces = cascade.detectMultiScale(
        gray_small,
        scaleFactor=1.1,
        minNeighbors=5,
        minSize=(min_size, min_size),
    )
    if len(faces) == 0:
        return True, []
    inv = 1.0 / scale
    return True, [
        (int(x * inv), int(y * inv), int(fw * inv), int(fh * inv))
        for (x, y, fw, fh) in faces
    ]


def detect_face_area_ratio_bgr(bgr_frame: np.ndarray) -> tuple[bool, float]:
    """
    Detect the largest face area ratio in a BGR frame.

    Returns (detector_available, largest_face_area_ratio). Returns (False, 0.0)
    when the frame is None or empty, and (detector_available, 0.0) when no face
    is detected.
    """
    if bgr_frame is None or bgr_frame.size == 0:
        return False, 0.0
    h, w = bgr_frame.shape[:2]
    if h <= 0 or w <= 0:
        return False, 0.0
    rgb = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
    available, faces = _detect_faces(rgb)
    if not faces:
        return available, 0.0
    largest = max(faces, key=lambda b: b[2] * b[3])
    ratio = (largest[2] * largest[3]) / float(w * h)
    return available, float(ratio)


def compare_framing(
    ref_face_ratio: float,
    cam_face_ratio: float,
    tolerance: float = 1.6,
) -> FramingComparison:
    """Compare webcam and reference face area ratios and return a user hint."""
    if ref_face_ratio <= 0.0 or cam_face_ratio <= 0.0:
        return FramingComparison(
            status="unavailable",
            ratio=None,
            message="Framing check unavailable (no face detected in one or both frames)",
        )
    r = cam_face_ratio / ref_face_ratio
    if r > tolerance:
        return FramingComparison(
            status="too_close",
            ratio=r,
            message=f"Move camera back slightly (webcam face is {r:.1f}x larger than reference)",
        )
    if r < 1.0 / tolerance:
        inv_r = 1.0 / r
        return FramingComparison(
            status="too_far",
            ratio=r,
            message=f"Move closer to camera (reference face is {inv_r:.1f}x larger than webcam)",
        )
    return FramingComparison(
        status="matched",
        ratio=r,
        message="Framing matched",
    )


def compute_crop_box(
    img_w: int,
    img_h: int,
    target_w: int,
    target_h: int,
    face_box: Optional[tuple[int, int, int, int]] = None,
    framing_mode: str = "upper_body",
) -> tuple[int, int, int, int]:
    """
    Compute an aspect-ratio-preserving crop box (x1, y1, x2, y2).

    Modes:
    - "upper_body": full-span aspect-ratio-preserving crop anchored below the
      face to retain head, shoulders, and torso context without stretching.
    - "portrait": tighter aspect-ratio-preserving crop centered around the face.
    - "original": returns the full image bounds (0, 0, img_w, img_h) so
      multi-angle character sheets / turnarounds are never cropped.
    """
    if framing_mode not in FRAMING_MODES:
        raise ValueError(
            f"Unsupported framing_mode '{framing_mode}'. Supported: {', '.join(FRAMING_MODES)}"
        )

    if framing_mode == "original":
        return (0, 0, img_w, img_h)

    target_ratio = target_w / float(target_h)
    img_ratio = img_w / float(img_h)

    if img_ratio > target_ratio:
        full_crop_h = img_h
        full_crop_w = int(round(img_h * target_ratio))
    else:
        full_crop_w = img_w
        full_crop_h = int(round(img_w / target_ratio))

    full_crop_w = max(1, min(img_w, full_crop_w))
    full_crop_h = max(1, min(img_h, full_crop_h))

    if framing_mode == "portrait" and face_box is not None:
        fx, fy, fw, fh = face_box
        desired_h = max(fh * 2.8, fw * 2.8 / target_ratio)
        if desired_h < full_crop_h:
            crop_h = max(1, int(round(desired_h)))
            crop_w = max(1, min(img_w, int(round(crop_h * target_ratio))))
        else:
            crop_w, crop_h = full_crop_w, full_crop_h
        cx = fx + fw / 2.0
        cy = fy + fh * 0.55
    elif face_box is not None:
        fx, fy, fw, fh = face_box
        crop_w, crop_h = full_crop_w, full_crop_h
        cx = fx + fw / 2.0
        # Anchor lower to preserve shoulders and upper torso/build context
        cy = fy + fh * 1.15
    else:
        crop_w, crop_h = full_crop_w, full_crop_h
        cx = img_w / 2.0
        cy = img_h * 0.42  # Slightly upper-center for typical portraits

    x1 = int(round(cx - crop_w / 2.0))
    y1 = int(round(cy - crop_h / 2.0))

    # Avoid clipping the top of the detected face when anchored low in upper_body mode
    if framing_mode == "upper_body" and face_box is not None:
        _, fy, _, fh = face_box
        max_y1_for_head = max(0, int(round(fy - fh * 0.15)))
        if y1 > max_y1_for_head:
            y1 = max_y1_for_head

    x1 = max(0, min(img_w - crop_w, x1))
    y1 = max(0, min(img_h - crop_h, y1))
    return (x1, y1, x1 + crop_w, y1 + crop_h)


def letterbox_to_target(
    rgb: np.ndarray,
    target_w: int,
    target_h: int,
    bg_color: tuple[int, int, int] = (128, 128, 128),
) -> np.ndarray:
    """
    Scale an RGB image to fit inside (target_w, target_h) preserving aspect
    ratio (no stretching, no cropping) and center it on a bg_color canvas.
    """
    canvas = np.full((target_h, target_w, 3), bg_color, dtype=np.uint8)
    if rgb is None or rgb.size == 0:
        return canvas
    h, w = rgb.shape[:2]
    if h <= 0 or w <= 0:
        return canvas
    scale = min(target_w / float(w), target_h / float(h))
    new_w = max(1, min(target_w, int(round(w * scale))))
    new_h = max(1, min(target_h, int(round(h * scale))))
    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
    resized = cv2.resize(rgb, (new_w, new_h), interpolation=interp)
    x_off = (target_w - new_w) // 2
    y_off = (target_h - new_h) // 2
    canvas[y_off : y_off + new_h, x_off : x_off + new_w] = resized
    return canvas


def match_lighting_mild(
    ref_rgb: np.ndarray,
    webcam_bgr: np.ndarray,
    strength: float = 0.35,
) -> np.ndarray:
    """
    Gently nudge the reference image's luminance & color balance toward the
    live webcam frame in LAB space so the generative model doesn't fight harsh
    lighting mismatches.
    """
    strength = max(0.0, min(1.0, strength))
    if strength == 0.0 or webcam_bgr is None or webcam_bgr.size == 0:
        return ref_rgb

    ref_lab = cv2.cvtColor(ref_rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    cam_rgb = cv2.cvtColor(webcam_bgr, cv2.COLOR_BGR2RGB)
    cam_lab = cv2.cvtColor(cam_rgb, cv2.COLOR_RGB2LAB).astype(np.float32)

    out_lab = ref_lab.copy()
    for ch in range(3):
        r_mean, r_std = float(ref_lab[:, :, ch].mean()), float(ref_lab[:, :, ch].std())
        c_mean, c_std = float(cam_lab[:, :, ch].mean()), float(cam_lab[:, :, ch].std())
        if r_std < 1e-3:
            continue
        # Only shift means gently; limit std transfer to prevent washed-out skin tones
        std_ratio = np.clip(c_std / r_std, 0.75, 1.30)
        transferred = (ref_lab[:, :, ch] - r_mean) * std_ratio + c_mean
        out_lab[:, :, ch] = ref_lab[:, :, ch] * (1.0 - strength) + transferred * strength

    out_lab = np.clip(out_lab, 0, 255).astype(np.uint8)
    return cv2.cvtColor(out_lab, cv2.COLOR_LAB2RGB)


def encode_jpeg_under_limit(
    rgb: np.ndarray,
    max_bytes: int = MAX_UPLOAD_BYTES,
    initial_quality: int = 90,
) -> bytes:
    """Encode an RGB array to JPEG bytes under max_bytes when feasible."""
    pil_img = Image.fromarray(rgb, mode="RGB")
    quality = initial_quality
    data = b""
    while quality >= 55:
        buf = io.BytesIO()
        pil_img.save(buf, format="JPEG", quality=quality, optimize=True)
        data = buf.getvalue()
        if len(data) <= max_bytes:
            return data
        quality -= 8
    return data


def preprocess_reference_image(
    file_path: str | Path,
    target_width: int = 1280,
    target_height: int = 720,
    webcam_bgr: Optional[np.ndarray] = None,
    match_lighting: bool = False,
    max_bytes: int = MAX_UPLOAD_BYTES,
    framing_mode: str = "upper_body",
) -> PreprocessedReference:
    """
    Validate and preprocess a reference image for Decart realtime character swap.

    Raises ValueError for invalid path, format, file size, or framing_mode.
    """
    if framing_mode not in FRAMING_MODES:
        raise ValueError(
            f"Unsupported framing_mode '{framing_mode}'. Supported: {', '.join(FRAMING_MODES)}"
        )

    path = Path(file_path)
    if not path.exists() or not path.is_file():
        raise ValueError("Reference image file not found.")

    original_bytes = path.stat().st_size
    if original_bytes > MAX_IMAGE_SIZE_MB * 1024 * 1024:
        size_mb = original_bytes / (1024 * 1024)
        raise ValueError(f"Image exceeds {MAX_IMAGE_SIZE_MB}MB limit (got {size_mb:.1f}MB).")

    if path.suffix.lower() not in SUPPORTED_IMAGE_FORMATS:
        raise ValueError(
            f"Unsupported image format '{path.suffix}'. "
            f"Supported: {', '.join(SUPPORTED_IMAGE_FORMATS)}"
        )

    with Image.open(path) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (128, 128, 128))
            bg.paste(rgba, mask=rgba.split()[3])
            img_rgb = bg
        else:
            img_rgb = img.convert("RGB")
        rgb = np.array(img_rgb, dtype=np.uint8)

    orig_h, orig_w = rgb.shape[:2]
    warnings: list[str] = []

    # 1. Face detection & quality metrics on the oriented original
    face_check_available, faces = _detect_faces(rgb)
    face_box: Optional[tuple[int, int, int, int]] = None
    face_area_ratio = 0.0
    if faces:
        # Pick largest detected face
        face_box = max(faces, key=lambda b: b[2] * b[3])
        face_area_ratio = (face_box[2] * face_box[3]) / float(orig_w * orig_h)
        if len(faces) > 1:
            warnings.append(f"Multiple faces detected ({len(faces)}); centered on largest.")
        if face_area_ratio < 0.03 and framing_mode != "original":
            warnings.append("Face is small in frame; a closer portrait improves identity lock.")
    elif face_check_available:
        warnings.append("No clear frontal face detected; use a well-lit front-facing photo for best identity.")

    # Sharpness (Laplacian variance) and brightness on the region sent to the model
    if framing_mode == "original":
        cropped = rgb
    else:
        x1, y1, x2, y2 = compute_crop_box(
            orig_w, orig_h, target_width, target_height, face_box, framing_mode=framing_mode
        )
        cropped = rgb[y1:y2, x1:x2]

    gray_crop = cv2.cvtColor(cropped, cv2.COLOR_RGB2GRAY)
    blur_score = float(cv2.Laplacian(gray_crop, cv2.CV_64F).var())
    brightness = float(gray_crop.mean())

    if blur_score < 45.0:
        warnings.append("Reference image looks soft/blurry; sharper images hold facial details better.")
    if brightness < 55.0:
        warnings.append("Reference image is dark; better lighting helps avoid identity drift.")
    elif brightness > 215.0:
        warnings.append("Reference image is overexposed; softer lighting improves color fidelity.")

    # 2. Resize/letterbox to match model native resolution cleanly (no stretching)
    if framing_mode == "original":
        resized = letterbox_to_target(rgb, target_width, target_height)
    else:
        interp = cv2.INTER_AREA if (cropped.shape[1] > target_width or cropped.shape[0] > target_height) else cv2.INTER_CUBIC
        resized = cv2.resize(cropped, (target_width, target_height), interpolation=interp)

    # 3. Optional gentle lighting match against live webcam frame
    lighting_matched = False
    if match_lighting and webcam_bgr is not None and webcam_bgr.size > 0:
        try:
            resized = match_lighting_mild(resized, webcam_bgr, strength=0.30)
            lighting_matched = True
        except Exception as exc:
            logger.warning("Lighting match skipped: %s", exc)

    # 4. Compress under upload budget
    jpeg_bytes = encode_jpeg_under_limit(resized, max_bytes=max_bytes)

    # Compact preview copy for UI thumbnail (keeps UI snappy)
    preview_size = 160
    ph, pw = resized.shape[:2]
    scale = preview_size / float(max(ph, pw))
    preview_rgb = cv2.resize(
        resized,
        (max(1, int(round(pw * scale))), max(1, int(round(ph * scale)))),
        interpolation=cv2.INTER_AREA,
    )

    report = ReferenceQualityReport(
        original_width=orig_w,
        original_height=orig_h,
        output_width=target_width,
        output_height=target_height,
        original_bytes=original_bytes,
        output_bytes=len(jpeg_bytes),
        face_detected=bool(faces),
        face_check_available=face_check_available,
        face_count=len(faces),
        face_area_ratio=face_area_ratio,
        blur_score=blur_score,
        brightness=brightness,
        lighting_matched=lighting_matched,
        framing_mode=framing_mode,
        warnings=warnings,
    )

    logger.info(
        "Preprocessed reference %s: %dx%d (%d KB) -> %dx%d (%d KB), mode=%s, faces=%d, blur=%.1f, bright=%.1f",
        path.name,
        orig_w,
        orig_h,
        original_bytes // 1024,
        target_width,
        target_height,
        len(jpeg_bytes) // 1024,
        framing_mode,
        len(faces),
        blur_score,
        brightness,
    )

    return PreprocessedReference(
        path=str(path),
        image_bytes=jpeg_bytes,
        preview_rgb=preview_rgb,
        report=report,
    )
