from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from lumina_lite.companion.action_executor import AgentAction
from lumina_lite.companion.agent_task_service import (
    AgentTaskResult,
    agent_failure_label,
    agent_failure_next_step,
)
from lumina_lite.companion.assessment import CompanionTurnAssessment
from lumina_lite.companion.context_pack import ContextPack
from lumina_lite.config.models import AppConfig


@dataclass(frozen=True)
class AgentOperationRequest:
    goal: str
    actions: list[AgentAction]


@dataclass(frozen=True)
class AgentDirectReply:
    content: str


@dataclass(frozen=True)
class RuntimeCommand:
    reply: str
    mode: str | None = None
    permission_mode: str | None = None


def agent_mode_enabled(config: AppConfig) -> bool:
    return normalize_agent_mode(config.agent.mode) == "agent"


def runtime_command_from_message(message: str, *, engine: str) -> RuntimeCommand | None:
    text = message.strip()
    lower = text.lower()
    if lower in {"/help", "/?"}:
        return RuntimeCommand(runtime_command_help_text(engine=engine))
    if lower in {"/agent", "/mode agent", "/模式 agent", "/模式 agent模式"}:
        return RuntimeCommand("已切到 Agent 模式。明确的本地任务会进入授权文件夹内执行。", mode="agent")
    if lower in {"/chat", "/mode chat", "/模式 chat", "/模式 聊天"}:
        return RuntimeCommand("已切到普通聊天模式。后续只聊天，不会执行本地文件或命令任务。", mode="chat")
    if lower.startswith("/permission ") or lower.startswith("/权限 "):
        raw = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) == 2 else ""
        permission = _runtime_permission_alias(raw)
        if permission is None:
            return RuntimeCommand("权限模式不认识。可用：plan、edit。")
        if engine == "local_tools":
            return RuntimeCommand("本地工具的权限由授权文件夹边界固定，不能用 /permission 切换。")
        if engine == "claude_code":
            return RuntimeCommand("Claude Code 固定使用只读计划模式，不能切换为允许编辑。")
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
    }
    return mapping.get(normalized)


def _runtime_permission_label(permission_mode: str) -> str:
    return {
        "plan": "只读计划",
        "accept_edits": "允许编辑",
    }.get(permission_mode, permission_mode)


