from __future__ import annotations

from html import escape
import json
import queue
import shutil
import threading
from pathlib import Path

from PySide6.QtCore import Property, QEasingCurve, QPoint, QPropertyAnimation, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QDialog,
    QFileDialog,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from lumina_lite.companion.events import RuntimeEvent
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.desktop.event_bridge import QtEventBridge
from lumina_lite.desktop.i18n import translator
from lumina_lite.desktop.widgets.avatar_frame_view import AvatarFrameView, parse_anchor
from lumina_lite.desktop.widgets.llm_config_dialog import LlmConfigDialog
from lumina_lite.desktop.widgets.memory_dialog import MemoryDialog
from lumina_lite.desktop.widgets.settings_dialog import SettingsDialog
from lumina_lite.providers.stt.audio_capture import MicrophoneCapture


class TurnThread(QThread):
    finished_text = Signal()

    def __init__(self, *, runtime: CompanionRuntime, text: str) -> None:
        super().__init__()
        self._runtime = runtime
        self._text = text

    def run(self) -> None:
        self._runtime.submit_user_text(self._text)
        self.finished_text.emit()


class VoiceInputThread(QThread):
    transcript_ready = Signal(str)
    status_changed = Signal(str)
    error_text = Signal(str)

    def __init__(self, *, runtime: CompanionRuntime) -> None:
        super().__init__()
        self._runtime = runtime
        self._audio_queue: queue.Queue[object] = queue.Queue()
        self._capture: MicrophoneCapture | None = None
        self._input_suppressed = threading.Event()

    def run(self) -> None:
        if not self._runtime.stt_available():
            reason = self._runtime.stt_unavailable_reason() or "STT provider is unavailable."
            self.error_text.emit(reason)
            return

        try:
            self._capture = MicrophoneCapture(
                config=self._runtime.config.audio,
                on_speech_start=lambda: self.status_changed.emit("listening"),
                on_speech_end=self._audio_queue.put,
                on_status=self.status_changed.emit,
            )
            self._capture.set_suspended(self._input_suppressed.is_set())
            self._capture.start()
        except Exception as exc:
            self.error_text.emit(str(exc))
            return

        try:
            while not self.isInterruptionRequested():
                try:
                    audio_data = self._audio_queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if self.isInterruptionRequested():
                    break
                if self._input_suppressed.is_set():
                    continue
                try:
                    self.status_changed.emit(
                        "transcribing" if self._runtime.stt_model_ready() else "loading_model"
                    )
                    text = self._runtime.transcribe_user_audio(audio_data)
                except Exception as exc:
                    self.error_text.emit(str(exc))
                    self.status_changed.emit("idle")
                    continue
                if text:
                    self.transcript_ready.emit(text)
                else:
                    self.status_changed.emit("empty")
                self.status_changed.emit("idle")
        finally:
            if self._capture is not None:
                self._capture.stop()
            self.status_changed.emit("idle")

    def set_input_suppressed(self, suppressed: bool) -> None:
        if suppressed:
            self._input_suppressed.set()
            self._drain_audio_queue()
        else:
            self._input_suppressed.clear()
        if self._capture is not None:
            self._capture.set_suspended(suppressed)

    def input_suppressed(self) -> bool:
        return self._input_suppressed.is_set()

    def _drain_audio_queue(self) -> None:
        while True:
            try:
                self._audio_queue.get_nowait()
            except queue.Empty:
                return


class StageWidget(QWidget):
    def __init__(self, background_image: str = "") -> None:
        super().__init__()
        self._avatar_overlay: QWidget | None = None
        self._background_path = Path(background_image).expanduser() if background_image else None
        self._background_pixmap = QPixmap(str(self._background_path)) if self._background_path else QPixmap()
        self._background_opacity = 0.0
        self._background_animation = QPropertyAnimation(self, b"backgroundOpacity", self)
        self._background_animation.setDuration(500)
        self._background_animation.setStartValue(0.0)
        self._background_animation.setEndValue(1.0)
        self._background_animation.setEasingCurve(QEasingCurve.InOutCubic)
        if not self._background_pixmap.isNull():
            QTimer.singleShot(1000, self._fade_in_background)

    def set_background_image(self, background_image: str) -> None:
        self._background_path = Path(background_image).expanduser() if background_image else None
        self._background_pixmap = QPixmap(str(self._background_path)) if self._background_path else QPixmap()
        self._background_animation.stop()
        self._background_opacity = 0.0
        self.update()
        if not self._background_pixmap.isNull():
            self._fade_in_background()

    def _background_opacity_value(self) -> float:
        return self._background_opacity

    def _set_background_opacity(self, value: float) -> None:
        self._background_opacity = max(0.0, min(1.0, value))
        self.update()

    backgroundOpacity = Property(float, _background_opacity_value, _set_background_opacity)

    def _fade_in_background(self) -> None:
        if self._background_pixmap.isNull():
            return
        self._background_animation.stop()
        self._background_animation.setStartValue(self._background_opacity)
        self._background_animation.setEndValue(1.0)
        self._background_animation.start()

    def set_avatar_overlay(self, widget: QWidget) -> None:
        self._avatar_overlay = widget
        widget.setParent(self)
        widget.setGeometry(self.rect())
        widget.lower()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        if self._avatar_overlay is not None:
            self._avatar_overlay.setGeometry(self.rect())
        super().resizeEvent(event)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        gradient = QLinearGradient(0, 0, self.width(), self.height())
        gradient.setColorAt(0.0, QColor("#eef2ff"))
        gradient.setColorAt(0.52, QColor("#fae8ff"))
        gradient.setColorAt(1.0, QColor("#f0fdf4"))
        painter.fillRect(self.rect(), gradient)

        if not self._background_pixmap.isNull() and self._background_opacity > 0:
            scaled = self._background_pixmap.scaled(
                self.size(),
                Qt.KeepAspectRatioByExpanding,
                Qt.SmoothTransformation,
            )
            x = (self.width() - scaled.width()) // 2
            y = (self.height() - scaled.height()) // 2
            painter.save()
            painter.setOpacity(self._background_opacity)
            painter.drawPixmap(x, y, scaled)
            painter.fillRect(self.rect(), QColor(255, 255, 255, 26))
            painter.restore()
        super().paintEvent(event)


