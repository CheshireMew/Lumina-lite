from __future__ import annotations

import json
import logging
import queue
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from lumina_lite.companion.agent_cli_protocol import (
    CLI_LINE_TIMEOUT_SECONDS,
    _collect_cli_metadata,
    _detect_cli_permission_question,
    _diagnostic_process_environment,
    _generic_json_text,
    _json_message_reports_error,
    _message_error_text,
    _redact_command_display,
)
from lumina_lite.companion.agent_models import (
    CliPermissionQuestion,
    CliProcessResult,
    CliRunState,
    limit_cli_output,
)
from lumina_lite.companion.agent_permissions import CliPermissionCoordinator
from lumina_lite.companion.agent_process import (
    CliProcessSession,
    StreamQueue,
    close_process_input,
    start_cli_process,
    write_process_input,
)
from lumina_lite.companion.execution_lifecycle import ExecutionLifecycle
from lumina_lite.contracts.events import EventBus, EventType
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads
from lumina_lite.observability import current_observability_context
from lumina_lite.subprocess_environment import (
    platform_process_command,
    terminate_external_process,
)

logger = logging.getLogger("lumina_lite.agent.transport")
T = TypeVar("T")


class CliStreamRouter:
    """Turns process stream lines into bounded state and runtime events."""

    def __init__(self, *, engine: str, events: EventBus) -> None:
        self._engine = engine
        self._events = events

    def drain(
        self,
        lines: "queue.Queue[tuple[str, str | None]]",
        state: CliRunState,
        handle_json: Callable[[dict[str, Any], CliRunState], None],
    ) -> None:
        while True:
            try:
                stream, line = lines.get_nowait()
            except queue.Empty:
                break
            if line is None:
                continue
            if stream == "stderr":
                state.append_error(line)
                self._events.publish(
                    EventType.AGENT_CLI_ERROR_DELTA,
                    self.event_payload(delta=limit_cli_output(line, limit=4000)),
                )
                continue
            self._handle_stdout_line(line, state, handle_json)
        if isinstance(lines, StreamQueue):
            omitted = lines.take_omitted()
            if lines.stream_name == "stderr":
                state.error_omitted += omitted
            else:
                state.output_omitted += omitted

    def handle_generic_json(
        self,
        message: dict[str, Any],
        state: CliRunState,
    ) -> None:
        question = _detect_cli_permission_question(message)
        if question is not None:
            state.permission_question = question
            return
        if _json_message_reports_error(message):
            state.set_cli_error(_message_error_text(message))
            return
        for text in _generic_json_text(message):
            state.append_output(text)
            self.publish_output(text)

    def publish_output(self, delta: str) -> None:
        self._events.publish(
            EventType.AGENT_CLI_OUTPUT_DELTA,
            self.event_payload(delta=delta),
        )

    def event_payload(self, **payload: Any) -> dict[str, Any]:
        return {
            "task_id": current_observability_context().task_id,
            "engine": self._engine,
            **payload,
        }

    def _handle_stdout_line(
        self,
        line: str,
        state: CliRunState,
        handle_json: Callable[[dict[str, Any], CliRunState], None],
    ) -> None:
        trimmed = line.strip()
        if not trimmed:
            return
        try:
            message = strict_json_loads(trimmed)
        except JsonDocumentError as exc:
            if (
                exc.reason_code
                in {
                    "duplicate_key",
                    "nesting_too_deep",
                    "nonfinite_number",
                }
                and trimmed.startswith(("{", "["))
            ):
                state.set_cli_error(
                    "CLI JSON message exceeded the nesting limit."
                    if exc.reason_code == "nesting_too_deep"
                    else f"CLI JSON message was rejected: {exc}."
                )
                return
            self._append_plain_output(trimmed, state)
            return
        if not isinstance(message, dict):
            self._append_plain_output(trimmed, state)
            return
        state.saw_json = True
        _collect_cli_metadata(message, state)
        self._events.publish(
            EventType.AGENT_CLI_JSON,
            self.event_payload(message=message),
        )
        handle_json(message, state)

    def _append_plain_output(self, text: str, state: CliRunState) -> None:
        state.append_output(text)
        self.publish_output(limit_cli_output(text, limit=4000))
