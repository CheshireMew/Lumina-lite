from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPixmap
from PySide6.QtWidgets import QVBoxLayout, QWidget

from lumina_lite.companion.events import RuntimeEvent
from lumina_lite.desktop.event_bridge import QtEventBridge
from lumina_lite.desktop.widgets.avatar_frame_view import AvatarFrameView, parse_anchor


class AvatarWindow(QWidget):
    def __init__(
        self,
        *,
        always_on_top: bool,
        on_double_click: Callable[[], None] | None = None,
    ) -> None:
        flags = Qt.FramelessWindowHint | Qt.Tool
        if always_on_top:
            flags |= Qt.WindowStaysOnTopHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("Lumina Avatar")
        self.resize(360, 520)
        self._drag_pos: QPoint | None = None
        self._on_double_click = on_double_click
        self._frame_paths: list[str] = []
        self._frame_index = 0
        self._loop = True
        self._anchor_x = 0.5
        self._anchor_y = 1.0
        self._display_name = "Lumina"
        self._motion = "idle"
        self._pixmap_cache: dict[str, QPixmap] = {}
        self._frame_timer = QTimer(self)
        self._frame_timer.timeout.connect(self._advance_frame)
        self._event_bridge = QtEventBridge(self)
        self._event_bridge.event_received.connect(self.handle_event)

        self._frame_view = AvatarFrameView(
            allow_wheel_zoom=True,
            allow_double_click_reset=False,
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._frame_view)

    def handle_event(self, event: RuntimeEvent) -> None:
        if event.type == "avatar_motion_requested":
            motion = str(event.payload.get("motion") or "idle")
            display_name = str(event.payload.get("display_name") or "Lumina")
            frame_paths = event.payload.get("frame_paths") or []
            if not isinstance(frame_paths, list):
                frame_paths = []
            frame_path = str(event.payload.get("frame_path") or "")
            if not frame_paths and frame_path:
                frame_paths = [frame_path]
            fps = int(event.payload.get("fps") or 8)
            frame_duration_ms = int(event.payload.get("frame_duration_ms") or 0)
            self._loop = bool(event.payload.get("loop", True))
            anchor_x, anchor_y = parse_anchor(event.payload.get("anchor"))
            self._set_frames(
                [str(path) for path in frame_paths],
                fps,
                frame_duration_ms,
                display_name,
                motion,
                anchor_x,
                anchor_y,
            )

    def post_event(self, event: RuntimeEvent) -> None:
        self._event_bridge.post(event)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._drag_pos is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        self._drag_pos = None
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        if self._on_double_click:
            self._on_double_click()
        event.accept()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QColor(0, 0, 0, 0))
        painter.setPen(Qt.NoPen)
        painter.drawRect(self.rect())
        super().paintEvent(event)

    def _set_frames(
        self,
        frame_paths: list[str],
        fps: int,
        frame_duration_ms: int,
        display_name: str,
        motion: str,
        anchor_x: float,
        anchor_y: float,
    ) -> None:
        self._frame_timer.stop()
        if frame_paths != self._frame_paths:
            self._pixmap_cache.clear()
        self._display_name = display_name
        self._motion = motion
        self._anchor_x = anchor_x
        self._anchor_y = anchor_y
        self._frame_paths = [path for path in frame_paths if path]
        self._frame_index = 0
        self._display_current_frame(display_name, motion)
        if len(self._frame_paths) > 1:
            interval_ms = frame_duration_ms if frame_duration_ms > 0 else int(1000 / max(1, fps))
            self._frame_timer.start(max(16, interval_ms))

    def _advance_frame(self) -> None:
        if not self._frame_paths:
            self._frame_timer.stop()
            return
        self._frame_index += 1
        if self._frame_index >= len(self._frame_paths):
            if not self._loop:
                self._frame_index = len(self._frame_paths) - 1
                self._frame_timer.stop()
            else:
                self._frame_index = 0
        self._display_current_frame(self._display_name, self._motion)

    def _display_current_frame(self, display_name: str, motion: str) -> None:
        frame_path = self._frame_paths[self._frame_index] if self._frame_paths else ""
        pixmap = self._load_frame(frame_path, display_name, motion)
        self._frame_view.set_frame(pixmap, self._anchor_x, self._anchor_y)

    def _load_frame(self, frame_path: str, display_name: str, motion: str) -> QPixmap:
        if frame_path:
            path = Path(frame_path)
            if path.exists():
                pixmap = self._pixmap_cache.get(str(path))
                if pixmap is None:
                    pixmap = QPixmap(str(path))
                    if not pixmap.isNull():
                        self._pixmap_cache[str(path)] = pixmap
                if not pixmap.isNull():
                    return pixmap
        return self._placeholder_pixmap(display_name, motion)

    def _placeholder_pixmap(self, display_name: str, motion: str) -> QPixmap:
        pixmap = QPixmap(340, 500)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QColor(42, 44, 52, 220))
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(20, 30, 300, 420, 28, 28)

        painter.setBrush(self._motion_color(motion))
        painter.drawEllipse(112, 72, 116, 116)
        painter.setBrush(QColor(245, 245, 245, 235))
        painter.drawEllipse(145, 115, 14, 14)
        painter.drawEllipse(183, 115, 14, 14)
        painter.drawRoundedRect(138, 155, 66, 10, 5, 5)

        painter.setPen(QColor(255, 255, 255))
        painter.setFont(QFont("Arial", 18))
        painter.drawText(50, 260, 240, 32, Qt.AlignCenter, display_name)
        painter.setFont(QFont("Arial", 13))
        painter.drawText(50, 298, 240, 28, Qt.AlignCenter, motion)
        painter.end()
        return pixmap

    def _motion_color(self, motion: str) -> QColor:
        if motion == "speaking":
            return QColor(70, 155, 205)
        if motion == "thinking":
            return QColor(145, 105, 210)
        return QColor(80, 170, 125)
