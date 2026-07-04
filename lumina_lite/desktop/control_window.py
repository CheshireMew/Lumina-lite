from __future__ import annotations

from html import escape
import queue
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from lumina_lite.companion.events import RuntimeEvent
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.desktop.event_bridge import QtEventBridge
from lumina_lite.desktop.widgets.avatar_frame_view import AvatarFrameView, parse_anchor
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


class StageWidget(QWidget):
    def __init__(self, background_image: str = "") -> None:
        super().__init__()
        self._avatar_overlay: QWidget | None = None
        self._background_path = Path(background_image).expanduser() if background_image else None
        self._background_pixmap = QPixmap(str(self._background_path)) if self._background_path else QPixmap()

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
        if not self._background_pixmap.isNull():
            scaled = self._background_pixmap.scaled(
                self.size(),
                Qt.KeepAspectRatioByExpanding,
                Qt.SmoothTransformation,
            )
            x = (self.width() - scaled.width()) // 2
            y = (self.height() - scaled.height()) // 2
            painter.drawPixmap(x, y, scaled)
            painter.fillRect(self.rect(), QColor(255, 255, 255, 26))
            super().paintEvent(event)
            return

        gradient = QLinearGradient(0, 0, self.width(), self.height())
        gradient.setColorAt(0.0, QColor("#eef2ff"))
        gradient.setColorAt(0.52, QColor("#fae8ff"))
        gradient.setColorAt(1.0, QColor("#f0fdf4"))
        painter.fillRect(self.rect(), gradient)

        glow = QPainterPath()
        glow.addEllipse(QRect(int(self.width() * 0.24), int(self.height() * 0.12), 760, 760))
        painter.fillPath(glow, QBrush(QColor(255, 255, 255, 54)))
        super().paintEvent(event)


