from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from lumina_lite.companion.role.contracts import TASK_ACK_SPEECH
from lumina_lite.companion.role.models import (
    CommitmentIntent,
    CommitmentIntentAction,
    ConversationTurnEnvelope,
    DialogueAct,
    GroundedClaim,
    GroundingKind,
    MemoryIntent,
    MemoryIntentAction,
    ResponseMode,
    TurnGrounding,
    TurnRoute,
    UserNeed,
)
from lumina_lite.companion.task_brief import TaskBrief, TaskContextItem, TaskControl
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads

ALLOWED_AFFECTS = frozenset(
    {"neutral", "happy", "sad", "sleepy", "thinking", "listening", "serious"}
)
_CONVERSATION_ACTS = frozenset(
    {DialogueAct.RESPOND, DialogueAct.RECALL, DialogueAct.REPAIR}
)
_ROUTE_ACTS = {
    TurnRoute.CONVERSATION: _CONVERSATION_ACTS,
    TurnRoute.CLARIFY: frozenset({DialogueAct.CLARIFY}),
    TurnRoute.TASK: frozenset({DialogueAct.TASK_ACK}),
    TurnRoute.TASK_CONTROL: frozenset({DialogueAct.TASK_CONTROL}),
    TurnRoute.RUNTIME_EVENT: frozenset(
        {
            DialogueAct.PERMISSION,
            DialogueAct.TASK_RESULT,
            DialogueAct.REMINDER,
            DialogueAct.CHECK_IN,
            DialogueAct.WEEKLY_REVIEW,
        }
    ),
}


class TurnEnvelopeError(ValueError):
    pass


def parse_turn_envelope(
    raw_response: str,
    *,
    evidence_ids: frozenset[str],
    runtime_ids: frozenset[str],
    conversation_ids: frozenset[str],
    agent_enabled: bool,
    display_name: str,
    user_message: str = "",
    memory_control_ids: frozenset[str] = frozenset(),
    memory_control_scopes: dict[str, str] | None = None,
    commitment_control_ids: frozenset[str] = frozenset(),
    task_context_sources: dict[str, str] | None = None,
    forced_act: DialogueAct | None = None,
    forbidden_speech_terms: frozenset[str] = frozenset(),
) -> ConversationTurnEnvelope:
    payload = _json_object(raw_response)
    trusted_task_context = task_context_sources or {}
    try:
        route = TurnRoute(str(payload.get("route") or "").strip().lower())
        dialogue_act = DialogueAct(
            str(payload.get("dialogue_act") or "").strip().lower()
        )
        user_need = UserNeed(str(payload.get("user_need") or "").strip().lower())
        response_mode = ResponseMode(
            str(payload.get("response_mode") or "").strip().lower()
        )
    except ValueError as exc:
        raise TurnEnvelopeError("invalid_turn_classification") from exc

    speech = _required_text(payload.get("speech"), field="speech", limit=8_000)
    if dialogue_act is DialogueAct.TASK_ACK:
        speech = TASK_ACK_SPEECH
    if _contains_non_speech(speech, display_name=display_name):
        raise TurnEnvelopeError("speech_contains_non_speech_content")
    if dialogue_act is DialogueAct.TASK_RESULT and _contains_forbidden_speech_term(
        speech,
        forbidden_speech_terms,
    ):
        raise TurnEnvelopeError("speech_repeats_runtime_artifact")

    affect = str(payload.get("affect") or "neutral").strip().lower()
    if affect not in ALLOWED_AFFECTS:
        raise TurnEnvelopeError("invalid_affect")

    conversation_source_ids = conversation_ids | {"current_message"}
    grounding = _parse_grounding(
        payload.get("grounding"),
        evidence_ids=evidence_ids,
        runtime_ids=runtime_ids,
        conversation_ids=conversation_source_ids,
    )
    source_refs = tuple(
        dict.fromkeys(
            ref
            for claim in grounding.claims
            for ref in claim.source_refs
        )
    )
    envelope = ConversationTurnEnvelope(
        route=route,
        dialogue_act=dialogue_act,
        user_need=user_need,
        response_mode=response_mode,
        speech=speech,
        affect=affect,
        grounding=grounding,
        task=(
            _parse_task_brief(
                payload.get("task"),
                task_context_sources=trusted_task_context,
            )
            if route in {TurnRoute.CLARIFY, TurnRoute.TASK}
            else None
        ),
        task_control=(
            _parse_task_control(
                payload.get("task_control"),
                task_context_sources=trusted_task_context,
            )
            if route is TurnRoute.TASK_CONTROL
            else None
        ),
        memory_intent=_parse_memory_intent(
            payload.get("memory_intent"),
            user_message=user_message,
            memory_control_ids=memory_control_ids,
            memory_control_scopes=memory_control_scopes or {},
            conversation_ids=conversation_source_ids,
        ),
        commitment_intent=_parse_commitment_intent(
            payload.get("commitment_intent"),
            user_message=user_message,
            commitment_control_ids=commitment_control_ids,
            conversation_ids=conversation_source_ids,
        ),
        evidence_refs=tuple(ref for ref in source_refs if ref in evidence_ids),
        runtime_refs=tuple(ref for ref in source_refs if ref in runtime_ids),
        conversation_refs=tuple(ref for ref in source_refs if ref in conversation_source_ids),
    )
    validate_turn_contract(
        envelope,
        agent_enabled=agent_enabled,
        forced_act=forced_act,
    )
    if envelope.memory_intent is not None and envelope.commitment_intent is not None:
        raise TurnEnvelopeError("multiple_persistence_intents")
    return envelope


