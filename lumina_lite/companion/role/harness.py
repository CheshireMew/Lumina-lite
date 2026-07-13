from __future__ import annotations

import json
import logging
from collections.abc import Callable

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack
from lumina_lite.companion.role.contracts import (
    CONVERSATION_TURN_KERNEL,
    ROLE_STATE_SCALE,
    turn_contract,
)
from lumina_lite.companion.role.evidence import RoleEvidenceCompiler
from lumina_lite.companion.role.gate import TurnEnvelopeError, parse_turn_envelope
from lumina_lite.companion.role.models import (
    ConversationTurnEnvelope,
    DialogueAct,
    TurnRoute,
)
from lumina_lite.companion.role.state_store import RoleStateStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry

logger = logging.getLogger("lumina_lite.role_harness")


class RoleHarness:
    """The single model boundary for turn routing and character-visible speech."""

    def __init__(
        self,
        *,
        memory: MemoryService,
        providers: ProviderRegistry,
        display_name: str,
        identity_notes: str = "",
    ) -> None:
        self._memory = memory
        self._providers = providers
        self._display_name = display_name.strip()
        self._identity_notes = identity_notes.strip().replace("{$name}", self._display_name)
        self._evidence = RoleEvidenceCompiler(memory)
        self._state = RoleStateStore(memory.root)

    @property
    def state_store(self) -> RoleStateStore:
        return self._state

    def respond(
        self,
        context: CompanionContext,
        *,
        user_message: str,
        agent_enabled: bool = False,
        runtime_facts: dict[str, object] | None = None,
        forced_act: DialogueAct | None = None,
        fallback: str,
        should_stop: Callable[[], bool] | None = None,
        on_context_pack: Callable[[ContextPack], None] | None = None,
    ) -> ConversationTurnEnvelope:
        state = self._state.read()
        evidence = self._evidence.evidence_for(user_message)
        conversation = self._evidence.conversation()
        conversation_sources = _conversation_sources(conversation)
        runtime = dict(runtime_facts or {})
        role_context = {
            "identity": {
                "name": self._display_name,
                **(
                    {"user_authored_notes": self._identity_notes}
                    if self._identity_notes
                    else {}
                ),
            },
            "character_state": state.character.to_dict(),
            "relationship_state": state.relationship.to_dict(),
            "state_scale": ROLE_STATE_SCALE,
            "sources": {
                "current_message": {
                    "id": "current_message",
                    "content": user_message,
                },
                "recent_turns": conversation_sources,
                "memory": [item.to_dict() for item in evidence],
                "runtime_facts": [
                    {"id": source_id, "content": content}
                    for source_id, content in runtime.items()
                ],
            },
            "contract": turn_contract(
                agent_enabled=agent_enabled,
                forced_act=forced_act,
            ),
        }
        request_purpose = (
            "runtime_event_turn" if forced_act is not None else "conversation_turn"
        )
        pack = ContextPack(
            user_message=user_message,
            request_purpose=request_purpose,
            system_prompt=CONVERSATION_TURN_KERNEL,
            companion_state=json.dumps(
                role_context,
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            conversation_messages=conversation,
        )
        if on_context_pack is not None:
            on_context_pack(pack)
        fallback_envelope = _fallback_envelope(fallback, forced_act=forced_act)
        if _stopped(should_stop):
            return fallback_envelope
        provider = self._providers.llm
        try:
            with self._providers.llm_lock:
                provider.start()
                if _stopped(should_stop):
                    provider.stop()
                    return fallback_envelope
                raw = provider.generate_reply(context, pack)
            if _stopped(should_stop):
                return fallback_envelope
            envelope = parse_turn_envelope(
                raw,
                evidence_ids=frozenset(item.evidence_id for item in evidence),
                runtime_ids=frozenset(runtime),
                conversation_ids=frozenset(
                    str(item["id"]) for item in conversation_sources
                ),
                agent_enabled=agent_enabled,
                display_name=self._display_name,
                forced_act=forced_act,
            )
        except (TurnEnvelopeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            logger.exception("Conversation turn failed validation; using turn fallback")
            return _fallback_envelope(
                fallback,
                forced_act=forced_act,
                validation_error=str(exc),
            )

        if envelope.dialogue_act in {
            DialogueAct.RESPOND,
            DialogueAct.RECALL,
            DialogueAct.REPAIR,
            DialogueAct.TASK_RESULT,
        }:
            self._state.observe(
                character=envelope.stance,
                relationship=envelope.relationship_observation,
                turn_id=context.turn_id,
                reply_kind=envelope.dialogue_act.value,
                learn_character=envelope.dialogue_act in {
                    DialogueAct.RESPOND,
                    DialogueAct.RECALL,
                    DialogueAct.REPAIR,
                },
                learn_relationship=True,
            )
        return envelope


def _conversation_sources(conversation: tuple[object, ...]) -> list[dict[str, str]]:
    sources: list[dict[str, str]] = []
    for index, message in enumerate(conversation, start=1):
        role = str(getattr(message, "role", "") or "message")
        turn_id = str(getattr(message, "turn_id", "") or f"recent_{index}")
        content = str(getattr(message, "content", "") or "").strip()
        if content:
            sources.append(
                {
                    "id": f"{turn_id}:{role}",
                    "role": role,
                    "content": content,
                }
            )
    return sources


def _fallback_envelope(
    speech: str,
    *,
    forced_act: DialogueAct | None,
    validation_error: str = "",
) -> ConversationTurnEnvelope:
    return ConversationTurnEnvelope(
        route=(TurnRoute.RUNTIME_EVENT if forced_act is not None else TurnRoute.CONVERSATION),
        dialogue_act=forced_act or DialogueAct.RESPOND,
        scene="本轮结构化回复暂时不可用",
        user_intent="继续当前交流",
        response_strategy="用可靠的最小回应保持对话连续",
        speech=speech,
        validation_error=validation_error,
    )


def _stopped(should_stop: Callable[[], bool] | None) -> bool:
    return should_stop is not None and should_stop()
