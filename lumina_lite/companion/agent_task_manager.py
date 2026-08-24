from __future__ import annotations

import logging
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Callable

from lumina_lite.companion.agent_results import AgentTaskResult
from lumina_lite.companion.agent_task_contract import (
    ACTIVE_TASK_STATUSES,
    MAX_PENDING_AGENT_TASKS,
    TERMINAL_TASK_STATUSES,
    AgentTaskAdoptionContext,
    AgentTaskQueueFullError,
    AgentTaskWork,
    normalize_task_plan,
    normalize_task_sources,
    plan_for_phase,
    project_task_snapshot,
    verification_receipt,
)
from lumina_lite.companion.agent_task_projection import AgentTaskEventProjection
from lumina_lite.companion.agent_task_read_model import (
    format_session_resume_hint,
    format_task_prompt_context,
    wait_until_idle,
)
from lumina_lite.companion.agent_task_state import (
    ManagedAgentTask as _ManagedAgentTask,
    apply_runtime_event,
    iso_time as _iso_time,
    snapshot_matches_task as _snapshot_matches_task,
    task_record,
    task_snapshot,
)
from lumina_lite.companion.agent_task_store import (
    AgentTaskStore,
    same_workspace,
)
from lumina_lite.companion.task_page import AgentTaskPage, build_agent_task_page
from lumina_lite.contracts.events import (
    EventBus,
    EventType,
    RuntimeEvent,
    publish_runtime_error,
)
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport

logger = logging.getLogger("lumina_lite.runtime.agent_task_manager")


