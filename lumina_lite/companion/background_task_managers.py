from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from lumina_lite.companion.agent_backend_lumina import LuminaCliBackend
from lumina_lite.companion.agent_runtime import AgentRuntimeService
from lumina_lite.companion.agent_task_contract import (
    AgentTaskAdoptionContext,
    AgentTaskManagerPort,
)
from lumina_lite.companion.agent_task_manager import AgentTaskManager
from lumina_lite.companion.agent_task_store import AgentTaskStore
from lumina_lite.companion.lumina_cli_task_manager import LuminaCliTaskManager
from lumina_lite.contracts.events import EventBus

ProjectedTaskAdopter = Callable[
    [AgentTaskAdoptionContext, AgentTaskManagerPort, list[dict[str, Any]]],
    None,
]


class BackgroundTaskManagerLifecycle:
    """Selects, activates, and atomically swaps the authoritative task manager."""

    def __init__(
        self,
        *,
        events: EventBus,
        store: AgentTaskStore,
        agent_runtime: AgentRuntimeService,
        cancel_active_execution: Callable[[], bool],
        adopt_projected_tasks: ProjectedTaskAdopter,
    ) -> None:
        self._events = events
        self._store = store
        self._cancel_active_execution = cancel_active_execution
        self._adopt_projected_tasks = adopt_projected_tasks
        self._lock = threading.RLock()
        self._current = self.prepare(agent_runtime)
        self.activate(self._current)

    @property
    def current(self) -> AgentTaskManagerPort:
        with self._lock:
            return self._current

    def prepare(self, agent_runtime: AgentRuntimeService) -> AgentTaskManagerPort:
        if agent_runtime.owns_task_truth:
            backend = agent_runtime.backend
            if not isinstance(backend, LuminaCliBackend):
                raise TypeError(
                    "Agent backend claims task ownership without a Lumina CLI client."
                )
            return LuminaCliTaskManager(events=self._events, backend=backend)
        return AgentTaskManager(
            events=self._events,
            cancel_active_execution=self._cancel_active_execution,
            store=self._store,
        )

    def activate(self, manager: AgentTaskManagerPort) -> None:
        manager.activate_projection(
            lambda context, records: self._adopt_projected_tasks(
                context,
                manager,
                records,
            )
        )

    def replace(self, manager: AgentTaskManagerPort) -> AgentTaskManagerPort:
        with self._lock:
            previous = self._current
            self._current = manager
        try:
            self.activate(manager)
        except Exception:
            with self._lock:
                if self._current is manager:
                    self._current = previous
            raise
        return previous

    @staticmethod
    def dispose(manager: AgentTaskManagerPort) -> None:
        manager.request_shutdown()
