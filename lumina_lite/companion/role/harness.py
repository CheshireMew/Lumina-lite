from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from lumina_lite.companion.role.context_builder import (
    build_role_context_pack,
    estimate_context_pack_tokens,
    estimate_tokens,
    fit_text,
)
from lumina_lite.companion.role.contracts import (
    ARTIFACT_SPEECH_RETRY_INSTRUCTION,
    CONVERSATION_TURN_KERNEL,
    ROLE_STATE_SCALE,
    STRUCTURED_TURN_RETRY_INSTRUCTION,
    TASK_READINESS_RETRY_INSTRUCTION,
    turn_contract,
)
from lumina_lite.companion.role.evidence import RoleEvidenceCompiler
from lumina_lite.companion.role.gate import TurnEnvelopeError, parse_turn_envelope
from lumina_lite.companion.role.models import (
    ConversationTurnEnvelope,
    DialogueAct,
    ResponseMode,
    TendencySource,
    TendencyStatus,
    TurnRoute,
    UserNeed,
)
from lumina_lite.companion.role.state_store import RoleStateStore
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.context_pack import ContextMessage, ContextPack
from lumina_lite.contracts.providers import ProviderRequestError
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.memory.scope import workspace_scope_key
from lumina_lite.providers.llm_scheduler import (
    LLMRequestCancelled,
    LLMRequestClass,
)
from lumina_lite.providers.registry import ProviderRegistry

logger = logging.getLogger("lumina_lite.role_harness")

_TASK_READINESS_VALIDATION_ERRORS = frozenset(
    {
        "action_route_requires_task",
        "clarify_route_requires_missing_inputs",
        "follow_up_task_has_missing_inputs",
        "task_goal_and_instructions_required",
        "task_missing_inputs_required",
        "task_route_has_missing_inputs",
    }
)
_RETRY_INSTRUCTIONS = (
    ARTIFACT_SPEECH_RETRY_INSTRUCTION,
    STRUCTURED_TURN_RETRY_INSTRUCTION,
    TASK_READINESS_RETRY_INSTRUCTION,
)
_RETRY_SYSTEM_RESERVE_TOKENS = (
    max(estimate_tokens(instruction) for instruction in _RETRY_INSTRUCTIONS)
    + 8
)