class CliProcessMonitor:
    """Owns the single polling loop used by line, JSON-RPC, and ACP transports."""

    def __init__(
        self,
        *,
        session: CliProcessSession,
        state: CliRunState,
        command: list[str],
        timeout_seconds: float,
        protocol: str,
        permissions: CliPermissionCoordinator,
        execution_cancelled: Callable[[], bool],
        mark_cancelled: Callable[[CliRunState], None],
        stream_router: CliStreamRouter,
        handle_json: Callable[[dict[str, Any], CliRunState], None],
        permission_payload: Callable[[str, CliPermissionQuestion], str],
    ) -> None:
        self.session = session
        self.state = state
        self.command = command
        self.timeout_seconds = timeout_seconds
        self.protocol = protocol
        self._permissions = permissions
        self._execution_cancelled = execution_cancelled
        self._mark_cancelled = mark_cancelled
        self._stream_router = stream_router
        self._handle_json = handle_json
        self._permission_payload = permission_payload

    @property
    def process(self) -> subprocess.Popen[Any]:
        return self.session.process

    @property
    def deadline(self) -> float:
        return self.session.deadline

    def drain_all(self) -> None:
        self.drain_stream(self.session.stdout_queue, self.state)
        self.drain_stream(self.session.stderr_queue, self.state)

    def drain_stream(
        self,
        lines: "queue.Queue[tuple[str, str | None]]",
        state: CliRunState,
    ) -> None:
        self._stream_router.drain(lines, state, self._handle_json)

    def wait_for_value(
        self,
        read_value: Callable[[], T | None],
        *,
        exit_error: str,
        timeout_command: list[str] | None = None,
    ) -> T:
        result = self._poll(
            read_value,
            exit_error=exit_error,
            timeout_command=timeout_command,
            raise_on_exit=True,
            raise_on_cancel=True,
            raise_on_permission_failure=True,
        )
        if result is None:
            raise RuntimeError(
                f"{self.protocol} monitor completed without the requested value."
            )
        return result

    def run_until_exit(self, *, close_input_on_result: bool) -> None:
        stdin_open = bool(self.process.stdin is not None and not self.process.stdin.closed)

        def process_finished() -> bool | None:
            nonlocal stdin_open
            if (
                close_input_on_result
                and self.state.saw_result
                and stdin_open
                and self.process.stdin is not None
            ):
                close_process_input(self.process)
                stdin_open = False
            return True if self.process.poll() is not None else None

        self._poll(
            process_finished,
            exit_error="",
            raise_on_exit=False,
            raise_on_cancel=False,
            raise_on_permission_failure=False,
            terminate_on_stop=True,
        )

    def wait_until(self, predicate: Callable[[], bool]) -> bool:
        """Wait for a protocol terminal state without duplicating a polling loop."""
        result = self._poll(
            lambda: True if predicate() else None,
            exit_error="",
            raise_on_exit=False,
            raise_on_cancel=False,
            raise_on_permission_failure=False,
        )
        return bool(result)

    def _poll(
        self,
        read_value: Callable[[], T | None],
        *,
        exit_error: str,
        timeout_command: list[str] | None = None,
        raise_on_exit: bool,
        raise_on_cancel: bool,
        raise_on_permission_failure: bool,
        terminate_on_stop: bool = False,
    ) -> T | None:
        while True:
            self.drain_all()
            value = read_value()
            if value is not None:
                return value
            if self.state.permission_question is not None and not self._resolve_permission():
                if terminate_on_stop:
                    terminate_external_process(self.process)
                if raise_on_permission_failure:
                    raise RuntimeError(
                        self.state.cli_reported_error
                        or f"{self.protocol} permission answer failed."
                    )
                return None
            if self._execution_cancelled():
                if terminate_on_stop:
                    terminate_external_process(self.process)
                self._mark_cancelled(self.state)
                if raise_on_cancel:
                    raise RuntimeError(f"{self.protocol} was interrupted.")
                return None
            if self.process.poll() is not None:
                if raise_on_exit:
                    raise RuntimeError(self.state.error or exit_error)
                return None
            if time.monotonic() > self.deadline:
                if terminate_on_stop:
                    terminate_external_process(self.process)
                raise subprocess.TimeoutExpired(
                    timeout_command or self.command,
                    self.timeout_seconds,
                )
            time.sleep(CLI_LINE_TIMEOUT_SECONDS)

    def _resolve_permission(self) -> bool:
        question = self.state.permission_question
        if question is None:
            return True
        self.state.permission_question = None
        answer = self._permissions.resolve_answer(
            question=question,
            deadline=self.deadline,
            stdout_queue=self.session.stdout_queue,
            stderr_queue=self.session.stderr_queue,
            state=self.state,
            proc=self.process,
            execution_cancelled=self._execution_cancelled,
            drain_stream=self.drain_stream,
        )
        if self._execution_cancelled():
            terminate_external_process(self.process)
            self._mark_cancelled(self.state)
            return False
        if not answer:
            self.state.permission_timeout = True
            self.state.set_cli_error(
                f"Permission answer timed out: {question.text}"
            )
            return False
        if self.process.stdin is None or self.process.stdin.closed:
            self.state.set_cli_error(
                f"CLI stdin closed before permission answer: {question.text}"
            )
            return False
        try:
            write_process_input(
                self.process,
                self._permission_payload(answer, question),
                protocol=self.protocol,
            )
        except OSError:
            if not self._execution_cancelled():
                raise
            terminate_external_process(self.process)
            self._mark_cancelled(self.state)
            return False
        return True


