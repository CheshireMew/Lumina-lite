from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QThreadPool

from lumina_lite.desktop.workers import WorkTask

logger = logging.getLogger("lumina_lite.desktop.task_runner")


class DesktopTaskTokenBusyError(RuntimeError):
    pass


class DesktopTaskRunnerShuttingDownError(RuntimeError):
    pass


class DesktopTaskRunner:
    """Owns short-lived thread-pool work and completion correlation."""

    def __init__(self, on_error: Callable[[str], None]) -> None:
        self._on_error = on_error
        self._tasks: dict[str, WorkTask] = {}
        self._callbacks: dict[str, Callable[[object], None]] = {}
        self._lock = threading.RLock()
        self._shutdown_requested = False
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(max(2, min(8, QThreadPool.globalInstance().maxThreadCount())))

    def is_running(self, token: str) -> bool:
        with self._lock:
            return token in self._tasks

    def start(
        self,
        token: str,
        work: Any,
        callback: Callable[[object], None],
    ) -> None:
        task = WorkTask(token, work)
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
        try:
            task.signals.completed.connect(self._handle_completed)
            self._pool.start(task)
        except Exception:
            with self._lock:
                if self._tasks.get(token) is task:
                    self._tasks.pop(token, None)
                    self._callbacks.pop(token, None)
            raise

    def request_shutdown(self) -> None:
        with self._lock:
            self._shutdown_requested = True

    def wait_for_done(self, timeout_ms: int) -> bool:
        return self._pool.waitForDone(timeout_ms)

    def _handle_completed(self, token: str, result: object, error: str) -> None:
        with self._lock:
            task = self._tasks.pop(token, None)
            callback = self._callbacks.pop(token, None)
        if task is None:
            logger.warning(
                "IGNORED UNCORRELATED DESKTOP TASK COMPLETION | token=%s",
                token,
            )
            return
        if error:
            self._report_error(error)
            return
        if callback is not None:
            try:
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

    def _report_error(self, error: str) -> None:
        try:
            self._on_error(error)
        except Exception:
            logger.exception(
                "DESKTOP TASK ERROR REPORTER FAILED | error=%s",
                error,
            )
