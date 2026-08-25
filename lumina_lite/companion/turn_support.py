from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from uuid import uuid4

from lumina_lite.avatar.sprite_player import default_motion_for_affect
from lumina_lite.companion.agent_results import AgentTaskResult
from lumina_lite.companion.response import CompanionResponse
from lumina_lite.companion.role import ConversationTurnEnvelope
from lumina_lite.companion.task_brief import TaskBrief
from lumina_lite.contracts.events import EventBus, EventType
from lumina_lite.observability import current_observability_context

MAX_TASK_SUMMARY_RESULTS = 8
MAX_TASK_SUMMARY_ARTIFACTS = 20
MAX_TASK_SUMMARY_VERIFICATION_CHECKS = 24
MAX_TASK_SUMMARY_REQUEST_ITEMS = 12
MAX_TASK_SUMMARY_ARTIFACT_PATH = 4_096


@dataclass(frozen=True)
class TaskResultDisplaySummary:
    task_id: str
    goal: str
    ok: bool
    status: str
    request: dict[str, object]
    results: tuple[dict[str, object], ...]
    artifacts: tuple[dict[str, object], ...]
    omitted_count: dict[str, int]

    def to_dict(self) -> dict[str, object]:
        return {
            "task_id": self.task_id,
            "goal": self.goal,
            "ok": self.ok,
            "status": self.status,
            "request": deepcopy(self.request),
            "results": deepcopy(list(self.results)),
            "artifacts": deepcopy(list(self.artifacts)),
            "omitted_count": dict(self.omitted_count),
        }


def build_task_result_display_summary(
    task_result: AgentTaskResult,
    task_brief: TaskBrief,
) -> TaskResultDisplaySummary:
    indexed_results = list(enumerate(task_result.results))
    selected_indices = sorted(
        index
        for index, _result in sorted(
            indexed_results,
            key=lambda item: (item[1].ok, item[0]),
        )[:MAX_TASK_SUMMARY_RESULTS]
    )
    remaining_check_budget = MAX_TASK_SUMMARY_VERIFICATION_CHECKS
    omitted_checks = 0
    results: list[dict[str, object]] = []
    for index in selected_indices:
        result = task_result.results[index]
        checks = list(result.verification_checks)
        selected_checks = checks[:remaining_check_budget]
        omitted_checks += len(checks) - len(selected_checks)
        remaining_check_budget -= len(selected_checks)
        results.append(
            {
                "tool": _bounded_runtime_fact(result.tool, limit=128),
                "ok": result.ok,
                "summary": _bounded_runtime_fact(result.summary, limit=600),
                "output": _bounded_runtime_fact(result.output, limit=1_600),
                "error": _bounded_runtime_fact(result.error, limit=1_600),
                "error_type": _bounded_runtime_fact(
                    result.error_type,
                    limit=128,
                ),
                "exit_code": result.exit_code,
                "verification_checks": [
                    {
                        _bounded_runtime_fact(str(key), limit=64):
                        _bounded_runtime_fact(str(value), limit=400)
                        for key, value in list(check.items())[:8]
                    }
                    for check in selected_checks
                ],
            }
        )
    omitted_checks += sum(
        len(task_result.results[index].verification_checks)
        for index, _result in indexed_results
        if index not in selected_indices
    )
    artifacts = tuple(
        _bounded_artifact(artifact.to_dict())
        for artifact in task_result.artifacts[:MAX_TASK_SUMMARY_ARTIFACTS]
    )
    request, omitted_request_items = _bounded_task_request(task_brief)
    return TaskResultDisplaySummary(
        task_id=_bounded_runtime_fact(task_result.task_id, limit=256),
        goal=_bounded_runtime_fact(task_result.goal, limit=600),
        ok=task_result.ok,
        status=(
            "interrupted"
            if task_result.interrupted
            else "completed" if task_result.ok else "failed"
        ),
        request=request,
        results=tuple(results),
        artifacts=artifacts,
        omitted_count={
            "results": max(0, len(task_result.results) - len(results)),
            "artifacts": max(
                0,
                len(task_result.artifacts) - len(artifacts),
            ),
            "verification_checks": omitted_checks,
            "request_items": omitted_request_items,
        },
    )


def motion_for_role_affect(affect: str) -> str:
    return default_motion_for_affect(affect)


def task_result_role_facts(
    summary: TaskResultDisplaySummary,
) -> dict[str, object]:
    facts: dict[str, object] = {
        "task": {
            "task_id": summary.task_id,
            "goal": summary.goal,
            "ok": summary.ok,
            "status": summary.status,
            "interrupted": summary.status == "interrupted",
            "request": deepcopy(summary.request),
            "omitted_count": dict(summary.omitted_count),
        }
    }
    for index, result in enumerate(summary.results, start=1):
        facts[f"result_{index}"] = deepcopy(result)
    for index, artifact in enumerate(summary.artifacts, start=1):
        facts[f"artifact_{index}"] = deepcopy(artifact)
    return facts


