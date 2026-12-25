"""
Scalable PyQt6 display widgets for LucidCam 2.0.

Replaces fixed-size QLabel.setPixmap() rendering with a custom QWidget that
paints frames directly via QPainter, preventing resize feedback loops,
eliminating per-frame QPixmap churn, and positioning a proportional PiP overlay
cleanly across window resizes, maximizes, and DPI changes.
"""

from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt, QRect, QPoint, pyqtSignal, QSize
from PyQt6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QFontMetrics,
    QImage,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import QLabel, QSizePolicy, QWidget

from image_preprocessor import SUPPORTED_IMAGE_FORMATS


class ElidedLabel(QLabel):
    """QLabel that elides long text instead of pushing the window wider."""

    def __init__(self, text: str = "", parent: Optional[QWidget] = None):
        super().__init__(text, parent)
        self._full_text = text
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(80)

    def setText(self, text: str) -> None:  # noqa: N802 (Qt naming)
        self._full_text = text or ""
        self.setToolTip(self._full_text)
        self._update_elided()

    def fullText(self) -> str:  # noqa: N802
        return self._full_text

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_elided()

    def _update_elided(self) -> None:
        metrics = QFontMetrics(self.font())
        elided = metrics.elidedText(self._full_text, Qt.TextElideMode.ElideRight, max(20, self.width() - 4))
        super().setText(elided)


