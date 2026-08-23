from __future__ import annotations

from dataclasses import dataclass

MAX_TASK_GOAL_CHARS = 4_000
MAX_TASK_INSTRUCTIONS_CHARS = 32_000
MAX_TASK_CONTEXT_ITEMS = 32
MAX_TASK_CONTEXT_SOURCE_CHARS = 256
MAX_TASK_CONTEXT_CONTENT_CHARS = 8_000
MAX_TASK_LIST_ITEMS = 64
MAX_TASK_LIST_ITEM_CHARS = 2_048
MAX_TASK_BRIEF_TOTAL_CHARS = 128_000
TASK_BRIEF_FIELDS = frozenset(
    {
        "goal",
        "instructions",
        "relevant_context",
        "constraints",
        "expected_outputs",
        "missing_inputs",
    }
)
TASK_CONTEXT_FIELDS = frozenset({"source", "content"})


class TaskBriefValidationError(ValueError):
    """Raised when a task brief crosses the single execution schema boundary."""


def validate_task_brief_payload(
    value: object,
    *,
    allow_empty: bool = True,
) -> dict[str, object]:
    if not isinstance(value, dict):
        raise TaskBriefValidationError("task_brief_must_be_object")
    if not value and allow_empty:
        return {}
    unknown = sorted(str(key) for key in value if key not in TASK_BRIEF_FIELDS)
    if unknown:
        raise TaskBriefValidationError(
            "task_brief_has_unknown_fields:" + ",".join(unknown)
        )

    goal = _bounded_text_field(
        value,
        "goal",
        limit=MAX_TASK_GOAL_CHARS,
    )
    instructions = _bounded_text_field(
        value,
        "instructions",
        limit=MAX_TASK_INSTRUCTIONS_CHARS,
    )
    raw_context = value.get("relevant_context", [])
    if not isinstance(raw_context, list):
        raise TaskBriefValidationError(
            "task_brief.relevant_context_must_be_object_list"
        )
    if len(raw_context) > MAX_TASK_CONTEXT_ITEMS:
        raise TaskBriefValidationError(
            f"task_brief.relevant_context_exceeds_{MAX_TASK_CONTEXT_ITEMS}_items"
        )
    context: list[dict[str, str]] = []
    total_chars = len(goal) + len(instructions)
    for index, raw_item in enumerate(raw_context):
        if not isinstance(raw_item, dict):
            raise TaskBriefValidationError(
                "task_brief.relevant_context_must_be_object_list"
            )
        item_unknown = sorted(
            str(key) for key in raw_item if key not in TASK_CONTEXT_FIELDS
        )
        if item_unknown:
            raise TaskBriefValidationError(
                "task_brief.relevant_context_has_unknown_fields:"
                + ",".join(item_unknown)
            )
        source = _bounded_text_field(
            raw_item,
            "source",
            limit=MAX_TASK_CONTEXT_SOURCE_CHARS,
            prefix=f"task_brief.relevant_context[{index}].",
        )
        content = _bounded_text_field(
            raw_item,
            "content",
            limit=MAX_TASK_CONTEXT_CONTENT_CHARS,
            prefix=f"task_brief.relevant_context[{index}].",
        )
        if not content:
            raise TaskBriefValidationError(
                f"task_brief.relevant_context[{index}].content_required"
            )
        context.append({"source": source, "content": content})
        total_chars += len(source) + len(content)

    normalized_lists: dict[str, list[str]] = {}
    for name in ("constraints", "expected_outputs", "missing_inputs"):
        items = _bounded_string_list(value, name)
        normalized_lists[name] = items
        total_chars += sum(len(item) for item in items)
    if total_chars > MAX_TASK_BRIEF_TOTAL_CHARS:
        raise TaskBriefValidationError(
            f"task_brief_exceeds_{MAX_TASK_BRIEF_TOTAL_CHARS}_characters"
        )
    return {
        "goal": goal,
        "instructions": instructions,
        "relevant_context": context,
        "constraints": normalized_lists["constraints"],
        "expected_outputs": normalized_lists["expected_outputs"],
        "missing_inputs": normalized_lists["missing_inputs"],
    }


