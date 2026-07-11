from __future__ import annotations

from dataclasses import dataclass, replace
from uuid import uuid4

from lumina_lite.companion.action_executor import ActionExecutor, ActionResult, AgentAction
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.companion.tool_registry import ToolRegistry
from lumina_lite.memory.memory_service import MemoryService

TASK_DETAIL_LIMIT = 400


@dataclass(frozen=True)
class AgentTaskResult:
    goal: str
    results: list[ActionResult]

    @property
    def ok(self) -> bool:
        return bool(self.results) and all(result.ok for result in self.results)

    @property
    def interrupted(self) -> bool:
        return any(result.error_type == "interrupted" for result in self.results)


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


class AgentTaskService:
    def __init__(
        self,
        *,
        events: EventBus,
        memory: MemoryService,
        tools: ToolRegistry,
        executor: ActionExecutor,
    ) -> None:
        self._events = events
        self._memory = memory
        self._tools = tools
        self._executor = executor

    def run_actions(
        self,
        *,
        goal: str,
        actions: list[AgentAction],
        execution_token: int,
    ) -> AgentTaskResult:
        if self._executor.is_execution_cancelled(execution_token):
            return interrupted_task_result(goal)
        task_id = f"task_{uuid4().hex[:12]}"
        self._events.publish(
            EventType.AGENT_TASK_STARTED,
            {"task_id": task_id, "goal": goal, "step_count": len(actions), "status": "running"},
        )
        self._events.publish(
            EventType.AGENT_TASK_PLAN_CREATED,
            _agent_task_plan_payload(goal, actions, self._tools, task_id),
        )
        results: list[ActionResult] = []
        if not actions:
            results.append(
                ActionResult(
                    tool="agent_task",
                    ok=False,
                    error="Agent task requires at least one action.",
                    error_type="invalid_arguments",
                    summary="没有可执行步骤",
                )
            )
        for index, action in enumerate(actions, start=1):
            summary = _agent_action_user_summary(action)
            if self._executor.is_execution_cancelled(execution_token):
                results.append(interrupted_task_result(goal, tool=action.tool, summary=summary).results[0])
                break
            try:
                spec = self._tools.get(action.tool)
            except ValueError as exc:
                result = ActionResult(
                    tool=action.tool,
                    ok=False,
                    error=str(exc),
                    error_type="unknown_tool",
                    summary=summary,
                )
                results.append(result)
                self._events.publish(
                    EventType.AGENT_STEP_FINISHED,
                    {
                        "goal": goal,
                        "task_id": task_id,
                        "index": index,
                        "tool": result.tool,
                        "summary": summary,
                        "ok": False,
                        "exit_code": None,
                        "error_type": result.error_type,
                    },
                )
                break
            self._events.publish(
                EventType.AGENT_STEP_STARTED,
                {
                    "goal": goal,
                    "task_id": task_id,
                    "index": index,
                    "tool": spec.name,
                    "risk": spec.risk,
                    "summary": summary,
                },
            )
            result = replace(
                self._executor.execute(action, execution_token=execution_token),
                summary=summary,
            )
            results.append(result)
            self._events.publish(
                EventType.AGENT_STEP_FINISHED,
                {
                    "goal": goal,
                    "task_id": task_id,
                    "index": index,
                    "tool": result.tool,
                    "summary": summary,
                    "ok": result.ok,
                    "exit_code": result.exit_code,
                    "error_type": result.error_type,
                },
            )
            if not result.ok:
                break
        if self._executor.is_execution_cancelled(execution_token) and not any(
            result.error_type == "interrupted" for result in results
        ):
            results.append(interrupted_task_result(goal).results[0])
        task_result = AgentTaskResult(goal=goal, results=results)
        self._events.publish(
            EventType.AGENT_TASK_FINISHED,
            {
                "task_id": task_id,
                "goal": goal,
                "ok": task_result.ok,
                "status": (
                    "interrupted"
                    if task_result.interrupted
                    else "completed" if task_result.ok else "failed"
                ),
                "completed_steps": sum(1 for result in task_result.results if result.ok),
                "failed_steps": sum(1 for result in task_result.results if not result.ok),
            },
        )
        if not task_result.interrupted:
            self._memory.record_task_result(goal=goal, result=_summarize_task_result(task_result))
        return task_result


def _summarize_task_result(task_result: AgentTaskResult) -> str:
    lines = _companion_task_episode_lines(task_result)
    lines.append("")
    lines.extend(_task_debug_lines(task_result))
    return "\n".join(lines)


def _agent_task_plan_payload(
    goal: str,
    actions: list[AgentAction],
    tools: ToolRegistry,
    task_id: str = "",
) -> dict[str, object]:
    steps: list[dict[str, object]] = []
    for index, action in enumerate(actions, start=1):
        try:
            spec = tools.get(action.tool)
            risk = spec.risk
            known = True
        except ValueError:
            risk = "unknown"
            known = False
        steps.append(
            {
                "index": index,
                "tool": action.tool,
                "risk": risk,
                "known": known,
                "summary": _agent_action_user_summary(action),
                "argument_keys": sorted(str(key) for key in action.arguments),
                "arguments": _action_argument_summary(action.arguments),
            }
        )
    return {"task_id": task_id, "goal": goal, "step_count": len(actions), "steps": steps}


