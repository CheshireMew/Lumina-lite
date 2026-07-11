from __future__ import annotations

import queue
import threading
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QEvent,
    QPoint,
    QPropertyAnimation,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QEnterEvent,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.desktop import attachments
from lumina_lite.desktop.i18n import Translator
from lumina_lite.desktop.presentation import turn_state_history_detail_text
from lumina_lite.providers.stt.audio_capture import MicrophoneCapture


class TurnThread(QThread):
    finished_text = Signal()

    def __init__(self, *, runtime: CompanionRuntime, text: str) -> None:
        super().__init__()
        self._runtime = runtime
        self._text = text
        self._cancellation_token = runtime.turn_cancellation_token()

    def run(self) -> None:
        try:
            self._runtime.submit_user_text(
                self._text,
                cancellation_token=self._cancellation_token,
            )
        finally:
            self.finished_text.emit()


class AgentCapabilityThread(QThread):
    snapshot_ready = Signal(int, str, object)

    def __init__(
        self,
        *,
        runtime: CompanionRuntime,
        generation: int,
        engine: str,
    ) -> None:
        super().__init__()
        self._runtime = runtime
        self._generation = generation
        self._engine = engine

    def run(self) -> None:
        try:
            snapshot = self._runtime.capability_snapshot()
        except Exception:
            snapshot = {}
        self.snapshot_ready.emit(self._generation, self._engine, snapshot)


class AttachmentStagingThread(QThread):
    def __init__(
        self,
        *,
        files: list[str],
        workspace_root: Path,
        generation: int,
    ) -> None:
        super().__init__()
        self.files = list(files)
        self.workspace_root = workspace_root
        self.generation = generation
        self.rel_paths: list[str] = []
        self.error = ""
        self.cancelled = False
        self._stop_requested = threading.Event()

    def requestInterruption(self) -> None:
        self._stop_requested.set()
        super().requestInterruption()

    def stop_requested(self) -> bool:
        return self._stop_requested.is_set() or super().isInterruptionRequested()

    def run(self) -> None:
        try:
            self.rel_paths = attachments.copy_files_to_uploads(
                self.files,
                workspace_root=self.workspace_root,
                should_stop=self.stop_requested,
            )
        except attachments.AttachmentStagingCancelled:
            self.cancelled = True
        except Exception as exc:
            self.error = str(exc)


