from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any

from lumina_lite.companion.action_executor import ActionResult
from lumina_lite.companion.agent_backend_lumina import LuminaCliBackend
from lumina_lite.companion.agent_results import AgentTaskResult
from lumina_lite.companion.agent_task_manager import (
    MAX_PENDING_AGENT_TASKS,
    AgentTaskQueueFullError,
    AgentTaskWork,
)
from lumina_lite.companion.agent_task_store import same_workspace
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.companion.lumina_cli_protocol import task_brief_from_wire
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport


class LuminaCliTaskManager:
    """Lite projection of tasks whose only durable record lives in Lumina CLI."""

    def __init__(
        self,
        *,
        events: EventBus,
        backend: LuminaCliBackend,
    ) -> None:
        self._events = events
        self._backend = backend
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._reservations: dict[str, AgentTaskWork] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._presentation_claimed: set[str] = set()
        self._shutdown = False
        self._backend.client.add_notification_listener(
            self._handle_notification
        )

    def submit(self, work: AgentTaskWork) -> dict[str, object]:
        self.reserve(work)
        return self.activate(work.task_id)

    def reserve(self, work: AgentTaskWork) -> dict[str, object]:
        with self._condition:
            if self._shutdown:
                raise RuntimeError("agent_task_manager_shutdown")
            if (
                len(self._reservations) + len(self._threads)
                >= MAX_PENDING_AGENT_TASKS
            ):
                raise AgentTaskQueueFullError("Agent task queue is full.")
            if work.task_id in self._reservations or self._backend.task(
                work.task_id
            ) is not None:
                raise ValueError(f"duplicate agent task id: {work.task_id}")
            self._reservations[work.task_id] = work
            return _reserved_snapshot(work)

    def activate(self, task_id: str) -> dict[str, object]:
        with self._condition:
            work = self._reservations.pop(task_id, None)
            if work is None:
                raise ValueError(f"unknown reserved task: {task_id}")
            thread = threading.Thread(
                target=self._run,
                args=(work,),
                daemon=True,
                name=f"lumina-cli-task-{task_id[-12:]}",
            )
            self._threads[task_id] = thread
            thread.start()
        snapshot = _reserved_snapshot(work)
        snapshot.update({"status": "queued", "stage": "已交给 Lumina CLI"})
        self._events.publish(EventType.AGENT_TASK_STATUS_CHANGED, snapshot)
        return snapshot

    def adopt(self, work: AgentTaskWork) -> bool:
        with self._condition:
            if self._shutdown or work.task_id in self._threads:
                return False
            thread = threading.Thread(
                target=self._run,
                args=(work,),
                daemon=True,
                name=f"lumina-cli-resume-{work.task_id[-12:]}",
            )
            self._threads[work.task_id] = thread
            thread.start()
            return True

    def abort_reservation(self, task_id: str, *, detail: str) -> bool:
        with self._condition:
            work = self._reservations.pop(task_id, None)
        if work is None:
            return False
        snapshot = _reserved_snapshot(work)
        snapshot.update(
            {
                "status": "failed",
                "stage": "接收失败",
                "detail": detail,
                "error": detail,
            }
        )
        self._events.publish(EventType.AGENT_TASK_STATUS_CHANGED, snapshot)
        return True

    def cancel(self, task_id: str = "", *, workspace_root: str = "") -> bool:
        record = self._target_record(task_id, workspace_root)
        return (
            self._backend.cancel_task(str(record.get("id") or ""))
            if record is not None
            else False
        )

    def is_cancel_requested(self, task_id: str) -> bool:
        record = self._backend.task(task_id)
        result = _object_dict(record.get("result")) if record else {}
        return bool(
            record
            and str(record.get("status") or "") in {"canceling", "failed"}
            and str(result.get("error") or "") == "cancelled"
        )

    def permission_answered(
        self,
        task_id: str = "",
        *,
        workspace_root: str = "",
    ) -> None:
        record = self._target_record(task_id, workspace_root)
        if record is not None:
            self._publish_record(record)

    def active_snapshots(
        self,
        *,
        workspace_root: str,
    ) -> list[dict[str, object]]:
        records = [
            item
            for item in self._owned_records()
            if str(item.get("status") or "")
            not in {"completed", "failed"}
            and _record_workspace_matches(item, workspace_root)
        ]
        records.sort(key=lambda item: str(item.get("createdAt") or ""))
        return [_snapshot(item) for item in records]

    def task_history(
        self,
        *,
        workspace_root: str,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, object]:
        terminal = [
            item
            for item in self._owned_records()
            if str(item.get("status") or "") in {"completed", "failed"}
            and _record_workspace_matches(item, workspace_root)
        ]
        terminal.sort(
            key=lambda item: str(item.get("updatedAt") or ""),
            reverse=True,
        )
        normalized_page = max(1, int(page))
        normalized_size = max(1, min(200, int(page_size)))
        start = (normalized_page - 1) * normalized_size
        items = terminal[start : start + normalized_size]
        return {
            "page": normalized_page,
            "page_size": normalized_size,
            "total": len(terminal),
            "items": [_snapshot(item) for item in items],
            "owner": "lumina_cli",
        }

    def task_detail(
        self,
        task_id: str,
        *,
        workspace_root: str,
    ) -> dict[str, object] | None:
        return self.snapshot(task_id, workspace_root=workspace_root)

    def storage_diagnostics(self) -> dict[str, object]:
        return {
            "owner": "lumina_cli",
            "truth": "lumina_cli_daemon_sqlite",
            "corrupt_records": [],
        }

    def snapshot(
        self,
        task_id: str = "",
        *,
        workspace_root: str,
    ) -> dict[str, object] | None:
        record = self._target_record(task_id, workspace_root)
        return _snapshot(record) if record is not None else None

    def prompt_context(self, *, workspace_root: str) -> str:
        snapshots = self.active_snapshots(workspace_root=workspace_root)
        if not snapshots:
            return "当前没有正在执行、排队或等待客户端的后台任务。"
        lines = [
            "当前后台任务（唯一真源是 Lumina CLI 后台服务）："
        ]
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
            if item.get("permission_question_id"):
                lines.append(
                    "  permission_question_id: "
                    f"{item['permission_question_id']}"
                )
                raw_options = item.get("permission_options")
                permission_options = (
                    raw_options if isinstance(raw_options, list) else []
                )
                lines.append(
                    "  permission_options: "
                    + ", ".join(
                        str(value)
                        for value in permission_options
                    )
                )
        return "\n".join(lines)

    def session_resume_hint(self, *, workspace_root: str) -> str:
        active = self.active_snapshots(workspace_root=workspace_root)
        if not active:
            return ""
        item = active[0]
        return f"{item['goal']}（{item['status']}：{item['stage']}）"

    def commit_finalization(
        self,
        task_id: str,
        commit: Any,
    ) -> bool:
        with self._lock:
            if (
                self._shutdown
                or task_id in self._presentation_claimed
            ):
                return False
            self._presentation_claimed.add(task_id)
        commit()
        try:
            self._backend.client.request(
                "task.acknowledge",
                {"id": task_id},
            )
        except Exception:
            # The result remains unacknowledged in the daemon and will be
            # offered again after reconnect instead of being silently lost.
            return False
        return True

    def wait_for_idle(self, timeout: float | None = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + max(
            0.0, timeout
        )
        with self._condition:
            while self._threads or self._reservations:
                if deadline is None:
                    self._condition.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return True

    def request_shutdown(self) -> None:
        with self._condition:
            self._shutdown = True
            self._reservations.clear()
        # Closing the client intentionally moves Lite-owned running tasks to
        # waiting_client. It does not cancel the daemon-owned task record.
        self._backend.close()

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        with self._lock:
            threads = tuple(self._threads.values())
        for thread in threads:
            if thread is threading.current_thread():
                continue
            thread.join(deadline.remaining_milliseconds() / 1000)
        return ShutdownReport(
            tuple(
                f"lumina-cli-task:{task_id}"
                for task_id, thread in self._threads.items()
                if thread.is_alive()
            )
        )

    def _run(self, work: AgentTaskWork) -> None:
        try:
            try:
                result = work.runner()
            except Exception as exc:
                result = AgentTaskResult(
                    goal=work.goal,
                    task_id=work.task_id,
                    results=[
                        ActionResult(
                            tool=self._backend.engine,
                            ok=False,
                            error=str(exc),
                            error_type="internal_error",
                            summary="Lumina Lite 无法提交或读取这个后台任务。",
                        )
                    ],
                )
            if not result.interrupted and not self._shutdown:
                work.on_finished(result)
        finally:
            with self._condition:
                self._threads.pop(work.task_id, None)
                self._condition.notify_all()
            record = self._backend.task(work.task_id)
            if record is not None:
                self._publish_record(record)

    def _owned_records(self) -> list[dict[str, Any]]:
        client_id = self._backend.client.client_id
        return [
            item
            for item in self._backend.tasks(limit=2_000)
            if _record_is_owned_agent(item, client_id)
        ]

    def _target_record(
        self,
        task_id: str,
        workspace_root: str,
    ) -> dict[str, Any] | None:
        normalized_id = str(task_id or "").strip()
        if normalized_id:
            record = self._backend.task(normalized_id)
            if (
                record is None
                or not _record_is_owned_agent(
                    record,
                    self._backend.client.client_id,
                )
                or not _record_workspace_matches(record, workspace_root)
            ):
                return None
            return record
        active = self.active_snapshots(workspace_root=workspace_root)
        if not active:
            return None
        return self._backend.task(str(active[0].get("task_id") or ""))

    def _handle_notification(self, message: dict[str, Any]) -> None:
        if message.get("method") != "task.event":
            return
        params = message.get("params")
        record = params.get("task") if isinstance(params, dict) else None
        if not isinstance(record, dict):
            return
        if _record_is_owned_agent(
            record,
            self._backend.client.client_id,
        ):
            self._publish_record(record)

    def _publish_record(self, record: dict[str, Any]) -> None:
        self._events.publish(
            EventType.AGENT_TASK_STATUS_CHANGED,
            _snapshot(record),
        )


def _reserved_snapshot(work: AgentTaskWork) -> dict[str, object]:
    now = datetime.now().astimezone().isoformat()
    return {
        "task_id": work.task_id,
        "retry_of": work.retry_of,
        "origin_turn_id": work.origin_turn_id,
        "goal": work.goal,
        "task_brief": dict(work.task_brief),
        "workspace_root": work.workspace_root,
        "cli_id": work.cli_id,
        "permission_mode": work.permission_mode,
        "status": "reserved",
        "stage": "正在接收",
        "detail": "",
        "timestamps": {
            "created_at": now,
            "started_at": "",
            "updated_at": now,
            "finished_at": "",
        },
        "created_at": now,
        "started_at": "",
        "updated_at": now,
        "finished_at": "",
        "elapsed_seconds": 0,
        "cancel_requested": False,
        "permission_question_id": "",
        "permission_options": [],
        "result_summary": "",
        "error": "",
        "artifacts": [],
        "execution_ok": None,
        "presentation_committed": False,
    }


def _snapshot(record: dict[str, Any]) -> dict[str, object]:
    spec = _object_dict(record.get("spec"))
    metadata = _object_dict(spec.get("metadata"))
    task_brief = task_brief_from_wire(spec.get("taskBrief"))
    execution_policy = _object_dict(spec.get("executionPolicy"))
    status = str(record.get("status") or "")
    result = _object_dict(record.get("result"))
    permission = _object_dict(record.get("permissionRequest"))
    workspace_roots = _object_list(spec.get("workspaceRoots"))
    artifacts = _object_list(result.get("artifacts"))
    created = str(record.get("createdAt") or "")
    started = str(record.get("startedAt") or "")
    updated = str(record.get("updatedAt") or "")
    finished = str(record.get("finishedAt") or "")
    return {
        "task_id": str(record.get("id") or ""),
        "retry_of": str(metadata.get("retryOf") or ""),
        "origin_turn_id": str(metadata.get("originTurnId") or ""),
        "goal": str(task_brief.get("goal") or ""),
        "task_brief": task_brief,
        "workspace_root": str(workspace_roots[0]) if workspace_roots else "",
        "cli_id": "lumina_cli",
        "permission_mode": str(
            execution_policy.get("permissionMode") or "plan"
        ),
        "status": _lite_status(status, result),
        "stage": _stage(status, record),
        "detail": str(
            record.get("progress")
            or record.get("blockedReason")
            or result.get("summary")
            or ""
        ),
        "timestamps": {
            "created_at": created,
            "started_at": started,
            "updated_at": updated,
            "finished_at": finished,
        },
        "created_at": created,
        "started_at": started,
        "updated_at": updated,
        "finished_at": finished,
        "elapsed_seconds": _elapsed(started or created, finished or updated),
        "cancel_requested": status == "canceling",
        "permission_question_id": str(permission.get("id") or ""),
        "permission_options": (
            ["yes", "no"] if status == "waiting_approval" else []
        ),
        "result_summary": str(result.get("summary") or ""),
        "error": str(
            result.get("error")
            or record.get("blockedReason")
            or ""
        ),
        "artifacts": artifacts,
        "execution_ok": (
            bool(result.get("ok")) if result else None
        ),
        "presentation_committed": status in {"completed", "failed"},
        "owner": "lumina_cli",
    }


def _record_is_owned_agent(
    record: dict[str, Any],
    client_id: str,
) -> bool:
    spec = _object_dict(record.get("spec"))
    return bool(
        spec.get("kind") == "agent"
        and spec.get("source") == "lite"
        and spec.get("clientId") == client_id
    )


def _lite_status(status: str, result: dict[str, Any]) -> str:
    if status == "waiting_approval":
        return "waiting_permission"
    if status == "canceling":
        return "cancelling"
    if (
        status == "failed"
        and str(result.get("error") or "") == "cancelled"
    ):
        return "interrupted"
    return status


def _stage(status: str, record: dict[str, Any]) -> str:
    stages = {
        "queued": "等待执行",
        "running": "正在执行",
        "waiting_approval": "等待授权",
        "waiting_client": "等待 Lumina Lite 重新连接",
        "blocked": "已阻塞",
        "canceling": "正在取消",
        "failed": "未能完成",
        "completed": "已完成",
    }
    return str(record.get("progress") or stages.get(status, status))


def _elapsed(start: str, end: str) -> int:
    try:
        return max(
            0,
            int(
                datetime.fromisoformat(end).timestamp()
                - datetime.fromisoformat(start).timestamp()
            ),
        )
    except (TypeError, ValueError):
        return 0


def _record_workspace_matches(
    record: dict[str, Any],
    workspace_root: str,
) -> bool:
    spec = _object_dict(record.get("spec"))
    roots = _object_list(spec.get("workspaceRoots"))
    return bool(
        roots
        and same_workspace(str(roots[0]), workspace_root)
    )


def _object_dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _object_list(value: object) -> list[object]:
    return value if isinstance(value, list) else []
