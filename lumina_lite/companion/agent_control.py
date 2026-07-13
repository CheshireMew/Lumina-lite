from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from lumina_lite.companion.agent_results import (
    AgentTaskResult,
    agent_failure_label,
    agent_failure_next_step,
)
from lumina_lite.config.models import AppConfig

@dataclass(frozen=True)
class RuntimeCommand:
    reply: str
    mode: str | None = None
    permission_mode: str | None = None


def agent_mode_enabled(config: AppConfig) -> bool:
    return normalize_agent_mode(config.agent.mode) == "agent"


def runtime_command_from_message(message: str, *, cli_id: str) -> RuntimeCommand | None:
    text = message.strip()
    lower = text.lower()
    if lower in {"/help", "/?"}:
        return RuntimeCommand(runtime_command_help_text(cli_id=cli_id))
    if lower in {"/agent", "/task", "/mode agent", "/mode task", "/模式 agent", "/模式 agent模式", "/模式 任务", "/模式 任务模式"}:
        return RuntimeCommand("已切到任务模式。普通聊天仍然聊天，明确任务才会调用执行 CLI。", mode="agent")
    if lower in {"/chat", "/mode chat", "/模式 chat", "/模式 聊天", "/模式 陪伴", "/模式 陪伴模式"}:
        return RuntimeCommand("已切到陪伴模式。后续只聊天，不会执行本地文件或命令任务。", mode="chat")
    if lower.startswith("/permission ") or lower.startswith("/权限 "):
        raw = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) == 2 else ""
        permission = _runtime_permission_alias(raw)
        if permission is None:
            return RuntimeCommand("权限模式不认识。可用：plan、edit、auto。")
        return RuntimeCommand(
            f"权限模式已切到 {_runtime_permission_label(permission)}。",
            permission_mode=permission,
        )
    return None


def _runtime_permission_alias(value: str) -> str | None:
    normalized = value.strip().lower().replace("-", "_")
    mapping = {
        "plan": "plan",
        "readonly": "plan",
        "read_only": "plan",
        "只读": "plan",
        "计划": "plan",
        "edit": "accept_edits",
        "accept_edits": "accept_edits",
        "编辑": "accept_edits",
        "允许编辑": "accept_edits",
        "auto": "auto",
        "automatic": "auto",
        "full_auto": "auto",
        "自动": "auto",
        "自动执行": "auto",
    }
    return mapping.get(normalized)


def _runtime_permission_label(permission_mode: str) -> str:
    return {
        "plan": "只读计划",
        "accept_edits": "允许编辑",
        "auto": "工作区内自动执行",
    }.get(permission_mode, permission_mode)


def runtime_command_help_text(*, cli_id: str = "codex_cli") -> str:
    del cli_id
    permission_help = "/permission plan|edit|auto：切换当前 CLI 的任务权限模式。"
    return "\n".join(
        [
            "可用命令：",
            "/chat：切回陪伴模式。",
            "/agent 或 /task：切到任务模式。",
            permission_help,
            "进入任务模式后，直接用自然语言说明任务；所有任务都进入同一后台任务队列。",
            "附件按钮会把文件复制到授权文件夹 uploads/ 下，再把相对路径放进输入框。",
        ]
    )


def tool_availability(name: str) -> dict[str, object]:
    resolved = shutil.which(name)
    return {"available": bool(resolved), "path": resolved or ""}


def ensure_workspace_root(path: Path | str) -> dict[str, object]:
    root = Path(path).expanduser()
    existed = root.is_dir()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {
            "path": str(root),
            "exists": False,
            "created": False,
            "error": str(exc),
        }
    return {
        "path": str(root),
        "exists": root.is_dir(),
        "created": not existed and root.is_dir(),
        "error": "",
    }


def normalize_agent_mode(value: str) -> str:
    return "agent" if str(value).strip().lower() == "agent" else "chat"


def format_agent_companion_fallback(task_result: AgentTaskResult) -> str:
    if task_result.ok:
        return f"已经弄好了，{task_result.goal.rstrip('。')}。"
    failure = next((item for item in task_result.results if not item.ok), None)
    label = agent_failure_label(failure.error_type) if failure is not None else "执行失败"
    return f"这次没能完成，卡在{label}。{agent_failure_next_step(failure)}"


def append_agent_artifact_links(message: str, task_result: AgentTaskResult) -> str:
    if not task_result.artifacts:
        return message.strip()
    links = []
    for artifact in task_result.artifacts:
        label = artifact.path.replace("[", "\\[").replace("]", "\\]")
        target = "lumina-folder://open?path=" + quote(artifact.path, safe="")
        links.append(f"- [{label}]({target})")
    return message.strip() + "\n\n文件路径（点击打开所在文件夹）：\n" + "\n".join(links)
