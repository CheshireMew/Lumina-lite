from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from lumina_lite.companion.agent_task_contract import (
    TASK_RECORD_SCHEMA_VERSION,
    AgentTaskWork,
    normalize_task_plan,
    plan_for_phase,
    project_task_snapshot,
)
from lumina_lite.contracts.events import EventType, RuntimeEvent


@dataclass
class ManagedAgentTask:
    work: AgentTaskWork
    status: str = "reserved"
    detail: str = ""
    presentation_error: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float = 0.0
    updated_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    cancel_requested: bool = False
    permission_question_id: str = ""
    permission_options: tuple[str, ...] = ()
    last_stream_publish_at: float = 0.0
    result_summary: str = ""
    error: str = ""
    artifacts: list[dict[str, object]] = field(default_factory=list)
    plan: dict[str, object] = field(default_factory=dict)
    sources: list[dict[str, str]] = field(default_factory=list)
    verification: list[dict[str, str]] = field(default_factory=list)
    execution_ok: bool | None = None
    presentation_claimed: bool = False
    presentation_committed: bool = False


def task_record(task: ManagedAgentTask) -> dict[str, object]:
    return {
        "schema_version": TASK_RECORD_SCHEMA_VERSION,
        "task_id": task.work.task_id,
        "retry_of": task.work.retry_of,
        "origin_turn_id": task.work.origin_turn_id,
        "goal": task.work.goal,
        "task_brief": dict(task.work.task_brief),
        "workspace_root": task.work.workspace_root,
        "cli_id": task.work.cli_id,
        "permission_mode": task.work.permission_mode,
        "status": task.status,
        "phase_code": task.status,
        "detail": task.detail,
        "presentation_error": task.presentation_error,
        "timestamps": {
            "created_at": iso_time(task.created_at),
            "started_at": iso_time(task.started_at) if task.started_at else "",
            "updated_at": iso_time(task.updated_at),
            "finished_at": iso_time(task.finished_at) if task.finished_at else "",
        },
        "cancel_requested": task.cancel_requested,
        "permission_question_id": task.permission_question_id,
        "permission_options": list(task.permission_options),
        "result_summary": task.result_summary,
        "error": task.error,
        "artifacts": list(task.artifacts),
        "plan": dict(task.plan),
        "sources": list(task.sources),
        "verification": list(task.verification),
        "execution_ok": task.execution_ok,
        "presentation_committed": task.presentation_committed,
    }


def task_snapshot(task: ManagedAgentTask) -> dict[str, object]:
    return project_task_snapshot(task_record(task))


def snapshot_matches_task(
    snapshot: dict[str, object],
    task: ManagedAgentTask,
) -> bool:
    timestamps = snapshot.get("timestamps")
    raw_timestamps = timestamps if isinstance(timestamps, dict) else {}
    return (
        str(snapshot.get("status") or "") == task.status
        and str(raw_timestamps.get("updated_at") or "") == iso_time(task.updated_at)
        and bool(snapshot.get("cancel_requested")) is task.cancel_requested
    )


def apply_runtime_event(
    task: ManagedAgentTask,
    event: RuntimeEvent,
    *,
    now: float,
) -> bool:
    """Apply one runtime fact to the local task projection."""

    task.updated_at = now
    stream_event = event.type in {
        EventType.AGENT_CLI_OUTPUT_DELTA,
        EventType.AGENT_CLI_ERROR_DELTA,
    }
    if stream_event and now - task.last_stream_publish_at < 1.0:
        return False
    if stream_event:
        task.last_stream_publish_at = now
    if event.type is EventType.AGENT_CLI_PERMISSION_REQUIRED:
        task.status = "waiting_permission"
        task.detail = str(event.payload.get("text") or task.detail).strip()
        task.permission_question_id = str(
            event.payload.get("question_id") or ""
        ).strip()
        raw_options = event.payload.get("options_raw")
        options: list[str] = []
        if isinstance(raw_options, list):
            for raw in raw_options:
                if isinstance(raw, dict):
                    value = str(raw.get("value") or raw.get("label") or "").strip()
                else:
                    value = str(raw or "").strip()
                if value:
                    options.append(value)
        if not options:
            labels = event.payload.get("options")
            if isinstance(labels, list):
                options = [
                    str(value).strip()
                    for value in labels
                    if str(value).strip()
                ]
        task.permission_options = tuple(options or ("yes", "no"))
        task.plan = plan_for_phase(task.plan, "waiting_permission")
    elif event.type is EventType.AGENT_TASK_PLAN_CREATED:
        received_plan = normalize_task_plan(event.payload)
        if received_plan:
            task.plan = received_plan
    elif event.type is EventType.AGENT_STEP_STARTED:
        task.status = "running"
        task.detail = str(
            event.payload.get("summary")
            or event.payload.get("tool")
            or task.work.goal
        ).strip()
        task.permission_question_id = ""
        task.permission_options = ()
        task.plan = plan_for_phase(task.plan, "running")
    elif event.type is EventType.AGENT_STEP_FINISHED:
        task.status = "running"
        task.plan = plan_for_phase(
            task.plan,
            "verified",
            execution_ok=bool(event.payload.get("ok")),
        )
    return True


def iso_time(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