def _action_argument_summary(arguments: dict[str, object]) -> dict[str, object]:
    summary: dict[str, object] = {}
    for key, value in arguments.items():
        key_text = str(key)
        if key_text == "content" and isinstance(value, str):
            summary[key_text] = {"chars": len(value)}
        elif key_text == "command" and isinstance(value, list):
            summary[key_text] = _brief_task_detail(" ".join(str(part) for part in value), limit=120)
        elif key_text == "env" and isinstance(value, dict):
            summary[key_text] = sorted(str(item_key) for item_key in value)
        elif isinstance(value, str):
            summary[key_text] = _brief_task_detail(value, limit=120)
        elif isinstance(value, (int, float, bool)) or value is None:
            summary[key_text] = value
        elif isinstance(value, list):
            summary[key_text] = [_brief_task_detail(str(item), limit=60) for item in value[:8]]
        else:
            summary[key_text] = _brief_task_detail(str(value), limit=120)
    return summary


def _agent_action_user_summary(action: AgentAction) -> str:
    arguments = action.arguments
    if action.tool == "read_text":
        return f"读取 {_argument_path(arguments, 'path')}"
    if action.tool == "write_text":
        content = arguments.get("content")
        chars = len(content) if isinstance(content, str) else 0
        return f"写入 {_argument_path(arguments, 'path')}（{chars} 字）"
    if action.tool == "delete_path":
        return f"删除 {_argument_path(arguments, 'path')}"
    if action.tool == "move_path":
        return f"移动 {_argument_path(arguments, 'source')} 到 {_argument_path(arguments, 'target')}"
    if action.tool == "list_dir":
        return f"查看 {_argument_path(arguments, 'path', default='.')} 的文件列表"
    if action.tool == "run_command":
        command = arguments.get("command")
        if isinstance(command, list):
            command_text = " ".join(str(part) for part in command)
        else:
            command_text = str(command or "")
        return f"运行命令 {_brief_task_detail(command_text or '(未提供命令)', limit=120)}"
    return f"执行 {action.tool}"


def _argument_path(arguments: dict[str, object], key: str, *, default: str = "(未指定路径)") -> str:
    value = arguments.get(key)
    if value is None or value == "":
        return default
    return _brief_task_detail(str(value), limit=120)


def _companion_task_episode_lines(task_result: AgentTaskResult) -> list[str]:
    steps = _task_step_summary(task_result)
    if task_result.ok:
        return [
            "共同任务摘要:",
            f"- 完成了什么: {task_result.goal}",
            "- 结果状态: 已完成",
            f"- 关键步骤: {steps or '没有执行步骤'}",
            "- 遇到什么: 没有阻塞",
            "- 下一步: 可以基于这个结果继续推进。",
        ]
    first_failure = next((result for result in task_result.results if not result.ok), None)
    failure_text = _task_failure_text(first_failure)
    return [
        "共同任务摘要:",
        f"- 完成了什么: {task_result.goal}",
        "- 结果状态: 未完成",
        f"- 关键步骤: {steps or '没有成功步骤'}",
        f"- 遇到什么: {failure_text}",
        f"- 下一步: {agent_failure_next_step(first_failure)}",
    ]


def _task_step_summary(task_result: AgentTaskResult) -> str:
    parts: list[str] = []
    for result in task_result.results:
        status = "完成" if result.ok else "失败"
        step = result.summary or result.tool
        parts.append(f"{step} {status}")
    return "；".join(parts)


def _task_failure_text(result: ActionResult | None) -> str:
    if result is None:
        return "任务没有可执行步骤"
    if result.error_type:
        return f"{result.tool} 失败（{agent_failure_label(result.error_type)}）"
    return f"{result.tool} 失败"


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
    }.get(tool, "")


def _task_debug_lines(task_result: AgentTaskResult) -> list[str]:
    lines = [
        "Task memory summary:",
        f"- Goal: {task_result.goal}",
        f"- Status: {'ok' if task_result.ok else 'failed'}",
        "- Steps:",
    ]
    for index, result in enumerate(task_result.results, start=1):
        status = "ok" if result.ok else "failed"
        lines.append(f"  {index}. {result.tool}: {status}")
        if result.summary:
            lines.append(f"     summary: {result.summary}")
        if result.exit_code is not None:
            lines.append(f"     exit_code: {result.exit_code}")
        if result.error_type:
            lines.append(f"     failure_type: {result.error_type}")
        detail = result.output if result.ok else result.error
        if detail:
            lines.append("     detail:")
            lines.append(_indent_task_detail(_brief_task_detail(detail)))
    if not task_result.ok:
        first_failure = next((result for result in task_result.results if not result.ok), None)
        if first_failure is not None:
            lines.append(f"- Next: {agent_failure_next_step(first_failure)}")
    return lines


def _brief_task_detail(detail: str, limit: int = TASK_DETAIL_LIMIT) -> str:
    text = detail.strip()
    if len(text) <= limit:
        return text
    omitted = len(text) - limit
    return text[:limit].rstrip() + f"\n...[task detail truncated {omitted} chars]"


def _indent_task_detail(detail: str) -> str:
    return "\n".join(f"       {line}" if line else "" for line in detail.splitlines())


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
        "planner_parse_failed": "规划解析失败",
        "cli_error": "CLI 返回错误",
        "permission_required": "等待权限确认",
        "interrupted": "已中断",
    }.get(error_type, "未分类错误")
