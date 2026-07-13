from __future__ import annotations

import json
import logging
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from PySide6.QtCore import Property, QObject, QThreadPool, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog

from lumina_lite.avatar.manifest import load_avatar_manifest
from lumina_lite.avatar.registry import list_avatar_characters, resolve_avatar_manifest_path
from lumina_lite.companion.events import EventType, RuntimeEvent
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.config.ai_connections import (
    profile_supports_cli,
    provider_definitions,
    resolve_profile,
)
from lumina_lite.config.cli_catalog import (
    cli_auth_snapshot,
    cli_definitions,
    cli_snapshot,
    get_cli_definition,
    install_cli,
    permission_mode_options,
)
from lumina_lite.config.defaults import DEFAULT_SYSTEM_PROMPT
from lumina_lite.config.models import ModelProviderProfile
from lumina_lite.desktop import attachments, presentation
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.config_recovery import config_recovery_location, config_recovery_text
from lumina_lite.desktop.event_bridge import QtEventBridge
from lumina_lite.desktop.i18n import translator
from lumina_lite.desktop.memory_presentation import (
    format_memory_item_detail,
    memory_item_preview,
    readable_memory_text,
)
from lumina_lite.desktop.workers import (
    AgentCapabilityThread,
    AttachmentStagingThread,
    TurnThread,
    VoiceInputThread,
    WorkTask,
    connection_test_work,
)
from lumina_lite.diagnostics import create_diagnostic_bundle, log_file_path
from lumina_lite.observability import new_trace_id, observability_scope
from lumina_lite.providers.stt.audio_capture import list_input_devices
from lumina_lite.providers.tts.voice_catalog import tts_voice_options

HISTORY_PAGE_TURNS = 30
LOG_VIEW_TAIL_BYTES = 400_000
logger = logging.getLogger("lumina_lite.desktop.bridge")
SETTINGS_INTEGER_FIELDS: dict[str, tuple[str, ...]] = {
    "memory": ("recent_turn_limit",),
    "audio": ("frame_duration_ms", "vad_aggressiveness", "min_speech_frames"),
}
SETTINGS_FLOAT_FIELDS: dict[str, tuple[str, ...]] = {
    "audio": ("speech_start_threshold", "speech_end_threshold"),
    "agent": ("command_timeout_seconds",),
}
MOTION_PRESENTATION: dict[str, tuple[str, str]] = {
    "idle": ("Idle", "\uE10C"),
    "speaking": ("Speaking", "\uE720"),
    "listening": ("Listening", "\uE8F4"),
    "thinking": ("Thinking", "\uE945"),
    "happy": ("Happy", "\uE170"),
    "sad": ("Sad", "\uE11A"),
    "sleepy": ("Sleepy", "\uE708"),
    "wave": ("Wave", "\uE8FB"),
}


def agent_artifact_folder_from_link(link: str, workspace_root: str | Path) -> Path | None:
    parsed = urlparse(str(link or ""))
    if parsed.scheme != "lumina-folder":
        return None
    values = parse_qs(parsed.query).get("path", [])
    if not values or not values[0].strip():
        return None
    root = Path(workspace_root).resolve()
    candidate = Path(values[0]).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    folder = candidate if candidate.is_dir() else candidate.parent
    return folder if folder.is_dir() else None


def normalize_settings_patch(patch: dict[str, object]) -> dict[str, object]:
    normalized: dict[str, object] = {}
    for section, raw_value in patch.items():
        if not isinstance(raw_value, dict):
            normalized[section] = raw_value
            continue
        values = dict(raw_value)
        for field in SETTINGS_INTEGER_FIELDS.get(section, ()):
            if field in values:
                values[field] = int(values[field])
        for field in SETTINGS_FLOAT_FIELDS.get(section, ()):
            if field in values:
                values[field] = float(values[field])
        normalized[section] = values
    return normalized


def mask_api_key(value: str) -> str:
    secret = str(value or "")
    if not secret:
        return ""
    if len(secret) <= 12:
        return "*" * len(secret)
    prefix = secret[:8]
    suffix = secret[-4:]
    hidden_count = max(8, min(24, len(secret) - len(prefix) - len(suffix)))
    return f"{prefix}{'*' * hidden_count}{suffix}"


def read_log_tail(path: str | Path, *, max_bytes: int = LOG_VIEW_TAIL_BYTES) -> str:
    target = Path(path)
    try:
        with target.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            omitted = max(0, size - max_bytes)
            handle.seek(omitted)
            content = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    if omitted:
        return f"… 已省略更早的 {omitted} 字节，完整内容请打开日志文件 …\n\n{content}"
    return content


def merge_provider_items(
    definitions: list[dict[str, object]],
    profiles: list[dict[str, object]],
) -> list[dict[str, object]]:
    profiles_by_provider: dict[str, list[dict[str, object]]] = {}
    for profile in profiles:
        provider_id = str(profile.get("provider_id") or "custom")
        profiles_by_provider.setdefault(provider_id, []).append(profile)
    merged: list[dict[str, object]] = []
    known_provider_ids: set[str] = set()
    for definition in definitions:
        provider_id = str(definition.get("provider_id") or "")
        known_provider_ids.add(provider_id)
        saved = profiles_by_provider.get(provider_id, [])
        merged.extend(saved or [definition])
    for profile in profiles:
        if str(profile.get("provider_id") or "custom") not in known_provider_ids:
            merged.append(profile)
    return merged