class RoundToolButton(QPushButton):
    def __init__(self, icon_name: str, tooltip: str, color: QColor, parent=None) -> None:
        super().__init__("", parent)
        self._icon_name = icon_name
        self._color = color
        self.setToolTip(tooltip)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(52, 52)
        self.setStyleSheet("QPushButton { border: none; background: transparent; }")

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(2, 2, -2, -2)
        color = QColor(self._color)
        if self.underMouse():
            rect = self.rect()
            color.setAlpha(min(255, color.alpha() + 35))
        painter.setPen(QPen(QColor(255, 255, 255, 185), 1))
        painter.setBrush(QBrush(color))
        painter.drawEllipse(rect)
        painter.setPen(QPen(QColor(255, 255, 255), 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        self._draw_icon(painter)

    def _draw_icon(self, painter: QPainter) -> None:
        if self._icon_name == "brain":
            painter.drawEllipse(17, 16, 18, 20)
            painter.drawArc(15, 18, 15, 16, 80 * 16, 230 * 16)
            painter.drawArc(25, 18, 15, 16, -130 * 16, 230 * 16)
            painter.drawLine(26, 17, 26, 37)
        elif self._icon_name == "book":
            painter.drawRoundedRect(15, 15, 10, 22, 2, 2)
            painter.drawRoundedRect(27, 15, 10, 22, 2, 2)
            painter.drawLine(26, 17, 26, 37)
        elif self._icon_name == "settings":
            painter.drawEllipse(21, 21, 10, 10)
            for x1, y1, x2, y2 in (
                (26, 13, 26, 18),
                (26, 34, 26, 39),
                (13, 26, 18, 26),
                (34, 26, 39, 26),
                (17, 17, 20, 20),
                (32, 32, 35, 35),
                (35, 17, 32, 20),
                (20, 32, 17, 35),
            ):
                painter.drawLine(x1, y1, x2, y2)
        elif self._icon_name == "activity":
            path = QPainterPath(QPoint(13, 27))
            path.lineTo(20, 27)
            path.lineTo(23, 18)
            path.lineTo(29, 36)
            path.lineTo(33, 25)
            path.lineTo(39, 25)
            painter.drawPath(path)


class IconButton(QPushButton):
    def __init__(self, icon_name: str, tooltip: str, parent=None) -> None:
        super().__init__("", parent)
        self._icon_name = icon_name
        self.setToolTip(tooltip)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(34, 34)
        self.setStyleSheet("QPushButton { border: none; background: transparent; }")

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        color = QColor("#6b7280")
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


class SendButton(QPushButton):
    def __init__(self, parent=None) -> None:
        super().__init__("", parent)
        self.setToolTip("发送")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(44, 44)
        self.setStyleSheet("QPushButton { border: none; background: transparent; }")

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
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


class ControlWindow(QMainWindow):
    def __init__(self, *, runtime: CompanionRuntime) -> None:
        super().__init__()
        self._runtime = runtime
        self._turn_thread: TurnThread | None = None
        self._voice_thread: VoiceInputThread | None = None
        self._pending_voice_text = ""
        self._voice_status = ""
        self._event_bridge = QtEventBridge(self)
        self._event_bridge.event_received.connect(self.handle_event)
        self._assistant_text = ""
        self._reasoning_text = ""
        self._messages: list[dict[str, str]] = []
        self._frame_paths: list[str] = []
        self._frame_index = 0
        self._loop = True
        self._anchor_x = 0.5
        self._anchor_y = 1.0
        self._display_name = "Lumina"
        self._motion = "idle"
        self._pixmap_cache: dict[str, QPixmap] = {}
        self._frame_timer = QTimer(self)
        self._frame_timer.timeout.connect(self._advance_avatar_frame)
        self._motion_return_timer = QTimer(self)
        self._motion_return_timer.setSingleShot(True)
        self._motion_return_timer.timeout.connect(self._return_avatar_idle)

        self.setWindowTitle("Lumina - Your AI Companion")
        self.resize(1180, 780)
        self.setMinimumSize(920, 620)
        self._build_stage()

    def handle_event(self, event: RuntimeEvent) -> None:
        if event.type == "avatar_motion_requested":
            self._handle_avatar_motion(event)
        elif event.type == "runtime_ready":
            self._refresh_capabilities()
        elif event.type == "turn_started":
            self._assistant_text = ""
            self._set_status("正在思考", "thinking")
            self._show_chat_panel()
        elif event.type == "user_message_recorded":
            content = str(event.payload.get("content", ""))
            self._append_message("你", content, role="user")
        elif event.type == "assistant_message_started":
            self._append_message("Lumina", "", role="assistant")
        elif event.type == "assistant_message_delta":
            content = str(event.payload.get("content", ""))
            self._assistant_text = content
            self._append_message("Lumina", content, role="assistant", replace_last_lumina=True)
        elif event.type == "assistant_message_interrupted":
            self._set_status("已中断", "idle")
        elif event.type == "turn_status":
            self._set_status(
                str(event.payload.get("message") or ""),
                str(event.payload.get("status") or "idle"),
            )
        elif event.type == "runtime_error":
            message = str(event.payload.get("message", ""))
            self._append_message("系统", message, role="system")
        elif event.type == "memory_turn_recorded":
            pass
        elif event.type == "turn_finished":
            self._set_turn_running(False)

    def post_event(self, event: RuntimeEvent) -> None:
        self._event_bridge.post(event)

    def _build_stage(self) -> None:
        root = StageWidget(self._runtime.config.desktop.background_image)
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
        root.set_avatar_overlay(self.avatar_view)

        stage_layout.addLayout(top_row)
        stage_layout.addStretch(1)

        self.chat_panel = self._chat_panel()
        self.chat_panel.hide()
        stage_layout.addWidget(self.chat_panel, 0, Qt.AlignHCenter)
        stage_layout.addWidget(self._input_bar(), 0, Qt.AlignHCenter)

        self.setCentralWidget(root)

    def _toolbar(self) -> QVBoxLayout:
        layout = QVBoxLayout()
        layout.setSpacing(15)
        layout.setContentsMargins(0, 28, 20, 0)
        llm = RoundToolButton("brain", "LLM Configuration", QColor(76, 175, 80, 58))
        memory = RoundToolButton("book", "Memory", QColor(45, 212, 191, 72))
        settings = RoundToolButton("settings", "Settings", QColor(96, 165, 250, 82))
        motion = RoundToolButton("activity", "动作", QColor(216, 180, 254, 108))
        llm.clicked.connect(self._show_llm_settings)
        memory.clicked.connect(self._show_memory)
        settings.clicked.connect(self._show_settings)
        motion.clicked.connect(lambda: self._show_motion_menu(motion))
        for button in (llm, memory, settings, motion):
            layout.addWidget(button)
        layout.addStretch(1)
        return layout

    def _chat_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("chatPanel")
        panel.setFixedWidth(820)
        panel.setMaximumHeight(220)
        panel.setStyleSheet(
            """
            QFrame#chatPanel {
                background: rgba(255, 255, 255, 190);
                border: 1px solid rgba(255, 255, 255, 145);
                border-top-left-radius: 24px;
                border-top-right-radius: 24px;
            }
            QTextBrowser {
                background: transparent;
                border: none;
                color: #374151;
                font-size: 15px;
                line-height: 1.45;
                padding: 12px 18px;
            }
            """
        )
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        self.chat = QTextBrowser()
        self.chat.setReadOnly(True)
        layout.addWidget(self.chat)
        return panel

    def _input_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("inputBar")
        bar.setFixedWidth(820)
        bar.setStyleSheet(
            """
            QFrame#inputBar {
                background: rgba(255, 255, 255, 205);
                border: 1px solid rgba(255, 255, 255, 165);
                border-radius: 30px;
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

        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("statusPill")
        self.status_label.setFixedHeight(34)
        self.status_label.setMinimumWidth(92)
        self.status_label.setAlignment(Qt.AlignCenter)

        self.input = QLineEdit()
        self.input.setPlaceholderText("Talk directly to Lumina...")
        self.input.returnPressed.connect(self._send_message)

        self.voice_button = IconButton("mic", "语音输入")
        self.voice_button.setCheckable(True)
        self.voice_button.clicked.connect(self._toggle_voice_input)

        self.stop_button = IconButton("stop", "中断")
        self.stop_button.clicked.connect(self._interrupt_turn)
        self.stop_button.setEnabled(False)

        self.send_button = SendButton()
        self.send_button.clicked.connect(self._send_message)

        layout.addWidget(self.status_label)
        layout.addWidget(self.input, 1)
        layout.addWidget(self.voice_button)
        layout.addWidget(self.stop_button)
        layout.addWidget(self.send_button)
        self._set_status("就绪", "idle")
        return bar

    def _send_message(self) -> None:
        text = self.input.text().strip()
        if not text:
            return
        self.input.clear()
        self._submit_text(text)

    def _submit_text(self, text: str, *, queue_if_busy: bool = False) -> None:
        if self._turn_thread is not None and self._turn_thread.isRunning():
            if queue_if_busy:
                self._pending_voice_text = text
                self._set_status("已转写，等待发送", "thinking")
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
        self.send_button.setEnabled(not running)
        self.stop_button.setEnabled(running)
        self.input.setEnabled(not running)
        if running:
            self._set_status("正在生成", "thinking")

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
        self._voice_thread.transcript_ready.connect(self._handle_voice_transcript)
        self._voice_thread.status_changed.connect(self._handle_voice_status)
        self._voice_thread.error_text.connect(self._handle_voice_error)
        self._voice_thread.finished.connect(self._clear_voice_thread)
        self._voice_thread.finished.connect(self._voice_thread.deleteLater)
        self._voice_thread.finished.connect(lambda: self.voice_button.setChecked(False))
        self._voice_thread.start()
        self.voice_button.setChecked(True)
        self._voice_status = "started"
        self._set_status("等待语音", "listening")

    def _stop_voice_input(self) -> None:
        if self._voice_thread is None:
            self.voice_button.setChecked(False)
            return
        self._voice_thread.requestInterruption()
        self._voice_thread.wait(1500)
        self._voice_thread = None
        self.voice_button.setChecked(False)
        self._runtime.return_avatar_idle()
        self._set_status("语音已关闭", "idle")

    def _handle_voice_transcript(self, text: str) -> None:
        message = text.strip()
        if not message:
            return
        if self._turn_thread is not None and self._turn_thread.isRunning():
            self._pending_voice_text = message
            self._set_status("已转写，等待发送", "thinking")
            return
        self._submit_text(message, queue_if_busy=True)

    def _handle_voice_status(self, status: str) -> None:
        if status == self._voice_status:
            return
        self._voice_status = status
        if status == "listening":
            self._runtime.interrupt()
            self._runtime.play_avatar_motion("listening", loop=True)
            self._set_status("正在听", "listening")
        elif status in {"thinking", "transcribing", "loading_model"}:
            self._runtime.play_avatar_motion("thinking", loop=True)
            if status == "transcribing":
                self._set_status("正在转写", "thinking")
            elif status == "loading_model":
                self._set_status("加载语音模型", "thinking")
        elif status == "empty":
            self._set_status("未识别到文字", "idle")
        elif status == "idle" and not (self._turn_thread is not None and self._turn_thread.isRunning()):
            self._runtime.return_avatar_idle()
            self._set_status("就绪", "idle")

    def _handle_voice_error(self, message: str) -> None:
        self._set_status(message, "error")
        self.voice_button.setChecked(False)

    def _clear_voice_thread(self) -> None:
        self._voice_thread = None

    def _show_chat_panel(self) -> None:
        if not self.chat_panel.isVisible():
            self.chat_panel.show()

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
        for message in self._messages[-40:]:
            role = message["role"]
            speaker = escape(message["speaker"])
            content = escape(message["content"]).replace("\n", "<br>")
            if role == "user":
                align = "right"
                background = "#fce7f3"
                border = "#f9a8d4"
            elif role == "system":
                align = "center"
                background = "#fee2e2"
                border = "#fecaca"
            else:
                align = "left"
                background = "rgba(255,255,255,0.72)"
                border = "rgba(139,92,246,0.20)"
            blocks.append(
                f'<div style="text-align:{align}; margin:10px 14px;">'
                f'<div style="display:inline-block; max-width:88%; text-align:left; '
                f'padding:10px 13px; border-radius:16px; background:{background}; '
                f'border:1px solid {border}; color:#374151;">'
                f'<div style="font-size:11px; font-weight:700; color:#6b7280; '
                f'margin-bottom:4px;">{speaker}</div>'
                f'<div style="font-size:15px; line-height:1.55;">{content}</div>'
                f"</div></div>"
            )
        self.chat.setHtml(
            "<html><body style='font-family:Microsoft YaHei, Segoe UI; margin:0;'>"
            + "".join(blocks)
            + "</body></html>"
        )

    def _set_status(self, text: str, status: str) -> None:
        label = text.strip() or "就绪"
        self.status_label.setText(label[:12])
        palette = {
            "thinking": ("#7c3aed", "rgba(237, 233, 254, 190)", "rgba(167, 139, 250, 120)"),
            "listening": ("#dc2626", "rgba(254, 226, 226, 190)", "rgba(248, 113, 113, 120)"),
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

    def _refresh_capabilities(self) -> None:
        return

    def _show_memory(self) -> None:
        dialog = MemoryDialog(runtime=self._runtime, parent=self)
        dialog.exec()

    def _show_settings(self) -> None:
        dialog = SettingsDialog(config=self._runtime.config, parent=self)
        dialog.exec()

    def _show_llm_settings(self) -> None:
        dialog = SettingsDialog(config=self._runtime.config, parent=self)
        dialog.set_initial_tab("llm")
        dialog.exec()

    def _show_motion_menu(self, button: QWidget) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            """
            QMenu {
                background: rgba(255, 255, 255, 235);
                border: 1px solid rgba(255, 255, 255, 180);
                border-radius: 10px;
                padding: 6px;
                color: #374151;
                font-size: 14px;
            }
            QMenu::item {
                padding: 7px 22px 7px 10px;
                border-radius: 6px;
            }
            QMenu::item:selected {
                background: rgba(216, 180, 254, 110);
            }
            QMenu::separator {
                height: 1px;
                background: rgba(156, 163, 175, 95);
                margin: 5px 4px;
            }
            """
        )
        for label, motion, mode in (
            ("Idle", "idle", "loop"),
            ("Speaking", "speaking", "once"),
            ("Listening", "listening", "once"),
            ("Thinking", "thinking", "once"),
            ("Sad", "sad", "once"),
            ("Sleepy", "sleepy", "once"),
            ("Wave", "wave", "once"),
            ("Happy", "happy", "once"),
        ):
            if label == "Wave":
                menu.addSeparator()
            action = menu.addAction(label)
            action.triggered.connect(
                lambda checked=False, motion=motion, mode=mode: self._play_avatar_motion(
                    motion,
                    loop=False if mode == "once" else None,
                    auto_return=mode == "once",
                )
            )
        menu.exec(button.mapToGlobal(button.rect().bottomLeft()))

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