def _bounded_text_field(
    value: dict[object, object],
    name: str,
    *,
    limit: int,
    prefix: str = "task_brief.",
) -> str:
    raw = value.get(name, "")
    if not isinstance(raw, str):
        raise TaskBriefValidationError(f"{prefix}{name}_must_be_string")
    text = raw.strip()
    if len(text) > limit:
        raise TaskBriefValidationError(f"{prefix}{name}_exceeds_{limit}_characters")
    return text


def _bounded_string_list(
    value: dict[object, object],
    name: str,
) -> list[str]:
    raw = value.get(name, [])
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise TaskBriefValidationError(f"task_brief.{name}_must_be_string_list")
    if len(raw) > MAX_TASK_LIST_ITEMS:
        raise TaskBriefValidationError(
            f"task_brief.{name}_exceeds_{MAX_TASK_LIST_ITEMS}_items"
        )
    normalized: list[str] = []
    for index, item in enumerate(raw):
        text = item.strip()
        if not text:
            raise TaskBriefValidationError(
                f"task_brief.{name}[{index}]_must_not_be_empty"
            )
        if len(text) > MAX_TASK_LIST_ITEM_CHARS:
            raise TaskBriefValidationError(
                f"task_brief.{name}[{index}]_exceeds_"
                f"{MAX_TASK_LIST_ITEM_CHARS}_characters"
            )
        normalized.append(text)
    return normalized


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
    missing_inputs: tuple[str, ...] = ()

    @property
    def is_ready(self) -> bool:
        return bool(self.goal.strip() and self.instructions.strip()) and not self.missing_inputs

    def to_dict(self) -> dict[str, object]:
        return validate_task_brief_payload(
            {
                "goal": self.goal,
                "instructions": self.instructions,
                "relevant_context": [
                    item.to_dict() for item in self.relevant_context
                ],
                "constraints": list(self.constraints),
                "expected_outputs": list(self.expected_outputs),
                "missing_inputs": list(self.missing_inputs),
            },
            allow_empty=False,
        )

    @classmethod
    def from_dict(cls, value: object) -> TaskBrief:
        raw = validate_task_brief_payload(value)
        if not raw:
            return cls(goal="", instructions="")
        raw_context = raw["relevant_context"]
        raw_constraints = raw["constraints"]
        raw_expected_outputs = raw["expected_outputs"]
        raw_missing_inputs = raw["missing_inputs"]
        assert isinstance(raw_context, list)
        assert isinstance(raw_constraints, list)
        assert isinstance(raw_expected_outputs, list)
        assert isinstance(raw_missing_inputs, list)
        context = tuple(
            TaskContextItem(
                source=str(item["source"]),
                content=str(item["content"]),
            )
            for item in raw_context
            if isinstance(item, dict)
        )
        return cls(
            goal=str(raw["goal"]),
            instructions=str(raw["instructions"]),
            relevant_context=context,
            constraints=tuple(str(item) for item in raw_constraints),
            expected_outputs=tuple(
                str(item) for item in raw_expected_outputs
            ),
            missing_inputs=tuple(str(item) for item in raw_missing_inputs),
        )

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
        if self.missing_inputs:
            lines.append("Missing inputs:")
            lines.extend(f"- {value}" for value in self.missing_inputs)
        return "\n".join(lines)


@dataclass(frozen=True)
class TaskControl:
    action: str
    task_id: str = ""
    permission_answer: str = ""
    revision_instruction: str = ""
    follow_up_task: TaskBrief | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action,
            "task_id": self.task_id,
            "permission_answer": self.permission_answer,
            "revision_instruction": self.revision_instruction,
            "follow_up_task": (
                self.follow_up_task.to_dict() if self.follow_up_task is not None else None
            ),
        }
