from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from lumina_lite.companion.agent_results import AgentTaskResult
from lumina_lite.companion.events import EventBus, EventType, RuntimeEvent

TERMINAL_TASK_STATUSES = {"completed", "failed", "cancelled"}
ACTIVE_TASK_STATUSES = {
    "queued",
    "running",
    "waiting_permission",
    "cancelling",
    "finalizing",
}
MAX_RETAINED_TERMINAL_TASKS = 64


@dataclass(frozen=True)
class AgentTaskWork:
    task_id: str
    goal: str
    runner: Callable[[], AgentTaskResult]
    on_finished: Callable[[AgentTaskResult], None]


@dataclass
class _ManagedAgentTask:
    work: AgentTaskWork
    status: str = "queued"
    stage: str = "等待执行"
    detail: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float = 0.0
    updated_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    cancel_requested: bool = False
    permission_question_id: str = ""
    permission_options: tuple[str, ...] = ()
    last_stream_publish_at: float = 0.0


class AgentTaskManager:
    """Owns the single authoritative lifecycle for conversational Agent jobs."""

    def __init__(
        self,
        *,
        events: EventBus,
        cancel_active_execution: Callable[[], bool],
    ) -> None:
        self._events = events
        self._cancel_active_execution = cancel_active_execution
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._tasks: dict[str, _ManagedAgentTask] = {}
        self._queue: deque[str] = deque()
        self._active_task_id = ""
        self._worker: threading.Thread | None = None
        self._shutdown = False
        self._events.subscribe(self.observe_runtime_event)

    def submit(self, work: AgentTaskWork) -> dict[str, object]:
        with self._condition:
            if self._shutdown:
                raise RuntimeError("Agent task manager is shut down.")
            self._prune_terminal_tasks_locked()
            if work.task_id in self._tasks:
                raise ValueError(f"Duplicate Agent task id: {work.task_id}")
            task = _ManagedAgentTask(
                work=work,
                detail=work.goal,
            )
            self._tasks[work.task_id] = task
            self._queue.append(work.task_id)
            snapshot = self._snapshot_locked(task)
        self._publish(snapshot)
        with self._condition:
            self._ensure_worker_locked()
        return snapshot

    def cancel(self, task_id: str = "") -> bool:
        cancel_process = False
        snapshot: dict[str, object] | None = None
        with self._condition:
            target_id = str(task_id or self._active_task_id).strip()
            task = self._tasks.get(target_id)
            if task is None or task.status in TERMINAL_TASK_STATUSES:
                return False
            task.cancel_requested = True
            task.updated_at = time.time()
            if target_id in self._queue:
                self._queue.remove(target_id)
                task.status = "cancelled"
                task.stage = "已取消"
                task.finished_at = task.updated_at
                self._condition.notify_all()
            else:
                task.status = "cancelling"
                task.stage = "正在停止"
                cancel_process = target_id == self._active_task_id
            snapshot = self._snapshot_locked(task)
        if snapshot is not None:
            self._publish(snapshot)
        if cancel_process:
            self._cancel_active_execution()
        return True

    def cancel_active(self) -> bool:
        return self.cancel("")

    def is_cancel_requested(self, task_id: str) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
            return task is None or task.cancel_requested or self._shutdown

    def permission_answered(self, task_id: str = "") -> None:
        snapshot: dict[str, object] | None = None
        with self._lock:
            target_id = str(task_id or self._active_task_id).strip()
            task = self._tasks.get(target_id)
            if task is None or task.status != "waiting_permission":
                return
            task.status = "running"
            task.stage = "已回应授权，继续执行"
            task.updated_at = time.time()
            task.permission_question_id = ""
            task.permission_options = ()
            snapshot = self._snapshot_locked(task)
        if snapshot is not None:
            self._publish(snapshot)

    def active_snapshots(self) -> list[dict[str, object]]:
        with self._lock:
            tasks = [
                task
                for task in self._tasks.values()
                if task.status in ACTIVE_TASK_STATUSES
            ]
            tasks.sort(key=lambda item: item.created_at)
            return [self._snapshot_locked(task) for task in tasks]

    def snapshot(self, task_id: str = "") -> dict[str, object] | None:
        with self._lock:
            target_id = str(task_id or self._active_task_id).strip()
            task = self._tasks.get(target_id)
            return self._snapshot_locked(task) if task is not None else None

    def prompt_context(self) -> str:
        snapshots = self.active_snapshots()
        if not snapshots:
            return "当前没有正在执行或排队的后台任务。"
        lines = ["当前后台任务（这是 Runtime 的实时状态，回答进度时必须以此为准）："]
        for item in snapshots:
            lines.extend(
                (
                    f"- task_id: {item['task_id']}",
                    f"  goal: {item['goal']}",
                    f"  status: {item['status']}",
                    f"  stage: {item['stage']}",
                    f"  detail: {item['detail']}",
                    f"  elapsed_seconds: {item['elapsed_seconds']}",
                )
            )
            question_id = str(item.get("permission_question_id") or "")
            if question_id:
                lines.append(f"  permission_question_id: {question_id}")
                raw_options = item.get("permission_options")
                options = raw_options if isinstance(raw_options, list) else []
                lines.append(
                    "  permission_options: "
                    + ", ".join(str(value) for value in options)
                )
        return "\n".join(lines)

    def wait_for_idle(self, timeout: float | None = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        with self._condition:
            while self._active_task_id or self._queue:
                if deadline is None:
                    self._condition.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(timeout=remaining)
            return True

    def shutdown(self) -> None:
        with self._condition:
            if self._shutdown:
                return
            self._shutdown = True
            queued_ids = tuple(self._queue)
            self._queue.clear()
            snapshots: list[dict[str, object]] = []
            for task_id in queued_ids:
                task = self._tasks[task_id]
                task.cancel_requested = True
                task.status = "cancelled"
                task.stage = "已取消"
                task.updated_at = time.time()
                task.finished_at = task.updated_at
                snapshots.append(self._snapshot_locked(task))
            active_id = self._active_task_id
            if active_id:
                active_task = self._tasks.get(active_id)
                if active_task is not None:
                    active_task.cancel_requested = True
                    active_task.status = "cancelling"
                    active_task.stage = "正在停止"
                    active_task.updated_at = time.time()
                    snapshots.append(self._snapshot_locked(active_task))
            self._condition.notify_all()
        for snapshot in snapshots:
            self._publish(snapshot)
        if active_id:
            self._cancel_active_execution()
        worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=5)

    def observe_runtime_event(self, event: RuntimeEvent) -> None:
        if event.type not in {
            EventType.AGENT_TASK_STARTED,
            EventType.AGENT_STEP_STARTED,
            EventType.AGENT_STEP_FINISHED,
            EventType.AGENT_CLI_OUTPUT_DELTA,
            EventType.AGENT_CLI_ERROR_DELTA,
            EventType.AGENT_CLI_PERMISSION_REQUIRED,
        }:
            return
        snapshot: dict[str, object] | None = None
        with self._lock:
            task = self._event_task_locked(event)
            if task is None or task.status in TERMINAL_TASK_STATUSES:
                return
            now = time.time()
            task.updated_at = now
            stream_event = event.type in {
                EventType.AGENT_CLI_OUTPUT_DELTA,
                EventType.AGENT_CLI_ERROR_DELTA,
            }
            if stream_event and now - task.last_stream_publish_at < 1.0:
                return
            if stream_event:
                task.last_stream_publish_at = now
            if event.type is EventType.AGENT_CLI_PERMISSION_REQUIRED:
                task.status = "waiting_permission"
                task.stage = "等待授权"
                task.detail = str(event.payload.get("text") or task.detail).strip()
                task.permission_question_id = str(event.payload.get("question_id") or "").strip()
                raw_options = event.payload.get("options_raw")
                options: list[str] = []
                if isinstance(raw_options, list):
                    for raw in raw_options:
                        if isinstance(raw, dict):
                            value = str(raw.get("value") or raw.get("label") or "").strip()
                        else:
                            value = str(raw or "").strip()
                        if value:
                            options.append(value)
                if not options:
                    labels = event.payload.get("options")
                    if isinstance(labels, list):
                        options = [str(value).strip() for value in labels if str(value).strip()]
                task.permission_options = tuple(options or ("yes", "no"))
            elif event.type is EventType.AGENT_STEP_STARTED:
                task.status = "running"
                task.stage = "正在执行"
                task.detail = str(
                    event.payload.get("summary") or event.payload.get("tool") or task.work.goal
                ).strip()
                task.permission_question_id = ""
                task.permission_options = ()
            elif event.type is EventType.AGENT_STEP_FINISHED:
                task.status = "running"
                task.stage = "正在整理结果"
            snapshot = self._snapshot_locked(task)
        if snapshot is not None:
            self._publish(snapshot)

    def _event_task_locked(self, event: RuntimeEvent) -> _ManagedAgentTask | None:
        task_id = str(event.payload.get("task_id") or "").strip()
        return self._tasks.get(task_id) if task_id else None

    def _prune_terminal_tasks_locked(self) -> None:
        terminal = sorted(
            (
                task
                for task in self._tasks.values()
                if task.status in TERMINAL_TASK_STATUSES
            ),
            key=lambda task: task.finished_at or task.updated_at,
            reverse=True,
        )
        for task in terminal[MAX_RETAINED_TERMINAL_TASKS:]:
            self._tasks.pop(task.work.task_id, None)

    def _ensure_worker_locked(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._worker = threading.Thread(
            target=self._worker_loop,
            daemon=True,
            name="lumina-agent-task-manager",
        )
        self._worker.start()

    def _worker_loop(self) -> None:
        while True:
            with self._condition:
                if self._shutdown or not self._queue:
                    self._worker = None
                    self._condition.notify_all()
                    return
                task_id = self._queue.popleft()
                task = self._tasks[task_id]
                if task.cancel_requested:
                    continue
                self._active_task_id = task_id
                task.status = "running"
                task.stage = "正在启动"
                task.started_at = time.time()
                task.updated_at = task.started_at
                snapshot = self._snapshot_locked(task)
            self._publish(snapshot)

            result: AgentTaskResult | None = None
            error: Exception | None = None
            try:
                result = task.work.runner()
                with self._lock:
                    if not task.cancel_requested and not result.interrupted:
                        task.status = "finalizing"
                        task.stage = "正在整理回复"
                        task.updated_at = time.time()
                        finalizing_snapshot = self._snapshot_locked(task)
                    else:
                        finalizing_snapshot = None
                if finalizing_snapshot is not None:
                    self._publish(finalizing_snapshot)
                    task.work.on_finished(result)
            except Exception as exc:  # the runtime callback publishes detailed diagnostics
                error = exc

            with self._condition:
                now = time.time()
                task.updated_at = now
                task.finished_at = now
                if task.cancel_requested or (result is not None and result.interrupted):
                    task.status = "cancelled"
                    task.stage = "已取消"
                elif error is not None:
                    task.status = "failed"
                    task.stage = "执行失败"
                    task.detail = str(error).strip() or type(error).__name__
                elif result is not None and result.ok:
                    task.status = "completed"
                    task.stage = "已完成"
                else:
                    task.status = "failed"
                    task.stage = "未能完成"
                task.permission_question_id = ""
                task.permission_options = ()
                self._active_task_id = ""
                snapshot = self._snapshot_locked(task)
                self._condition.notify_all()
            self._publish(snapshot)

    def _snapshot_locked(self, task: _ManagedAgentTask) -> dict[str, object]:
        now = task.finished_at or time.time()
        start = task.started_at or task.created_at
        return {
            "task_id": task.work.task_id,
            "goal": task.work.goal,
            "status": task.status,
            "stage": task.stage,
            "detail": task.detail,
            "created_at": _iso_time(task.created_at),
            "started_at": _iso_time(task.started_at) if task.started_at else "",
            "updated_at": _iso_time(task.updated_at),
            "finished_at": _iso_time(task.finished_at) if task.finished_at else "",
            "elapsed_seconds": max(0, int(now - start)),
            "cancel_requested": task.cancel_requested,
            "permission_question_id": task.permission_question_id,
            "permission_options": list(task.permission_options),
        }

    def _publish(self, snapshot: dict[str, object]) -> None:
        self._events.publish(EventType.AGENT_TASK_STATUS_CHANGED, snapshot)


def _iso_time(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
