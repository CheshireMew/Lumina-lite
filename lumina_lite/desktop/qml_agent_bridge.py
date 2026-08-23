from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from uuid import uuid4

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from lumina_lite.companion.agent_task_contract import positive_int, task_phase_code
from lumina_lite.companion.events import EventType, RuntimeEvent
from lumina_lite.companion.runtime_contracts import AgentTaskRuntimePort
from lumina_lite.desktop import presentation
from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
from lumina_lite.desktop.task_runner import DesktopTaskRunner
from lumina_lite.desktop.workers import AgentCapabilityThread
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport

logger = logging.getLogger("lumina_lite.desktop.agent")


class QmlAgentBridge(QObject):
    uiChanged = Signal()
    turnStateChanged = Signal()
    permissionChanged = Signal()
    tasksChanged = Signal()

    def __init__(
        self,
        *,
        runtime: AgentTaskRuntimePort,
        system: QmlSystemBridge,
        turn_running: Callable[[], bool],
        save_settings: Callable[[dict[str, object]], bool],
        append_system_message: Callable[[str], None],
        task_runner: DesktopTaskRunner,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._system = system
        self._turn_running = turn_running
        self._save_settings = save_settings
        self._append_system_message = append_system_message
        self._task_runner = task_runner
        self._turn_state_history: list[dict[str, object]] = []
        self._current_turn_state: dict[str, object] = {}
        self._last_role_turn_payload: dict[str, object] = {}
        self._last_context_pack_payload: dict[str, object] = {}
        self._permission_prompt: dict[str, object] = {}
        self._active_agent_task_snapshots: dict[str, dict[str, object]] = {}
        self._agent_task_history: list[dict[str, object]] = []
        self._agent_task_history_page = 1
        self._agent_task_history_page_size = 3
        self._agent_task_history_has_previous = False
        self._agent_task_history_has_next = False
        self._agent_task_history_loading = False
        self._agent_task_history_generation = 0
        self._selected_agent_task_id = ""
        self._selected_agent_task_detail: dict[str, object] = {}
        self._agent_task_detail_loading = False
        self._agent_task_detail_generation = 0
        self._shutdown_requested = False
        self._load_agent_task_history(1)
        self._capability_thread: AgentCapabilityThread | None = None
        self._capability_generation = 0
        self._capability_refresh_pending = False
        self._task_timer = QTimer(self)
        self._task_timer.setInterval(1000)
        self._task_timer.timeout.connect(self._tick_tasks)
        self._task_timer.start()
        self._system.languageChanged.connect(self._handle_language_changed)

    @property
    def current_turn_state(self) -> dict[str, object]:
        return self._current_turn_state

    @property
    def agent_mode(self) -> bool:
        return str(self._runtime.config.agent.mode).strip().lower() == "agent"

    @Property(bool, notify=uiChanged)
    def agentMode(self) -> bool:
        return self.agent_mode

    @Property("QVariantList", notify=tasksChanged)  # type: ignore[arg-type]
    def activeAgentTasks(self) -> list[dict[str, object]]:
        active = [
            self._decorate_task(item)
            for item in self._active_agent_task_snapshots.values()
        ]
        return sorted(active, key=lambda item: str(item.get("created_at") or ""))

    @Property("QVariantList", notify=tasksChanged)  # type: ignore[arg-type]
    def agentTaskHistory(self) -> list[dict[str, object]]:
        return [self._decorate_task(item) for item in self._agent_task_history]

    @Property(int, notify=tasksChanged)
    def agentTaskHistoryPage(self) -> int:
        return self._agent_task_history_page

    @Property(bool, notify=tasksChanged)
    def agentTaskHistoryHasPrevious(self) -> bool:
        return self._agent_task_history_has_previous

    @Property(bool, notify=tasksChanged)
    def agentTaskHistoryHasNext(self) -> bool:
        return self._agent_task_history_has_next

    @Property(bool, notify=tasksChanged)
    def agentTaskHistoryLoading(self) -> bool:
        return self._agent_task_history_loading

    @Property("QVariantMap", notify=tasksChanged)  # type: ignore[arg-type]
    def selectedAgentTaskDetail(self) -> dict[str, object]:
        if not self._selected_agent_task_id:
            return {}
        if self._agent_task_detail_loading:
            return {
                "task_id": self._selected_agent_task_id,
                "loading": True,
                "detail_text": self._system.i18n.t(
                    "main.agent_task.details_loading"
                ),
            }
        if not self._selected_agent_task_detail:
            return {}
        item = self._decorate_task(self._selected_agent_task_detail)
        item["loading"] = False
        item["can_revise"] = bool(
            item.get("owner") == "lumina_cli"
            and item.get("status") in {"queued", "running"}
        )
        item["detail_text"] = presentation.agent_task_detail_text(
            item,
            self._system.i18n,
        )
        return item

    @Property(str, notify=turnStateChanged)
    def turnStateText(self) -> str:
        return presentation.turn_state_history_detail_text(
            self._turn_state_history_for_display(),
            self._system.i18n,
        )

    @Property("QVariantMap", notify=permissionChanged)  # type: ignore[arg-type]
    def permissionPrompt(self) -> dict[str, object]:
        if not self._permission_prompt:
            return {}
        return presentation.agent_permission_prompt(
            self._permission_prompt,
            self._system.i18n,
        )

    @Slot(result=bool)
    def toggleTaskMode(self) -> bool:
        if self._turn_running():
            return False
        next_mode = "chat" if self.agent_mode else "agent"
        return self._save_settings({"agent": {"mode": next_mode}})

    @Slot(str)
    def answerPermission(self, value: str) -> None:
        question_id = str(self._permission_prompt.get("question_id") or "")
        accepted = bool(
            question_id
            and self._runtime.answer_agent_permission(question_id, value or "no")
        )
        if accepted:
            self._permission_prompt = {}
            self.permissionChanged.emit()
            return
        if question_id:
            self._permission_prompt = {}
            self.permissionChanged.emit()
            self._system.show_toast(
                "error",
                self._system.i18n.t("main.agent_permission.title"),
                self._system.i18n.t("main.agent_permission.expired"),
            )

    @Slot(str, result=bool)
    def cancelAgentTask(self, task_id: str) -> bool:
        normalized = str(task_id or "").strip()
        if self._shutdown_requested or not normalized:
            return False
        self._task_runner.start(
            f"agent-cancel:{normalized}:{uuid4().hex}",
            lambda: self._runtime.cancel_agent_task(normalized),
            lambda _result: self._reload_agent_tasks(),
        )
        return True

    @Slot(str, result=bool)
    def retryAgentTask(self, task_id: str) -> bool:
        return bool(self._runtime.retry_agent_task(task_id))

    @Slot(str)
    def showAgentTaskDetail(self, task_id: str) -> None:
        normalized = str(task_id or "").strip()
        if not normalized:
            return
        self._selected_agent_task_id = normalized
        active = self._active_agent_task_snapshots.get(normalized)
        if active is not None:
            self._selected_agent_task_detail = dict(active)
            self._agent_task_detail_loading = False
            self.tasksChanged.emit()
            return
        self._load_agent_task_detail(normalized)

    @Slot()
    def closeAgentTaskDetail(self) -> None:
        self._agent_task_detail_generation += 1
        self._selected_agent_task_id = ""
        self._selected_agent_task_detail = {}
        self._agent_task_detail_loading = False
        self.tasksChanged.emit()

    @Slot(str, str, result=bool)
    def reviseAgentTask(self, task_id: str, instruction: str) -> bool:
        normalized = str(instruction or "").strip()
        normalized_task_id = str(task_id or "").strip()
        if (
            self._shutdown_requested
            or not normalized
            or not normalized_task_id
        ):
            return False

        def finish(result: object) -> None:
            if bool(result):
                self._load_agent_task_detail(normalized_task_id)
                return
            self._system.show_toast(
                "error",
                self._system.i18n.t("main.agent_task.details_revision"),
                self._system.i18n.t(
                    "main.agent_task.details_revision_failed"
                ),
            )

        self._task_runner.start(
            f"agent-revise:{normalized_task_id}:{uuid4().hex}",
            lambda: self._runtime.revise_agent_task(
                normalized_task_id,
                normalized,
            ),
            finish,
        )
        return True

    @Slot()
    def loadPreviousAgentTaskHistory(self) -> None:
        if self._agent_task_history_page > 1:
            self._load_agent_task_history(self._agent_task_history_page - 1)

    @Slot()
    def loadNextAgentTaskHistory(self) -> None:
        if self._agent_task_history_has_next:
            self._load_agent_task_history(self._agent_task_history_page + 1)

    @Slot()
    def refreshAgentTaskHistory(self) -> None:
        self._load_agent_task_history(1)

    def handle_event(self, event: RuntimeEvent) -> None:
        payload = event.payload
        if event.type is EventType.RUNTIME_READY:
            self._reload_agent_tasks()
            if self.agent_mode:
                self.refresh_capabilities()
        elif event.type is EventType.TURN_STARTED:
            self._current_turn_state = {
                "turn_id": str(payload.get("turn_id") or ""),
                "role_turn": {},
                "context_packs": [],
            }
            self.turnStateChanged.emit()
        elif event.type is EventType.ROLE_TURN_DECIDED:
            if not self._event_matches_current_turn(payload):
                return
            self._last_role_turn_payload = dict(payload)
            self._current_turn_state["role_turn"] = dict(payload)
            self.turnStateChanged.emit()
        elif event.type is EventType.CONTEXT_PACK_BUILT:
            if not self._event_matches_current_turn(payload):
                return
            self._last_context_pack_payload = dict(payload)
            contexts = self._current_turn_state.setdefault("context_packs", [])
            if isinstance(contexts, list):
                contexts.append(dict(payload))
            self.turnStateChanged.emit()
        elif event.type is EventType.USER_MESSAGE_RECORDED:
            if self._event_matches_current_turn(payload):
                self._current_turn_state["user_message"] = str(
                    payload.get("content") or ""
                )
                self.turnStateChanged.emit()
        elif event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            self._record_assistant_message(payload)
        elif event.type is EventType.AGENT_DECISION_MADE:
            if not self._event_matches_current_turn(payload):
                return
            decisions = self._current_turn_state.setdefault("agent_decisions", [])
            if isinstance(decisions, list):
                decisions.append(dict(payload))
            self.turnStateChanged.emit()
        elif event.type is EventType.AGENT_TASK_STATUS_CHANGED:
            self._handle_task_status(payload)
        elif event.type is EventType.AGENT_TASK_PROJECTION_READY:
            self._reload_agent_tasks()
        elif event.type is EventType.AGENT_CLI_PERMISSION_REQUIRED:
            self._handle_permission_required(payload)
        elif event.type is EventType.TURN_FINISHED:
            self._record_turn_state_history()

    def handle_config_changed(self, sections: set[str]) -> None:
        if {"agent", "ai"} & sections:
            if self.agent_mode:
                self.refresh_capabilities()
            else:
                # Invalidate an in-flight result so chat mode never receives an
                # Agent-only capability warning.
                self._capability_generation += 1
                self._capability_refresh_pending = False
        if "agent" in sections:
            self._reload_agent_tasks()
        if sections:
            self.uiChanged.emit()
            self.turnStateChanged.emit()
            self.tasksChanged.emit()

    def refresh_capabilities(self) -> None:
        if self._shutdown_requested:
            return
        if not self.agent_mode:
            self._capability_generation += 1
            self._capability_refresh_pending = False
            return
        if self._capability_thread is not None and self._capability_thread.isRunning():
            self._capability_generation += 1
            self._capability_refresh_pending = True
            return
        self._capability_generation += 1
        cli_id = str(self._runtime.config.agent.cli_id)
        thread = AgentCapabilityThread(
            runtime=self._runtime,
            generation=self._capability_generation,
            engine=cli_id,
        )
        self._capability_thread = thread
        thread.snapshot_ready.connect(self._handle_capability_snapshot)
        thread.finished.connect(lambda: self._clear_capability_thread(thread))
        thread.start()

    def request_shutdown(self) -> None:
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        self._task_timer.stop()
        self._capability_generation += 1
        self._agent_task_history_generation += 1
        self._agent_task_detail_generation += 1
        self._agent_task_history_loading = False
        self._agent_task_detail_loading = False
        self._capability_refresh_pending = False
        thread = self._capability_thread
        if thread is not None and thread.isRunning():
            thread.requestInterruption()

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        thread = self._capability_thread
        if thread is None or not thread.isRunning():
            self._capability_thread = None
            return ShutdownReport()
        if thread.wait(deadline.remaining_milliseconds()):
            if self._capability_thread is thread:
                self._capability_thread = None
            return ShutdownReport()
        return ShutdownReport(("capability-probe",))

    def _record_assistant_message(self, payload: dict[str, object]) -> None:
        phase = str(payload.get("phase") or "final")
        if phase == "task_result" or not self._event_matches_current_turn(payload):
            return
        content = str(payload.get("content") or "")
        messages = self._current_turn_state.setdefault("assistant_messages", [])
        if isinstance(messages, list):
            messages.append({"phase": phase, "content": content})
        self._current_turn_state["assistant_message"] = content
        self.turnStateChanged.emit()

    def _handle_task_status(self, payload: dict[str, object]) -> None:
        task_id = str(payload.get("task_id") or "")
        if task_id:
            if task_id == self._selected_agent_task_id:
                self._selected_agent_task_detail = dict(payload)
                self._agent_task_detail_loading = False
            status = str(payload.get("status") or "")
            if status in {"completed", "failed", "cancelled", "interrupted"}:
                self._active_agent_task_snapshots.pop(task_id, None)
                self._load_agent_task_history(1)
            else:
                self._active_agent_task_snapshots[task_id] = dict(payload)
                self.tasksChanged.emit()
            if task_id == self._selected_agent_task_id:
                self.tasksChanged.emit()
        if (
            self._permission_prompt
            and str(self._permission_prompt.get("task_id") or "") == task_id
            and str(payload.get("status") or "") != "waiting_permission"
        ):
            self._permission_prompt = {}
            self.permissionChanged.emit()

    def _handle_permission_required(self, payload: dict[str, object]) -> None:
        self._permission_prompt = dict(payload)
        self.permissionChanged.emit()

    def _event_matches_current_turn(self, payload: dict[str, object]) -> bool:
        current_turn_id = str(self._current_turn_state.get("turn_id") or "")
        event_turn_id = str(payload.get("turn_id") or "")
        return bool(current_turn_id and event_turn_id == current_turn_id)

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
        if self._last_role_turn_payload or self._last_context_pack_payload:
            return [
                {
                    "role_turn": dict(self._last_role_turn_payload),
                    "context_packs": [dict(self._last_context_pack_payload)]
                    if self._last_context_pack_payload
                    else [],
                }
            ]
        return []

    def _decorate_task(self, raw: dict[str, object]) -> dict[str, object]:
        item = dict(raw)
        status = str(item.get("status") or "")
        phase_code = task_phase_code(status, item.get("phase_code"))
        item["phase_code"] = phase_code
        presentation_warning = bool(
            str(item.pop("presentation_error", "") or "").strip()
        )
        item.pop("error", None)
        item["status_label"] = self._system.i18n.t(
            f"main.agent_task.status.{status}"
        )
        item["stage_label"] = self._system.i18n.t(
            f"main.agent_task.stage.{phase_code}"
        )
        if presentation_warning:
            item["display_summary"] = self._system.i18n.t(
                "main.agent_task.presentation_interrupted"
            )
        elif status == "completed":
            item["display_summary"] = str(
                item.get("result_summary") or item["status_label"]
            )
        elif status == "failed":
            item["display_summary"] = self._system.i18n.t(
                "main.agent_task.failure_summary"
            )
        else:
            item["display_summary"] = item["stage_label"]
        item["presentation_warning"] = presentation_warning
        elapsed = max(0, int(str(item.get("elapsed_seconds") or 0)))
        if status in {
            "reserved",
            "queued",
            "running",
            "waiting_permission",
            "waiting_client",
            "blocked",
            "cancelling",
            "finalizing",
        }:
            started_text = str(item.get("started_at") or item.get("created_at") or "")
            try:
                started_at = datetime.fromisoformat(started_text)
                elapsed = max(
                    0,
                    int(
                        (datetime.now(started_at.tzinfo) - started_at).total_seconds()
                    ),
                )
            except ValueError:
                pass
        minutes, seconds = divmod(elapsed, 60)
        item["elapsed_text"] = f"{minutes}:{seconds:02d}"
        item["can_cancel"] = status in {
            "queued",
            "running",
            "waiting_permission",
        }
        return item

    def _handle_language_changed(self) -> None:
        self.uiChanged.emit()
        self.turnStateChanged.emit()
        self.permissionChanged.emit()
        self.tasksChanged.emit()

    def _tick_tasks(self) -> None:
        if self._active_agent_task_snapshots:
            self.tasksChanged.emit()

    def _reload_agent_tasks(self) -> None:
        active_tasks = self._runtime.active_agent_tasks()
        self._active_agent_task_snapshots = {
            str(item.get("task_id") or ""): dict(item)
            for item in active_tasks
            if str(item.get("task_id") or "")
        }
        self._load_agent_task_history(1)

    def _load_agent_task_history(self, page: int) -> None:
        if self._shutdown_requested:
            return
        target_page = max(1, int(page))
        self._agent_task_history_generation += 1
        generation = self._agent_task_history_generation
        page_size = self._agent_task_history_page_size
        self._agent_task_history_loading = True
        self.tasksChanged.emit()

        def load() -> dict[str, object]:
            try:
                result = self._runtime.agent_task_history(
                    page=target_page,
                    page_size=page_size,
                )
            except Exception as exc:
                logger.exception(
                    "AGENT TASK HISTORY PAGE LOAD FAILED | page=%s",
                    target_page,
                )
                return {
                    "error": (
                        f"{type(exc).__name__}: "
                        f"{str(exc).strip() or type(exc).__name__}"
                    )
                }
            return {"page_result": result}

        def finish_history_load(result: object) -> None:
            self._finish_agent_task_history_load(generation, result)

        self._task_runner.start(
            f"agent-history:{generation}:{uuid4().hex}",
            load,
            finish_history_load,
        )

    def _load_agent_task_detail(self, task_id: str) -> None:
        if self._shutdown_requested or not task_id:
            return
        self._agent_task_detail_generation += 1
        generation = self._agent_task_detail_generation
        self._agent_task_detail_loading = True
        self.tasksChanged.emit()

        def load() -> dict[str, object]:
            try:
                detail = self._runtime.agent_task_detail(task_id)
            except Exception as exc:
                logger.exception(
                    "AGENT TASK DETAIL LOAD FAILED | task_id=%s",
                    task_id,
                )
                return {"error": str(exc).strip() or type(exc).__name__}
            return {"detail": detail}

        def finish(result: object) -> None:
            if (
                generation != self._agent_task_detail_generation
                or task_id != self._selected_agent_task_id
            ):
                return
            self._agent_task_detail_loading = False
            wrapped = result if isinstance(result, dict) else {}
            detail = wrapped.get("detail")
            self._selected_agent_task_detail = (
                dict(detail) if isinstance(detail, dict) else {}
            )
            if wrapped.get("error") or not self._selected_agent_task_detail:
                self._system.show_toast(
                    "error",
                    self._system.i18n.t("common.error"),
                    self._system.i18n.t(
                        "main.agent_task.history_load_failed"
                    ),
                )
            self.tasksChanged.emit()

        self._task_runner.start(
            f"agent-detail:{generation}:{uuid4().hex}",
            load,
            finish,
        )

    def _finish_agent_task_history_load(
        self,
        generation: int,
        result: object,
    ) -> None:
        if generation != self._agent_task_history_generation:
            return
        self._agent_task_history_loading = False
        wrapped = result if isinstance(result, dict) else {}
        error = str(wrapped.get("error") or "")
        page_result = wrapped.get("page_result")
        if error or not isinstance(page_result, dict):
            self._system.show_toast(
                "error",
                self._system.i18n.t("common.error"),
                self._system.i18n.t(
                    "main.agent_task.history_load_failed"
                ),
            )
            self.tasksChanged.emit()
            return
        raw_items = page_result.get("items")
        items = (
            [
                dict(item)
                for item in raw_items
                if isinstance(item, dict)
            ]
            if isinstance(raw_items, list)
            else []
        )
        self._agent_task_history = items
        self._agent_task_history_page = positive_int(
            page_result.get("page"),
            1,
        )
        self._agent_task_history_has_previous = bool(
            page_result.get("has_previous")
        )
        self._agent_task_history_has_next = bool(
            page_result.get("has_next")
        )
        self.tasksChanged.emit()

    def _handle_capability_snapshot(
        self,
        generation: int,
        cli_id: str,
        snapshot: object,
    ) -> None:
        if (
            generation != self._capability_generation
            or cli_id != str(self._runtime.config.agent.cli_id)
            or not isinstance(snapshot, dict)
            or not self.agent_mode
        ):
            return
        agent = snapshot.get("agent")
        if not isinstance(agent, dict) or bool(agent.get("available")):
            return
        message = presentation.agent_capability_status_text(agent, self._system.i18n)
        if message:
            self._append_system_message(message)

    def _clear_capability_thread(self, thread: AgentCapabilityThread) -> None:
        if self._capability_thread is thread:
            self._capability_thread = None
        refresh_pending = self._capability_refresh_pending
        self._capability_refresh_pending = False
        thread.deleteLater()
        if refresh_pending and self.agent_mode:
            QTimer.singleShot(0, self.refresh_capabilities)
