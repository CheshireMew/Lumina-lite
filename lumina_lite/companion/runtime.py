from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.companion.agent_cli_protocol import default_agent_cli_argv
from lumina_lite.companion.agent_control import (
    agent_mode_enabled,
    tool_availability,
)
from lumina_lite.companion.agent_task_store import AgentTaskStore
from lumina_lite.companion.background_agent import BackgroundAgentCoordinator
from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.conversation_publisher import ConversationPublisher
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.companion.foreground_turn import ForegroundTurnCoordinator
from lumina_lite.companion.role.models import CharacterState
from lumina_lite.companion.runtime_config_coordinator import RuntimeConfigCoordinator
from lumina_lite.companion.runtime_memory import RuntimeMemoryController
from lumina_lite.companion.runtime_service_graph import (
    RuntimeServiceGraph,
)
from lumina_lite.companion.speech_runtime import SpeechRuntime
from lumina_lite.config.ai_connections import (
    resolve_chat_connection,
    resolve_cli_connection,
)
from lumina_lite.config.connection_test import chat_connection_fingerprint
from lumina_lite.config.models import AppConfig
from lumina_lite.config.service import ConfigService
from lumina_lite.diagnostics import log_runtime_event
from lumina_lite.observability import (
    current_observability_context,
    new_trace_id,
    new_turn_id,
    observability_scope,
)
from lumina_lite.providers.stt.sensevoice import ModelPreparationStatus
from lumina_lite.providers.types import ProviderRequestError
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport

logger = logging.getLogger("lumina_lite.runtime")

USER_MESSAGE_CHARACTER_LIMIT = 8_000


def normalize_user_message(text: str) -> str:
    return text.strip()


def user_message_character_count(text: str) -> int:
    return len(text)


def bound_user_message_for_composer(text: str) -> str:
    return text[: USER_MESSAGE_CHARACTER_LIMIT + 1]


