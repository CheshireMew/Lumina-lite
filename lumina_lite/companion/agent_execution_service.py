from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from lumina_lite.companion.action_executor import ActionResult
from lumina_lite.companion.agent_models import AgentExecutionRequest
from lumina_lite.companion.agent_results import (
    AgentArtifact,
    AgentTaskResult,
    WorkspaceEvidenceInterrupted,
    WorkspaceSnapshot,
    capture_workspace_evidence,
    workspace_artifacts_since,
)
from lumina_lite.companion.agent_verification import (
    requested_workspace_evidence_paths,
    verify_requested_workspace_outcomes,
)
from lumina_lite.contracts.events import EventBus, EventType


class AgentExecutionService:
    """Owns task events, workspace snapshots, and final outcome verification."""

    def __init__(
        self,
        *,
        engine: str,
        events: EventBus,
        workspace_root: Path,
        run_cli: Callable[[AgentExecutionRequest, int], ActionResult],
        execution_cancelled: Callable[[int], bool],
        plan_payload: Callable[
            [AgentExecutionRequest, str, str],
            dict[str, object],
        ],
    ) -> None:
        self._engine = engine
        self._events = events
        self._workspace_root = workspace_root
        self._run_cli = run_cli
        self._execution_cancelled = execution_cancelled
        self._plan_payload = plan_payload

    def run(
        self,
        request: AgentExecutionRequest,
        *,
        summary: str,
        task_id: str,
        execution_token: int,
    ) -> AgentTaskResult:
        self._publish_started(request, summary, task_id)

        def should_stop() -> bool:
            return self._execution_cancelled(execution_token)

        try:
            self._workspace_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return self._finish(
                request,
                task_id,
                ActionResult(
                    tool=self._engine,
                    ok=False,
                    error=f"Unable to create the authorized workspace: {exc}",
                    error_type="filesystem_error",
                    summary=summary,
                ),
                (),
            )
        try:
            workspace_before = capture_workspace_evidence(
                self._workspace_root,
                evidence_paths=requested_workspace_evidence_paths(request),
                should_stop=should_stop,
            )
        except WorkspaceEvidenceInterrupted:
            return self._finish(
                request,
                task_id,
                _interrupted_action_result(self._engine, summary),
                (),
            )
        if should_stop():
            return self._finish(
                request,
                task_id,
                _interrupted_action_result(self._engine, summary),
                (),
            )
        result = self._run_cli(request, execution_token)
        try:
            artifacts = workspace_artifacts_since(
                self._workspace_root,
                workspace_before,
                should_stop=should_stop,
            )
        except WorkspaceEvidenceInterrupted:
            return self._finish(
                request,
                task_id,
                _interrupted_action_result(
                    result.tool or self._engine,
                    result.summary or summary,
                ),
                (),
            )
        result = self._verify_result(
            request,
            result,
            workspace_before=workspace_before,
            artifacts=artifacts,
            should_stop=should_stop,
        )
        return self._finish(request, task_id, result, artifacts)

    def _finish(
        self,
        request: AgentExecutionRequest,
        task_id: str,
        result: ActionResult,
        artifacts: tuple[AgentArtifact, ...],
    ) -> AgentTaskResult:
        self._events.publish(
            EventType.AGENT_STEP_FINISHED,
            {
                "task_id": task_id,
                "goal": request.goal,
                "index": 2,
                "step_id": "execution",
                "tool": result.tool,
                "summary": result.summary,
                "ok": result.ok,
                "exit_code": result.exit_code,
                "error_type": result.error_type,
            },
        )
        task_result = AgentTaskResult(
            goal=request.goal,
            results=[result],
            artifacts=artifacts,
            task_id=task_id,
        )
        self._publish_finished(task_result)
        return task_result

    def _publish_started(
        self,
        request: AgentExecutionRequest,
        summary: str,
        task_id: str,
    ) -> None:
        plan = self._plan_payload(request, summary, task_id)
        raw_steps = plan.get("steps")
        steps = raw_steps if isinstance(raw_steps, list) else []
        self._events.publish(
            EventType.AGENT_TASK_STARTED,
            {
                "task_id": task_id,
                "goal": request.goal,
                "step_count": len(steps),
                "status": "running",
            },
        )
        self._events.publish(
            EventType.AGENT_TASK_PLAN_CREATED,
            plan,
        )
        self._events.publish(
            EventType.AGENT_STEP_STARTED,
            {
                "task_id": task_id,
                "goal": request.goal,
                "index": 2,
                "step_id": "execution",
                "tool": self._engine,
                "risk": "medium",
                "summary": summary,
            },
        )

    def _verify_result(
        self,
        request: AgentExecutionRequest,
        result: ActionResult,
        *,
        workspace_before: WorkspaceSnapshot,
        artifacts: tuple[AgentArtifact, ...],
        should_stop: Callable[[], bool],
    ) -> ActionResult:
        if result.ok:
            try:
                verification_error = verify_requested_workspace_outcomes(
                    request,
                    workspace_root=self._workspace_root,
                    workspace_before=workspace_before,
                    artifacts=artifacts,
                    should_stop=should_stop,
                )
            except WorkspaceEvidenceInterrupted:
                return _interrupted_action_result(
                    result.tool or self._engine,
                    result.summary,
                )
            if verification_error:
                result = replace(
                    result,
                    ok=False,
                    error=verification_error,
                    error_type="verification_failed",
                )
        if result.ok and artifacts and not result.verification_checks:
            result = replace(
                result,
                ok=False,
                error=(
                    "Agent 修改了工作区，但没有返回任何文件结果验证项，"
                    "因此不能确认这些修改满足任务要求。"
                ),
                error_type="verification_failed",
            )
        return result

    def _publish_finished(self, task_result: AgentTaskResult) -> None:
        self._events.publish(
            EventType.AGENT_TASK_FINISHED,
            {
                "task_id": task_result.task_id,
                "goal": task_result.goal,
                "ok": task_result.ok,
                "status": (
                    "interrupted"
                    if task_result.interrupted
                    else "completed" if task_result.ok else "failed"
                ),
                "completed_steps": 3 if task_result.ok else 1,
                "failed_steps": 0 if task_result.ok else 1,
                "artifacts": [
                    artifact.to_dict() for artifact in task_result.artifacts
                ],
            },
        )


def _interrupted_action_result(tool: str, summary: str) -> ActionResult:
    return ActionResult(
        tool=tool,
        ok=False,
        error="Agent task was interrupted.",
        error_type="interrupted",
        summary=summary,
    )
