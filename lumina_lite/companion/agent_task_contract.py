from __future__ import annotations

from collections.abc import Callable, Iterable
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from lumina_lite.companion.agent_models import AgentExecutionRequest
from lumina_lite.companion.agent_results import AgentTaskResult
from lumina_lite.companion.task_page import AgentTaskPage
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport

TASK_PLAN_SCHEMA_VERSION = 1
TASK_PLAN_STEP_IDS = ("boundary", "execution", "verification")
TASK_PLAN_STATUSES = frozenset(
    {"pending", "running", "completed", "failed", "cancelled"}
)
MAX_TASK_PLAN_STEPS = 16
MAX_TASK_RECEIPT_ITEMS = 128
MAX_TASK_RECEIPT_TEXT_CHARS = 8_000
TASK_RECORD_SCHEMA_VERSION = 2
MAX_PENDING_AGENT_TASKS = 32
TERMINAL_TASK_STATUSES = frozenset(
    {"completed", "failed", "cancelled", "interrupted"}
)
ACTIVE_TASK_STATUSES = frozenset(
    {
        "reserved",
        "queued",
        "running",
        "waiting_permission",
        "waiting_client",
        "blocked",
        "cancelling",
        "finalizing",
    }
)
TASK_PHASE_CODES = ACTIVE_TASK_STATUSES | TERMINAL_TASK_STATUSES


class AgentTaskQueueFullError(RuntimeError):
    """Raised before persistence when all pending task slots are occupied."""


def _noop_prepare_result(_result: AgentTaskResult) -> None:
    return


@dataclass(frozen=True)
class AgentTaskWork:
    task_id: str
    goal: str
    runner: Callable[[], AgentTaskResult]
    on_finished: Callable[[AgentTaskResult], None]
    prepare_result: Callable[[AgentTaskResult], object] = _noop_prepare_result
    retry_of: str = ""
    origin_turn_id: str = ""
    task_brief: dict[str, object] = field(default_factory=dict)
    workspace_root: str = ""
    cli_id: str = ""
    permission_mode: str = ""
    plan: dict[str, object] = field(default_factory=dict)
    sources: tuple[dict[str, str], ...] = ()


@dataclass(frozen=True)
class AgentTaskAdoptionContext:
    client_id: str
    engine: str
    permission_mode: str
    run_existing: Callable[[AgentExecutionRequest], AgentTaskResult]


class AgentTaskManagerPort(Protocol):
    def activate_projection(
        self,
        on_ready: Callable[
            [AgentTaskAdoptionContext, list[dict[str, Any]]],
            None,
        ],
    ) -> None:
        ...

    def submit(self, work: AgentTaskWork) -> dict[str, object]:
        ...

    def reserve(self, work: AgentTaskWork) -> dict[str, object]:
        ...

    def activate(self, task_id: str) -> dict[str, object]:
        ...

    def adopt(self, work: AgentTaskWork) -> bool:
        ...

    def abort_reservation(self, task_id: str, *, detail: str) -> bool:
        ...

    def cancel(self, task_id: str = "", *, workspace_root: str = "") -> bool:
        ...

    def revise(
        self,
        task_id: str,
        *,
        instruction: str,
        workspace_root: str = "",
    ) -> bool:
        ...

    def is_cancel_requested(self, task_id: str) -> bool:
        ...

    def permission_answered(
        self,
        task_id: str = "",
        *,
        workspace_root: str = "",
    ) -> None:
        ...

    def active_snapshots(
        self,
        *,
        workspace_root: str,
    ) -> list[dict[str, object]]:
        ...

    def task_history(
        self,
        *,
        workspace_root: str,
        page: int = 1,
        page_size: int = 50,
    ) -> AgentTaskPage:
        ...

    def task_detail(
        self,
        task_id: str,
        *,
        workspace_root: str,
    ) -> dict[str, object] | None:
        ...

    def storage_diagnostics(self) -> dict[str, object]:
        ...

    def snapshot(
        self,
        task_id: str = "",
        *,
        workspace_root: str,
    ) -> dict[str, object] | None:
        ...

    def prompt_context(self, *, workspace_root: str) -> str:
        ...

    def session_resume_hint(self, *, workspace_root: str) -> str:
        ...

    def commit_finalization(
        self,
        task_id: str,
        commit: Callable[[], None],
    ) -> bool:
        ...

    def wait_for_idle(self, timeout: float | None = None) -> bool:
        ...

    def can_reconfigure(self) -> bool:
        ...

    def request_shutdown(self) -> None:
        ...

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        ...


