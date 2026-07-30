from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote

from lumina_lite.companion.agent_results import (
    AgentTaskResult,
    agent_failure_label,
    agent_failure_next_step,
)
from lumina_lite.companion.turn_support import TaskResultDisplaySummary
from lumina_lite.config.models import AppConfig
from lumina_lite.subprocess_environment import find_external_executable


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
    resolved = find_external_executable(name)
    return {"available": bool(resolved), "path": resolved or ""}


def normalize_agent_mode(value: str) -> str:
    return "agent" if str(value).strip().lower() == "agent" else "chat"


def format_agent_companion_fallback(task_result: AgentTaskResult) -> str:
    if task_result.ok:
        return "已经处理好了。"
    failure = next((item for item in task_result.results if not item.ok), None)
    label = agent_failure_label(failure.error_type) if failure is not None else "执行失败"
    if failure is not None and failure.error.strip():
        detail = " ".join(failure.error.split())
        if failure.error_type == "workspace_boundary" and ":" in detail:
            detail = f"目标路径不在授权文件夹内：{detail.split(':', 1)[1].strip()}"
        if len(detail) > 600:
            detail = detail[:600].rstrip() + "…"
        return f"这次没有完成。原因：{label}。详情：{detail}"
    return f"这次没有完成，原因是{label}。{agent_failure_next_step(failure)}"


def append_agent_artifact_links(
    message: str,
    summary: TaskResultDisplaySummary,
) -> str:
    sections = [message.strip()]
    links: list[str] = []
    for artifact in summary.artifacts:
        path = str(artifact.get("path") or "")
        relative_path = str(artifact.get("relative_path") or "")
        label_source = path or relative_path
        if not label_source:
            continue
        label = label_source.replace("[", "\\[").replace("]", "\\]")
        if path and not path.endswith("…"):
            target = "lumina-folder://open?path=" + quote(path, safe="")
            links.append(f"- [{label}]({target})")
        else:
            links.append(f"- {label}")
    if links:
        sections.append(
            "文件路径（点击打开所在文件夹）：\n" + "\n".join(links)
        )
    omitted_labels = {
        "results": "项执行结果",
        "artifacts": "个文件变更",
        "verification_checks": "项验证检查",
        "request_items": "项任务请求明细",
    }
    omitted = [
        f"{count}{omitted_labels[key]}"
        for key, count in summary.omitted_count.items()
        if count > 0 and key in omitted_labels
    ]
    if omitted:
        sections.append(
            "为避免聊天过长，本摘要未展开"
            + "、".join(omitted)
            + "；完整记录仍保留在任务历史中。"
        )
    return "\n\n".join(section for section in sections if section)