class RoleHarness:
    """The single model boundary for turn routing and character-visible speech."""

    def __init__(
        self,
        *,
        memory: MemoryService,
        providers: ProviderRegistry,
        display_name: str,
        user_name: str = "",
        workspace_root: str | Path | None = None,
        identity_notes: str = "",
        workspace_profile_description: str = "",
        state_store: RoleStateStore | None = None,
    ) -> None:
        self._memory = memory
        self._providers = providers
        self._display_name = display_name.strip()
        self._user_name = user_name.strip()
        self._identity_notes = identity_notes.strip().replace("{$name}", self._display_name)
        self._workspace_profile_description = workspace_profile_description.strip()
        self._workspace_root = workspace_root
        self._workspace_scope_key = workspace_scope_key(workspace_root)
        self._evidence = RoleEvidenceCompiler(
            memory,
            workspace_root=workspace_root,
        )
        self._state = state_store or RoleStateStore(memory.root)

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
        with self._memory.read_snapshot():
            evidence = self._evidence.evidence_for(user_message)
            memory_controls = self._memory.role_memory_controls(
                workspace_root=self._workspace_root,
            )
            conversation = self._evidence.conversation()
            task_context_sources = {
                "current_message": user_message,
                **self._memory.task_execution_context_sources(
                    workspace_root=self._workspace_root,
                ),
                **(
                    {"workspace_profile": self._workspace_profile_description}
                    if self._workspace_profile_description
                    else {}
                ),
            }
        conversation_sources = _conversation_sources(conversation)
        runtime = dict(runtime_facts or {})
        raw_continuity_controls = runtime.get("continuity_controls")
        continuity_controls = (
            raw_continuity_controls.get("commitments")
            if isinstance(raw_continuity_controls, dict)
            else []
        )
        commitment_control_ids = frozenset(
            str(item.get("commitment_id") or "")
            for item in continuity_controls
            if isinstance(item, dict) and str(item.get("commitment_id") or "")
        )
        role_context: dict[str, object] = {
            "identity": {
                "companion_name": self._display_name,
                "user_name": self._user_name,
                **(
                    {"user_system_prompt": self._identity_notes}
                    if self._identity_notes
                    else {}
                ),
            },
            "context_priority": [
                "runtime_constraints_and_facts",
                "user_system_prompt",
                "manual_personality",
                "learned_personality",
                "relationship_and_affect",
            ],
            "character_axes": state.character_axes.to_dict(),
            "relationship_state": state.relationship.to_dict(),
            "manual_tendencies": [
                item.to_dict()
                for item in state.tendencies
                if item.source is TendencySource.MANUAL
                and item.status is TendencyStatus.ACTIVE
            ],
            "learned_tendencies": [
                item.to_dict()
                for item in state.tendencies
                if item.source is TendencySource.CURATOR
                and item.status is TendencyStatus.ACTIVE
            ],
            "state_scale": ROLE_STATE_SCALE,
            "workspace_profile": (
                {"description": self._workspace_profile_description}
                if self._workspace_profile_description
                else {}
            ),
            "sources": {
                "current_message": {
                    "id": "current_message",
                    "content": "见当前 user message",
                },
                "recent_turns": conversation_sources,
                "memory": [item.to_dict() for item in evidence],
                "memory_controls": [
                    {
                        "id": str(item.get("id") or ""),
                        "category": str(item.get("category") or ""),
                        "status": str(item.get("status") or ""),
                        "scope_kind": str(item.get("scope_kind") or "global"),
                        "scope_key": str(item.get("scope_key") or ""),
                        "content": str(item.get("content") or ""),
                    }
                    for item in memory_controls
                    if str(item.get("id") or "")
                ],
                "runtime_facts": [
                    {"id": source_id, "content": content}
                    for source_id, content in runtime.items()
                ],
                "task_execution": [
                    {
                        "id": source_id,
                        "content": (
                            "见当前 user message"
                            if source_id == "current_message"
                            else content
                        ),
                    }
                    for source_id, content in task_context_sources.items()
                ],
            },
            "contract": turn_contract(
                agent_enabled=agent_enabled,
                forced_act=forced_act,
                runtime_ids=tuple(runtime),
            ),
        }
        request_purpose = (
            "runtime_event_turn" if forced_act is not None else "conversation_turn"
        )
        provider = self._providers.llm
        pack = build_role_context_pack(
            user_message=user_message,
            request_role="system" if forced_act is not None else "user",
            request_purpose=request_purpose,
            system_prompt=CONVERSATION_TURN_KERNEL,
            role_context=role_context,
            conversation=conversation if forced_act is None else (),
            context_window_tokens=provider.context_window_tokens,
            max_output_tokens=provider.max_output_tokens,
            retry_system_reserve_tokens=_RETRY_SYSTEM_RESERVE_TOKENS,
        )
        if on_context_pack is not None:
            on_context_pack(pack)
        fallback_envelope = _fallback_envelope(fallback, forced_act=forced_act)
        if _stopped(should_stop):
            return fallback_envelope
        try:
            envelope: ConversationTurnEnvelope | None = None
            retry_error = ""
            forbidden_speech_terms = _runtime_artifact_terms(runtime)
            request_class = (
                LLMRequestClass.TASK_RESULT
                if forced_act is DialogueAct.TASK_RESULT
                else (
                    LLMRequestClass.CONTINUITY
                    if forced_act in {
                        DialogueAct.REMINDER,
                        DialogueAct.CHECK_IN,
                        DialogueAct.WEEKLY_REVIEW,
                    }
                    else LLMRequestClass.FOREGROUND
                )
            )
            with self._providers.llm_scheduler.request(
                request_class,
                provider,
                should_stop=should_stop,
            ):
                for attempt in range(2):
                    attempt_pack = (
                        pack
                        if attempt == 0
                        else _retry_pack(pack, validation_error=retry_error)
                    )
                    provider.start()
                    if _stopped(should_stop):
                        provider.stop()
                        return fallback_envelope
                    try:
                        raw = provider.generate_reply(context, attempt_pack)
                    except ProviderRequestError as exc:
                        if attempt == 0 and exc.kind == "invalid_response":
                            retry_error = "turn_not_json"
                            logger.warning(
                                "Conversation turn returned no usable response; "
                                "retrying once"
                            )
                            continue
                        raise
                    if _stopped(should_stop):
                        return fallback_envelope
                    try:
                        envelope = parse_turn_envelope(
                            raw,
                            user_message=user_message,
                            evidence_ids=frozenset(
                                item.evidence_id for item in evidence
                            ),
                            memory_control_ids=frozenset(
                                str(item.get("id") or "")
                                for item in memory_controls
                                if str(item.get("id") or "")
                            ),
                            memory_control_scopes={
                                str(item.get("id") or ""): str(
                                    item.get("scope_kind") or "global"
                                )
                                for item in memory_controls
                                if str(item.get("id") or "")
                            },
                            commitment_control_ids=commitment_control_ids,
                            task_context_sources=task_context_sources,
                            runtime_ids=frozenset(runtime),
                            conversation_ids=frozenset(
                                str(item["id"]) for item in conversation_sources
                            ),
                            agent_enabled=agent_enabled,
                            display_name=self._display_name,
                            forced_act=forced_act,
                            forbidden_speech_terms=forbidden_speech_terms,
                        )
                    except TurnEnvelopeError as exc:
                        retry_error = str(exc)
                        if attempt == 0 and retry_error in {
                            "turn_not_json",
                            "speech_repeats_runtime_artifact",
                            *_TASK_READINESS_VALIDATION_ERRORS,
                        }:
                            logger.warning(
                                "Conversation turn failed recoverable validation; retrying once | error=%s",
                                retry_error,
                            )
                            continue
                        raise
                    break
            if envelope is None:
                raise TurnEnvelopeError("turn_not_json")
        except LLMRequestCancelled:
            return fallback_envelope
        except (TypeError, ValueError) as exc:
            logger.exception("Conversation turn failed validation; using turn fallback")
            return _fallback_envelope(
                fallback,
                forced_act=forced_act,
                validation_error=str(exc),
            )

        return envelope

    def set_workspace_profile_description(self, value: str) -> None:
        self._workspace_profile_description = str(value or "").strip()


