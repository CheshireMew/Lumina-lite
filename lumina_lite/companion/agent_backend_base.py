from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from lumina_lite.companion.action_executor import (
    ActionResult,
    parse_positive_finite_timeout,
)
from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.companion.agent_account_session import CliAccountSession
from lumina_lite.companion.agent_capability_probe import CliCapabilityProbe
from lumina_lite.companion.agent_cli_protocol import (
    _external_cli_prompt,
    _looks_like_session_lock,
    _normalize_permission_mode,
)
from lumina_lite.companion.agent_cli_result import action_result_from_cli_process
from lumina_lite.companion.agent_cli_transport import (
    CliProcessMonitor,
    CliStreamRouter,
)
from lumina_lite.companion.agent_command_resolver import CliCommandResolver
from lumina_lite.companion.agent_execution_service import AgentExecutionService
from lumina_lite.companion.agent_models import (
    AgentExecutionRequest,
    CliPermissionQuestion,
    CliProcessResult,
    CliRunState,
)
from lumina_lite.companion.agent_permissions import CliPermissionCoordinator
from lumina_lite.companion.agent_process import CliProcessSession
from lumina_lite.companion.agent_process_adapter import CliProcessAdapter
from lumina_lite.companion.agent_results import (
    AgentTaskResult,
    interrupted_task_result,
)
from lumina_lite.companion.agent_task_contract import build_task_plan
from lumina_lite.companion.execution_lifecycle import ExecutionLifecycle
from lumina_lite.config.models import CliProviderConfig
from lumina_lite.contracts.events import EventBus
from lumina_lite.observability import (
    current_observability_context,
    new_trace_id,
    observability_scope,
)