class QmlBridge(QObject):
    messagesChanged = Signal()
    uiChanged = Signal()
    avatarFrameChanged = Signal()
    avatarMetadataChanged = Signal()
    historyChanged = Signal()
    memoryChanged = Signal()
    turnStateChanged = Signal()
    logChanged = Signal()
    toastChanged = Signal()
    permissionChanged = Signal()
    agentTasksChanged = Signal()
    languageChanged = Signal()
    windowActionRequested = Signal(str)
    composerInsertRequested = Signal(str)
    connectionTestFinished = Signal(bool, str)
    cliInstallFinished = Signal(str, bool, str)
    settingsSaved = Signal(str)
    settingsOptionsChanged = Signal()

    def __init__(
        self,
        *,
        runtime: CompanionRuntime,
        playback: AvatarPlaybackController,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._playback = playback
        self._i18n = translator(runtime.config.app.language)
        self._event_bridge = QtEventBridge(self)
        self._event_bridge.event_received.connect(self.handle_event)
        self._messages: list[dict[str, str]] = []
        self._assistant_text = ""
        self._status_text = self._i18n.t("common.ready")
        self._status_kind = "idle"
        self._turn_running = False
        self._voice_active = False
        self._voice_text = self._i18n.t("common.ready")
        self._avatar_source = ""
        self._avatar_motion = "idle"
        self._avatar_anchor_x = 0.5
        self._avatar_anchor_y = 1.0
        self._tested_motion = ""
        self._history_view_date = ""
        self._oldest_history_time = ""
        self._history_exhausted = False
        self._history_dates: list[str] = []
        self._memory_items: list[dict[str, str]] = []
        self._memory_snapshot: dict[str, str] = {}
        self._memory_refresh_generation = 0
        self._turn_state_history: list[dict[str, object]] = []
        self._current_turn_state: dict[str, object] = {}
        self._log_text = ""
        self._last_assessment_payload: dict[str, object] = {}
        self._last_context_pack_payload: dict[str, object] = {}
        self._toast: dict[str, str] = {}
        self._permission_prompt: dict[str, object] = {}
        self._agent_task_snapshots: dict[str, dict[str, object]] = {}
        self._turn_thread: TurnThread | None = None
        self._voice_thread: VoiceInputThread | None = None
        self._attachment_thread: AttachmentStagingThread | None = None
        self._attachment_generation = 0
        self._capability_thread: AgentCapabilityThread | None = None
        self._capability_generation = 0
        self._pending_voice_text = ""
        self._pending_voice_trace_id = ""
        self._voice_input_suppressed = False
        self._tasks: dict[str, WorkTask] = {}
        self._task_callbacks: dict[str, Any] = {}
        self._audio_devices: list[Any] = []
        self._tts_voice_options: dict[str, list[dict[str, str]]] = {}
        self._avatar_state_path = runtime.config.app.data_dir / "avatar_view_state.json"
        self._playback.frame_changed.connect(self._handle_avatar_frame)
        self._playback.metadata_changed.connect(self._handle_avatar_metadata)
        self._playback.motion_finished.connect(self._handle_motion_finished)
        self._load_initial_avatar_source()
        self._load_initial_history()
        self._start_task(
            "device-catalogs",
            self._load_device_catalogs,
            self._finish_device_catalogs,
        )
        self.refresh_memory()
        self._agent_task_timer = QTimer(self)
        self._agent_task_timer.setInterval(1000)
        self._agent_task_timer.timeout.connect(self._tick_agent_tasks)
        self._agent_task_timer.start()

    @Property(str, notify=uiChanged)
    def appName(self) -> str:
        return self._runtime.config.app.name

    @Property(str, notify=languageChanged)
    def language(self) -> str:
        return self._runtime.config.app.language

    @Property(str, notify=avatarMetadataChanged)
    def characterName(self) -> str:
        return self._playback.display_name

    @Property(str, notify=uiChanged)
    def backgroundSource(self) -> str:
        path = Path(self._runtime.config.desktop.background_image.strip())
        return QUrl.fromLocalFile(str(path)).toString() if path.is_file() else ""

    @Property(str, notify=avatarFrameChanged)
    def avatarSource(self) -> str:
        return self._avatar_source

    @Property(str, notify=avatarMetadataChanged)
    def avatarMotion(self) -> str:
        return self._avatar_motion

    @Property("QVariantList", notify=avatarMetadataChanged)  # type: ignore[arg-type]
    def motionOptions(self) -> list[dict[str, str]]:
        try:
            manifest = load_avatar_manifest(
                resolve_avatar_manifest_path(self._runtime.config.companion.character_id)
            )
        except (OSError, ValueError):
            return []
        options: list[dict[str, str]] = []
        for motion, spec in manifest.motions.items():
            has_frames = spec.path.is_dir() and any(
                path.is_file() and path.suffix.lower() in {".png", ".webp"}
                for path in spec.path.iterdir()
            )
            if not has_frames:
                continue
            label, glyph = MOTION_PRESENTATION.get(
                motion, (motion.replace("_", " ").title(), "\uE945")
            )
            options.append({"label": label, "motion": motion, "glyph": glyph})
        return options

    @Property(float, notify=avatarFrameChanged)
    def avatarAnchorX(self) -> float:
        return self._avatar_anchor_x

    @Property(float, notify=avatarFrameChanged)
    def avatarAnchorY(self) -> float:
        return self._avatar_anchor_y

    @Property("QVariantList", notify=messagesChanged)  # type: ignore[arg-type]
    def messages(self) -> list[dict[str, str]]:
        return list(self._messages)

    @Property(bool, notify=uiChanged)
    def turnRunning(self) -> bool:
        return self._turn_running

    @Property("QVariantList", notify=agentTasksChanged)  # type: ignore[arg-type]
    def activeAgentTasks(self) -> list[dict[str, object]]:
        values = [
            self._decorate_agent_task(item)
            for item in self._agent_task_snapshots.values()
            if str(item.get("status") or "")
            not in {"completed", "failed", "cancelled"}
        ]
        values.sort(key=lambda item: str(item.get("created_at") or ""))
        return values

    @Property(str, notify=uiChanged)
    def statusText(self) -> str:
        return self._status_text

    @Property(str, notify=uiChanged)
    def statusKind(self) -> str:
        return self._status_kind

    @Property(bool, notify=uiChanged)
    def agentMode(self) -> bool:
        return str(self._runtime.config.agent.mode).strip().lower() == "agent"

    @Property(bool, notify=uiChanged)
    def setupWizardRequired(self) -> bool:
        return not bool(self._runtime.config.app.setup_completed)

    @Slot(result=bool)
    def toggleTaskMode(self) -> bool:
        if self._turn_running:
            return False
        next_mode = "chat" if self.agentMode else "agent"
        return self.saveSettings({"agent": {"mode": next_mode}})

    @Property(bool, notify=uiChanged)
    def voiceActive(self) -> bool:
        return self._voice_active

    @Property(str, notify=uiChanged)
    def voiceText(self) -> str:
        return self._voice_text

    @Property(str, notify=historyChanged)
    def conversationTitle(self) -> str:
        return self._i18n.t("history.timeline.title", display_name=self.characterName)

    @Property(str, notify=historyChanged)
    def conversationSubtitle(self) -> str:
        if self._history_view_date:
            return self._i18n.t("history.timeline.viewing_date", date=self._history_view_date)
        return self._i18n.t("history.timeline.continuous")

    @Property(bool, notify=historyChanged)
    def viewingHistory(self) -> bool:
        return bool(self._history_view_date)

    @Property(bool, notify=historyChanged)
    def hasEarlierHistory(self) -> bool:
        return bool(self._oldest_history_time) and not self._history_exhausted

    @Property("QVariantList", notify=historyChanged)  # type: ignore[arg-type]
    def historyDates(self) -> list[str]:
        return list(self._history_dates)

    @Property("QVariantList", notify=memoryChanged)  # type: ignore[arg-type]
    def memoryItems(self) -> list[dict[str, str]]:
        return list(self._memory_items)

    @Property("QVariantMap", notify=memoryChanged)  # type: ignore[arg-type]
    def memorySnapshot(self) -> dict[str, str]:
        return dict(self._memory_snapshot)

    @Property(str, notify=turnStateChanged)
    def turnStateText(self) -> str:
        return presentation.turn_state_history_detail_text(
            self._turn_state_history_for_display(), self._i18n
        )

    @Property(str, notify=logChanged)
    def logText(self) -> str:
        return self._log_text

    @Property("QVariantMap", notify=toastChanged)  # type: ignore[arg-type]
    def toast(self) -> dict[str, str]:
        return dict(self._toast)

    @Property("QVariantMap", notify=permissionChanged)  # type: ignore[arg-type]
    def permissionPrompt(self) -> dict[str, object]:
        return dict(self._permission_prompt)

    @Slot(str, result=str)
    def tr(self, key: str) -> str:  # type: ignore[override]
        return self._i18n.t(key)

    @Slot(str, result=str)
    def maskSecret(self, value: str) -> str:
        return mask_api_key(value)

    @Slot(str, result=bool)
    def openMessageLink(self, link: str) -> bool:
        folder = agent_artifact_folder_from_link(
            link,
            self._runtime.config.agent.workspace_root,
        )
        if folder is not None:
            return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))))
        parsed = urlparse(str(link or ""))
        if parsed.scheme in {"http", "https", "mailto"}:
            return bool(QDesktopServices.openUrl(QUrl(link)))
        return False

    @Slot(result=bool)
    def openLogFolder(self) -> bool:
        folder = log_file_path(self._runtime.config.app.data_dir).parent
        folder.mkdir(parents=True, exist_ok=True)
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))))

    @Slot()
    def refreshLogs(self) -> None:
        text = read_log_tail(log_file_path(self._runtime.config.app.data_dir))
        if text == self._log_text:
            return
        self._log_text = text
        self.logChanged.emit()

    @Slot(result=str)
    def exportDiagnosticBundle(self) -> str:
        if "diagnostic-export" in self._tasks:
            return ""

        def work() -> Path:
            with observability_scope(
                trace_id=new_trace_id("trace_diagnostic"),
                session_id=self._runtime.session_id,
                operation="diagnostic_export",
            ):
                return create_diagnostic_bundle(
                    data_dir=self._runtime.config.app.data_dir,
                    config=self._runtime.config,
                    config_path=self._runtime.config_path,
                    memory_root=self._runtime.config.memory.path,
                    runtime_snapshot=self._runtime.diagnostic_snapshot(),
                )

        self._start_task("diagnostic-export", work, self._finish_diagnostic_export)
        return ""

    @Slot(str, "QVariantMap", result=str)
    def trv(self, key: str, values: dict[str, object]) -> str:
        return self._i18n.t(key, **dict(values))

    @Slot(str)
    def windowAction(self, action: str) -> None:
        self.windowActionRequested.emit(action)

    @Slot(str, result=bool)
    def sendMessage(self, text: str) -> bool:
        message = text.strip()
        if not message or self._turn_running:
            return False
        return self._start_message_turn(message, parent_trace_id="")

    def _start_message_turn(self, message: str, *, parent_trace_id: str) -> bool:
        if self._history_view_date:
            self.showLatestHistory()
            self._show_toast("info", self._i18n.t("history.button"), "已切回最新对话，请再次发送。")
            return False
        self._set_turn_running(True)
        thread = TurnThread(
            runtime=self._runtime,
            text=message,
            parent_trace_id=parent_trace_id,
        )
        self._turn_thread = thread
        thread.completed.connect(self._handle_turn_thread_completed)
        thread.completed.connect(thread.deleteLater)
        thread.start()
        return True

    @Slot()
    def interruptTurn(self) -> None:
        if not self._turn_running:
            return
        self._runtime.interrupt()
        self._set_status(self._i18n.t("main.stopping"), "stopping")

    @Slot()
    def attachFiles(self) -> None:
        if not self.agentMode or self._turn_running or self._attachment_thread is not None:
            return
        files, _ = QFileDialog.getOpenFileNames(None, self._i18n.t("main.attach_files"))
        if not files:
            return
        self._attachment_generation += 1
        thread = AttachmentStagingThread(
            files=files,
            workspace_root=self._runtime.config.agent.workspace_root,
            generation=self._attachment_generation,
        )
        self._attachment_thread = thread
        thread.finished.connect(self._handle_attachment_finished)
        thread.finished.connect(thread.deleteLater)
        self._set_status(self._i18n.t("main.attach_staging"), "thinking")
        thread.start()

    @Slot()
    def toggleVoice(self) -> None:
        if self._voice_thread is None:
            self._start_voice_input()
        else:
            self._stop_voice_input()

    @Slot()
    def loadEarlierHistory(self) -> None:
        if (
            self._history_exhausted
            or not self._oldest_history_time
            or "history-earlier" in self._tasks
        ):
            return
        cursor = self._oldest_history_time
        self._start_task(
            "history-earlier",
            lambda: self._runtime.recent_history(HISTORY_PAGE_TURNS, before=cursor),
            lambda result: self._finish_earlier_history(cursor, result),
        )

    def _finish_earlier_history(self, cursor: str, result: object) -> None:
        if self._history_view_date or cursor != self._oldest_history_time:
            return
        turns = result if isinstance(result, list) else []
        if not turns:
            self._history_exhausted = True
            self.historyChanged.emit()
            return
        self._messages[0:0] = self._history_turn_messages(turns)
        self._oldest_history_time = str(turns[0].get("time") or self._oldest_history_time)
        self._history_exhausted = len(turns) < HISTORY_PAGE_TURNS
        self.messagesChanged.emit()
        self.historyChanged.emit()

    @Slot()
    def refreshHistoryDates(self) -> None:
        if "history-dates" not in self._tasks:
            self._start_task(
                "history-dates",
                self._runtime.history_dates,
                self._finish_history_dates,
            )

    @Slot(str)
    def showHistoryDate(self, day: str) -> None:
        token = f"history-date:{day}"
        if token not in self._tasks:
            self._start_task(
                token,
                lambda: self._runtime.history_for_date(day),
                lambda result: self._finish_history_date(day, result),
            )

    def _finish_history_date(self, day: str, result: object) -> None:
        turns = result if isinstance(result, list) else []
        if not turns:
            return
        self._history_view_date = day
        self._messages = self._history_turn_messages(turns)
        self._oldest_history_time = str(turns[0].get("time") or "")
        self._history_exhausted = False
        self.messagesChanged.emit()
        self.historyChanged.emit()

    @Slot()
    def showLatestHistory(self) -> None:
        self._load_initial_history()

    @Slot(result=bool)
    def clearConversationHistory(self) -> bool:
        if self._turn_running or "history-clear" in self._tasks:
            return False
        self._start_task(
            "history-clear",
            self._runtime.clear_conversation_history,
            self._finish_clear_history,
        )
        return True

    def _finish_clear_history(self, result: object) -> None:
        cleared_turns = int(str(result))
        self._messages = []
        self._history_view_date = ""
        self._oldest_history_time = ""
        self._history_exhausted = True
        self._history_dates = []
        self.messagesChanged.emit()
        self.historyChanged.emit()
        self._show_toast(
            "success",
            self._i18n.t("settings.clear_history"),
            self._i18n.t("settings.clear_history.success", count=cleared_turns),
        )

    @Slot(result="QVariantMap")
    def settingsSnapshot(self) -> dict[str, object]:
        config = self._runtime.config
        audio_devices = self._audio_devices
        audio_options = [
            {"label": self._i18n.t("settings.default_mic"), "value": ""}
        ]
        audio_options.extend(
            {
                "label": f"{device.name} · {device.hostapi} · #{device.index}",
                "value": device.device_id,
            }
            for device in audio_devices
        )
        configured_audio_device = config.audio.input_device_id.strip()
        if configured_audio_device and all(
            option["value"] != configured_audio_device for option in audio_options
        ):
            audio_options.append(
                {
                    "label": self._i18n.t(
                        "settings.device_missing", device=configured_audio_device
                    ),
                    "value": configured_audio_device,
                }
            )
        current_tts = config.providers.tts
        cli_definition = get_cli_definition(config.agent.cli_id)
        return {
            "app": {
                "name": config.app.name,
                "language": config.app.language,
                "dataDir": str(config.app.data_dir),
                "setupCompleted": config.app.setup_completed,
            },
            "desktop": {
                "backgroundImage": config.desktop.background_image,
                "avatarAlwaysOnTop": config.desktop.avatar_always_on_top,
            },
            "companion": {
                "characterId": config.companion.character_id,
                "displayName": config.companion.display_name,
                "userName": config.companion.user_name,
                "systemPrompt": config.companion.system_prompt.strip() or DEFAULT_SYSTEM_PROMPT,
            },
            "memory": {
                "path": str(config.memory.path),
                "recentTurnLimit": config.memory.recent_turn_limit,
            },
            "diagnostics": {
                "logPath": str(log_file_path(config.app.data_dir)),
            },
            "providers": asdict(config.providers),
            "audio": asdict(config.audio),
            "agent": {
                **asdict(config.agent),
                "workspace_root": str(config.agent.workspace_root),
                "cli_name": cli_definition.name if cli_definition is not None else config.agent.cli_id,
                "permission_options": permission_mode_options(
                    config.agent.cli_id, language=config.app.language
                ),
            },
            "characters": [asdict(item) | {"manifest_path": str(item.manifest_path)} for item in list_avatar_characters()],
            "ttsVoices": self._settings_voice_options(
                current_tts=current_tts,
                configured_voice=config.providers.tts_voice,
            ),
            "audioDevices": audio_options,
            "recovery": {
                "visible": config.config_recovery.recovered,
                "text": config_recovery_text(config, self._i18n) if config.config_recovery.recovered else "",
                "location": str(config_recovery_location(config) or ""),
            },
        }

    @Slot(result="QVariantMap")
    def setupDiagnosticSnapshot(self) -> dict[str, object]:
        setup = self._runtime.setup_snapshot()
        settings = self.settingsSnapshot()
        provider = self.providerSnapshot()
        raw_clis = provider.get("clis")
        clis = raw_clis if isinstance(raw_clis, list) else []
        selected_cli: dict[str, object] = next(
            (
                dict(item)
                for item in clis
                if isinstance(item, dict) and item.get("cli_id") == self._runtime.config.agent.cli_id
            ),
            {},
        )
        audio_devices = settings.get("audioDevices", [])
        actual_audio_devices = [
            item for item in audio_devices
            if isinstance(item, dict) and str(item.get("value") or "").strip()
        ] if isinstance(audio_devices, list) else []
        voices_by_provider = settings.get("ttsVoices", {})
        current_voices = (
            voices_by_provider.get(self._runtime.config.providers.tts, [])
            if isinstance(voices_by_provider, dict)
            else []
        )
        workspace_ok = bool(setup.get("workspace_exists")) or not bool(setup.get("workspace_required"))
        raw_chat = setup.get("chat_provider")
        raw_execution = setup.get("execution")
        chat: dict[str, object] = dict(raw_chat) if isinstance(raw_chat, dict) else {}
        execution: dict[str, object] = (
            dict(raw_execution) if isinstance(raw_execution, dict) else {}
        )
        account_auth = (
            cli_auth_snapshot(self._runtime.config.agent.cli_id)
            if bool(execution.get("required")) and self._runtime.config.agent.auth_mode == "account"
            else {"authenticated": bool(execution.get("configured")), "reason": "", "detail": ""}
        )
        cli_ok = bool(selected_cli.get("installed")) if bool(execution.get("required")) else True
        execution_ok = bool(execution.get("configured")) and bool(account_auth.get("authenticated"))
        return {
            "ready": bool(chat.get("configured")) and workspace_ok and execution_ok and cli_ok,
            "chat": chat,
            "execution": execution,
            "account_auth": account_auth,
            "workspace": setup.get("workspace", {}),
            "workspace_ok": workspace_ok,
            "selected_cli": selected_cli,
            "permission_mode": self._runtime.config.agent.permission_mode,
            "audio_device_count": len(actual_audio_devices),
            "selected_audio_device": self._runtime.config.audio.input_device_id or "auto",
            "tts_provider": self._runtime.config.providers.tts,
            "tts_voice": self._runtime.config.providers.tts_voice,
            "tts_voice_count": len(current_voices) if isinstance(current_voices, list) else 0,
            "stt_provider": self._runtime.config.providers.stt,
        }

    @Slot(result=bool)
    def completeSetupWizard(self) -> bool:
        if not self.saveSettings({"app": {"setup_completed": True}}):
            return False
        self.uiChanged.emit()
        return True

    @Slot(str, result=str)
    def chooseBackgroundImage(self, current_path: str = "") -> str:
        current = Path(current_path.strip()) if current_path.strip() else None
        initial = str(current.parent if current and current.parent.is_dir() else Path.home())
        selected, _filter = QFileDialog.getOpenFileName(
            None,
            self._i18n.t("settings.choose_background"),
            initial,
            "Images (*.png *.jpg *.jpeg *.webp *.bmp);;All files (*)",
        )
        return str(Path(selected).resolve()) if selected else ""

    @Slot("QVariantMap", result=bool)
    def saveSettings(self, values: dict[str, object]) -> bool:
        previous_language = self._runtime.config.app.language
        raw = dict(values)
        patch: dict[str, object] = {}
        for section in ("app", "desktop", "companion", "memory", "providers", "audio", "agent"):
            value = raw.get(section)
            if isinstance(value, dict):
                patch[section] = dict(value)
        try:
            patch = normalize_settings_patch(patch)
            path = self._runtime.apply_config_patch(patch, persist=True)
            if self._runtime.config.config_recovery.recovered:
                self._runtime.clear_config_recovery_status()
        except (OSError, RuntimeError, ValueError) as exc:
            logger.exception("SETTINGS SAVE FAILED")
            self._show_toast("error", self._i18n.t("settings.title"), str(exc))
            return False
        self._i18n = translator(self._runtime.config.app.language)
        if self._runtime.config.app.language != previous_language:
            self.languageChanged.emit()
        self.uiChanged.emit()
        self.historyChanged.emit()
        self.settingsSaved.emit(str(path or ""))
        self._refresh_capabilities()
        return True

    @Slot(result="QVariantMap")
    def providerSnapshot(self) -> dict[str, object]:
        config = self._runtime.config
        definitions = []
        for definition in provider_definitions():
            data = asdict(definition)
            data["profile_id"] = definition.profile_id
            definitions.append(data)
        profiles = []
        for profile in config.ai.profiles:
            data = asdict(profile)
            data["chat_supported"] = bool(profile.chat_endpoint and profile.chat_model)
            data["execution_supported"] = profile_supports_cli(profile, config.agent.cli_id)
            data["supported_cli_ids"] = [
                cli.cli_id
                for cli in cli_definitions()
                if profile_supports_cli(profile, cli.cli_id)
            ]
            profiles.append(data)
        return {
            "chatProfileId": config.ai.chat_profile_id,
            "executionProfileId": config.ai.execution_profile_id,
            "cliId": config.agent.cli_id,
            "authMode": config.agent.auth_mode,
            "permissionMode": config.agent.permission_mode,
            "definitions": definitions,
            "profiles": profiles,
            "connectionItems": merge_provider_items(definitions, profiles),
            "clis": [cli_snapshot(item) for item in cli_definitions()],
        }

    @Slot("QVariantMap", result=str)
    def saveProvider(self, raw_profile: dict[str, object]) -> str:
        raw = dict(raw_profile)
        profile_id = str(raw.get("profile_id") or "").strip()
        if not profile_id or profile_id.startswith("builtin:"):
            profile_id = f"profile_{uuid4().hex[:10]}"
        current = {item.profile_id: item for item in self._runtime.config.ai.profiles}
        try:
            profile = ModelProviderProfile(
                profile_id=profile_id,
                name=str(raw.get("name") or self._i18n.t("connections.unnamed_connection")).strip(),
                provider_id=str(raw.get("provider_id") or "custom"),
                api_key=str(raw.get("api_key") or ""),
                chat_endpoint=str(raw.get("chat_endpoint") or ""),
                chat_model=str(raw.get("chat_model") or ""),
                context_window_tokens=int(str(raw.get("context_window_tokens") or 16_384)),
                max_output_tokens=int(str(raw.get("max_output_tokens") or 2_048)),
                openai_base_url=str(raw.get("openai_base_url") or ""),
                anthropic_base_url=str(raw.get("anthropic_base_url") or ""),
                execution_model=str(raw.get("execution_model") or ""),
                heavy_model=str(raw.get("heavy_model") or ""),
                balanced_model=str(raw.get("balanced_model") or ""),
                light_model=str(raw.get("light_model") or ""),
                subagent_model=str(raw.get("subagent_model") or ""),
                effort_level=str(raw.get("effort_level") or ""),
            )
            current[profile_id] = profile
            ai_patch: dict[str, object] = {"profiles": tuple(current.values())}
            config = self._runtime.config
            if (
                config.agent.auth_mode == "api"
                and not config.ai.execution_profile_id
                and profile_supports_cli(profile, config.agent.cli_id)
            ):
                ai_patch["execution_profile_id"] = profile_id
            self._runtime.apply_config_patch(
                {"ai": ai_patch}, persist=True
            )
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            logger.exception("PROVIDER SAVE FAILED | profile_id=%s", profile_id)
            self._show_toast("error", self._i18n.t("connections.title"), str(exc))
            return ""
        return profile_id

    @Slot(str, result=bool)
    def deleteProvider(self, profile_id: str) -> bool:
        profiles = tuple(item for item in self._runtime.config.ai.profiles if item.profile_id != profile_id)
        if len(profiles) == len(self._runtime.config.ai.profiles):
            return False
        ai_patch: dict[str, object] = {"profiles": profiles}
        if self._runtime.config.ai.chat_profile_id == profile_id:
            ai_patch["chat_profile_id"] = "builtin:pollinations"
        if self._runtime.config.ai.execution_profile_id == profile_id:
            ai_patch["execution_profile_id"] = ""
        try:
            self._runtime.apply_config_patch({"ai": ai_patch}, persist=True)
        except (OSError, RuntimeError, ValueError) as exc:
            logger.exception("PROVIDER DELETE FAILED | profile_id=%s", profile_id)
            self._show_toast("error", self._i18n.t("connections.title"), str(exc))
            return False
        return True

    @Slot(str, str, result=bool)
    def saveModelBindings(self, chat_id: str, execution_id: str) -> bool:
        try:
            self._runtime.apply_config_patch(
                {"ai": {"chat_profile_id": chat_id, "execution_profile_id": execution_id}},
                persist=True,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            logger.exception("MODEL BINDING SAVE FAILED")
            self._show_toast("error", self._i18n.t("connections.title"), str(exc))
            return False
        self._refresh_capabilities()
        return True

    @Slot("QVariantMap")
    def testProvider(self, raw: dict[str, object]) -> None:
        token = f"connection:{uuid4().hex}"
        self._start_task(
            token,
            connection_test_work(
                endpoint=str(raw.get("chat_endpoint") or ""),
                api_key=str(raw.get("api_key") or ""),
                model=str(raw.get("chat_model") or ""),
            ),
            self._finish_connection_test,
        )

    @Slot()
    def testActiveChatConnection(self) -> None:
        profile = resolve_profile(self._runtime.config.ai, self._runtime.config.ai.chat_profile_id)
        if profile is None:
            self.connectionTestFinished.emit(False, "Chat profile was not found.")
            return
        token = f"setup-chat-test:{uuid4().hex}"
        self._start_task(
            token,
            connection_test_work(
                endpoint=profile.chat_endpoint,
                api_key=profile.api_key,
                model=profile.chat_model,
            ),
            self._finish_connection_test,
        )

    @Slot(str)
    def installCli(self, cli_id: str) -> None:
        token = f"cli-install:{cli_id}:{uuid4().hex}"

        def complete(result: object) -> None:
            data = result if isinstance(result, dict) else {}
            ok = bool(data.get("ok"))
            message = str(data.get("message") or "")
            self.cliInstallFinished.emit(cli_id, ok, message)
            self._show_toast("success" if ok else "error", "CLI", message)
            self._refresh_capabilities()

        self._start_task(token, lambda: install_cli(cli_id), complete)

    @Slot()
    def refreshMemory(self) -> None:
        self.refresh_memory()

    def refresh_memory(self) -> None:
        self._memory_refresh_generation += 1
        generation = self._memory_refresh_generation
        token = f"memory-refresh:{generation}:{uuid4().hex}"
        self._start_task(
            token,
            lambda: {
                "snapshot": self._runtime.memory_snapshot(),
                "items": self._runtime.memory_items(include_pending=True, include_archived=True),
            },
            lambda result, generation=generation: self._finish_memory_refresh(generation, result),
        )

    @Slot(str, str)
    def createMemory(self, category: str, content: str) -> None:
        text = content.strip()
        if not text:
            return
        self._memory_action(
            lambda: self._runtime.create_memory_item(category=category, content=text),
            lambda result: self._i18n.t("memory.written", memory_id=str(result or "")),
        )

    @Slot(str)
    def confirmMemory(self, memory_id: str) -> None:
        self._memory_action(
            lambda: self._require_memory_change(
                self._runtime.confirm_memory_item(memory_id), memory_id
            ),
            lambda _result: self._i18n.t("memory.confirmed", memory_id=memory_id),
        )

    @Slot(str)
    def archiveMemory(self, memory_id: str) -> None:
        self._memory_action(
            lambda: self._require_memory_change(
                self._runtime.archive_memory_item(memory_id), memory_id
            ),
            lambda _result: self._i18n.t("memory.archived", memory_id=memory_id),
        )

    @Slot(str, str)
    def updateMemory(self, memory_id: str, content: str) -> None:
        self._memory_action(
            lambda: self._require_memory_change(
                self._runtime.update_memory_item_content(memory_id, content.strip()), memory_id
            ),
            lambda _result: self._i18n.t("memory.updated", memory_id=memory_id),
        )

    @Slot()
    def confirmAllMemory(self) -> None:
        self._memory_action(
            self._runtime.confirm_pending_memory_items,
            lambda result: self._i18n.t("memory.confirmed_count", count=len(result) if isinstance(result, list) else 0),
        )

    @Slot()
    def archiveAllMemory(self) -> None:
        self._memory_action(
            self._runtime.archive_pending_memory_items,
            lambda result: self._i18n.t("memory.archived_count", count=len(result) if isinstance(result, list) else 0),
        )

    @Slot()
    def rebuildMemoryIndex(self) -> None:
        self._memory_action(
            self._runtime.rebuild_memory_index,
            lambda result: self._i18n.t("memory.rebuilt", count=int(result or 0)),
        )

    @Slot(str)
    def playMotion(self, motion: str) -> None:
        if self._turn_running:
            return
        self._tested_motion = ""
        if motion == "idle":
            self._runtime.return_avatar_idle()
        else:
            self._tested_motion = motion
            self._runtime.play_avatar_motion(motion, loop=False)

    @Slot(str)
    def answerPermission(self, value: str) -> None:
        question_id = str(self._permission_prompt.get("question_id") or "")
        self._permission_prompt = {}
        self.permissionChanged.emit()
        if question_id and not self._runtime.answer_agent_permission(question_id, value or "no"):
            self._show_toast("error", self._i18n.t("main.agent_permission.title"), self._i18n.t("main.agent_permission.expired"))

    @Slot(str, result=bool)
    def cancelAgentTask(self, task_id: str) -> bool:
        return self._runtime.cancel_agent_task(task_id)

    @Slot()
    def clearToast(self) -> None:
        if self._toast:
            self._toast = {}
            self.toastChanged.emit()

    @Slot(float, float, float)
    def saveAvatarView(self, offset_x: float, offset_y: float, scale: float) -> None:
        try:
            raw = json.loads(self._avatar_state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        raw[self._runtime.config.companion.character_id or "default"] = {
            "offset_x": offset_x,
            "offset_y": offset_y,
            "scale": scale,
        }
        try:
            self._avatar_state_path.parent.mkdir(parents=True, exist_ok=True)
            self._avatar_state_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            logger.exception("AVATAR VIEW STATE SAVE FAILED | path=%s", self._avatar_state_path)

    @Slot(result="QVariantMap")
    def avatarView(self) -> dict[str, float]:
        try:
            raw = json.loads(self._avatar_state_path.read_text(encoding="utf-8"))
            state = raw.get(self._runtime.config.companion.character_id or "default", {})
            if isinstance(state, dict):
                return {
                    "offset_x": float(state.get("offset_x", 0.0)),
                    "offset_y": float(state.get("offset_y", 0.0)),
                    "scale": float(state.get("scale", 1.0)),
                }
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            logger.exception("AVATAR VIEW STATE LOAD FAILED | path=%s", self._avatar_state_path)
        return {"offset_x": 0.0, "offset_y": 0.0, "scale": 1.0}

    def post_event(self, event: RuntimeEvent) -> None:
        self._event_bridge.post(event)

    def handle_event(self, event: RuntimeEvent) -> None:
        payload = event.payload
        if event.type is EventType.RUNTIME_READY:
            self._set_status(self._i18n.t("common.ready"), "idle")
            self._refresh_capabilities()
        elif event.type is EventType.TURN_REJECTED:
            rejected = str(payload.get("message") or "").strip()
            if rejected:
                self.composerInsertRequested.emit(rejected)
            busy = self._i18n.t("main.turn_busy")
            self._append_message(self._i18n.t("main.system"), busy, "system")
            self._set_status(busy, "thinking")
        elif event.type is EventType.SETUP_CHECK_COMPLETED:
            text = presentation.setup_check_text(payload, self._i18n)
            if text:
                self._append_message(self._i18n.t("main.system"), text, "system")
        elif event.type is EventType.CONFIG_RECOVERY_NOTICE:
            self._append_message(
                self._i18n.t("main.system"),
                presentation.config_recovery_notice_text(payload, self._i18n),
                "system",
            )
        elif event.type is EventType.TURN_STARTED:
            self._tested_motion = ""
            self._assistant_text = ""
            self._current_turn_state = {"assessment": {}, "context_packs": []}
            self._set_status(self._i18n.t("main.thinking"), "thinking")
        elif event.type is EventType.COMPANION_TURN_ASSESSED:
            self._last_assessment_payload = dict(payload)
            self._current_turn_state["assessment"] = dict(payload)
            self.turnStateChanged.emit()
        elif event.type is EventType.CONTEXT_PACK_BUILT:
            self._last_context_pack_payload = dict(payload)
            contexts = self._current_turn_state.setdefault("context_packs", [])
            if isinstance(contexts, list):
                contexts.append(dict(payload))
            self.turnStateChanged.emit()
        elif event.type is EventType.USER_MESSAGE_RECORDED:
            content = str(payload.get("content") or "")
            self._current_turn_state["user_message"] = content
            self._append_message(self._i18n.t("main.you"), content, "user")
        elif event.type is EventType.ASSISTANT_MESSAGE_STARTED:
            if str(payload.get("phase") or "") == "task_result" and self._history_view_date:
                self.showLatestHistory()
            self._append_message(cast(str, self.characterName), "", "assistant", state="typing")
        elif event.type is EventType.ASSISTANT_MESSAGE_DELTA:
            self._assistant_text = str(payload.get("content") or "")
            self._replace_last_assistant(self._assistant_text)
        elif event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            content = str(payload.get("content") or "")
            phase = str(payload.get("message_phase") or "final")
            task_id = str(payload.get("task_id") or "")
            if phase != "task_result":
                messages = self._current_turn_state.setdefault("assistant_messages", [])
                if isinstance(messages, list):
                    messages.append({"phase": phase, "content": content})
                self._current_turn_state["assistant_message"] = content
        elif event.type is EventType.AGENT_DECISION_MADE:
            decisions = self._current_turn_state.setdefault("agent_decisions", [])
            if isinstance(decisions, list):
                decisions.append(dict(payload))
        elif event.type is EventType.AGENT_TASK_STATUS_CHANGED:
            task_id = str(payload.get("task_id") or "")
            if task_id:
                self._agent_task_snapshots[task_id] = dict(payload)
                self.agentTasksChanged.emit()
            if (
                self._permission_prompt
                and str(self._permission_prompt.get("task_id") or "") == task_id
                and str(payload.get("status") or "") != "waiting_permission"
            ):
                self._permission_prompt = {}
                self.permissionChanged.emit()
        elif event.type is EventType.AGENT_CLI_PERMISSION_REQUIRED:
            self._permission_prompt = {
                "task_id": str(payload.get("task_id") or ""),
                "question_id": str(payload.get("question_id") or ""),
                "title": self._i18n.t("main.agent_permission.title"),
                "message": str(payload.get("text") or self._i18n.t("main.agent_permission.default_question")),
                "engine": str(payload.get("engine") or "Agent CLI"),
                "detail": str(payload.get("detail") or ""),
                "workspace_root": str(payload.get("workspace_root") or ""),
                "options": [
                    {"label": label, "value": value}
                    for label, value in presentation.agent_cli_permission_options(payload)
                ],
            }
            self.permissionChanged.emit()
        elif event.type is EventType.TURN_STATUS:
            status = str(payload.get("status") or "idle")
            message = str(payload.get("message") or "")
            self._set_status(self._runtime_status_text(message), status)
        elif event.type is EventType.TURN_FAILED:
            self._remove_pending_assistant()
            text = presentation.turn_failure_text(payload, self._i18n)
            self._append_message(self._i18n.t("main.system"), text, "system")
            self._set_status(presentation.turn_failure_status_text(payload, self._i18n), "error")
        elif event.type is EventType.TTS_STARTED:
            self._voice_input_suppressed = True
            if self._voice_thread is not None:
                self._voice_thread.set_input_suppressed(True)
            self._set_status(self._i18n.t("main.speaking"), "speaking")
        elif event.type is EventType.TTS_FINISHED:
            QTimer.singleShot(180, self._release_voice_guard)
        elif event.type is EventType.RUNTIME_ERROR:
            text = str(payload.get("message") or self._i18n.t("main.check_console"))
            self._append_message(self._i18n.t("main.system"), text, "system")
            self._show_toast("error", self._i18n.t("main.runtime_failed"), text)
        elif event.type in {
            EventType.MEMORY_ITEM_CREATED,
            EventType.MEMORY_ITEM_PENDING,
            EventType.MEMORY_ITEM_CONFIRMED,
            EventType.MEMORY_ITEM_UPDATED,
            EventType.MEMORY_ITEM_ARCHIVED,
        }:
            self.refresh_memory()
        elif event.type is EventType.TURN_FINISHED:
            self._remove_pending_assistant()
            self._record_turn_state_history()
            self._set_turn_running(False)

    def shutdown(self) -> None:
        self._runtime.cancel_audio()
        if self._voice_thread is not None:
            self._voice_thread.requestInterruption()
            self._voice_thread.wait(30_000)
            self._voice_thread = None
        if self._attachment_thread is not None:
            self._attachment_thread.requestInterruption()
            self._attachment_thread.wait()
            self._attachment_thread = None
        if self._turn_thread is not None and self._turn_thread.isRunning():
            self._runtime.interrupt()
            self._turn_thread.wait(30_000)
        self._turn_thread = None
        if self._capability_thread is not None and self._capability_thread.isRunning():
            self._capability_thread.wait(5_000)
        self._capability_thread = None
        QThreadPool.globalInstance().waitForDone(10_000)

    def _load_initial_avatar_source(self) -> None:
        try:
            manifest = load_avatar_manifest(
                resolve_avatar_manifest_path(self._runtime.config.companion.character_id)
            )
            spec = manifest.motions.get(manifest.default_motion)
            frames = sorted(spec.path.glob("*.webp")) if spec is not None and spec.path.is_dir() else []
            if not frames and manifest.fallback_image is not None:
                frames = [manifest.fallback_image]
            if frames:
                self._avatar_source = QUrl.fromLocalFile(str(frames[0])).toString()
                self._avatar_motion = manifest.default_motion
        except (OSError, ValueError):
            logger.exception("INITIAL AVATAR SOURCE LOAD FAILED")

    def _handle_avatar_frame(self, path: str, anchor_x: float, anchor_y: float) -> None:
        if path:
            self._avatar_source = QUrl.fromLocalFile(path).toString()
        self._avatar_anchor_x = anchor_x
        self._avatar_anchor_y = anchor_y
        self.avatarFrameChanged.emit()

    def _handle_avatar_metadata(self, display_name: str, motion: str) -> None:
        del display_name
        self._avatar_motion = motion
        self.avatarMetadataChanged.emit()

    def _handle_motion_finished(self, motion: str) -> None:
        if not self._tested_motion or motion != self._tested_motion:
            return
        self._tested_motion = ""
        self._runtime.return_avatar_idle()

    def _append_message(self, speaker: str, content: str, role: str, *, state: str = "") -> None:
        if not content and role != "assistant":
            return
        message = {
            "speaker": speaker,
            "content": content,
            "role": role,
            "time": datetime.now().isoformat(),
        }
        if state:
            message["state"] = state
        self._messages.append(message)
        self.messagesChanged.emit()

    def _replace_last_assistant(self, content: str) -> None:
        if not content:
            return
        for message in reversed(self._messages):
            if message.get("role") == "assistant" and message.get("state") == "typing":
                message["content"] = content
                message.pop("state", None)
                self.messagesChanged.emit()
                return
        if self._messages and self._messages[-1].get("role") == "assistant":
            self._messages[-1]["content"] = content
        else:
            self._append_message(cast(str, self.characterName), content, "assistant")
            return
        self.messagesChanged.emit()

    def _remove_pending_assistant(self) -> None:
        for index in range(len(self._messages) - 1, -1, -1):
            message = self._messages[index]
            if message.get("role") == "assistant" and message.get("state") == "typing":
                self._messages.pop(index)
                self.messagesChanged.emit()
                return

    def _load_initial_history(self) -> None:
        if "history-latest" in self._tasks:
            return
        self._start_task(
            "history-latest",
            lambda: self._runtime.recent_history(HISTORY_PAGE_TURNS),
            self._finish_initial_history,
        )

    def _finish_initial_history(self, result: object) -> None:
        turns = result if isinstance(result, list) else []
        self._history_view_date = ""
        self._messages = self._history_turn_messages(turns)
        self._oldest_history_time = str(turns[0].get("time") or "") if turns else ""
        self._history_exhausted = len(turns) < HISTORY_PAGE_TURNS
        self.messagesChanged.emit()
        self.historyChanged.emit()

    def _finish_history_dates(self, result: object) -> None:
        self._history_dates = [str(value) for value in result] if isinstance(result, list) else []
        self.historyChanged.emit()

    @staticmethod
    def _load_device_catalogs() -> dict[str, object]:
        try:
            audio_devices = list_input_devices()
        except Exception:
            logger.exception("AUDIO DEVICE ENUMERATION FAILED")
            audio_devices = []
        return {
            "audio_devices": audio_devices,
            "tts_voices": {
                provider_id: tts_voice_options(provider_id)
                for provider_id in ("none", "edge", "sapi")
            },
        }

    def _finish_device_catalogs(self, result: object) -> None:
        if not isinstance(result, dict):
            return
        audio_devices = result.get("audio_devices")
        voices = result.get("tts_voices")
        self._audio_devices = audio_devices if isinstance(audio_devices, list) else []
        self._tts_voice_options = voices if isinstance(voices, dict) else {}
        self.settingsOptionsChanged.emit()

    def _settings_voice_options(
        self,
        *,
        current_tts: str,
        configured_voice: str,
    ) -> dict[str, list[dict[str, str]]]:
        options = {
            provider_id: [dict(item) for item in self._tts_voice_options.get(provider_id, [])]
            for provider_id in ("none", "edge", "sapi")
        }
        configured = configured_voice.strip()
        current = options.setdefault(current_tts, [])
        if configured and all(item.get("value") != configured for item in current):
            current.append({"label": f"{configured}（当前配置）", "value": configured})
        return options

    def _finish_diagnostic_export(self, result: object) -> None:
        if not isinstance(result, Path):
            return
        self._show_toast(
            "success",
            self._i18n.t("main.logs.export"),
            self._i18n.t("main.logs.exported", path=str(result)),
        )
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(result.parent)))

    def _history_turn_messages(self, turns: list[dict[str, object]]) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = []
        for turn in turns:
            created_at = str(turn.get("time") or "")
            turn_id = str(turn.get("id") or "")
            user_message = str(turn.get("user_message") or "").strip()
            assistant_message = str(turn.get("assistant_message") or "").strip()
            if user_message:
                messages.append({"speaker": self._i18n.t("main.you"), "content": user_message, "role": "user", "time": created_at, "turn_id": turn_id})
            if assistant_message:
                messages.append({"speaker": cast(str, self.characterName), "content": assistant_message, "role": "assistant", "time": created_at, "turn_id": turn_id})
        return messages

    def _handle_turn_thread_completed(self) -> None:
        self._turn_thread = None
        self._set_turn_running(False)
        pending = self._pending_voice_text.strip()
        parent_trace_id = self._pending_voice_trace_id
        self._pending_voice_text = ""
        self._pending_voice_trace_id = ""
        if pending:
            QTimer.singleShot(
                0,
                lambda: self._start_message_turn(pending, parent_trace_id=parent_trace_id),
            )

    def _set_turn_running(self, running: bool) -> None:
        self._turn_running = running
        if running:
            self._set_status(self._i18n.t("main.generating"), "thinking")
        self.uiChanged.emit()

    def _handle_attachment_finished(self) -> None:
        thread = self._attachment_thread
        self._attachment_thread = None
        if thread is None or thread.generation != self._attachment_generation:
            return
        if thread.error:
            self._show_toast("error", self._i18n.t("main.attach_files"), self._i18n.t("main.attach_failed", reason=thread.error))
        elif not thread.cancelled:
            self.composerInsertRequested.emit(attachments.merge_input_with_uploads("", thread.rel_paths, self._i18n))
        if not self._turn_running:
            self._set_status(self._i18n.t("common.ready"), "idle")

    def _start_voice_input(self) -> None:
        thread = VoiceInputThread(runtime=self._runtime)
        self._voice_thread = thread
        thread.set_input_suppressed(self._voice_input_suppressed)
        thread.transcript_ready.connect(self._handle_voice_transcript)
        thread.status_changed.connect(self._handle_voice_status)
        thread.error_text.connect(self._handle_voice_error)
        thread.finished.connect(lambda: self._clear_voice_thread(thread))
        thread.finished.connect(thread.deleteLater)
        self._voice_active = True
        self._voice_text = self._i18n.t("main.waiting_voice")
        self.uiChanged.emit()
        thread.start()

    def _stop_voice_input(self) -> None:
        if self._voice_thread is None or self._voice_thread.stop_requested():
            return
        self._voice_thread.requestInterruption()
        self._runtime.cancel_stt()
        self._voice_text = self._i18n.t("main.stopping_voice")
        self._set_status(self._voice_text, "stopping")
        self.uiChanged.emit()

    def _handle_voice_transcript(self, text: str, trace_id: str) -> None:
        message = text.strip()
        if not message or self._voice_input_suppressed:
            return
        self._voice_text = message
        self.uiChanged.emit()
        if self._turn_running:
            self._pending_voice_text = message
            self._pending_voice_trace_id = trace_id
        else:
            QTimer.singleShot(
                300,
                lambda: self._start_message_turn(message, parent_trace_id=trace_id),
            )

    def _handle_voice_status(self, status: str) -> None:
        mapping = {
            "listening": ("main.listening", "listening"),
            "transcribing": ("main.transcribing", "thinking"),
            "loading_model": ("main.loading_model", "thinking"),
            "empty": ("main.empty_voice", "idle"),
            "idle": ("common.ready", "idle"),
        }
        key, kind = mapping.get(status, ("common.ready", "idle"))
        self._voice_text = self._i18n.t(key)
        self._set_status(self._voice_text, kind)
        self.uiChanged.emit()

    def _handle_voice_error(self, message: str) -> None:
        self._voice_text = message
        self._set_status(message, "error")
        self._show_toast("error", self._i18n.t("main.voice.input"), message)

    def _clear_voice_thread(self, thread: VoiceInputThread) -> None:
        if self._voice_thread is not thread:
            return
        self._voice_thread = None
        self._voice_active = False
        self._voice_input_suppressed = False
        self._runtime.return_avatar_idle()
        self._set_status(self._i18n.t("main.voice_closed"), "idle")
        self.uiChanged.emit()

    def _release_voice_guard(self) -> None:
        self._voice_input_suppressed = False
        if self._voice_thread is not None:
            self._voice_thread.set_input_suppressed(False)
        if not self._turn_running:
            self._set_status(self._i18n.t("common.ready"), "idle")

    def _set_status(self, text: str, kind: str) -> None:
        self._status_text = text.strip() or self._i18n.t("common.ready")
        self._status_kind = kind or "idle"
        self.uiChanged.emit()

    def _tick_agent_tasks(self) -> None:
        active = False
        for item in self._agent_task_snapshots.values():
            if str(item.get("status") or "") in {
                "queued",
                "running",
                "waiting_permission",
                "cancelling",
                "finalizing",
            }:
                item["elapsed_seconds"] = int(str(item.get("elapsed_seconds") or 0)) + 1
                active = True
        if active:
            self.agentTasksChanged.emit()

    def _decorate_agent_task(self, raw: dict[str, object]) -> dict[str, object]:
        item = dict(raw)
        status = str(item.get("status") or "")
        item["status_label"] = self._i18n.t(f"main.agent_task.status.{status}")
        elapsed = max(0, int(str(item.get("elapsed_seconds") or 0)))
        minutes, seconds = divmod(elapsed, 60)
        item["elapsed_text"] = f"{minutes}:{seconds:02d}"
        item["can_cancel"] = status in {
            "queued",
            "running",
            "waiting_permission",
            "finalizing",
        }
        return item

    def _runtime_status_text(self, text: str) -> str:
        return {
            "正在思考": self._i18n.t("main.thinking"),
            "已中断": self._i18n.t("main.interrupted"),
            "完成": self._i18n.t("main.finished"),
        }.get(text, text or self._i18n.t("common.ready"))

    def _show_toast(self, kind: str, title: str, message: str) -> None:
        self._toast = {"kind": kind, "title": title, "message": message}
        self.toastChanged.emit()

    def _start_task(self, token: str, work: Any, callback: Any) -> None:
        task = WorkTask(token, work)
        self._tasks[token] = task
        self._task_callbacks[token] = callback
        task.signals.completed.connect(self._handle_task_completed)
        QThreadPool.globalInstance().start(task)

    def _handle_task_completed(self, token: str, result: object, error: str) -> None:
        self._tasks.pop(token, None)
        callback = self._task_callbacks.pop(token, None)
        if error:
            self._show_toast("error", self._i18n.t("common.error"), error)
            return
        if callable(callback):
            callback(result)

    def _finish_connection_test(self, result: object) -> None:
        ok = bool(getattr(result, "ok", False))
        endpoint = str(getattr(result, "endpoint", ""))
        reason = str(getattr(result, "reason", "") or getattr(result, "status_code", ""))
        key = "connections.connection_ok" if ok else "connections.connection_failed"
        message = self._i18n.t(key, endpoint=endpoint, reason=reason)
        self.connectionTestFinished.emit(ok, message)
        self._show_toast("success" if ok else "error", self._i18n.t("connections.title"), message)

    def _finish_memory_refresh(self, generation: int, result: object) -> None:
        if generation != self._memory_refresh_generation:
            return
        if not isinstance(result, dict):
            return
        snapshot = result.get("snapshot")
        items = result.get("items")
        self._memory_snapshot = (
            {
                str(key): readable_memory_text(str(value or ""))
                for key, value in snapshot.items()
            }
            if isinstance(snapshot, dict)
            else {}
        )
        self._memory_items = [self._decorate_memory_item(item) for item in items if isinstance(item, dict)] if isinstance(items, list) else []
        self.memoryChanged.emit()

    def _decorate_memory_item(self, raw: dict[str, object]) -> dict[str, str]:
        item = {str(key): str(value or "") for key, value in raw.items()}
        category = item.get("category", "")
        status = item.get("status", "")
        item["category_label"] = self._i18n.t(f"main.memory.{category}") if category else ""
        item["status_label"] = {
            "active": self._i18n.t("memory.status_active"),
            "pending": self._i18n.t("memory.status_pending"),
            "archived": self._i18n.t("memory.status_archived"),
        }.get(status, status)
        item["display_time"] = item.get("updated_at") or item.get("created_at") or ""
        item["preview"] = memory_item_preview(item.get("content", ""))
        item["detail"] = format_memory_item_detail(item, self._i18n.t)
        return item

    def _memory_action(self, work: Any, success_message: Any) -> None:
        token = f"memory:{uuid4().hex}"

        def complete(result: object) -> None:
            message = success_message(result) if callable(success_message) else str(success_message)
            self._show_toast("success", self._i18n.t("memory.title"), message)
            self.refresh_memory()

        self._start_task(token, work, complete)

    @staticmethod
    def _require_memory_change(result: bool, memory_id: str) -> bool:
        if not result:
            raise RuntimeError(f"Memory item was not changed: {memory_id}")
        return True

    def _record_turn_state_history(self) -> None:
        entry = presentation.normalized_turn_state_entry(self._current_turn_state)
        if entry:
            self._turn_state_history.append(entry)
            self._turn_state_history = self._turn_state_history[-8:]
            self._current_turn_state = {}
            self.turnStateChanged.emit()

    def _turn_state_history_for_display(self) -> list[dict[str, object]]:
        history = list(self._turn_state_history)
        current = presentation.normalized_turn_state_entry(self._current_turn_state)
        if current:
            history.append(current)
        if history:
            return history[-8:]
        if self._last_assessment_payload or self._last_context_pack_payload:
            return [{
                "assessment": dict(self._last_assessment_payload),
                "context_packs": [dict(self._last_context_pack_payload)] if self._last_context_pack_payload else [],
            }]
        return []

    def _refresh_capabilities(self) -> None:
        if self._capability_thread is not None and self._capability_thread.isRunning():
            return
        self._capability_generation += 1
        cli_id = str(self._runtime.config.agent.cli_id)
        thread = AgentCapabilityThread(runtime=self._runtime, generation=self._capability_generation, engine=cli_id)
        self._capability_thread = thread
        thread.snapshot_ready.connect(self._handle_capability_snapshot)
        thread.finished.connect(lambda: self._clear_capability_thread(thread))
        thread.start()

    def _handle_capability_snapshot(self, generation: int, cli_id: str, snapshot: object) -> None:
        if generation != self._capability_generation or cli_id != str(self._runtime.config.agent.cli_id):
            return
        if not isinstance(snapshot, dict):
            return
        agent = snapshot.get("agent")
        if not isinstance(agent, dict) or bool(agent.get("available")):
            return
        message = presentation.agent_capability_status_text(agent, self._i18n)
        if message:
            self._append_message(self._i18n.t("main.system"), message, "system")

    def _clear_capability_thread(self, thread: AgentCapabilityThread) -> None:
        if self._capability_thread is thread:
            self._capability_thread = None
        thread.deleteLater()
