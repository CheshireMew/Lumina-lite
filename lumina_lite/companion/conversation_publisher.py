from __future__ import annotations

import logging
import re
from collections.abc import Callable

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.companion.role import ConversationTurnEnvelope
from lumina_lite.companion.role.models import (
    CommitmentIntent,
    CommitmentIntentAction,
    MemoryIntent,
    MemoryIntentAction,
)
from lumina_lite.companion.runtime_service_graph import RuntimeServiceGraph
from lumina_lite.companion.turn_support import (
    message_event_context,
    new_message_id,
    publish_assistant_finished,
    role_history_metadata,
)
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.context_pack import ContextPack
from lumina_lite.contracts.events import EventBus, EventType, TurnStatusMessageCode
from lumina_lite.memory.evidence import MemoryEvidence
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.observability import current_observability_context
from lumina_lite.storage_transaction import storage_transaction

MEMORY_WRITE_FAILURE_SPEECH = "这条记忆没有写入成功，请稍后再试。"
COMMITMENT_WRITE_FAILURE_SPEECH = "这件事没有保存成功，请稍后再试。"
logger = logging.getLogger("lumina_lite.runtime.conversation_publisher")


class _MemoryIntentApplyFailed(RuntimeError):
    pass


class ConversationPublisher:
    """Publishes role decisions and completed conversation messages."""

    def __init__(
        self,
        *,
        events: EventBus,
        services: Callable[[], RuntimeServiceGraph],
        avatar: AvatarDirector,
        schedule_conversation_curation: Callable[[], None],
    ) -> None:
        self._events = events
        self._services = services
        self._avatar = avatar
        self._schedule_conversation_curation = schedule_conversation_curation

    def activate_role_turn(self, role_turn: ConversationTurnEnvelope) -> str:
        payload = role_turn.to_dict()
        payload["role_state"] = self._services().role_harness.state_store.read().to_dict()
        payload["turn_id"] = current_observability_context().turn_id
        self._events.publish(EventType.ROLE_TURN_DECIDED, payload)
        self._events.publish(
            EventType.TURN_STATUS,
            {
                "status": "thinking",
                "message_code": TurnStatusMessageCode.THINKING.value,
            },
        )
        self._avatar.set_affect(role_turn.affect, loop=False)
        return self._avatar.state

    def finish_direct_reply(
        self,
        context: CompanionContext,
        assistant_message: str,
        *,
        role_envelope: ConversationTurnEnvelope | None = None,
    ) -> str:
        message_id = new_message_id()
        message_context = message_event_context(message_id=message_id)
        turn_id = context.turn_id
        services = self._services()
        role_metadata = (
            role_history_metadata(role_envelope)
            if role_envelope is not None
            else None
        )
        published_message = assistant_message
        if role_envelope is not None and role_envelope.commitment_intent is not None:
            try:
                continuity_change_kind = ""
                with storage_transaction():
                    continuity_change_kind = self._apply_commitment_intent(
                        services,
                        role_envelope.commitment_intent,
                        turn_id=turn_id,
                        workspace_root=context.workspace_root,
                    )
                    if not services.turns.complete(
                        context,
                        assistant_message,
                        role_metadata=role_metadata,
                    ):
                        raise RuntimeError(f"turn_not_pending:{turn_id}")
                self._events.publish(
                    EventType.CONTINUITY_CHANGED,
                    {"kind": continuity_change_kind},
                )
            except Exception as intent_error:
                logger.exception("COMMITMENT INTENT WRITE FAILED")
                published_message = COMMITMENT_WRITE_FAILURE_SPEECH
                if not services.turns.complete(
                    context,
                    published_message,
                    role_metadata=role_metadata,
                ):
                    raise RuntimeError(
                        f"turn_not_pending:{turn_id}"
                    ) from intent_error
        elif role_envelope is not None and role_envelope.memory_intent is not None:
            memory = services.memory
            try:
                with memory.mutation_transaction():
                    with memory.defer_events():
                        try:
                            self._apply_memory_intent(
                                memory,
                                role_envelope.memory_intent,
                                turn_id=turn_id,
                                workspace_root=context.workspace_root,
                            )
                        except Exception as exc:
                            raise _MemoryIntentApplyFailed from exc
                        if not services.turns.complete(
                            context,
                            assistant_message,
                            role_metadata=role_metadata,
                        ):
                            raise RuntimeError(f"turn_not_pending:{turn_id}")
            except _MemoryIntentApplyFailed as intent_error:
                logger.exception("MEMORY INTENT WRITE FAILED")
                published_message = MEMORY_WRITE_FAILURE_SPEECH
                with memory.mutation_transaction():
                    with memory.defer_events():
                        if not services.turns.complete(
                            context,
                            published_message,
                            role_metadata=role_metadata,
                        ):
                            raise RuntimeError(
                                f"turn_not_pending:{turn_id}"
                            ) from intent_error
        elif not services.turns.complete(
            context,
            assistant_message,
            role_metadata=role_metadata,
        ):
            raise RuntimeError(f"turn_not_pending:{turn_id}")
        self._schedule_conversation_curation()
        self._events.publish(EventType.ASSISTANT_MESSAGE_STARTED, message_context)
        self._events.publish(
            EventType.ASSISTANT_MESSAGE_DELTA,
            {**message_context, "content": published_message},
        )
        publish_assistant_finished(
            self._events,
            text=published_message,
            message_id=message_id,
        )
        self._events.publish(
            EventType.TURN_STATUS,
            {
                "status": "idle",
                "message_code": TurnStatusMessageCode.COMPLETED.value,
            },
        )
        return published_message

    def _apply_memory_intent(
        self,
        memory: MemoryService,
        intent: MemoryIntent,
        *,
        turn_id: str,
        workspace_root: str,
    ) -> None:
        evidence = (MemoryEvidence(turn_id=turn_id, role="user"),)
        if intent.action is MemoryIntentAction.CREATE:
            memory.create_memory_item(
                category=intent.category,
                content=intent.content,
                source="role_memory_intent",
                confidence=1.0,
                scope_kind=intent.scope_kind,
                workspace_root=workspace_root,
                evidence=evidence,
                reason="用户在当前回合明确要求记住",
            )
            return
        if intent.action is MemoryIntentAction.UPDATE:
            ok = memory.update_memory_item_content(
                intent.memory_id,
                intent.content,
                source="role_memory_intent",
                evidence=evidence,
                reason="用户在当前回合明确修正记忆",
                scope_kind=intent.scope_kind,
                workspace_root=workspace_root,
            )
        elif intent.action is MemoryIntentAction.ARCHIVE:
            ok = memory.archive_memory_item(
                intent.memory_id,
                source="role_memory_intent",
                evidence=evidence,
                reason="用户在当前回合明确要求忘记",
            )
        else:
            ok = memory.confirm_memory_item(
                intent.memory_id,
                source="role_memory_intent",
            )
        if not ok:
            raise RuntimeError("memory_intent_not_applied")

    def _apply_commitment_intent(
        self,
        services: RuntimeServiceGraph,
        intent: CommitmentIntent,
        *,
        turn_id: str,
        workspace_root: str,
    ) -> str:
        continuity = services.continuity
        if intent.action is CommitmentIntentAction.CREATE:
            continuity.create_commitment(
                title=intent.title,
                notes=intent.notes,
                due_at=intent.due_at,
                remind_at=intent.remind_at,
                recurrence=intent.recurrence or "none",
                status="pending",
                kind=intent.kind or "task",
                source_turn_id=turn_id,
                workspace_scope_key=workspace_root or "global",
            )
            return "commitment_created_from_conversation"
        current = next(
            (
                item
                for item in continuity.commitments(include_archived=True)
                if str(item.get("commitment_id") or "") == intent.commitment_id
            ),
            None,
        )
        if current is None:
            raise RuntimeError("unknown_commitment")
        status = str(current.get("status") or "")
        if intent.action is CommitmentIntentAction.CONFIRM:
            if status != "pending":
                raise RuntimeError("commitment_not_pending")
            continuity.set_commitment_status(intent.commitment_id, "active")
            return "commitment_confirmed"
        if status == "archived":
            raise RuntimeError("commitment_is_archived")
        if intent.action is CommitmentIntentAction.COMPLETE:
            continuity.set_commitment_status(intent.commitment_id, "completed")
            return "commitment_completed"
        if intent.action is CommitmentIntentAction.ARCHIVE:
            continuity.set_commitment_status(intent.commitment_id, "archived")
            return "commitment_archived"
        if intent.action is CommitmentIntentAction.SNOOZE:
            if status != "active":
                raise RuntimeError("commitment_not_active")
            continuity.update_commitment(
                intent.commitment_id,
                remind_at=intent.remind_at,
            )
            return "commitment_snoozed"
        continuity.update_commitment(
            intent.commitment_id,
            title=intent.title or None,
            notes=intent.notes or None,
            due_at=intent.due_at or None,
            remind_at=intent.remind_at or None,
            recurrence=intent.recurrence or None,
            kind=intent.kind or None,
        )
        return "commitment_updated"

    def publish_context_pack_debug(self, pack: ContextPack, *, phase: str) -> None:
        self._events.publish(
            EventType.CONTEXT_PACK_BUILT,
            {
                **_context_pack_debug_payload(pack, phase=phase),
                "turn_id": current_observability_context().turn_id,
            },
        )

    def publish_turn_envelope_debug(
        self,
        envelope: ConversationTurnEnvelope,
    ) -> None:
        task = envelope.task
        self._events.publish(
            EventType.AGENT_DECISION_MADE,
            {
                "source": "conversation_turn",
                "mode": envelope.route.value,
                "dialogue_act": envelope.dialogue_act.value,
                "parse_ok": not envelope.validation_error,
                "failure_type": (
                    "turn_envelope_validation_failed"
                    if envelope.validation_error
                    else ""
                ),
                "user_need": envelope.user_need.value,
                "response_mode": envelope.response_mode.value,
                "goal": task.goal if task is not None else "",
                "action_count": 1 if envelope.should_execute else 0,
                "tools": [],
                "missing_inputs": list(task.missing_inputs) if task is not None else [],
                "relevant_context_count": (
                    len(task.relevant_context) if task is not None else 0
                ),
                "task_control": (
                    envelope.task_control.to_dict()
                    if envelope.task_control is not None
                    else None
                ),
                "memory_intent": (
                    envelope.memory_intent.to_dict()
                    if envelope.memory_intent is not None
                    else None
                ),
                "commitment_intent": (
                    envelope.commitment_intent.to_dict()
                    if envelope.commitment_intent is not None
                    else None
                ),
                "turn_id": current_observability_context().turn_id,
            },
        )


def _context_pack_debug_payload(
    pack: ContextPack,
    *,
    phase: str,
) -> dict[str, object]:
    sections = {
        "recent_turns": pack.conversation_text(),
        "companion_state": pack.companion_state,
    }
    return {
        "phase": phase,
        "request_purpose": pack.request_purpose,
        "user_message_chars": len(pack.user_message),
        "input_token_budget": pack.input_token_budget,
        "input_token_estimate": pack.input_token_estimate,
        "section_lengths": {key: len(value.strip()) for key, value in sections.items()},
        "section_present": {key: bool(value.strip()) for key, value in sections.items()},
        "previews": {
            key: _debug_preview(value)
            for key, value in sections.items()
            if value.strip()
        },
    }


def _debug_preview(value: str, limit: int = 160) -> str:
    text = re.sub(r"\s+", " ", value.strip())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"
