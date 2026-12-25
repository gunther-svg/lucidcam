import asyncio
import logging
import re
import sys
import time
from pathlib import Path
from typing import Optional

import aiohttp
import cv2
import numpy as np
from PyQt6.QtCore import QSettings, Qt, QTimer, pyqtSlot
from PyQt6.QtGui import QGuiApplication, QImage, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from decart import DecartClient, SetInput, models
from decart.realtime import RealtimeClient, RealtimeConnectOptions
from decart.types import ModelState, Prompt
from livekit.rtc import VideoBufferType, VideoStream
from qasync import QEventLoop, asyncSlot

try:
    import keyring
except Exception:
    keyring = None

from image_preprocessor import (
    FRAMING_MODES,
    SUPPORTED_IMAGE_FORMATS,
    PreprocessedReference,
    compare_framing,
    detect_face_area_ratio_bgr,
    preprocess_reference_image,
)
from prompt_handler import build_identity_prompt, generate_prompt
from ref_store import ReferenceStore, SavedReference, compute_file_hash
from ui_widgets import ElidedLabel, VideoCanvasWidget
from video_pipeline import (
    CameraThread,
    FrameEmitter,
    LiveKitCameraSource,
    VirtualCameraWorker,
    list_available_cameras,
)
from vision_describer import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_OPENAI_BASE_URL,
    DEFAULT_OPENAI_MODEL,
    VISION_PROVIDERS,
    VisionError,
    _is_localhost_url,
    describe_reference_image,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("lucidcam")


def _load_version() -> str:
    try:
        version_file = Path(__file__).resolve().parent / "version.txt"
        if version_file.exists():
            text = version_file.read_text(encoding="utf-8").strip()
            if text:
                return text
    except Exception:
        pass
    return "1.5.0"


def parse_version(version_str: str) -> tuple[int, ...]:
    """Parse a semantic version string into an integer tuple for safe comparison."""
    parts = [int(p) for p in re.findall(r"\d+", version_str or "")]
    return tuple(parts) if parts else (0,)


VERSION = _load_version()
UPDATE_URL = "https://raw.githubusercontent.com/gunther-svg/lucidcam/main/version.txt"

AVAILABLE_MODELS = [
    ("Lucy 2.6 (Best Identity)", "lucy-2.6"),
    ("Lucy Latest (Auto)", "lucy-latest"),
    ("Lucy 2.5", "lucy-2.5"),
    ("Lucy 2.1 (Legacy)", "lucy-2.1"),
]
FRAMING_OPTIONS = [
    ("Upper Body / Build", "upper_body"),
    ("Close Portrait", "portrait"),
    ("Character Sheet (No Crop)", "original"),
]
FRAMING_LABELS = {
    "upper_body": "Upper Body",
    "portrait": "Portrait",
    "original": "Sheet (No Crop)",
}
DEFAULT_MODEL = "lucy-2.6"
DEFAULT_FRAMING_MODE = "upper_body"
REANCHOR_COOLDOWN_S = 5.0

TEXT_MODE_PRESETS = {
    "Reference Replacer": "Replace the character in the video with the person in the reference image.",
    "Albert Einstein": "Replace the character in the video with an older man with wild white hair, a thick white mustache, deep wrinkles, and warm, intelligent eyes.",
    "Tuxedo": "Change the person's clothing to a sharp black tuxedo with a white dress shirt and black bow tie.",
    "Cyberpunk Style": "Transform the entire scene into neon cyberpunk illustration style, while preserving the original subjects, layout, and motion.",
}

REF_MODE_PRESETS = {
    "Identity Only": "",
    "Cyberpunk Neon": "in a neon cyberpunk street at night",
    "Warm Studio": "in a warm sunlit portrait studio",
    "Oil Painting": "in an oil painting style",
}

# --- Styling ---
DARK_THEME = """
QMainWindow, QWidget {
    background-color: #121316;
    color: #E4E6EB;
    font-family: 'Segoe UI', 'Inter', sans-serif;
}
QLineEdit, QComboBox {
    background-color: #1C1E23;
    border: 1px solid #2F333C;
    border-radius: 6px;
    padding: 6px 10px;
    color: #F2F4F8;
}
QComboBox {
    padding-right: 26px;
}
QLineEdit:focus, QComboBox:focus {
    border: 1px solid #3584E4;
}
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    border: none;
    width: 22px;
}
QComboBox::down-arrow {
    width: 0px;
    height: 0px;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid #9AA0AC;
    margin-right: 4px;
}
QComboBox:hover::down-arrow {
    border-top-color: #E4E6EB;
}
QCheckBox {
    spacing: 6px;
    color: #C8CDD6;
}
QPushButton {
    background-color: #252830;
    border: 1px solid #323640;
    border-radius: 6px;
    padding: 7px 14px;
    font-weight: 600;
    color: #EAECEF;
}
QPushButton:hover {
    background-color: #30343E;
}
QPushButton:disabled {
    background-color: #1B1D22;
    color: #606570;
    border-color: #252830;
}
QPushButton#applyBtn {
    background-color: #3584E4;
    border-color: #3584E4;
    color: #FFFFFF;
}
QPushButton#applyBtn:hover {
    background-color: #2D74CA;
}
QPushButton#connectBtn {
    background-color: #26A269;
    border-color: #26A269;
    color: #FFFFFF;
}
QPushButton#connectBtn:hover {
    background-color: #218C5B;
}
QPushButton#connectBtn[live="true"] {
    background-color: #C01C28;
    border-color: #C01C28;
}
QPushButton#connectBtn[live="true"]:hover {
    background-color: #A51822;
}
QPushButton#presetBtn {
    background-color: #1C1E23;
    border: 1px solid #2F333C;
    padding: 5px 12px;
    font-weight: 500;
}
QPushButton#presetBtn:hover {
    border-color: #3584E4;
    background-color: #232730;
}
QPushButton#clearImageBtn {
    background-color: #442529;
    border-color: #5C3238;
    padding: 4px 9px;
}
QLabel#statusLabel {
    color: #9AA0AC;
}
QLabel#imagePreviewLabel {
    background-color: #0D0E11;
    border: 1px dashed #3A3F4A;
    border-radius: 6px;
    color: #6A707C;
    font-size: 10px;
}
QLabel#imageInfoLabel {
    color: #9AA0AC;
    font-size: 11px;
}
QLabel#imageWarnLabel {
    color: #E5A50A;
    font-size: 11px;
}
QLabel#framingStatusLabel {
    color: #9AA0AC;
    font-size: 11px;
}
QLabel#framingStatusLabel[state="matched"] {
    color: #2EC27E;
}
QLabel#framingStatusLabel[state="adjust"] {
    color: #E5A50A;
}
QLabel#promptPreviewLabel {
    color: #7D8594;
    font-size: 11px;
    font-style: italic;
}
QFrame#anchorsFrame, QFrame#visionFrame {
    background-color: #17191E;
    border: 1px solid #2A2E37;
    border-radius: 6px;
}
QPushButton#anchorsToggleBtn, QPushButton#visionToggleBtn {
    padding: 5px 10px;
    font-weight: 500;
    font-size: 12px;
}
QPushButton#anchorsToggleBtn:checked, QPushButton#visionToggleBtn:checked {
    border-color: #3584E4;
    color: #FFFFFF;
}
"""


class DecartApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"LucidCam v{VERSION} - Real-time AI Restyling")
        self.setMinimumSize(720, 520)
        self.resize(1040, 740)
        self.setStyleSheet(DARK_THEME)

        # Native settings persistence
        self.settings = QSettings("LucidCam", "AI_Restyler")

        # Streaming & pipeline state
        self.realtime_client: Optional[RealtimeClient] = None
        self.camera_source: Optional[LiveKitCameraSource] = None
        self.camera_thread: Optional[CameraThread] = None
        self.vcam_worker: Optional[VirtualCameraWorker] = None
        self.frame_emitter = FrameEmitter()
        self.frame_emitter.frame_received.connect(self.update_video_canvas)

        self._latest_remote_frame = None
        self._remote_frame_id: int = 0
        self._remote_fps: float = 0.0
        self._last_local_frame_id: int = -1
        self._last_reanchor_ts: float = 0.0
        self._shutting_down: bool = False

        self.receive_task: Optional[asyncio.Task] = None
        self.output_task: Optional[asyncio.Task] = None
        self.connect_task: Optional[asyncio.Task] = None
        self.connecting: bool = False

        self.target_width = 1280
        self.target_height = 720
        self.target_fps = 30

        # Reference image state (preprocessed & cached in memory + persistent store)
        self.ref_store = ReferenceStore()
        self.reference_image_path: Optional[str] = None
        self.preprocessed_ref: Optional[PreprocessedReference] = None
        self.current_ref_sha256: Optional[str] = None
        self._enhance_user_override: Optional[bool] = None
        self._vision_analyzing: bool = False

        # Timers (dirty-checked, paused while minimized)
        self.local_timer = QTimer(self)
        self.local_timer.timeout.connect(self.update_local_preview)
        self.local_timer.start(33)

        self.hud_timer = QTimer(self)
        self.hud_timer.timeout.connect(self._update_hud)
        self.hud_timer.start(500)

        self.init_ui()
        self.load_settings()
        self.load_api_key()
        self._load_vision_api_key()
        self._refresh_recent_refs()
        self._update_prompt_mode_ui(has_image=False)
        saved_cam = int(self.settings.value("camera_index", 0) or 0)
        self._populate_cameras(saved_cam)
        active_cam = self.camera_combo.currentData()
        cam_idx = int(active_cam) if active_cam is not None else saved_cam

        # Start camera thread after camera enumeration so DirectShow/AVFoundation never races across threads
        saved_mirror = self.settings.value("mirror_input", False, type=bool)
        self.camera_thread = CameraThread(
            camera_index=cam_idx,
            target_width=self.target_width,
            target_height=self.target_height,
            target_fps=self.target_fps,
            mirror=saved_mirror,
        )
        self.camera_thread.start()

    # --- Helpers ---
    def show_error_message(self, title: str, message: str) -> None:
        QTimer.singleShot(0, lambda: QMessageBox.critical(self, title, message))

    def show_warning_message(self, title: str, message: str) -> None:
        QTimer.singleShot(0, lambda: QMessageBox.warning(self, title, message))

    def show_info_message(self, title: str, message: str) -> None:
        QTimer.singleShot(0, lambda: QMessageBox.information(self, title, message))

    def _is_connected(self) -> bool:
        return bool(
            self.realtime_client
            and callable(getattr(self.realtime_client, "is_connected", None))
            and self.realtime_client.is_connected()
        )

    def _selected_model_name(self) -> str:
        if hasattr(self, "model_combo"):
            data = self.model_combo.currentData()
            if data:
                return str(data)
        return DEFAULT_MODEL

    def _selected_framing_mode(self) -> str:
        if hasattr(self, "framing_combo"):
            data = self.framing_combo.currentData()
            if data in FRAMING_MODES:
                return str(data)
        return DEFAULT_FRAMING_MODE

    def _selected_vision_provider(self) -> str:
        if hasattr(self, "vision_provider_combo"):
            data = self.vision_provider_combo.currentData()
            if data:
                return str(data)
        return "gemini"

    def _has_vision_credentials(self) -> bool:
        provider = self._selected_vision_provider()
        api_key = self.vision_api_key_input.text().strip() if hasattr(self, "vision_api_key_input") else ""
        if provider == "gemini":
            return bool(api_key)
        base_url = (
            self.vision_base_url_input.text().strip()
            if hasattr(self, "vision_base_url_input")
            else ""
        ) or DEFAULT_OPENAI_BASE_URL
        return bool(api_key) or _is_localhost_url(base_url)

    def _update_prompt_mode_ui(self, has_image: bool) -> None:
        if hasattr(self, "prompt_input"):
            if has_image:
                self.prompt_input.setPlaceholderText(
                    "Extra direction / Scene (optional, e.g. in a neon studio, smiling warmly)"
                )
                self.prompt_input.setToolTip(
                    "Optional extra direction or scene combined with your reference image and Face/Build/Outfit anchors"
                )
            else:
                self.prompt_input.setPlaceholderText("Describe target character/style or base instruction")
                self.prompt_input.setToolTip("Describe the target character, clothing, background, or visual style")
        self._update_presets_for_mode(has_image)

    def _update_presets_for_mode(self, has_image: bool) -> None:
        if not hasattr(self, "presets_layout"):
            return
        self.presets = dict(REF_MODE_PRESETS if has_image else TEXT_MODE_PRESETS)
        while self.presets_layout.count():
            item = self.presets_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for name, prompt_text in self.presets.items():
            btn = QPushButton(name)
            btn.setObjectName("presetBtn")
            btn.clicked.connect(lambda checked, n=name, p=prompt_text: self.set_preset(n, p))
            self.presets_layout.addWidget(btn)
        self.presets_layout.addStretch()

    def _build_effective_prompt(self, has_image: bool) -> str:
        raw_prompt = self.prompt_input.text()
        face = self.face_anchor_input.text() if hasattr(self, "face_anchor_input") else ""
        build = self.build_anchor_input.text() if hasattr(self, "build_anchor_input") else ""
        outfit = self.outfit_anchor_input.text() if hasattr(self, "outfit_anchor_input") else ""
        return build_identity_prompt(
            base_prompt=raw_prompt,
            has_reference_image=has_image,
            face_features=face,
            body_build=build,
            character_outfit=outfit,
        )

    def _has_any_prompt_input(self) -> bool:
        fields = [self.prompt_input.text()]
        if hasattr(self, "face_anchor_input"):
            fields.extend([
                self.face_anchor_input.text(),
                self.build_anchor_input.text(),
                self.outfit_anchor_input.text(),
            ])
        return any(f.strip() for f in fields)

    def _update_enhance_tooltip(self) -> None:
        if not hasattr(self, "enhance_cb"):
            return
        model_name = self._selected_model_name()
        if model_name in ("lucy-2.6", "lucy-latest"):
            self.enhance_cb.setToolTip(
                f"{model_name} A/B tip: ON expands build/material tokens; "
                "OFF locks your exact structured anchor wording. Toggle and click Apply/Re-anchor to compare."
            )
        else:
            self.enhance_cb.setToolTip(
                "Let Decart rewrite/expand your prompt. Auto-defaults OFF when a reference image is attached for steadier identity."
            )

    def _update_prompt_preview(self) -> None:
        if not hasattr(self, "prompt_preview_label"):
            return
        has_image = self.preprocessed_ref is not None
        preview = self._build_effective_prompt(has_image=has_image)
        if preview:
            self.prompt_preview_label.setText(f"Prompt: {preview}")
        else:
            self.prompt_preview_label.setText("Prompt: (enter a description, anchors, or upload a reference image)")

    def _set_framing_status(self, message: str, state: str = "neutral") -> None:
        if not hasattr(self, "framing_status_label"):
            return
        self.framing_status_label.setText(message)
        self.framing_status_label.setProperty("state", state)
        self.framing_status_label.style().unpolish(self.framing_status_label)
        self.framing_status_label.style().polish(self.framing_status_label)
        self.framing_status_label.setVisible(bool(message))

    def _set_connect_button_style(self, text: str, live: bool, enabled: bool = True) -> None:
        self.connect_btn.setText(text)
        self.connect_btn.setProperty("live", "true" if live else "false")
        self.connect_btn.style().unpolish(self.connect_btn)
        self.connect_btn.style().polish(self.connect_btn)
        self.connect_btn.setEnabled(enabled)

    # --- UI Construction ---
    def init_ui(self) -> None:
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(8)

        # Top Bar: API Key + Model + Camera + Toggles
        top_bar = QHBoxLayout()
        top_bar.setSpacing(6)

        self.api_key_input = QLineEdit()
        self.api_key_input.setPlaceholderText("Decart API Key")
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_input.setMinimumWidth(140)
        save_key_btn = QPushButton("Save Key")
        save_key_btn.clicked.connect(self.save_api_key)

        self.model_combo = QComboBox()
        self.model_combo.setToolTip("Select Decart realtime model (lucy-2.6 offers the strongest identity retention)")
        for label, model_id in AVAILABLE_MODELS:
            self.model_combo.addItem(label, model_id)
        self.model_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.model_combo.currentIndexChanged.connect(self._on_model_changed)

        self.camera_combo = QComboBox()
        self.camera_combo.setToolTip("Select physical webcam")
        self.camera_combo.currentIndexChanged.connect(self._on_camera_changed)

        self.fast_mode_cb = QCheckBox("Fast")
        self.fast_mode_cb.setToolTip(
            "Decart fast tier (lower latency for lucy-2.6/2.5/latest; US region, 2x API billing)."
        )

        self.mirror_cb = QCheckBox("Mirror")
        self.mirror_cb.setToolTip("Flip webcam horizontally")
        self.mirror_cb.toggled.connect(self._on_mirror_toggled)

        self.pip_cb = QCheckBox("PiP")
        self.pip_cb.setChecked(True)
        self.pip_cb.setToolTip("Show/hide draggable local camera preview overlay")
        self.pip_cb.toggled.connect(self._on_pip_toggled)

        top_bar.addWidget(self.api_key_input, stretch=1)
        top_bar.addWidget(save_key_btn)
        top_bar.addWidget(self.model_combo)
        top_bar.addWidget(self.camera_combo)
        top_bar.addWidget(self.fast_mode_cb)
        top_bar.addWidget(self.mirror_cb)
        top_bar.addWidget(self.pip_cb)
        main_layout.addLayout(top_bar)

        # Central: Scalable Video Canvas with proportional draggable PiP
        self.video_canvas = VideoCanvasWidget()
        self.video_canvas.image_dropped.connect(self.load_reference_image)
        main_layout.addWidget(self.video_canvas, stretch=1)

        # Control Panel
        control_panel = QVBoxLayout()
        control_panel.setSpacing(6)

        # Prompt Row
        prompt_layout = QHBoxLayout()
        prompt_layout.setSpacing(6)

        self.prompt_input = QLineEdit()
        self.prompt_input.setPlaceholderText("Describe target character/style or base instruction")
        self.prompt_input.returnPressed.connect(self.apply_prompt)
        self.prompt_input.textChanged.connect(self._update_prompt_preview)

        self.anchors_toggle_btn = QPushButton("Anchors")
        self.anchors_toggle_btn.setObjectName("anchorsToggleBtn")
        self.anchors_toggle_btn.setCheckable(True)
        self.anchors_toggle_btn.setToolTip("Expand structured Face / Build / Outfit anchor fields for Lucy 2.6")
        self.anchors_toggle_btn.toggled.connect(self._on_anchors_toggled)

        self.vision_toggle_btn = QPushButton("Vision")
        self.vision_toggle_btn.setObjectName("visionToggleBtn")
        self.vision_toggle_btn.setCheckable(True)
        self.vision_toggle_btn.setToolTip("Configure Vision LLM auto-description settings (Gemini or OpenAI-compatible)")
        self.vision_toggle_btn.toggled.connect(self._on_vision_toggled)

        self.upload_image_btn = QPushButton("Upload Ref")
        self.upload_image_btn.setToolTip("Upload a reference image (or drag & drop onto the video canvas)")
        self.upload_image_btn.clicked.connect(self.upload_reference_image)

        self.reanchor_btn = QPushButton("Re-anchor")
        self.reanchor_btn.setToolTip("Manually re-send the cached reference image + prompt (cooldown-protected)")
        self.reanchor_btn.clicked.connect(self.reanchor_identity)
        self.reanchor_btn.setEnabled(False)

        self.apply_btn = QPushButton("Apply")
        self.apply_btn.setObjectName("applyBtn")
        self.apply_btn.clicked.connect(self.apply_prompt)

        prompt_layout.addWidget(self.prompt_input, stretch=1)
        prompt_layout.addWidget(self.anchors_toggle_btn)
        prompt_layout.addWidget(self.vision_toggle_btn)
        prompt_layout.addWidget(self.upload_image_btn)
        prompt_layout.addWidget(self.reanchor_btn)
        prompt_layout.addWidget(self.apply_btn)
        control_panel.addLayout(prompt_layout)

        # Collapsible Identity Anchors Panel (Face / Build / Outfit)
        self.anchors_frame = QFrame()
        self.anchors_frame.setObjectName("anchorsFrame")
        anchors_layout = QVBoxLayout(self.anchors_frame)
        anchors_layout.setContentsMargins(8, 6, 8, 6)
        anchors_layout.setSpacing(5)

        anchors_grid = QHBoxLayout()
        anchors_grid.setSpacing(6)

        self.face_anchor_input = QLineEdit()
        self.face_anchor_input.setPlaceholderText("Face (e.g. sharp jawline, brown eyes, curly hair)")
        self.face_anchor_input.setToolTip("Facial identity traits to lock across frames")
        self.face_anchor_input.returnPressed.connect(self.apply_prompt)
        self.face_anchor_input.textChanged.connect(self._update_prompt_preview)

        self.build_anchor_input = QLineEdit()
        self.build_anchor_input.setPlaceholderText("Build (e.g. broad-shouldered athletic build)")
        self.build_anchor_input.setToolTip("Body build, shoulder width, and posture to preserve")
        self.build_anchor_input.returnPressed.connect(self.apply_prompt)
        self.build_anchor_input.textChanged.connect(self._update_prompt_preview)

        self.outfit_anchor_input = QLineEdit()
        self.outfit_anchor_input.setPlaceholderText("Outfit (e.g. fitted matte-black jacket, rigid collar)")
        self.outfit_anchor_input.setToolTip("Garment structure, fit, material, and key accessories")
        self.outfit_anchor_input.returnPressed.connect(self.apply_prompt)
        self.outfit_anchor_input.textChanged.connect(self._update_prompt_preview)

        anchors_grid.addWidget(self.face_anchor_input, stretch=1)
        anchors_grid.addWidget(self.build_anchor_input, stretch=1)
        anchors_grid.addWidget(self.outfit_anchor_input, stretch=1)
        anchors_layout.addLayout(anchors_grid)

        self.prompt_preview_label = ElidedLabel("")
        self.prompt_preview_label.setObjectName("promptPreviewLabel")
        anchors_layout.addWidget(self.prompt_preview_label)

        self.anchors_frame.setVisible(False)
        control_panel.addWidget(self.anchors_frame)

        # Collapsible Vision LLM Settings Panel
        self.vision_frame = QFrame()
        self.vision_frame.setObjectName("visionFrame")
        vision_layout = QHBoxLayout(self.vision_frame)
        vision_layout.setContentsMargins(8, 6, 8, 6)
        vision_layout.setSpacing(6)

        self.vision_provider_combo = QComboBox()
        self.vision_provider_combo.setToolTip("Vision LLM provider for auto-extracting Face / Build / Outfit anchors")
        for label, provider_id in VISION_PROVIDERS:
            self.vision_provider_combo.addItem(label, provider_id)
        self.vision_provider_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.vision_provider_combo.currentIndexChanged.connect(self._on_vision_provider_changed)

        self.vision_api_key_input = QLineEdit()
        self.vision_api_key_input.setPlaceholderText("Vision API Key")
        self.vision_api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.vision_api_key_input.setMinimumWidth(120)

        self.vision_save_key_btn = QPushButton("Save Vision Key")
        self.vision_save_key_btn.clicked.connect(self.save_vision_api_key)

        self.vision_model_input = QLineEdit()
        self.vision_model_input.setPlaceholderText(DEFAULT_GEMINI_MODEL)
        self.vision_model_input.setToolTip("Vision model ID (leave blank for provider default)")
        self.vision_model_input.setMinimumWidth(120)

        self.vision_base_url_input = QLineEdit()
        self.vision_base_url_input.setPlaceholderText(DEFAULT_OPENAI_BASE_URL)
        self.vision_base_url_input.setToolTip("Base URL for OpenAI-compatible vision endpoints (e.g. http://localhost:11434/v1)")
        self.vision_base_url_input.setMinimumWidth(150)
        self.vision_base_url_input.setVisible(False)

        vision_layout.addWidget(self.vision_provider_combo)
        vision_layout.addWidget(self.vision_api_key_input, stretch=1)
        vision_layout.addWidget(self.vision_save_key_btn)
        vision_layout.addWidget(self.vision_model_input, stretch=1)
        vision_layout.addWidget(self.vision_base_url_input, stretch=1)

        self.vision_frame.setVisible(False)
        control_panel.addWidget(self.vision_frame)

        # Reference Image Preview + Cloud Identity Controls Row
        ref_row = QHBoxLayout()
        ref_row.setSpacing(8)

        self.image_preview_label = QLabel("No ref")
        self.image_preview_label.setObjectName("imagePreviewLabel")
        self.image_preview_label.setFixedSize(64, 48)
        self.image_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        info_col = QVBoxLayout()
        info_col.setSpacing(2)
        self.image_info_label = ElidedLabel("No reference image selected (drag & drop onto canvas supported)")
        self.image_info_label.setObjectName("imageInfoLabel")
        self.image_warn_label = ElidedLabel("")
        self.image_warn_label.setObjectName("imageWarnLabel")
        self.image_warn_label.setVisible(False)
        self.framing_status_label = ElidedLabel("")
        self.framing_status_label.setObjectName("framingStatusLabel")
        self.framing_status_label.setVisible(False)
        info_col.addWidget(self.image_info_label)
        info_col.addWidget(self.image_warn_label)
        info_col.addWidget(self.framing_status_label)

        self.recent_refs_combo = QComboBox()
        self.recent_refs_combo.setToolTip("Select a previously used reference image and its cached Face/Build/Outfit anchors")
        self.recent_refs_combo.addItem("Recent Refs...", None)
        self.recent_refs_combo.setMaximumWidth(160)
        self.recent_refs_combo.currentIndexChanged.connect(self._on_recent_ref_selected)

        self.framing_combo = QComboBox()
        self.framing_combo.setToolTip(
            "Upper Body / Build keeps shoulders & outfit; Close Portrait maximizes face detail; "
            "Character Sheet letterboxes full image so multi-angle turnaround sheets are never cropped."
        )
        for label, mode_id in FRAMING_OPTIONS:
            self.framing_combo.addItem(label, mode_id)
        self.framing_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.framing_combo.currentIndexChanged.connect(self._on_framing_mode_changed)

        self.check_framing_btn = QPushButton("Check Framing")
        self.check_framing_btn.setToolTip("Compare reference face size against live webcam framing (one-shot, zero FPS cost)")
        self.check_framing_btn.clicked.connect(self.check_framing_match)
        self.check_framing_btn.setEnabled(False)

        self.reanalyze_btn = QPushButton("Re-analyze")
        self.reanalyze_btn.setToolTip("Call Vision LLM to re-extract Face / Build / Outfit anchors for the current reference")
        self.reanalyze_btn.clicked.connect(self.reanalyze_reference)
        self.reanalyze_btn.setEnabled(False)

        self.enhance_cb = QCheckBox("Enhance Prompt")
        self.enhance_cb.setChecked(True)
        self.enhance_cb.clicked.connect(self._on_enhance_clicked)

        self.match_lighting_cb = QCheckBox("Match Lighting")
        self.match_lighting_cb.setChecked(True)
        self.match_lighting_cb.setToolTip(
            "Gently match reference image exposure/color balance to your webcam feed to reduce lighting flicker."
        )
        self.match_lighting_cb.toggled.connect(self._on_match_lighting_toggled)

        self.clear_image_btn = QPushButton("Clear")
        self.clear_image_btn.setObjectName("clearImageBtn")
        self.clear_image_btn.clicked.connect(self.clear_reference_image)
        self.clear_image_btn.setEnabled(False)

        ref_row.addWidget(self.image_preview_label)
        ref_row.addLayout(info_col, stretch=1)
        ref_row.addWidget(self.recent_refs_combo)
        ref_row.addWidget(self.framing_combo)
        ref_row.addWidget(self.clear_image_btn)
        control_panel.addLayout(ref_row)

        ref_actions_row = QHBoxLayout()
        ref_actions_row.setSpacing(8)
        ref_actions_row.addWidget(self.check_framing_btn)
        ref_actions_row.addWidget(self.reanalyze_btn)
        ref_actions_row.addWidget(self.match_lighting_cb)
        ref_actions_row.addWidget(self.enhance_cb)
        ref_actions_row.addStretch()
        control_panel.addLayout(ref_actions_row)
        self._update_enhance_tooltip()
        self._update_prompt_preview()

        # Presets (horizontal scroll area without rigid fixed height clipping DPI fonts)
        presets_scroll = QScrollArea()
        presets_scroll.setWidgetResizable(True)
        presets_scroll.setFrameShape(QFrame.Shape.NoFrame)
        presets_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        presets_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        presets_content = QWidget()
        self.presets_layout = QHBoxLayout(presets_content)
        self.presets_layout.setContentsMargins(0, 2, 0, 2)
        self.presets_layout.setSpacing(6)

        self.presets = dict(TEXT_MODE_PRESETS)
        self._update_presets_for_mode(has_image=False)

        presets_scroll.setWidget(presets_content)
        control_panel.addWidget(presets_scroll)

        # Bottom Bar: Status + Updates + Connect
        bottom_bar = QHBoxLayout()
        bottom_bar.setSpacing(8)
        self.status_label = ElidedLabel(f"LucidCam v{VERSION} | Status: Disconnected")
        self.status_label.setObjectName("statusLabel")

        update_btn = QPushButton("Check Updates")
        update_btn.clicked.connect(self.check_for_updates_task)

        self.connect_btn = QPushButton("Connect")
        self.connect_btn.setObjectName("connectBtn")
        self.connect_btn.setProperty("live", "false")
        self.connect_btn.clicked.connect(self.toggle_connection)

        bottom_bar.addWidget(self.status_label, stretch=1)
        bottom_bar.addWidget(update_btn)
        bottom_bar.addWidget(self.connect_btn)
        control_panel.addLayout(bottom_bar)

        main_layout.addLayout(control_panel)

    # --- Camera & Display Controls ---
    def _populate_cameras(self, selected_index: int = 0) -> None:
        self.camera_combo.blockSignals(True)
        self.camera_combo.clear()
        found = list_available_cameras(max_index=4)
        if not found:
            found = [selected_index]
        target_index = selected_index if selected_index in found else found[0]
        for idx in sorted(set(found)):
            self.camera_combo.addItem(f"Cam {idx}", idx)
        combo_idx = self.camera_combo.findData(target_index)
        if combo_idx >= 0:
            self.camera_combo.setCurrentIndex(combo_idx)
        self.camera_combo.blockSignals(False)

    def _on_camera_changed(self, _index: int) -> None:
        cam_idx = self.camera_combo.currentData()
        if cam_idx is not None and self.camera_thread:
            self.camera_thread.switch_camera(int(cam_idx))
            self.settings.setValue("camera_index", int(cam_idx))

    def _on_mirror_toggled(self, checked: bool) -> None:
        if self.camera_thread:
            self.camera_thread.set_mirror(checked)
        self.settings.setValue("mirror_input", checked)

    def _on_pip_toggled(self, checked: bool) -> None:
        self.video_canvas.set_pip_visible(checked)
        self.settings.setValue("pip_visible", checked)

    def _on_enhance_clicked(self) -> None:
        self._enhance_user_override = self.enhance_cb.isChecked()
        self.settings.setValue("enhance_prompt_override", self._enhance_user_override)

    def _on_model_changed(self, _index: int) -> None:
        self._update_enhance_tooltip()

    def _on_anchors_toggled(self, checked: bool) -> None:
        self.anchors_frame.setVisible(checked)
        self.settings.setValue("anchors_expanded", checked)

    def _on_vision_toggled(self, checked: bool) -> None:
        self.vision_frame.setVisible(checked)
        self.settings.setValue("vision_expanded", checked)

    def _sync_vision_provider_fields(self) -> None:
        provider = self._selected_vision_provider()
        is_openai = provider == "openai_compatible"
        self.vision_base_url_input.setVisible(is_openai)
        self.vision_model_input.setPlaceholderText(
            DEFAULT_OPENAI_MODEL if is_openai else DEFAULT_GEMINI_MODEL
        )
        saved_model = str(self.settings.value(f"vision_model_{provider}", "") or "")
        self.vision_model_input.setText(saved_model)
        self._load_vision_api_key()

    def _on_vision_provider_changed(self, _index: int) -> None:
        provider = self._selected_vision_provider()
        self.settings.setValue("vision_provider", provider)
        self._sync_vision_provider_fields()

    def _refresh_recent_refs(self, selected_sha256: Optional[str] = None) -> None:
        if not hasattr(self, "recent_refs_combo"):
            return
        self.recent_refs_combo.blockSignals(True)
        self.recent_refs_combo.clear()
        self.recent_refs_combo.addItem("Recent Refs...", None)
        for entry in self.ref_store.list_recent(limit=10):
            tag = " [cached]" if entry.has_anchors else ""
            self.recent_refs_combo.addItem(f"{entry.name}{tag}", entry.sha256)
        if selected_sha256:
            idx = self.recent_refs_combo.findData(selected_sha256)
            if idx >= 0:
                self.recent_refs_combo.setCurrentIndex(idx)
        self.recent_refs_combo.blockSignals(False)

    def _on_recent_ref_selected(self, _index: int) -> None:
        sha256 = self.recent_refs_combo.currentData()
        if not sha256:
            return
        entry = self.ref_store.get(str(sha256))
        if entry is None:
            self._refresh_recent_refs()
            return
        self.load_reference_image(entry.image_path)

    def _on_framing_mode_changed(self, _index: int) -> None:
        mode = self._selected_framing_mode()
        self.settings.setValue("framing_mode", mode)
        if self.reference_image_path:
            self.load_reference_image(self.reference_image_path)

    def _on_match_lighting_toggled(self, _checked: bool) -> None:
        # Re-preprocess existing reference image if one is loaded
        if self.reference_image_path:
            self.load_reference_image(self.reference_image_path)

    def check_framing_match(self) -> None:
        """One-shot YuNet comparison of reference vs live webcam face size."""
        if not self.preprocessed_ref:
            self._set_framing_status("", "neutral")
            return
        ref_ratio = self.preprocessed_ref.report.face_area_ratio
        if self.preprocessed_ref.report.framing_mode == "original":
            self._set_framing_status("Character sheet mode: match approximate head-to-torso framing in webcam.", "neutral")
            return
        if ref_ratio <= 0.0:
            self._set_framing_status("Framing check unavailable (no face detected in reference).", "neutral")
            return
        _, webcam_bgr = self.camera_thread.get_latest_frame() if self.camera_thread else (0, None)
        if webcam_bgr is None:
            self._set_framing_status("Framing check waiting for webcam frame.", "neutral")
            return
        available, cam_ratio = detect_face_area_ratio_bgr(webcam_bgr)
        if not available:
            self._set_framing_status("Framing check unavailable (face detector missing).", "neutral")
            return
        result = compare_framing(ref_ratio, cam_ratio)
        state_map = {"matched": "matched", "too_close": "adjust", "too_far": "adjust", "unavailable": "neutral"}
        self._set_framing_status(result.message, state_map.get(result.status, "neutral"))

    def _sync_enhance_default(self, has_image: bool) -> None:
        if self._enhance_user_override is None:
            self.enhance_cb.setChecked(not has_image)

    # --- Image Upload and Preprocessing ---
    def upload_reference_image(self) -> None:
        file_dialog = QFileDialog(self)
        file_dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
        exts = " ".join(f"*{ext}" for ext in SUPPORTED_IMAGE_FORMATS)
        file_dialog.setNameFilter(f"Images ({exts})")
        if file_dialog.exec() == QFileDialog.DialogCode.Accepted:
            self.load_reference_image(file_dialog.selectedFiles()[0])

    def load_reference_image(self, file_path: str) -> None:
        """Validate, smart-crop, analyze, optionally lighting-match, and cache a reference image."""
        try:
            _, webcam_bgr = self.camera_thread.get_latest_frame() if self.camera_thread else (0, None)
            framing_mode = self._selected_framing_mode()
            preprocessed = preprocess_reference_image(
                file_path=file_path,
                target_width=self.target_width,
                target_height=self.target_height,
                webcam_bgr=webcam_bgr,
                match_lighting=self.match_lighting_cb.isChecked(),
                framing_mode=framing_mode,
            )
            self.reference_image_path = preprocessed.path
            self.preprocessed_ref = preprocessed
            sha256 = compute_file_hash(preprocessed.path)
            is_new_ref = sha256 != self.current_ref_sha256
            self.current_ref_sha256 = sha256

            cached_entry = self.ref_store.get(sha256)
            if cached_entry is not None and cached_entry.has_anchors and is_new_ref:
                self.face_anchor_input.setText(cached_entry.face)
                self.build_anchor_input.setText(cached_entry.build)
                self.outfit_anchor_input.setText(cached_entry.outfit)
            elif is_new_ref:
                # Clear stale anchors from a previous reference when loading an uncached image
                self.face_anchor_input.setText("")
                self.build_anchor_input.setText("")
                self.outfit_anchor_input.setText("")

            self.ref_store.save_reference(
                preprocessed.path,
                sha256=sha256,
                preserve_existing_anchors=True,
            )
            self._refresh_recent_refs(selected_sha256=sha256)

            # Update preview thumbnail from compact RGB array
            prev = np.ascontiguousarray(preprocessed.preview_rgb)
            ph, pw, _ = prev.shape
            q_img = QImage(prev.data, pw, ph, 3 * pw, QImage.Format.Format_RGB888).copy()
            pix = QPixmap.fromImage(q_img).scaled(
                self.image_preview_label.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.image_preview_label.setPixmap(pix)

            r = preprocessed.report
            orig_kb = r.original_bytes // 1024
            out_kb = r.output_bytes // 1024
            mode_tag = FRAMING_LABELS.get(r.framing_mode, r.framing_mode)
            if r.face_check_available:
                face_tag = "Face OK" if r.face_detected else "No face"
            else:
                face_tag = "Cropped"
            light_tag = " | Lighting matched" if r.lighting_matched else ""
            self.image_info_label.setText(
                f"{Path(preprocessed.path).name} ({orig_kb}KB -> {out_kb}KB, {r.output_width}x{r.output_height} | {mode_tag} | {face_tag}{light_tag})"
            )

            if r.warnings:
                self.image_warn_label.setText("Warning: " + " ".join(r.warnings))
                self.image_warn_label.setVisible(True)
            else:
                self.image_warn_label.setText("")
                self.image_warn_label.setVisible(False)

            self.clear_image_btn.setEnabled(True)
            self.check_framing_btn.setEnabled(True)
            self.reanalyze_btn.setEnabled(not self._vision_analyzing)
            self.reanchor_btn.setEnabled(self._is_connected())
            self._sync_enhance_default(has_image=True)
            self._update_prompt_mode_ui(has_image=True)
            self._update_prompt_preview()
            if webcam_bgr is not None:
                self.check_framing_match()
            else:
                self._set_framing_status("", "neutral")
            logger.info("Loaded preprocessed reference image (%s): %s", r.framing_mode, preprocessed.path)
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Reference Image", str(exc))
        except Exception as exc:
            logger.exception("Failed to load reference image")
            QMessageBox.critical(self, "Error", f"Failed to load image: {exc}")

    def clear_reference_image(self) -> None:
        self.reference_image_path = None
        self.preprocessed_ref = None
        self.current_ref_sha256 = None
        self.image_preview_label.setPixmap(QPixmap())
        self.image_preview_label.setText("No ref")
        self.image_info_label.setText("No reference image selected (drag & drop onto canvas supported)")
        self.image_warn_label.setText("")
        self.image_warn_label.setVisible(False)
        self._set_framing_status("", "neutral")
        self.clear_image_btn.setEnabled(False)
        self.check_framing_btn.setEnabled(False)
        self.reanalyze_btn.setEnabled(False)
        self.reanchor_btn.setEnabled(False)
        self._refresh_recent_refs(selected_sha256=None)
        self._sync_enhance_default(has_image=False)
        self._update_prompt_mode_ui(has_image=False)
        self._update_prompt_preview()
        logger.info("Reference image cleared.")

    def _get_reference_image_bytes(self) -> Optional[bytes]:
        if self.preprocessed_ref is not None:
            return self.preprocessed_ref.image_bytes
        return None

    # --- Persistence & Safe Geometry ---
    def load_settings(self) -> None:
        last_prompt = self.settings.value("last_prompt", "")
        if last_prompt:
            self.prompt_input.setText(str(last_prompt))

        saved_model = self.settings.value("model_name", DEFAULT_MODEL)
        idx = self.model_combo.findData(saved_model)
        if idx >= 0:
            self.model_combo.setCurrentIndex(idx)
        self._update_enhance_tooltip()

        saved_framing = self.settings.value("framing_mode", DEFAULT_FRAMING_MODE)
        fidx = self.framing_combo.findData(saved_framing)
        if fidx >= 0:
            self.framing_combo.blockSignals(True)
            self.framing_combo.setCurrentIndex(fidx)
            self.framing_combo.blockSignals(False)

        self.face_anchor_input.setText(str(self.settings.value("anchor_face", "") or ""))
        self.build_anchor_input.setText(str(self.settings.value("anchor_build", "") or ""))
        self.outfit_anchor_input.setText(str(self.settings.value("anchor_outfit", "") or ""))

        anchors_expanded = self.settings.value("anchors_expanded", False, type=bool)
        self.anchors_toggle_btn.setChecked(anchors_expanded)
        self.anchors_frame.setVisible(anchors_expanded)

        saved_vision_provider = str(self.settings.value("vision_provider", "gemini") or "gemini")
        vp_idx = self.vision_provider_combo.findData(saved_vision_provider)
        if vp_idx >= 0:
            self.vision_provider_combo.blockSignals(True)
            self.vision_provider_combo.setCurrentIndex(vp_idx)
            self.vision_provider_combo.blockSignals(False)
        self.vision_base_url_input.setText(str(self.settings.value("vision_base_url", "") or ""))
        self._sync_vision_provider_fields()

        vision_expanded = self.settings.value("vision_expanded", False, type=bool)
        self.vision_toggle_btn.setChecked(vision_expanded)
        self.vision_frame.setVisible(vision_expanded)

        saved_enhance = self.settings.value("enhance_prompt_override", None)
        if saved_enhance is not None:
            if isinstance(saved_enhance, bool):
                self._enhance_user_override = saved_enhance
            else:
                self._enhance_user_override = str(saved_enhance).lower() in ("true", "1", "yes")
            self.enhance_cb.setChecked(self._enhance_user_override)

        self.fast_mode_cb.setChecked(self.settings.value("fast_mode", False, type=bool))
        self.mirror_cb.setChecked(self.settings.value("mirror_input", False, type=bool))
        self.match_lighting_cb.setChecked(self.settings.value("match_lighting", True, type=bool))
        self._update_prompt_preview()

        pip_visible = self.settings.value("pip_visible", True, type=bool)
        self.pip_cb.setChecked(pip_visible)
        self.video_canvas.set_pip_visible(pip_visible)

        pip_corner = str(self.settings.value("pip_corner", "bottom-right"))
        self.video_canvas.set_pip_corner(pip_corner)

        geometry = self.settings.value("geometry")
        if geometry:
            self.restoreGeometry(geometry)
            self._ensure_on_screen()

    def _ensure_on_screen(self) -> None:
        """Keep restored window within an active display after monitor changes."""
        screens = QGuiApplication.screens()
        if not screens:
            return
        win_rect = self.frameGeometry()
        if not any(s.availableGeometry().intersects(win_rect) for s in screens):
            primary = screens[0].availableGeometry()
            self.move(
                primary.x() + max(0, (primary.width() - self.width()) // 2),
                primary.y() + max(0, (primary.height() - self.height()) // 2),
            )

    def closeEvent(self, event) -> None:
        if not self._shutting_down:
            self._shutting_down = True
            self.settings.setValue("last_prompt", self.prompt_input.text())
            self.settings.setValue("model_name", self._selected_model_name())
            self.settings.setValue("framing_mode", self._selected_framing_mode())
            self.settings.setValue("anchor_face", self.face_anchor_input.text())
            self.settings.setValue("anchor_build", self.build_anchor_input.text())
            self.settings.setValue("anchor_outfit", self.outfit_anchor_input.text())
            self.settings.setValue("anchors_expanded", self.anchors_toggle_btn.isChecked())
            provider = self._selected_vision_provider()
            self.settings.setValue("vision_provider", provider)
            self.settings.setValue(f"vision_model_{provider}", self.vision_model_input.text().strip())
            self.settings.setValue("vision_base_url", self.vision_base_url_input.text().strip())
            self.settings.setValue("vision_expanded", self.vision_toggle_btn.isChecked())
            self.settings.setValue("fast_mode", self.fast_mode_cb.isChecked())
            self.settings.setValue("mirror_input", self.mirror_cb.isChecked())
            self.settings.setValue("match_lighting", self.match_lighting_cb.isChecked())
            self.settings.setValue("pip_visible", self.video_canvas.is_pip_visible())
            self.settings.setValue("pip_corner", self.video_canvas.pip_corner())
            self.settings.setValue("geometry", self.saveGeometry())

            self.local_timer.stop()
            self.hud_timer.stop()

            if self.connect_task and not self.connect_task.done():
                self.connect_task.cancel()
            if self.receive_task and not self.receive_task.done():
                self.receive_task.cancel()
            if self.output_task and not self.output_task.done():
                self.output_task.cancel()

            if self.vcam_worker:
                self.vcam_worker.stop()
                self.vcam_worker = None

            if self.realtime_client:
                try:
                    loop = asyncio.get_event_loop()
                    if loop.is_running():
                        loop.create_task(self.realtime_client.disconnect())
                except Exception as exc:
                    logger.warning("Cleanup disconnect scheduling error: %s", exc)
                self.realtime_client = None

            if self.camera_thread:
                self.camera_thread.stop()

        super().closeEvent(event)

    # --- Update Check ---
    @asyncSlot()
    async def check_for_updates_task(self) -> None:
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(UPDATE_URL, timeout=aiohttp.ClientTimeout(total=10)) as response:
                    if response.status != 200:
                        raise RuntimeError(f"Server returned HTTP {response.status}")
                    latest_version = (await response.text()).strip()
                    if parse_version(latest_version) > parse_version(VERSION):
                        self.show_info_message(
                            "Update Available",
                            f"LucidCam v{latest_version} is available (you have v{VERSION}).\n\n"
                            "Visit the GitHub repository to download the latest release.",
                        )
                    else:
                        self.show_info_message("Up to Date", f"You are running the latest version (v{VERSION}).")
        except Exception as exc:
            logger.warning("Update check failed: %s", exc)
            self.show_warning_message(
                "Update Check Failed",
                "Could not check for updates. Please verify your internet connection.",
            )

    # --- API Key Management ---
    def load_api_key(self) -> None:
        key = ""
        if keyring:
            try:
                key = keyring.get_password("DecartApp", "API_KEY") or ""
            except Exception as exc:
                logger.warning("Keyring read failed: %s", exc)
        if not key:
            key = str(self.settings.value("api_key", "") or "")
        if key:
            self.api_key_input.setText(key)

    def save_api_key(self) -> None:
        key = self.api_key_input.text().strip()
        if not key:
            QMessageBox.warning(self, "API Key", "Please enter a non-empty API key.")
            return
        saved_securely = False
        if keyring:
            try:
                keyring.set_password("DecartApp", "API_KEY", key)
                saved_securely = True
                # Remove any legacy plaintext fallback entry once keyring succeeds
                self.settings.remove("api_key")
            except Exception as exc:
                logger.warning("Keyring write failed, falling back to QSettings: %s", exc)
        if not saved_securely:
            self.settings.setValue("api_key", key)
            QMessageBox.information(self, "Saved", "API Key saved locally (OS keyring unavailable).")
        else:
            QMessageBox.information(self, "Success", "API Key saved securely to OS keyring.")

    def _load_vision_api_key(self) -> None:
        if not hasattr(self, "vision_api_key_input"):
            return
        provider = self._selected_vision_provider()
        account = f"VISION_API_KEY_{provider}"
        settings_key = f"vision_api_key_{provider}"
        key = ""
        if keyring:
            try:
                key = keyring.get_password("DecartApp", account) or ""
            except Exception as exc:
                logger.warning("Vision keyring read failed: %s", exc)
        if not key:
            key = str(self.settings.value(settings_key, "") or "")
        self.vision_api_key_input.setText(key)

    def save_vision_api_key(self) -> None:
        provider = self._selected_vision_provider()
        key = self.vision_api_key_input.text().strip()
        self.settings.setValue(f"vision_model_{provider}", self.vision_model_input.text().strip())
        self.settings.setValue("vision_base_url", self.vision_base_url_input.text().strip())
        if not key:
            QMessageBox.warning(self, "Vision API Key", "Please enter a non-empty Vision API key.")
            return
        account = f"VISION_API_KEY_{provider}"
        settings_key = f"vision_api_key_{provider}"
        saved_securely = False
        if keyring:
            try:
                keyring.set_password("DecartApp", account, key)
                saved_securely = True
                self.settings.remove(settings_key)
            except Exception as exc:
                logger.warning("Vision keyring write failed, falling back to QSettings: %s", exc)
        if not saved_securely:
            self.settings.setValue(settings_key, key)
            QMessageBox.information(self, "Saved", "Vision API Key saved locally (OS keyring unavailable).")
        else:
            QMessageBox.information(self, "Success", "Vision API Key saved securely to OS keyring.")

    async def _analyze_current_reference(self, force: bool = False) -> bool:
        """Extract Face/Build/Outfit anchors via Vision LLM, using persistent cache unless forced."""
        if self.preprocessed_ref is None:
            return False

        if not force:
            if self.current_ref_sha256:
                cached = self.ref_store.get(self.current_ref_sha256)
                if cached is not None and cached.has_anchors:
                    return False
            if any(
                field.text().strip()
                for field in (self.face_anchor_input, self.build_anchor_input, self.outfit_anchor_input)
            ):
                return False

        if not self._has_vision_credentials():
            if force:
                self.show_warning_message(
                    "Vision Settings",
                    "Please enter a Vision API key (or a localhost OpenAI-compatible base URL) in Vision settings.",
                )
            return False

        provider = self._selected_vision_provider()
        api_key = self.vision_api_key_input.text().strip()
        model = self.vision_model_input.text().strip()
        base_url = self.vision_base_url_input.text().strip()

        self._vision_analyzing = True
        self.reanalyze_btn.setEnabled(False)
        self.reanalyze_btn.setText("Analyzing...")
        prev_status = self.status_label.text()
        if not self._is_connected():
            self.status_label.setText("Status: Analyzing reference image...")

        try:
            anchors = await describe_reference_image(
                image_bytes=self.preprocessed_ref.image_bytes,
                provider=provider,
                api_key=api_key,
                model=model,
                base_url=base_url,
            )
            self.face_anchor_input.setText(anchors.face)
            self.build_anchor_input.setText(anchors.build)
            self.outfit_anchor_input.setText(anchors.outfit)
            if self.current_ref_sha256:
                self.ref_store.update_anchors(
                    self.current_ref_sha256,
                    face=anchors.face,
                    build=anchors.build,
                    outfit=anchors.outfit,
                    provider=anchors.provider,
                    model=anchors.model,
                )
                self._refresh_recent_refs(selected_sha256=self.current_ref_sha256)
            self._update_prompt_preview()
            logger.info("Vision anchors extracted (%s/%s).", anchors.provider, anchors.model)
            return True
        except VisionError as exc:
            logger.warning("Vision analysis failed: %s", exc)
            if force:
                self.show_warning_message("Vision Analysis Failed", str(exc))
            elif not self._is_connected():
                self.status_label.setText(prev_status)
            return False
        except Exception as exc:
            logger.exception("Unexpected Vision analysis error")
            if force:
                self.show_error_message("Vision Error", f"Failed to analyze reference image: {exc}")
            elif not self._is_connected():
                self.status_label.setText(prev_status)
            return False
        finally:
            self._vision_analyzing = False
            self.reanalyze_btn.setText("Re-analyze")
            self.reanalyze_btn.setEnabled(self.preprocessed_ref is not None)

    @asyncSlot()
    async def reanalyze_reference(self) -> None:
        ok = await self._analyze_current_reference(force=True)
        if ok and not self._is_connected():
            self.status_label.setText(f"LucidCam v{VERSION} | Status: Anchors updated")

    # --- Connection Lifecycle ---
    @asyncSlot()
    async def toggle_connection(self) -> None:
        if self.connecting and self.connect_task and not self.connect_task.done():
            self.connect_task.cancel()
            await self.disconnect()
            return

        if self._is_connected():
            await self.disconnect()
        else:
            self.connect_task = asyncio.create_task(self._connect())

    async def _connect(self) -> None:
        self.connecting = True
        self._set_connect_button_style("Cancel", live=False, enabled=True)
        try:
            await self.connect()
        except asyncio.CancelledError:
            logger.info("Connection attempt cancelled by user.")
            await self.disconnect()
        finally:
            self.connecting = False

    async def connect(self) -> None:
        api_key = self.api_key_input.text().strip()
        if not api_key:
            self.show_warning_message("Missing API Key", "Please enter your Decart API Key.")
            self.reset_ui()
            return

        model_name = self._selected_model_name()
        self.status_label.setText(f"Status: Connecting ({model_name})...")
        self.video_canvas.set_placeholder_text(f"Connecting to {model_name}...")

        try:
            model = models.realtime(model_name)
            client = DecartClient(api_key=api_key)

            self.target_width = int(getattr(model, "width", 1280))
            self.target_height = int(getattr(model, "height", 720))
            self.target_fps = int(getattr(model, "fps", 30))

            # 1. Start decoupled Virtual Camera worker thread
            try:
                self.vcam_worker = VirtualCameraWorker(
                    width=self.target_width,
                    height=self.target_height,
                    fps=self.target_fps,
                )
                self.vcam_worker.start()
                logger.info(
                    "Virtual camera worker started: %s (%dx%d @ %dfps)",
                    self.vcam_worker.device,
                    self.target_width,
                    self.target_height,
                    self.target_fps,
                )
            except Exception as exc:
                self.show_error_message(
                    "Driver Missing",
                    "Could not start virtual camera. Ensure OBS Virtual Camera or v4l2loopback is installed.\n"
                    f"Error: {exc}",
                )
                self.reset_ui()
                return

            # 2. Ensure camera thread matches model specs
            if not self.camera_thread or not self.camera_thread.is_alive():
                cam_idx = int(self.camera_combo.currentData() or 0)
                self.camera_thread = CameraThread(
                    camera_index=cam_idx,
                    target_width=self.target_width,
                    target_height=self.target_height,
                    target_fps=self.target_fps,
                    mirror=self.mirror_cb.isChecked(),
                )
                self.camera_thread.start()
            else:
                self.camera_thread.set_target_size(self.target_width, self.target_height, self.target_fps)

            warmed_up = False
            for _ in range(50):
                if self.camera_thread.running:
                    warmed_up = True
                    break
                await asyncio.sleep(0.1)

            if not warmed_up:
                raise RuntimeError("Could not open local camera. It may be in use by another app.")

            # Re-preprocess reference image if lighting match is enabled and webcam is now live
            if self.reference_image_path and self.match_lighting_cb.isChecked():
                _, cam_bgr = self.camera_thread.get_latest_frame()
                if cam_bgr is not None:
                    try:
                        self.preprocessed_ref = preprocess_reference_image(
                            file_path=self.reference_image_path,
                            target_width=self.target_width,
                            target_height=self.target_height,
                            webcam_bgr=cam_bgr,
                            match_lighting=True,
                            framing_mode=self._selected_framing_mode(),
                        )
                    except Exception as exc:
                        logger.warning("Pre-connect lighting match failed: %s", exc)
            if self.preprocessed_ref is not None:
                self.check_framing_match()

            # 3. Start LiveKit camera source bridge
            self.camera_source = LiveKitCameraSource(
                self.camera_thread,
                fps=self.target_fps,
                width=self.target_width,
                height=self.target_height,
            )
            await self.camera_source.start()

            # 4. Build initial state (auto-analyze reference via Vision if uncached)
            image_bytes = self._get_reference_image_bytes()
            has_image = image_bytes is not None

            if has_image:
                await self._analyze_current_reference(force=False)

            if not self._has_any_prompt_input() and not has_image:
                prompt_text = generate_prompt(
                    "Replace the character in the video with an older man with wild white hair, a thick white mustache, deep wrinkles, and warm, intelligent eyes.",
                    has_reference_image=False,
                )
            else:
                prompt_text = self._build_effective_prompt(has_image=has_image)
            enhance_flag = self.enhance_cb.isChecked()

            initial_state = ModelState(
                prompt=Prompt(text=prompt_text, enhance=enhance_flag),
            )
            if image_bytes:
                initial_state.image = image_bytes

            options_kwargs = {
                "model": model,
                "on_remote_stream": self.handle_remote_stream,
                "initial_state": initial_state,
            }
            if self.fast_mode_cb.isChecked() and model_name in ("lucy-2.6", "lucy-latest", "lucy-2.5"):
                options_kwargs["speed"] = "fast"

            self.realtime_client = await RealtimeClient.connect(
                base_url=client.base_url,
                api_key=client.api_key,
                local_track=self.camera_source.track,
                options=RealtimeConnectOptions(**options_kwargs),
            )

            self._last_reanchor_ts = time.monotonic()
            self.reanchor_btn.setEnabled(has_image)
            self._set_connect_button_style("Disconnect", live=True, enabled=True)
            speed_tag = " [fast]" if options_kwargs.get("speed") == "fast" else ""
            self.status_label.setText(f"Status: Live | {model_name}{speed_tag} | {prompt_text}")
            logger.info("Connected to Decart %s%s (enhance=%s, ref=%s)", model_name, speed_tag, enhance_flag, has_image)

        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Connection failed")
            self.show_error_message("Connection Error", f"Failed to connect: {exc}")
            await self.disconnect()

    async def _cancel_task(self, task: Optional[asyncio.Task]) -> None:
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.warning("Task cleanup error: %s", exc)

    async def disconnect(self) -> None:
        self.status_label.setText("Status: Disconnecting...")
        await self._cancel_task(self.receive_task)
        self.receive_task = None
        await self._cancel_task(self.output_task)
        self.output_task = None

        self._latest_remote_frame = None
        self._remote_frame_id = 0
        self._remote_fps = 0.0

        if self.realtime_client:
            try:
                await self.realtime_client.disconnect()
            except Exception as exc:
                logger.warning("Error disconnecting realtime client: %s", exc)
            self.realtime_client = None

        if self.camera_source:
            try:
                await self.camera_source.stop()
            except Exception as exc:
                logger.warning("Error stopping camera source: %s", exc)
            self.camera_source = None

        if self.vcam_worker:
            self.vcam_worker.stop()
            self.vcam_worker = None

        self.reset_ui()

    def reset_ui(self) -> None:
        self.status_label.setText(f"LucidCam v{VERSION} | Status: Disconnected")
        self._set_connect_button_style("Connect", live=False, enabled=True)
        self.reanchor_btn.setEnabled(False)
        self.video_canvas.clear_main_frame("Connect to start")

    # --- Stream Handling (dirty-frame gated, zero task leaks) ---
    def handle_remote_stream(self, transformed_stream) -> None:
        # Cancel any prior stream tasks defensively
        if self.receive_task and not self.receive_task.done():
            self.receive_task.cancel()
        if self.output_task and not self.output_task.done():
            self.output_task.cancel()

        async def receive_frames() -> None:
            last_ts = time.monotonic()
            try:
                video_stream = VideoStream(transformed_stream)
                async for frame_event in video_stream:
                    now = time.monotonic()
                    dt = now - last_ts
                    last_ts = now
                    if dt > 0:
                        inst = min(120.0, 1.0 / dt)
                        self._remote_fps = inst if self._remote_fps == 0.0 else (self._remote_fps * 0.85 + inst * 0.15)
                    self._latest_remote_frame = frame_event.frame
                    self._remote_frame_id += 1
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.error("Error receiving remote stream: %s", exc)

        async def run_output_loop() -> None:
            frame_time = 1.0 / float(self.target_fps)
            last_processed_id = -1
            try:
                while True:
                    loop_start = time.monotonic()
                    frame_id = self._remote_frame_id
                    frame = self._latest_remote_frame

                    if frame is not None and frame_id != last_processed_id:
                        last_processed_id = frame_id
                        try:
                            argb_frame = frame.convert(VideoBufferType.RGBA)
                            img_rgba = np.frombuffer(argb_frame.data, dtype=np.uint8).reshape(
                                argb_frame.height, argb_frame.width, 4
                            )
                            # Single contiguous RGB copy shared by both Qt display and vcam worker
                            img_rgb = np.ascontiguousarray(img_rgba[:, :, :3])

                            if self.vcam_worker:
                                self.vcam_worker.submit_frame(frame_id, img_rgb)

                            if not self.isMinimized():
                                h, w, _ = img_rgb.shape
                                q_img = QImage(img_rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()
                                self.frame_emitter.frame_received.emit(q_img)
                        except Exception as exc:
                            logger.error("Error processing remote frame: %s", exc)

                    elapsed = time.monotonic() - loop_start
                    await asyncio.sleep(max(0.002, frame_time - elapsed))
            except asyncio.CancelledError:
                pass

        self.receive_task = asyncio.create_task(receive_frames())
        self.output_task = asyncio.create_task(run_output_loop())

    @pyqtSlot(QImage)
    def update_video_canvas(self, q_img: QImage) -> None:
        self.video_canvas.set_main_frame(q_img)

    # --- Prompt & Identity Actions ---
    @asyncSlot()
    async def apply_prompt(self) -> None:
        await self._send_state_update(force_image=False)

    @asyncSlot()
    async def reanchor_identity(self) -> None:
        await self._reanchor_identity_async()

    async def _reanchor_identity_async(self) -> None:
        if not self._is_connected():
            return
        now = time.monotonic()
        remaining = REANCHOR_COOLDOWN_S - (now - self._last_reanchor_ts)
        if remaining > 0:
            self.status_label.setText(f"Re-anchor cooldown: wait {remaining:.1f}s to avoid flicker")
            return
        await self._send_state_update(force_image=True)

    async def _send_state_update(self, force_image: bool = False) -> None:
        if not self._is_connected():
            self.show_warning_message("Warning", "Not connected. Please click Connect first.")
            return

        try:
            image_bytes = self._get_reference_image_bytes()
            has_image = image_bytes is not None

            if not self._has_any_prompt_input() and not has_image:
                self.show_warning_message("Warning", "Please enter a prompt, identity anchors, or attach a reference image.")
                return

            prompt_text = self._build_effective_prompt(has_image=has_image)
            enhance_flag = self.enhance_cb.isChecked()

            kwargs = {
                "prompt": prompt_text,
                "enhance": enhance_flag,
            }
            if has_image:
                kwargs["image"] = image_bytes

            await self.realtime_client.set(SetInput(**kwargs))
            self._last_reanchor_ts = time.monotonic()
            self.reanchor_btn.setEnabled(has_image)

            tag = "Re-anchored" if force_image else "Applied"
            ref_suffix = " + Ref" if has_image else ""
            self.status_label.setText(f"Status: Live | {tag}{ref_suffix}: {prompt_text}")
            logger.info("%s state update (enhance=%s, ref=%s): %s", tag, enhance_flag, has_image, prompt_text)
        except Exception as exc:
            logger.exception("Failed to apply prompt")
            self.show_error_message("Error", f"Failed to apply prompt: {exc}")

    def set_preset(self, _name: str, prompt_text: str) -> None:
        self.prompt_input.setText(prompt_text)
        if self._is_connected():
            self.apply_prompt()

    # --- Local PiP Preview & HUD ---
    def update_local_preview(self) -> None:
        if self.isMinimized() or not self.video_canvas.is_pip_visible() or not self.camera_thread:
            return
        frame_id, frame_bgr = self.camera_thread.get_latest_frame()
        if frame_bgr is None or frame_id == self._last_local_frame_id:
            return
        self._last_local_frame_id = frame_id
        try:
            rgb_frame = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
            h, w, _ = rgb_frame.shape
            q_img = QImage(rgb_frame.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()
            self.video_canvas.set_pip_frame(q_img)
        except Exception as exc:
            logger.error("Error updating local preview: %s", exc)

    def _update_hud(self) -> None:
        if self.isMinimized():
            return
        cam_fps = self.camera_thread.get_fps() if self.camera_thread else 0.0
        if self._is_connected():
            vcam_fps = self.vcam_worker.get_fps() if self.vcam_worker else 0.0
            dropped = self.vcam_worker.dropped_frames if self.vcam_worker else 0
            model_name = self._selected_model_name()
            hud = f"LIVE · {model_name} · IN {cam_fps:.0f} · AI {self._remote_fps:.0f} · VCAM {vcam_fps:.0f} fps"
            if dropped:
                hud += f" · Drop {dropped}"
        else:
            hud = f"CAM {cam_fps:.0f} fps" if cam_fps > 0 else ""
        self.video_canvas.set_hud_text(hud)


if __name__ == "__main__":
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    app = QApplication(sys.argv)
    app.setApplicationName("LucidCam")
    app.setApplicationVersion(VERSION)

    loop = QEventLoop(app)
    asyncio.set_event_loop(loop)

    window = DecartApp()
    window.show()

    with loop:
        loop.run_forever()
