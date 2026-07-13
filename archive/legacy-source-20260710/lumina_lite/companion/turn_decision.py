from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

TASK_MODE_DECISION_PROTOCOL = """
根据当前消息、最近对话和实时任务状态，输出一个任务路由 JSON：
{
  "route": "chat|clarify|task|task_control",
  "clarification_need": "仅 clarify 使用：执行前还缺少的关键信息",
  "task": null 或 {
    "goal": "清晰、可验证的任务目标",
    "instructions": "交给执行 CLI 的完整任务说明",
    "relevant_context": [{"source": "上下文来源", "content": "对任务真正有帮助的内容"}],
    "constraints": ["必须遵守的限制"],
    "expected_outputs": ["预期产生的文件或结果"]
  },
  "task_control": null 或 {
    "action": "status|cancel|follow_up|respond_permission",
    "task_id": "要控制的任务 ID；只有一个活动任务时也应填写",
    "permission_answer": "仅 respond_permission 使用，必须从实时 permission_options 中原样选择",
    "follow_up_task": "仅 follow_up 使用，结构与 task 相同"
  }
}

路由规则：
- chat：用户在聊天、询问、讨论、设想、征求建议或解释概念，即使话题里出现“文件、运行、创建、删除”等词，也不执行。
- clarify：用户确实想让系统执行，但缺少会实质改变结果的关键信息；填写 clarification_need，不生成 task。
- task：用户明确要求现在执行本地文件、命令或工作区操作。
- task_control：用户在询问现有后台任务的进度、要求取消、追加后续工作，或回答当前授权问题；不把这些话误判成新的独立任务。

task 规则：
- instructions 完整保留当前消息中的对象、格式、路径、成功标准和必要细节。
- relevant_context 只承载最近对话中与该任务直接相关的内容并标明来源。

task_control 规则：
- status 不生成 task 或 follow_up_task。
- cancel 必须指向存在的活动任务。
- follow_up 提供完整 follow_up_task，作为当前任务结束后执行的独立任务。
- respond_permission 只有在实时状态包含 permission_question_id 和 permission_options 时才能使用；permission_answer 必须与其中一个可选值完全相同。
""".strip()


@dataclass(frozen=True)
class TaskContextItem:
    source: str
    content: str

    def to_dict(self) -> dict[str, str]:
        return {"source": self.source, "content": self.content}


@dataclass(frozen=True)
class TaskBrief:
    goal: str
    instructions: str
    relevant_context: tuple[TaskContextItem, ...] = ()
    constraints: tuple[str, ...] = ()
    expected_outputs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "goal": self.goal,
            "instructions": self.instructions,
            "relevant_context": [item.to_dict() for item in self.relevant_context],
            "constraints": list(self.constraints),
            "expected_outputs": list(self.expected_outputs),
        }

    def to_cli_text(self) -> str:
        lines = [
            f"Goal: {self.goal}",
            "Instructions:",
            self.instructions,
        ]
        if self.relevant_context:
            lines.append("Relevant context:")
            lines.extend(
                f"- [{item.source}] {item.content}" for item in self.relevant_context
            )
        if self.constraints:
            lines.append("Constraints:")
            lines.extend(f"- {value}" for value in self.constraints)
        if self.expected_outputs:
            lines.append("Expected outputs:")
            lines.extend(f"- {value}" for value in self.expected_outputs)
        return "\n".join(lines)


@dataclass(frozen=True)
class TaskControl:
    action: str
    task_id: str = ""
    permission_answer: str = ""
    follow_up_task: TaskBrief | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action,
            "task_id": self.task_id,
            "permission_answer": self.permission_answer,
            "follow_up_task": (
                self.follow_up_task.to_dict() if self.follow_up_task is not None else None
            ),
        }


@dataclass(frozen=True)
class TurnDecision:
    route: str
    clarification_need: str = ""
    task: TaskBrief | None = None
    task_control: TaskControl | None = None
    raw_response: str = ""
    parse_error: str = ""

    @property
    def should_execute(self) -> bool:
        return self.route == "task" and self.task is not None


