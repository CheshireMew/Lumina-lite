from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPaintEvent, QPixmap
from PySide6.QtWidgets import QVBoxLayout, QWidget

from lumina_lite.contracts.events import RuntimeEvent
from lumina_lite.desktop.avatar_frame_view import AvatarFrameView
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController


class AvatarWindow(QWidget):
    _PLAYBACK_SURFACE_ID = "avatar-window"

    def __init__(
        self,
        *,
        always_on_top: bool,
        on_double_click: Callable[[], None] | None = None,
        playback: AvatarPlaybackController | None = None,
        display_name: str = "Avatar",
    ) -> None:
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._playback = playback or AvatarPlaybackController(display_name=display_name)
        self.setWindowTitle(self._playback.display_name)
        self.resize(360, 520)
        self._drag_pos: QPoint | None = None
        self._on_double_click = on_double_click

        self._frame_view = AvatarFrameView(
            allow_wheel_zoom=True,
            allow_double_click_reset=False,
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._frame_view)
        self._playback.register_surface(self._PLAYBACK_SURFACE_ID)
        self._playback.bind_view(
            self._frame_view,
            self._placeholder_pixmap,
            surface_id=self._PLAYBACK_SURFACE_ID,
        )
        self._playback.metadata_changed.connect(self._handle_playback_metadata)

    def handle_event(self, event: RuntimeEvent) -> None:
        self._playback.handle_event(event)

    def post_event(self, event: RuntimeEvent) -> None:
        self._playback.post_event(event)

    def _handle_playback_metadata(self, display_name: str, motion: str) -> None:
        del motion
        self.setWindowTitle(display_name)

    def set_always_on_top(self, enabled: bool) -> None:
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        if was_visible:
            self.show()

    def showEvent(self, event) -> None:
        self._playback.set_surface_active(self._PLAYBACK_SURFACE_ID, True)
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._playback.set_surface_active(self._PLAYBACK_SURFACE_ID, False)
        super().hideEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if self._on_double_click:
            self._on_double_click()
        event.accept()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(0, 0, 0, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRect(self.rect())
        super().paintEvent(event)

    def _placeholder_pixmap(self, display_name: str, motion: str) -> QPixmap:
        pixmap = QPixmap(340, 500)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(42, 44, 52, 220))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(20, 30, 300, 420, 28, 28)

        painter.setBrush(self._motion_color(motion))
        painter.drawEllipse(112, 72, 116, 116)
        painter.setBrush(QColor(245, 245, 245, 235))
        painter.drawEllipse(145, 115, 14, 14)
        painter.drawEllipse(183, 115, 14, 14)
        painter.drawRoundedRect(138, 155, 66, 10, 5, 5)

        painter.setPen(QColor(255, 255, 255))
        painter.setFont(QFont("Arial", 18))
        painter.drawText(50, 260, 240, 32, Qt.AlignmentFlag.AlignCenter, display_name)
        painter.setFont(QFont("Arial", 13))
        painter.drawText(50, 298, 240, 28, Qt.AlignmentFlag.AlignCenter, motion)
        painter.end()
        return pixmap

    def _motion_color(self, motion: str) -> QColor:
        if motion == "speaking":
            return QColor(70, 155, 205)
        if motion == "thinking":
            return QColor(145, 105, 210)
        return QColor(80, 170, 125)
