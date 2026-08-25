from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.events import EventType
from lumina_lite.memory.conversation_history_store import ConversationHistoryStore


class ConversationTurnService:
    """Owns the durable history schema and every conversation-turn transition."""

    def __init__(
        self,
        *,
        history: ConversationHistoryStore,
        state_lock: threading.RLock,
        recent_turn_limit: int,
        publish_event: Callable[[EventType, dict[str, object]], None],
    ) -> None:
        self._history = history
        self._state_lock = state_lock
        self._recent_turn_limit = recent_turn_limit
        self._publish_event = publish_event
        self._last_created_at = history.latest_turn_timestamp()
        self._recovered_turn_ids: tuple[str, ...] = ()
        self._startup_recovery_completed = False

    @property
    def recovered_turn_ids(self) -> tuple[str, ...]:
        return self._recovered_turn_ids

    def recover_incomplete_at_startup(self) -> tuple[str, ...]:
        with self._state_lock:
            if not self._startup_recovery_completed:
                self._recovered_turn_ids = tuple(
                    self._history.recover_incomplete_turns()
                )
                self._startup_recovery_completed = True
            return self._recovered_turn_ids

    @property
    def recent_turn_limit(self) -> int:
        with self._state_lock:
            return self._recent_turn_limit

    def list_recent(
        self,
        limit: int | None = None,
        *,
        before: str | None = None,
    ) -> list[dict[str, object]]:
        with self._state_lock:
            effective_limit = limit or self._recent_turn_limit
        return self._history.list_turns(effective_limit, before=before)

    def search(
        self,
        query: str,
        limit: int = 5,
        **filters: str,
    ) -> list[dict[str, object]]:
        return self._history.search(query, limit, **filters)

    def dates(self) -> list[str]:
        return self._history.list_dates()

    def for_date(
        self,
        day: str,
        *,
        limit: int,
        before: str | None = None,
    ) -> dict[str, object]:
        return self._history.list_turns_for_date(
            day,
            limit=limit,
            before=before,
        )

    @property
    def archive_directory(self) -> str:
        return str(self._history.archive_directory)

    def list_after(self, turn_id: str, *, limit: int) -> list[dict[str, object]]:
        return self._history.list_turns_after(turn_id, limit=limit)

    def count_after(self, turn_id: str) -> int:
        return self._history.count_turns_after(turn_id)

    def clear(self) -> int:
        with self._state_lock:
            cleared_turns = self._history.clear()
            self._last_created_at = None
        return cleared_turns

    def record_completed(
        self,
        *,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
        role_metadata: dict[str, object] | None = None,
    ) -> str:
        """Import an already completed turn, including fixtures and migrations."""

        with self._state_lock:
            turn_id = self._history.append_turn(
                context=context,
                user_message=user_message,
                assistant_message=assistant_message,
                created_at=self._next_created_at(),
                status="completed",
                role_metadata=role_metadata,
            )
        self._publish_event(
            EventType.MEMORY_TURN_RECORDED,
            {
                "turn_id": turn_id,
                "session_id": context.session_id,
                "status": "completed",
            },
        )
        return turn_id

    def record_completed_idempotent(
        self,
        *,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
        role_metadata: dict[str, object],
        delivery_id: str,
    ) -> tuple[str, dict[str, object], bool]:
        with self._state_lock:
            turn_id, persisted, created = self._history.append_completed_turn_idempotent(
                context=context,
                user_message=user_message,
                assistant_message=assistant_message,
                created_at=self._next_created_at(),
                role_metadata=role_metadata,
                delivery_id=delivery_id,
            )
        if created:
            self._publish_event(
                EventType.MEMORY_TURN_RECORDED,
                {
                    "turn_id": turn_id,
                    "session_id": context.session_id,
                    "status": "completed",
                    "delivery_id": delivery_id,
                },
            )
        return turn_id, persisted, created

    def begin(self, *, context: CompanionContext, user_message: str) -> str:
        with self._state_lock:
            return self._history.append_turn(
                context=context,
                user_message=user_message,
                assistant_message="",
                created_at=self._next_created_at(),
                status="pending",
            )

    def complete(
        self,
        turn_id: str,
        assistant_message: str,
        *,
        role_metadata: dict[str, object] | None = None,
    ) -> bool:
        with self._state_lock:
            completed = self._history.complete_turn(
                turn_id,
                assistant_message,
                role_metadata=role_metadata,
            )
        if completed:
            self._publish_event(
                EventType.MEMORY_TURN_RECORDED,
                {"turn_id": turn_id, "status": "completed"},
            )
        return completed

    def fail(
        self,
        turn_id: str,
        *,
        kind: str,
        detail: str,
        exception_type: str = "",
        status_code: int = 0,
    ) -> bool:
        with self._state_lock:
            return self._history.fail_turn(
                turn_id,
                status="failed",
                failure={
                    "kind": kind,
                    "detail": detail,
                    "exception_type": exception_type,
                    "status_code": status_code,
                },
            )

    def interrupt(
        self,
        turn_id: str,
        *,
        kind: str = "user_interrupt",
        detail: str = "用户中断了该回合；输入已保留，但没有生成完整回复。",
    ) -> bool:
        with self._state_lock:
            return self._history.fail_turn(
                turn_id,
                status="interrupted",
                failure={"kind": kind, "detail": detail},
            )

    def update_assistant_message(
        self,
        turn_id: str,
        assistant_message: str,
    ) -> bool:
        with self._state_lock:
            return self._history.update_turn_assistant(
                turn_id,
                assistant_message,
            )

    def corruption_status(self) -> list[dict[str, object]]:
        return self._history.corruption_status()

    def _next_created_at(self) -> datetime:
        created_at = datetime.now(timezone.utc)
        if self._last_created_at is not None and created_at <= self._last_created_at:
            created_at = self._last_created_at + timedelta(microseconds=1)
        self._last_created_at = created_at
        return created_at
