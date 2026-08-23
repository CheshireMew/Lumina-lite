from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from lumina_lite.companion.agent_cli_transport import (
    CliProcessMonitor,
    CliStreamRouter,
    run_line_cli_process,
)
from lumina_lite.companion.agent_models import (
    AgentExecutionRequest,
    CliPermissionQuestion,
    CliProcessResult,
    CliRunState,
)
from lumina_lite.companion.agent_permissions import CliPermissionCoordinator
from lumina_lite.companion.agent_process import CliProcessSession
from lumina_lite.companion.execution_lifecycle import ExecutionLifecycle


class CliProcessAdapter:
    """Owns line-process transport wiring; engine subclasses own protocol hooks."""

    def __init__(
        self,
        *,
        engine: str,
        workspace_root: Path,
        timeout_seconds: float,
        lifecycle: ExecutionLifecycle,
        permissions: CliPermissionCoordinator,
        stream_router: CliStreamRouter,
        environment: Callable[[], dict[str, str]],
        input_payload: Callable[[str, list[str], AgentExecutionRequest], str],
        keep_stdin_open: Callable[[list[str]], bool],
        handle_json: Callable[[dict[str, object], CliRunState], None],
        permission_payload: Callable[
            [str, list[str], CliPermissionQuestion],
            str,
        ],
        mark_cancelled: Callable[[CliRunState], None],
    ) -> None:
        self._engine = engine
        self._workspace_root = workspace_root
        self._timeout_seconds = timeout_seconds
        self._lifecycle = lifecycle
        self._permissions = permissions
        self._stream_router = stream_router
        self._environment = environment
        self._input_payload = input_payload
        self._keep_stdin_open = keep_stdin_open
        self._handle_json = handle_json
        self._permission_payload = permission_payload
        self._mark_cancelled = mark_cancelled

    def run(
        self,
        command: list[str],
        prompt: str,
        *,
        request: AgentExecutionRequest,
        execution_token: int,
    ) -> CliProcessResult:
        payload = self._input_payload(prompt, command, request)
        return run_line_cli_process(
            lifecycle=self._lifecycle,
            execution_token=execution_token,
            engine=self._engine,
            command=command,
            prompt=prompt,
            payload=payload,
            workspace_root=self._workspace_root,
            environment=self._environment(),
            timeout_seconds=self._timeout_seconds,
            keep_stdin_open=self._keep_stdin_open(command),
            permissions=self._permissions,
            execution_cancelled=lambda: self._lifecycle.is_cancelled(execution_token),
            mark_cancelled=self._mark_cancelled,
            stream_router=self._stream_router,
            handle_json=self._handle_json,
            permission_payload=lambda answer, question: self._permission_payload(
                answer,
                command,
                question,
            ),
        )

    def monitor(
        self,
        session: CliProcessSession,
        state: CliRunState,
        command: list[str],
        *,
        execution_token: int,
        protocol: str,
    ) -> CliProcessMonitor:
        return CliProcessMonitor(
            session=session,
            state=state,
            command=command,
            timeout_seconds=self._timeout_seconds,
            protocol=protocol,
            permissions=self._permissions,
            execution_cancelled=lambda: self._lifecycle.is_cancelled(execution_token),
            mark_cancelled=self._mark_cancelled,
            stream_router=self._stream_router,
            handle_json=self._handle_json,
            permission_payload=lambda answer, question: self._permission_payload(
                answer,
                command,
                question,
            ),
        )
