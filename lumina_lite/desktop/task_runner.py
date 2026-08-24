from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from enum import Enum
from typing import Any

from PySide6.QtCore import QThreadPool

from lumina_lite.desktop.workers import WorkTask

logger = logging.getLogger("lumina_lite.desktop.task_runner")


class DesktopTaskTokenBusyError(RuntimeError):
    pass


class DesktopTaskRunnerShuttingDownError(RuntimeError):
    pass


class DesktopWorkLane(str, Enum):
    CONFIG = "config"
    PROBE = "probe"
    IO = "io"


class DesktopTaskCancelledError(RuntimeError):
    pass


class DesktopTaskRunner:
    """Owns short-lived thread-pool work and completion correlation."""

    def __init__(self, on_error: Callable[[str], None]) -> None:
        self._on_error = on_error
        self._tasks: dict[str, WorkTask] = {}
        self._callbacks: dict[str, Callable[[object], None]] = {}
        self._failure_callbacks: dict[str, Callable[[str], None]] = {}
        self._settled_callbacks: dict[str, Callable[[], None]] = {}
        self._task_lanes: dict[str, DesktopWorkLane] = {}
        self._cancellations: dict[str, tuple[threading.Event, Callable[[], None] | None]] = {}
        self._lock = threading.RLock()
        self._shutdown_requested = False
        available = max(2, QThreadPool.globalInstance().maxThreadCount())
        self._pools = {
            DesktopWorkLane.CONFIG: _pool(1),
            DesktopWorkLane.PROBE: _pool(max(2, min(4, available))),
            DesktopWorkLane.IO: _pool(max(1, min(2, available // 2))),
        }

    def is_running(self, token: str) -> bool:
        with self._lock:
            return token in self._tasks

    def start(
        self,
        token: str,
        work: Any,
        callback: Callable[[object], None],
        *,
        lane: DesktopWorkLane = DesktopWorkLane.PROBE,
        cancel: Callable[[], None] | None = None,
        deadline_seconds: float | None = None,
        settled: Callable[[], None] | None = None,
        failed: Callable[[str], None] | None = None,
    ) -> None:
        cancellation = threading.Event()
        deadline_at = (
            time.monotonic() + deadline_seconds
            if deadline_seconds is not None
            else None
        )

        def bounded_work() -> object:
            if deadline_at is not None and time.monotonic() >= deadline_at:
                raise TimeoutError("desktop_task_deadline_expired")
            result = work()
            if deadline_at is not None and time.monotonic() >= deadline_at:
                raise TimeoutError("desktop_task_deadline_expired")
            return result

        task = WorkTask(token, bounded_work, cancelled=cancellation)
        with self._lock:
            if self._shutdown_requested:
                raise DesktopTaskRunnerShuttingDownError(
                    "Desktop task runner is shutting down."
                )
            if token in self._tasks or token in self._callbacks:
                raise DesktopTaskTokenBusyError(
                    f"Desktop task token is already running: {token}"
                )
            self._tasks[token] = task
            self._callbacks[token] = callback
            if failed is not None:
                self._failure_callbacks[token] = failed
            if settled is not None:
                self._settled_callbacks[token] = settled
            self._task_lanes[token] = lane
            self._cancellations[token] = (cancellation, cancel)
        try:
            task.signals.completed.connect(self._handle_completed)
            self._pools[lane].start(task)
        except Exception:
            with self._lock:
                if self._tasks.get(token) is task:
                    self._tasks.pop(token, None)
                    self._callbacks.pop(token, None)
                    self._failure_callbacks.pop(token, None)
                    self._settled_callbacks.pop(token, None)
                    self._task_lanes.pop(token, None)
                    self._cancellations.pop(token, None)
            raise

    def cancel(self, token: str) -> bool:
        with self._lock:
            owned = self._cancellations.get(token)
        if owned is None:
            return False
        event, callback = owned
        if event.is_set():
            return True
        event.set()
        with self._lock:
            current = self._cancellations.get(token)
            if current is owned:
                self._cancellations[token] = (event, None)
        if callback is not None:
            try:
                callback()
            except Exception:
                logger.exception("DESKTOP TASK CANCELLATION FAILED | token=%s", token)
        return True

    def request_shutdown(self) -> None:
        with self._lock:
            self._shutdown_requested = True
            tokens = tuple(self._cancellations)
        for token in tokens:
            self.cancel(token)

    def wait_for_done(self, timeout_ms: int) -> bool:
        deadline = time.monotonic() + max(0, timeout_ms) / 1000
        for lane in (DesktopWorkLane.CONFIG, DesktopWorkLane.PROBE, DesktopWorkLane.IO):
            remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
            if not self._pools[lane].waitForDone(remaining_ms):
                return False
        return True

    def _handle_completed(self, token: str, result: object, error: str) -> None:
        with self._lock:
            task = self._tasks.pop(token, None)
            callback = self._callbacks.pop(token, None)
            failed = self._failure_callbacks.pop(token, None)
            settled = self._settled_callbacks.pop(token, None)
            self._task_lanes.pop(token, None)
            self._cancellations.pop(token, None)
        if task is None:
            logger.warning(
                "IGNORED UNCORRELATED DESKTOP TASK COMPLETION | token=%s",
                token,
            )
            return
        try:
            if error:
                if error != "desktop_task_cancelled":
                    self._report_error(error)
                    if failed is not None:
                        failed(error)
                return
            if callback is not None:
                callback(result)
        except Exception as exc:
            logger.exception(
                "DESKTOP TASK COMPLETION CALLBACK FAILED | token=%s",
                token,
            )
            self._report_error(
                "Desktop task completion failed "
                f"({type(exc).__name__}): {str(exc).strip() or type(exc).__name__}"
            )
        finally:
            if settled is not None:
                try:
                    settled()
                except Exception as exc:
                    logger.exception(
                        "DESKTOP TASK SETTLED CALLBACK FAILED | token=%s",
                        token,
                    )
                    self._report_error(
                        "Desktop task settled callback failed "
                        f"({type(exc).__name__}): "
                        f"{str(exc).strip() or type(exc).__name__}"
                    )

    def _report_error(self, error: str) -> None:
        try:
            self._on_error(error)
        except Exception:
            logger.exception(
                "DESKTOP TASK ERROR REPORTER FAILED | error=%s",
                error,
            )


def _pool(max_threads: int) -> QThreadPool:
    pool = QThreadPool()
    pool.setMaxThreadCount(max_threads)
    return pool
