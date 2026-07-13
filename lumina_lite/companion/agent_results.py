from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from lumina_lite.companion.action_executor import ActionResult

IGNORED_ARTIFACT_DIRECTORIES = frozenset(
    {
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        ".venv-lite",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
    }
)


@dataclass(frozen=True)
class AgentTaskResult:
    goal: str
    results: list[ActionResult]
    artifacts: tuple["AgentArtifact", ...] = ()
    task_id: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.results) and all(result.ok for result in self.results)

    @property
    def interrupted(self) -> bool:
        return any(result.error_type == "interrupted" for result in self.results)


@dataclass(frozen=True)
class AgentArtifact:
    path: str
    relative_path: str
    change: str
    before_sha256: str = ""
    after_sha256: str = ""
    before_size: int | None = None
    after_size: int | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "path": self.path,
            "relative_path": self.relative_path,
            "change": self.change,
        }
        if self.before_sha256:
            payload["before_sha256"] = self.before_sha256
        if self.after_sha256:
            payload["after_sha256"] = self.after_sha256
        if self.before_size is not None:
            payload["before_size"] = self.before_size
        if self.after_size is not None:
            payload["after_size"] = self.after_size
        return payload


@dataclass(frozen=True)
class WorkspaceFileEvidence:
    mtime_ns: int
    size: int
    sha256: str


WorkspaceFileSnapshot = dict[str, WorkspaceFileEvidence]


def snapshot_workspace_files(workspace_root: str | Path) -> WorkspaceFileSnapshot:
    root = Path(workspace_root).resolve()
    if not root.is_dir():
        return {}
    snapshot: WorkspaceFileSnapshot = {}
    for directory, names, files in os.walk(root):
        names[:] = [name for name in names if name not in IGNORED_ARTIFACT_DIRECTORIES]
        base = Path(directory)
        for filename in files:
            path = base / filename
            try:
                if path.is_symlink():
                    continue
                stat = path.stat()
                snapshot[path.relative_to(root).as_posix()] = WorkspaceFileEvidence(
                    mtime_ns=stat.st_mtime_ns,
                    size=stat.st_size,
                    sha256=_file_sha256(path),
                )
            except OSError:
                continue
    return snapshot


def workspace_artifacts_since(
    workspace_root: str | Path,
    before: WorkspaceFileSnapshot,
) -> tuple[AgentArtifact, ...]:
    root = Path(workspace_root).resolve()
    after = snapshot_workspace_files(root)
    artifacts: list[AgentArtifact] = []
    for relative_path, signature in after.items():
        previous = before.get(relative_path)
        if previous is not None and previous.sha256 == signature.sha256:
            continue
        path = (root / Path(relative_path)).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            continue
        artifacts.append(
            AgentArtifact(
                path=str(path),
                relative_path=relative_path,
                change="created" if previous is None else "modified",
                before_sha256=previous.sha256 if previous is not None else "",
                after_sha256=signature.sha256,
                before_size=previous.size if previous is not None else None,
                after_size=signature.size,
            )
        )
    for relative_path, previous in before.items():
        if relative_path in after:
            continue
        path = (root / Path(relative_path)).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            continue
        artifacts.append(
            AgentArtifact(
                path=str(path),
                relative_path=relative_path,
                change="deleted",
                before_sha256=previous.sha256,
                before_size=previous.size,
            )
        )
    return tuple(sorted(artifacts, key=lambda item: (item.change != "created", item.relative_path)))


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def interrupted_task_result(goal: str, *, tool: str = "agent_task", summary: str = "") -> AgentTaskResult:
    return AgentTaskResult(
        goal=goal,
        results=[
            ActionResult(
                tool=tool,
                ok=False,
                error="Agent task was interrupted.",
                error_type="interrupted",
                summary=summary,
            )
        ],
    )


def agent_failure_next_step(result: ActionResult | None) -> str:
    if result is None:
        return "先补充至少一个明确动作，再继续推进。"
    label = agent_failure_label(result.error_type)
    cli_name = _cli_tool_label(result.tool)
    if result.error_type == "workspace_boundary":
        return "先把目标限制在授权文件夹内，或重新选择授权 workspace。"
    if result.error_type == "permission_denied":
        return "先确认相关权限或开启必要的 Agent 设置，再继续执行。"
    if result.error_type == "invalid_arguments":
        return f"先补齐 {result.tool} 需要的参数，再继续推进。"
    if result.error_type == "not_found":
        return "先确认目标路径存在，或重新指定要处理的文件。"
    if result.error_type == "command_failed":
        if cli_name:
            return f"先查看 {cli_name} 输出中的失败点，修正后再重新执行这个 Agent 任务。"
        return "先查看命令输出中的具体失败点，修正后再重新运行。"
    if result.error_type == "test_failed":
        return "先看失败测试和断言位置，修正行为后再重新跑测试。"
    if result.error_type == "dependency_missing":
        if cli_name:
            return f"先安装或修复 {cli_name} CLI，并确认它能从当前环境启动。"
        return "先安装或配置缺失依赖，再重新执行这个步骤。"
    if result.error_type == "packaging_failed":
        return "先查看打包输出里的缺失资源、hook 或 spec 配置，再重新打包。"
    if result.error_type == "config_missing":
        if cli_name:
            return f"先完成 {cli_name} 的登录、API Key 或配置，再重新执行这个 Agent 任务。"
        return "先补齐或修复缺失配置，再重新执行这个步骤。"
    if result.error_type == "provider_unavailable":
        return "先确认 provider 是否启用、凭据是否配置，再重新执行。"
    if result.error_type == "permission_required":
        return "先在 Lumina 的 Agent 权限提示里确认或拒绝这一步，确认后任务会继续写回 CLI。"
    if result.error_type == "cli_error":
        if cli_name:
            return f"先查看 {cli_name} 返回的错误内容，修正配置或任务输入后再重新执行。"
        return "先查看 CLI 返回的错误内容，修正后再重新执行。"
    if result.error_type == "timeout":
        if cli_name:
            return f"先缩小任务范围或提高 Agent 超时时间，再重新运行 {cli_name}。"
        return "先缩小命令范围或提高超时时间，再重新执行。"
    if result.error_type == "interrupted":
        return "任务已中断，后台 CLI 进程已停止；需要时可以重新发起。"
    if result.error_type == "unknown_tool":
        return "先改用当前 Agent 注册表里已有的工具。"
    return f"先处理{label}，再继续推进。"


def _cli_tool_label(tool: str) -> str:
    return {
        "claude_code": "Claude Code",
        "codex_cli": "Codex",
        "grok_build": "Grok Build",
    }.get(tool, "")


def agent_failure_label(error_type: str) -> str:
    return {
        "workspace_boundary": "超出授权文件夹",
        "permission_denied": "权限不足",
        "invalid_arguments": "参数不完整",
        "not_found": "路径不存在",
        "command_failed": "命令执行失败",
        "timeout": "执行超时",
        "unknown_tool": "未知工具",
        "filesystem_error": "文件系统错误",
        "execution_error": "执行异常",
        "test_failed": "测试失败",
        "dependency_missing": "依赖缺失",
        "packaging_failed": "打包失败",
        "config_missing": "配置缺失",
        "provider_unavailable": "Provider 不可用",
        "cli_error": "CLI 返回错误",
        "permission_required": "等待权限确认",
        "interrupted": "已中断",
    }.get(error_type, "未分类错误")
