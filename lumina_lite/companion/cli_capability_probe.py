from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from lumina_lite.subprocess_environment import (
    start_external_process,
    terminate_external_process,
)


class JsonRpcProcessProbe:
    """Short-lived JSON-RPC handshake used by capability detection."""

    def __init__(
        self,
        command: list[str],
        *,
        cwd: str | Path,
        env: dict[str, str],
        timeout_seconds: float = 5.0,
    ) -> None:
        self._deadline = time.monotonic() + max(
            0.5,
            float(timeout_seconds),
        )
        self._stdout: queue.Queue[str | None] = queue.Queue(maxsize=128)
        self._stderr: list[str] = []
        self._process = start_external_process(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._stdout_thread = threading.Thread(
            target=self._read_stdout,
            name="CliCapabilityProbeStdout",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._read_stderr,
            name="CliCapabilityProbeStderr",
            daemon=True,
        )
        self._stdout_thread.start()
        self._stderr_thread.start()

    def request(
        self,
        method: str,
        params: dict[str, object] | None = None,
    ) -> dict[str, Any]:
        request_id = f"probe-{uuid4().hex}"
        self._write(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params or {},
            }
        )
        while time.monotonic() < self._deadline:
            if self._process.poll() is not None and self._stdout.empty():
                raise RuntimeError(
                    self.detail
                    or f"CLI exited during capability probe: {method}"
                )
            try:
                line = self._stdout.get(timeout=0.05)
            except queue.Empty:
                continue
            if line is None:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            if str(message.get("id")) != request_id:
                continue
            error = message.get("error")
            if isinstance(error, dict):
                raise RuntimeError(
                    str(error.get("message") or f"{method} failed")
                )
            return message
        raise RuntimeError(f"CLI capability probe timed out: {method}")

    def notify(
        self,
        method: str,
        params: dict[str, object] | None = None,
    ) -> None:
        self._write(
            {
                "jsonrpc": "2.0",
                "method": method,
                "params": params or {},
            }
        )

    @property
    def detail(self) -> str:
        return "\n".join(self._stderr)[-4_000:].strip()

    def close(self) -> None:
        if self._process.poll() is None:
            terminate_external_process(self._process)
        self._stdout_thread.join(timeout=0.5)
        self._stderr_thread.join(timeout=0.5)

    def __enter__(self) -> JsonRpcProcessProbe:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _write(self, message: dict[str, object]) -> None:
        stream = self._process.stdin
        if stream is None or stream.closed:
            raise RuntimeError(
                self.detail or "CLI capability probe stdin is closed."
            )
        stream.write(
            json.dumps(message, ensure_ascii=False, separators=(",", ":"))
            + "\n"
        )
        stream.flush()

    def _read_stdout(self) -> None:
        stream = self._process.stdout
        if stream is None:
            return
        for line in stream:
            try:
                self._stdout.put_nowait(line)
            except queue.Full:
                try:
                    self._stdout.get_nowait()
                except queue.Empty:
                    pass
                self._stdout.put_nowait(line)
        try:
            self._stdout.put_nowait(None)
        except queue.Full:
            pass

    def _read_stderr(self) -> None:
        stream = self._process.stderr
        if stream is None:
            return
        for line in stream:
            self._stderr.append(line.rstrip())
            if len(self._stderr) > 100:
                del self._stderr[:50]