def run_line_cli_process(
    *,
    lifecycle: ExecutionLifecycle,
    execution_token: int,
    engine: str,
    command: list[str],
    prompt: str,
    payload: str,
    workspace_root: Path,
    environment: dict[str, str],
    timeout_seconds: float,
    keep_stdin_open: bool,
    permissions: CliPermissionCoordinator,
    execution_cancelled: Callable[[], bool],
    mark_cancelled: Callable[[CliRunState], None],
    stream_router: CliStreamRouter,
    handle_json: Callable[[dict[str, Any], CliRunState], None],
    permission_payload: Callable[[str, CliPermissionQuestion], str],
) -> CliProcessResult:
    state = CliRunState()
    started_at = time.perf_counter()
    _log_request(engine, command, prompt, workspace_root, environment)
    session = start_cli_process(
        lifecycle,
        execution_token,
        platform_process_command(command),
        cwd=workspace_root,
        env=environment,
        timeout_seconds=timeout_seconds,
    )
    if session is None:
        mark_cancelled(state)
        return CliProcessResult(return_code=-1, state=state)
    monitor = CliProcessMonitor(
        session=session,
        state=state,
        command=command,
        timeout_seconds=timeout_seconds,
        protocol=engine,
        permissions=permissions,
        execution_cancelled=execution_cancelled,
        mark_cancelled=mark_cancelled,
        stream_router=stream_router,
        handle_json=handle_json,
        permission_payload=permission_payload,
    )
    try:
        if execution_cancelled():
            terminate_external_process(monitor.process)
            mark_cancelled(state)
        if not state.cancelled and monitor.process.stdin is not None:
            try:
                write_process_input(monitor.process, payload, protocol=engine)
            except OSError:
                if not execution_cancelled():
                    raise
                terminate_external_process(monitor.process)
                mark_cancelled(state)
            if not keep_stdin_open:
                close_process_input(monitor.process)
        monitor.run_until_exit(close_input_on_result=keep_stdin_open)
    except Exception:
        if monitor.process.poll() is None:
            terminate_external_process(monitor.process)
        logger.exception(
            "AGENT CLI FAILED | engine=%s | duration=%.3fs",
            engine,
            time.perf_counter() - started_at,
        )
        raise
    finally:
        session.finish()
    monitor.drain_all()
    result = CliProcessResult(
        return_code=(
            monitor.process.returncode
            if monitor.process.returncode is not None
            else -1
        ),
        state=state,
        permission_question=state.permission_question,
    )
    _log_response(engine, result, started_at)
    return result


def _log_request(
    engine: str,
    command: list[str],
    prompt: str,
    workspace_root: Path,
    environment: dict[str, str],
) -> None:
    logger.info("AGENT CLI REQUEST | engine=%s | workspace=%s", engine, workspace_root)
    logger.debug(
        "AGENT CLI REQUEST DETAIL | engine=%s | workspace=%s\n"
        "----- AGENT CLI COMMAND BEGIN -----\n%s\n----- AGENT CLI COMMAND END -----\n"
        "----- AGENT CLI ENVIRONMENT BEGIN -----\n%s\n----- AGENT CLI ENVIRONMENT END -----\n"
        "----- AGENT CLI PROMPT BEGIN -----\n%s\n----- AGENT CLI PROMPT END -----",
        engine,
        workspace_root,
        json.dumps(_redact_command_display(command), ensure_ascii=False, indent=2),
        json.dumps(
            _diagnostic_process_environment(environment),
            ensure_ascii=False,
            indent=2,
        ),
        prompt,
    )


def _log_response(
    engine: str,
    result: CliProcessResult,
    started_at: float,
) -> None:
    state = result.state
    logger.info(
        "AGENT CLI RESPONSE | engine=%s | exit_code=%s | cancelled=%s | "
        "duration=%.3fs | reported_models=%s | usage=%s",
        engine,
        result.return_code,
        state.cancelled,
        time.perf_counter() - started_at,
        ",".join(state.reported_models) or "unknown",
        json.dumps(state.usage_records, ensure_ascii=False, default=str),
    )
    logger.debug(
        "AGENT CLI RESPONSE DETAIL | engine=%s\n"
        "----- AGENT CLI OUTPUT BEGIN -----\n%s\n----- AGENT CLI OUTPUT END -----\n"
        "----- AGENT CLI ERROR BEGIN -----\n%s\n----- AGENT CLI ERROR END -----",
        engine,
        state.output,
        state.error,
    )
