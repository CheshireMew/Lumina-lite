from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from lumina_lite.companion.agent_models import AgentExecutionRequest
from lumina_lite.companion.agent_results import (
    AgentArtifact,
    WorkspaceEvidenceInterrupted,
    WorkspaceSnapshot,
)
from lumina_lite.companion.workspace_policy import outside_workspace_path


def verify_requested_workspace_outcomes(
    request: AgentExecutionRequest,
    *,
    workspace_root: Path,
    workspace_before: WorkspaceSnapshot,
    artifacts: tuple[AgentArtifact, ...],
    should_stop: Callable[[], bool] | None = None,
) -> str:
    """Verify explicit task outcomes without trusting the CLI's success claims."""
    root = workspace_root.resolve()
    del workspace_before
    changed_paths = {artifact.relative_path.casefold() for artifact in artifacts}
    for raw_path in expected_file_output_paths(request):
        if should_stop is not None and should_stop():
            raise WorkspaceEvidenceInterrupted(
                "Workspace outcome verification was interrupted."
            )
        target, error = _workspace_target(raw_path, root)
        if error:
            return error
        if target is None:
            return "结果验证失败：预期输出路径没有解析结果。"
        relative = target.relative_to(root).as_posix().casefold()
        prefix = relative.rstrip("/") + "/"
        if relative not in changed_paths and not any(
            path.startswith(prefix) for path in changed_paths
        ):
            return f"结果验证失败：预期输出没有由本次任务创建、修改或删除：{target}"
    return ""


def expected_file_output_paths(request: AgentExecutionRequest) -> tuple[str, ...]:
    raw_outputs = request.task_brief.get("expected_outputs")
    if not isinstance(raw_outputs, list):
        return ()
    paths: list[str] = []
    for value in raw_outputs:
        candidate = str(value or "").strip().strip("`\"'")
        if _looks_like_file_output(candidate) and candidate not in paths:
            paths.append(candidate)
    return tuple(paths)


def requested_workspace_evidence_paths(
    request: AgentExecutionRequest,
) -> tuple[str, ...]:
    return expected_file_output_paths(request)


def normalize_workspace_path(value: object, workspace_root: Path) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    path = Path(raw).expanduser()
    target = path.resolve() if path.is_absolute() else (workspace_root / path).resolve()
    try:
        return target.relative_to(workspace_root.resolve()).as_posix().casefold()
    except ValueError:
        return str(target).casefold()


def _workspace_target(value: object, root: Path) -> tuple[Path | None, str]:
    raw = str(value or "").strip()
    if not raw:
        return None, "结果验证失败：任务要求的文件路径为空。"
    outside = outside_workspace_path(raw, root)
    if outside:
        return None, f"结果验证被拒绝：路径不在授权工作区内：{outside}"
    path = Path(raw).expanduser()
    target = path.resolve() if path.is_absolute() else (root / path).resolve()
    return target, ""


def _looks_like_file_output(value: str) -> bool:
    if not value or len(value) > 260 or any(character.isspace() for character in value):
        return False
    if value.lower().startswith(("http://", "https://", "lumina-folder://")):
        return False
    return "/" in value or "\\" in value or bool(Path(value).suffix)
