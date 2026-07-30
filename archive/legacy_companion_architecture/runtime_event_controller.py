from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from lumina_lite.companion.events import EventType, RuntimeEvent
from lumina_lite.desktop import presentation
from lumina_lite.desktop.i18n import Translator


class EventRuntime(Protocol):
    def answer_agent_permission(self, question_id: str, answer: str) -> bool:
        ...

    def active_agent_tasks(self) -> list[dict[str, object]]:
        ...

    def agent_task_history(
        self,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> list[dict[str, object]]:
        ...


class RuntimeEventController:
    """Owns presentation state derived from companion runtime events."""

    def __init__(
        self,
        *,
        runtime: EventRuntime,
        translator: Callable[[], Translator],
        character_name: Callable[[], str],
        append_message: Callable[..., None],
        replace_assistant_message: Callable[[str, str], None],
        remove_pending_assistant: Callable[[str], None],
        set_status: Callable[[str, str], None],
        show_toast: Callable[[str, str, str], None],
        runtime_status_text: Callable[[str], str],
        viewing_history: Callable[[], bool],
        show_latest_history: Callable[[], None],
        on_runtime_ready: Callable[[], None],
        on_config_changed: Callable[[set[str]], None],
        on_turn_started: Callable[[], None],
        on_turn_finished: Callable[[], None],
        on_tts_started: Callable[[], None],
        on_tts_finished: Callable[[], None],
        emit_turn_state_changed: Callable[[], None],
        emit_permission_changed: Callable[[], None],
        emit_agent_tasks_changed: Callable[[], None],
        emit_composer_insert: Callable[[str], None],
    ) -> None:
        self._runtime = runtime
        self._translator = translator
        self._character_name = character_name
        self._append_message = append_message
        self._replace_assistant_message = replace_assistant_message
        self._remove_pending_assistant = remove_pending_assistant
        self._set_status = set_status
        self._show_toast = show_toast
        self._runtime_status_text = runtime_status_text
        self._viewing_history = viewing_history
        self._show_latest_history = show_latest_history
        self._on_runtime_ready = on_runtime_ready
        self._on_config_changed = on_config_changed
        self._on_turn_started = on_turn_started
        self._on_turn_finished = on_turn_finished
        self._on_tts_started = on_tts_started
        self._on_tts_finished = on_tts_finished
        self._emit_turn_state_changed = emit_turn_state_changed
        self._emit_permission_changed = emit_permission_changed
        self._emit_agent_tasks_changed = emit_agent_tasks_changed
        self._emit_composer_insert = emit_composer_insert
        self._turn_state_history: list[dict[str, object]] = []
        self._current_turn_state: dict[str, object] = {}
        self._last_role_turn_payload: dict[str, object] = {}
        self._last_context_pack_payload: dict[str, object] = {}
        self._permission_prompt: dict[str, object] = {}
        history_loader = getattr(runtime, "agent_task_history", None)
        stored_history = history_loader(page=1, page_size=50) if callable(history_loader) else []
        self._agent_task_snapshots = {
            str(item.get("task_id") or ""): dict(item)
            for item in stored_history
            if str(item.get("task_id") or "")
        }

    @property
    def current_turn_state(self) -> dict[str, object]:
        return self._current_turn_state

    @property
    def permission_prompt(self) -> dict[str, object]:
        return dict(self._permission_prompt)

    def active_agent_tasks(self) -> list[dict[str, object]]:
        active = [
            self._decorate_agent_task(item)
            for item in self._agent_task_snapshots.values()
            if str(item.get("status") or "")
            not in {"completed", "failed", "cancelled", "interrupted"}
        ]
        return sorted(active, key=lambda item: str(item.get("created_at") or ""))

    def task_history(self) -> list[dict[str, object]]:
        tasks = [
            self._decorate_agent_task(item)
            for item in self._agent_task_snapshots.values()
        ]
        return sorted(
            tasks,
            key=lambda item: str(item.get("created_at") or ""),
            reverse=True,
        )

    def answer_permission(self, question_id: str, answer: str) -> bool:
        accepted = self._runtime.answer_agent_permission(question_id, answer)
        if accepted:
            self._permission_prompt = {}
            self._emit_permission_changed()
        return accepted

    def tick_agent_tasks(self) -> None:
        if any(
            str(item.get("status") or "")
            in {"queued", "running", "waiting_permission", "cancelling", "finalizing"}
            for item in self._agent_task_snapshots.values()
        ):
            self._emit_agent_tasks_changed()

    def turn_state_text(self) -> str:
        return presentation.turn_state_history_detail_text(
            self._turn_state_history_for_display(), self._translator()
        )

    def handle_event(self, event: RuntimeEvent) -> None:
        payload = event.payload
        tr = self._translator()
        if event.type is EventType.RUNTIME_READY:
            self._set_status(tr.t("common.ready"), "idle")
            self._on_runtime_ready()
        elif event.type is EventType.TURN_REJECTED:
            rejected = str(payload.get("message") or "").strip()
            if rejected:
                self._emit_composer_insert(rejected)
            busy = tr.t("main.turn_busy")
            self._append_message(tr.t("main.system"), busy, "system")
            self._set_status(busy, "thinking")
        elif event.type is EventType.SETUP_CHECK_COMPLETED:
            text = presentation.setup_check_text(payload, tr)
            if text:
                self._append_message(tr.t("main.system"), text, "system")
        elif event.type is EventType.CONFIG_RECOVERY_NOTICE:
            self._append_message(
                tr.t("main.system"),
                presentation.config_recovery_notice_text(payload, tr),
                "system",
            )
        elif event.type is EventType.SYSTEM_NOTIFICATION:
            self._append_message(
                tr.t("main.system"),
                str(payload.get("content") or ""),
                "system",
                turn_id=str(payload.get("turn_id") or ""),
            )
        elif event.type is EventType.CONFIG_CHANGED:
            sections = {
                str(value)
                for value in payload.get("sections", [])
                if isinstance(value, str)
            }
            self._on_config_changed(sections)
        elif event.type is EventType.TURN_STARTED:
            self._current_turn_state = {
                "turn_id": str(payload.get("turn_id") or ""),
                "role_turn": {},
                "context_packs": [],
            }
            self._on_turn_started()
            self._set_status(tr.t("main.thinking"), "thinking")
        elif event.type is EventType.ROLE_TURN_DECIDED:
            if not self._event_matches_current_turn(payload):
                return
            self._last_role_turn_payload = dict(payload)
            self._current_turn_state["role_turn"] = dict(payload)
            self._emit_turn_state_changed()
        elif event.type is EventType.CONTEXT_PACK_BUILT:
            if not self._event_matches_current_turn(payload):
                return
            self._last_context_pack_payload = dict(payload)
            contexts = self._current_turn_state.setdefault("context_packs", [])
            if isinstance(contexts, list):
                contexts.append(dict(payload))
            self._emit_turn_state_changed()
        elif event.type is EventType.USER_MESSAGE_RECORDED:
            if not self._event_matches_current_turn(payload):
                return
            content = str(payload.get("content") or "")
            self._current_turn_state["user_message"] = content
            self._append_message(
                tr.t("main.you"),
                content,
                "user",
                turn_id=str(payload.get("turn_id") or ""),
            )
        elif event.type is EventType.ASSISTANT_MESSAGE_STARTED:
            if str(payload.get("phase") or "") == "task_result" and self._viewing_history():
                self._show_latest_history()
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
        elif event.type is EventType.ASSISTANT_MESSAGE_DELTA:
            self._replace_assistant_message(
                str(payload.get("message_id") or ""),
                str(payload.get("content") or ""),
            )
        elif event.type is EventType.ASSISTANT_MESSAGE_INTERRUPTED:
            self._remove_pending_assistant(str(payload.get("turn_id") or ""))
        elif event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            self._handle_assistant_finished(payload)
        elif event.type is EventType.AGENT_DECISION_MADE:
            if not self._event_matches_current_turn(payload):
                return
            decisions = self._current_turn_state.setdefault("agent_decisions", [])
            if isinstance(decisions, list):
                decisions.append(dict(payload))
        elif event.type is EventType.AGENT_TASK_STATUS_CHANGED:
            self._handle_agent_task_status(payload)
        elif event.type is EventType.AGENT_CLI_PERMISSION_REQUIRED:
            self._handle_permission_required(payload)
        elif event.type is EventType.TURN_STATUS:
            status = str(payload.get("status") or "idle")
            self._set_status(
                self._runtime_status_text(str(payload.get("message") or "")),
                status,
            )
        elif event.type is EventType.TURN_FAILED:
            self._remove_pending_assistant(str(payload.get("turn_id") or ""))
            self._append_message(
                tr.t("main.system"),
                presentation.turn_failure_text(payload, tr),
                "system",
            )
            self._set_status(presentation.turn_failure_status_text(payload, tr), "error")
        elif event.type is EventType.TTS_STARTED:
            self._on_tts_started()
            self._set_status(tr.t("main.speaking"), "speaking")
        elif event.type is EventType.TTS_FINISHED:
            self._on_tts_finished()
        elif event.type is EventType.RUNTIME_ERROR:
            text = str(payload.get("message") or tr.t("main.check_console"))
            self._append_message(tr.t("main.system"), text, "system")
            self._show_toast("error", tr.t("main.runtime_failed"), text)
        elif event.type in {
            EventType.MEMORY_INDEX_REBUILT,
            EventType.MEMORY_ITEM_CREATED,
            EventType.MEMORY_ITEM_PENDING,
            EventType.MEMORY_ITEM_CONFIRMED,
            EventType.MEMORY_ITEM_UPDATED,
            EventType.MEMORY_ITEM_ARCHIVED,
        }:
            self._on_config_changed({"memory-content"})
        elif event.type is EventType.TURN_FINISHED:
            self._remove_pending_assistant(str(payload.get("turn_id") or ""))
            self._record_turn_state_history()
            self._on_turn_finished()

    def _handle_assistant_finished(self, payload: dict[str, object]) -> None:
        content = str(payload.get("content") or "")
        self._replace_assistant_message(str(payload.get("message_id") or ""), content)
        phase = str(payload.get("phase") or "final")
        if phase == "task_result" or not self._event_matches_current_turn(payload):
            return
        messages = self._current_turn_state.setdefault("assistant_messages", [])
        if isinstance(messages, list):
            messages.append({"phase": phase, "content": content})
        self._current_turn_state["assistant_message"] = content

    def _handle_agent_task_status(self, payload: dict[str, object]) -> None:
        task_id = str(payload.get("task_id") or "")
        if task_id:
            self._agent_task_snapshots[task_id] = dict(payload)
            self._emit_agent_tasks_changed()
        if (
            self._permission_prompt
            and str(self._permission_prompt.get("task_id") or "") == task_id
            and str(payload.get("status") or "") != "waiting_permission"
        ):
            self._permission_prompt = {}
            self._emit_permission_changed()

    def _handle_permission_required(self, payload: dict[str, object]) -> None:
        tr = self._translator()
        self._permission_prompt = {
            "task_id": str(payload.get("task_id") or ""),
            "question_id": str(payload.get("question_id") or ""),
            "title": tr.t("main.agent_permission.title"),
            "message": str(
                payload.get("text") or tr.t("main.agent_permission.default_question")
            ),
            "engine": str(payload.get("engine") or "Agent CLI"),
            "detail": str(payload.get("detail") or ""),
            "workspace_root": str(payload.get("workspace_root") or ""),
            "options": [
                {"label": label, "value": value}
                for label, value in presentation.agent_cli_permission_options(payload)
            ],
        }
        self._emit_permission_changed()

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
            self._emit_turn_state_changed()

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

    def _decorate_agent_task(self, raw: dict[str, object]) -> dict[str, object]:
        item = dict(raw)
        tr = self._translator()
        status = str(item.get("status") or "")
        item["status_label"] = tr.t(f"main.agent_task.status.{status}")
        elapsed = max(0, int(str(item.get("elapsed_seconds") or 0)))
        if status in {"queued", "running", "waiting_permission", "cancelling", "finalizing"}:
            started_text = str(item.get("started_at") or item.get("created_at") or "")
            try:
                started_at = datetime.fromisoformat(started_text)
                elapsed = max(
                    0,
                    int((datetime.now(started_at.tzinfo) - started_at).total_seconds()),
                )
            except ValueError:
                pass
        minutes, seconds = divmod(elapsed, 60)
        item["elapsed_text"] = f"{minutes}:{seconds:02d}"
        item["can_cancel"] = status in {
            "queued",
            "running",
            "waiting_permission",
            "finalizing",
        }
        return item