class VoiceInputThread(QThread):
    transcript_ready = Signal(str)
    status_changed = Signal(str)
    error_text = Signal(str)

    def __init__(self, *, runtime: CompanionRuntime) -> None:
        super().__init__()
        self._runtime = runtime
        self._cancellation_token = runtime.stt_cancellation_token()
        self._audio_queue: queue.Queue[object] = queue.Queue()
        self._capture: MicrophoneCapture | None = None
        self._input_suppressed = threading.Event()
        self._stop_requested = threading.Event()

    def requestInterruption(self) -> None:
        self._stop_requested.set()
        super().requestInterruption()

    def stop_requested(self) -> bool:
        return self._stop_requested.is_set() or super().isInterruptionRequested()

    def run(self) -> None:
        if self.stop_requested():
            return
        if not self._runtime.stt_available():
            reason = self._runtime.stt_unavailable_reason() or "STT provider is unavailable."
            self.error_text.emit(reason)
            return
        if self.stop_requested():
            return

        session_started = False
        try:
            try:
                self._runtime.start_stt_session(self._cancellation_token)
            except InterruptedError:
                return
            except Exception as exc:
                self.error_text.emit(str(exc))
                return
            session_started = True
            if self.stop_requested():
                return
            try:
                self._capture = MicrophoneCapture(
                    config=self._runtime.config.audio,
                    on_speech_start=lambda: self.status_changed.emit("listening"),
                    on_speech_end=self._audio_queue.put,
                    on_status=self.status_changed.emit,
                )
                if self.stop_requested():
                    return
                self._capture.set_suspended(self._input_suppressed.is_set())
                if self.stop_requested():
                    return
                self._capture.start()
            except Exception as exc:
                self.error_text.emit(str(exc))
                return

            try:
                while not self.stop_requested():
                    try:
                        audio_data = self._audio_queue.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    if self.stop_requested():
                        break
                    if self._input_suppressed.is_set():
                        continue
                    try:
                        self.status_changed.emit("transcribing" if self._runtime.stt_model_ready() else "loading_model")
                        text = self._runtime.transcribe_user_audio(audio_data)
                    except Exception as exc:
                        if self.stop_requested():
                            break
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
        finally:
            if session_started:
                self._runtime.finish_stt_session()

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
        self._background_animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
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

    def resizeEvent(self, event: QResizeEvent) -> None:
        if self._avatar_overlay is not None:
            self._avatar_overlay.setGeometry(self.rect())
        super().resizeEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        gradient = QLinearGradient(0, 0, self.width(), self.height())
        gradient.setColorAt(0.0, QColor("#eef2ff"))
        gradient.setColorAt(0.52, QColor("#fae8ff"))
        gradient.setColorAt(1.0, QColor("#f0fdf4"))
        painter.fillRect(self.rect(), gradient)

        if not self._background_pixmap.isNull() and self._background_opacity > 0:
            scaled = self._background_pixmap.scaled(
                self.size(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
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
    def __init__(
        self,
        icon_name: str,
        tooltip: str,
        color: QColor,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("", parent)
        self._icon_name = icon_name
        self._color = color
        self._hover_progress = 0.0
        self._hover_animation = QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_animation.setDuration(300)
        self._hover_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(52, 52)
        self.setStyleSheet("QPushButton { border: none; background: transparent; }")

    def _hover_progress_value(self) -> float:
        return self._hover_progress

    def _set_hover_progress(self, value: float) -> None:
        self._hover_progress = max(0.0, min(1.0, value))
        self.update()

    hoverProgress = Property(float, _hover_progress_value, _set_hover_progress)

    def enterEvent(self, event: QEnterEvent) -> None:
        self._animate_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._animate_hover(0.0)
        super().leaveEvent(event)

    def _animate_hover(self, target: float) -> None:
        self._hover_animation.stop()
        self._hover_animation.setStartValue(self._hover_progress)
        self._hover_animation.setEndValue(target)
        self._hover_animation.start()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        inset = round(2 - (2 * self._hover_progress))
        rect = self.rect().adjusted(inset, inset, -inset, -inset)
        color = QColor(self._color)
        color.setAlpha(min(255, color.alpha() + round(35 * self._hover_progress)))
        painter.setPen(QPen(QColor(255, 255, 255, 185), 1))
        painter.setBrush(QBrush(color))
        painter.drawEllipse(rect)
        painter.setPen(
            QPen(
                QColor(255, 255, 255),
                2.6,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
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
                painter.setBrush(Qt.BrushStyle.NoBrush)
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
    def __init__(
        self,
        icon_name: str,
        tooltip: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("", parent)
        self._icon_name = icon_name
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(34, 34)
        self.setStyleSheet("QPushButton { border: none; background: transparent; }")

    def set_icon_name(self, icon_name: str) -> None:
        self._icon_name = icon_name
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor("#6b7280")
        if not self.isEnabled():
            color.setAlpha(65)
        else:
            color.setAlpha(210 if self.underMouse() else 150)
        painter.setPen(
            QPen(
                color,
                2.2,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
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
    def __init__(self, parent: QWidget | None = None) -> None:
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

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor("#6366f1" if self._active else "#9ca3af")
        painter.setPen(Qt.PenStyle.NoPen)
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
    def __init__(self, tooltip: str, parent: QWidget | None = None) -> None:
        super().__init__("", parent)
        self._hover_progress = 0.0
        self._hover_animation = QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_animation.setDuration(200)
        self._hover_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(44, 44)
        self.setStyleSheet("QPushButton { border: none; background: transparent; }")

    def _hover_progress_value(self) -> float:
        return self._hover_progress

    def _set_hover_progress(self, value: float) -> None:
        self._hover_progress = max(0.0, min(1.0, value))
        self.update()

    hoverProgress = Property(float, _hover_progress_value, _set_hover_progress)

    def enterEvent(self, event: QEnterEvent) -> None:
        if self.isEnabled():
            self._animate_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._animate_hover(0.0)
        super().leaveEvent(event)

    def _animate_hover(self, target: float) -> None:
        self._hover_animation.stop()
        self._hover_animation.setStartValue(self._hover_progress)
        self._hover_animation.setEndValue(target)
        self._hover_animation.start()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        inset = round(2 - (2 * self._hover_progress)) if self.isEnabled() else 2
        rect = self.rect().adjusted(inset, inset, -inset, -inset)
        if self.isEnabled():
            gradient = QLinearGradient(0, 0, self.width(), self.height())
            gradient.setColorAt(0, QColor("#f472b6"))
            gradient.setColorAt(1, QColor("#db2777"))
            painter.setBrush(QBrush(gradient))
        else:
            painter.setBrush(QBrush(QColor("#e5e7eb")))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(rect)
        painter.setPen(
            QPen(
                QColor("white"),
                2.2,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        path = QPainterPath(QPoint(15, 14))
        path.lineTo(31, 22)
        path.lineTo(15, 30)
        path.lineTo(19, 22)
        path.closeSubpath()
        painter.drawPath(path)


class MotionTesterPanel(QFrame):
    def __init__(
        self,
        *,
        on_motion: Callable[[str], None],
        tr: Callable[[str], str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_motion = on_motion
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
            button.setCursor(Qt.CursorShape.PointingHandCursor)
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
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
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
        tr: Translator,
        parent: QWidget | None = None,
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
        browser.setPlainText(turn_state_history_detail_text(history, tr))
        layout.addWidget(browser, 1)

        close = QPushButton(tr.t("common.close"))
        close.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(close)
        layout.addLayout(row)