def task_result_history_metadata(
    summary: TaskResultDisplaySummary,
) -> dict[str, object]:
    return {"task_result": summary.to_dict()}


def new_message_id() -> str:
    return f"message_{uuid4().hex[:12]}"


def message_event_context(
    *,
    message_id: str,
    phase: str = "final",
    task_id: str = "",
) -> dict[str, str]:
    observation = current_observability_context()
    return {
        "message_id": message_id,
        "turn_id": observation.turn_id,
        "phase": phase,
        "task_id": task_id,
    }


def publish_assistant_finished(
    events: EventBus,
    *,
    text: str,
    message_id: str,
    task_result_summary: TaskResultDisplaySummary | None = None,
    phase: str = "final",
    task_id: str = "",
) -> None:
    summary = task_result_summary
    response = CompanionResponse(
        text=text,
        artifacts=(
            deepcopy(list(summary.artifacts))
            if summary is not None
            else []
        ),
        omitted_count=(
            dict(summary.omitted_count)
            if summary is not None
            else {}
        ),
        phase=phase,
        task_id=task_id,
        message_id=message_id,
        turn_id=current_observability_context().turn_id,
    )
    events.publish(EventType.ASSISTANT_MESSAGE_FINISHED, response.to_event_payload())


def role_history_metadata(
    envelope: ConversationTurnEnvelope,
) -> dict[str, object]:
    return {
        "role_turn_route": envelope.route.value,
        "role_dialogue_act": envelope.dialogue_act.value,
        "role_user_need": envelope.user_need.value,
        "role_response_mode": envelope.response_mode.value,
        "role_affect": envelope.affect,
        "role_evidence_refs": list(envelope.evidence_refs),
        "role_runtime_refs": list(envelope.runtime_refs),
        "role_conversation_refs": list(envelope.conversation_refs),
        "role_uncertain_points": list(envelope.grounding.uncertain_points),
        "role_memory_intent": (
            envelope.memory_intent.to_dict()
            if envelope.memory_intent is not None
            else None
        ),
        "role_commitment_intent": (
            envelope.commitment_intent.to_dict()
            if envelope.commitment_intent is not None
            else None
        ),
    }


def _bounded_runtime_fact(value: str, *, limit: int) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _bounded_task_request(
    task_brief: TaskBrief,
) -> tuple[dict[str, object], int]:
    context = task_brief.relevant_context[:MAX_TASK_SUMMARY_REQUEST_ITEMS]
    constraints = task_brief.constraints[:MAX_TASK_SUMMARY_REQUEST_ITEMS]
    expected_outputs = (
        task_brief.expected_outputs[:MAX_TASK_SUMMARY_REQUEST_ITEMS]
    )
    missing_inputs = task_brief.missing_inputs[:MAX_TASK_SUMMARY_REQUEST_ITEMS]
    omitted = (
        len(task_brief.relevant_context) - len(context)
        + len(task_brief.constraints) - len(constraints)
        + len(task_brief.expected_outputs) - len(expected_outputs)
        + len(task_brief.missing_inputs) - len(missing_inputs)
    )
    return (
        {
            "goal": _bounded_runtime_fact(task_brief.goal, limit=600),
            "instructions": _bounded_runtime_fact(
                task_brief.instructions,
                limit=1_600,
            ),
            "relevant_context": [
                {
                    "source": _bounded_runtime_fact(item.source, limit=128),
                    "content": _bounded_runtime_fact(item.content, limit=600),
                }
                for item in context
            ],
            "constraints": [
                _bounded_runtime_fact(item, limit=400)
                for item in constraints
            ],
            "expected_outputs": [
                _bounded_runtime_fact(item, limit=400)
                for item in expected_outputs
            ],
            "missing_inputs": [
                _bounded_runtime_fact(item, limit=400)
                for item in missing_inputs
            ],
        },
        max(0, omitted),
    )


def _bounded_artifact(value: dict[str, object]) -> dict[str, object]:
    result: dict[str, object] = {
        "path": _bounded_runtime_fact(
            str(value.get("path") or ""),
            limit=MAX_TASK_SUMMARY_ARTIFACT_PATH,
        ),
        "relative_path": _bounded_runtime_fact(
            str(value.get("relative_path") or ""),
            limit=1_024,
        ),
        "change": _bounded_runtime_fact(
            str(value.get("change") or ""),
            limit=64,
        ),
    }
    for key in ("before_sha256", "after_sha256"):
        raw = str(value.get(key) or "")
        if raw:
            result[key] = _bounded_runtime_fact(raw, limit=128)
    for key in ("before_size", "after_size"):
        raw_size = value.get(key)
        if isinstance(raw_size, int) and not isinstance(raw_size, bool):
            result[key] = raw_size
    return result