def task_phase_code(status: object, phase_code: object = "") -> str:
    normalized_phase = str(phase_code or "").strip().lower()
    if normalized_phase in TASK_PHASE_CODES:
        return normalized_phase
    normalized_status = str(status or "").strip().lower()
    return normalized_status if normalized_status in TASK_PHASE_CODES else "queued"


def project_task_snapshot(record: dict[str, object]) -> dict[str, object]:
    timestamps = record.get("timestamps")
    raw_timestamps = timestamps if isinstance(timestamps, dict) else {}
    created = str(raw_timestamps.get("created_at") or record.get("created_at") or "")
    started = str(raw_timestamps.get("started_at") or record.get("started_at") or "")
    updated = str(raw_timestamps.get("updated_at") or record.get("updated_at") or "")
    finished = str(raw_timestamps.get("finished_at") or record.get("finished_at") or "")
    start = _parse_iso_timestamp(started or created)
    end = _parse_iso_timestamp(finished or updated)
    return {
        **record,
        "phase_code": task_phase_code(
            record.get("status"),
            record.get("phase_code"),
        ),
        "created_at": created,
        "started_at": started,
        "updated_at": updated,
        "finished_at": finished,
        "elapsed_seconds": max(0, int(end - start)) if start and end else 0,
    }


def build_task_plan(
    task_brief: object,
    *,
    cli_id: str,
    permission_mode: str,
    revision: int = 1,
    review_source: str = "explicit_task_request",
) -> dict[str, object]:
    """Build the execution contract that Lite itself actually performs."""

    brief = task_brief if isinstance(task_brief, dict) else {}
    expected_outputs = _string_list(brief.get("expected_outputs"), limit=16)
    output_detail = (
        "；预期产物：" + "、".join(expected_outputs)
        if expected_outputs
        else ""
    )
    engine = str(cli_id or "Agent CLI").strip() or "Agent CLI"
    policy = str(permission_mode or "plan").strip() or "plan"
    return normalize_task_plan(
        {
            "schema_version": TASK_PLAN_SCHEMA_VERSION,
            "revision": max(1, int(revision)),
            "status": "pending",
            "review": {
                "status": (
                    "revised" if review_source == "user_revision" else "accepted"
                ),
                "source": review_source,
                "instruction": "",
                "updated_at": _now(),
            },
            "steps": [
                {
                    "id": "boundary",
                    "index": 1,
                    "kind": "boundary",
                    "summary": "确认任务目标、授权工作区和权限策略",
                    "status": "pending",
                    "detail": f"权限策略：{policy}",
                },
                {
                    "id": "execution",
                    "index": 2,
                    "kind": "execution",
                    "summary": f"通过 {engine} 执行任务",
                    "status": "pending",
                    "detail": "CLI 内部步骤保持不透明，只记录真实运行状态。",
                },
                {
                    "id": "verification",
                    "index": 3,
                    "kind": "verification",
                    "summary": "核对执行结果、验证项和工作区产物",
                    "status": "pending",
                    "detail": "只有验证通过后任务才会报告完成" + output_detail,
                },
            ],
        }
    )


def task_plan_revision(task_brief: object) -> tuple[int, str]:
    brief = task_brief if isinstance(task_brief, dict) else {}
    instructions = str(brief.get("instructions") or "")
    marker = "用户补充要求："
    revisions = instructions.count(marker)
    instruction = instructions.rsplit(marker, 1)[-1].strip() if revisions else ""
    return revisions + 1, _text(instruction, MAX_TASK_RECEIPT_TEXT_CHARS)


