from __future__ import annotations

import os
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence

from lumina_lite.subprocess_environment import (
    start_external_process,
    terminate_external_process,
)


class ExecutionLifecycle:
    """Owns cancellation tokens and the single active child process for one executor."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._generation = 0
        self._prepared_token: int | None = None
        self._active_process: subprocess.Popen[Any] | None = None

    def prepare(self) -> int:
        with self._lock:
            self._generation += 1
            self._prepared_token = self._generation
            return self._generation

    def finish(self, token: int) -> None:
        with self._lock:
            if self._prepared_token == token:
                self._prepared_token = None

    def is_cancelled(self, token: int) -> bool:
        with self._lock:
            return token != self._generation

    @contextmanager
    def guard(self, token: int) -> Iterator[bool]:
        self._lock.acquire()
        try:
            yield token == self._generation
        finally:
            self._lock.release()

    def start_process(
        self,
        token: int,
        command: Sequence[str],
        *,
        cwd: str | Path,
        env: dict[str, str] | None = None,
        stdin: int | None = None,
        stdout: int | None = None,
        stderr: int | None = None,
    ) -> subprocess.Popen[str] | None:
        options: dict[str, Any] = {
            "cwd": cwd,
            "env": env,
            "stdin": stdin,
            "stdout": stdout,
            "stderr": stderr,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if os.name == "nt":
            options["creationflags"] = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        else:
            options["start_new_session"] = True
        with self._lock:
            if token != self._generation:
                return None
            options.pop("env", None)
            process = start_external_process(
                command,
                env=env,
                **options,
            )
            self._active_process = process
            return process

    def release_process(self, process: subprocess.Popen[Any]) -> None:
        with self._lock:
            if self._active_process is process:
                self._active_process = None

    def cancel(self) -> bool:
        with self._lock:
            had_prepared_execution = self._prepared_token is not None
            self._generation += 1
            self._prepared_token = None
            process = self._active_process
        if process is None or process.poll() is not None:
            return had_prepared_execution
        terminate_external_process(process)
        return True