def validate_turn_contract(
    envelope: ConversationTurnEnvelope,
    *,
    agent_enabled: bool,
    forced_act: DialogueAct | None = None,
) -> None:
    if envelope.dialogue_act not in _ROUTE_ACTS[envelope.route]:
        raise TurnEnvelopeError("route_act_mismatch")
    if forced_act is not None:
        if (
            envelope.route is not TurnRoute.RUNTIME_EVENT
            or envelope.dialogue_act is not forced_act
        ):
            raise TurnEnvelopeError("forced_runtime_act_mismatch")
    elif envelope.route is TurnRoute.RUNTIME_EVENT:
        raise TurnEnvelopeError("unexpected_runtime_event")
    if (
        forced_act is None
        and not agent_enabled
        and envelope.route is not TurnRoute.CONVERSATION
    ):
        raise TurnEnvelopeError("agent_route_while_disabled")
    if envelope.route in {TurnRoute.CLARIFY, TurnRoute.TASK} and envelope.task is None:
        raise TurnEnvelopeError("action_route_requires_task")
    if (
        envelope.route is TurnRoute.TASK
        and envelope.task is not None
        and not envelope.task.is_ready
    ):
        raise TurnEnvelopeError("task_route_has_missing_inputs")
    if (
        envelope.route is TurnRoute.CLARIFY
        and envelope.task is not None
        and envelope.task.is_ready
    ):
        raise TurnEnvelopeError("clarify_route_requires_missing_inputs")
    if envelope.route is TurnRoute.TASK_CONTROL and envelope.task_control is None:
        raise TurnEnvelopeError("task_control_route_requires_control")
    if envelope.dialogue_act is DialogueAct.RECALL:
        has_recall_source = bool(envelope.evidence_refs or envelope.conversation_refs)
        if not has_recall_source and not envelope.grounding.uncertain_points:
            raise TurnEnvelopeError("recall_requires_source_or_uncertainty")
    if envelope.dialogue_act in {
        DialogueAct.PERMISSION,
        DialogueAct.TASK_RESULT,
        DialogueAct.REMINDER,
        DialogueAct.CHECK_IN,
        DialogueAct.WEEKLY_REVIEW,
    }:
        if not envelope.runtime_refs:
            raise TurnEnvelopeError("runtime_event_requires_runtime_source")
    if envelope.route is TurnRoute.TASK_CONTROL and not envelope.runtime_refs:
        raise TurnEnvelopeError("task_control_requires_runtime_source")
    fixed_combinations = {
        DialogueAct.TASK_ACK: (UserNeed.ACTION, ResponseMode.ACKNOWLEDGE),
        DialogueAct.CLARIFY: (UserNeed.ACTION, ResponseMode.CLARIFY),
        DialogueAct.TASK_RESULT: (UserNeed.ACTION, ResponseMode.ANSWER),
        DialogueAct.REMINDER: (UserNeed.ACTION, ResponseMode.ACKNOWLEDGE),
        DialogueAct.CHECK_IN: (UserNeed.CONNECTION, ResponseMode.ENGAGE),
        DialogueAct.WEEKLY_REVIEW: (UserNeed.DISCUSSION, ResponseMode.ANSWER),
    }
    expected = fixed_combinations.get(envelope.dialogue_act)
    if expected is not None and (
        envelope.user_need is not expected[0]
        or envelope.response_mode is not expected[1]
    ):
        raise TurnEnvelopeError("need_mode_mismatch")


