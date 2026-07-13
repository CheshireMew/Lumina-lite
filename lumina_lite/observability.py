from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, replace
from typing import Iterator
from uuid import uuid4


@dataclass(frozen=True)
class ObservabilityContext:
    trace_id: str = ""
    parent_trace_id: str = ""
    session_id: str = ""
    turn_id: str = ""
    task_id: str = ""
    operation: str = ""

    def as_log_fields(self) -> dict[str, str]:
        return {
            "trace_id": self.trace_id or "-",
            "trace_parent_id": self.parent_trace_id or "-",
            "trace_session_id": self.session_id or "-",
            "trace_turn_id": self.turn_id or "-",
            "trace_task_id": self.task_id or "-",
            "trace_operation": self.operation or "-",
        }


_CURRENT_CONTEXT: ContextVar[ObservabilityContext | None] = ContextVar(
    "lumina_observability_context",
    default=None,
)


def current_observability_context() -> ObservabilityContext:
    return _CURRENT_CONTEXT.get() or ObservabilityContext()


def new_trace_id(prefix: str = "trace") -> str:
    return f"{prefix}_{uuid4().hex[:16]}"


def new_turn_id() -> str:
    return f"turn_{uuid4().hex[:20]}"


@contextmanager
def observability_scope(
    *,
    trace_id: str | None = None,
    parent_trace_id: str | None = None,
    session_id: str | None = None,
    turn_id: str | None = None,
    task_id: str | None = None,
    operation: str | None = None,
) -> Iterator[ObservabilityContext]:
    current = current_observability_context()
    next_context = replace(
        current,
        trace_id=current.trace_id if trace_id is None else trace_id,
        parent_trace_id=current.parent_trace_id if parent_trace_id is None else parent_trace_id,
        session_id=current.session_id if session_id is None else session_id,
        turn_id=current.turn_id if turn_id is None else turn_id,
        task_id=current.task_id if task_id is None else task_id,
        operation=current.operation if operation is None else operation,
    )
    token: Token[ObservabilityContext | None] = _CURRENT_CONTEXT.set(next_context)
    try:
        yield next_context
    finally:
        _CURRENT_CONTEXT.reset(token)