class VideoCanvasWidget(QWidget):
    """
    GPU-friendly aspect-preserving video canvas with:
    - Zero resize ballooning (draws QImage in paintEvent, no QLabel sizeHint loop)
    - Proportional Picture-in-Picture (PiP) local camera overlay
    - Click-and-drag PiP corner snapping (top-left, top-right, bottom-left, bottom-right)
    - Optional drag-and-drop reference image loading
    - Subtle corner HUD pill for live FPS / identity / status metrics
    """

    image_dropped = pyqtSignal(str)

    CORNERS = ("top-left", "top-right", "bottom-left", "bottom-right")

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(320, 200)
        self.setAcceptDrops(True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

        self._main_image: Optional[QImage] = None
        self._pip_image: Optional[QImage] = None
        self._pip_visible: bool = True
        self._pip_corner: str = "bottom-right"
        self._pip_rect: QRect = QRect()
        self._dragging_pip: bool = False
        self._drag_offset: QPoint = QPoint()
        self._drag_pos: Optional[QPoint] = None
        self._drag_over_image: bool = False

        self._placeholder_text: str = "Connect to start"
        self._hud_text: str = ""
        self._mirror_pip: bool = False

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(864, 486)

    # --- Frame Updates ---
    def set_main_frame(self, q_img: Optional[QImage]) -> None:
        self._main_image = q_img
        self.update()

    def clear_main_frame(self, placeholder: str = "Connect to start") -> None:
        self._main_image = None
        self._placeholder_text = placeholder
        self.update()

    def set_pip_frame(self, q_img: Optional[QImage]) -> None:
        self._pip_image = q_img
        if self._pip_visible and not self._pip_rect.isEmpty():
            # Dirty only the PiP area when we already have a main frame
            self.update(self._pip_rect.adjusted(-4, -4, 4, 4))
        elif self._pip_visible:
            self.update()

    def set_pip_visible(self, visible: bool) -> None:
        self._pip_visible = bool(visible)
        self.update()

    def is_pip_visible(self) -> bool:
        return self._pip_visible

    def set_pip_corner(self, corner: str) -> None:
        if corner in self.CORNERS:
            self._pip_corner = corner
            self._update_pip_rect()
            self.update()

    def pip_corner(self) -> str:
        return self._pip_corner

    def set_mirror_pip(self, mirror: bool) -> None:
        self._mirror_pip = bool(mirror)
        self.update()

    def set_hud_text(self, text: str) -> None:
        if text != self._hud_text:
            self._hud_text = text
            self.update(QRect(0, 0, self.width(), 40))

    def set_placeholder_text(self, text: str) -> None:
        self._placeholder_text = text
        if self._main_image is None:
            self.update()

    # --- Geometry ---
    def compute_pip_rect(self) -> QRect:
        """Compute proportional 16:9 PiP rectangle inside the canvas."""
        margin = max(8, min(18, int(min(self.width(), self.height()) * 0.025)))
        pip_w = int(self.width() * 0.22)
        pip_w = max(120, min(360, pip_w))
        max_allowed_w = max(80, self.width() - margin * 2)
        pip_w = min(pip_w, max_allowed_w)
        pip_h = max(68, int(round(pip_w * 9.0 / 16.0)))
        max_allowed_h = max(50, self.height() - margin * 2)
        if pip_h > max_allowed_h:
            pip_h = max_allowed_h
            pip_w = max(80, int(round(pip_h * 16.0 / 9.0)))

        if self._dragging_pip and self._drag_pos is not None:
            x = max(margin, min(self.width() - pip_w - margin, self._drag_pos.x() - self._drag_offset.x()))
            y = max(margin, min(self.height() - pip_h - margin, self._drag_pos.y() - self._drag_offset.y()))
            return QRect(x, y, pip_w, pip_h)

        if "left" in self._pip_corner:
            x = margin
        else:
            x = self.width() - pip_w - margin

        if "top" in self._pip_corner:
            y = margin
        else:
            y = self.height() - pip_h - margin

        return QRect(max(0, x), max(0, y), pip_w, pip_h)

    def _update_pip_rect(self) -> None:
        self._pip_rect = self.compute_pip_rect()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_pip_rect()

    # --- Painting ---
    def _aspect_fit_rect(self, src_w: int, src_h: int, bounds: QRect) -> QRect:
        if src_w <= 0 or src_h <= 0 or bounds.isEmpty():
            return bounds
        src_ratio = src_w / float(src_h)
        dst_ratio = bounds.width() / float(bounds.height())
        if src_ratio > dst_ratio:
            w = bounds.width()
            h = int(round(w / src_ratio))
        else:
            h = bounds.height()
            w = int(round(h * src_ratio))
        x = bounds.x() + (bounds.width() - w) // 2
        y = bounds.y() + (bounds.height() - h) // 2
        return QRect(x, y, w, h)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        full_rect = self.rect()
        # Background
        painter.fillRect(full_rect, QColor("#0B0B0D"))

        # Main video frame
        if self._main_image is not None and not self._main_image.isNull():
            target = self._aspect_fit_rect(self._main_image.width(), self._main_image.height(), full_rect)
            painter.drawImage(target, self._main_image)
        else:
            painter.setPen(QColor("#666A73"))
            font = QFont(self.font())
            font.setPointSize(max(11, min(16, int(self.width() * 0.018))))
            painter.setFont(font)
            painter.drawText(full_rect, Qt.AlignmentFlag.AlignCenter, self._placeholder_text)

        # HUD pill (top-left or top-right to avoid overlapping PiP)
        if self._hud_text:
            self._paint_hud(painter)

        # PiP overlay
        if self._pip_visible and self.width() >= 200 and self.height() >= 140:
            self._update_pip_rect()
            self._paint_pip(painter, self._pip_rect)

        # Drag-and-drop highlight overlay
        if self._drag_over_image:
            painter.fillRect(full_rect, QColor(0, 122, 255, 45))
            pen = QPen(QColor("#3584E4"), 3, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawRoundedRect(full_rect.adjusted(6, 6, -6, -6), 8, 8)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(full_rect, Qt.AlignmentFlag.AlignCenter, "Drop reference image here")

        # Subtle border
        border_pen = QPen(QColor("#26282E"), 1)
        painter.setPen(border_pen)
        painter.drawRoundedRect(full_rect.adjusted(0, 0, -1, -1), 6, 6)
        painter.end()

    def _paint_hud(self, painter: QPainter) -> None:
        font = QFont(self.font())
        font.setPointSize(9)
        font.setBold(True)
        painter.setFont(font)
        fm = QFontMetrics(font)
        tw = fm.horizontalAdvance(self._hud_text)
        th = fm.height()
        pad_x, pad_y = 10, 4
        pill_w = tw + pad_x * 2
        pill_h = th + pad_y * 2
        margin = 10
        x = self.width() - pill_w - margin if self._pip_corner == "top-left" and self._pip_visible else margin
        y = margin
        pill_rect = QRect(x, y, pill_w, pill_h)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(15, 16, 20, 190))
        painter.drawRoundedRect(pill_rect, pill_h // 2, pill_h // 2)
        painter.setPen(QColor("#E6EAF0"))
        painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, self._hud_text)

    def _paint_pip(self, painter: QPainter, rect: QRect) -> None:
        clip_path = QPainterPath()
        clip_path.addRoundedRect(float(rect.x()), float(rect.y()), float(rect.width()), float(rect.height()), 6.0, 6.0)

        painter.save()
        painter.setClipPath(clip_path)
        painter.fillRect(rect, QColor("#181A1F"))
        if self._pip_image is not None and not self._pip_image.isNull():
            img = self._pip_image.mirrored(True, False) if self._mirror_pip else self._pip_image
            target = self._aspect_fit_rect(img.width(), img.height(), rect)
            painter.drawImage(target, img)
        else:
            painter.setPen(QColor("#777C86"))
            font = QFont(self.font())
            font.setPointSize(9)
            painter.setFont(font)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "Camera")
        painter.restore()

        painter.setPen(QPen(QColor("#3584E4"), 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, 6, 6)

    # --- PiP Dragging ---
    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._pip_visible and self._pip_rect.contains(event.pos()):
            self._dragging_pip = True
            self._drag_offset = event.pos() - self._pip_rect.topLeft()
            self._drag_pos = event.pos()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._dragging_pip:
            self._drag_pos = event.pos()
            self._update_pip_rect()
            self.update()
            event.accept()
            return
        if self._pip_visible and self._pip_rect.contains(event.pos()):
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._dragging_pip and event.button() == Qt.MouseButton.LeftButton:
            center = self._pip_rect.center()
            horiz = "left" if center.x() < self.width() / 2 else "right"
            vert = "top" if center.y() < self.height() / 2 else "bottom"
            self._pip_corner = f"{vert}-{horiz}"
            self._dragging_pip = False
            self._drag_pos = None
            self.unsetCursor()
            self._update_pip_rect()
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    # --- Drag & Drop Reference Image ---
    def _extract_dropped_image(self, mime_data) -> Optional[str]:
        if mime_data.hasUrls():
            for url in mime_data.urls():
                if url.isLocalFile():
                    path = url.toLocalFile()
                    if any(path.lower().endswith(ext) for ext in SUPPORTED_IMAGE_FORMATS):
                        return path
        return None

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if self._extract_dropped_image(event.mimeData()):
            self._drag_over_image = True
            self.update()
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._drag_over_image = False
        self.update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        self._drag_over_image = False
        path = self._extract_dropped_image(event.mimeData())
        self.update()
        if path:
            self.image_dropped.emit(path)
            event.acceptProposedAction()
        else:
            event.ignore()
