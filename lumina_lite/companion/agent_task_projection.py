from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable

from lumina_lite.contracts.events import EventType, RuntimeEvent

logger = logging.getLogger("lumina_lite.runtime.agent_task_projection")

_PROJECTED_EVENT_TYPES = frozenset(
    {
        EventType.AGENT_TASK_STARTED,
        EventType.AGENT_TASK_PLAN_CREATED,
        EventType.AGENT_STEP_STARTED,
        EventType.AGENT_STEP_FINISHED,
        EventType.AGENT_CLI_OUTPUT_DELTA,
        EventType.AGENT_CLI_ERROR_DELTA,
        EventType.AGENT_CLI_PERMISSION_REQUIRED,
    }
)
_STREAM_EVENT_TYPES = frozenset(
    {
        EventType.AGENT_CLI_OUTPUT_DELTA,
        EventType.AGENT_CLI_ERROR_DELTA,
    }
)


class AgentTaskEventProjection:
    """Owns event buffering, coalescing, and projection-thread lifetime."""

    def __init__(self, apply_event: Callable[[RuntimeEvent], None]) -> None:
        self._apply_event = apply_event
        self._condition = threading.Condition()
        self._authoritative: deque[RuntimeEvent] = deque()
        self._telemetry: dict[tuple[str, EventType], RuntimeEvent] = {}
        self._shutdown = False
        self._worker = threading.Thread(
            target=self._run,
            daemon=True,
            name="lumina-agent-task-projection",
        )
        self._worker.start()

    @property
    def worker(self) -> threading.Thread:
        return self._worker

    def submit(self, event: RuntimeEvent) -> None:
        if event.type not in _PROJECTED_EVENT_TYPES:
            return
        task_id = str(event.payload.get("task_id") or "").strip()
        if not task_id:
            return
        with self._condition:
            if self._shutdown:
                return
            if event.type in _STREAM_EVENT_TYPES:
                key = (task_id, event.type)
                self._telemetry[key] = event
                while len(self._telemetry) > 128:
                    oldest = next(iter(self._telemetry))
                    self._telemetry.pop(oldest, None)
            else:
                self._authoritative.append(event)
            self._condition.notify()

    def request_shutdown(self) -> None:
        with self._condition:
            self._shutdown = True
            self._telemetry.clear()
            self._condition.notify_all()

    def _run(self) -> None:
        while True:
            with self._condition:
                while (
                    not self._authoritative
                    and not self._telemetry
                    and not self._shutdown
                ):
                    self._condition.wait()
                if self._authoritative:
                    event = self._authoritative.popleft()
                elif self._telemetry:
                    key = next(iter(self._telemetry))
                    event = self._telemetry.pop(key)
                elif self._shutdown:
                    return
                else:
                    continue
            try:
                self._apply_event(event)
            except Exception:
                logger.exception(
                    "AGENT TASK PROJECTION FAILED | event_type=%s",
                    event.type.value,
                )
