from __future__ import annotations

import json
from functools import lru_cache
from html import escape
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QColor, QFont, QPainter, QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QAbstractButton,
    QBoxLayout,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QSizePolicy,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from lumina_lite.avatar.manifest import load_avatar_manifest
from lumina_lite.avatar.registry import resolve_avatar_manifest_path
from lumina_lite.companion.events import EventType, RuntimeEvent
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.desktop import attachments, presentation
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.event_bridge import QtEventBridge
from lumina_lite.desktop.i18n import translator
from lumina_lite.desktop.widgets import control_components
from lumina_lite.desktop.widgets.ai_connections_dialog import AiConnectionsDialog
from lumina_lite.desktop.widgets.avatar_frame_view import AvatarFrameView
from lumina_lite.desktop.widgets.memory_dialog import MemoryDialog
from lumina_lite.desktop.widgets.settings_dialog import SettingsDialog

MAX_CHAT_MESSAGES = 200


@lru_cache(maxsize=16)
def _manifest_display_name(character_id: str) -> str:
    try:
        manifest_path = resolve_avatar_manifest_path(character_id)
        return load_avatar_manifest(manifest_path).display_name
    except (OSError, TypeError, ValueError):
        return "Avatar"


class ControlWindow(QMainWindow):
    def __init__(
        self,
        *,
        runtime: CompanionRuntime,
        playback: AvatarPlaybackController | None = None,
    ) -> None:
        super().__init__()
        self._runtime = runtime
        self._i18n = translator(runtime.config.app.language)
        self._owns_playback = playback is None
        self._avatar_playback = playback or AvatarPlaybackController(
            display_name=_manifest_display_name(runtime.config.companion.character_id)
        )
        self._turn_thread: control_components.TurnThread | None = None
        self._voice_thread: control_components.VoiceInputThread | None = None
        self._attachment_thread: control_components.AttachmentStagingThread | None = None
        self._attachment_generation = 0
        self._capability_thread: control_components.AgentCapabilityThread | None = None
        self._capability_generation = 0
        self._capability_refresh_pending = False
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
        self._turn_running = False
        self._avatar_view_state_path = self._runtime.config.app.data_dir / "avatar_view_state.json"
        self._motion_return_timer = QTimer(self)
        self._motion_return_timer.setSingleShot(True)
        self._motion_return_timer.timeout.connect(self._return_avatar_idle)
        self._voice_guard_timer = QTimer(self)
        self._voice_guard_timer.setSingleShot(True)
        self._voice_guard_timer.timeout.connect(self._release_voice_output_guard)
        self.motion_panel: control_components.MotionTesterPanel | None = None

        self.setWindowTitle(self._runtime.config.app.name)
        self.resize(1180, 780)
        self.setMinimumSize(640, 480)
        self._build_stage()
        self._fit_initial_size_to_screen()

    def resizeEvent(self, event: QResizeEvent) -> None:
        if self.motion_panel is not None:
            self.motion_panel.sync_to_parent()
        if hasattr(self, "modal_scrim"):
            self.modal_scrim.setGeometry(self.centralWidget().rect())
        if hasattr(self, "startup_status"):
            self._position_startup_status()
        if hasattr(self, "_toolbar_layout") and hasattr(self, "unified_panel"):
            self._sync_responsive_layout()
        super().resizeEvent(event)

    def _fit_initial_size_to_screen(self) -> None:
        available = self.screen().availableGeometry()
        width = max(self.minimumWidth(), min(1180, available.width() - 32))
        height = max(self.minimumHeight(), min(780, available.height() - 32))
        self.resize(width, height)

    def handle_event(self, event: RuntimeEvent) -> None:
        if event.type is EventType.AVATAR_MOTION_REQUESTED:
            if self._owns_playback:
                self._avatar_playback.handle_event(event)
            return
        elif event.type is EventType.RUNTIME_READY:
            self._refresh_capabilities()
            self._set_startup_status(self._i18n.t("common.loading"), self._i18n.t("main.core_ready"), "ready")
            QTimer.singleShot(650, self._hide_startup_status)
        elif event.type is EventType.SETUP_CHECK_COMPLETED:
            text = presentation.setup_check_text(event.payload, self._i18n)
            if text:
                self._append_message(self._i18n.t("main.system"), text, role="system")
        elif event.type is EventType.CONFIG_RECOVERY_NOTICE:
            self._append_message(
                self._i18n.t("main.system"),
                presentation.config_recovery_notice_text(event.payload, self._i18n),
                role="system",
            )
        elif event.type is EventType.TURN_REJECTED:
            rejected_message = str(event.payload.get("message") or "").strip()
            if rejected_message and not self.input.text().strip():
                self.input.setText(rejected_message)
                self._update_send_button_state()
            busy_text = self._i18n.t("main.turn_busy")
            self._append_message(self._i18n.t("main.system"), busy_text, role="system")
            self._set_status(busy_text, "thinking")
        elif event.type is EventType.TURN_STARTED:
            self._assistant_text = ""
            self._current_turn_state = {"assessment": {}, "context_packs": []}
            self._set_status(self._i18n.t("main.thinking"), "thinking")
        elif event.type is EventType.COMPANION_TURN_ASSESSED:
            self._last_assessment_payload = dict(event.payload)
            self._current_turn_state["assessment"] = dict(event.payload)
        elif event.type is EventType.CONTEXT_PACK_BUILT:
            self._last_context_pack_payload = dict(event.payload)
            context_packs = self._current_turn_state.setdefault("context_packs", [])
            if isinstance(context_packs, list):
                context_packs.append(dict(event.payload))
        elif event.type is EventType.USER_MESSAGE_RECORDED:
            content = str(event.payload.get("content") or "")
            self._current_turn_state["user_message"] = content
            self._append_message(self._i18n.t("main.you"), content, role="user")
        elif event.type is EventType.ASSISTANT_MESSAGE_STARTED:
            self._append_message(self._character_display_name(), "", role="assistant")
        elif event.type is EventType.ASSISTANT_MESSAGE_DELTA:
            content = str(event.payload.get("content", ""))
            self._assistant_text = content
            self._append_message(
                self._character_display_name(),
                content,
                role="assistant",
                replace_last_assistant=True,
            )
        elif event.type is EventType.ASSISTANT_MESSAGE_INTERRUPTED:
            self._set_status(self._i18n.t("main.interrupted"), "idle")
        elif event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            self._pending_companion_status = presentation.assistant_finished_status_text(event.payload, self._i18n)
            self._current_turn_state["assistant_message"] = str(event.payload.get("content") or "")
            assessment = event.payload.get("assessment")
            if isinstance(assessment, dict):
                self._current_turn_state["assessment"] = dict(assessment)
                self._last_assessment_payload = dict(assessment)
        elif event.type is EventType.AGENT_DECISION_MADE:
            agent_decisions = self._current_turn_state.setdefault("agent_decisions", [])
            if isinstance(agent_decisions, list):
                agent_decisions.append(dict(event.payload))
            boundary_text = presentation.agent_boundary_text(event.payload, self._i18n)
            if boundary_text:
                self._append_message(self._i18n.t("main.system"), boundary_text, role="agent_boundary")
        elif event.type is EventType.AGENT_TASK_PLAN_CREATED:
            plan_text = presentation.agent_task_plan_text(event.payload, self._i18n)
            if plan_text:
                self._append_message(self._i18n.t("main.system"), plan_text, role="agent_plan")
                self._set_status(self._i18n.t("main.agent_plan.status"), "agent")
        elif event.type is EventType.AGENT_STEP_STARTED:
            self._set_status(presentation.agent_step_status_text(event.payload, self._i18n), "agent")
        elif event.type is EventType.AGENT_CLI_PERMISSION_REQUIRED:
            self._handle_agent_cli_permission(event.payload)
        elif event.type is EventType.TURN_STATUS:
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
        elif event.type is EventType.TTS_STARTED:
            self._set_status(self._i18n.t("main.speaking"), "speaking")
            self._guard_voice_input_for_output_start()
        elif event.type is EventType.TTS_FINISHED:
            self._guard_voice_input_for_output_tail()
            if not self._turn_running:
                self._set_status(self._i18n.t("common.ready"), "idle")
        elif event.type is EventType.RUNTIME_ERROR:
            message = str(event.payload.get("message", ""))
            self._set_startup_status(
                self._i18n.t("main.backend_failed"), message or self._i18n.t("main.check_console"), "error"
            )
            self._append_message(self._i18n.t("main.system"), message, role="system")
        elif event.type is EventType.COMPANION_MEMORY_CAPTURED:
            self._pending_memory_status = presentation.memory_capture_status_text(event.payload, self._i18n)
            self._refresh_memory_dialog_if_open()
        elif event.type is EventType.MEMORY_ITEM_CREATED:
            self._refresh_memory_dialog_if_open()
        elif event.type is EventType.MEMORY_ITEM_PENDING:
            self._set_status(presentation.memory_item_status_text(event.payload, self._i18n, "pending"), "memory")
            self._refresh_memory_dialog_if_open()
        elif event.type is EventType.MEMORY_ITEM_CONFIRMED:
            self._set_status(presentation.memory_item_status_text(event.payload, self._i18n, "confirmed"), "memory")
            self._refresh_memory_dialog_if_open()
        elif event.type is EventType.MEMORY_ITEM_UPDATED:
            self._set_status(presentation.memory_item_status_text(event.payload, self._i18n, "updated"), "memory")
            self._refresh_memory_dialog_if_open()
        elif event.type is EventType.MEMORY_ITEM_ARCHIVED:
            self._set_status(presentation.memory_item_status_text(event.payload, self._i18n, "archived"), "memory")
            self._refresh_memory_dialog_if_open()
        elif event.type is EventType.MEMORY_TURN_RECORDED:
            pass
        elif event.type is EventType.TURN_FINISHED:
            self._record_turn_state_history()
            self._set_turn_running(False)

    def post_event(self, event: RuntimeEvent) -> None:
        self._event_bridge.post(event)

    def _handle_agent_cli_permission(self, payload: dict[str, object]) -> None:
        question_id = str(payload.get("question_id") or "")
        if not question_id:
            return
        options = presentation.agent_cli_permission_options(payload)
        message = str(payload.get("text") or self._i18n.t("main.agent_permission.default_question"))
        engine = str(payload.get("engine") or "Agent CLI")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(self._i18n.t("main.agent_permission.title"))
        box.setText(self._i18n.t("main.agent_permission.text", engine=engine))
        box.setInformativeText(message)
        buttons: dict[QAbstractButton, str] = {}
        for label, value in options:
            role = (
                QMessageBox.ButtonRole.AcceptRole
                if value.lower() != "no"
                else QMessageBox.ButtonRole.RejectRole
            )
            button = box.addButton(label, role)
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
        self._runtime.cancel_audio()
        if self._owns_playback:
            self._avatar_playback.stop()
        if self._voice_thread is not None:
            self._voice_thread.requestInterruption()
            self._voice_thread.wait(30_000)
        if self._voice_thread is not None and not self._voice_thread.isRunning():
            self._voice_thread = None
        self._attachment_generation += 1
        if self._attachment_thread is not None:
            self._attachment_thread.requestInterruption()
            self._attachment_thread.wait()
            self._attachment_thread = None
        if self._turn_thread is not None and self._turn_thread.isRunning():
            self._runtime.interrupt()
            self._turn_thread.wait(30_000)
        if self._turn_thread is not None and not self._turn_thread.isRunning():
            self._turn_thread = None
        if self._capability_thread is not None and self._capability_thread.isRunning():
            self._capability_thread.wait(5_000)
        if self._capability_thread is not None and not self._capability_thread.isRunning():
            self._capability_thread = None

    def closeEvent(self, event: QCloseEvent) -> None:
        event.ignore()
        self.hide()

    def _build_stage(self) -> None:
        root = control_components.StageWidget(self._runtime.config.desktop.background_image)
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
        self._avatar_playback.bind_view(self.avatar_view, self._placeholder_avatar_pixmap)
        root.set_avatar_overlay(self.avatar_view)

        stage_layout.addLayout(top_row)
        stage_layout.addStretch(1)

        self.unified_panel = self._unified_chat_panel()
        stage_layout.addWidget(self.unified_panel, 0, Qt.AlignmentFlag.AlignHCenter)

        self.setCentralWidget(root)
        self.startup_status = QFrame(root)
        self.startup_status.setObjectName("startupStatus")
        self.startup_status.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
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
        self._startup_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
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
        self._modal_scrim_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._modal_scrim_animation.finished.connect(self._finish_modal_scrim_animation)
        self.modal_scrim.hide()
        self.motion_panel = control_components.MotionTesterPanel(
            on_motion=self._play_motion_from_panel,
            tr=self._i18n.t,
            parent=root,
        )
        self.motion_panel.sync_to_parent()

    def _toolbar(self) -> QBoxLayout:
        layout = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self._toolbar_layout = layout
        layout.setSpacing(15)
        layout.setContentsMargins(0, 28, 20, 0)
        connections = control_components.RoundToolButton(
            "ai", self._i18n.t("main.ai_connections"), QColor(34, 197, 94, 118)
        )
        memory = control_components.RoundToolButton("database", self._i18n.t("main.memory"), QColor(20, 184, 166, 128))
        state = control_components.RoundToolButton("state", self._i18n.t("main.turn_state"), QColor(99, 102, 241, 126))
        settings = control_components.RoundToolButton(
            "sliders", self._i18n.t("main.settings"), QColor(59, 130, 246, 128)
        )
        motion = control_components.RoundToolButton("activity", self._i18n.t("main.motion"), QColor(168, 85, 247, 126))
        self._toolbar_buttons = {
            "connections": connections,
            "memory": memory,
            "state": state,
            "settings": settings,
            "motion": motion,
        }
        connections.clicked.connect(self._show_ai_connections)
        memory.clicked.connect(self._show_memory)
        state.clicked.connect(self._show_turn_state)
        settings.clicked.connect(self._show_settings)
        motion.clicked.connect(self._toggle_motion_panel)
        for button in (connections, memory, state, settings, motion):
            layout.addWidget(button)
        layout.addStretch(1)
        return layout

    def _unified_chat_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("unifiedChatPanel")
        panel.setMaximumWidth(820)
        panel.setMinimumWidth(0)
        panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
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
        panel.setMaximumHeight(320)
        self._chat_opacity_effect = QGraphicsOpacityEffect(panel)
        self._chat_opacity_effect.setOpacity(0.0)
        panel.setGraphicsEffect(self._chat_opacity_effect)
        self._chat_fade_animation = QPropertyAnimation(self._chat_opacity_effect, b"opacity", panel)
        self._chat_fade_animation.setDuration(300)
        self._chat_fade_animation.setStartValue(0.0)
        self._chat_fade_animation.setEndValue(1.0)
        self._chat_fade_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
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
        self.chat.setAccessibleName(self._i18n.t("main.conversation"))
        self.chat.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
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
        layout = QVBoxLayout(bar)
        layout.setContentsMargins(18, 7, 10, 8)
        layout.setSpacing(4)

        context_row = QHBoxLayout()
        context_row.setContentsMargins(0, 0, 0, 0)
        context_row.setSpacing(8)
        self.mode_label = QLabel()
        self.mode_label.setObjectName("modePill")
        self.mode_label.setFixedHeight(24)
        self.mode_label.setAccessibleName(self._i18n.t("main.mode.indicator"))

        self.status_label = QLabel(self._i18n.t("common.ready"))
        self.status_label.setObjectName("statusPill")
        self.status_label.setFixedHeight(24)
        self.status_label.setAccessibleName(self._i18n.t("common.status"))
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        context_row.addWidget(self.mode_label)
        context_row.addStretch(1)
        context_row.addWidget(self.status_label)
        layout.addLayout(context_row)

        input_row = QHBoxLayout()
        input_row.setContentsMargins(0, 0, 0, 0)
        input_row.setSpacing(10)

        self.input = QLineEdit()
        self.input.setPlaceholderText(
            self._i18n.t("main.input.placeholder", display_name=self._character_display_name())
        )
        self.input.setAccessibleName(self._i18n.t("main.message_input"))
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
        self.voice_text.setStyleSheet("color:#374151; font-size:15px; font-weight:500; background:transparent;")
        self.voice_text.setMinimumWidth(120)
        self.voice_waveform = control_components.VoiceWaveform()
        self.voice_waveform.hide()
        voice_layout.addWidget(self.voice_dot)
        voice_layout.addWidget(self.voice_text, 0)
        voice_layout.addWidget(self.voice_waveform, 0)
        voice_layout.addStretch(1)
        self.input_stack.addWidget(self.voice_panel)
        self._set_voice_indicator(self._i18n.t("common.ready"), "idle")

        self.voice_button = control_components.IconButton("mic", self._i18n.t("main.voice.input"))
        self.voice_button.setCheckable(True)
        self.voice_button.clicked.connect(self._toggle_voice_input)

        self.attach_button = control_components.IconButton("camera", self._i18n.t("main.attach_files"))
        self.attach_button.clicked.connect(self._attach_files)

        self.stop_button = control_components.IconButton("stop", self._i18n.t("main.interrupt"))
        self.stop_button.clicked.connect(self._interrupt_turn)
        self.stop_button.setEnabled(False)
        self.stop_button.hide()

        self.send_button = control_components.SendButton(self._i18n.t("main.send"))
        self.send_button.clicked.connect(self._send_message)

        input_row.addWidget(self.input_stack, 1)
        input_row.addWidget(self.attach_button)
        input_row.addWidget(self.voice_button)
        input_row.addWidget(self.stop_button)
        input_row.addWidget(self.send_button)
        layout.addLayout(input_row)
        self._refresh_interaction_mode()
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
        if self._attachment_thread is not None:
            return
        files, _ = QFileDialog.getOpenFileNames(
            self,
            self._i18n.t("main.attach_files"),
            str(Path.home()),
        )
        if not files:
            return
        self._attachment_generation += 1
        thread = control_components.AttachmentStagingThread(
            files=files,
            workspace_root=self._runtime.config.agent.workspace_root,
            generation=self._attachment_generation,
        )
        self._attachment_thread = thread
        thread.finished.connect(self._handle_attachment_staged)
        thread.finished.connect(thread.deleteLater)
        self._refresh_interaction_mode()
        self._sync_provider_config_buttons()
        self._set_status(self._i18n.t("main.attach_staging"), "thinking")
        thread.start()

    def _handle_attachment_staged(self) -> None:
        sender = self.sender()
        if not isinstance(sender, control_components.AttachmentStagingThread):
            return
        if self._attachment_thread is not sender or sender.generation != self._attachment_generation:
            return
        self._attachment_thread = None
        self._refresh_interaction_mode()
        self._sync_provider_config_buttons()
        if sender.cancelled:
            if not self._turn_running:
                self._set_status(self._i18n.t("common.ready"), "idle")
            return
        if sender.error:
            QMessageBox.warning(
                self,
                self._i18n.t("main.attach_files"),
                self._i18n.t("main.attach_failed", reason=sender.error),
            )
            if not self._turn_running:
                self._set_status(self._i18n.t("common.ready"), "idle")
            return
        self.input.setText(
            attachments.merge_input_with_uploads(self.input.text(), sender.rel_paths, self._i18n)
        )
        self.input.setFocus()
        self._update_send_button_state()
        if not self._turn_running:
            self._set_status(self._i18n.t("common.ready"), "idle")

    def _submit_text(self, text: str, *, queue_if_busy: bool = False) -> None:
        if self._turn_thread is not None and self._turn_thread.isRunning():
            if queue_if_busy:
                self._pending_voice_text = text
                self._set_status(self._i18n.t("main.transcribed_waiting"), "thinking")
            else:
                self.input.setText(text)
            return
        self._set_turn_running(True)
        self._turn_thread = control_components.TurnThread(runtime=self._runtime, text=text)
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
        self._refresh_interaction_mode()
        self.stop_button.setEnabled(running)
        self.stop_button.setVisible(running)
        self._sync_provider_config_buttons()
        if running:
            self._set_status(self._i18n.t("main.generating"), "thinking")

    def _sync_provider_config_buttons(self) -> None:
        enabled = (
            not self._turn_running
            and self._voice_thread is None
            and self._attachment_thread is None
        )
        for name in ("connections", "settings"):
            button = getattr(self, "_toolbar_buttons", {}).get(name)
            if button is not None:
                button.setEnabled(enabled)

    def _update_send_button_state(self) -> None:
        if self._turn_running:
            self.send_button.setEnabled(False)
            self.send_button.setCursor(Qt.CursorShape.ArrowCursor)
            return
        if hasattr(self, "input_stack") and self.input_stack.currentWidget() is getattr(self, "voice_panel", None):
            self.send_button.setEnabled(True)
            self.send_button.setCursor(Qt.CursorShape.PointingHandCursor)
            return
        enabled = bool(self.input.text().strip())
        self.send_button.setEnabled(enabled)
        self.send_button.setCursor(
            Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor
        )

    def _interrupt_turn(self) -> None:
        if not self._turn_running:
            return
        self._runtime.interrupt()
        self.stop_button.setEnabled(False)
        self._set_status(self._i18n.t("main.stopping"), "stopping")

    def _toggle_voice_input(self) -> None:
        if self._voice_thread is not None:
            self._stop_voice_input()
            return
        self._start_voice_input()

    def _start_voice_input(self) -> None:
        if self._voice_thread is not None:
            return
        thread = control_components.VoiceInputThread(runtime=self._runtime)
        self._voice_thread = thread
        thread.set_input_suppressed(self._voice_input_suppressed)
        thread.transcript_ready.connect(self._handle_voice_transcript)
        thread.status_changed.connect(self._handle_voice_status)
        thread.error_text.connect(self._handle_voice_error)
        thread.finished.connect(lambda thread=thread: self._clear_voice_thread(thread))
        thread.finished.connect(thread.deleteLater)
        thread.start()
        self._sync_provider_config_buttons()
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
        if self._voice_thread.stop_requested():
            return
        self.voice_button.setEnabled(False)
        self._voice_thread.requestInterruption()
        self._runtime.cancel_stt()
        self._set_voice_indicator(self._i18n.t("main.stopping_voice"), "thinking")
        self._set_status(self._i18n.t("main.stopping_voice"), "stopping")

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

    def _clear_voice_thread(self, thread: control_components.VoiceInputThread | None = None) -> None:
        if thread is not None and self._voice_thread is not thread:
            return
        self._voice_thread = None
        self._sync_provider_config_buttons()
        self.voice_button.setEnabled(True)
        self.voice_button.setChecked(False)
        self.voice_button.set_icon_name("mic")
        self.input_stack.setCurrentWidget(self.input)
        self.voice_waveform.set_active(False)
        self._voice_input_suppressed = False
        self._voice_guard_timer.stop()
        self.input.setFocus(Qt.FocusReason.OtherFocusReason)
        self._update_send_button_state()
        self._runtime.return_avatar_idle()
        self._set_status(self._i18n.t("main.voice_closed"), "idle")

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
        replace_last_assistant: bool = False,
    ) -> None:
        if not content and not replace_last_assistant:
            return
        self._show_chat_panel()
        if replace_last_assistant:
            if self._messages and self._messages[-1]["role"] == "assistant":
                self._messages[-1]["content"] = content
            else:
                self._messages.append({"speaker": speaker, "content": content, "role": role})
        else:
            self._messages.append({"speaker": speaker, "content": content, "role": role})
        if len(self._messages) > MAX_CHAT_MESSAGES:
            del self._messages[: len(self._messages) - MAX_CHAT_MESSAGES]
        self._render_messages()
        self.chat.verticalScrollBar().setValue(self.chat.verticalScrollBar().maximum())

    def _render_messages(self) -> None:
        blocks: list[str] = []
        for message in self._messages:
            role = message["role"]
            speaker = escape(message["speaker"])
            content = escape(message["content"]).replace("\n", "<br>")
            if role == "system":
                color = "#b91c1c"
                background = "rgba(254, 226, 226, 0.72)"
            elif role == "agent_plan":
                color = "#075985"
                background = "rgba(224, 242, 254, 0.78)"
            elif role == "agent_boundary":
                color = "#6d28d9"
                background = "rgba(237, 233, 254, 0.78)"
            elif role == "user":
                color = "#4338ca"
                background = "rgba(224, 231, 255, 0.86)"
            else:
                color = "#374151"
                background = "rgba(255, 255, 255, 0.72)"
            alignment = "right" if role == "user" else "left"
            blocks.append(
                f'<div align="{alignment}" style="margin:8px 0 12px 0;">'
                f'<div style="color:{color}; font-size:12px; font-weight:700; '
                f'margin-bottom:3px;">{speaker}:</div>'
                f'<span style="color:{color}; background:{background}; font-size:16px; '
                f'line-height:1.65; white-space:pre-wrap; padding:6px 9px;">{content}</span>'
                "</div>"
            )
        self.chat.setHtml(
            "<html><body style='font-family:Microsoft YaHei, Segoe UI; margin:0;'>" + "".join(blocks) + "</body></html>"
        )
        self._resize_chat_panel()

    def _resize_chat_panel(self) -> None:
        document = self.chat.document()
        document.setTextWidth(max(1, self.chat.viewport().width() - 8))
        height = int(document.size().height()) + 30
        available_height = max(120, min(320, int(self.height() * 0.38)))
        self.chat_panel.setFixedHeight(max(84, min(available_height, height)))

    def _set_status(self, text: str, status: str) -> None:
        label = text.strip() or self._i18n.t("common.ready")
        self.status_label.setText(label[:18])
        self.status_label.setToolTip(label)
        if status == "idle":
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
            "stopping": ("#b45309", "rgba(254, 243, 199, 210)", "rgba(245, 158, 11, 145)"),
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

    def _refresh_interaction_mode(self) -> None:
        agent_enabled = str(self._runtime.config.agent.mode).strip().lower() == "agent"
        if agent_enabled:
            label = self._i18n.t("main.mode.agent")
            tooltip = self._i18n.t("main.mode.agent.tooltip")
            foreground = "#0369a1"
            background = "rgba(224, 242, 254, 205)"
            border = "rgba(56, 189, 248, 135)"
            attach_tooltip = self._i18n.t("main.attach_files")
        else:
            label = self._i18n.t("main.mode.chat")
            tooltip = self._i18n.t("main.mode.chat.tooltip")
            foreground = "#4b5563"
            background = "rgba(255, 255, 255, 160)"
            border = "rgba(148, 163, 184, 110)"
            attach_tooltip = self._i18n.t("main.attach_agent_only")
        self.mode_label.setText(label)
        self.mode_label.setToolTip(tooltip)
        self.mode_label.setStyleSheet(
            f"""
            QLabel#modePill {{
                color: {foreground};
                background: {background};
                border: 1px solid {border};
                border-radius: 11px;
                font-size: 12px;
                font-weight: 700;
                padding: 0 9px;
            }}
            """
        )
        self.attach_button.setEnabled(
            agent_enabled
            and not self._turn_running
            and self._attachment_thread is None
        )
        self.attach_button.setToolTip(attach_tooltip)
        self.attach_button.setAccessibleName(self._i18n.t("main.attach_files"))
        self.attach_button.setAccessibleDescription(attach_tooltip)
        self.attach_button.setCursor(
            Qt.CursorShape.PointingHandCursor
            if self.attach_button.isEnabled()
            else Qt.CursorShape.ArrowCursor
        )

    def _sync_responsive_layout(self) -> None:
        compact = self.width() < 900 or self.height() < 720
        panel_width = max(360, min(820, self.centralWidget().width() - 56))
        self.unified_panel.setMinimumWidth(panel_width)
        direction = (
            QBoxLayout.Direction.LeftToRight
            if compact
            else QBoxLayout.Direction.TopToBottom
        )
        if self._toolbar_layout.direction() != direction:
            self._toolbar_layout.setDirection(direction)
        if compact:
            self._toolbar_layout.setContentsMargins(0, 4, 4, 0)
            self._toolbar_layout.setSpacing(8)
        else:
            self._toolbar_layout.setContentsMargins(0, 28, 20, 0)
            self._toolbar_layout.setSpacing(15)
        if hasattr(self, "chat_panel") and self.chat_panel.isVisible():
            self._resize_chat_panel()

    def _character_display_name(self) -> str:
        return self._avatar_playback.display_name

    def _apply_language(self) -> None:
        self.setWindowTitle(self._runtime.config.app.name)
        self.input.setPlaceholderText(
            self._i18n.t("main.input.placeholder", display_name=self._character_display_name())
        )
        self.input.setAccessibleName(self._i18n.t("main.message_input"))
        self.chat.setAccessibleName(self._i18n.t("main.conversation"))
        self.mode_label.setAccessibleName(self._i18n.t("main.mode.indicator"))
        self.status_label.setAccessibleName(self._i18n.t("common.status"))
        self.voice_button.setToolTip(self._i18n.t("main.voice.input"))
        self.voice_button.setAccessibleName(self._i18n.t("main.voice.input"))
        self.stop_button.setToolTip(self._i18n.t("main.interrupt"))
        self.stop_button.setAccessibleName(self._i18n.t("main.interrupt"))
        self.send_button.setToolTip(self._i18n.t("main.send"))
        self.send_button.setAccessibleName(self._i18n.t("main.send"))
        self._refresh_interaction_mode()
        buttons = getattr(self, "_toolbar_buttons", {})
        if buttons:
            buttons["connections"].setToolTip(self._i18n.t("main.ai_connections"))
            buttons["connections"].setAccessibleName(self._i18n.t("main.ai_connections"))
            buttons["memory"].setToolTip(self._i18n.t("main.memory"))
            buttons["memory"].setAccessibleName(self._i18n.t("main.memory"))
            buttons["state"].setToolTip(self._i18n.t("main.turn_state"))
            buttons["state"].setAccessibleName(self._i18n.t("main.turn_state"))
            buttons["settings"].setToolTip(self._i18n.t("main.settings"))
            buttons["settings"].setAccessibleName(self._i18n.t("main.settings"))
            buttons["motion"].setToolTip(self._i18n.t("main.motion"))
            buttons["motion"].setAccessibleName(self._i18n.t("main.motion"))
        if self.motion_panel is not None:
            was_visible = self.motion_panel.isVisible()
            self.motion_panel.setParent(None)
            self.motion_panel.deleteLater()
            self.motion_panel = control_components.MotionTesterPanel(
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
        self._capability_generation += 1
        if self._capability_thread is not None:
            self._capability_refresh_pending = True
            return
        self._start_capability_probe(self._capability_generation)

    def _start_capability_probe(self, generation: int) -> None:
        engine = str(self._runtime.config.agent.engine)
        thread = control_components.AgentCapabilityThread(
            runtime=self._runtime,
            generation=generation,
            engine=engine,
        )
        self._capability_thread = thread
        self._capability_refresh_pending = False
        thread.snapshot_ready.connect(self._handle_capability_snapshot)
        thread.finished.connect(lambda thread=thread: self._clear_capability_thread(thread))
        thread.start()

    def _handle_capability_snapshot(
        self,
        generation: int,
        engine: str,
        snapshot: object,
    ) -> None:
        if generation != self._capability_generation:
            return
        if engine != str(self._runtime.config.agent.engine):
            return
        if not isinstance(snapshot, dict):
            return
        status = snapshot
        agent_status = status.get("agent")
        if not isinstance(agent_status, dict):
            return
        if str(agent_status.get("engine") or "") == "local_tools":
            return
        if bool(agent_status.get("available")):
            return
        message = presentation.agent_capability_status_text(agent_status, self._i18n)
        if message:
            self._append_message(self._i18n.t("main.system"), message, role="system")

    def _clear_capability_thread(self, thread: control_components.AgentCapabilityThread) -> None:
        if self._capability_thread is not thread:
            return
        self._capability_thread = None
        thread.deleteLater()
        if self._capability_refresh_pending:
            self._start_capability_probe(self._capability_generation)

    def _position_startup_status(self) -> None:
        parent = self.startup_status.parentWidget()
        if parent is None:
            return
        width = min(
            self.startup_status.maximumWidth(), max(self.startup_status.minimumWidth(), int(parent.width() * 0.36))
        )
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
        dialog = control_components.TurnStateDialog(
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
        entry = presentation.normalized_turn_state_entry(self._current_turn_state)
        if not entry:
            return
        self._turn_state_history.append(entry)
        self._turn_state_history = self._turn_state_history[-8:]
        self._current_turn_state = {}

    def _turn_state_history_for_display(self) -> list[dict[str, object]]:
        history = list(self._turn_state_history)
        current = presentation.normalized_turn_state_entry(self._current_turn_state)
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
        try:
            path = self._runtime.apply_config_patch(patch, persist=True)
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, self._i18n.t("settings.title"), str(exc))
            return
        if self._runtime.config.config_recovery.recovered:
            self._runtime.clear_config_recovery_status()
        self._i18n = translator(self._runtime.config.app.language)
        self._apply_language()
        self.stage.set_background_image(self._runtime.config.desktop.background_image)
        self._refresh_capabilities()
        QMessageBox.information(
            self,
            self._i18n.t("settings.title"),
            self._i18n.t("settings.saved", path=path or ""),
        )

    def _show_ai_connections(self) -> None:
        dialog = AiConnectionsDialog(
            config=self._runtime.config,
            parent=self,
        )
        dialog.settings_saved.connect(self._apply_settings_patch)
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

    def _placeholder_avatar_pixmap(self, display_name: str, motion: str) -> QPixmap:
        pixmap = QPixmap(420, 560)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(255, 255, 255, 64))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(56, 60, 308, 420, 28, 28)
        painter.setPen(QColor("#9ca3af"))
        painter.setFont(QFont("Arial", 18))
        painter.drawText(72, 235, 276, 34, Qt.AlignmentFlag.AlignCenter, display_name)
        painter.setFont(QFont("Arial", 13))
        painter.drawText(72, 274, 276, 28, Qt.AlignmentFlag.AlignCenter, motion)
        painter.end()
        return pixmap
