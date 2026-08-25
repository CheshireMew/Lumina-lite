from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QMouseEvent, QPainter, QPaintEvent, QPixmap
from PySide6.QtWidgets import QInputDialog, QLabel, QMenu, QVBoxLayout, QWidget

from lumina_lite.contracts.events import EventType, RuntimeEvent
from lumina_lite.desktop.avatar_frame_view import AvatarFrameView
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.i18n import translator


class AvatarWindow(QWidget):
    _PLAYBACK_SURFACE_ID = "avatar-window"

    def __init__(
        self,
        *,
        always_on_top: bool,
        on_double_click: Callable[[], None] | None = None,
        on_toggle_voice: Callable[[], None] | None = None,
        on_stop_speech: Callable[[], None] | None = None,
        on_send_message: Callable[[str], bool] | None = None,
        on_open_tasks: Callable[[], None] | None = None,
        on_answer_permission: Callable[[str], None] | None = None,
        playback: AvatarPlaybackController | None = None,
        display_name: str = "Avatar",
        language: str = "zh-CN",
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
        self._on_toggle_voice = on_toggle_voice
        self._on_stop_speech = on_stop_speech
        self._on_send_message = on_send_message
        self._on_open_tasks = on_open_tasks
        self._on_answer_permission = on_answer_permission
        self._permission_pending = False
        self._i18n = translator(language)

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
        self._speech_bubble = QLabel(self)
        self._speech_bubble.setWordWrap(True)
        self._speech_bubble.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._speech_bubble.setStyleSheet(
            "QLabel { color: #f7f3f7; background: rgba(25, 29, 42, 235); "
            "border: 1px solid rgba(232, 121, 154, 150); border-radius: 14px; "
            "padding: 10px 12px; font-family: 'Microsoft YaHei UI'; font-size: 12px; }"
        )
        self._speech_bubble.setMaximumWidth(320)
        self._speech_bubble.hide()
        self._speech_bubble_timer = QTimer(self)
        self._speech_bubble_timer.setSingleShot(True)
        self._speech_bubble_timer.timeout.connect(self._speech_bubble.hide)

    def handle_event(self, event: RuntimeEvent) -> None:
        self._playback.handle_event(event)
        if event.type is EventType.AGENT_CLI_PERMISSION_REQUIRED:
            self._permission_pending = True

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

    def set_language(self, language: str) -> None:
        self._i18n = translator(language)

    def show_speech(self, content: str, *, duration_ms: int = 9_000) -> None:
        text = " ".join(str(content or "").split()).strip()
        if not text:
            return
        if len(text) > 240:
            text = text[:237].rstrip() + "…"
        self._speech_bubble.setText(text)
        self._speech_bubble.setFixedWidth(min(320, max(180, self.width() - 32)))
        self._speech_bubble.adjustSize()
        self._position_speech_bubble()
        self._speech_bubble.raise_()
        self._speech_bubble.show()
        self._speech_bubble_timer.start(max(2_000, duration_ms))

    def resizeEvent(self, event) -> None:
        self._position_speech_bubble()
        super().resizeEvent(event)

    def _position_speech_bubble(self) -> None:
        if not hasattr(self, "_speech_bubble"):
            return
        self._speech_bubble.move(
            max(8, (self.width() - self._speech_bubble.width()) // 2),
            10,
        )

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

    def contextMenuEvent(self, event) -> None:
        menu = QMenu(self)
        open_chat = QAction(self._i18n.t("tray.open_chat"), menu)
        open_chat.triggered.connect(self._on_double_click or (lambda: None))
        menu.addAction(open_chat)
        if self._on_send_message is not None:
            reply = QAction(self._i18n.t("avatar.quick.reply"), menu)
            reply.triggered.connect(self._prompt_quick_reply)
            menu.addAction(reply)
        if self._on_open_tasks is not None:
            tasks = QAction(self._i18n.t("avatar.quick.open_tasks"), menu)
            tasks.triggered.connect(self._on_open_tasks)
            menu.addAction(tasks)
        if self._permission_pending and self._on_answer_permission is not None:
            menu.addSeparator()
            allow = QAction(self._i18n.t("avatar.quick.permission_yes"), menu)
            allow.triggered.connect(lambda: self._answer_permission("yes"))
            menu.addAction(allow)
            deny = QAction(self._i18n.t("avatar.quick.permission_no"), menu)
            deny.triggered.connect(lambda: self._answer_permission("no"))
            menu.addAction(deny)
        if self._on_toggle_voice is not None:
            voice = QAction(self._i18n.t("avatar.quick.toggle_voice"), menu)
            voice.triggered.connect(self._on_toggle_voice)
            menu.addAction(voice)
        if self._on_stop_speech is not None:
            stop = QAction(self._i18n.t("avatar.quick.stop_speech"), menu)
            stop.triggered.connect(self._on_stop_speech)
            menu.addAction(stop)
        menu.exec(event.globalPos())

    def _prompt_quick_reply(self) -> None:
        if self._on_send_message is None:
            return
        text, accepted = QInputDialog.getMultiLineText(
            self,
            self._i18n.t("avatar.quick.reply"),
            self._i18n.t("avatar.quick.reply_prompt"),
        )
        if accepted and str(text or "").strip():
            self._on_send_message(str(text).strip())

    def _answer_permission(self, value: str) -> None:
        callback = self._on_answer_permission
        if callback is None:
            return
        self._permission_pending = False
        callback(value)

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
