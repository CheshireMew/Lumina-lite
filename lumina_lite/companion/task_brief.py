from __future__ import annotations

from dataclasses import dataclass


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
        lines = [f"Goal: {self.goal}", "Instructions:", self.instructions]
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