def parse_turn_decision(raw_response: str) -> TurnDecision:
    raw = str(raw_response or "").strip()
    payload = _json_object(raw)
    route = str(payload.get("route") or "").strip().lower()
    if route not in {"chat", "clarify", "task", "task_control"}:
        raise ValueError("TurnDecision route must be chat, clarify, task, or task_control.")
    if route != "task":
        task_control = (
            _parse_task_control(payload.get("task_control"))
            if route == "task_control"
            else None
        )
        clarification_need = (
            _bounded_text(payload.get("clarification_need"), limit=1000)
            if route == "clarify"
            else ""
        )
        if route == "clarify" and not clarification_need:
            raise ValueError("Clarify route requires clarification_need.")
        return TurnDecision(
            route=route,
            clarification_need=clarification_need,
            task_control=task_control,
            raw_response=raw,
        )
    task = _parse_task_brief(payload.get("task"))
    return TurnDecision(
        route=route,
        task=task,
        raw_response=raw,
    )


def fallback_chat_decision(raw_response: str, *, reason: str) -> TurnDecision:
    raw = str(raw_response or "").strip()
    return TurnDecision(
        route="clarify",
        clarification_need="需要确认用户是想继续讨论，还是要求现在执行本地任务。",
        raw_response=raw,
        parse_error=reason,
    )


def turn_decision_debug_payload(decision: TurnDecision) -> dict[str, object]:
    task = decision.task
    return {
        "source": "chat_model",
        "mode": decision.route,
        "parse_ok": not decision.parse_error,
        "failure_type": "turn_decision_parse_failed" if decision.parse_error else "",
        "raw_preview": " ".join(decision.raw_response.split())[:160],
        "goal": task.goal if task is not None else "",
        "action_count": 1 if task is not None else 0,
        "tools": [],
        "relevant_context_count": len(task.relevant_context) if task is not None else 0,
        "task_control": (
            decision.task_control.to_dict() if decision.task_control is not None else None
        ),
    }


def _json_object(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("TurnDecision response did not contain a JSON object.")
    value = json.loads(text[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("TurnDecision response must be a JSON object.")
    return value


def _parse_task_brief(value: object) -> TaskBrief:
    if not isinstance(value, dict):
        raise ValueError("Task route requires a task object.")
    goal = _bounded_text(value.get("goal"), limit=500)
    instructions = _bounded_text(value.get("instructions"), limit=6000)
    if not goal or not instructions:
        raise ValueError("Task goal and instructions are required.")
    relevant_context: list[TaskContextItem] = []
    raw_context = value.get("relevant_context")
    if isinstance(raw_context, list):
        for index, item in enumerate(raw_context[:12], start=1):
            if isinstance(item, dict):
                source = _bounded_text(item.get("source"), limit=120) or f"context_{index}"
                content = _bounded_text(item.get("content"), limit=1200)
            else:
                source = f"context_{index}"
                content = _bounded_text(item, limit=1200)
            if content:
                relevant_context.append(TaskContextItem(source=source, content=content))
    return TaskBrief(
        goal=goal,
        instructions=instructions,
        relevant_context=tuple(relevant_context),
        constraints=_text_tuple(value.get("constraints"), limit=16, item_limit=500),
        expected_outputs=_text_tuple(value.get("expected_outputs"), limit=16, item_limit=500),
    )


def _parse_task_control(value: object) -> TaskControl:
    if not isinstance(value, dict):
        raise ValueError("task_control route requires a task_control object.")
    action = _bounded_text(value.get("action"), limit=40).lower()
    if action not in {"status", "cancel", "follow_up", "respond_permission"}:
        raise ValueError("Unsupported task_control action.")
    task_id = _bounded_text(value.get("task_id"), limit=120)
    permission_answer = _bounded_text(value.get("permission_answer"), limit=200)
    follow_up_task = None
    if action == "follow_up":
        follow_up_task = _parse_task_brief(value.get("follow_up_task"))
    if action == "respond_permission" and not permission_answer:
        raise ValueError("respond_permission requires permission_answer.")
    return TaskControl(
        action=action,
        task_id=task_id,
        permission_answer=permission_answer,
        follow_up_task=follow_up_task,
    )


def _text_tuple(value: object, *, limit: int, item_limit: int) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(
        text
        for item in value[:limit]
        if (text := _bounded_text(item, limit=item_limit))
    )


def _bounded_text(value: object, *, limit: int) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip()