class ExternalCliBackendBase:
    owns_task_truth = False

    """Coordinates an engine adapter with task, transport, and result services."""

    def __init__(
        self,
        *,
        engine: str,
        events: EventBus,
        workspace_root: str | Path,
        state_root: str | Path,
        allow_shell: bool = False,
        timeout_seconds: float,
        cli_config: CliProviderConfig | None = None,
        auth_mode: str = "api",
        permission_mode: str = "plan",
    ) -> None:
        self._engine = engine
        self._events = events
        self._workspace_root = Path(workspace_root).resolve()
        self._state_root = Path(state_root).resolve()
        self._allow_shell = allow_shell
        normalized_timeout = parse_positive_finite_timeout(timeout_seconds)
        if normalized_timeout is None:
            raise ValueError("timeout_seconds must be a finite positive number")
        self._timeout_seconds = normalized_timeout
        normalized_auth_mode = str(auth_mode or "").strip().lower()
        if normalized_auth_mode not in {"account", "api"}:
            raise ValueError("auth_mode must be account or api")
        self._auth_mode = normalized_auth_mode
        self._cli_config = (
            (cli_config or CliProviderConfig())
            if normalized_auth_mode == "api"
            else CliProviderConfig()
        )
        self._cli_session_id = str(uuid4())
        self._permissions = CliPermissionCoordinator(
            engine=engine,
            events=events,
            workspace_root=self._workspace_root,
            allow_shell=allow_shell,
            permission_mode=_normalize_permission_mode(permission_mode),
        )
        self._execution = ExecutionLifecycle()
        self._stream_router = CliStreamRouter(engine=engine, events=events)
        self._command_resolver = CliCommandResolver(
            engine=engine,
            command=lambda: self._command(),
            environment=lambda: self._process_env(),
        )
        self._process_adapter = CliProcessAdapter(
            engine=engine,
            workspace_root=self._workspace_root,
            timeout_seconds=self._timeout_seconds,
            lifecycle=self._execution,
            permissions=self._permissions,
            stream_router=self._stream_router,
            environment=lambda: self._process_env(),
            input_payload=lambda prompt, command, request: self._input_payload(
                prompt,
                command,
                request,
            ),
            keep_stdin_open=lambda command: self._keep_stdin_open(command),
            handle_json=lambda message, state: self._handle_json_message(
                message,
                state,
            ),
            permission_payload=lambda answer, command, question: (
                self._permission_payload(answer, command, question)
            ),
            mark_cancelled=lambda state: self._mark_cli_cancelled(state),
        )
        self._task_execution = AgentExecutionService(
            engine=engine,
            events=events,
            workspace_root=self._workspace_root,
            run_cli=lambda request, token: self._run_cli(
                request,
                execution_token=token,
            ),
            execution_cancelled=self.is_execution_cancelled,
            plan_payload=self._plan_payload,
        )
        self._account_session = CliAccountSession(
            engine=engine,
            auth_mode=normalized_auth_mode,
            state_root=self._state_root,
            resolved_executable=lambda: self._resolved_executable(),
            process_environment=lambda: self._process_env(),
            account_home=lambda: self._account_home(),
            prepare_home=lambda: self._prepare_isolated_home(),
            login_command=lambda executable: self._account_login_command(executable),
            probe_account=lambda executable: self._probe_dedicated_account(executable),
        )
        self._capability_probe = CliCapabilityProbe(
            engine=engine,
            workspace_root=self._workspace_root,
            command=lambda: self._resolved_command(),
            environment=lambda: self._process_env(),
        )

    @property
    def engine(self) -> str:
        return self._engine

    @property
    def workspace_root(self) -> Path:
        return self._workspace_root

    @property
    def state_root(self) -> Path:
        return self._state_root

    def available_tools(self) -> list[str]:
        return [self._engine]

    def answer_permission(self, question_id: str, answer: str) -> bool:
        return self._permissions.answer(question_id, answer)

    def prepare_execution(self) -> int:
        return self._execution.prepare()

    def finish_execution(self, execution_token: int) -> None:
        self._execution.finish(execution_token)

    def is_execution_cancelled(self, execution_token: int) -> bool:
        return self._execution.is_cancelled(execution_token)

    def cancel(self) -> bool:
        return self._execution.cancel()

    def account_status(self) -> AgentAccountStatus:
        return self._account_session.status()

    def login_account(
        self,
        on_status: Callable[[AgentAccountStatus], None] | None = None,
    ) -> AgentAccountStatus:
        return self._account_session.login(on_status)

    def cancel_account_login(self) -> None:
        self._account_session.cancel()

    def capability_status(self) -> dict[str, object]:
        return self._capability_probe.snapshot()

    def extension_catalog(self) -> dict[str, object]:
        return {
            "supported": False,
            "verified": False,
            "reason": "selected_cli_has_no_lumina_extension_registry",
            "items": [],
        }

    def run(
        self,
        request: AgentExecutionRequest,
        *,
        execution_token: int,
    ) -> AgentTaskResult:
        try:
            return self._run_prepared_execution(
                request,
                execution_token=execution_token,
            )
        finally:
            self.finish_execution(execution_token)

    def _run_prepared_execution(
        self,
        request: AgentExecutionRequest,
        *,
        execution_token: int,
    ) -> AgentTaskResult:
        summary = self._summary()
        if self.is_execution_cancelled(execution_token):
            return interrupted_task_result(
                request.goal,
                tool=self._engine,
                summary=summary,
            )
        task_id = request.task_id or f"task_{uuid4().hex[:12]}"
        current_trace = current_observability_context()
        with observability_scope(
            trace_id=current_trace.trace_id or new_trace_id("trace_agent"),
            task_id=task_id,
            operation="agent_task",
        ):
            return self._task_execution.run(
                request,
                summary=summary,
                task_id=task_id,
                execution_token=execution_token,
            )

    def _summary(self) -> str:
        return f"通过 {self._engine} 执行 Agent 任务"

    def _plan_payload(
        self,
        request: AgentExecutionRequest,
        summary: str,
        task_id: str = "",
    ) -> dict[str, object]:
        plan = build_task_plan(
            request.task_brief,
            cli_id=self._engine,
            permission_mode=self._permissions.mode,
        )
        steps = plan.get("steps")
        return {
            **plan,
            "task_id": task_id,
            "goal": request.goal,
            "step_count": len(steps) if isinstance(steps, list) else 0,
            "execution_summary": summary,
        }

    def _run_cli(
        self,
        request: AgentExecutionRequest,
        *,
        execution_token: int,
    ) -> ActionResult:
        command = self._resolved_command()
        summary = self._summary()
        if not command:
            return ActionResult(
                tool=self._engine,
                ok=False,
                error=f"No CLI command configured for agent engine: {self._engine}",
                error_type="config_missing",
                summary=summary,
            )
        with self._execution.guard(execution_token) as current:
            if not current:
                return ActionResult(
                    tool=self._engine,
                    ok=False,
                    error="Agent task was interrupted.",
                    error_type="interrupted",
                    summary=summary,
                )
            if not self._workspace_root.is_dir():
                return ActionResult(
                    tool=self._engine,
                    ok=False,
                    error=(
                        "Authorized workspace does not exist: "
                        f"{self._workspace_root}"
                    ),
                    error_type="not_found",
                    summary=summary,
                )
        prompt = _external_cli_prompt(
            request,
            workspace_root=self._workspace_root,
            permission_mode=self._permissions.mode,
            allow_shell=self._allow_shell,
        )
        try:
            completed = self._run_process(
                command,
                prompt,
                request=request,
                execution_token=execution_token,
            )
            if (
                not self.is_execution_cancelled(execution_token)
                and completed.return_code != 0
                and _looks_like_session_lock(completed.state.error)
            ):
                self._cli_session_id = str(uuid4())
                completed = self._run_process(
                    self._resolved_command(),
                    prompt,
                    request=request,
                    execution_token=execution_token,
                )
        except FileNotFoundError as exc:
            return self._failed_action(summary, exc, "dependency_missing")
        except subprocess.TimeoutExpired as exc:
            return self._failed_action(summary, exc, "timeout")
        except OSError as exc:
            return self._failed_action(summary, exc, "execution_error")
        except RuntimeError as exc:
            return self._failed_action(summary, exc, "cli_error")
        return action_result_from_cli_process(
            completed,
            request=request,
            engine=self._engine,
            summary=summary,
            workspace_root=self._workspace_root,
        )

    def _failed_action(
        self,
        summary: str,
        error: Exception,
        error_type: str,
    ) -> ActionResult:
        return ActionResult(
            tool=self._engine,
            ok=False,
            error=str(error),
            error_type=error_type,
            summary=summary,
        )

    def _resolved_command(self) -> list[str]:
        return self._command_resolver.command()

    def _run_process(
        self,
        command: list[str],
        prompt: str,
        *,
        request: AgentExecutionRequest,
        execution_token: int,
    ) -> CliProcessResult:
        return self._process_adapter.run(
            command,
            prompt,
            request=request,
            execution_token=execution_token,
        )

    def _new_process_monitor(
        self,
        session: CliProcessSession,
        state: CliRunState,
        command: list[str],
        *,
        execution_token: int,
        protocol: str,
    ) -> CliProcessMonitor:
        return self._process_adapter.monitor(
            session=session,
            state=state,
            command=command,
            execution_token=execution_token,
            protocol=protocol,
        )

    def _mark_cli_cancelled(self, state: CliRunState) -> None:
        state.cancelled = True
        state.set_cli_error(f"{self._engine} was interrupted.")

    def _handle_json_message(
        self,
        message: dict[str, Any],
        state: CliRunState,
    ) -> None:
        self._stream_router.handle_generic_json(message, state)

    def _command(self) -> list[str]:
        return []

    def _process_env(self) -> dict[str, str]:
        environment = {
            key: value
            for key, value in os.environ.items()
            if not _is_cli_routing_environment_key(key)
        }
        environment["LUMINA_AGENT_WORKSPACE"] = str(self._workspace_root)
        return environment

    def _resolved_executable(self) -> str:
        return self._command_resolver.executable()

    def _account_home(self) -> Path | None:
        return None

    def _prepare_isolated_home(self) -> None:
        home = self._account_home()
        if home is not None:
            home.mkdir(parents=True, exist_ok=True)

    def _account_login_command(self, executable: str) -> list[str]:
        del executable
        return []

    def _probe_dedicated_account(self, executable: str) -> AgentAccountStatus:
        del executable
        return self._new_account_status(
            phase="unavailable",
            message="当前 CLI 不提供 Lumina 专用账号登录。",
            reason_code="dedicated_account_login_unsupported",
        )

    def _new_account_status(
        self,
        *,
        phase: str,
        authenticated: bool = False,
        active: bool = False,
        verification_url: str = "",
        user_code: str = "",
        message: str = "",
        error: str = "",
        reason_code: str = "",
    ) -> AgentAccountStatus:
        return self._account_session.new_status(
            phase=phase,
            authenticated=authenticated,
            active=active,
            verification_url=verification_url,
            user_code=user_code,
            message=message,
            error=error,
            reason_code=reason_code,
        )
    def _input_payload(
        self,
        prompt: str,
        command: list[str],
        request: AgentExecutionRequest,
    ) -> str:
        del command, request
        return prompt

    def _permission_payload(
        self,
        answer: str,
        command: list[str],
        question: CliPermissionQuestion,
    ) -> str:
        del command, question
        return answer.rstrip() + "\n"

    def _keep_stdin_open(self, command: list[str]) -> bool:
        del command
        return False


def _is_cli_routing_environment_key(key: str) -> bool:
    normalized = key.strip().upper()
    return normalized.startswith(
        (
            "LUMINA_LITE_LLM_",
            "OPENAI_",
            "ANTHROPIC_",
            "CLAUDE_",
            "XAI_",
        )
    )