def normalize_task_plan(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or not value:
        return {}
    raw_steps = value.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        return {}
    steps: list[dict[str, object]] = []
    seen: set[str] = set()
    for fallback_index, raw in enumerate(raw_steps[:MAX_TASK_PLAN_STEPS], start=1):
        if not isinstance(raw, dict):
            continue
        step_id = _text(raw.get("id"), 64) or f"step_{fallback_index}"
        if step_id in seen:
            continue
        seen.add(step_id)
        status = _task_status(raw.get("status"))
        steps.append(
            {
                "id": step_id,
                "index": positive_int(raw.get("index"), fallback_index),
                "kind": _text(raw.get("kind"), 64) or "execution",
                "summary": _text(raw.get("summary"), 2_048),
                "status": status,
                "detail": _text(raw.get("detail"), MAX_TASK_RECEIPT_TEXT_CHARS),
            }
        )
    if not steps:
        return {}
    raw_review = value.get("review")
    review = raw_review if isinstance(raw_review, dict) else {}
    review_status = _text(review.get("status"), 32) or "accepted"
    if review_status not in {"accepted", "revised"}:
        review_status = "accepted"
    return {
        "schema_version": TASK_PLAN_SCHEMA_VERSION,
        "revision": positive_int(value.get("revision"), 1),
        "status": _task_status(value.get("status")),
        "review": {
            "status": review_status,
            "source": _text(review.get("source"), 128),
            "instruction": _text(
                review.get("instruction"), MAX_TASK_RECEIPT_TEXT_CHARS
            ),
            "updated_at": _text(review.get("updated_at"), 128),
        },
        "steps": sorted(
            steps,
            key=lambda item: positive_int(item.get("index"), 1),
        ),
    }


def plan_for_phase(
    plan: object,
    phase: str,
    *,
    execution_ok: bool | None = None,
    revision: int | None = None,
    revision_instruction: str = "",
) -> dict[str, object]:
    normalized = normalize_task_plan(plan)
    if not normalized:
        return {}
    updated = deepcopy(normalized)
    raw_updated_steps = updated.get("steps")
    updated_steps = raw_updated_steps if isinstance(raw_updated_steps, list) else []
    steps = {
        str(item.get("id") or ""): item
        for item in updated_steps
        if isinstance(item, dict)
    }
    boundary = steps.get("boundary")
    execution = steps.get("execution")
    verification = steps.get("verification")
    normalized_phase = str(phase or "").strip().lower()

    if normalized_phase == "queued":
        _set_step(boundary, "completed")
        _set_step(execution, "pending")
        _set_step(verification, "pending")
        updated["status"] = "pending"
    elif normalized_phase in {"running", "waiting_permission"}:
        _set_step(boundary, "completed")
        _set_step(execution, "running")
        updated["status"] = "running"
    elif normalized_phase == "verified":
        _set_step(boundary, "completed")
        _set_step(execution, "completed" if execution_ok is not False else "failed")
        _set_step(
            verification,
            "completed" if execution_ok is not False else "failed",
        )
        updated["status"] = "completed" if execution_ok is not False else "failed"
    elif normalized_phase in {"completed", "failed"}:
        ok = normalized_phase == "completed"
        _set_step(boundary, "completed")
        _set_step(execution, "completed" if ok else "failed")
        _set_step(verification, "completed" if ok else "failed")
        updated["status"] = normalized_phase
    elif normalized_phase in {"cancelled", "interrupted", "cancelling"}:
        for step in (boundary, execution, verification):
            if isinstance(step, dict) and step.get("status") in {"pending", "running"}:
                step["status"] = "cancelled"
        updated["status"] = "cancelled"

    if revision is not None or revision_instruction:
        updated["revision"] = max(
            positive_int(updated.get("revision"), 1),
            int(revision or 0),
        )
        updated["review"] = {
            "status": "revised",
            "source": "user_revision",
            "instruction": _text(
                revision_instruction, MAX_TASK_RECEIPT_TEXT_CHARS
            ),
            "updated_at": _now(),
        }
    return normalize_task_plan(updated)


def task_sources(task_brief: object) -> list[dict[str, str]]:
    brief = task_brief if isinstance(task_brief, dict) else {}
    raw_context = brief.get("relevant_context")
    if not isinstance(raw_context, list):
        return []
    sources: list[dict[str, str]] = []
    for raw in raw_context[:MAX_TASK_RECEIPT_ITEMS]:
        if not isinstance(raw, dict):
            continue
        excerpt = _text(raw.get("content"), MAX_TASK_RECEIPT_TEXT_CHARS)
        if not excerpt:
            continue
        reference = _text(raw.get("source"), 256)
        sources.append(
            {
                "kind": "task_context",
                "label": reference or "任务上下文",
                "reference": reference,
                "excerpt": excerpt,
            }
        )
    return sources


def normalize_task_sources(value: object) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    sources: list[dict[str, str]] = []
    for raw in value[:MAX_TASK_RECEIPT_ITEMS]:
        if not isinstance(raw, dict):
            continue
        excerpt = _text(raw.get("excerpt"), MAX_TASK_RECEIPT_TEXT_CHARS)
        reference = _text(raw.get("reference"), 4_096)
        if not excerpt and not reference:
            continue
        sources.append(
            {
                "kind": _text(raw.get("kind"), 64) or "task_context",
                "label": _text(raw.get("label"), 512),
                "reference": reference,
                "excerpt": excerpt,
            }
        )
    return sources


class VerificationResult(Protocol):
    @property
    def verification_checks(
        self,
    ) -> tuple[dict[str, str], ...] | list[dict[str, str]]:
        ...

    @property
    def ok(self) -> bool:
        ...


def verification_receipt(
    results: Iterable[VerificationResult],
) -> list[dict[str, str]]:
    checks: list[dict[str, str]] = []
    for result in results:
        raw_checks = result.verification_checks
        result_ok = result.ok
        if not isinstance(raw_checks, (list, tuple)):
            continue
        for raw in raw_checks:
            if len(checks) >= MAX_TASK_RECEIPT_ITEMS:
                return checks
            if not isinstance(raw, dict):
                continue
            kind = _text(raw.get("kind"), 128)
            path = _text(raw.get("path"), 4_096)
            checks.append(
                {
                    "kind": kind,
                    "status": _text(raw.get("status"), 64)
                    or ("verified" if result_ok else "failed"),
                    "summary": _text(
                        raw.get("summary"), MAX_TASK_RECEIPT_TEXT_CHARS
                    )
                    or " · ".join(value for value in (kind, path) if value),
                    "path": path,
                }
            )
    return checks


def normalize_verification_receipt(value: object) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    return verification_receipt(
        _ReceiptResult(raw)
        for raw in value[:MAX_TASK_RECEIPT_ITEMS]
        if isinstance(raw, dict)
    )


class _ReceiptResult:
    def __init__(self, value: dict[str, Any]) -> None:
        self.verification_checks = (value,)
        self.ok = str(value.get("status") or "").strip().lower() in {
            "verified",
            "passed",
            "completed",
            "ok",
        }


def _set_step(step: dict[str, object] | None, status: str) -> None:
    if isinstance(step, dict):
        step["status"] = status


def _task_status(value: object) -> str:
    status = str(value or "pending").strip().lower()
    return status if status in TASK_PLAN_STATUSES else "pending"


def positive_int(value: object, fallback: int) -> int:
    if isinstance(value, bool):
        return fallback
    try:
        parsed = int(str(value))
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed > 0 else fallback


def _string_list(value: object, *, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return [
        text
        for item in value[:limit]
        if (text := _text(item, 2_048))
    ]


def _text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:limit]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso_timestamp(value: str) -> float:
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return 0.0