def runtime_command_help_text(*, engine: str = "codex_cli") -> str:
    permission_help = {
        "local_tools": "本地工具的权限由授权文件夹边界固定。",
        "claude_code": "Claude Code 固定使用只读计划模式。",
    }.get(engine, "/permission plan|edit：切换任务权限模式。")
    return "\n".join(
        [
            "可用命令：",
            "/chat：切回普通聊天。",
            "/agent：切到 Agent 模式。",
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


def agent_planner_prompt(*, tools: list[str], workspace_root: str, engine: str) -> str:
    return f"""你是 Lumina Lite 的 Agent 模式路由器。你的任务不是闲聊，而是判断用户这句话应该直接回复，还是交给本地 Agent 工具执行。

只输出 JSON，不要输出 Markdown，不要解释。

当前 Agent 执行引擎：{engine}
可用工具：{", ".join(tools)}
授权文件夹：{workspace_root}

规则：
1. 默认选择直接回复。只有用户明确要求查看、创建、修改、删除、移动、整理文件，或运行本地命令时，才选择 agent。
2. 所有路径必须是相对授权文件夹的相对路径。不要输出绝对路径，不要输出包含 .. 的路径。
3. 如果用户只是提问、闲聊、解释概念、写普通文本建议，选择 reply。
4. 如果用户要改文件但没有给清楚路径或内容，选择 reply，并简短追问缺失信息。
5. 如果当前引擎是 local_tools，选择 agent 时 actions 只能使用可用工具。
6. 如果当前引擎是第三方 CLI，仍输出 agent 目标；actions 可以为空，由 CLI 自行规划执行。

JSON 结构只能是二选一：
{{"mode":"reply","reply":"直接给用户的中文回复"}}
{{"mode":"agent","goal":"简短目标","actions":[{{"tool":"write_text","arguments":{{"path":"notes/todo.txt","content":"内容"}}}}]}}

工具参数：
- list_dir: {{"path":"."}}
- read_text: {{"path":"相对路径"}}
- write_text: {{"path":"相对路径","content":"完整文件内容"}}
- delete_path: {{"path":"相对路径"}}
- move_path: {{"source":"旧相对路径","target":"新相对路径"}}
- run_command: {{"command":["命令","参数"],"cwd":"."}}
"""


def agent_cli_context_prompt(pack: ContextPack, *, system_prompt: str) -> str:
    sections = [
        ("System prompt", system_prompt),
        ("Memory", pack.memory_context),
        ("Recent turns", pack.recent_turns),
        ("Profile", pack.profile_context),
        ("Relationship", pack.relationship_context),
        ("Preferences", pack.preferences_context),
        ("Instructions", pack.instructions_context),
        ("Recent episodes", pack.episodes_context),
        ("Capability boundary", pack.capability_boundary),
    ]
    lines: list[str] = []
    for title, value in sections:
        text = str(value or "").strip()
        if text:
            lines.extend([f"## {title}", text[:4000], ""])
    return "\n".join(lines).strip()


def parse_agent_planner_decision(
    raw: str,
    *,
    engine: str = "local_tools",
) -> AgentOperationRequest | AgentDirectReply | None:
    data = _parse_json_object(raw)
    if not isinstance(data, dict):
        return None
    mode = str(data.get("mode") or "").strip().lower()
    if mode == "reply":
        reply = str(data.get("reply") or "").strip()
        return AgentDirectReply(reply) if reply else None
    if mode != "agent":
        return None

    raw_actions = data.get("actions")
    if raw_actions is None and engine != "local_tools":
        raw_actions = []
    if not isinstance(raw_actions, list):
        return None
    actions: list[AgentAction] = []
    for item in raw_actions:
        if not isinstance(item, dict):
            return None
        tool = str(item.get("tool") or "").strip()
        arguments = item.get("arguments") or {}
        if not tool or not isinstance(arguments, dict):
            return None
        actions.append(AgentAction(tool, arguments))
    goal = str(data.get("goal") or "Agent task").strip() or "Agent task"
    return AgentOperationRequest(goal=goal, actions=actions)


def _parse_json_object(raw: str) -> object | None:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None


def agent_operation_from_message(message: str) -> AgentOperationRequest | None:
    text = message.strip()
    lower = text.lower()
    if lower.startswith("/write "):
        path, content = _split_path_content(text[len("/write ") :].strip())
        return AgentOperationRequest(
            goal=f"写入 {path}",
            actions=[AgentAction("write_text", {"path": path, "content": content})] if path else [],
        )
    if text.startswith("写入 "):
        path, content = _split_path_content(text[len("写入 ") :].strip())
        return AgentOperationRequest(
            goal=f"写入 {path}",
            actions=[AgentAction("write_text", {"path": path, "content": content})] if path else [],
        )
    if lower.startswith("/read "):
        path = text[len("/read ") :].strip()
        return AgentOperationRequest(
            goal=f"读取 {path}",
            actions=[AgentAction("read_text", {"path": path})] if path else [],
        )
    if text.startswith("读取 "):
        path = text[len("读取 ") :].strip()
        return AgentOperationRequest(
            goal=f"读取 {path}",
            actions=[AgentAction("read_text", {"path": path})] if path else [],
        )
    if lower == "/list" or lower.startswith("/list "):
        path = text[len("/list") :].strip() or "."
        return AgentOperationRequest(
            goal=f"列出 {path}",
            actions=[AgentAction("list_dir", {"path": path})],
        )
    if text == "列出" or text.startswith("列出 "):
        path = text[len("列出") :].strip() or "."
        return AgentOperationRequest(
            goal=f"列出 {path}",
            actions=[AgentAction("list_dir", {"path": path})],
        )
    if lower.startswith("/delete "):
        path = text[len("/delete ") :].strip()
        return AgentOperationRequest(
            goal=f"删除 {path}",
            actions=[AgentAction("delete_path", {"path": path})] if path else [],
        )
    if text.startswith("删除 "):
        path = text[len("删除 ") :].strip()
        return AgentOperationRequest(
            goal=f"删除 {path}",
            actions=[AgentAction("delete_path", {"path": path})] if path else [],
        )
    if lower.startswith("/move "):
        source, target = _split_two_paths(text[len("/move ") :].strip())
        return AgentOperationRequest(
            goal=f"移动 {source} 到 {target}",
            actions=[AgentAction("move_path", {"source": source, "target": target})]
            if source and target
            else [],
        )
    if text.startswith("移动 "):
        source, target = _split_two_paths(text[len("移动 ") :].strip())
        return AgentOperationRequest(
            goal=f"移动 {source} 到 {target}",
            actions=[AgentAction("move_path", {"source": source, "target": target})]
            if source and target
            else [],
        )
    return None


def _split_path_content(value: str) -> tuple[str, str]:
    for separator in ("：", ":"):
        if separator in value:
            path, content = value.split(separator, 1)
            return path.strip(), content.lstrip()
    path, _, content = value.partition(" ")
    return path.strip(), content


def _split_two_paths(value: str) -> tuple[str, str]:
    if " 到 " in value:
        source, target = value.split(" 到 ", 1)
        return source.strip(), target.strip()
    if " -> " in value:
        source, target = value.split(" -> ", 1)
        return source.strip(), target.strip()
    parts = value.split()
    if len(parts) >= 2:
        return parts[0].strip(), parts[1].strip()
    return value.strip(), ""


def format_agent_task_reply(result: AgentTaskResult) -> str:
    if result.ok:
        lines = [f"我已经处理好了：{result.goal}。"]
    else:
        lines = [f"我没能完成：{result.goal}。我把失败位置留在下面，方便你判断下一步。"]
    for index, item in enumerate(result.results, start=1):
        status = "完成" if item.ok else f"失败（{agent_failure_label(item.error_type)}）"
        lines.append(f"{index}. {item.tool}: {status}")
        detail = item.output if item.ok else item.error
        if detail:
            lines.append(_brief_detail(detail))
    first_failure = next((item for item in result.results if not item.ok), None)
    if first_failure is not None:
        lines.append(f"下一步：{agent_failure_next_step(first_failure)}")
    return "\n".join(lines)


def agent_decision_debug_payload(
    decision: AgentOperationRequest | AgentDirectReply | None,
    *,
    source: str,
    raw_decision: str,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "source": source,
        "raw_preview": _debug_preview(raw_decision) if raw_decision.strip() else "",
        "parse_ok": decision is not None,
    }
    if isinstance(decision, AgentOperationRequest):
        payload.update(
            {
                "mode": "agent",
                "goal": decision.goal,
                "action_count": len(decision.actions),
                "tools": [action.tool for action in decision.actions],
            }
        )
        return payload
    if isinstance(decision, AgentDirectReply):
        payload.update(
            {
                "mode": "reply",
                "reply_preview": _debug_preview(decision.content),
                "action_count": 0,
                "tools": [],
            }
        )
        return payload
    payload.update(
        {
            "mode": "fallback_chat",
            "failure_type": "planner_parse_failed",
            "action_count": 0,
            "tools": [],
        }
    )
    return payload


def agent_chat_boundary_payload(assessment: CompanionTurnAssessment) -> dict[str, object]:
    return {
        "source": "agent_boundary",
        "mode": "chat",
        "parse_ok": True,
        "action_count": 0,
        "tools": [],
        "intent": assessment.intent,
        "reason": "ordinary_chat_skipped_agent_planner",
    }


def _debug_preview(value: str, limit: int = 160) -> str:
    text = re.sub(r"\s+", " ", value.strip())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _brief_detail(detail: str, limit: int = 600) -> str:
    text = detail.strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n...(已截断)"
