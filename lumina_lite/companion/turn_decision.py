from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any


TASK_MODE_DECISION_PROTOCOL = """
任务模式决策协议：你必须结合当前角色人设、关系状态、用户偏好、长期记忆和最近对话，判断这轮应该聊天、追问，还是执行本地任务。

这是内部结构化决策阶段。前文关于最终回复形式、只输出角色台词或不暴露判断过程的要求，
只约束 assistant_reply 字段里的内容；本轮整体输出必须严格使用下面的 JSON 格式。

只输出一个 JSON 对象，禁止 Markdown 代码块和额外文字：
{
  "route": "chat|clarify|task|task_control",
  "assistant_reply": "展示给用户的自然回复",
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
- clarify：用户确实想让你执行，但缺少会实质改变结果的关键信息；自然追问，不生成 task。
- task：用户明确要求现在执行本地文件、命令或工作区操作。
- task_control：用户在询问现有后台任务的进度、要求取消、追加后续工作，或回答当前授权问题；不把这些话误判成新的独立任务。

assistant_reply 规则：
- 填写前先判断一个真实的当前角色在这个情境下最自然会说什么；必须符合当前人设、双方关系和对话场景，不要工单口吻、固定模板或机械复述。
- chat 时直接完整回答用户，回复可长可短，长度由当前对话真正需要的内容决定；clarify 时自然地只问最关键的问题。
- task 时用一两句自然地告诉用户你会接手；如果已有任务，独立的新任务会进入队列，不能谎称已经同时开始。绝不能声称已经完成，也不要暴露 JSON、路由、CLI、内部工具或任务协议。
- task_control 时必须严格依据 Runtime 提供的实时任务状态自然回答；status 不得猜测进度，cancel 表达正在停止，follow_up 明确说明会排在当前任务后继续，respond_permission 说明已经按用户选择回应授权。
- 不要固定使用“我帮你……正在做”；根据语境自然变化措辞。

task 规则：
- instructions 必须足以让执行 CLI 独立完成任务，保留用户的具体要求、对象、格式、路径、成功标准和必要细节。
- relevant_context 只选择对本任务有帮助的上下文；必须标明来源，不要把无关聊天或整份长期记忆塞进去。
- 不得虚构上下文中不存在的要求、路径、文件或完成状态。

task_control 规则：
- status 不生成 task 或 follow_up_task。
- cancel 必须指向存在的活动任务。
- follow_up 必须提供完整 follow_up_task，作为当前任务结束后执行的独立任务，不得假装已向运行中的 CLI 临时注入指令。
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
    assistant_reply: str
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
    assistant_reply = _bounded_text(payload.get("assistant_reply"), limit=8000)
    if not assistant_reply:
        raise ValueError("TurnDecision assistant_reply is required.")
    if route != "task":
        task_control = (
            _parse_task_control(payload.get("task_control"))
            if route == "task_control"
            else None
        )
        return TurnDecision(
            route=route,
            assistant_reply=assistant_reply,
            task_control=task_control,
            raw_response=raw,
        )
    task = _parse_task_brief(payload.get("task"))
    return TurnDecision(
        route=route,
        assistant_reply=assistant_reply,
        task=task,
        raw_response=raw,
    )


def fallback_chat_decision(raw_response: str, *, reason: str) -> TurnDecision:
    raw = str(raw_response or "").strip()
    reply = raw
    if raw.startswith("{") or raw.startswith("```"):
        reply = "我刚才没把你的意思判断稳妥。你可以换种说法告诉我，是想聊聊，还是要我现在动手处理？"
    if not reply:
        reply = "我刚才没听清你的意思。你愿意再说一遍吗？"
    return TurnDecision(
        route="clarify",
        assistant_reply=reply[:8000],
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
