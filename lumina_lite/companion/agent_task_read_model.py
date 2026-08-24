from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from threading import Condition


def format_task_prompt_context(
    snapshots: Sequence[dict[str, object]],
    *,
    heading: str,
    empty_text: str,
    resume: dict[str, object] | None = None,
) -> str:
    if not snapshots:
        if resume is None:
            return empty_text
        return "\n".join(
            (
                "当前没有正在执行的任务。最近有一个中断任务：",
                f"- task_id: {resume['task_id']}",
                f"  goal: {resume['goal']}",
                f"  status: {resume['status']}",
                f"  phase_code: {resume['phase_code']}",
            )
        )

    lines = [heading]
    for item in snapshots:
        lines.extend(
            (
                f"- task_id: {item['task_id']}",
                f"  goal: {item['goal']}",
                f"  status: {item['status']}",
                f"  phase_code: {item['phase_code']}",
                f"  detail: {item['detail']}",
                f"  elapsed_seconds: {item['elapsed_seconds']}",
            )
        )
        question_id = str(item.get("permission_question_id") or "")
        if not question_id:
            continue
        lines.append(f"  permission_question_id: {question_id}")
        raw_options = item.get("permission_options")
        options = raw_options if isinstance(raw_options, list) else []
        lines.append(
            "  permission_options: "
            + ", ".join(str(value) for value in options)
        )
    return "\n".join(lines)


def format_session_resume_hint(
    active: Sequence[dict[str, object]],
    *,
    interrupted: dict[str, object] | None = None,
) -> str:
    if active:
        item = active[0]
        return f"{item['goal']}（{item['status']}：{item['phase_code']}）"
    if interrupted is None:
        return ""
    return f"{interrupted['goal']}（任务已中断，可选择重试）"


def wait_until_idle(
    condition: Condition,
    is_busy: Callable[[], bool],
    timeout: float | None,
) -> bool:
    deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
    with condition:
        while is_busy():
            if deadline is None:
                condition.wait()
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            condition.wait(remaining)
        return True
