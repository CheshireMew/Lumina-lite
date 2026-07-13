from __future__ import annotations

import json
import re
from typing import Any

from lumina_lite.companion.role.models import (
    CharacterState,
    ConversationTurnEnvelope,
    DialogueAct,
    GroundedClaim,
    RelationshipState,
    TurnGrounding,
    TurnRoute,
)
from lumina_lite.companion.task_brief import TaskBrief, TaskContextItem, TaskControl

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
        {DialogueAct.PERMISSION, DialogueAct.TASK_RESULT}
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
    forced_act: DialogueAct | None = None,
) -> ConversationTurnEnvelope:
    payload = _json_object(raw_response)
    try:
        route = TurnRoute(str(payload.get("route") or "").strip().lower())
        dialogue_act = DialogueAct(
            str(payload.get("dialogue_act") or "").strip().lower()
        )
    except ValueError as exc:
        raise TurnEnvelopeError("invalid_turn_route_or_act") from exc

    scene = _required_text(payload.get("scene"), field="scene", limit=600)
    user_intent = _required_text(
        payload.get("user_intent"), field="user_intent", limit=600
    )
    response_strategy = _required_text(
        payload.get("response_strategy"), field="response_strategy", limit=800
    )
    speech = _required_text(payload.get("speech"), field="speech", limit=8_000)
    if _contains_non_speech(speech, display_name=display_name):
        raise TurnEnvelopeError("speech_contains_non_speech_content")

    affect = str(payload.get("affect") or "neutral").strip().lower()
    if affect not in ALLOWED_AFFECTS:
        raise TurnEnvelopeError("invalid_affect")

    known_ids = evidence_ids | runtime_ids | conversation_ids | {"current_message"}
    grounding = _parse_grounding(payload.get("grounding"), known_ids=known_ids)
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
        scene=scene,
        user_intent=user_intent,
        response_strategy=response_strategy,
        speech=speech,
        affect=affect,
        stance=CharacterState.from_dict(payload.get("stance")),
        relationship_observation=RelationshipState.from_dict(
            payload.get("relationship_observation")
        ),
        grounding=grounding,
        task=_parse_task_brief(payload.get("task")) if route is TurnRoute.TASK else None,
        task_control=(
            _parse_task_control(payload.get("task_control"))
            if route is TurnRoute.TASK_CONTROL
            else None
        ),
        evidence_refs=tuple(ref for ref in source_refs if ref in evidence_ids),
        runtime_refs=tuple(ref for ref in source_refs if ref in runtime_ids),
        conversation_refs=tuple(ref for ref in source_refs if ref in conversation_ids),
    )
    validate_turn_contract(
        envelope,
        agent_enabled=agent_enabled,
        forced_act=forced_act,
    )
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
    if envelope.route is TurnRoute.TASK and envelope.task is None:
        raise TurnEnvelopeError("task_route_requires_task")
    if envelope.route is TurnRoute.TASK_CONTROL and envelope.task_control is None:
        raise TurnEnvelopeError("task_control_route_requires_control")
    if envelope.dialogue_act is DialogueAct.RECALL:
        has_recall_source = bool(envelope.evidence_refs or envelope.conversation_refs)
        if not has_recall_source and not envelope.grounding.uncertain_points:
            raise TurnEnvelopeError("recall_requires_source_or_uncertainty")
    if envelope.dialogue_act in {DialogueAct.PERMISSION, DialogueAct.TASK_RESULT}:
        if not envelope.runtime_refs:
            raise TurnEnvelopeError("runtime_event_requires_runtime_source")
    if envelope.route is TurnRoute.TASK_CONTROL and not envelope.runtime_refs:
        raise TurnEnvelopeError("task_control_requires_runtime_source")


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
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise TurnEnvelopeError("turn_not_json") from exc
    if not isinstance(payload, dict):
        raise TurnEnvelopeError("turn_not_object")
    return payload


def _parse_grounding(value: object, *, known_ids: frozenset[str]) -> TurnGrounding:
    raw = value if isinstance(value, dict) else {}
    claims: list[GroundedClaim] = []
    raw_claims = raw.get("claims")
    if isinstance(raw_claims, list):
        for item in raw_claims[:24]:
            if not isinstance(item, dict):
                raise TurnEnvelopeError("invalid_grounded_claim")
            text = _required_text(item.get("text"), field="claim_text", limit=800)
            refs = _text_tuple(item.get("source_refs"), limit=16, item_limit=160)
            if not refs:
                raise TurnEnvelopeError("grounded_claim_requires_source")
            if any(ref not in known_ids for ref in refs):
                raise TurnEnvelopeError("unknown_source_ref")
            claims.append(GroundedClaim(text=text, source_refs=refs))
    return TurnGrounding(
        claims=tuple(claims),
        uncertain_points=_text_tuple(
            raw.get("uncertain_points"), limit=16, item_limit=800
        ),
    )


def _parse_task_brief(value: object) -> TaskBrief:
    if not isinstance(value, dict):
        raise TurnEnvelopeError("task_route_requires_task")
    goal = _bounded_text(value.get("goal"), limit=500)
    instructions = _bounded_text(value.get("instructions"), limit=6_000)
    if not goal or not instructions:
        raise TurnEnvelopeError("task_goal_and_instructions_required")
    relevant_context: list[TaskContextItem] = []
    raw_context = value.get("relevant_context")
    if isinstance(raw_context, list):
        for index, item in enumerate(raw_context[:12], start=1):
            if isinstance(item, dict):
                source = _bounded_text(item.get("source"), limit=120) or f"context_{index}"
                content = _bounded_text(item.get("content"), limit=1_200)
            else:
                source = f"context_{index}"
                content = _bounded_text(item, limit=1_200)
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
    )


def _parse_task_control(value: object) -> TaskControl:
    if not isinstance(value, dict):
        raise TurnEnvelopeError("task_control_route_requires_control")
    action = _bounded_text(value.get("action"), limit=40).lower()
    if action not in {"status", "cancel", "follow_up", "respond_permission"}:
        raise TurnEnvelopeError("unsupported_task_control_action")
    task_id = _bounded_text(value.get("task_id"), limit=120)
    permission_answer = _bounded_text(value.get("permission_answer"), limit=200)
    follow_up_task = None
    if action == "follow_up":
        follow_up_task = _parse_task_brief(value.get("follow_up_task"))
    if action == "respond_permission" and not permission_answer:
        raise TurnEnvelopeError("permission_answer_required")
    return TaskControl(
        action=action,
        task_id=task_id,
        permission_answer=permission_answer,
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
    text = str(value or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip()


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
