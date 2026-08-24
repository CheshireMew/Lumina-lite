from __future__ import annotations

import threading

from lumina_lite.contracts.context import CompanionContext
from lumina_lite.memory.turn_service import ConversationTurnService


class TurnRepository:
    """Owns the persisted lifecycle of every accepted conversation turn."""

    def __init__(self, turns: ConversationTurnService) -> None:
        self._turns = turns
        self._lock = threading.RLock()
        self._pending_turn_ids: set[str] = set()

    def begin(
        self,
        context: CompanionContext,
        user_message: str,
    ) -> str:
        turn_id = self._turns.begin(
            context=context,
            user_message=user_message,
        )
        if not turn_id:
            raise RuntimeError("turn_begin_returned_empty_id")
        with self._lock:
            self._pending_turn_ids.add(turn_id)
        return turn_id

    def complete(
        self,
        context: CompanionContext,
        assistant_message: str,
        role_metadata: dict[str, object] | None = None,
    ) -> bool:
        if not self.is_pending(context):
            return True
        completed = self._turns.complete(
            context.turn_id,
            assistant_message=assistant_message,
            role_metadata=role_metadata,
        )
        if completed:
            self._mark_terminal(context.turn_id)
        return completed

    def record_completed_idempotent(
        self,
        context: CompanionContext,
        *,
        user_message: str,
        assistant_message: str,
        role_metadata: dict[str, object],
        delivery_id: str,
    ) -> tuple[str, dict[str, object], bool]:
        return self._turns.record_completed_idempotent(
            context=context,
            user_message=user_message,
            assistant_message=assistant_message,
            role_metadata=role_metadata,
            delivery_id=delivery_id,
        )

    def fail(
        self,
        context: CompanionContext,
        *,
        kind: str,
        detail: str,
        exception_type: str = "",
        status_code: int = 0,
    ) -> bool:
        if not self.is_pending(context):
            return True
        failed = self._turns.fail(
            context.turn_id,
            kind=kind,
            detail=detail,
            exception_type=exception_type,
            status_code=status_code,
        )
        if failed:
            self._mark_terminal(context.turn_id)
        return failed

    def interrupt(self, context: CompanionContext) -> bool:
        if not self.is_pending(context):
            return True
        interrupted = self._turns.interrupt(context.turn_id)
        if interrupted:
            self._mark_terminal(context.turn_id)
        return interrupted

    def is_pending(self, context: CompanionContext) -> bool:
        with self._lock:
            return context.turn_id in self._pending_turn_ids

    def _mark_terminal(self, turn_id: str) -> None:
        with self._lock:
            self._pending_turn_ids.discard(turn_id)
