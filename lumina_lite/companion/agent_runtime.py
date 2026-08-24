from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.companion.agent_backend_claude import ClaudeCodeBackend
from lumina_lite.companion.agent_backend_codex import CodexCliBackend
from lumina_lite.companion.agent_backend_grok import GrokBuildBackend
from lumina_lite.companion.agent_backend_lumina import (
    LUMINA_CLI_ENGINE,
    LuminaCliBackend,
)
from lumina_lite.companion.agent_cli_protocol import (
    CLAUDE_CODE_ENGINE,
    CODEX_CLI_ENGINE,
    normalize_cli_id,
)
from lumina_lite.companion.agent_models import AgentBackend, AgentExecutionRequest
from lumina_lite.companion.agent_results import AgentTaskResult
from lumina_lite.config.models import CliProviderConfig
from lumina_lite.contracts.events import EventBus


class AgentRuntimeService:
    def __init__(
        self,
        *,
        cli_id: str,
        events: EventBus,
        workspace_root: str | Path,
        state_root: str | Path,
        allow_shell: bool,
        command_timeout_seconds: float,
        cli_config: CliProviderConfig | None = None,
        auth_mode: str = "api",
        permission_mode: str = "plan",
    ) -> None:
        self._allow_shell = bool(allow_shell)
        self._permission_mode = str(permission_mode or "plan").strip().lower()
        self._backend = build_agent_backend(
            cli_id=cli_id,
            events=events,
            workspace_root=workspace_root,
            state_root=state_root,
            allow_shell=allow_shell,
            command_timeout_seconds=command_timeout_seconds,
            cli_config=cli_config,
            auth_mode=auth_mode,
            permission_mode=permission_mode,
        )

    @property
    def engine(self) -> str:
        return self._backend.engine

    @property
    def workspace_root(self) -> Path:
        return self._backend.workspace_root

    @property
    def state_root(self) -> Path:
        return self._backend.state_root

    @property
    def permission_mode(self) -> str:
        return self._permission_mode

    @property
    def shell_enabled(self) -> bool:
        return self._allow_shell and self._permission_mode != "plan"

    @property
    def backend(self) -> AgentBackend:
        return self._backend

    @property
    def owns_task_truth(self) -> bool:
        return self._backend.owns_task_truth

    def available_tools(self) -> list[str]:
        return self._backend.available_tools()

    def prepare_execution(self) -> int:
        return self._backend.prepare_execution()

    def is_execution_cancelled(self, execution_token: int) -> bool:
        return self._backend.is_execution_cancelled(execution_token)

    def run(
        self,
        request: AgentExecutionRequest,
        *,
        execution_token: int | None = None,
    ) -> AgentTaskResult:
        token = self.prepare_execution() if execution_token is None else execution_token
        return self._backend.run(request, execution_token=token)

    def answer_permission(self, question_id: str, answer: str) -> bool:
        return self._backend.answer_permission(question_id, answer)

    def cancel(self) -> bool:
        return self._backend.cancel()

    def capability_status(self) -> dict[str, object]:
        return self._backend.capability_status()

    def extension_catalog(self) -> dict[str, object]:
        return self._backend.extension_catalog()

    def account_status(self) -> AgentAccountStatus:
        return self._backend.account_status()

    def login_account(
        self,
        on_status: Callable[[AgentAccountStatus], None] | None = None,
    ) -> AgentAccountStatus:
        return self._backend.login_account(on_status)

    def cancel_account_login(self) -> None:
        self._backend.cancel_account_login()


def build_agent_backend(
    *,
    cli_id: str,
    events: EventBus,
    workspace_root: str | Path,
    state_root: str | Path,
    allow_shell: bool,
    command_timeout_seconds: float,
    cli_config: CliProviderConfig | None = None,
    auth_mode: str = "api",
    permission_mode: str = "plan",
) -> AgentBackend:
    normalized = normalize_cli_id(cli_id)
    if normalized == LUMINA_CLI_ENGINE:
        return LuminaCliBackend(
            events=events,
            workspace_root=workspace_root,
            state_root=state_root,
            allow_shell=allow_shell,
            timeout_seconds=command_timeout_seconds,
            cli_config=cli_config,
            auth_mode=auth_mode,
            permission_mode=permission_mode,
        )
    if normalized == CLAUDE_CODE_ENGINE:
        return ClaudeCodeBackend(
            events=events,
            workspace_root=workspace_root,
            state_root=state_root,
            allow_shell=allow_shell,
            timeout_seconds=command_timeout_seconds,
            cli_config=cli_config,
            auth_mode=auth_mode,
            permission_mode=permission_mode,
        )
    if normalized == CODEX_CLI_ENGINE:
        return CodexCliBackend(
            events=events,
            workspace_root=workspace_root,
            state_root=state_root,
            allow_shell=allow_shell,
            timeout_seconds=command_timeout_seconds,
            cli_config=cli_config,
            auth_mode=auth_mode,
            permission_mode=permission_mode,
        )
    return GrokBuildBackend(
        events=events,
        workspace_root=workspace_root,
        state_root=state_root,
        allow_shell=allow_shell,
        timeout_seconds=command_timeout_seconds,
        cli_config=cli_config,
        auth_mode=auth_mode,
        permission_mode=permission_mode,
    )