class CompanionRuntime:
    def __init__(
        self,
        *,
        config_service: ConfigService,
        event_bus: EventBus,
        service_graph: RuntimeServiceGraph,
        avatar_director: AvatarDirector,
    ) -> None:
        self._config_service = config_service
        config = config_service.config
        self._events = event_bus
        self._events.subscribe(log_runtime_event)
        self._avatar = avatar_director
        self._avatar.set_display_name(config.companion.display_name)
        self._services = service_graph
        self._services.memory.recover_incomplete_turns_at_startup()
        self._session_id = f"session_{uuid4().hex[:12]}"
        self._turn_count = 0
        self._turn_lock = threading.RLock()
        self._turn_active = threading.Event()
        self._service_graph_lock = threading.RLock()
        self._turn_cancellation_lock = threading.Lock()
        self._turn_cancellation_generation = 0
        self._shutdown_event = threading.Event()
        self._shutdown_lock = threading.Lock()
        self._config_recovery_notice_emitted = False
        self._storage_notices_emitted = False
        self._background_agent: BackgroundAgentCoordinator
        self._speech = SpeechRuntime(
            providers=self._services.providers,
            events=event_bus,
            avatar=avatar_director,
            session_id=self._session_id,
            shutdown_event=self._shutdown_event,
            service_graph_lock=self._service_graph_lock,
        )
        self._runtime_memory = RuntimeMemoryController(
            services=lambda: self._services,
            context_factory=self._context,
            shutdown_event=self._shutdown_event,
            session_id=self._session_id,
            turn_lock=self._turn_lock,
            service_graph_lock=self._service_graph_lock,
            stop_llm=self._stop_llm,
            foreground_turn_active=self._turn_active.is_set,
            background_tasks_active=lambda: bool(
                self._background_agent.active_snapshots()
            ),
            task_resume_hint=lambda: self._background_agent.session_resume_hint(),
        )
        self._conversation = ConversationPublisher(
            events=event_bus,
            services=lambda: self._services,
            avatar=avatar_director,
            schedule_conversation_curation=self._runtime_memory.schedule_curation,
        )
        self._background_agent = BackgroundAgentCoordinator(
            events=event_bus,
            services=lambda: self._services,
            speech=self._speech,
            avatar=avatar_director,
            session_id=self._session_id,
            shutdown_event=self._shutdown_event,
            context_factory=self._context,
            schedule_conversation_curation=self._runtime_memory.schedule_curation,
            conversation=self._conversation,
            task_store=AgentTaskStore(config.app.data_dir / "tasks"),
        )
        self._config_updates = RuntimeConfigCoordinator(
            config_service=config_service,
            events=event_bus,
            services=lambda: self._services,
            replace_services=self._replace_service_graph,
            avatar=avatar_director,
            speech=self._speech,
            runtime_memory=self._runtime_memory,
            background_agent=self._background_agent,
            service_graph_lock=self._service_graph_lock,
            turn_lock=self._turn_lock,
            stop_llm=self._stop_llm,
            cancel_stt_model_preparation=self.cancel_stt_model_preparation,
            cancel_agent_account_login=self.cancel_agent_account_login,
        )
        self._foreground_turn = ForegroundTurnCoordinator(
            events=event_bus,
            services=lambda: self._services,
            config=lambda: self.config,
            update_agent_settings=self.update_agent_settings,
            speech=self._speech,
            background_agent=self._background_agent,
            conversation=self._conversation,
            turn_cancelled=self._turn_cancelled,
        )

    def start(self) -> None:
        recovered_turn_ids = self._services.memory.recovered_turn_ids
        self._events.publish(
            EventType.RUNTIME_READY,
            {
                "session_id": self._session_id,
                "recovered_turn_count": len(recovered_turn_ids),
                "recovered_turn_ids": list(recovered_turn_ids),
            },
        )
        self._events.publish(EventType.SETUP_CHECK_COMPLETED, self.setup_snapshot())
        self._publish_storage_notices_if_needed()
        self._publish_config_recovery_notice_if_needed()
        self._avatar.set_state("idle")

    def submit_user_text(
        self,
        text: str,
        *,
        cancellation_token: int | None = None,
        parent_trace_id: str = "",
        submission_id: str = "",
    ) -> None:
        message = normalize_user_message(text)
        if not message:
            return
        character_count = user_message_character_count(message)
        if character_count > USER_MESSAGE_CHARACTER_LIMIT:
            self._events.publish(
                EventType.TURN_REJECTED,
                {
                    "reason": "message_too_long",
                    "character_count": character_count,
                    "character_limit": USER_MESSAGE_CHARACTER_LIMIT,
                    "submission_id": submission_id,
                },
            )
            return
        if self._shutdown_event.is_set():
            self._events.publish(
                EventType.TURN_REJECTED,
                {
                    "reason": "shutting_down",
                    "message": message,
                    "submission_id": submission_id,
                },
            )
            return
        turn_token = (
            self.turn_cancellation_token()
            if cancellation_token is None
            else cancellation_token
        )
        if self._turn_cancelled(turn_token):
            self._events.publish(
                EventType.TURN_REJECTED,
                {
                    "reason": "turn_cancelled_before_acceptance",
                    "message": message,
                    "submission_id": submission_id,
                },
            )
            return
        if not self._turn_lock.acquire(blocking=False):
            self._events.publish(
                EventType.TURN_REJECTED,
                {
                    "reason": "turn_already_running",
                    "message": message,
                    "submission_id": submission_id,
                },
            )
            return
        self._turn_active.set()
        trace_id = new_trace_id()
        turn_id = new_turn_id()
        with observability_scope(
            trace_id=trace_id,
            parent_trace_id=parent_trace_id,
            session_id=self._session_id,
            turn_id=turn_id,
            operation="companion_turn",
        ):
            context = self._context()
            turn_begun = False
            acceptance_stage = "pause"
            failure_event_published = False
            terminal_status = "completed"
            try:
                self._runtime_memory.pause_for_foreground_turn()
                acceptance_stage = "begin"
                self._services.turns.begin(context, message)
                turn_begun = True
                self._foreground_turn.run(
                    message,
                    turn_token,
                    context,
                    submission_id=submission_id,
                )
            except Exception as exc:
                if not turn_begun:
                    logger.error(
                        "TURN REJECTED BEFORE PERSISTED ACCEPTANCE | stage=%s "
                        "exception_type=%s",
                        acceptance_stage,
                        type(exc).__name__,
                        exc_info=(type(exc), exc, exc.__traceback__),
                    )
                    self._events.publish(
                        EventType.TURN_REJECTED,
                        {
                            "reason": (
                                "turn_persistence_failed"
                                if acceptance_stage == "begin"
                                else "turn_acceptance_failed"
                            ),
                            "message": message,
                            "turn_id": turn_id,
                            "submission_id": submission_id,
                        },
                    )
                else:
                    terminal_status = "failed"
                    self._publish_turn_failure(
                        context,
                        exc,
                        submission_id=submission_id,
                    )
                    failure_event_published = True
            finally:
                terminal_payload: dict[str, object] | None = None
                try:
                    if turn_begun:
                        try:
                            if self._services.turns.is_pending(context):
                                cancelled = self._turn_cancelled(turn_token)
                                finalized = (
                                    self._services.turns.interrupt(context)
                                    if cancelled
                                    else self._services.turns.fail(
                                        context,
                                        kind="incomplete_turn",
                                        detail=(
                                            "回合在没有生成最终结果的情况下结束；"
                                            "输入已保留，不会自动重试。"
                                        ),
                                    )
                                )
                                terminal_status = (
                                    "interrupted" if cancelled else "failed"
                                )
                                if not finalized:
                                    raise RuntimeError(
                                        f"turn_finalization_failed:{turn_id}"
                                    )
                        except Exception as finalization_error:
                            terminal_status = "persistence_failed"
                            logger.error(
                                "TURN FINALIZATION STORAGE FAILED | turn_id=%s",
                                turn_id,
                                exc_info=(
                                    type(finalization_error),
                                    finalization_error,
                                    finalization_error.__traceback__,
                                ),
                            )
                            if not failure_event_published:
                                self._events.publish(
                                    EventType.TURN_FAILED,
                                    {
                                        "kind": "turn_persistence_failed",
                                        "exception_type": type(
                                            finalization_error
                                        ).__name__,
                                        "detail": (
                                            "回合结果暂时无法写入对话记录；输入仍保留在"
                                            "待恢复状态。"
                                        ),
                                        "status_code": 0,
                                        "turn_id": turn_id,
                                        "submission_id": submission_id,
                                    },
                                )
                        try:
                            self._avatar.set_state("idle")
                        finally:
                            self._turn_count += 1
                            terminal_payload = {
                                "session_id": self._session_id,
                                "trace_id": trace_id,
                                "parent_trace_id": parent_trace_id,
                                "turn_id": turn_id,
                                "submission_id": submission_id,
                                "terminal_status": terminal_status,
                            }
                finally:
                    self._turn_active.clear()
                    self._turn_lock.release()
                    self._runtime_memory.schedule_curation()
                    if terminal_payload is not None:
                        self._events.publish(
                            EventType.TURN_FINISHED,
                            terminal_payload,
                        )

    def _publish_turn_failure(
        self,
        context: CompanionContext,
        exc: Exception,
        *,
        submission_id: str = "",
    ) -> None:
        logger.error(
            "TURN FAILED | exception_type=%s",
            type(exc).__name__,
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        if isinstance(exc, ProviderRequestError):
            payload = {
                "kind": exc.kind,
                "exception_type": type(exc).__name__,
                "detail": exc.detail,
                "status_code": exc.status_code,
            }
        else:
            payload = {
                "kind": "unexpected",
                "exception_type": type(exc).__name__,
                "detail": str(exc),
                "status_code": 0,
            }
        payload["turn_id"] = current_observability_context().turn_id
        payload["submission_id"] = submission_id
        status_code = exc.status_code if isinstance(exc, ProviderRequestError) else 0
        try:
            persisted = self._services.turns.fail(
                context,
                kind=str(payload["kind"]),
                detail=str(payload["detail"]),
                exception_type=str(payload["exception_type"]),
                status_code=status_code,
            )
            if not persisted:
                raise RuntimeError(
                    f"turn_failure_persistence_failed:{context.turn_id}"
                )
        except Exception as persistence_error:
            logger.error(
                "TURN FAILURE EVENT PUBLISHED WITHOUT TERMINAL STORAGE | "
                "turn_id=%s",
                context.turn_id,
                exc_info=(
                    type(persistence_error),
                    persistence_error,
                    persistence_error.__traceback__,
                ),
            )
            payload["persistence_error"] = type(persistence_error).__name__
        self._events.publish(EventType.TURN_FAILED, payload)

    def interrupt(self) -> None:
        self._cancel_turns()
        self._stop_llm()
        self._speech.invalidate_tts()
        self._events.publish(EventType.TURN_STATUS, {"status": "idle", "message": "已中断"})
        self._avatar.set_state("idle")

    def cancel_audio(self) -> None:
        self._speech.cancel_audio()

    def cancel_stt(self) -> None:
        self._speech.cancel_stt()

    def turn_active(self) -> bool:
        return self._turn_active.is_set()

    def turn_cancellation_token(self) -> int:
        with self._turn_cancellation_lock:
            return self._turn_cancellation_generation

    def _cancel_turns(self) -> int:
        with self._turn_cancellation_lock:
            self._turn_cancellation_generation += 1
            return self._turn_cancellation_generation

    def _turn_cancelled(self, cancellation_token: int) -> bool:
        with self._turn_cancellation_lock:
            return cancellation_token != self._turn_cancellation_generation

    def _stop_llm(self) -> None:
        with self._service_graph_lock:
            stop_llm = getattr(self._services.providers.llm, "stop", None)
            if callable(stop_llm):
                stop_llm()

    def request_shutdown(self) -> None:
        with self._shutdown_lock:
            first_request = not self._shutdown_event.is_set()
            self._shutdown_event.set()
        if not first_request:
            return
        self._cancel_turns()
        self._stop_llm()
        self.cancel_stt_model_preparation()
        self.cancel_agent_account_login()
        self._background_agent.request_shutdown()
        with self._service_graph_lock:
            self._services.agent_runtime.cancel()
        self._speech.request_shutdown()
        self._runtime_memory.request_shutdown()

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        agent_report = self._background_agent.wait_for_shutdown(deadline)
        speech_report = self._speech.wait_for_shutdown(deadline)
        curation_report = self._runtime_memory.wait_for_shutdown(deadline)
        return ShutdownReport.combine(
            agent_report,
            speech_report,
            curation_report,
        )

    def _context(self) -> CompanionContext:
        companion = self.config.companion
        observability = current_observability_context()
        return CompanionContext(
            user_id=companion.user_id,
            user_name=companion.user_name,
            avatar_id=(
                self._services.avatar.active_avatar_id
                or companion.avatar_id
            ),
            session_id=self._session_id,
            turn_id=observability.turn_id,
            trace_id=observability.trace_id,
            parent_trace_id=observability.parent_trace_id,
            workspace_root=str(self.config.agent.workspace_root),
        )

    @property
    def config(self) -> AppConfig:
        with self._service_graph_lock:
            return self._config_service.config

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def config_path(self) -> Path | None:
        return self._config_service.path

    def diagnostic_snapshot(self) -> dict[str, object]:
        storage_corruption: dict[str, list[dict[str, object]]] = {
            source: [dict(item) for item in issues]
            for source, issues in (
                self._services.memory.storage_corruption_status().items()
            )
        }
        storage_corruption["role_state"] = [
            {key: value for key, value in item.items()}
            for item in (
                self._services.role_harness.state_store.corruption_status()
            )
        ]
        storage_corruption["conversation_curation_state"] = [
            {key: value for key, value in item.items()}
            for item in (
                self._services.conversation_curator.storage_corruption_status()
            )
        ]
        return {
            "session_id": self._session_id,
            "turn_count": self._turn_count,
            "turn_active": self._turn_active.is_set(),
            "stt_session_active": self.stt_session_active(),
            "active_agent_tasks": self._background_agent.active_snapshots(),
            "agent_task_storage": self._background_agent.storage_diagnostics(),
            "capabilities": self.capability_snapshot(),
            "setup": self.setup_snapshot(),
            "memory": {
                "active_items": (
                    memory_counts := self._services.memory.memory_item_counts()
                )["active"],
                "pending_items": memory_counts["pending"],
                "audit_records": self._services.memory.memory_audit_count(),
                "storage_corruption": storage_corruption,
            },
        }

    def memory_snapshot(self) -> dict[str, str]:
        return self._runtime_memory.memory_snapshot()

    def conversation_curation_recovery(self) -> dict[str, object]:
        return self._runtime_memory.conversation_curation_recovery()

    def reset_conversation_curation_state(self) -> str:
        return self._runtime_memory.reset_conversation_curation_state()

    def recent_history(
        self,
        limit: int = 50,
        *,
        before: str | None = None,
    ) -> list[dict[str, object]]:
        return self._runtime_memory.recent_history(limit, before=before)

    def history_dates(self) -> list[str]:
        return self._runtime_memory.history_dates()

    def history_for_date(
        self,
        day: str,
        *,
        limit: int,
        before: str | None = None,
    ) -> dict[str, object]:
        return self._runtime_memory.history_for_date(
            day,
            limit=limit,
            before=before,
        )

    def history_archive_directory(self) -> str:
        return self._runtime_memory.history_archive_directory()

    def clear_conversation_history(self) -> int:
        return self._runtime_memory.clear_conversation_history()

    def memory_items_page(
        self,
        *,
        status: str = "",
        category: str = "",
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, object]:
        return self._runtime_memory.memory_items_page(
            status=status,
            category=category,
            page=page,
            page_size=page_size,
        )

    def _publish_config_recovery_notice_if_needed(self) -> None:
        if self._config_recovery_notice_emitted:
            return
        recovery = self.config.config_recovery
        if not recovery.recovered:
            return
        self._config_recovery_notice_emitted = True
        self._events.publish(
            EventType.CONFIG_RECOVERY_NOTICE,
            {
                "session_id": self._session_id,
                "reason": recovery.reason,
                "source_path": recovery.source_path,
                "invalid_fields": list(recovery.invalid_fields),
            },
        )

    def _publish_storage_notices_if_needed(self) -> None:
        if self._storage_notices_emitted:
            return
        self._storage_notices_emitted = True
        self._background_agent.publish_storage_notice()
        issues = self._services.conversation_curator.storage_corruption_status()
        if not issues:
            return
        files = sorted(
            {
                Path(str(item.get("path") or "")).name
                for item in issues
                if str(item.get("path") or "")
            }
        )
        self._events.publish(
            EventType.RUNTIME_ERROR,
            {
                "kind": "conversation_curation_state_corrupt",
                "message": (
                    "对话整理进度记录已损坏。原文件已保留；显式重置前，"
                    "后台整理不会运行，也不会重放旧对话。"
                ),
                "files": files,
                "count": len(issues),
            },
        )

    def create_memory_item(
        self,
        *,
        category: str,
        content: str,
        scope_kind: str = "global",
    ) -> str:
        return self._runtime_memory.create_memory_item(
            category=category,
            content=content,
            scope_kind=scope_kind,
        )

    def archive_memory_item(self, memory_id: str) -> bool:
        return self._runtime_memory.archive_memory_item(memory_id)

    def confirm_memory_item(self, memory_id: str) -> bool:
        return self._runtime_memory.confirm_memory_item(memory_id)

    def confirm_pending_memory_items(self) -> list[dict[str, object]]:
        return self._runtime_memory.confirm_pending_memory_items()

    def archive_pending_memory_items(self) -> list[dict[str, object]]:
        return self._runtime_memory.archive_pending_memory_items()

    def update_memory_item_content(
        self,
        memory_id: str,
        content: str,
        *,
        scope_kind: str | None = None,
    ) -> bool:
        return self._runtime_memory.update_memory_item_content(
            memory_id,
            content,
            scope_kind=scope_kind,
        )

    def rebuild_memory_index(self) -> int:
        return self._runtime_memory.rebuild_memory_index()

    def capability_snapshot(self) -> dict[str, dict[str, object]]:
        with self._service_graph_lock:
            status = self._services.providers.capability_status()
            status["agent"] = self._services.agent_runtime.capability_status()
            return status

    def agent_account_status(self) -> AgentAccountStatus:
        with self._service_graph_lock:
            agent_runtime = self._services.agent_runtime
        return agent_runtime.account_status()

    def login_agent_account(
        self,
        on_status: Callable[[AgentAccountStatus], None] | None = None,
    ) -> AgentAccountStatus:
        with self._service_graph_lock:
            agent_runtime = self._services.agent_runtime
        return agent_runtime.login_account(on_status)

    def cancel_agent_account_login(self) -> None:
        with self._service_graph_lock:
            agent_runtime = self._services.agent_runtime
        agent_runtime.cancel_account_login()

    def setup_snapshot(self) -> dict[str, object]:
        with self._service_graph_lock:
            config = self._config_service.config
            agent = config.agent
            agent_is_enabled = agent_mode_enabled(config)
            chat_connection = resolve_chat_connection(config.ai)
            current_chat_fingerprint = chat_connection_fingerprint(chat_connection)
            chat_verified = bool(
                config.ai.chat_verification_revision > 0
                and config.ai.chat_verified_fingerprint == current_chat_fingerprint
            )
            execution_connection = resolve_cli_connection(
                config.ai,
                agent.cli_id,
                agent.auth_mode,
            )
            workspace_root = self._services.agent_runtime.workspace_root
            workspace = {
                "path": str(workspace_root),
                "exists": workspace_root.is_dir(),
                "created": False,
                "error": "",
            }
        required_tools: dict[str, dict[str, object]] = {}
        if agent_is_enabled:
            default_command = default_agent_cli_argv(agent.cli_id)
            executable = str(default_command[0]) if default_command else agent.cli_id
            required_tools[executable] = tool_availability(executable)
        return {
            "tools": required_tools,
            "workspace_exists": bool(workspace.get("exists")),
            "workspace_required": agent_is_enabled,
            "workspace": workspace,
            "chat_provider": {
                "profile_id": chat_connection.profile_id,
                "name": chat_connection.name,
                "model": chat_connection.model,
                "endpoint": chat_connection.endpoint,
                "configured": chat_connection.available,
                "available": chat_connection.available,
                "verified": chat_verified,
                "verification_revision": config.ai.chat_verification_revision,
                "reason": chat_connection.reason,
                "reason_code": chat_connection.reason_code,
                "credential_source": chat_connection.credential_source,
            },
            "execution": {
                "cli_id": agent.cli_id,
                "auth_mode": agent.auth_mode,
                "required": agent_is_enabled,
                "profile_id": execution_connection.profile_id,
                "name": execution_connection.name,
                "configured": (
                    not agent_is_enabled or execution_connection.available
                ),
                "available": execution_connection.available,
                "reason": execution_connection.reason,
                "reason_code": execution_connection.reason_code,
                "credential_source": execution_connection.credential_source,
            },
        }

    def answer_agent_permission(self, question_id: str, answer: str) -> bool:
        return self._background_agent.answer_permission(question_id, answer)

    def active_agent_tasks(self) -> list[dict[str, object]]:
        return self._background_agent.active_snapshots()

    def agent_task_history(
        self,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, object]:
        return self._background_agent.task_history(page=page, page_size=page_size)

    def agent_task_detail(self, task_id: str) -> dict[str, object] | None:
        return self._background_agent.task_detail(task_id)

    def retry_agent_task(self, task_id: str) -> str:
        return self._background_agent.retry(task_id)

    def cancel_agent_task(self, task_id: str = "") -> bool:
        return self._background_agent.cancel(task_id)

    def wait_for_agent_tasks(self, timeout: float | None = None) -> bool:
        return self._background_agent.wait_for_idle(timeout)

    def role_state_snapshot(self) -> dict[str, object]:
        with self._service_graph_lock:
            return self._services.role_harness.state_store.read().to_dict()

    def set_manual_character_axes(self, values: dict[str, object]) -> dict[str, object]:
        with self._service_graph_lock:
            with self._services.memory.mutation_transaction():
                state = self._services.role_harness.state_store.set_manual_character_axes(
                    CharacterState.from_dict(values)
                )
            return state.to_dict()

    def save_manual_role_tendency(
        self,
        content: str,
        *,
        tendency_id: str = "",
    ) -> dict[str, object]:
        with self._service_graph_lock:
            with self._services.memory.mutation_transaction():
                return self._services.role_harness.state_store.save_manual_tendency(
                    content,
                    tendency_id=tendency_id,
                ).to_dict()

    def archive_manual_role_tendency(self, tendency_id: str) -> bool:
        with self._service_graph_lock:
            with self._services.memory.mutation_transaction():
                return self._services.role_harness.state_store.archive_manual_tendency(
                    tendency_id
                )

    def reset_automatic_role_growth(self) -> dict[str, object]:
        with self._service_graph_lock:
            with self._services.memory.mutation_transaction():
                return (
                    self._services.role_harness.state_store.reset_automatic_growth().to_dict()
                )

    def clear_config_recovery_status(self) -> None:
        self._config_service.clear_recovery_status()
        self._config_recovery_notice_emitted = False

    def config_mutation_status(self) -> dict[str, object]:
        """Report runtime activity that can unblock a deferred configuration write."""

        reasons: list[str] = []
        turn_lock_available = self._turn_lock.acquire(blocking=False)
        if turn_lock_available:
            self._turn_lock.release()
        if self._turn_active.is_set() or not turn_lock_available:
            reasons.append("foreground_turn_active")
        if self._speech.stt_session_active():
            reasons.append("voice_input_active")
        active_background_tasks = self._background_agent.active_snapshots()
        if active_background_tasks:
            reasons.append("background_task_active")
        return {
            "blocked": bool(reasons),
            "reasons": reasons,
            "active_background_task_count": len(active_background_tasks),
        }

    def apply_config_patch(self, patch: dict[str, object], *, persist: bool = True) -> Path | None:
        current_trace = current_observability_context()
        with observability_scope(
            trace_id=current_trace.trace_id or new_trace_id("trace_config"),
            session_id=self._session_id,
            operation="config_change",
        ):
            return self._apply_config_patch_scoped(patch, persist=persist)

    def _apply_config_patch_scoped(
        self,
        patch: dict[str, object],
        *,
        persist: bool,
    ) -> Path | None:
        return self._config_updates.apply(patch, persist=persist)

    def update_agent_settings(
        self,
        *,
        mode: str | None = None,
        workspace_root: str | Path | None = None,
        cli_id: str | None = None,
        auth_mode: str | None = None,
        permission_mode: str | None = None,
    ) -> None:
        self._config_updates.update_agent_settings(
            mode=mode,
            workspace_root=workspace_root,
            cli_id=cli_id,
            auth_mode=auth_mode,
            permission_mode=permission_mode,
        )

    def _replace_service_graph(self, services: RuntimeServiceGraph) -> None:
        self._services = services

    def stt_available(self) -> bool:
        return self._speech.stt_available()

    def stt_unavailable_reason(self) -> str:
        return self._speech.stt_unavailable_reason()

    def stt_model_ready(self) -> bool:
        return self._speech.stt_model_ready()

    def stt_model_preparation_status(self) -> ModelPreparationStatus:
        with self._service_graph_lock:
            provider = self._services.providers.stt
            configured_provider = self._config_service.config.providers.stt
        status_reader = getattr(provider, "model_preparation_status", None)
        if callable(status_reader):
            status = status_reader()
            if isinstance(status, ModelPreparationStatus):
                return status
            return ModelPreparationStatus(
                phase="unavailable",
                message="STT 模型准备状态无效。",
                error="invalid_model_preparation_status",
            )
        if configured_provider == "none":
            return ModelPreparationStatus(
                phase="not_required",
                message="语音输入已关闭，不需要准备模型。",
            )
        if bool(getattr(provider, "available", False)):
            return ModelPreparationStatus(
                phase="not_required",
                message="当前语音识别服务不需要单独准备模型。",
            )
        reason = str(getattr(provider, "unavailable_reason", "") or "").strip()
        return ModelPreparationStatus(
            phase="unavailable",
            message=reason or "当前语音识别服务不可用。",
            error=reason or "stt_provider_unavailable",
        )

    def prepare_stt_model(
        self,
        on_status: Callable[[ModelPreparationStatus], None] | None = None,
    ) -> ModelPreparationStatus:
        with self._service_graph_lock:
            provider = self._services.providers.stt
        prepare = getattr(provider, "prepare_model", None)
        if not callable(prepare):
            status = self.stt_model_preparation_status()
            if on_status is not None:
                on_status(status)
            return status
        status = prepare(on_status=on_status)
        if isinstance(status, ModelPreparationStatus):
            return status
        return ModelPreparationStatus(
            phase="unavailable",
            message="STT 模型准备结果无效。",
            error="invalid_model_preparation_status",
        )

    def cancel_stt_model_preparation(self) -> None:
        with self._service_graph_lock:
            provider = self._services.providers.stt
        cancel = getattr(provider, "cancel_model_preparation", None)
        if callable(cancel):
            cancel()

    def stt_cancellation_token(self) -> int:
        return self._speech.stt_cancellation_token()

    def start_stt_session(self, cancellation_token: int) -> None:
        self._speech.start_stt_session(cancellation_token)

    def finish_stt_session(self) -> None:
        self._speech.finish_stt_session()

    def stt_session_active(self) -> bool:
        return self._speech.stt_session_active()

    def stt_trace_id(self) -> str:
        return self._speech.stt_trace_id()

    def transcribe_user_audio(self, audio_data: object) -> str:
        return self._speech.transcribe_user_audio(audio_data)

    def play_avatar_motion(self, motion: str, *, loop: bool | None = None) -> int:
        return self._avatar.set_state(motion, loop=loop)

    def return_avatar_idle(self) -> None:
        self._avatar.set_state("idle")