def _conversation_sources(
    conversation: tuple[ContextMessage, ...],
) -> list[dict[str, str]]:
    sources: list[dict[str, str]] = []
    for index, message in enumerate(conversation, start=1):
        role = message.role or "message"
        turn_id = message.turn_id or f"recent_{index}"
        if message.content.strip():
            sources.append(
                {
                    "id": f"{turn_id}:{role}",
                    "role": role,
                }
            )
    return sources


def _fallback_envelope(
    speech: str,
    *,
    forced_act: DialogueAct | None,
    validation_error: str = "",
) -> ConversationTurnEnvelope:
    is_task_result = forced_act is DialogueAct.TASK_RESULT
    is_runtime = forced_act is not None
    return ConversationTurnEnvelope(
        route=(TurnRoute.RUNTIME_EVENT if is_runtime else TurnRoute.CONVERSATION),
        dialogue_act=forced_act or DialogueAct.RESPOND,
        user_need=(UserNeed.ACTION if is_runtime else UserNeed.CONNECTION),
        response_mode=(
            ResponseMode.ANSWER
            if is_task_result
            else ResponseMode.CLARIFY if is_runtime else ResponseMode.ENGAGE
        ),
        speech=speech,
        validation_error=validation_error,
    )


def _retry_pack(pack: ContextPack, *, validation_error: str) -> ContextPack:
    instruction = (
        ARTIFACT_SPEECH_RETRY_INSTRUCTION
        if validation_error == "speech_repeats_runtime_artifact"
        else TASK_READINESS_RETRY_INSTRUCTION
        if validation_error in _TASK_READINESS_VALIDATION_ERRORS
        else STRUCTURED_TURN_RETRY_INSTRUCTION
    )
    base_system = pack.system_prompt.rstrip()
    candidate = replace(
        pack,
        system_prompt=f"{base_system}\n\n{instruction}",
    )
    estimate = estimate_context_pack_tokens(candidate)
    while estimate > pack.input_token_budget and estimate_tokens(base_system) > 1:
        excess = estimate - pack.input_token_budget
        next_budget = max(
            1,
            estimate_tokens(base_system) - max(1, excess),
        )
        smaller = fit_text(base_system, next_budget)
        if not smaller or smaller == base_system:
            break
        base_system = smaller
        candidate = replace(
            candidate,
            system_prompt=f"{base_system.rstrip()}\n\n{instruction}",
        )
        estimate = estimate_context_pack_tokens(candidate)
    if estimate > pack.input_token_budget:
        raise ValueError("retry_context_cannot_fit_input_budget")
    return replace(candidate, input_token_estimate=estimate)


def _runtime_artifact_terms(runtime: dict[str, object]) -> frozenset[str]:
    terms: set[str] = set()
    for source_id, value in runtime.items():
        if not source_id.startswith("artifact_") or not isinstance(value, dict):
            continue
        for field in ("path", "relative_path"):
            term = str(value.get(field) or "").strip()
            if not term:
                continue
            terms.add(term)
            filename = term.replace("\\", "/").rsplit("/", 1)[-1]
            if filename:
                terms.add(filename)
    return frozenset(terms)


def _stopped(should_stop: Callable[[], bool] | None) -> bool:
    return should_stop is not None and should_stop()
