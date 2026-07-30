from __future__ import annotations

from pathlib import Path

from lumina_lite.companion.action_executor import ActionResult
from lumina_lite.companion.agent_models import (
    AgentExecutionRequest,
    CliProcessResult,
    CliRunState,
)
from lumina_lite.companion.agent_verification import (
    expected_file_output_paths,
    normalize_workspace_path,
)
from lumina_lite.companion.failure_classification import (
    looks_like_configuration_failure,
    looks_like_dependency_failure,
)
from lumina_lite.companion.workspace_policy import outside_workspace_path


def action_result_from_cli_process(
    completed: CliProcessResult,
    *,
    request: AgentExecutionRequest,
    engine: str,
    summary: str,
    workspace_root: Path,
) -> ActionResult:
    if completed.permission_question is not None:
        return ActionResult(
            tool=engine,
            ok=False,
            error=f"CLI requires permission: {completed.permission_question.text}",
            error_type="permission_required",
            summary=summary,
        )
    state = completed.state
    output = state.output
    error = state.error
    if completed.return_code == 0 and not state.cli_reported_error:
        return _successful_process_result(
            completed,
            request=request,
            engine=engine,
            summary=summary,
            workspace_root=workspace_root,
        )
    error_text = error or output or f"{engine} exited with code {completed.return_code}"
    return ActionResult(
        tool=engine,
        ok=False,
        error=error_text,
        exit_code=completed.return_code,
        error_type=_process_error_type(state, error_text),
        summary=summary,
    )


def _successful_process_result(
    completed: CliProcessResult,
    *,
    request: AgentExecutionRequest,
    engine: str,
    summary: str,
    workspace_root: Path,
) -> ActionResult:
    state = completed.state
    output = state.output
    if state.task_status == "failed":
        return ActionResult(
            tool=engine,
            ok=False,
            output=output,
            error=(
                state.task_summary
                or _latest_tool_error(state)
                or "Agent reported that the requested task was not completed."
            ),
            exit_code=completed.return_code,
            error_type="task_failed",
            summary=summary,
        )
    if state.tool_errors:
        return ActionResult(
            tool=engine,
            ok=False,
            output=output,
            error=_latest_tool_error(state),
            exit_code=completed.return_code,
            error_type="cli_error",
            summary=summary,
        )
    verification_error = verify_cli_task_checks(
        state.task_checks,
        workspace_root=workspace_root,
    ) or required_cli_task_checks_error(
        request,
        state.task_checks,
        workspace_root=workspace_root,
    )
    if verification_error:
        return ActionResult(
            tool=engine,
            ok=False,
            output=output,
            error=verification_error,
            exit_code=completed.return_code,
            error_type="verification_failed",
            summary=summary,
        )
    if not state.task_status:
        return ActionResult(
            tool=engine,
            ok=False,
            output=output,
            error=(
                "Agent CLI 没有返回 Lumina 要求的结构化任务结果，"
                "因此无法确认任务是否真的完成。"
            ),
            exit_code=completed.return_code,
            error_type="protocol_error",
            summary=summary,
        )
    return ActionResult(
        tool=engine,
        ok=True,
        output=output,
        exit_code=completed.return_code,
        summary=summary,
        verification_checks=state.task_checks,
    )


def verify_cli_task_checks(
    checks: tuple[dict[str, str], ...],
    *,
    workspace_root: Path,
) -> str:
    root = workspace_root.resolve()
    for check in checks:
        kind = str(check.get("kind") or "").strip()
        raw_path = str(check.get("path") or "").strip()
        if kind not in {"path_exists", "path_absent"} or not raw_path:
            return "Agent 返回了无效的文件结果验证项。"
        outside = outside_workspace_path(raw_path, root)
        if outside:
            return f"结果验证被拒绝：路径不在授权工作区内：{outside}"
        path = Path(raw_path).expanduser()
        target = path.resolve() if path.is_absolute() else (root / path).resolve()
        exists = target.exists() or target.is_symlink()
        if kind == "path_exists" and not exists:
            return f"结果验证失败：预期存在的路径并不存在：{target}"
        if kind == "path_absent" and exists:
            return f"结果验证失败：预期删除的路径仍然存在：{target}"
    return ""


def required_cli_task_checks_error(
    request: AgentExecutionRequest,
    checks: tuple[dict[str, str], ...],
    *,
    workspace_root: Path,
) -> str:
    actual_paths = {
        normalize_workspace_path(check.get("path"), workspace_root)
        for check in checks
    }
    missing = [
        path
        for path in expected_file_output_paths(request)
        if normalize_workspace_path(path, workspace_root) not in actual_paths
    ]
    if not missing:
        return ""
    return "Agent 没有验证任务要求的文件结果：" + "、".join(missing)


def _process_error_type(state: CliRunState, error_text: str) -> str:
    error_type = "command_failed"
    if state.cli_reported_error:
        error_type = "cli_error"
    if state.permission_timeout:
        error_type = "timeout"
    if state.cancelled:
        error_type = "interrupted"
    if looks_like_dependency_failure(error_text):
        error_type = "dependency_missing"
    if looks_like_configuration_failure(error_text, include_authentication=True):
        error_type = "config_missing"
    if "escapes agent workspace" in error_text.lower():
        error_type = "workspace_boundary"
    return error_type


def _latest_tool_error(state: CliRunState) -> str:
    return state.tool_errors[-1] if state.tool_errors else ""