class RoundToolButton(QPushButton):
    def __init__(self, icon_name: str, tooltip: str, color: QColor, parent=None) -> None:
        super().__init__("", parent)
        self._icon_name = icon_name
        self._color = color
        self._hover_progress = 0.0
        self._hover_animation = QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_animation.setDuration(300)
        self._hover_animation.setEasingCurve(QEasingCurve.OutCubic)
        self.setToolTip(tooltip)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(52, 52)
        self.setStyleSheet("QPushButton { border: none; background: transparent; }")

    def _hover_progress_value(self) -> float:
        return self._hover_progress

    def _set_hover_progress(self, value: float) -> None:
        self._hover_progress = max(0.0, min(1.0, value))
        self.update()

    hoverProgress = Property(float, _hover_progress_value, _set_hover_progress)

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self._animate_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._animate_hover(0.0)
        super().leaveEvent(event)

    def _animate_hover(self, target: float) -> None:
        self._hover_animation.stop()
        self._hover_animation.setStartValue(self._hover_progress)
        self._hover_animation.setEndValue(target)
        self._hover_animation.start()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        inset = round(2 - (2 * self._hover_progress))
        rect = self.rect().adjusted(inset, inset, -inset, -inset)
        color = QColor(self._color)
        color.setAlpha(min(255, color.alpha() + round(35 * self._hover_progress)))
        painter.setPen(QPen(QColor(255, 255, 255, 185), 1))
        painter.setBrush(QBrush(color))
        painter.drawEllipse(rect)
        painter.setPen(QPen(QColor(255, 255, 255), 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        self._draw_icon(painter)

    def _draw_icon(self, painter: QPainter) -> None:
        if self._icon_name == "ai":
            painter.drawLine(14, 36, 21, 16)
            painter.drawLine(28, 36, 21, 16)
            painter.drawLine(17, 28, 25, 28)
            painter.drawLine(34, 17, 34, 35)
            painter.drawLine(30, 17, 38, 17)
            painter.drawLine(30, 35, 38, 35)
        elif self._icon_name == "database":
            painter.drawEllipse(15, 13, 22, 8)
            painter.drawLine(15, 17, 15, 33)
            painter.drawLine(37, 17, 37, 33)
            painter.drawArc(15, 25, 22, 8, 180 * 16, 180 * 16)
            painter.drawArc(15, 31, 22, 8, 180 * 16, 180 * 16)
        elif self._icon_name == "sliders":
            for y, knob_x in ((17, 31), (26, 21), (35, 28)):
                painter.drawLine(14, y, 38, y)
                painter.setBrush(QBrush(QColor(255, 255, 255)))
                painter.drawEllipse(knob_x - 4, y - 4, 8, 8)
                painter.setBrush(Qt.NoBrush)
        elif self._icon_name == "activity":
            path = QPainterPath(QPoint(13, 27))
            path.lineTo(20, 27)
            path.lineTo(23, 18)
            path.lineTo(29, 36)
            path.lineTo(33, 25)
            path.lineTo(39, 25)
            painter.drawPath(path)
        elif self._icon_name == "state":
            painter.drawEllipse(14, 14, 24, 24)
            painter.drawLine(20, 25, 20, 32)
            painter.drawLine(26, 20, 26, 32)
            painter.drawLine(32, 28, 32, 32)


class IconButton(QPushButton):
    def __init__(self, icon_name: str, tooltip: str, parent=None) -> None:
        super().__init__("", parent)
        self._icon_name = icon_name
        self.setToolTip(tooltip)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(34, 34)
        self.setStyleSheet("QPushButton { border: none; background: transparent; }")

    def set_icon_name(self, icon_name: str) -> None:
        self._icon_name = icon_name
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        color = QColor("#6b7280")
        if not self.isEnabled():
            color.setAlpha(65)
        else:
            color.setAlpha(210 if self.underMouse() else 150)
        painter.setPen(QPen(color, 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if self._icon_name == "mic":
            painter.drawRoundedRect(13, 7, 8, 15, 4, 4)
            painter.drawArc(8, 14, 18, 14, 200 * 16, 140 * 16)
            painter.drawLine(17, 28, 17, 32)
            painter.drawLine(12, 32, 22, 32)
        elif self._icon_name == "camera":
            painter.drawRoundedRect(8, 12, 19, 15, 3, 3)
            painter.drawRect(12, 9, 7, 3)
            painter.drawEllipse(14, 15, 7, 7)
        elif self._icon_name == "stop":
            painter.drawRoundedRect(10, 10, 14, 14, 3, 3)
        elif self._icon_name == "keyboard":
            painter.drawRoundedRect(7, 11, 21, 14, 3, 3)
            for y in (15, 20):
                for x in (11, 16, 21):
                    painter.drawPoint(x, y)
            painter.drawLine(12, 28, 22, 28)


class VoiceWaveform(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._active = False
        self._phase = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self.setFixedSize(28, 20)

    def set_active(self, active: bool) -> None:
        self._active = active
        if active and not self._timer.isActive():
            self._timer.start(120)
        elif not active:
            self._timer.stop()
            self._phase = 0
        self.update()

    def _tick(self) -> None:
        self._phase = (self._phase + 1) % 6
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        color = QColor("#6366f1" if self._active else "#9ca3af")
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        heights = (9, 15, 11)
        for index, base_height in enumerate(heights):
            height = base_height
            if self._active:
                height = [10, 16, 8, 14, 12, 18][(self._phase + index * 2) % 6]
            x = 4 + index * 8
            y = (self.height() - height) // 2
            painter.drawRoundedRect(x, y, 3, height, 2, 2)


class SendButton(QPushButton):
    def __init__(self, tooltip: str, parent=None) -> None:
        super().__init__("", parent)
        self._hover_progress = 0.0
        self._hover_animation = QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_animation.setDuration(200)
        self._hover_animation.setEasingCurve(QEasingCurve.OutCubic)
        self.setToolTip(tooltip)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(44, 44)
        self.setStyleSheet("QPushButton { border: none; background: transparent; }")

    def _hover_progress_value(self) -> float:
        return self._hover_progress

    def _set_hover_progress(self, value: float) -> None:
        self._hover_progress = max(0.0, min(1.0, value))
        self.update()

    hoverProgress = Property(float, _hover_progress_value, _set_hover_progress)

    def enterEvent(self, event) -> None:  # type: ignore[override]
        if self.isEnabled():
            self._animate_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._animate_hover(0.0)
        super().leaveEvent(event)

    def _animate_hover(self, target: float) -> None:
        self._hover_animation.stop()
        self._hover_animation.setStartValue(self._hover_progress)
        self._hover_animation.setEndValue(target)
        self._hover_animation.start()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        inset = round(2 - (2 * self._hover_progress)) if self.isEnabled() else 2
        rect = self.rect().adjusted(inset, inset, -inset, -inset)
        if self.isEnabled():
            gradient = QLinearGradient(0, 0, self.width(), self.height())
            gradient.setColorAt(0, QColor("#f472b6"))
            gradient.setColorAt(1, QColor("#db2777"))
            painter.setBrush(QBrush(gradient))
        else:
            painter.setBrush(QBrush(QColor("#e5e7eb")))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(rect)
        painter.setPen(QPen(QColor("white"), 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        path = QPainterPath(QPoint(15, 14))
        path.lineTo(31, 22)
        path.lineTo(15, 30)
        path.lineTo(19, 22)
        path.closeSubpath()
        painter.drawPath(path)


class MotionTesterPanel(QFrame):
    def __init__(self, *, on_motion, tr, parent=None) -> None:
        super().__init__(parent)
        self._on_motion = on_motion
        self._tr = tr
        self._animation: QPropertyAnimation | None = None
        self.setObjectName("motionTester")
        self.setFixedWidth(320)
        self.setStyleSheet(
            """
            QFrame#motionTester {
                background: rgba(255, 255, 255, 242);
                border-left: 1px solid rgba(0, 0, 0, 18);
            }
            QLabel#motionTitle {
                color: #333333;
                font-size: 18px;
                font-weight: 800;
            }
            QLabel#motionHelp {
                color: #666666;
                font-size: 12px;
                line-height: 1.45;
            }
            QPushButton#motionClose {
                padding: 6px 12px;
                border-radius: 6px;
                border: none;
                color: white;
                background: #ef4444;
                font-weight: 700;
            }
            QPushButton#motionItem {
                padding: 10px 12px;
                border-radius: 6px;
                border: none;
                text-align: left;
                color: white;
                background: #2196f3;
                font-size: 13px;
                font-weight: 700;
            }
            QPushButton#motionItem:hover {
                background: #1976d2;
                padding-left: 16px;
            }
            QLabel#motionNote {
                background: #fff3cd;
                border-radius: 6px;
                color: #5f4b16;
                font-size: 11px;
                padding: 10px;
            }
            """
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)
        header = QHBoxLayout()
        title = QLabel(tr("motion.title"))
        title.setObjectName("motionTitle")
        close = QPushButton("×")
        close.setObjectName("motionClose")
        close.clicked.connect(self.slide_out)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(close)
        layout.addLayout(header)

        help_text = QLabel(tr("motion.help"))
        help_text.setObjectName("motionHelp")
        help_text.setWordWrap(True)
        layout.addWidget(help_text)

        for label, motion, detail in (
            ("Idle", "idle", tr("motion.idle.detail")),
            ("Speaking", "speaking", tr("motion.speaking.detail")),
            ("Listening", "listening", tr("motion.listening.detail")),
            ("Thinking", "thinking", tr("motion.thinking.detail")),
            ("Happy", "happy", tr("motion.happy.detail")),
            ("Sad", "sad", tr("motion.sad.detail")),
            ("Sleepy", "sleepy", tr("motion.sleepy.detail")),
            ("Wave", "wave", tr("motion.wave.detail")),
        ):
            button = QPushButton(f"{label}\n{detail}")
            button.setObjectName("motionItem")
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(lambda checked=False, motion=motion: self._on_motion(motion))
            layout.addWidget(button)

        note = QLabel(tr("motion.note"))
        note.setObjectName("motionNote")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        self.hide()

    def slide_in(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.setGeometry(parent.width(), 0, self.width(), parent.height())
        self.show()
        self.raise_()
        self._animate_to(parent.width() - self.width())

    def slide_out(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            self.hide()
            return
        self._animate_to(parent.width(), hide_when_done=True)

    def sync_to_parent(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        if self.isVisible():
            self.setGeometry(parent.width() - self.width(), 0, self.width(), parent.height())
        else:
            self.setGeometry(parent.width(), 0, self.width(), parent.height())

    def _animate_to(self, x: int, *, hide_when_done: bool = False) -> None:
        self._animation = QPropertyAnimation(self, b"pos", self)
        self._animation.setDuration(300)
        self._animation.setEasingCurve(QEasingCurve.OutCubic)
        self._animation.setStartValue(self.pos())
        self._animation.setEndValue(QPoint(x, 0))
        if hide_when_done:
            self._animation.finished.connect(self.hide)
        self._animation.start()


class TurnStateDialog(QDialog):
    def __init__(
        self,
        *,
        history: list[dict[str, object]],
        tr,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr.t("main.turn_state"))
        self.resize(680, 560)
        self.setStyleSheet(
            """
            QDialog {
                background: #fbfbff;
            }
            QLabel#turnStateTitle {
                color: #111827;
                font-size: 22px;
                font-weight: 700;
            }
            QTextBrowser {
                background: rgba(255, 255, 255, 235);
                border: 1px solid rgba(148, 163, 184, 95);
                border-radius: 10px;
                color: #374151;
                font-size: 14px;
                line-height: 1.55;
                padding: 12px;
            }
            QPushButton {
                background: #4f46e5;
                color: white;
                border: none;
                border-radius: 8px;
                padding: 9px 18px;
                font-weight: 700;
            }
            QPushButton:hover {
                background: #4338ca;
            }
            """
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)

        title = QLabel(tr.t("main.turn_state.title"))
        title.setObjectName("turnStateTitle")
        layout.addWidget(title)

        browser = QTextBrowser()
        browser.setReadOnly(True)
        browser.setPlainText(_turn_state_history_detail_text(history, tr))
        layout.addWidget(browser, 1)

        close = QPushButton(tr.t("common.close"))
        close.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(close)
        layout.addLayout(row)


class ControlWindow(QMainWindow):
    def __init__(self, *, runtime: CompanionRuntime) -> None:
        super().__init__()
        self._runtime = runtime
        self._i18n = translator(runtime.config.app.language)
        self._turn_thread: TurnThread | None = None
        self._voice_thread: VoiceInputThread | None = None
        self._pending_voice_text = ""
        self._voice_status = ""
        self._voice_input_suppressed = False
        self._memory_dialog: MemoryDialog | None = None
        self._event_bridge = QtEventBridge(self)
        self._event_bridge.event_received.connect(self.handle_event)
        self._assistant_text = ""
        self._reasoning_text = ""
        self._pending_memory_status = ""
        self._pending_companion_status = ""
        self._last_assessment_payload: dict[str, object] = {}
        self._last_context_pack_payload: dict[str, object] = {}
        self._current_turn_state: dict[str, object] = {}
        self._turn_state_history: list[dict[str, object]] = []
        self._messages: list[dict[str, str]] = []
        self._frame_paths: list[str] = []
        self._frame_index = 0
        self._loop = True
        self._anchor_x = 0.5
        self._anchor_y = 1.0
        self._display_name = "Lumina"
        self._motion = "idle"
        self._turn_running = False
        self._avatar_view_state_path = self._runtime.config.app.data_dir / "avatar_view_state.json"
        self._pixmap_cache: dict[str, QPixmap] = {}
        self._frame_timer = QTimer(self)
        self._frame_timer.timeout.connect(self._advance_avatar_frame)
        self._motion_return_timer = QTimer(self)
        self._motion_return_timer.setSingleShot(True)
        self._motion_return_timer.timeout.connect(self._return_avatar_idle)
        self._voice_guard_timer = QTimer(self)
        self._voice_guard_timer.setSingleShot(True)
        self._voice_guard_timer.timeout.connect(self._release_voice_output_guard)
        self.motion_panel: MotionTesterPanel | None = None

        self.setWindowTitle(self._i18n.t("app.title"))
        self.resize(1180, 780)
        self.setMinimumSize(920, 620)
        self._build_stage()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        if self.motion_panel is not None:
            self.motion_panel.sync_to_parent()
        if hasattr(self, "modal_scrim"):
            self.modal_scrim.setGeometry(self.centralWidget().rect())
        if hasattr(self, "startup_status"):
            self._position_startup_status()
        super().resizeEvent(event)

    def handle_event(self, event: RuntimeEvent) -> None:
        if event.type == "avatar_motion_requested":
            self._handle_avatar_motion(event)
        elif event.type == "runtime_ready":
            self._refresh_capabilities()
            self._set_startup_status(self._i18n.t("common.loading"), self._i18n.t("main.core_ready"), "ready")
            QTimer.singleShot(650, self._hide_startup_status)
        elif event.type == "setup_check_completed":
            text = _setup_check_text(event.payload, self._i18n)
            if text:
                self._append_message(self._i18n.t("main.system"), text, role="system")
        elif event.type == "config_recovery_notice":
            self._append_message(
                self._i18n.t("main.system"),
                _config_recovery_notice_text(event.payload, self._i18n),
                role="system",
            )
        elif event.type == "companion_onboarding_hint":
            self._append_message(
                self._i18n.t("main.system"),
                _onboarding_hint_text(event.payload, self._i18n),
                role="onboarding",
            )
        elif event.type == "turn_started":
            self._assistant_text = ""
            self._current_turn_state = {"assessment": {}, "context_packs": []}
            self._set_status(self._i18n.t("main.thinking"), "thinking")
        elif event.type == "companion_turn_assessed":
            self._last_assessment_payload = dict(event.payload)
            self._current_turn_state["assessment"] = dict(event.payload)
        elif event.type == "context_pack_built":
            self._last_context_pack_payload = dict(event.payload)
            context_packs = self._current_turn_state.setdefault("context_packs", [])
            if isinstance(context_packs, list):
                context_packs.append(dict(event.payload))
        elif event.type == "user_message_recorded":
            self._current_turn_state["user_message"] = str(event.payload.get("content") or "")
        elif event.type == "assistant_message_started":
            self._append_message("Lumina", "", role="assistant")
        elif event.type == "assistant_message_delta":
            content = str(event.payload.get("content", ""))
            self._assistant_text = content
            self._append_message("Lumina", content, role="assistant", replace_last_lumina=True)
        elif event.type == "assistant_message_interrupted":
            self._set_status(self._i18n.t("main.interrupted"), "idle")
        elif event.type == "assistant_message_finished":
            self._pending_companion_status = _assistant_finished_status_text(event.payload, self._i18n)
            self._current_turn_state["assistant_message"] = str(event.payload.get("content") or "")
            assessment = event.payload.get("assessment")
            if isinstance(assessment, dict):
                self._current_turn_state["assessment"] = dict(assessment)
                self._last_assessment_payload = dict(assessment)
        elif event.type == "agent_decision_made":
            agent_decisions = self._current_turn_state.setdefault("agent_decisions", [])
            if isinstance(agent_decisions, list):
                agent_decisions.append(dict(event.payload))
            boundary_text = _agent_boundary_text(event.payload, self._i18n)
            if boundary_text:
                self._append_message(self._i18n.t("main.system"), boundary_text, role="agent_boundary")
        elif event.type == "agent_task_plan_created":
            plan_text = _agent_task_plan_text(event.payload, self._i18n)
            if plan_text:
                self._append_message(self._i18n.t("main.system"), plan_text, role="agent_plan")
                self._set_status(self._i18n.t("main.agent_plan.status"), "agent")
        elif event.type == "agent_step_started":
            self._set_status(_agent_step_status_text(event.payload, self._i18n), "agent")
        elif event.type == "agent_cli_permission_required":
            self._handle_agent_cli_permission(event.payload)
        elif event.type == "turn_status":
            status = str(event.payload.get("status") or "idle")
            message = str(event.payload.get("message") or "")
            if status == "idle" and message == "完成" and self._pending_memory_status:
                self._set_status(self._pending_memory_status, "memory")
                self._pending_memory_status = ""
                self._pending_companion_status = ""
            elif status == "idle" and message == "完成" and self._pending_companion_status:
                self._set_status(self._pending_companion_status, "companion")
                self._pending_companion_status = ""
            else:
                self._set_status(self._runtime_status_text(message), status)
        elif event.type == "tts_started":
            self._set_status(self._i18n.t("main.speaking"), "speaking")
            self._guard_voice_input_for_output_start()
        elif event.type == "tts_finished":
            self._guard_voice_input_for_output_tail()
            if not self._turn_running:
                self._set_status(self._i18n.t("common.ready"), "idle")
        elif event.type == "runtime_error":
            message = str(event.payload.get("message", ""))
            self._set_startup_status(self._i18n.t("main.backend_failed"), message or self._i18n.t("main.check_console"), "error")
            self._append_message(self._i18n.t("main.system"), message, role="system")
        elif event.type == "companion_memory_captured":
            self._pending_memory_status = _memory_capture_status_text(event.payload, self._i18n)
            self._refresh_memory_dialog_if_open()
        elif event.type == "memory_item_created":
            self._refresh_memory_dialog_if_open()
        elif event.type == "memory_item_pending":
            self._set_status(_memory_item_status_text(event.payload, self._i18n, "pending"), "memory")
            self._refresh_memory_dialog_if_open()
        elif event.type == "memory_item_confirmed":
            self._set_status(_memory_item_status_text(event.payload, self._i18n, "confirmed"), "memory")
            self._refresh_memory_dialog_if_open()
        elif event.type == "memory_item_updated":
            self._set_status(_memory_item_status_text(event.payload, self._i18n, "updated"), "memory")
            self._refresh_memory_dialog_if_open()
        elif event.type == "memory_item_archived":
            self._set_status(_memory_item_status_text(event.payload, self._i18n, "archived"), "memory")
            self._refresh_memory_dialog_if_open()
        elif event.type == "memory_turn_recorded":
            pass
        elif event.type == "turn_finished":
            self._record_turn_state_history()
            self._set_turn_running(False)

    def post_event(self, event: RuntimeEvent) -> None:
        self._event_bridge.post(event)

    def _handle_agent_cli_permission(self, payload: dict[str, object]) -> None:
        question_id = str(payload.get("question_id") or "")
        if not question_id:
            return
        options = _agent_cli_permission_options(payload)
        message = str(payload.get("text") or self._i18n.t("main.agent_permission.default_question"))
        engine = str(payload.get("engine") or "Agent CLI")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(self._i18n.t("main.agent_permission.title"))
        box.setText(self._i18n.t("main.agent_permission.text", engine=engine))
        box.setInformativeText(message)
        buttons: dict[QPushButton, str] = {}
        for label, value in options:
            button = box.addButton(label, QMessageBox.AcceptRole if value.lower() != "no" else QMessageBox.RejectRole)
            buttons[button] = value
        box.exec()
        clicked = box.clickedButton()
        answer = buttons.get(clicked) or "no"
        if not self._runtime.answer_agent_permission(question_id, answer):
            self._append_message(
                self._i18n.t("main.system"),
                self._i18n.t("main.agent_permission.expired"),
                role="system",
            )

    def shutdown(self) -> None:
        if self._voice_thread is not None and self._voice_thread.isRunning():
            self._voice_thread.requestInterruption()
            self._voice_thread.wait(2000)
        self._voice_thread = None
        if self._turn_thread is not None and self._turn_thread.isRunning():
            self._runtime.interrupt()
            self._turn_thread.wait(3000)
        self._turn_thread = None

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.shutdown()
        super().closeEvent(event)

    def _build_stage(self) -> None:
        root = StageWidget(self._runtime.config.desktop.background_image)
        self.stage = root
        root.setObjectName("stage")
        stage_layout = QVBoxLayout(root)
        stage_layout.setContentsMargins(28, 24, 28, 34)
        stage_layout.setSpacing(0)

        top_row = QHBoxLayout()
        top_row.addStretch(1)
        top_row.addLayout(self._toolbar(), 0)

        self.avatar_view = AvatarFrameView(
            minimum_size=(420, 520),
            allow_drag=True,
            allow_wheel_zoom=True,
        )
        self.avatar_view.view_transform_changed.connect(self._save_avatar_view_state)
        self._load_avatar_view_state()
        root.set_avatar_overlay(self.avatar_view)

        stage_layout.addLayout(top_row)
        stage_layout.addStretch(1)

        self.unified_panel = self._unified_chat_panel()
        stage_layout.addWidget(self.unified_panel, 0, Qt.AlignHCenter)

        self.setCentralWidget(root)
        self.startup_status = QFrame(root)
        self.startup_status.setObjectName("startupStatus")
        self.startup_status.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.startup_status.setFixedHeight(48)
        self.startup_status.setMinimumWidth(300)
        self.startup_status.setMaximumWidth(460)
        self.startup_status.setStyleSheet(
            """
            QFrame#startupStatus {
                background: rgba(255, 255, 255, 199);
                border: 1px solid rgba(255, 255, 255, 140);
                border-radius: 24px;
            }
            QLabel#startupTitle {
                color: #334155;
                font-size: 14px;
                font-weight: 850;
            }
            QLabel#startupDetail {
                color: #64748b;
                font-size: 13px;
            }
            """
        )
        startup_layout = QHBoxLayout(self.startup_status)
        startup_layout.setContentsMargins(14, 7, 14, 7)
        startup_layout.setSpacing(12)
        self.startup_dot = QLabel()
        self.startup_dot.setFixedSize(12, 12)
        text_stack = QVBoxLayout()
        text_stack.setSpacing(0)
        self.startup_title = QLabel()
        self.startup_title.setObjectName("startupTitle")
        self.startup_detail = QLabel()
        self.startup_detail.setObjectName("startupDetail")
        self.startup_detail.setMaximumWidth(280)
        text_stack.addWidget(self.startup_title)
        text_stack.addWidget(self.startup_detail)
        startup_layout.addWidget(self.startup_dot)
        startup_layout.addLayout(text_stack, 1)
        self._startup_opacity = QGraphicsOpacityEffect(self.startup_status)
        self._startup_opacity.setOpacity(1.0)
        self.startup_status.setGraphicsEffect(self._startup_opacity)
        self._startup_animation = QPropertyAnimation(self._startup_opacity, b"opacity", self.startup_status)
        self._startup_animation.setDuration(300)
        self._startup_animation.setEasingCurve(QEasingCurve.OutCubic)
        self._startup_animation.finished.connect(self._finish_startup_animation)
        self._set_startup_status(self._i18n.t("main.starting"), self._i18n.t("main.preparing_ui"), "starting")
        self._position_startup_status()
        self.modal_scrim = QFrame(root)
        self.modal_scrim.setObjectName("modalScrim")
        self.modal_scrim.setGeometry(root.rect())
        self.modal_scrim.setStyleSheet(
            """
            QFrame#modalScrim {
                background: rgba(20, 10, 30, 95);
            }
            """
        )
        self._modal_scrim_opacity = QGraphicsOpacityEffect(self.modal_scrim)
        self._modal_scrim_opacity.setOpacity(0.0)
        self.modal_scrim.setGraphicsEffect(self._modal_scrim_opacity)
        self._modal_scrim_animation = QPropertyAnimation(self._modal_scrim_opacity, b"opacity", self.modal_scrim)
        self._modal_scrim_animation.setDuration(300)
        self._modal_scrim_animation.setEasingCurve(QEasingCurve.OutCubic)
        self._modal_scrim_animation.finished.connect(self._finish_modal_scrim_animation)
        self.modal_scrim.hide()
        self.motion_panel = MotionTesterPanel(on_motion=self._play_motion_from_panel, tr=self._i18n.t, parent=root)
        self.motion_panel.sync_to_parent()

    def _toolbar(self) -> QVBoxLayout:
        layout = QVBoxLayout()
        layout.setSpacing(15)
        layout.setContentsMargins(0, 28, 20, 0)
        llm = RoundToolButton("ai", self._i18n.t("main.llm_config"), QColor(34, 197, 94, 118))
        memory = RoundToolButton("database", self._i18n.t("main.memory"), QColor(20, 184, 166, 128))
        state = RoundToolButton("state", self._i18n.t("main.turn_state"), QColor(99, 102, 241, 126))
        settings = RoundToolButton("sliders", self._i18n.t("main.settings"), QColor(59, 130, 246, 128))
        motion = RoundToolButton("activity", self._i18n.t("main.motion"), QColor(168, 85, 247, 126))
        self._toolbar_buttons = {
            "llm": llm,
            "memory": memory,
            "state": state,
            "settings": settings,
            "motion": motion,
        }
        llm.clicked.connect(self._show_llm_settings)
        memory.clicked.connect(self._show_memory)
        state.clicked.connect(self._show_turn_state)
        settings.clicked.connect(self._show_settings)
        motion.clicked.connect(self._toggle_motion_panel)
        for button in (llm, memory, state, settings, motion):
            layout.addWidget(button)
        layout.addStretch(1)
        return layout

    def _unified_chat_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("unifiedChatPanel")
        panel.setFixedWidth(820)
        panel.setStyleSheet(
            """
            QFrame#unifiedChatPanel {
                background: rgba(255, 255, 255, 190);
                border: 1px solid rgba(255, 255, 255, 145);
                border-radius: 24px;
            }
            """
        )
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.chat_panel = self._chat_panel()
        self.chat_panel.hide()
        self.input_bar = self._input_bar()
        layout.addWidget(self.chat_panel)
        layout.addWidget(self.input_bar)
        return panel

    def _chat_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("chatPanel")
        panel.setMaximumHeight(220)
        self._chat_opacity_effect = QGraphicsOpacityEffect(panel)
        self._chat_opacity_effect.setOpacity(0.0)
        panel.setGraphicsEffect(self._chat_opacity_effect)
        self._chat_fade_animation = QPropertyAnimation(self._chat_opacity_effect, b"opacity", panel)
        self._chat_fade_animation.setDuration(300)
        self._chat_fade_animation.setStartValue(0.0)
        self._chat_fade_animation.setEndValue(1.0)
        self._chat_fade_animation.setEasingCurve(QEasingCurve.OutCubic)
        panel.setStyleSheet(
            """
            QFrame#chatPanel {
                background: transparent;
                border: none;
                border-bottom: 1px solid rgba(0, 0, 0, 13);
            }
            QTextBrowser {
                background: transparent;
                border: none;
                color: #374151;
                font-size: 16px;
                line-height: 1.6;
                padding: 10px 22px;
            }
            """
        )
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        self.chat = QTextBrowser()
        self.chat.setReadOnly(True)
        self.chat.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        layout.addWidget(self.chat)
        return panel

    def _input_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("inputBar")
        bar.setStyleSheet(
            """
            QFrame#inputBar {
                background: transparent;
                border: none;
            }
            QLineEdit {
                background: transparent;
                border: none;
                color: #374151;
                font-size: 17px;
                padding: 0 6px;
            }
            QLineEdit:disabled { color: #9ca3af; }
            """
        )
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(18, 8, 10, 8)
        layout.setSpacing(10)

        self.status_label = QLabel(self._i18n.t("common.ready"))
        self.status_label.setObjectName("statusPill")
        self.status_label.setFixedHeight(34)
        self.status_label.setMinimumWidth(92)
        self.status_label.setAlignment(Qt.AlignCenter)

        self.input = QLineEdit()
        self.input.setPlaceholderText(self._i18n.t("main.input.placeholder"))
        self.input.returnPressed.connect(self._send_message)
        self.input.textChanged.connect(self._update_send_button_state)
        self.input_stack = QStackedWidget()
        self.input_stack.addWidget(self.input)

        self.voice_panel = QWidget()
        voice_layout = QHBoxLayout(self.voice_panel)
        voice_layout.setContentsMargins(0, 0, 0, 0)
        voice_layout.setSpacing(12)
        self.voice_dot = QLabel()
        self.voice_dot.setFixedSize(10, 10)
        self.voice_text = QLabel(self._i18n.t("common.ready"))
        self.voice_text.setStyleSheet(
            "color:#374151; font-size:15px; font-weight:500; background:transparent;"
        )
        self.voice_text.setMinimumWidth(120)
        self.voice_waveform = VoiceWaveform()
        self.voice_waveform.hide()
        voice_layout.addWidget(self.voice_dot)
        voice_layout.addWidget(self.voice_text, 0)
        voice_layout.addWidget(self.voice_waveform, 0)
        voice_layout.addStretch(1)
        self.input_stack.addWidget(self.voice_panel)
        self._set_voice_indicator(self._i18n.t("common.ready"), "idle")

        self.voice_button = IconButton("mic", self._i18n.t("main.voice.input"))
        self.voice_button.setCheckable(True)
        self.voice_button.clicked.connect(self._toggle_voice_input)

        self.attach_button = IconButton("camera", self._i18n.t("main.attach_files"))
        self.attach_button.clicked.connect(self._attach_files)

        self.stop_button = IconButton("stop", self._i18n.t("main.interrupt"))
        self.stop_button.clicked.connect(self._interrupt_turn)
        self.stop_button.setEnabled(False)
        self.stop_button.hide()

        self.send_button = SendButton(self._i18n.t("main.send"))
        self.send_button.clicked.connect(self._send_message)

        layout.addWidget(self.status_label)
        layout.addWidget(self.input_stack, 1)
        layout.addWidget(self.attach_button)
        layout.addWidget(self.voice_button)
        layout.addWidget(self.stop_button)
        layout.addWidget(self.send_button)
        self._set_status(self._i18n.t("common.ready"), "idle")
        self._update_send_button_state()
        return bar

    def _send_message(self) -> None:
        text = self.input.text().strip()
        if not text:
            return
        self.input.clear()
        self._submit_text(text)

    def _attach_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            self._i18n.t("main.attach_files"),
            str(Path.home()),
        )
        if not files:
            return
        try:
            rel_paths = _copy_files_to_uploads(
                files,
                workspace_root=self._runtime.config.agent.workspace_root,
            )
        except Exception as exc:
            QMessageBox.warning(
                self,
                self._i18n.t("main.attach_files"),
                self._i18n.t("main.attach_failed", reason=str(exc)),
            )
            return
        self.input.setText(_merge_input_with_uploads(self.input.text(), rel_paths, self._i18n))
        self.input.setFocus()
        self._update_send_button_state()

    def _submit_text(self, text: str, *, queue_if_busy: bool = False) -> None:
        if self._turn_thread is not None and self._turn_thread.isRunning():
            if queue_if_busy:
                self._pending_voice_text = text
                self._set_status(self._i18n.t("main.transcribed_waiting"), "thinking")
            else:
                self.input.setText(text)
            return
        self._set_turn_running(True)
        self._turn_thread = TurnThread(runtime=self._runtime, text=text)
        self._turn_thread.finished_text.connect(self._handle_turn_finished)
        self._turn_thread.finished_text.connect(self._turn_thread.deleteLater)
        self._turn_thread.start()

    def _handle_turn_finished(self) -> None:
        self._set_turn_running(False)
        if self._turn_thread is not None:
            self._turn_thread = None
        pending = self._pending_voice_text.strip()
        self._pending_voice_text = ""
        if pending:
            QTimer.singleShot(0, lambda text=pending: self._submit_text(text))

    def _set_turn_running(self, running: bool) -> None:
        self._turn_running = running
        self._update_send_button_state()
        self.attach_button.setEnabled(not running)
        self.stop_button.setEnabled(running)
        self.stop_button.setVisible(running)
        if running:
            self._set_status(self._i18n.t("main.generating"), "thinking")

    def _update_send_button_state(self) -> None:
        if self._turn_running:
            self.send_button.setEnabled(False)
            self.send_button.setCursor(Qt.ArrowCursor)
            return
        if hasattr(self, "input_stack") and self.input_stack.currentWidget() is getattr(self, "voice_panel", None):
            self.send_button.setEnabled(True)
            self.send_button.setCursor(Qt.PointingHandCursor)
            return
        enabled = bool(self.input.text().strip())
        self.send_button.setEnabled(enabled)
        self.send_button.setCursor(Qt.PointingHandCursor if enabled else Qt.ArrowCursor)

    def _interrupt_turn(self) -> None:
        self._runtime.interrupt()
        self._set_turn_running(False)

    def _toggle_voice_input(self) -> None:
        if self._voice_thread is not None and self._voice_thread.isRunning():
            self._stop_voice_input()
            return
        self._start_voice_input()

    def _start_voice_input(self) -> None:
        self._voice_thread = VoiceInputThread(runtime=self._runtime)
        self._voice_thread.set_input_suppressed(self._voice_input_suppressed)
        self._voice_thread.transcript_ready.connect(self._handle_voice_transcript)
        self._voice_thread.status_changed.connect(self._handle_voice_status)
        self._voice_thread.error_text.connect(self._handle_voice_error)
        self._voice_thread.finished.connect(self._clear_voice_thread)
        self._voice_thread.finished.connect(self._voice_thread.deleteLater)
        self._voice_thread.finished.connect(lambda: self.voice_button.setChecked(False))
        self._voice_thread.start()
        self.voice_button.setChecked(True)
        self.voice_button.set_icon_name("keyboard")
        self.input_stack.setCurrentWidget(self.voice_panel)
        self._update_send_button_state()
        self._voice_status = "started"
        self._set_voice_indicator(self._i18n.t("common.ready"), "idle")
        self._set_status(self._i18n.t("main.waiting_voice"), "listening")

    def _stop_voice_input(self) -> None:
        if self._voice_thread is None:
            self.voice_button.setChecked(False)
            return
        self._voice_thread.requestInterruption()
        self._voice_thread.wait(1500)
        self._voice_thread = None
        self.voice_button.setChecked(False)
        self.voice_button.set_icon_name("mic")
        self.input_stack.setCurrentWidget(self.input)
        self.voice_waveform.set_active(False)
        self._voice_input_suppressed = False
        self._voice_guard_timer.stop()
        if not self._is_turn_thread_running():
            self._set_turn_running(False)
        self.input.setFocus(Qt.OtherFocusReason)
        self._update_send_button_state()
        self._runtime.return_avatar_idle()
        self._set_status(self._i18n.t("main.voice_closed"), "idle")

    def _handle_voice_transcript(self, text: str) -> None:
        if self._voice_input_suppressed:
            return
        message = text.strip()
        if not message:
            return
        self._set_voice_indicator(message, "idle")
        if self._turn_thread is not None and self._turn_thread.isRunning():
            self._pending_voice_text = message
            self._set_status(self._i18n.t("main.transcribed_waiting"), "thinking")
            return
        QTimer.singleShot(500, lambda message=message: self._submit_text(message, queue_if_busy=True))

    def _handle_voice_status(self, status: str) -> None:
        if self._voice_input_suppressed and status in {"listening", "thinking", "transcribing", "loading_model"}:
            return
        if status == self._voice_status:
            return
        self._voice_status = status
        if status == "listening":
            self._runtime.interrupt()
            self._runtime.play_avatar_motion("listening", loop=True)
            self._set_voice_indicator(self._i18n.t("main.listening"), "listening")
            self._set_status(self._i18n.t("main.listening"), "listening")
        elif status in {"thinking", "transcribing", "loading_model"}:
            self._runtime.play_avatar_motion("thinking", loop=True)
            if status == "transcribing":
                self._set_voice_indicator(self._i18n.t("main.processing"), "thinking")
                self._set_status(self._i18n.t("main.transcribing"), "thinking")
            elif status == "loading_model":
                self._set_voice_indicator(self._i18n.t("main.loading_model"), "thinking")
                self._set_status(self._i18n.t("main.loading_model"), "thinking")
        elif status == "empty":
            self._set_voice_indicator(self._i18n.t("main.empty_voice"), "idle")
            self._set_status(self._i18n.t("main.empty_voice"), "idle")
        elif status == "idle" and not (self._turn_thread is not None and self._turn_thread.isRunning()):
            self._runtime.return_avatar_idle()
            self._set_voice_indicator(self._i18n.t("common.ready"), "idle")
            self._set_status(self._i18n.t("common.ready"), "idle")

    def _handle_voice_error(self, message: str) -> None:
        self._set_voice_indicator(message, "error")
        self._set_status(message, "error")
        self.voice_button.setChecked(False)

    def _clear_voice_thread(self) -> None:
        self._voice_thread = None
        self.voice_button.setChecked(False)
        self.voice_button.set_icon_name("mic")
        self.input_stack.setCurrentWidget(self.input)
        self.voice_waveform.set_active(False)
        if not self._is_turn_thread_running():
            self._set_turn_running(False)
        self.input.setFocus(Qt.OtherFocusReason)
        self._update_send_button_state()

    def _is_turn_thread_running(self) -> bool:
        return self._turn_thread is not None and self._turn_thread.isRunning()

    def _guard_voice_input_for_output_start(self) -> None:
        self._start_voice_output_guard(350)

    def _guard_voice_input_for_output_tail(self) -> None:
        self._start_voice_output_guard(180)

    def _start_voice_output_guard(self, duration_ms: int) -> None:
        self._voice_guard_timer.stop()
        self._voice_input_suppressed = True
        if self._voice_thread is not None and self._voice_thread.isRunning():
            self._voice_thread.set_input_suppressed(True)
        self._voice_guard_timer.start(duration_ms)

    def _release_voice_output_guard(self) -> None:
        self._voice_input_suppressed = False
        if self._voice_thread is not None and self._voice_thread.isRunning():
            self._voice_thread.set_input_suppressed(False)

    def _show_chat_panel(self) -> None:
        if not self.chat_panel.isVisible():
            self._chat_fade_animation.stop()
            self._chat_opacity_effect.setOpacity(0.0)
            self.chat_panel.show()
            self._chat_fade_animation.start()

    def _append_message(
        self,
        speaker: str,
        content: str,
        *,
        role: str = "assistant",
        replace_last_lumina: bool = False,
    ) -> None:
        if not content and not replace_last_lumina:
            return
        if role == "user":
            return
        self._show_chat_panel()
        if replace_last_lumina:
            if self._messages and self._messages[-1]["role"] == "assistant":
                self._messages[-1]["content"] = content
            else:
                self._messages.append({"speaker": speaker, "content": content, "role": role})
        else:
            self._messages.append({"speaker": speaker, "content": content, "role": role})
        self._render_messages()
        self.chat.verticalScrollBar().setValue(self.chat.verticalScrollBar().maximum())

    def _render_messages(self) -> None:
        blocks = []
        for message in self._messages[-3:]:
            role = message["role"]
            content = escape(message["content"]).replace("\n", "<br>")
            if role == "system":
                color = "#b91c1c"
            elif role == "agent_plan":
                color = "#075985"
            elif role == "agent_boundary":
                color = "#6d28d9"
            elif role == "onboarding":
                color = "#0f766e"
            else:
                color = "#374151"
            blocks.append(
                f'<div style="margin:0; color:{color}; font-size:16px; '
                f'line-height:1.65; white-space:pre-wrap;">{content}</div>'
            )
        self.chat.setHtml(
            "<html><body style='font-family:Microsoft YaHei, Segoe UI; margin:0;'>"
            + "".join(blocks)
            + "</body></html>"
        )
        self._resize_chat_panel()

    def _resize_chat_panel(self) -> None:
        document = self.chat.document()
        document.setTextWidth(max(1, self.chat.viewport().width() - 8))
        height = int(document.size().height()) + 30
        self.chat_panel.setFixedHeight(max(72, min(220, height)))

    def _set_status(self, text: str, status: str) -> None:
        label = text.strip() or self._i18n.t("common.ready")
        self.status_label.setText(label[:18])
        self.status_label.setToolTip(label)
        if status in {"idle", "thinking", "listening"}:
            self.status_label.hide()
            return
        self.status_label.show()
        palette = {
            "thinking": ("#7c3aed", "rgba(237, 233, 254, 190)", "rgba(167, 139, 250, 120)"),
            "listening": ("#dc2626", "rgba(254, 226, 226, 190)", "rgba(248, 113, 113, 120)"),
            "speaking": ("#0f766e", "rgba(204, 251, 241, 190)", "rgba(45, 212, 191, 130)"),
            "companion": ("#be185d", "rgba(252, 231, 243, 190)", "rgba(244, 114, 182, 130)"),
            "memory": ("#047857", "rgba(209, 250, 229, 190)", "rgba(52, 211, 153, 130)"),
            "agent": ("#0369a1", "rgba(224, 242, 254, 190)", "rgba(56, 189, 248, 130)"),
            "error": ("#b91c1c", "rgba(254, 226, 226, 210)", "rgba(239, 68, 68, 145)"),
            "idle": ("#4b5563", "rgba(255, 255, 255, 145)", "rgba(255, 255, 255, 170)"),
        }
        color, background, border = palette.get(status, palette["idle"])
        self.status_label.setStyleSheet(
            f"""
            QLabel#statusPill {{
                color: {color};
                background: {background};
                border: 1px solid {border};
                border-radius: 15px;
                font-size: 12px;
                font-weight: 700;
                padding: 0 10px;
            }}
            """
        )

    def _runtime_status_text(self, text: str) -> str:
        return {
            "正在思考": self._i18n.t("main.thinking"),
            "已中断": self._i18n.t("main.interrupted"),
            "完成": self._i18n.t("main.finished"),
        }.get(text, text)

    def _apply_language(self) -> None:
        self.setWindowTitle(self._i18n.t("app.title"))
        self.input.setPlaceholderText(self._i18n.t("main.input.placeholder"))
        self.voice_button.setToolTip(self._i18n.t("main.voice.input"))
        self.stop_button.setToolTip(self._i18n.t("main.interrupt"))
        self.send_button.setToolTip(self._i18n.t("main.send"))
        buttons = getattr(self, "_toolbar_buttons", {})
        if buttons:
            buttons["llm"].setToolTip(self._i18n.t("main.llm_config"))
            buttons["memory"].setToolTip(self._i18n.t("main.memory"))
            buttons["state"].setToolTip(self._i18n.t("main.turn_state"))
            buttons["settings"].setToolTip(self._i18n.t("main.settings"))
            buttons["motion"].setToolTip(self._i18n.t("main.motion"))
        if self.motion_panel is not None:
            was_visible = self.motion_panel.isVisible()
            self.motion_panel.setParent(None)
            self.motion_panel.deleteLater()
            self.motion_panel = MotionTesterPanel(
                on_motion=self._play_motion_from_panel,
                tr=self._i18n.t,
                parent=self.stage,
            )
            self.motion_panel.sync_to_parent()
            if was_visible:
                self.motion_panel.slide_in()
        if not self._is_turn_thread_running():
            self._set_voice_indicator(self._i18n.t("common.ready"), "idle")
            self._set_status(self._i18n.t("common.ready"), "idle")

    def _set_voice_indicator(self, text: str, status: str) -> None:
        palette = {
            "listening": ("#ff4757", True),
            "thinking": ("#f59e0b", False),
            "error": ("#ef4444", False),
            "idle": ("#6b7280", False),
        }
        color, wave_active = palette.get(status, palette["idle"])
        self.voice_dot.setStyleSheet(f"background:{color}; border-radius:5px;")
        self.voice_text.setText(text)
        self.voice_waveform.setVisible(status == "listening")
        self.voice_waveform.set_active(wave_active)

    def _refresh_capabilities(self) -> None:
        status = self._runtime.capability_snapshot()
        agent_status = status.get("agent")
        if not isinstance(agent_status, dict):
            return
        if str(agent_status.get("engine") or "") == "local_tools":
            return
        if bool(agent_status.get("available")):
            return
        message = _agent_capability_status_text(agent_status, self._i18n)
        if message:
            self._append_message(self._i18n.t("main.system"), message, role="system")

    def _position_startup_status(self) -> None:
        parent = self.startup_status.parentWidget()
        if parent is None:
            return
        width = min(self.startup_status.maximumWidth(), max(self.startup_status.minimumWidth(), int(parent.width() * 0.36)))
        self.startup_status.setFixedWidth(width)
        self.startup_status.move((parent.width() - width) // 2, 24)
        self.startup_status.raise_()

    def _set_startup_status(self, title: str, detail: str, status: str) -> None:
        self._startup_animation.stop()
        self.startup_title.setText(title)
        self.startup_detail.setText(detail)
        color = "#ef4444" if status == "error" else "#f59e0b"
        self.startup_dot.setStyleSheet(f"background:{color}; border-radius:6px;")
        self._startup_opacity.setOpacity(1.0)
        self.startup_status.show()
        self._position_startup_status()

    def _hide_startup_status(self) -> None:
        if not self.startup_status.isVisible():
            return
        self._startup_animation.stop()
        self._startup_animation.setStartValue(self._startup_opacity.opacity())
        self._startup_animation.setEndValue(0.0)
        self._startup_animation.start()

    def _finish_startup_animation(self) -> None:
        if self._startup_opacity.opacity() <= 0.01:
            self.startup_status.hide()

    def _show_modal_scrim(self) -> None:
        self._modal_scrim_animation.stop()
        self.modal_scrim.setGeometry(self.centralWidget().rect())
        self.modal_scrim.show()
        self.modal_scrim.raise_()
        self._modal_scrim_animation.setStartValue(self._modal_scrim_opacity.opacity())
        self._modal_scrim_animation.setEndValue(1.0)
        self._modal_scrim_animation.start()

    def _hide_modal_scrim(self) -> None:
        self._modal_scrim_animation.stop()
        self._modal_scrim_animation.setStartValue(self._modal_scrim_opacity.opacity())
        self._modal_scrim_animation.setEndValue(0.0)
        self._modal_scrim_animation.start()

    def _finish_modal_scrim_animation(self) -> None:
        if self._modal_scrim_opacity.opacity() <= 0.01:
            self.modal_scrim.hide()

    def _show_memory(self) -> None:
        dialog = MemoryDialog(runtime=self._runtime, parent=self)
        self._memory_dialog = dialog
        self._show_modal_scrim()
        try:
            dialog.exec()
        finally:
            if self._memory_dialog is dialog:
                self._memory_dialog = None
            self._hide_modal_scrim()

    def _show_turn_state(self) -> None:
        dialog = TurnStateDialog(
            history=self._turn_state_history_for_display(),
            tr=self._i18n,
            parent=self,
        )
        self._show_modal_scrim()
        try:
            dialog.exec()
        finally:
            self._hide_modal_scrim()

    def _record_turn_state_history(self) -> None:
        entry = _normalized_turn_state_entry(self._current_turn_state)
        if not entry:
            return
        self._turn_state_history.append(entry)
        self._turn_state_history = self._turn_state_history[-8:]
        self._current_turn_state = {}

    def _turn_state_history_for_display(self) -> list[dict[str, object]]:
        history = list(self._turn_state_history)
        current = _normalized_turn_state_entry(self._current_turn_state)
        if current:
            history.append(current)
        if history:
            return history[-8:]
        if self._last_assessment_payload or self._last_context_pack_payload:
            return [
                {
                    "assessment": dict(self._last_assessment_payload),
                    "context_packs": [dict(self._last_context_pack_payload)] if self._last_context_pack_payload else [],
                }
            ]
        return []

    def _refresh_memory_dialog_if_open(self) -> None:
        dialog = self._memory_dialog
        if dialog is not None and dialog.isVisible():
            dialog.refresh()

    def _show_settings(self) -> None:
        dialog = SettingsDialog(config=self._runtime.config, parent=self)
        dialog.settings_saved.connect(self._apply_settings_patch)
        self._show_modal_scrim()
        try:
            dialog.exec()
        finally:
            self._hide_modal_scrim()

    def _apply_settings_patch(self, patch: dict) -> None:
        if patch.get("config_saved"):
            self._runtime.clear_config_recovery_status()
        language = str(patch.get("language") or "")
        if language:
            self._runtime.update_app_language(language)
            self._i18n = translator(language)
            self._apply_language()
        background_image = str(patch.get("background_image") or "")
        self.stage.set_background_image(background_image)
        if (
            "agent_mode" in patch
            or "agent_engine" in patch
            or "agent_workspace_root" in patch
            or "agent_allow_shell" in patch
            or "agent_permission_mode" in patch
            or "agent_cli_command" in patch
            or "agent_cli_platform" in patch
            or "agent_cli_base_url" in patch
            or "agent_cli_api_key" in patch
            or "agent_cli_model" in patch
            or "agent_cli_heavy_model" in patch
            or "agent_cli_balanced_model" in patch
            or "agent_cli_light_model" in patch
            or "agent_cli_subagent_model" in patch
            or "agent_cli_effort_level" in patch
        ):
            self._runtime.update_agent_settings(
                mode=str(_patch_value(patch, "agent_mode", self._runtime.config.agent.mode)),
                engine=str(_patch_value(patch, "agent_engine", self._runtime.config.agent.engine)),
                workspace_root=str(
                    _patch_value(patch, "agent_workspace_root", self._runtime.config.agent.workspace_root)
                ),
                allow_shell=bool(patch.get("agent_allow_shell", self._runtime.config.agent.allow_shell)),
                permission_mode=str(
                    _patch_value(patch, "agent_permission_mode", self._runtime.config.agent.permission_mode)
                ),
                cli_command=str(_patch_value(patch, "agent_cli_command", self._runtime.config.agent.cli_command)),
                cli_platform=str(_patch_value(patch, "agent_cli_platform", self._runtime.config.agent.cli_platform)),
                cli_base_url=str(_patch_value(patch, "agent_cli_base_url", self._runtime.config.agent.cli_base_url)),
                cli_api_key=str(_patch_value(patch, "agent_cli_api_key", self._runtime.config.agent.cli_api_key)),
                cli_model=str(_patch_value(patch, "agent_cli_model", self._runtime.config.agent.cli_model)),
                cli_heavy_model=str(
                    _patch_value(patch, "agent_cli_heavy_model", self._runtime.config.agent.cli_heavy_model)
                ),
                cli_balanced_model=str(
                    _patch_value(patch, "agent_cli_balanced_model", self._runtime.config.agent.cli_balanced_model)
                ),
                cli_light_model=str(
                    _patch_value(patch, "agent_cli_light_model", self._runtime.config.agent.cli_light_model)
                ),
                cli_subagent_model=str(
                    _patch_value(patch, "agent_cli_subagent_model", self._runtime.config.agent.cli_subagent_model)
                ),
                cli_effort_level=str(
                    _patch_value(patch, "agent_cli_effort_level", self._runtime.config.agent.cli_effort_level)
                ),
            )
            self._refresh_capabilities()

    def _show_llm_settings(self) -> None:
        dialog = LlmConfigDialog(
            config=self._runtime.config,
            on_reset_context=self._runtime.reset_session_context,
            parent=self,
        )
        self._show_modal_scrim()
        try:
            dialog.exec()
        finally:
            self._hide_modal_scrim()

    def _toggle_motion_panel(self) -> None:
        if self.motion_panel is None:
            return
        if self.motion_panel.isVisible():
            self.motion_panel.slide_out()
        else:
            self.motion_panel.slide_in()

    def _play_motion_from_panel(self, motion: str) -> None:
        self._play_avatar_motion(
            motion,
            loop=True if motion == "idle" else False,
            auto_return=motion != "idle",
        )

    def _play_avatar_motion(
        self,
        motion: str,
        *,
        loop: bool | None = None,
        auto_return: bool = False,
    ) -> None:
        if self._turn_thread is not None and self._turn_thread.isRunning():
            return
        self._motion_return_timer.stop()
        if motion == "idle":
            self._runtime.return_avatar_idle()
            return
        duration_ms = self._runtime.play_avatar_motion(motion, loop=loop)
        if auto_return:
            self._motion_return_timer.start(max(500, duration_ms))

    def _return_avatar_idle(self) -> None:
        if self._turn_thread is not None and self._turn_thread.isRunning():
            return
        self._runtime.return_avatar_idle()

    def _avatar_view_state_key(self) -> str:
        return self._runtime.config.companion.character_id or "default"

    def _load_avatar_view_state(self) -> None:
        try:
            raw = json.loads(self._avatar_view_state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        state = raw.get(self._avatar_view_state_key())
        if not isinstance(state, dict):
            return
        try:
            self.avatar_view.set_view_transform(
                offset_x=float(state.get("offset_x", 0.0)),
                offset_y=float(state.get("offset_y", 0.0)),
                scale=float(state.get("scale", 1.0)),
            )
        except (TypeError, ValueError):
            return

    def _save_avatar_view_state(self) -> None:
        try:
            self._avatar_view_state_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                raw = json.loads(self._avatar_view_state_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raw = {}
            if not isinstance(raw, dict):
                raw = {}
            raw[self._avatar_view_state_key()] = self.avatar_view.view_transform()
            self._avatar_view_state_path.write_text(
                json.dumps(raw, ensure_ascii=False, indent=2),
                encoding="utf-8",
                newline="\n",
            )
        except OSError:
            return

    def _handle_avatar_motion(self, event: RuntimeEvent) -> None:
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
        self._set_avatar_frames(
            [str(path) for path in frame_paths],
            fps,
            frame_duration_ms,
            display_name,
            motion,
            anchor_x,
            anchor_y,
        )

    def _set_avatar_frames(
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
        self._display_current_avatar_frame()
        if len(self._frame_paths) > 1:
            interval_ms = frame_duration_ms if frame_duration_ms > 0 else int(1000 / max(1, fps))
            self._frame_timer.start(max(16, interval_ms))

    def _advance_avatar_frame(self) -> None:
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
        self._display_current_avatar_frame()

    def _display_current_avatar_frame(self) -> None:
        frame_path = self._frame_paths[self._frame_index] if self._frame_paths else ""
        pixmap = self._load_avatar_frame(frame_path)
        self.avatar_view.set_frame(pixmap, self._anchor_x, self._anchor_y)

    def _load_avatar_frame(self, frame_path: str) -> QPixmap:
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
        return self._placeholder_avatar_pixmap()

    def _placeholder_avatar_pixmap(self) -> QPixmap:
        pixmap = QPixmap(420, 560)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QColor(255, 255, 255, 64))
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(56, 60, 308, 420, 28, 28)
        painter.setPen(QColor("#9ca3af"))
        painter.setFont(QFont("Arial", 18))
        painter.drawText(72, 235, 276, 34, Qt.AlignCenter, self._display_name)
        painter.setFont(QFont("Arial", 13))
        painter.drawText(72, 274, 276, 28, Qt.AlignCenter, self._motion)
        painter.end()
        return pixmap


def _memory_capture_status_text(payload: dict[str, object], tr) -> str:
    categories = payload.get("categories")
    if not isinstance(categories, list) or not categories:
        updates = payload.get("memory_updates")
        if isinstance(updates, list):
            categories = [
                item.get("category")
                for item in updates
                if isinstance(item, dict) and item.get("category")
            ]
    labels: list[str] = []
    seen: set[str] = set()
    for category in categories if isinstance(categories, list) else []:
        key = str(category or "").strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        labels.append(tr.t(f"main.memory.{key}"))
    if not labels:
        labels.append(str(len(payload.get("memory_ids") or []) or 1))
    updates = payload.get("memory_updates")
    has_pending = isinstance(updates, list) and any(
        isinstance(item, dict) and item.get("status") == "pending"
        for item in updates
    )
    key = "main.memory_pending" if has_pending else "main.memory_captured"
    return tr.t(key, items="、".join(labels))


def _turn_state_detail_text(
    assessment: dict[str, object],
    context_pack: dict[str, object],
    tr,
    agent_decisions: list[dict[str, object]] | None = None,
) -> str:
    if not assessment and not context_pack and not agent_decisions:
        return tr.t("main.turn_state.empty")

    lines: list[str] = []
    if assessment:
        lines.append(tr.t("main.turn_state.assessment"))
        for key, label_key in (
            ("intent", "main.turn_state.intent"),
            ("emotion", "main.turn_state.emotion"),
            ("intimacy", "main.turn_state.intimacy"),
            ("response_style", "main.turn_state.response_style"),
            ("relationship_role", "main.turn_state.relationship_role"),
            ("relationship_stage", "main.turn_state.relationship_stage"),
        ):
            value = str(assessment.get(key) or "").strip()
            if value:
                lines.append(f"{tr.t(label_key)}: {value}")
        strategy = assessment.get("response_strategy")
        if isinstance(strategy, dict):
            priority_label = _response_strategy_status_label(strategy, tr)
            if priority_label:
                lines.append(f"{tr.t('main.turn_state.strategy')}: {priority_label}")
            for key, label_key in (
                ("opening", "main.turn_state.opening"),
                ("depth", "main.turn_state.depth"),
                ("avoid", "main.turn_state.avoid"),
            ):
                value = str(strategy.get(key) or "").strip()
                if value:
                    lines.append(f"{tr.t(label_key)}: {value}")
        signals = assessment.get("signals")
        if isinstance(signals, dict):
            signal_parts = [
                f"{key}={value}"
                for key, value in signals.items()
                if value not in ("", None, False)
            ]
            if signal_parts:
                lines.append(f"{tr.t('main.turn_state.signals')}: {', '.join(signal_parts)}")

    if context_pack:
        if lines:
            lines.append("")
        _append_context_pack_detail_lines(lines, context_pack, tr)

    if agent_decisions:
        if lines:
            lines.append("")
        _append_agent_decision_lines(lines, agent_decisions, tr)

    return "\n".join(lines).strip()


def _append_context_pack_detail_lines(
    lines: list[str],
    context_pack: dict[str, object],
    tr,
    *,
    title: str = "",
) -> None:
    lines.append(title or tr.t("main.turn_state.context"))
    for key, label_key in (
        ("phase", "main.turn_state.phase"),
        ("intent", "main.turn_state.intent"),
        ("emotion", "main.turn_state.emotion"),
        ("response_style", "main.turn_state.response_style"),
    ):
        value = str(context_pack.get(key) or "").strip()
        if value:
            lines.append(f"{tr.t(label_key)}: {value}")
    user_message_chars = context_pack.get("user_message_chars")
    if isinstance(user_message_chars, int):
        lines.append(tr.t("main.turn_state.user_message_chars", count=user_message_chars))
    section_lengths = context_pack.get("section_lengths")
    section_present = context_pack.get("section_present")
    if isinstance(section_lengths, dict):
        lines.append(tr.t("main.turn_state.sections"))
        for key in sorted(section_lengths):
            try:
                length = int(section_lengths[key])
            except (TypeError, ValueError):
                continue
            present = (
                bool(section_present.get(key))
                if isinstance(section_present, dict)
                else length > 0
            )
            state = tr.t("main.turn_state.present") if present else tr.t("main.turn_state.absent")
            lines.append(
                tr.t(
                    "main.turn_state.section_line",
                    name=key,
                    state=state,
                    count=length,
                )
            )
    previews = context_pack.get("previews")
    if isinstance(previews, dict) and previews:
        lines.append(tr.t("main.turn_state.previews"))
        for key in sorted(previews):
            preview = str(previews.get(key) or "").strip()
            if preview:
                lines.append(f"- {key}: {preview}")


def _append_agent_decision_lines(
    lines: list[str],
    agent_decisions: list[dict[str, object]],
    tr,
) -> None:
    lines.append(tr.t("main.turn_state.agent_decisions"))
    for index, decision in enumerate(agent_decisions, start=1):
        if not isinstance(decision, dict):
            continue
        lines.append(tr.t("main.turn_state.agent_decision_item", index=index))
        for key, label_key in (
            ("source", "main.turn_state.agent_source"),
            ("mode", "main.turn_state.agent_mode"),
            ("goal", "main.turn_state.agent_goal"),
            ("reason", "main.turn_state.agent_reason"),
            ("failure_type", "main.turn_state.agent_failure"),
            ("raw_preview", "main.turn_state.agent_raw_preview"),
            ("reply_preview", "main.turn_state.agent_reply_preview"),
        ):
            value = str(decision.get(key) or "").strip()
            if value:
                lines.append(f"{tr.t(label_key)}: {value}")
        tools = decision.get("tools")
        if isinstance(tools, list) and tools:
            tool_text = ", ".join(str(tool) for tool in tools if str(tool).strip())
            if tool_text:
                lines.append(f"{tr.t('main.turn_state.agent_tools')}: {tool_text}")
        action_count = decision.get("action_count")
        if isinstance(action_count, int):
            lines.append(tr.t("main.turn_state.agent_action_count", count=action_count))


def _turn_state_history_detail_text(
    history: list[dict[str, object]],
    tr,
    *,
    limit: int = 8,
) -> str:
    indexed_entries = [
        (index, _normalized_turn_state_entry(entry))
        for index, entry in enumerate(history, start=1)
    ]
    indexed_entries = [(index, entry) for index, entry in indexed_entries if entry][-limit:]
    if not indexed_entries:
        return tr.t("main.turn_state.empty")

    blocks: list[str] = []
    for turn_number, entry in reversed(indexed_entries):
        header = tr.t("main.turn_state.history_item", index=turn_number)
        user_message = _turn_state_preview(str(entry.get("user_message") or ""))
        assistant_message = _turn_state_preview(str(entry.get("assistant_message") or ""))
        context_packs = entry.get("context_packs")
        normalized_context_packs = [
            item for item in context_packs if isinstance(item, dict)
        ] if isinstance(context_packs, list) else []
        context_pack = normalized_context_packs[-1] if normalized_context_packs else {}
        agent_decisions = entry.get("agent_decisions")
        assessment = entry.get("assessment")
        lines = [header]
        if user_message:
            lines.append(f"{tr.t('main.turn_state.user_message')}: {user_message}")
        if assistant_message:
            lines.append(f"{tr.t('main.turn_state.assistant_message')}: {assistant_message}")
        if len(normalized_context_packs) > 1:
            detail = _turn_state_detail_with_context_history_text(
                assessment if isinstance(assessment, dict) else {},
                normalized_context_packs,
                agent_decisions if isinstance(agent_decisions, list) else [],
                tr,
            )
        else:
            detail = _turn_state_detail_text(
                assessment if isinstance(assessment, dict) else {},
                context_pack if isinstance(context_pack, dict) else {},
                tr,
                agent_decisions if isinstance(agent_decisions, list) else [],
            )
        if detail and detail != tr.t("main.turn_state.empty"):
            lines.append(detail)
        blocks.append("\n".join(lines).strip())
    return "\n\n---\n\n".join(block for block in blocks if block).strip()


def _turn_state_detail_with_context_history_text(
    assessment: dict[str, object],
    context_packs: list[dict[str, object]],
    agent_decisions: list[dict[str, object]],
    tr,
) -> str:
    lines: list[str] = []
    assessment_text = _turn_state_detail_text(assessment, {}, tr, [])
    if assessment_text and assessment_text != tr.t("main.turn_state.empty"):
        lines.extend(assessment_text.splitlines())
    for index, context_pack in enumerate(context_packs, start=1):
        if lines:
            lines.append("")
        _append_context_pack_detail_lines(
            lines,
            context_pack,
            tr,
            title=tr.t("main.turn_state.context_item", index=index),
        )
    if agent_decisions:
        if lines:
            lines.append("")
        _append_agent_decision_lines(lines, agent_decisions, tr)
    return "\n".join(lines).strip()


def _normalized_turn_state_entry(entry: dict[str, object]) -> dict[str, object]:
    if not isinstance(entry, dict):
        return {}
    assessment = entry.get("assessment")
    context_packs = entry.get("context_packs")
    if not isinstance(context_packs, list):
        context_pack = entry.get("context_pack")
        context_packs = [context_pack] if isinstance(context_pack, dict) else []
    normalized_contexts = [
        dict(item)
        for item in context_packs
        if isinstance(item, dict)
    ]
    normalized: dict[str, object] = {
        "assessment": dict(assessment) if isinstance(assessment, dict) else {},
        "context_packs": normalized_contexts,
    }
    agent_decisions = entry.get("agent_decisions")
    normalized_agent_decisions = (
        [dict(item) for item in agent_decisions if isinstance(item, dict)]
        if isinstance(agent_decisions, list)
        else []
    )
    if normalized_agent_decisions:
        normalized["agent_decisions"] = normalized_agent_decisions
    user_message = str(entry.get("user_message") or "").strip()
    assistant_message = str(entry.get("assistant_message") or "").strip()
    if user_message:
        normalized["user_message"] = user_message
    if assistant_message:
        normalized["assistant_message"] = assistant_message
    if (
        not normalized["assessment"]
        and not normalized_contexts
        and not normalized_agent_decisions
        and not user_message
        and not assistant_message
    ):
        return {}
    return normalized


def _turn_state_preview(text: str, limit: int = 90) -> str:
    value = " ".join(text.split())
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def _memory_item_status_text(payload: dict[str, object], tr, action: str) -> str:
    memory_id = str(payload.get("memory_id") or "").strip()
    suffix = memory_id[-8:] if len(memory_id) > 8 else memory_id
    item = suffix or "1"
    keys = {
        "updated": "main.memory_updated",
        "archived": "main.memory_archived",
        "pending": "main.memory_pending_item",
        "confirmed": "main.memory_confirmed",
    }
    key = keys.get(action, "main.memory_updated")
    return tr.t(key, item=item)


def _onboarding_hint_text(payload: dict[str, object], tr) -> str:
    memory_store = str(payload.get("memory_store") or "").strip().lower()
    memory_line = (
        tr.t("main.onboarding.memory.markdown")
        if memory_store == "markdown"
        else tr.t("main.onboarding.memory")
    )
    return "\n".join(
        [
            tr.t("main.onboarding.title"),
            memory_line,
            tr.t("main.onboarding.agent"),
        ]
    )


def _config_recovery_notice_text(payload: dict[str, object], tr) -> str:
    reason = str(payload.get("reason") or "").strip()
    source_path = str(payload.get("source_path") or "").strip()
    invalid_sections = payload.get("invalid_sections")
    section_text = ""
    if isinstance(invalid_sections, list):
        names = [str(item).strip() for item in invalid_sections if str(item).strip()]
        if names:
            section_text = tr.t("main.config_recovery.sections", sections=", ".join(names))
    reason_text = tr.t(
        {
            "damaged_toml": "main.config_recovery.reason.damaged_toml",
            "read_error": "main.config_recovery.reason.read_error",
            "invalid_root": "main.config_recovery.reason.invalid_root",
            "invalid_section": "main.config_recovery.reason.invalid_section",
        }.get(reason, "main.config_recovery.reason.unknown")
    )
    lines = [
        tr.t("main.config_recovery.title"),
        tr.t("main.config_recovery.detail", reason=reason_text),
    ]
    if source_path:
        lines.append(tr.t("main.config_recovery.path", path=source_path))
    if section_text:
        lines.append(section_text)
    return "\n".join(lines)


def _agent_boundary_text(payload: dict[str, object], tr) -> str:
    if str(payload.get("source") or "") != "agent_boundary":
        return ""
    reason = str(payload.get("reason") or "")
    intent = str(payload.get("intent") or "chat")
    reason_key = {
        "ordinary_chat_skipped_agent_planner": "main.agent_boundary.reason.ordinary_chat",
    }.get(reason, "main.agent_boundary.reason.unknown")
    return "\n".join(
        [
            tr.t("main.agent_boundary.title"),
            tr.t(reason_key, intent=intent),
        ]
    )


def _setup_check_text(payload: dict[str, object], tr) -> str:
    missing: list[str] = []
    tools = payload.get("tools")
    if isinstance(tools, dict):
        for name, status in tools.items():
            if isinstance(status, dict) and not status.get("available"):
                missing.append(str(name))
    task_api = payload.get("task_api")
    task_missing = isinstance(task_api, dict) and not bool(task_api.get("configured"))
    workspace_missing = not bool(payload.get("workspace_exists", True))
    if not missing and not task_missing and not workspace_missing:
        return ""
    lines = [tr.t("main.setup_check.title")]
    if missing:
        lines.append(tr.t("main.setup_check.missing_tools", tools=", ".join(missing)))
    if task_missing:
        lines.append(tr.t("main.setup_check.task_api_missing"))
    if workspace_missing:
        lines.append(tr.t("main.setup_check.workspace_missing"))
    lines.append(tr.t("main.setup_check.next_step"))
    return "\n".join(lines)


def _copy_files_to_uploads(files: list[str], *, workspace_root: Path | str) -> list[str]:
    root = Path(workspace_root).expanduser()
    upload_dir = root / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    rel_paths: list[str] = []
    for value in files:
        source = Path(value).expanduser()
        if not source.is_file():
            raise FileNotFoundError(str(source))
        target = _unique_upload_target(upload_dir, source.name)
        shutil.copy2(source, target)
        rel_paths.append(target.relative_to(root).as_posix())
    return rel_paths


def _unique_upload_target(upload_dir: Path, filename: str) -> Path:
    safe_name = Path(filename).name or "upload"
    target = upload_dir / safe_name
    if not target.exists():
        return target
    stem = target.stem or "upload"
    suffix = target.suffix
    for index in range(2, 1000):
        candidate = upload_dir / f"{stem}-{index}{suffix}"
        if not candidate.exists():
            return candidate
    raise FileExistsError(f"Too many uploaded files named {safe_name}")


def _merge_input_with_uploads(current_text: str, rel_paths: list[str], tr) -> str:
    upload_text = _upload_prompt_text(rel_paths, tr)
    current = current_text.strip()
    if not current:
        return upload_text
    return f"{current} {upload_text}"


def _upload_prompt_text(rel_paths: list[str], tr) -> str:
    return tr.t("main.attach_prompt", files=", ".join(rel_paths))


def _agent_task_plan_text(payload: dict[str, object], tr) -> str:
    goal = str(payload.get("goal") or "").strip()
    lines = [tr.t("main.agent_plan.title", goal=goal or "Agent task")]
    steps = payload.get("steps")
    if not isinstance(steps, list) or not steps:
        lines.append(tr.t("main.agent_plan.empty"))
        return "\n".join(lines)
    for fallback_index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            continue
        try:
            index = int(step.get("index") or fallback_index)
        except (TypeError, ValueError):
            index = fallback_index
        summary = str(step.get("summary") or step.get("tool") or "").strip()
        if not summary:
            continue
        risk = str(step.get("risk") or "").strip()
        suffix = f" · {risk}" if risk and risk != "low" else ""
        lines.append(tr.t("main.agent_plan.step", index=index, summary=f"{summary}{suffix}"))
    if len(lines) == 1:
        lines.append(tr.t("main.agent_plan.empty"))
    return "\n".join(lines)


def _agent_step_status_text(payload: dict[str, object], tr) -> str:
    summary = str(payload.get("summary") or payload.get("tool") or "").strip()
    return tr.t("main.agent_step.running", summary=summary or "Agent")


def _agent_cli_permission_options(payload: dict[str, object]) -> list[tuple[str, str]]:
    labels = payload.get("options")
    raw_options = payload.get("options_raw")
    options: list[tuple[str, str]] = []
    if isinstance(labels, list):
        for index, label_item in enumerate(labels):
            label = str(label_item or "").strip()
            value = label
            if isinstance(raw_options, list) and index < len(raw_options):
                raw = raw_options[index]
                if isinstance(raw, dict):
                    value = str(raw.get("value") or raw.get("label") or label).strip()
                    label = str(raw.get("label") or label or value).strip()
                elif isinstance(raw, str):
                    value = raw.strip()
            if label and value:
                options.append((label, value))
    if options:
        return options
    return [("yes", "yes"), ("no", "no")]


def _patch_value(patch: dict, key: str, current):
    if key in patch:
        return patch[key]
    return current


def _agent_capability_status_text(payload: dict[str, object], tr) -> str:
    engine = str(payload.get("engine") or "Agent CLI")
    command = str(payload.get("command") or "").strip()
    reason = str(payload.get("reason") or "unknown")
    reason_key = {
        "not_found": "main.agent_capability.reason.not_found",
        "invalid_command": "main.agent_capability.reason.invalid_command",
        "permission_denied": "main.agent_capability.reason.permission_denied",
        "timeout": "main.agent_capability.reason.timeout",
        "config_missing": "main.agent_capability.reason.config_missing",
        "dependency_missing": "main.agent_capability.reason.dependency_missing",
        "execution_error": "main.agent_capability.reason.execution_error",
        "command_failed": "main.agent_capability.reason.command_failed",
    }.get(reason, "main.agent_capability.reason.unknown")
    lines = [
        tr.t("main.agent_capability.title", engine=engine),
        tr.t(reason_key),
    ]
    if command:
        lines.append(tr.t("main.agent_capability.command", command=command))
    return "\n".join(lines)


def _assistant_finished_status_text(payload: dict[str, object], tr) -> str:
    assessment = payload.get("assessment")
    if not isinstance(assessment, dict):
        return ""
    intent = str(assessment.get("intent") or "").strip()
    relationship_role = str(assessment.get("relationship_role") or "").strip()
    strategy = assessment.get("response_strategy")
    mode_key = {
        "emotional_support": "main.companion_mode.support",
        "planning": "main.companion_mode.planning",
        "agent_request": "main.companion_mode.agent",
    }.get(intent, "main.companion_mode.chat")
    mode = tr.t(mode_key)
    strategy_label = _response_strategy_status_label(strategy, tr)
    if strategy_label:
        mode = tr.t("main.companion_state.with_strategy", mode=mode, strategy=strategy_label)
    if relationship_role == "long_term_companion":
        return tr.t("main.companion_state.long_term", mode=mode)
    return tr.t("main.companion_state.basic", mode=mode)


def _response_strategy_status_label(value: object, tr) -> str:
    if not isinstance(value, dict):
        return ""
    priority = str(value.get("priority") or "").strip()
    if not priority:
        return ""
    key = {
        "comfort_first": "main.response_strategy.comfort_first",
        "direct_but_warm": "main.response_strategy.direct_but_warm",
        "shared_progress": "main.response_strategy.shared_progress",
        "authorized_task_with_state": "main.response_strategy.authorized_task_with_state",
        "authorized_task": "main.response_strategy.authorized_task",
        "share_positive_state": "main.response_strategy.share_positive_state",
        "present_chat": "main.response_strategy.present_chat",
    }.get(priority, "")
    if not key:
        return priority
    return tr.t(key)
