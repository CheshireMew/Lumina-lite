from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from lumina_lite.companion.execution_lifecycle import ExecutionLifecycle
from lumina_lite.subprocess_environment import terminate_external_process

CLI_STREAM_QUEUE_LINES = 64
CLI_STREAM_LINE_CHARS = 256 * 1024


class StreamQueue(queue.Queue[tuple[str, str | None]]):
    def __init__(self, stream_name: str) -> None:
        super().__init__(maxsize=CLI_STREAM_QUEUE_LINES)
        self.stream_name = stream_name
        self._dropped_chars = 0
        self._drop_lock = threading.Lock()

    def put_line(self, line: str | None) -> None:
        item = (self.stream_name, line)
        while True:
            try:
                self.put_nowait(item)
                return
            except queue.Full:
                # Keep the newest bounded tail. Protocols place permission and
                # terminal result records after progress output, so dropping
                # the incoming line can turn a successful child into a false
                # failure.
                try:
                    _stream, dropped = self.get_nowait()
                except queue.Empty:
                    continue
                if dropped is not None:
                    self.record_omitted(len(dropped))

    def record_omitted(self, character_count: int) -> None:
        if character_count <= 0:
            return
        with self._drop_lock:
            self._dropped_chars += character_count

    def take_omitted(self) -> int:
        with self._drop_lock:
            omitted = self._dropped_chars
            self._dropped_chars = 0
        return omitted


@dataclass
class CliProcessSession:
    process: subprocess.Popen[str]
    stdout_queue: StreamQueue
    stderr_queue: StreamQueue
    stdout_thread: threading.Thread
    stderr_thread: threading.Thread
    deadline: float
    lifecycle: ExecutionLifecycle

    def finish(
        self,
        *,
        close_input: bool = False,
        wait_seconds: float | None = None,
    ) -> None:
        if close_input:
            close_process_input(self.process)
        if wait_seconds is not None and self.process.poll() is None:
            try:
                self.process.wait(timeout=wait_seconds)
            except subprocess.TimeoutExpired:
                terminate_external_process(self.process)
        self.stdout_thread.join(timeout=1)
        self.stderr_thread.join(timeout=1)
        self.lifecycle.release_process(self.process)


def start_cli_process(
    lifecycle: ExecutionLifecycle,
    execution_token: int,
    command: list[str],
    *,
    cwd: str | Path,
    env: dict[str, str],
    timeout_seconds: float,
) -> CliProcessSession | None:
    process = lifecycle.start_process(
        execution_token,
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if process is None:
        return None
    stdout_queue = StreamQueue("stdout")
    stderr_queue = StreamQueue("stderr")
    return CliProcessSession(
        process=process,
        stdout_queue=stdout_queue,
        stderr_queue=stderr_queue,
        stdout_thread=_start_stream_reader(process.stdout, stdout_queue),
        stderr_thread=_start_stream_reader(process.stderr, stderr_queue),
        deadline=time.monotonic() + timeout_seconds,
        lifecycle=lifecycle,
    )


def close_process_input(process: subprocess.Popen[Any]) -> None:
    stream = process.stdin
    if stream is None or stream.closed:
        return
    try:
        stream.close()
    except OSError:
        return


def write_process_input(
    process: subprocess.Popen[str],
    payload: str,
    *,
    protocol: str,
) -> None:
    stream = process.stdin
    if stream is None or stream.closed:
        raise RuntimeError(f"{protocol} stdin is closed.")
    stream.write(payload)
    stream.flush()


def write_json_process_message(
    process: subprocess.Popen[str],
    message: dict[str, Any],
    *,
    protocol: str,
) -> None:
    write_process_input(
        process,
        json.dumps(message, ensure_ascii=False) + "\n",
        protocol=protocol,
    )


def _start_stream_reader(
    stream: IO[Any] | None,
    line_queue: StreamQueue,
) -> threading.Thread:
    def read_stream() -> None:
        if stream is None:
            line_queue.put_line(None)
            return
        try:
            while True:
                line = stream.readline(CLI_STREAM_LINE_CHARS + 1)
                if not line:
                    break
                if len(line) > CLI_STREAM_LINE_CHARS:
                    omitted = len(line)
                    while line and not line.endswith(("\r", "\n")):
                        line = stream.readline(CLI_STREAM_LINE_CHARS + 1)
                        omitted += len(line)
                    line_queue.record_omitted(omitted)
                    continue
                line_queue.put_line(line.rstrip("\r\n"))
        finally:
            line_queue.put_line(None)

    thread = threading.Thread(target=read_stream, daemon=True)
    thread.start()
    return thread
