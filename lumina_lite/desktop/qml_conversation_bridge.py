from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot
from PySide6.QtWidgets import QFileDialog

from lumina_lite.companion.runtime_contracts import ConversationUiRuntimePort
from lumina_lite.companion.user_message import (
    USER_MESSAGE_CHARACTER_LIMIT,
    bound_user_message_for_composer,
    normalize_user_message,
    user_message_character_count,
)
from lumina_lite.contracts.events import EventType, RuntimeEvent, TurnStatusMessageCode
from lumina_lite.desktop import attachments, presentation
from lumina_lite.desktop.conversation_session_model import ConversationSessionModel
from lumina_lite.desktop.conversation_timeline import ConversationTimeline
from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
from lumina_lite.desktop.task_runner import DesktopTaskRunner, DesktopWorkLane
from lumina_lite.desktop.voice_input_controller import VoiceInputController
from lumina_lite.desktop.workers import AttachmentStagingThread, TurnThread
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport

logger = logging.getLogger("lumina_lite.desktop.conversation")
TURN_TERMINAL_EVENT_GRACE_MS = 500


class QmlConversationBridge(QObject):
    messagesChanged = Signal()
    uiChanged = Signal()
    historyChanged = Signal()
    historySearchChanged = Signal()
    composerInsertRequested = Signal(str)

    def __init__(
        self,
        *,
        runtime: ConversationUiRuntimePort,
        system: QmlSystemBridge,
        task_runner: DesktopTaskRunner,
        character_name: Callable[[], str],
        agent_mode: Callable[[], bool],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._system = system
        self._task_runner = task_runner
        self._character_name = character_name
        self._agent_mode = agent_mode
        self._session = ConversationSessionModel(system.i18n.t("common.ready"))
        self._turn_thread: TurnThread | None = None
        self._attachment_thread: AttachmentStagingThread | None = None
        self._timeline = ConversationTimeline(
            runtime=runtime,
            translator=lambda: system.i18n,
            character_name=character_name,
            turn_running=lambda: self._turn_running,
            is_task_running=task_runner.is_running,
            start_task=lambda token, work, complete: task_runner.start(
                token,
                work,
                complete,
                lane=DesktopWorkLane.IO,
            ),
            show_toast=system.show_toast,
            emit_messages_changed=self.messagesChanged.emit,
            emit_history_changed=self.historyChanged.emit,
        )
        self._history_search_results: list[dict[str, object]] = []
        self._history_search_query = ""
        self._history_search_filters: dict[str, str] = {}
        self._history_search_generation = 0
        self._voice_input = VoiceInputController(
            runtime=runtime,
            translator=lambda: system.i18n,
            turn_running=lambda: self._turn_running,
            start_message_turn=lambda message, trace_id: self._start_message_turn(
                message,
                parent_trace_id=trace_id,
            ),
            set_status=self._set_status,
            show_toast=system.show_toast,
            emit_ui_changed=self.uiChanged.emit,
        )
        self._timeline.load_latest()

    @property
    def turn_running(self) -> bool:
        return self._turn_running

    @Property("QVariantList", notify=messagesChanged)  # type: ignore[arg-type]
    def messages(self) -> list[dict[str, str]]:
        return self._timeline.messages

    @Property(bool, notify=uiChanged)
    def turnRunning(self) -> bool:
        return self._turn_running

    @Property(bool, notify=uiChanged)
    def chatAvailable(self) -> bool:
        return bool(self._chat_availability().get("available"))

    @Property(str, notify=uiChanged)
    def chatUnavailableText(self) -> str:
        return self._chat_unavailable_text()

    def _chat_unavailable_text(self) -> str:
        status = self._chat_availability()
        reason_code = str(status.get("reason_code") or "")
        if reason_code == "connection_not_verified":
            return self._system.i18n.t("main.chat_unavailable.not_verified")
        if reason_code == "test_provider_disabled":
            return self._system.i18n.t("main.chat_unavailable.test_provider")
        return self._system.i18n.t("main.chat_unavailable.not_configured")

    @Property(int, constant=True)
    def messageCharacterLimit(self) -> int:
        return USER_MESSAGE_CHARACTER_LIMIT

    @Slot(str, result=int)
    def messageCharacterCount(self, text: str) -> int:
        return user_message_character_count(text)

    @Slot(str, result=str)
    def boundMessageForComposer(self, text: str) -> str:
        return bound_user_message_for_composer(text)

    @Property(str, notify=uiChanged)
    def statusText(self) -> str:
        return self._status_text

    @Property(str, notify=uiChanged)
    def statusKind(self) -> str:
        return self._status_kind

    @Property(bool, notify=uiChanged)
    def voiceActive(self) -> bool:
        return self._voice_input.active

    @Property(str, notify=uiChanged)
    def voiceText(self) -> str:
        return self._voice_input.text

    @Property(bool, notify=uiChanged)
    def speechActive(self) -> bool:
        return self._tts_active

    @Property(bool, notify=uiChanged)
    def attachmentBusy(self) -> bool:
        return self._attachment_thread is not None

    @Property(bool, notify=uiChanged)
    def attachmentCancelling(self) -> bool:
        return bool(self._attachment_thread is not None and self._attachment_thread.stop_requested())

    @Property(str, notify=historyChanged)
    def conversationTitle(self) -> str:
        return self._system.i18n.t(
            "history.timeline.title",
            display_name=self._character_name(),
        )

    @Property(str, notify=historyChanged)
    def conversationSubtitle(self) -> str:
        if self._timeline.view_date:
            return self._system.i18n.t(
                "history.timeline.viewing_date",
                date=self._timeline.view_date,
            )
        return self._system.i18n.t("history.timeline.continuous")

    @Property(bool, notify=historyChanged)
    def viewingHistory(self) -> bool:
        return self._timeline.viewing_history

    @Property(bool, notify=historyChanged)
    def hasEarlierHistory(self) -> bool:
        return self._timeline.has_earlier_history

    @Property("QVariantList", notify=historyChanged)  # type: ignore[arg-type]
    def historyDates(self) -> list[str]:
        return self._timeline.history_dates

    @Property("QVariantList", notify=historySearchChanged)  # type: ignore[arg-type]
    def historySearchResults(self) -> list[dict[str, object]]:
        return [dict(item) for item in self._history_search_results]

    @Property(str, notify=historySearchChanged)
    def historySearchQuery(self) -> str:
        return self._history_search_query

    @Property(bool, notify=historySearchChanged)
    def historySearchActive(self) -> bool:
        return bool(self._history_search_query or self._history_search_filters)

    @Property("QVariantList", notify=historySearchChanged)  # type: ignore[arg-type]
    def historyWorkspaceOptions(self) -> list[dict[str, str]]:
        roots: list[dict[str, str]] = [
            {"label": self._system.i18n.t("history.filter.workspace.all"), "value": ""}
        ]
        seen: set[str] = set()
        current = str(self._runtime.config.agent.workspace_root)
        if current:
            roots.append({"label": current, "value": current})
            seen.add(current.casefold())
        snapshot_method = getattr(self._runtime, "workspace_profiles_snapshot", None)
        snapshot = snapshot_method() if callable(snapshot_method) else {}
        raw_profiles = snapshot.get("profiles") if isinstance(snapshot, dict) else []
        for item in raw_profiles if isinstance(raw_profiles, list) else []:
            if not isinstance(item, dict):
                continue
            value = str(item.get("workspace_root") or "")
            if not value or value.casefold() in seen:
                continue
            seen.add(value.casefold())
            roots.append({"label": str(item.get("name") or value), "value": value})
        return roots

    @Slot(str, result=bool)
    def sendMessage(self, text: str) -> bool:
        return self._start_message_turn(text, parent_trace_id="")

    @Slot()
    def interruptTurn(self) -> None:
        if not self._turn_running:
            return
        self._runtime.interrupt()
        self._set_status(self._system.i18n.t("main.stopping"), "stopping")

    @Slot()
    def attachFiles(self) -> None:
        if (
            self._shutdown_requested
            or not self._agent_mode()
            or self._turn_running
            or self._attachment_thread is not None
        ):
            return
        files, _ = QFileDialog.getOpenFileNames(
            None,
            self._system.i18n.t("main.attach_files"),
        )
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
        self._set_status(self._system.i18n.t("main.attach_staging"), "thinking")
        thread.start()
        self.uiChanged.emit()

    @Slot(result=bool)
    def cancelAttachmentStaging(self) -> bool:
        thread = self._attachment_thread
        if thread is None or thread.stop_requested():
            return False
        self._attachment_generation += 1
        thread.requestInterruption()
        self._set_status(
            self._system.i18n.t("main.attach_cancelling"),
            "stopping",
        )
        self.uiChanged.emit()
        return True

    @Slot()
    def toggleVoice(self) -> None:
        if self._shutdown_requested:
            return
        self._voice_input.toggle()

    @Slot()
    def stopSpeech(self) -> None:
        if not self._tts_active:
            return
        self._runtime.cancel_audio()

    @Slot()
    def loadEarlierHistory(self) -> None:
        self._timeline.load_earlier()

    @Slot()
    def refreshHistoryDates(self) -> None:
        self._timeline.refresh_dates()

    @Slot(str)
    def showHistoryDate(self, day: str) -> None:
        self._timeline.show_date(day)

    @Slot()
    def showLatestHistory(self) -> None:
        self._timeline.load_latest()

    @Slot(str)
    def searchHistory(self, query: str) -> None:
        self.searchHistoryFiltered(query, {})

    @Slot(str, "QVariantMap")
    def searchHistoryFiltered(
        self,
        query: str,
        raw_filters: dict[str, object],
    ) -> None:
        normalized = query.strip()
        filters = {
            key: str(raw_filters.get(key) or "").strip()
            for key in ("date_from", "date_to", "kind", "workspace_root")
            if str(raw_filters.get(key) or "").strip()
        }
        if filters.get("kind") == "all":
            filters.pop("kind")
        self._history_search_generation += 1
        generation = self._history_search_generation
        self._history_search_query = normalized
        self._history_search_filters = filters
        if not normalized and not filters:
            self._history_search_results = []
            self.historySearchChanged.emit()
            return
        token = f"history-search:{generation}"
        self._task_runner.start(
            token,
            lambda: self._runtime.search_history(
                normalized,
                limit=50,
                filters=filters,
            ),
            lambda result, expected=normalized, expected_filters=dict(filters), expected_generation=generation: self._finish_history_search(
                expected_generation, expected, expected_filters, result
            ),
            lane=DesktopWorkLane.IO,
        )

    @Slot(str, result=bool)
    def openHistorySearchResult(self, turn_id: str) -> bool:
        selected = next(
            (
                item
                for item in self._history_search_results
                if str(item.get("id") or "") == turn_id
            ),
            None,
        )
        if selected is None:
            return False
        self._timeline.show_search_result(selected)
        return True

    def _finish_history_search(
        self,
        expected_generation: int,
        expected: str,
        expected_filters: dict[str, str],
        result: object,
    ) -> None:
        if (
            expected_generation != self._history_search_generation
            or expected != self._history_search_query
            or expected_filters != self._history_search_filters
        ):
            return
        self._history_search_results = (
            [dict(item) for item in result if isinstance(item, dict)]
            if isinstance(result, list)
            else []
        )
        self.historySearchChanged.emit()

    @Slot(result=bool)
    def clearConversationHistory(self) -> bool:
        return self._timeline.clear()

    def append_system_message(self, content: str, *, turn_id: str = "") -> None:
        self._append_message(
            self._system.i18n.t("main.system"),
            content,
            "system",
            turn_id=turn_id,
        )

    def handle_event(self, event: RuntimeEvent) -> None:
        payload = event.payload
        tr = self._system.i18n
        if event.type is EventType.RUNTIME_READY:
            self._set_status(tr.t("common.ready"), "idle")
        elif event.type is EventType.TURN_REJECTED:
            active_rejection = self._terminal_event_matches_active_turn(payload)
            if self._turn_running and not active_rejection:
                return
            rejected = str(payload.get("message") or "").strip()
            if rejected:
                self.composerInsertRequested.emit(rejected)
            reason = str(payload.get("reason") or "turn_already_running")
            reason_key = {
                "turn_already_running": "main.turn_rejected.busy",
                "turn_persistence_failed": "main.turn_rejected.persistence",
                "shutting_down": "main.turn_rejected.shutting_down",
                "message_too_long": "main.message_too_long",
            }.get(reason, "main.turn_rejected.default")
            message = tr.t(
                reason_key,
                limit=int(str(payload.get("character_limit") or USER_MESSAGE_CHARACTER_LIMIT)),
            )
            self.append_system_message(message)
            self._set_status(
                message,
                "thinking" if reason == "turn_already_running" else "error",
            )
            if active_rejection:
                self._consume_active_turn_terminal(payload)
        elif event.type is EventType.SETUP_CHECK_COMPLETED:
            text = presentation.setup_check_text(payload, tr)
            if text:
                self.append_system_message(text)
        elif event.type is EventType.CONFIG_RECOVERY_NOTICE:
            self.append_system_message(presentation.config_recovery_notice_text(payload, tr))
        elif event.type is EventType.SYSTEM_NOTIFICATION:
            self._append_message(
                tr.t("main.system"),
                str(payload.get("content") or ""),
                "system",
                turn_id=str(payload.get("turn_id") or ""),
            )
        elif event.type is EventType.TURN_STARTED:
            if not self._session.note_turn_started(payload):
                return
            self._set_status(tr.t("main.thinking"), "thinking")
        elif event.type is EventType.USER_MESSAGE_RECORDED:
            if not self._event_matches_current_turn(payload):
                return
            self._append_message(
                tr.t("main.you"),
                str(payload.get("content") or ""),
                "user",
                turn_id=str(payload.get("turn_id") or ""),
            )
        elif event.type is EventType.ASSISTANT_MESSAGE_STARTED:
            self._handle_assistant_started(payload)
        elif event.type is EventType.ASSISTANT_MESSAGE_DELTA:
            self._timeline.replace_assistant_message(
                str(payload.get("message_id") or ""),
                str(payload.get("content") or ""),
            )
        elif event.type is EventType.ASSISTANT_MESSAGE_INTERRUPTED:
            self._timeline.remove_pending_assistant(str(payload.get("turn_id") or ""))
        elif event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            self._timeline.replace_assistant_message(
                str(payload.get("message_id") or ""),
                str(payload.get("content") or ""),
            )
        elif event.type is EventType.TURN_STATUS:
            status = str(payload.get("status") or "idle")
            self._set_status(
                self._runtime_status_text(str(payload.get("message_code") or "")),
                status,
            )
        elif event.type is EventType.TURN_FAILED:
            if self._turn_running and not (
                self._event_matches_active_submission(payload) or self._event_matches_current_turn(payload)
            ):
                return
            self._timeline.remove_pending_assistant(str(payload.get("turn_id") or ""))
            self.append_system_message(
                presentation.turn_failure_text(payload, tr),
                turn_id=str(payload.get("turn_id") or ""),
            )
            self._set_status(
                presentation.turn_failure_status_text(payload, tr),
                "error",
            )
        elif event.type is EventType.TTS_STARTED:
            self._session.begin_tts(_event_int(payload, "generation", -1))
            self._voice_input.suppress_for_tts()
            self._set_status(tr.t("main.speaking"), "speaking")
        elif event.type is EventType.TTS_FINISHED:
            generation = _event_int(payload, "generation", -1)
            if generation == self._tts_generation and bool(payload.get("utterance_finished")):
                delay_ms = 0 if bool(payload.get("cancelled")) else 180
                QTimer.singleShot(
                    delay_ms,
                    lambda generation=generation: self._finish_tts_session(generation),
                )
        elif event.type is EventType.RUNTIME_ERROR:
            text = presentation.runtime_error_text(payload, tr)
            self.append_system_message(text)
            self._system.show_toast(
                "error",
                tr.t("main.runtime_failed"),
                text,
            )
        elif event.type is EventType.TURN_FINISHED:
            if not self._terminal_event_matches_active_turn(payload):
                return
            turn_id = str(payload.get("turn_id") or "")
            self._timeline.remove_pending_assistant(turn_id)
            self._timeline.reconcile_finished_turn(turn_id)
            self._consume_active_turn_terminal(payload)

    def handle_config_changed(self, sections: set[str]) -> None:
        if "memory" in sections:
            self._timeline.load_latest()
        if sections:
            self.uiChanged.emit()
            self.historyChanged.emit()

    def request_shutdown(self) -> None:
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        self._timeline.request_shutdown()
        self._runtime.cancel_audio()
        self._voice_input.request_shutdown()
        if self._attachment_thread is not None:
            self._attachment_generation += 1
            self._attachment_thread.requestInterruption()
        if self._turn_thread is not None and self._turn_thread.isRunning():
            self._runtime.interrupt()

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        reports = [self._voice_input.wait_for_shutdown(deadline)]
        lingering: list[str] = []
        if self._attachment_thread is not None:
            attachment_thread = self._attachment_thread
            if attachment_thread.wait(deadline.remaining_milliseconds()):
                if self._attachment_thread is attachment_thread:
                    self._attachment_thread = None
            else:
                lingering.append("attachment-staging")
        if self._turn_thread is not None and self._turn_thread.isRunning():
            turn_thread = self._turn_thread
            if not turn_thread.wait(deadline.remaining_milliseconds()):
                lingering.append("foreground-turn")
            elif self._turn_thread is turn_thread:
                self._turn_thread = None
        elif self._turn_thread is not None:
            self._turn_thread = None
        reports.append(ShutdownReport(tuple(lingering)))
        return ShutdownReport.combine(*reports)

    def _start_message_turn(self, message: str, *, parent_trace_id: str) -> bool:
        message = normalize_user_message(message)
        if self._shutdown_requested or not message or self._turn_running:
            return False
        if not self.chatAvailable:
            unavailable = self._chat_unavailable_text()
            self._system.show_toast(
                "info",
                self._system.i18n.t("main.ai_connections"),
                unavailable,
            )
            self._set_status(unavailable, "error")
            return False
        if user_message_character_count(message) > USER_MESSAGE_CHARACTER_LIMIT:
            limit_message = self._system.i18n.t(
                "main.message_too_long",
                limit=USER_MESSAGE_CHARACTER_LIMIT,
            )
            self._system.show_toast(
                "error",
                self._system.i18n.t("common.error"),
                limit_message,
            )
            self._set_status(limit_message, "error")
            return False
        if self._timeline.viewing_history:
            self._timeline.return_to_latest_for_new_turn()
        generation, submission_id = self._session.begin_submission()
        self._set_turn_running(True)
        thread = TurnThread(
            runtime=self._runtime,
            text=message,
            parent_trace_id=parent_trace_id,
            generation=generation,
            submission_id=submission_id,
        )
        self._turn_thread = thread
        thread.completed.connect(
            lambda completed_generation, completed_submission_id, error, turn_thread=thread: (
                self._handle_turn_thread_completed(
                    turn_thread,
                    completed_generation,
                    completed_submission_id,
                    error,
                )
            )
        )
        thread.completed.connect(thread.deleteLater)
        thread.start()
        return True

    def _chat_availability(self) -> dict[str, object]:
        return dict(self._runtime.chat_availability_snapshot())

    def _handle_assistant_started(self, payload: dict[str, object]) -> None:
        if str(payload.get("phase") or "") == "task_result" and self._timeline.viewing_history:
            self.showLatestHistory()
        message_id = str(payload.get("message_id") or "")
        turn_id = str(payload.get("turn_id") or "")
        if not message_id or not turn_id:
            return
        self._append_message(
            self._character_name(),
            "",
            "assistant",
            state="typing",
            message_id=message_id,
            turn_id=turn_id,
        )

    def _append_message(
        self,
        speaker: str,
        content: str,
        role: str,
        *,
        state: str = "",
        message_id: str = "",
        turn_id: str = "",
    ) -> None:
        self._timeline.append_message(
            speaker,
            content,
            role,
            state=state,
            message_id=message_id,
            turn_id=turn_id,
        )

    def _event_matches_current_turn(self, payload: dict[str, object]) -> bool:
        return self._session.matches_turn(payload)

    def _event_matches_active_submission(
        self,
        payload: dict[str, object],
    ) -> bool:
        return self._session.matches_submission(payload)

    def _terminal_event_matches_active_turn(
        self,
        payload: dict[str, object],
    ) -> bool:
        return self._session.matches_terminal(payload)

    def _consume_active_turn_terminal(
        self,
        payload: dict[str, object],
    ) -> None:
        if not self._terminal_event_matches_active_turn(payload):
            return
        self._release_active_turn(
            self._active_turn_generation,
            self._active_submission_id,
        )

    def _release_active_turn(
        self,
        generation: int,
        submission_id: str,
    ) -> bool:
        if not self._session.release(generation, submission_id):
            return False
        self.uiChanged.emit()
        self._voice_input.resume_pending_after_turn()
        return True

    def _handle_turn_thread_completed(
        self,
        thread: TurnThread,
        generation: int,
        submission_id: str,
        error: str,
    ) -> None:
        if self._turn_thread is thread:
            self._turn_thread = None
        if generation != self._active_turn_generation or submission_id != self._active_submission_id:
            return
        QTimer.singleShot(
            TURN_TERMINAL_EVENT_GRACE_MS,
            lambda generation=generation, submission_id=submission_id, error=error: self._detect_missing_turn_terminal(
                generation,
                submission_id,
                error,
            ),
        )

    def _detect_missing_turn_terminal(
        self,
        generation: int,
        submission_id: str,
        worker_error: str,
    ) -> None:
        if (
            self._shutdown_requested
            or generation != self._active_turn_generation
            or submission_id != self._active_submission_id
            or self._terminal_warning_generation == generation
        ):
            return
        self._terminal_warning_generation = generation
        logger.error(
            "FOREGROUND TURN TERMINAL EVENT MISSING | generation=%s submission_id=%s worker_error=%s",
            generation,
            submission_id,
            worker_error or "none",
        )
        message = self._system.i18n.t("main.turn_terminal_missing")
        self._set_status(message, "error")
        self._system.show_toast(
            "error",
            self._system.i18n.t("main.runtime_failed"),
            message,
        )
        self._release_active_turn(generation, submission_id)

    def _set_turn_running(self, running: bool) -> None:
        self._session.turn_running = running
        if running:
            self._set_status(self._system.i18n.t("main.generating"), "thinking")
        self.uiChanged.emit()

    def _handle_attachment_finished(self) -> None:
        thread = self._attachment_thread
        self._attachment_thread = None
        self.uiChanged.emit()
        if thread is None:
            return
        if thread.generation != self._attachment_generation:
            if thread.error and thread.error_details.get("cleanup_failures"):
                self._system.show_toast(
                    "error",
                    self._system.i18n.t("main.attach_files"),
                    attachments.staging_error_text(
                        thread.error_code,
                        thread.error_details,
                        self._system.i18n,
                    ),
                )
            if not self._turn_running:
                self._set_status(
                    self._system.i18n.t("main.attach_cancelled"),
                    "idle",
                )
            return
        if thread.error:
            self._system.show_toast(
                "error",
                self._system.i18n.t("main.attach_files"),
                attachments.staging_error_text(
                    thread.error_code,
                    thread.error_details,
                    self._system.i18n,
                ),
            )
        elif thread.cancelled:
            if not self._turn_running:
                self._set_status(
                    self._system.i18n.t("main.attach_cancelled"),
                    "idle",
                )
            return
        else:
            self.composerInsertRequested.emit(
                attachments.merge_input_with_uploads(
                    "",
                    thread.rel_paths,
                    self._system.i18n,
                )
            )
        if not self._turn_running:
            self._set_status(self._system.i18n.t("common.ready"), "idle")

    def _set_status(self, text: str, kind: str) -> None:
        self._status_text = text.strip() or self._system.i18n.t("common.ready")
        self._status_kind = kind or "idle"
        self.uiChanged.emit()

    def _runtime_status_text(self, message_code: str) -> str:
        key = {
            TurnStatusMessageCode.THINKING.value: "main.thinking",
            TurnStatusMessageCode.INTERRUPTED.value: "main.interrupted",
            TurnStatusMessageCode.COMPLETED.value: "main.finished",
            TurnStatusMessageCode.TASK_ACCEPTED.value: "main.agent_task.accepted",
        }.get(message_code, "common.ready")
        return self._system.i18n.t(key)

    def _finish_tts_session(self, generation: int) -> None:
        if not self._session.finish_tts(generation):
            return
        self._voice_input.release_tts_guard()
        self.uiChanged.emit()

    # Compatibility accessors keep the bridge's existing Python-facing test and
    # controller contract while the session model remains the sole state owner.
    @property
    def _status_text(self) -> str:
        return self._session.status_text

    @_status_text.setter
    def _status_text(self, value: str) -> None:
        self._session.status_text = value

    @property
    def _status_kind(self) -> str:
        return self._session.status_kind

    @_status_kind.setter
    def _status_kind(self, value: str) -> None:
        self._session.status_kind = value

    @property
    def _turn_running(self) -> bool:
        return self._session.turn_running

    @_turn_running.setter
    def _turn_running(self, value: bool) -> None:
        self._session.turn_running = value

    @property
    def _current_turn_id(self) -> str:
        return self._session.current_turn_id

    @_current_turn_id.setter
    def _current_turn_id(self, value: str) -> None:
        self._session.current_turn_id = value

    @property
    def _turn_generation(self) -> int:
        return self._session.turn_generation

    @_turn_generation.setter
    def _turn_generation(self, value: int) -> None:
        self._session.turn_generation = value

    @property
    def _active_turn_generation(self) -> int:
        return self._session.active_turn_generation

    @_active_turn_generation.setter
    def _active_turn_generation(self, value: int) -> None:
        self._session.active_turn_generation = value

    @property
    def _active_submission_id(self) -> str:
        return self._session.active_submission_id

    @_active_submission_id.setter
    def _active_submission_id(self, value: str) -> None:
        self._session.active_submission_id = value

    @property
    def _terminal_warning_generation(self) -> int:
        return self._session.terminal_warning_generation

    @_terminal_warning_generation.setter
    def _terminal_warning_generation(self, value: int) -> None:
        self._session.terminal_warning_generation = value

    @property
    def _shutdown_requested(self) -> bool:
        return self._session.shutdown_requested

    @_shutdown_requested.setter
    def _shutdown_requested(self, value: bool) -> None:
        self._session.shutdown_requested = value

    @property
    def _attachment_generation(self) -> int:
        return self._session.attachment_generation

    @_attachment_generation.setter
    def _attachment_generation(self, value: int) -> None:
        self._session.attachment_generation = value

    @property
    def _tts_generation(self) -> int:
        return self._session.tts_generation

    @_tts_generation.setter
    def _tts_generation(self, value: int) -> None:
        self._session.tts_generation = value

    @property
    def _tts_active(self) -> bool:
        return self._session.tts_active

    @_tts_active.setter
    def _tts_active(self, value: bool) -> None:
        self._session.tts_active = value


def _event_int(payload: dict[str, object], key: str, default: int) -> int:
    try:
        return int(str(payload.get(key, default)))
    except (TypeError, ValueError):
        return default