def _json_object(raw_response: str) -> dict[str, Any]:
    text = str(raw_response or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise TurnEnvelopeError("turn_not_json")
    try:
        payload = strict_json_loads(text[start : end + 1])
    except JsonDocumentError as exc:
        raise TurnEnvelopeError("turn_not_json") from exc
    if not isinstance(payload, dict):
        raise TurnEnvelopeError("turn_not_object")
    return payload


def _contains_forbidden_speech_term(
    speech: str,
    forbidden_terms: frozenset[str],
) -> bool:
    normalized = speech.casefold()
    return any(
        len(term.strip()) >= 3 and term.strip().casefold() in normalized
        for term in forbidden_terms
    )


def _parse_grounding(
    value: object,
    *,
    evidence_ids: frozenset[str],
    runtime_ids: frozenset[str],
    conversation_ids: frozenset[str],
) -> TurnGrounding:
    raw = value if isinstance(value, dict) else {}
    claims: list[GroundedClaim] = []
    raw_claims = raw.get("claims")
    if isinstance(raw_claims, list):
        for item in raw_claims[:24]:
            if not isinstance(item, dict):
                raise TurnEnvelopeError("invalid_grounded_claim")
            try:
                kind = GroundingKind(str(item.get("kind") or "").strip().lower())
            except ValueError as exc:
                raise TurnEnvelopeError("invalid_grounding_kind") from exc
            text = _required_text(item.get("text"), field="claim_text", limit=800)
            refs = _text_tuple(item.get("source_refs"), limit=16, item_limit=160)
            if not refs:
                raise TurnEnvelopeError("grounded_claim_requires_source")
            allowed_ids = {
                GroundingKind.MEMORY: evidence_ids,
                GroundingKind.CONVERSATION: conversation_ids,
                GroundingKind.RUNTIME: runtime_ids,
            }[kind]
            if any(ref not in allowed_ids for ref in refs):
                raise TurnEnvelopeError("source_kind_mismatch")
            claims.append(GroundedClaim(kind=kind, text=text, source_refs=refs))
    return TurnGrounding(
        claims=tuple(claims),
        uncertain_points=_text_tuple(
            raw.get("uncertain_points"), limit=16, item_limit=800
        ),
    )


def _parse_memory_intent(
    value: object,
    *,
    user_message: str,
    memory_control_ids: frozenset[str],
    memory_control_scopes: dict[str, str],
    conversation_ids: frozenset[str],
) -> MemoryIntent | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise TurnEnvelopeError("invalid_memory_intent")
    try:
        action = MemoryIntentAction(str(value.get("action") or "").strip().lower())
    except ValueError as exc:
        raise TurnEnvelopeError("invalid_memory_action") from exc
    category = _bounded_text(value.get("category"), limit=40).lower()
    memory_id = _bounded_text(value.get("memory_id"), limit=160)
    content = _bounded_text(value.get("content"), limit=4_000)
    requested_scope = _bounded_text(value.get("scope_kind"), limit=20).lower()
    scope_kind = requested_scope or "global"
    refs = _text_tuple(value.get("source_refs"), limit=16, item_limit=160)
    if scope_kind not in {"global", "workspace"}:
        raise TurnEnvelopeError("invalid_memory_scope")
    if any(ref not in conversation_ids for ref in refs):
        raise TurnEnvelopeError("invalid_memory_source")
    if action in {MemoryIntentAction.CREATE, MemoryIntentAction.UPDATE}:
        if "current_message" not in refs:
            raise TurnEnvelopeError("memory_change_requires_current_message")
        if not content:
            raise TurnEnvelopeError("memory_change_requires_content")
    if action is MemoryIntentAction.CREATE and category not in {
        "profile",
        "preference",
        "instruction",
        "relationship",
        "episode",
    }:
        raise TurnEnvelopeError("invalid_memory_category")
    if category in {"profile", "preference", "relationship"} and scope_kind != "global":
        raise TurnEnvelopeError("memory_category_requires_global_scope")
    if action in {
        MemoryIntentAction.UPDATE,
        MemoryIntentAction.ARCHIVE,
        MemoryIntentAction.CONFIRM,
    }:
        if not memory_id or memory_id not in memory_control_ids:
            raise TurnEnvelopeError("unknown_memory_target")
    if action in {MemoryIntentAction.ARCHIVE, MemoryIntentAction.CONFIRM}:
        if not _current_message_authorizes_memory_action(action, user_message):
            raise TurnEnvelopeError("memory_action_requires_explicit_user_authorization")
    if action is MemoryIntentAction.UPDATE:
        actual_scope = memory_control_scopes.get(memory_id, "global")
        if requested_scope and requested_scope != actual_scope:
            raise TurnEnvelopeError("memory_scope_mismatch")
        scope_kind = actual_scope
    return MemoryIntent(
        action=action,
        category=category,
        memory_id=memory_id,
        content=content,
        scope_kind=scope_kind,
        source_refs=refs,
    )


def _current_message_authorizes_memory_action(
    action: MemoryIntentAction,
    user_message: str,
) -> bool:
    """Accept only direct, current-turn instructions; model claims are not authority."""

    text = re.sub(r"\s+", "", str(user_message or "")).casefold()
    if not text:
        return False
    if action is MemoryIntentAction.CONFIRM:
        return bool(
            re.match(r"^(?:请|麻烦你|帮我)?(?:确认|同意|采用|保留)", text)
            or re.match(r"^(?:是的|没错|对的|可以)(?:[，。！!]|$)", text)
            or re.match(r"^(?:please)?(?:confirm|accept|keep)\b", text)
        )
    if action is MemoryIntentAction.ARCHIVE:
        return bool(
            re.match(
                r"^(?:请|麻烦你|帮我)?(?:归档|撤销|删除|移除|忘掉|忘记|取消)",
                text,
            )
            or re.search(r"(?:不用|不要|别)(?:再)?(?:记|保留|采用)", text)
            or re.match(r"^(?:please)?(?:archive|forget|remove|reject)\b", text)
        )
    return False


def _parse_commitment_intent(
    value: object,
    *,
    user_message: str,
    commitment_control_ids: frozenset[str],
    conversation_ids: frozenset[str],
) -> CommitmentIntent | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise TurnEnvelopeError("invalid_commitment_intent")
    try:
        action = CommitmentIntentAction(
            str(value.get("action") or "").strip().lower()
        )
    except ValueError as exc:
        raise TurnEnvelopeError("invalid_commitment_action") from exc
    commitment_id = _bounded_text(value.get("commitment_id"), limit=160)
    title = _bounded_text(value.get("title"), limit=240)
    notes = _bounded_text(value.get("notes"), limit=8_000)
    due_at = _bounded_text(value.get("due_at"), limit=80)
    remind_at = _bounded_text(value.get("remind_at"), limit=80)
    recurrence = _bounded_text(value.get("recurrence"), limit=20).lower()
    kind = _bounded_text(value.get("kind"), limit=20).lower()
    refs = _text_tuple(value.get("source_refs"), limit=16, item_limit=160)
    if any(ref not in conversation_ids for ref in refs):
        raise TurnEnvelopeError("invalid_commitment_source")
    if recurrence and recurrence not in {"none", "daily", "weekly", "monthly", "yearly"}:
        raise TurnEnvelopeError("invalid_commitment_recurrence")
    if kind and kind not in {"task", "reminder", "anniversary"}:
        raise TurnEnvelopeError("invalid_commitment_kind")
    for field_name, raw in (("due_at", due_at), ("remind_at", remind_at)):
        if raw:
            _parse_iso_datetime(raw, field_name=field_name)
    if action is CommitmentIntentAction.CREATE:
        recurrence = recurrence or "none"
        kind = kind or "task"
        if "current_message" not in refs or not title:
            raise TurnEnvelopeError("commitment_create_requires_current_message")
        if kind == "anniversary" and (not (due_at or remind_at) or recurrence != "yearly"):
            raise TurnEnvelopeError("anniversary_requires_yearly_schedule")
    else:
        if not commitment_id or commitment_id not in commitment_control_ids:
            raise TurnEnvelopeError("unknown_commitment_target")
        if "current_message" not in refs:
            raise TurnEnvelopeError("commitment_change_requires_current_message")
    if action is CommitmentIntentAction.UPDATE and not any(
        (title, notes, due_at, remind_at, recurrence, kind)
    ):
        raise TurnEnvelopeError("commitment_update_is_empty")
    if action is CommitmentIntentAction.SNOOZE and not remind_at:
        raise TurnEnvelopeError("commitment_snooze_requires_time")
    if action in {
        CommitmentIntentAction.CONFIRM,
        CommitmentIntentAction.COMPLETE,
        CommitmentIntentAction.ARCHIVE,
    } and not _current_message_authorizes_commitment_action(action, user_message):
        raise TurnEnvelopeError("commitment_action_requires_explicit_user_authorization")
    return CommitmentIntent(
        action=action,
        commitment_id=commitment_id,
        title=title,
        notes=notes,
        due_at=due_at,
        remind_at=remind_at,
        recurrence=recurrence,
        kind=kind,
        source_refs=refs,
    )


def _parse_iso_datetime(value: str, *, field_name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise TurnEnvelopeError(f"invalid_commitment_{field_name}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise TurnEnvelopeError(f"invalid_commitment_{field_name}")
    return parsed


def _current_message_authorizes_commitment_action(
    action: CommitmentIntentAction,
    user_message: str,
) -> bool:
    text = re.sub(r"\s+", "", str(user_message or "")).casefold()
    if not text:
        return False
    if action is CommitmentIntentAction.CONFIRM:
        return bool(
            re.match(r"^(?:请|麻烦你|帮我)?(?:确认|启用|采用|保留)", text)
            or re.match(r"^(?:是的|没错|对的|可以|就这样)(?:[，。！!]|$)", text)
            or re.match(r"^(?:please)?(?:confirm|activate|keep)\b", text)
        )
    if action is CommitmentIntentAction.COMPLETE:
        return bool(
            re.match(r"^(?:请|麻烦你|帮我)?(?:完成|标记完成|做完)", text)
            or re.search(r"(?:已经|已)(?:做完|完成|处理好了)", text)
            or re.match(r"^(?:please)?(?:complete|finish|done)\b", text)
        )
    return bool(
        re.match(r"^(?:请|麻烦你|帮我)?(?:归档|取消|移除|撤销)", text)
        or re.match(r"^(?:please)?(?:archive|remove|cancel)\b", text)
    )


def _parse_task_brief(
    value: object,
    *,
    task_context_sources: dict[str, str],
) -> TaskBrief:
    if not isinstance(value, dict):
        raise TurnEnvelopeError("task_route_requires_task")
    goal = _bounded_text(value.get("goal"), limit=500)
    instructions = _bounded_text(value.get("instructions"), limit=6_000)
    if not goal or not instructions:
        raise TurnEnvelopeError("task_goal_and_instructions_required")
    if not isinstance(value.get("missing_inputs"), list):
        raise TurnEnvelopeError("task_missing_inputs_required")
    relevant_context: list[TaskContextItem] = []
    raw_context = value.get("relevant_context")
    if isinstance(raw_context, list):
        for item in raw_context[:12]:
            if isinstance(item, dict):
                source = _bounded_text(item.get("source"), limit=160)
                content = _bounded_text(task_context_sources.get(source), limit=1_200)
            else:
                source = ""
                content = ""
            if content:
                relevant_context.append(TaskContextItem(source=source, content=content))
    return TaskBrief(
        goal=goal,
        instructions=instructions,
        relevant_context=tuple(relevant_context),
        constraints=_text_tuple(value.get("constraints"), limit=16, item_limit=500),
        expected_outputs=_text_tuple(
            value.get("expected_outputs"), limit=16, item_limit=500
        ),
        missing_inputs=_text_tuple(
            value.get("missing_inputs"), limit=16, item_limit=500
        ),
    )


def _parse_task_control(
    value: object,
    *,
    task_context_sources: dict[str, str],
) -> TaskControl:
    if not isinstance(value, dict):
        raise TurnEnvelopeError("task_control_route_requires_control")
    action = _bounded_text(value.get("action"), limit=40).lower()
    if action not in {
        "status",
        "cancel",
        "follow_up",
        "respond_permission",
        "revise",
    }:
        raise TurnEnvelopeError("unsupported_task_control_action")
    task_id = _bounded_text(value.get("task_id"), limit=120)
    permission_answer = _bounded_text(value.get("permission_answer"), limit=200)
    revision_instruction = _bounded_text(
        value.get("revision_instruction"),
        limit=8_000,
    )
    follow_up_task = None
    if action == "follow_up":
        follow_up_task = _parse_task_brief(
            value.get("follow_up_task"),
            task_context_sources=task_context_sources,
        )
        if not follow_up_task.is_ready:
            raise TurnEnvelopeError("follow_up_task_has_missing_inputs")
    if action == "respond_permission" and not permission_answer:
        raise TurnEnvelopeError("permission_answer_required")
    if action == "revise" and not revision_instruction:
        raise TurnEnvelopeError("revision_instruction_required")
    return TaskControl(
        action=action,
        task_id=task_id,
        permission_answer=permission_answer,
        revision_instruction=revision_instruction,
        follow_up_task=follow_up_task,
    )


def _required_text(value: object, *, field: str, limit: int) -> str:
    text = _bounded_text(value, limit=limit)
    if not text:
        raise TurnEnvelopeError(f"invalid_{field}")
    return text


def _text_tuple(value: object, *, limit: int, item_limit: int) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(
        text
        for item in value[:limit]
        if (text := _bounded_text(item, limit=item_limit))
    )


def _bounded_text(value: object, *, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    return text if len(text) <= limit else ""


def _contains_non_speech(speech: str, *, display_name: str) -> bool:
    escaped_name = re.escape(display_name.strip())
    subject = rf"(?:她|他|{escaped_name})" if escaped_name else r"(?:她|他)"
    action = (
        r"(?:微微|轻轻|缓缓|默默|抬眼|抬头|低头|侧头|歪头|点头|摇头|"
        r"看向|笑了|叹气|沉默|顿了顿|皱眉|眨眼|靠近|坐下|站起|伸手|收回)"
    )
    stage_cue = (
        rf"(?:{action}|看你|望着你|语气|眼神|神情|表情|心里|内心|害羞|"
        r"委屈|生气|认真起来|小声|轻声|鼓起脸颊|撇嘴)"
    )
    leading = re.match(
        r"^\s*(?:\(([^\n)]{1,160})\)|（([^\n）]{1,160})）|\[([^\n\]]{1,120})\])",
        speech,
    )
    if leading is not None:
        content = next((part for part in leading.groups() if part), "")
        if re.search(stage_cue, content):
            return True
    if re.match(rf"^\s*{subject}\s*{action}", speech):
        return True
    bracketed = re.findall(r"(?:\(([^\n)]{1,160})\)|（([^\n）]{1,160})）)", speech)
    for pair in bracketed:
        content = next((part for part in pair if part), "")
        if re.search(stage_cue, content):
            return True
    return False
