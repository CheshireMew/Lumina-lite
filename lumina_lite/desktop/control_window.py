from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, QRect, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from lumina_lite.companion.events import RuntimeEvent
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.desktop.event_bridge import QtEventBridge
from lumina_lite.desktop.widgets.avatar_frame_view import AvatarFrameView, parse_anchor
from lumina_lite.desktop.widgets.memory_dialog import MemoryDialog
from lumina_lite.desktop.widgets.settings_dialog import SettingsDialog


class TurnThread(QThread):
    finished_text = Signal()

    def __init__(self, *, runtime: CompanionRuntime, text: str) -> None:
        super().__init__()
        self._runtime = runtime
        self._text = text

    def run(self) -> None:
        self._runtime.submit_user_text(self._text)
        self.finished_text.emit()


class StageWidget(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self._avatar_overlay: QWidget | None = None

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
        self._event_bridge = QtEventBridge(self)
        self._event_bridge.event_received.connect(self.handle_event)
        self._assistant_text = ""
        self._reasoning_text = ""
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
            self._show_chat_panel()
        elif event.type == "user_message_recorded":
            content = str(event.payload.get("content", ""))
            self._append_message("You", content)
        elif event.type == "assistant_message_delta":
            content = str(event.payload.get("content", ""))
            self._assistant_text = content
            self._append_message("Lumina", content, replace_last_lumina=True)
        elif event.type == "runtime_error":
            message = str(event.payload.get("message", ""))
            self._append_message("System", message)
        elif event.type == "memory_turn_recorded":
            pass
        elif event.type == "turn_finished":
            self._set_turn_running(False)

    def post_event(self, event: RuntimeEvent) -> None:
        self._event_bridge.post(event)

    def _build_stage(self) -> None:
        root = StageWidget()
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
        motion = RoundToolButton("activity", "Wave", QColor(216, 180, 254, 108))
        llm.clicked.connect(self._show_llm_settings)
        memory.clicked.connect(self._show_memory)
        settings.clicked.connect(self._show_settings)
        motion.clicked.connect(self._play_wave_motion)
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
            QTextEdit {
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
        self.chat = QTextEdit()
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

        self.input = QLineEdit()
        self.input.setPlaceholderText("Talk directly to Lumina...")
        self.input.returnPressed.connect(self._send_message)

        self.voice_button = IconButton("mic", "语音输入")
        self.voice_button.clicked.connect(
            lambda: self._append_message("System", "语音能力未安装时保持文本聊天可用。")
        )

        self.image_button = IconButton("camera", "图片理解")
        self.image_button.clicked.connect(
            lambda: self._append_message("System", "视觉能力未安装时保持文本聊天可用。")
        )

        self.send_button = SendButton()
        self.send_button.clicked.connect(self._send_message)

        layout.addWidget(self.input, 1)
        layout.addWidget(self.voice_button)
        layout.addWidget(self.image_button)
        layout.addWidget(self.send_button)
        return bar

    def _send_message(self) -> None:
        text = self.input.text().strip()
        if not text:
            return
        self.input.clear()
        self._set_turn_running(True)
        self._turn_thread = TurnThread(runtime=self._runtime, text=text)
        self._turn_thread.finished_text.connect(lambda: self._set_turn_running(False))
        self._turn_thread.finished_text.connect(self._turn_thread.deleteLater)
        self._turn_thread.start()

    def _set_turn_running(self, running: bool) -> None:
        self.send_button.setEnabled(not running)
        self.input.setEnabled(not running)

    def _show_chat_panel(self) -> None:
        if not self.chat_panel.isVisible():
            self.chat_panel.show()

    def _append_message(self, speaker: str, content: str, *, replace_last_lumina: bool = False) -> None:
        if not content:
            return
        self._show_chat_panel()
        if replace_last_lumina:
            lines = self.chat.toPlainText().splitlines()
            while lines and not lines[-1].strip():
                lines.pop()
            if lines and lines[-1].startswith("Lumina: "):
                lines[-1] = f"Lumina: {content}"
                self.chat.setPlainText("\n".join(lines))
            else:
                self.chat.append(f"Lumina: {content}")
        else:
            self.chat.append(f"{speaker}: {content}")
        self.chat.verticalScrollBar().setValue(self.chat.verticalScrollBar().maximum())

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

    def _play_wave_motion(self) -> None:
        if self._turn_thread is not None and self._turn_thread.isRunning():
            return
        duration_ms = self._runtime.play_avatar_motion("wave", loop=False)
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
        self._loop = bool(event.payload.get("loop", True))
        anchor_x, anchor_y = parse_anchor(event.payload.get("anchor"))
        self._set_avatar_frames(
            [str(path) for path in frame_paths],
            fps,
            display_name,
            motion,
            anchor_x,
            anchor_y,
        )

    def _set_avatar_frames(
        self,
        frame_paths: list[str],
        fps: int,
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
            self._frame_timer.start(max(16, int(1000 / max(1, fps))))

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
