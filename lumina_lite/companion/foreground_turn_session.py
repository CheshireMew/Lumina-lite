from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Protocol

from lumina_lite.companion.agent_control import runtime_command_from_message
from lumina_lite.companion.runtime_service_graph import RuntimeServiceGraph
from lumina_lite.companion.user_message import (
    USER_MESSAGE_CHARACTER_LIMIT,
    normalize_user_message,
    user_message_character_count,
)
from lumina_lite.config.chat_availability import ChatAvailabilitySnapshot
from lumina_lite.config.models import AppConfig
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.events import EventBus, EventType
from lumina_lite.contracts.providers import ProviderRequestError
from lumina_lite.observability import (
    current_observability_context,
    new_trace_id,
    new_turn_id,
    observability_scope,
)

logger = logging.getLogger("lumina_lite.runtime")


class TurnRunner(Protocol):
    def run(
        self,
        message: str,
        cancellation_token: int,
        context: CompanionContext,
        *,
        submission_id: str = "",
    ) -> None: ...


class ForegroundMemoryCoordinator(Protocol):
    def pause_for_foreground_turn(self) -> None: ...

    def schedule_curation(self) -> None: ...


class AvatarStateController(Protocol):
    def set_state(self, state: str) -> object: ...


class ForegroundTurnSession:
    """Owns acceptance, persistence, and finalization for foreground turns."""

    def __init__(
        self,
        *,
        events: EventBus,
        services: Callable[[], RuntimeServiceGraph],
        config: Callable[[], AppConfig],
        context_factory: Callable[[], CompanionContext],
        chat_availability: Callable[[], ChatAvailabilitySnapshot],
        shutting_down: Callable[[], bool],
        turn_lock: threading.RLock,
        turn_active: threading.Event,
        runtime_memory: ForegroundMemoryCoordinator,
        turn_runner: TurnRunner,
        avatar: AvatarStateController,
        session_id: str,
        cancellation_token: Callable[[], int],
        turn_cancelled: Callable[[int], bool],
    ) -> None:
        self._events = events
        self._services = services
        self._config = config
        self._context_factory = context_factory
        self._chat_availability = chat_availability
        self._shutting_down = shutting_down
        self._turn_lock = turn_lock
        self._turn_active = turn_active
        self._runtime_memory = runtime_memory
        self._turn_runner = turn_runner
        self._avatar = avatar
        self._session_id = session_id
        self._cancellation_token = cancellation_token
        self._turn_cancelled = turn_cancelled
        self._turn_count = 0

    @property
    def turn_count(self) -> int:
        return self._turn_count

    def submit(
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
        if self._shutting_down():
            self._reject(
                "shutting_down",
                message=message,
                submission_id=submission_id,
            )
            return
        chat = self._chat_availability()
        if (
            not bool(chat.get("available"))
            and runtime_command_from_message(
                message,
                cli_id=self._config().agent.cli_id,
            )
            is None
        ):
            self._reject(
                str(chat.get("reason_code") or "chat_unavailable"),
                message=message,
                detail=str(chat.get("reason") or ""),
                submission_id=submission_id,
            )
            return
        turn_token = (
            self._cancellation_token()
            if cancellation_token is None
            else cancellation_token
        )
        if self._turn_cancelled(turn_token):
            self._reject(
                "turn_cancelled_before_acceptance",
                message=message,
                submission_id=submission_id,
            )
            return
        if not self._turn_lock.acquire(blocking=False):
            self._reject(
                "turn_already_running",
                message=message,
                submission_id=submission_id,
            )
            return
        self._turn_active.set()
        self._run_accepted_turn(
            message,
            turn_token=turn_token,
            parent_trace_id=parent_trace_id,
            submission_id=submission_id,
        )

    def _run_accepted_turn(
        self,
        message: str,
        *,
        turn_token: int,
        parent_trace_id: str,
        submission_id: str,
    ) -> None:
        trace_id = new_trace_id()
        turn_id = new_turn_id()
        with observability_scope(
            trace_id=trace_id,
            parent_trace_id=parent_trace_id,
            session_id=self._session_id,
            turn_id=turn_id,
            operation="companion_turn",
        ):
            context = self._context_factory()
            turn_begun = False
            acceptance_stage = "pause"
            failure_event_published = False
            terminal_status = "completed"
            try:
                self._runtime_memory.pause_for_foreground_turn()
                acceptance_stage = "begin"
                self._services().turns.begin(context, message)
                turn_begun = True
                self._turn_runner.run(
                    message,
                    turn_token,
                    context,
                    submission_id=submission_id,
                )
            except Exception as exc:
                if not turn_begun:
                    self._publish_acceptance_failure(
                        stage=acceptance_stage,
                        message=message,
                        turn_id=turn_id,
                        submission_id=submission_id,
                        exc=exc,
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
                        terminal_status = self._finalize_pending_turn(
                            context,
                            turn_token=turn_token,
                            terminal_status=terminal_status,
                            failure_event_published=failure_event_published,
                            submission_id=submission_id,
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
                        self._events.publish(EventType.TURN_FINISHED, terminal_payload)

    def _finalize_pending_turn(
        self,
        context: CompanionContext,
        *,
        turn_token: int,
        terminal_status: str,
        failure_event_published: bool,
        submission_id: str,
    ) -> str:
        try:
            if not self._services().turns.is_pending(context):
                return terminal_status
            cancelled = self._turn_cancelled(turn_token)
            finalized = (
                self._services().turns.interrupt(context)
                if cancelled
                else self._services().turns.fail(
                    context,
                    kind="incomplete_turn",
                    detail=(
                        "回合在没有生成最终结果的情况下结束；"
                        "输入已保留，不会自动重试。"
                    ),
                )
            )
            if not finalized:
                raise RuntimeError(f"turn_finalization_failed:{context.turn_id}")
            return "interrupted" if cancelled else "failed"
        except Exception as finalization_error:
            logger.error(
                "TURN FINALIZATION STORAGE FAILED | turn_id=%s",
                context.turn_id,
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
                        "exception_type": type(finalization_error).__name__,
                        "detail": (
                            "回合结果暂时无法写入对话记录；"
                            "输入仍保留在待恢复状态。"
                        ),
                        "status_code": 0,
                        "turn_id": context.turn_id,
                        "submission_id": submission_id,
                    },
                )
            return "persistence_failed"

    def _publish_acceptance_failure(
        self,
        *,
        stage: str,
        message: str,
        turn_id: str,
        submission_id: str,
        exc: Exception,
    ) -> None:
        logger.error(
            "TURN REJECTED BEFORE PERSISTED ACCEPTANCE | stage=%s "
            "exception_type=%s",
            stage,
            type(exc).__name__,
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        self._events.publish(
            EventType.TURN_REJECTED,
            {
                "reason": (
                    "turn_persistence_failed"
                    if stage == "begin"
                    else "turn_acceptance_failed"
                ),
                "message": message,
                "turn_id": turn_id,
                "submission_id": submission_id,
            },
        )

    def _publish_turn_failure(
        self,
        context: CompanionContext,
        exc: Exception,
        *,
        submission_id: str,
    ) -> None:
        logger.error(
            "TURN FAILED | exception_type=%s",
            type(exc).__name__,
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        if isinstance(exc, ProviderRequestError):
            payload: dict[str, object] = {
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
            persisted = self._services().turns.fail(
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

    def _reject(
        self,
        reason: str,
        *,
        message: str,
        submission_id: str,
        detail: str = "",
    ) -> None:
        payload = {
            "reason": reason,
            "message": message,
            "submission_id": submission_id,
        }
        if detail:
            payload["detail"] = detail
        self._events.publish(EventType.TURN_REJECTED, payload)
