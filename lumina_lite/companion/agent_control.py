from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from lumina_lite.companion.agent_task_service import (
    AgentTaskResult,
    agent_failure_label,
    agent_failure_next_step,
)
from lumina_lite.config.models import AppConfig


AGENT_RESULT_RESPONSE_PROTOCOL = (
    "Agent 执行结果转述协议：本轮本地操作已经由 CompanionRuntime 执行完毕，下面提供的结果是真实边界。"
    "请以角色本人身份，用自然、有生活感的话回应用户；先直接说结果，再根据任务复杂程度说明真正有用的关键细节或下一步。"
    "简单结果可以简短，复杂结果可以充分展开，不要为了简洁遗漏用户需要知道的内容。"
    "不要照抄原始 CLI 输出，不要使用工具名、内部状态、编号式执行报告或‘我已经处理好了：’模板，"
    "不要重复同一句话，也不要虚构结果中没有发生的操作。文件链接由程序追加，不要自行编造链接。"
)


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
            "/read <path>、/write <path>: <content>、/list [path]、/delete <path>、/move <source> <target>：执行授权文件夹内任务。",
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


def agent_result_handoff_prompt(
    user_message: str,
    task_result: AgentTaskResult,
) -> str:
    lines = [
        "请根据以下真实 Agent 执行结果，生成面向用户的自然回复。",
        f"用户原始请求：{user_message.strip()}",
        f"执行目标：{task_result.goal}",
        f"执行状态：{'成功' if task_result.ok else '失败'}",
        "执行结果：",
    ]
    for item in task_result.results:
        lines.append(
            f"- {item.tool}: {'成功' if item.ok else '失败'}"
            + (f"；步骤：{item.summary}" if item.summary else "")
        )
        detail = item.output if item.ok else item.error
        if detail:
            lines.append(f"  详情：{_brief_detail(detail, limit=1200)}")
        if item.error_type:
            lines.append(f"  失败类型：{agent_failure_label(item.error_type)}")
    if task_result.artifacts:
        lines.append("本轮产生或修改的文件：")
        lines.extend(f"- {artifact.path}" for artifact in task_result.artifacts)
    if not task_result.ok:
        failure = next((item for item in task_result.results if not item.ok), None)
        lines.append(f"建议下一步：{agent_failure_next_step(failure)}")
    return "\n".join(lines)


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


def _brief_detail(detail: str, limit: int = 600) -> str:
    text = detail.strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n...(已截断)"