class AgentTaskManager:
    """Owns the single authoritative lifecycle for conversational Agent jobs."""

    def __init__(
        self,
        *,
        events: EventBus,
        cancel_active_execution: Callable[[], bool],
        store: AgentTaskStore,
    ) -> None:
        self._events = events
        self._cancel_active_execution = cancel_active_execution
        self._store = store
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._tasks: dict[str, _ManagedAgentTask] = {}
        self._queue: deque[str] = deque()
        self._active_task_id = ""
        self._worker: threading.Thread | None = None
        self._shutdown = False
        self._projection = AgentTaskEventProjection(self._apply_runtime_event)
        self._unsubscribe_events = self._events.subscribe(self.observe_runtime_event)

    def activate_projection(
        self,
        on_ready: Callable[
            [AgentTaskAdoptionContext, list[dict[str, object]]],
            None,
        ],
    ) -> None:
        del on_ready

    def adopt(self, work: AgentTaskWork) -> bool:
        del work
        return False

    def submit(self, work: AgentTaskWork) -> dict[str, object]:
        self.reserve(work)
        try:
            return self.activate(work.task_id)
        except Exception as exc:
            self.abort_reservation(
                work.task_id,
                detail=str(exc).strip() or type(exc).__name__,
            )
            raise

    def reserve(self, work: AgentTaskWork) -> dict[str, object]:
        """Durably reserve an id without making the task executable."""

        with self._condition:
            if self._shutdown:
                raise RuntimeError("Agent task manager is shut down.")
            if (
                work.task_id in self._tasks
                or self._store.get(work.task_id) is not None
            ):
                raise ValueError(f"Duplicate Agent task id: {work.task_id}")
            if self._pending_count_locked() >= MAX_PENDING_AGENT_TASKS:
                raise AgentTaskQueueFullError(
                    "后台任务队列已满，最多可等待 "
                    f"{MAX_PENDING_AGENT_TASKS} 个任务。"
                )
            task = _ManagedAgentTask(
                work=work,
                detail=work.goal,
                plan=normalize_task_plan(work.plan),
                sources=normalize_task_sources(list(work.sources)),
            )
            snapshot = self._snapshot_locked(task)
            # The reservation is written before it becomes visible in memory.
            # A crash after this point is recovered as interrupted, never run
            # implicitly on the next startup.
            self._store.save(self._record_locked(task))
            self._tasks[work.task_id] = task
            return snapshot

    def activate(self, task_id: str) -> dict[str, object]:
        """Persist queued state before exposing a task to the worker."""

        with self._condition:
            if self._shutdown:
                raise RuntimeError("Agent task manager is shut down.")
            task = self._tasks.get(task_id)
            if task is None or task.status != "reserved":
                raise RuntimeError(f"task_not_reserved:{task_id}")
            queued_record = self._record_locked(task)
            queued_record["status"] = "queued"
            queued_record["phase_code"] = "queued"
            raw_timestamps = queued_record.get("timestamps")
            timestamps = (
                dict(raw_timestamps) if isinstance(raw_timestamps, dict) else {}
            )
            timestamps["updated_at"] = _iso_time(time.time())
            queued_record["timestamps"] = timestamps
            self._store.save(queued_record)
            task.status = "queued"
            task.updated_at = time.time()
            snapshot = self._snapshot_locked(task)
        self._events.publish(EventType.AGENT_TASK_STATUS_CHANGED, snapshot)
        with self._condition:
            if self._shutdown:
                raise RuntimeError("Agent task manager is shut down.")
            task = self._tasks.get(task_id)
            if task is None or task.status != "queued":
                raise RuntimeError(f"task_not_queued:{task_id}")
            try:
                self._ensure_worker_locked()
            except Exception:
                task.status = "reserved"
                task.updated_at = time.time()
                raise
            self._queue.append(task_id)
            self._condition.notify_all()
            return self._snapshot_locked(task)

    def abort_reservation(self, task_id: str, *, detail: str) -> bool:
        """Close a non-executable reservation after acknowledgement failure."""

        with self._condition:
            task = self._tasks.get(task_id)
            if task is None or task.status != "reserved":
                return False
            now = time.time()
            task.cancel_requested = True
            task.status = "cancelled"
            task.detail = detail
            task.error = detail
            task.updated_at = now
            task.finished_at = now
            task.plan = plan_for_phase(task.plan, "cancelled")
            snapshot = self._snapshot_locked(task)
            self._condition.notify_all()
        self._publish(snapshot)
        return True

    def cancel(self, task_id: str = "", *, workspace_root: str = "") -> bool:
        cancel_process = False
        cancel_process_invoked = False
        snapshot: dict[str, object] | None = None
        with self._condition:
            target_id = str(task_id or self._active_task_id).strip()
            task = self._tasks.get(target_id)
            if (
                task is None
                or task.status in TERMINAL_TASK_STATUSES
                or task.status == "finalizing"
                or task.presentation_claimed
                or task.presentation_committed
                or (
                    workspace_root
                    and not same_workspace(task.work.workspace_root, workspace_root)
                )
            ):
                return False
            task.cancel_requested = True
            task.updated_at = time.time()
            if task.status in {"reserved", "queued"}:
                if target_id in self._queue:
                    self._queue.remove(target_id)
                task.status = "cancelled"
                task.finished_at = task.updated_at
                self._condition.notify_all()
            else:
                task.status = "cancelling"
                cancel_process = target_id == self._active_task_id
            task.plan = plan_for_phase(task.plan, task.status)
            snapshot = self._snapshot_locked(task)
        if snapshot is not None:
            if not self._publish(snapshot):
                should_cancel_process = False
                with self._lock:
                    current = self._tasks.get(target_id)
                    if current is task and current.status not in TERMINAL_TASK_STATUSES:
                        current.cancel_requested = True
                        current.status = "cancelling"
                        current.detail = "task_state_persistence_failed"
                        current.updated_at = time.time()
                        should_cancel_process = target_id == self._active_task_id
                if should_cancel_process:
                    self._cancel_active_execution()
                    cancel_process_invoked = True
        if cancel_process and not cancel_process_invoked:
            self._cancel_active_execution()
        return True

    def revise(
        self,
        task_id: str,
        *,
        instruction: str,
        workspace_root: str = "",
    ) -> bool:
        """External one-shot CLIs cannot safely change an in-flight prompt."""

        del task_id, instruction, workspace_root
        return False

    def is_cancel_requested(self, task_id: str) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
            return task is None or task.cancel_requested or self._shutdown

    def permission_answered(
        self,
        task_id: str = "",
        *,
        workspace_root: str = "",
    ) -> None:
        snapshot: dict[str, object] | None = None
        with self._lock:
            target_id = str(task_id or self._active_task_id).strip()
            task = self._tasks.get(target_id)
            if (
                task is None
                or task.status != "waiting_permission"
                or (
                    workspace_root
                    and not same_workspace(task.work.workspace_root, workspace_root)
                )
            ):
                return
            task.status = "running"
            task.updated_at = time.time()
            task.permission_question_id = ""
            task.permission_options = ()
            task.plan = plan_for_phase(task.plan, "running")
            snapshot = self._snapshot_locked(task)
        if snapshot is not None:
            if not self._publish(snapshot):
                with self._lock:
                    current = self._tasks.get(target_id)
                    if current is task:
                        current.cancel_requested = True
                        current.status = "cancelling"
                        current.detail = "task_state_persistence_failed"
                        current.updated_at = time.time()
                self._cancel_active_execution()

    def active_snapshots(self, *, workspace_root: str) -> list[dict[str, object]]:
        with self._lock:
            tasks = [
                task
                for task in self._tasks.values()
                if task.status in ACTIVE_TASK_STATUSES
                and same_workspace(task.work.workspace_root, workspace_root)
            ]
            tasks.sort(key=lambda item: item.created_at)
            return [self._snapshot_locked(task) for task in tasks]

    def task_history(
        self,
        *,
        workspace_root: str,
        page: int = 1,
        page_size: int = 50,
    ) -> AgentTaskPage:
        result = self._store.records_page(
            page=page,
            page_size=page_size,
            workspace_root=workspace_root,
            statuses=set(TERMINAL_TASK_STATUSES),
        )
        raw_items = result.get("items")
        items = raw_items if isinstance(raw_items, list) else []
        return build_agent_task_page(
            [
                project_task_snapshot(item)
                for item in items
                if isinstance(item, dict)
            ],
            page=int(str(result.get("page") or 1)),
            page_size=int(str(result.get("page_size") or page_size)),
            total=int(str(result.get("total") or 0)),
            owner="local",
        )

    def task_detail(
        self,
        task_id: str,
        *,
        workspace_root: str,
    ) -> dict[str, object] | None:
        return self.snapshot(task_id, workspace_root=workspace_root)

    def storage_diagnostics(self) -> dict[str, object]:
        return self._store.storage_diagnostics()

    def snapshot(
        self,
        task_id: str = "",
        *,
        workspace_root: str,
    ) -> dict[str, object] | None:
        with self._lock:
            target_id = str(task_id or self._active_task_id).strip()
            task = self._tasks.get(target_id)
            if task is not None and same_workspace(
                task.work.workspace_root,
                workspace_root,
            ):
                return self._snapshot_locked(task)
        stored = self._store.get(target_id, workspace_root=workspace_root)
        return project_task_snapshot(stored) if stored is not None else None

    def prompt_context(self, *, workspace_root: str) -> str:
        snapshots = self.active_snapshots(workspace_root=workspace_root)
        return format_task_prompt_context(
            snapshots,
            heading="当前后台任务（这是 Runtime 的实时状态，回答进度时必须以此为准）：",
            empty_text="当前没有正在执行、排队或中断待续的后台任务。",
            resume=self._store.latest_resume_record(
                workspace_root=workspace_root
            ),
        )

    def session_resume_hint(self, *, workspace_root: str) -> str:
        active = self.active_snapshots(workspace_root=workspace_root)
        return format_session_resume_hint(
            active,
            interrupted=self._store.latest_resume_record(
                workspace_root=workspace_root
            ),
        )

    def commit_finalization(
        self,
        task_id: str,
        commit: Callable[[], None],
    ) -> bool:
        """Atomically choose result publication or cancellation, never both."""

        with self._condition:
            task = self._tasks.get(task_id)
            if task is not None:
                if (
                    task.status != "finalizing"
                    or task.cancel_requested
                    or task.presentation_claimed
                    or task.presentation_committed
                    or self._shutdown
                ):
                    return False
                task.presentation_claimed = True
        if task is None:
            # Recovery performs durable I/O and publishes an event; never run
            # either while holding the manager condition.
            return self._commit_recovered_finalization(task_id, commit)
        try:
            commit()
        except Exception:
            with self._condition:
                if self._tasks.get(task_id) is task:
                    task.presentation_claimed = False
            raise
        with self._condition:
            current = self._tasks.get(task_id)
            if current is not task:
                return False
            task.presentation_committed = True
            task.presentation_claimed = False
            task.updated_at = time.time()
            snapshot = self._snapshot_locked(task)
        return self._publish(snapshot)

    def _commit_recovered_finalization(
        self,
        task_id: str,
        commit: Callable[[], None],
    ) -> bool:
        record = self._store.get(task_id)
        if record is None or str(record.get("status") or "") != "finalizing":
            return bool(record and record.get("presentation_committed"))
        commit()
        timestamps_value = record.get("timestamps")
        timestamps = dict(timestamps_value) if isinstance(timestamps_value, dict) else {}
        now = datetime.now(timezone.utc).isoformat()
        status = "completed" if record.get("execution_ok") is True else "failed"
        record.update(
            {
                "status": status,
                "phase_code": status,
                "presentation_committed": True,
                "presentation_error": "",
            }
        )
        timestamps["updated_at"] = now
        timestamps["finished_at"] = now
        record["timestamps"] = timestamps
        self._store.save(record)
        self._events.publish(EventType.AGENT_TASK_STATUS_CHANGED, project_task_snapshot(record))
        return True

    def wait_for_idle(self, timeout: float | None = None) -> bool:
        return wait_until_idle(
            self._condition,
            lambda: bool(self._active_task_id or self._queue),
            timeout,
        )

    def can_reconfigure(self) -> bool:
        return self.wait_for_idle(0.0)

    def request_shutdown(self) -> None:
        cancel_active_process = False
        with self._condition:
            snapshots: list[dict[str, object]] = []
            if not self._shutdown:
                self._shutdown = True
                queued_ids = tuple(self._queue)
                self._queue.clear()
                pending_ids = tuple(
                    task_id
                    for task_id, task in self._tasks.items()
                    if task.status in {"reserved", "queued"}
                    and task_id not in queued_ids
                )
                for task_id in (*queued_ids, *pending_ids):
                    task = self._tasks[task_id]
                    task.cancel_requested = True
                    task.status = "cancelled"
                    task.updated_at = time.time()
                    task.finished_at = task.updated_at
                    snapshots.append(self._snapshot_locked(task))
            active_id = self._active_task_id
            if active_id:
                active_task = self._tasks.get(active_id)
                if (
                    active_task is not None
                    and active_task.status not in TERMINAL_TASK_STATUSES
                    and not active_task.cancel_requested
                    and not active_task.presentation_claimed
                ):
                    active_task.cancel_requested = True
                    active_task.status = "cancelling"
                    active_task.updated_at = time.time()
                    snapshots.append(self._snapshot_locked(active_task))
                    cancel_active_process = True
            self._condition.notify_all()
        self._unsubscribe_events()
        self._projection.request_shutdown()
        for snapshot in snapshots:
            self._publish(snapshot)
        if cancel_active_process:
            self._cancel_active_execution()

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(
                timeout=deadline.remaining_milliseconds() / 1000
            )
        projection_worker = self._projection.worker
        if projection_worker is not threading.current_thread():
            projection_worker.join(
                timeout=deadline.remaining_milliseconds() / 1000
            )
        pending: list[str] = []
        if worker is not None and worker.is_alive():
            pending.append("agent-task-manager")
        if projection_worker.is_alive():
            pending.append("agent-task-projection")
        return ShutdownReport(tuple(pending))

    def observe_runtime_event(self, event: RuntimeEvent) -> None:
        self._projection.submit(event)

    def _apply_runtime_event(self, event: RuntimeEvent) -> None:
        snapshot: dict[str, object] | None = None
        with self._lock:
            task_id = str(event.payload.get("task_id") or "").strip()
            task = self._tasks.get(task_id) if task_id else None
            if task is None or task.status in TERMINAL_TASK_STATUSES:
                return
            if not apply_runtime_event(task, event, now=time.time()):
                return
            snapshot = self._snapshot_locked(task)
        if snapshot is not None:
            if not self._publish(snapshot):
                should_cancel_execution = False
                with self._lock:
                    current = self._tasks.get(task.work.task_id)
                    if current is task:
                        should_cancel_execution = not current.cancel_requested
                        current.cancel_requested = True
                        current.status = "cancelling"
                        current.detail = "task_state_persistence_failed"
                        current.updated_at = time.time()
                if should_cancel_execution:
                    self._cancel_active_execution()

    def _ensure_worker_locked(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._worker = threading.Thread(
            target=self._worker_loop,
            daemon=True,
            name="lumina-agent-task-manager",
        )
        self._worker.start()

    def _pending_count_locked(self) -> int:
        return sum(
            task.status in {"reserved", "queued"}
            for task in self._tasks.values()
        )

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
                task.started_at = time.time()
                task.updated_at = task.started_at
                task.plan = plan_for_phase(task.plan, "running")
                snapshot = self._snapshot_locked(task)
            try:
                self._run_claimed_task(task, snapshot)
            except Exception as exc:
                logger.error(
                    "Agent task worker failed outside the task callback "
                    "| task_id=%s exception_type=%s",
                    task.work.task_id,
                    type(exc).__name__,
                    exc_info=(type(exc), exc, exc.__traceback__),
                )
                self._finish_after_worker_failure(task, exc)
            finally:
                with self._condition:
                    if self._active_task_id == task.work.task_id:
                        self._active_task_id = ""
                    self._condition.notify_all()

    def _run_claimed_task(
        self,
        task: _ManagedAgentTask,
        running_snapshot: dict[str, object],
    ) -> None:
        if not self._publish(running_snapshot):
            self._finish_after_persistence_failure(
                task,
                effects_may_have_happened=False,
            )
            return

        result: AgentTaskResult | None = None
        execution_error: Exception | None = None
        result_prepared = False
        try:
            result = task.work.runner()
            if not result.interrupted:
                result_prepared = task.work.prepare_result(result) is not None
            with self._lock:
                task.result_summary = "\n".join(
                    value
                    for item in result.results
                    if (value := str(item.summary or item.output or "").strip())
                )
                task.error = "\n".join(
                    value
                    for item in result.results
                    if (value := str(item.error or "").strip())
                )
                task.artifacts = [item.to_dict() for item in result.artifacts]
                task.verification = verification_receipt(result.results)
                task.execution_ok = result.ok
                task.plan = plan_for_phase(
                    task.plan,
                    "verified",
                    execution_ok=result.ok,
                )
                if not task.cancel_requested and not result.interrupted:
                    task.status = "finalizing"
                    task.updated_at = time.time()
                    finalizing_snapshot = self._snapshot_locked(task)
                else:
                    finalizing_snapshot = None
            if finalizing_snapshot is not None:
                if not self._publish(finalizing_snapshot):
                    self._finish_after_persistence_failure(
                        task,
                        effects_may_have_happened=True,
                    )
                    return
                try:
                    task.work.on_finished(result)
                except Exception as exc:
                    with self._condition:
                        task.presentation_error = (
                            str(exc).strip() or type(exc).__name__
                        )
                        task.updated_at = time.time()
                        recoverable_snapshot = self._snapshot_locked(task)
                    publish_runtime_error(
                        self._events,
                        kind="agent_result_presentation",
                        scope="agent_task",
                        operation_id=task.work.task_id,
                        message=(
                            "任务已经执行完成，但结果回复未能生成："
                            f"{task.presentation_error}"
                        ),
                        details={"task_id": task.work.task_id},
                    )
                    if result_prepared:
                        # prepare_result() durably staged the result before the
                        # task entered finalizing. Keep that state on disk so
                        # the outbox can finish publication after restart;
                        # terminalizing here would orphan the staged result.
                        self._publish(recoverable_snapshot)
                        return
        except Exception as exc:  # the callback's own diagnostics retain detail
            execution_error = exc

        with self._condition:
            now = time.time()
            task.updated_at = now
            task.finished_at = now
            if task.cancel_requested or (result is not None and result.interrupted):
                task.status = (
                    "interrupted"
                    if result is not None
                    and result.interrupted
                    and not task.cancel_requested
                    else "cancelled"
                )
            elif execution_error is not None:
                task.status = "failed"
                task.detail = (
                    str(execution_error).strip()
                    or type(execution_error).__name__
                )
                task.error = task.detail
            elif result is not None and result.ok:
                task.status = "completed"
            else:
                task.status = "failed"
            task.permission_question_id = ""
            task.permission_options = ()
            task.plan = plan_for_phase(task.plan, task.status)
            snapshot = self._snapshot_locked(task)
        if not self._publish(snapshot):
            self._finish_after_persistence_failure(
                task,
                effects_may_have_happened=True,
            )

    def _finish_after_worker_failure(
        self,
        task: _ManagedAgentTask,
        exc: Exception,
    ) -> None:
        with self._condition:
            now = time.time()
            task.status = "failed"
            task.detail = str(exc).strip() or type(exc).__name__
            task.error = task.detail
            task.updated_at = now
            task.finished_at = now
            task.permission_question_id = ""
            task.permission_options = ()
            task.plan = plan_for_phase(task.plan, "failed")
            snapshot = self._snapshot_locked(task)
        if not self._publish(snapshot, report_failure=False):
            self._events.publish(EventType.AGENT_TASK_STATUS_CHANGED, snapshot)

    def _finish_after_persistence_failure(
        self,
        task: _ManagedAgentTask,
        *,
        effects_may_have_happened: bool,
    ) -> None:
        with self._condition:
            now = time.time()
            task.cancel_requested = effects_may_have_happened
            task.status = "failed"
            task.detail = (
                "任务可能已经产生操作，但状态未能可靠保存；"
                "请先检查授权文件夹，不要直接重试。"
                if effects_may_have_happened
                else "任务状态未能可靠保存，实际操作没有启动。"
            )
            task.error = task.detail
            task.updated_at = now
            task.finished_at = now
            task.permission_question_id = ""
            task.permission_options = ()
            task.plan = plan_for_phase(task.plan, "failed")
            snapshot = self._snapshot_locked(task)
        if not self._publish(snapshot, report_failure=False):
            # The disk truth remains at its last safe pre-effect state.  The
            # live UI still receives the conservative terminal state.
            self._events.publish(EventType.AGENT_TASK_STATUS_CHANGED, snapshot)

    def _snapshot_locked(self, task: _ManagedAgentTask) -> dict[str, object]:
        return task_snapshot(task)

    def _record_locked(self, task: _ManagedAgentTask) -> dict[str, object]:
        return task_record(task)

    def _publish(
        self,
        snapshot: dict[str, object],
        *,
        report_failure: bool = True,
    ) -> bool:
        last_error: Exception | None = None
        task_id = str(snapshot.get("task_id") or "")
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None and not _snapshot_matches_task(snapshot, task):
                return True
            for _attempt in range(2):
                try:
                    record = (
                        self._record_locked(task)
                        if task is not None
                        else snapshot
                    )
                    self._store.save(record)
                    last_error = None
                    break
                except Exception as exc:
                    last_error = exc
        if last_error is not None:
            logger.error(
                "Agent task status could not be saved "
                "| task_id=%s status=%s exception_type=%s",
                snapshot.get("task_id"),
                snapshot.get("status"),
                type(last_error).__name__,
                exc_info=(
                    type(last_error),
                    last_error,
                    last_error.__traceback__,
                ),
            )
            if report_failure:
                publish_runtime_error(
                    self._events,
                    kind="agent_task_persistence",
                    scope="agent_task",
                    operation_id=str(snapshot.get("task_id") or ""),
                    message=(
                        "后台任务状态无法写入磁盘，后续处理已停止。"
                        "授权文件夹可能已有变化，请先检查，不要直接重试。"
                    ),
                    details={"task_id": str(snapshot.get("task_id") or "")},
                )
            return False
        self._events.publish(EventType.AGENT_TASK_STATUS_CHANGED, snapshot)
        if str(snapshot.get("status") or "") in TERMINAL_TASK_STATUSES:
            with self._condition:
                current = self._tasks.get(task_id)
                if (
                    task is not None
                    and current is task
                    and current.status in TERMINAL_TASK_STATUSES
                    and _snapshot_matches_task(snapshot, current)
                ):
                    self._tasks.pop(task_id, None)
                    self._condition.notify_all()
        return True
