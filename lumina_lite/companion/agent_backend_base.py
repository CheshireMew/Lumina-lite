from __future__ import annotations

import os
import re
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from lumina_lite.companion.action_executor import (
    ActionResult,
    parse_positive_finite_timeout,
)
from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.companion.agent_cli_protocol import (
    _cli_probe_failure_reason,
    _command_display,
    _external_cli_prompt,
    _looks_like_session_lock,
    _normalize_permission_mode,
)
from lumina_lite.companion.agent_cli_result import action_result_from_cli_process
from lumina_lite.companion.agent_cli_transport import (
    CliProcessMonitor,
    CliStreamRouter,
    run_line_cli_process,
)
from lumina_lite.companion.agent_execution_service import AgentExecutionService
from lumina_lite.companion.agent_models import (
    AgentExecutionRequest,
    CliPermissionQuestion,
    CliProcessResult,
    CliRunState,
    limit_cli_output,
)
from lumina_lite.companion.agent_permissions import CliPermissionCoordinator
from lumina_lite.companion.agent_process import CliProcessSession
from lumina_lite.companion.agent_results import (
    AgentTaskResult,
    interrupted_task_result,
)
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.execution_lifecycle import ExecutionLifecycle
from lumina_lite.config.cli_catalog import get_cli_definition, resolve_cli_executable
from lumina_lite.config.models import CliProviderConfig
from lumina_lite.observability import (
    current_observability_context,
    new_trace_id,
    observability_scope,
)
from lumina_lite.subprocess_environment import (
    find_external_executable,
    platform_process_command,
    run_external_process,
    start_external_process,
    terminate_external_process,
)

_ACCOUNT_STREAM_CHUNK_CHARS = 64 * 1024


class ExternalCliBackendBase:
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
        self._account_lock = threading.RLock()
        self._account_cancel_event = threading.Event()
        self._account_process: subprocess.Popen[Any] | None = None
        self._account_login_active = False
        self._account_callback: Callable[[AgentAccountStatus], None] | None = None
        self._account_state = self._new_account_status(
            phase=(
                "not_required"
                if normalized_auth_mode != "account"
                else "logged_out"
            ),
            reason_code=(
                ""
                if normalized_auth_mode != "account"
                else "dedicated_account_login_required"
            ),
        )
        self._stream_router = CliStreamRouter(engine=engine, events=events)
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
        if self._auth_mode != "account":
            return self._store_account_status(
                self._new_account_status(
                    phase="not_required",
                    message="当前执行连接使用 API 鉴权，无需 CLI 账号登录。",
                )
            )
        if self._account_home() is None:
            return self._store_account_status(
                self._new_account_status(
                    phase="unavailable",
                    message="当前 CLI 不提供 Lumina 专用账号登录。",
                    reason_code="dedicated_account_login_unsupported",
                )
            )
        with self._account_lock:
            if self._account_login_active:
                return self._account_state
        checking = self._new_account_status(
            phase="checking",
            active=True,
            message="正在检查 Lumina 专用 CLI 登录状态。",
        )
        self._store_account_status(checking)
        executable = self._resolved_executable()
        if not executable:
            return self._store_account_status(
                self._new_account_status(
                    phase="unavailable",
                    message="未找到执行 CLI。",
                    reason_code="not_found",
                )
            )
        try:
            status = self._probe_dedicated_account(executable)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            status = self._new_account_status(
                phase="error",
                message="无法检查 Lumina 专用 CLI 登录状态。",
                error=str(exc),
                reason_code="account_status_probe_failed",
            )
        return self._store_account_status(status)

    def login_account(
        self,
        on_status: Callable[[AgentAccountStatus], None] | None = None,
    ) -> AgentAccountStatus:
        if self._auth_mode != "account":
            status = self.account_status()
            self._notify_account_status(status, on_status)
            return status
        if self._account_home() is None:
            status = self.account_status()
            self._notify_account_status(status, on_status)
            return status
        current = self.account_status()
        if current.authenticated:
            self._notify_account_status(current, on_status)
            return current
        executable = self._resolved_executable()
        if not executable:
            status = self._new_account_status(
                phase="unavailable",
                message="未找到执行 CLI。",
                reason_code="not_found",
            )
            self._notify_account_status(status, on_status)
            return self._store_account_status(status)
        command = self._account_login_command(executable)
        if not command:
            status = self._new_account_status(
                phase="unavailable",
                message="当前 CLI 不提供 Lumina 专用账号登录。",
                reason_code="dedicated_account_login_unsupported",
            )
            self._notify_account_status(status, on_status)
            return self._store_account_status(status)

        with self._account_lock:
            if self._account_login_active:
                return self._account_state
            self._account_login_active = True
            self._account_callback = on_status
            self._account_cancel_event.clear()
        starting = self._new_account_status(
            phase="starting",
            active=True,
            message="正在启动 Lumina 专用 CLI 设备登录。",
        )
        self._publish_account_status(starting)
        output = ""
        try:
            if self._account_cancel_event.is_set():
                return self._publish_account_status(
                    self._new_account_status(
                        phase="cancelled",
                        message="Lumina 专用 CLI 登录已取消。",
                        reason_code="account_login_cancelled",
                    )
                )
            self._prepare_isolated_home()
            if self._account_cancel_event.is_set():
                return self._publish_account_status(
                    self._new_account_status(
                        phase="cancelled",
                        message="Lumina 专用 CLI 登录已取消。",
                        reason_code="account_login_cancelled",
                    )
                )
            process = start_external_process(
                platform_process_command(command),
                cwd=self._state_root,
                env=self._process_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            with self._account_lock:
                self._account_process = process
            stream = process.stdout
            if stream is not None:
                while True:
                    chunk = stream.readline(_ACCOUNT_STREAM_CHUNK_CHARS)
                    if not chunk:
                        break
                    output = _bounded_account_output(output, chunk)
                    progress = _account_progress(
                        output,
                        current=self._account_state,
                    )
                    if progress is not None:
                        self._publish_account_status(
                            self._new_account_status(
                                phase="waiting_for_user",
                                active=True,
                                verification_url=progress[0],
                                user_code=progress[1],
                                message=(
                                    "请在浏览器中打开验证地址，并输入设备码完成登录。"
                                ),
                            )
                        )
                    if self._account_cancel_event.is_set():
                        terminate_external_process(process)
                        break
            return_code = process.wait()
            if self._account_cancel_event.is_set():
                return self._publish_account_status(
                    self._new_account_status(
                        phase="cancelled",
                        message="Lumina 专用 CLI 登录已取消。",
                        reason_code="account_login_cancelled",
                    )
                )
            if return_code != 0:
                return self._publish_account_status(
                    self._new_account_status(
                        phase="error",
                        message="Lumina 专用 CLI 登录失败。",
                        error=limit_cli_output(output, limit=1_000),
                        reason_code="account_login_failed",
                    )
                )
            if self._account_cancel_event.is_set():
                return self._publish_account_status(
                    self._new_account_status(
                        phase="cancelled",
                        message="Lumina 专用 CLI 登录已取消。",
                        reason_code="account_login_cancelled",
                    )
                )
            status = self._probe_dedicated_account(executable)
            if self._account_cancel_event.is_set():
                return self._publish_account_status(
                    self._new_account_status(
                        phase="cancelled",
                        message="Lumina 专用 CLI 登录已取消。",
                        reason_code="account_login_cancelled",
                    )
                )
            if status.authenticated:
                return self._publish_account_status(status)
            return self._publish_account_status(
                self._new_account_status(
                    phase="error",
                    message="CLI 登录进程已结束，但专用账号仍未通过验证。",
                    reason_code="account_login_not_verified",
                )
            )
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            if self._account_cancel_event.is_set():
                status = self._new_account_status(
                    phase="cancelled",
                    message="Lumina 专用 CLI 登录已取消。",
                    reason_code="account_login_cancelled",
                )
            else:
                status = self._new_account_status(
                    phase="error",
                    message="无法启动 Lumina 专用 CLI 登录。",
                    error=str(exc),
                    reason_code="account_login_failed",
                )
            return self._publish_account_status(status)
        finally:
            with self._account_lock:
                self._account_process = None
                self._account_login_active = False
                self._account_callback = None

    def cancel_account_login(self) -> None:
        with self._account_lock:
            process = self._account_process
            if not self._account_login_active:
                return
            self._account_cancel_event.set()
            callback = self._account_callback
            status = self._new_account_status(
                phase="cancelling",
                active=True,
                verification_url=self._account_state.verification_url,
                user_code=self._account_state.user_code,
                message="正在取消 Lumina 专用 CLI 登录。",
            )
            self._account_state = status
        self._notify_account_status(status, callback)
        if process is not None:
            terminate_external_process(process)

    def capability_status(self) -> dict[str, object]:
        command = self._resolved_command()
        status: dict[str, object] = {
            "engine": self._engine,
            "available": False,
            "reason": "",
            "command": _command_display(command),
            "command_source": "registry",
            "workspace_root": str(self._workspace_root),
        }
        if not command:
            status["reason"] = "invalid_command"
            return status
        executable = command[0]
        resolved = (
            executable
            if Path(executable).is_file()
            else (
                find_external_executable(
                    executable,
                    env=self._process_env(),
                )
                or ""
            )
        )
        status["executable"] = executable
        status["resolved_path"] = resolved or ""
        if not resolved:
            status["reason"] = "not_found"
            return status
        status.update(self._probe_command(resolved))
        return status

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
        return {
            "task_id": task_id,
            "goal": request.goal,
            "step_count": 1,
            "steps": [
                {
                    "index": 1,
                    "tool": self._engine,
                    "risk": "medium",
                    "known": True,
                    "summary": summary,
                    "argument_keys": ["workspace_root", "command"],
                    "arguments": {
                        "workspace_root": str(self._workspace_root),
                        "command": _command_display(self._command()),
                    },
                }
            ],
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
        command = self._command()
        if not command:
            return []
        definition = get_cli_definition(self._engine)
        if definition is None or definition.bundled:
            return command
        command_name = Path(command[0]).stem.lower()
        if command_name != definition.executable.lower():
            return command
        resolved = resolve_cli_executable(definition)
        if resolved:
            command[0] = resolved
        return command

    def _run_process(
        self,
        command: list[str],
        prompt: str,
        *,
        request: AgentExecutionRequest,
        execution_token: int,
    ) -> CliProcessResult:
        payload = self._input_payload(prompt, command, request)
        return run_line_cli_process(
            lifecycle=self._execution,
            execution_token=execution_token,
            engine=self._engine,
            command=command,
            prompt=prompt,
            payload=payload,
            workspace_root=self._workspace_root,
            environment=self._process_env(),
            timeout_seconds=self._timeout_seconds,
            keep_stdin_open=self._keep_stdin_open(command),
            permissions=self._permissions,
            execution_cancelled=lambda: self.is_execution_cancelled(
                execution_token
            ),
            mark_cancelled=self._mark_cli_cancelled,
            stream_router=self._stream_router,
            handle_json=self._handle_json_message,
            permission_payload=lambda answer, question: self._permission_payload(
                answer,
                command,
                question,
            ),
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
        return CliProcessMonitor(
            session=session,
            state=state,
            command=command,
            timeout_seconds=self._timeout_seconds,
            protocol=protocol,
            permissions=self._permissions,
            execution_cancelled=lambda: self.is_execution_cancelled(
                execution_token
            ),
            mark_cancelled=self._mark_cli_cancelled,
            stream_router=self._stream_router,
            handle_json=self._handle_json_message,
            permission_payload=lambda answer, question: self._permission_payload(
                answer,
                command,
                question,
            ),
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
        command = self._resolved_command()
        if not command:
            return ""
        executable = command[0]
        if Path(executable).is_file():
            return executable
        return find_external_executable(executable, env=self._process_env()) or ""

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
        home = self._account_home()
        return AgentAccountStatus(
            cli_id=self._engine,
            phase=phase,
            authenticated=authenticated,
            active=active,
            verification_url=verification_url,
            user_code=user_code,
            message=message,
            error=error,
            reason_code=reason_code,
            dedicated_home=str(home) if home is not None else "",
        )

    def _store_account_status(
        self,
        status: AgentAccountStatus,
    ) -> AgentAccountStatus:
        with self._account_lock:
            self._account_state = status
        return status

    def _publish_account_status(
        self,
        status: AgentAccountStatus,
    ) -> AgentAccountStatus:
        with self._account_lock:
            self._account_state = status
            callback = self._account_callback
        self._notify_account_status(status, callback)
        return status

    @staticmethod
    def _notify_account_status(
        status: AgentAccountStatus,
        callback: Callable[[AgentAccountStatus], None] | None,
    ) -> None:
        if callback is None:
            return
        try:
            callback(status)
        except Exception:
            return

    def _probe_command(self, executable: str) -> dict[str, object]:
        command = [executable, "--version"]
        try:
            completed = run_external_process(
                command,
                env=self._process_env(),
                text=True,
                capture_output=True,
                timeout=3,
            )
        except subprocess.TimeoutExpired:
            return {"available": False, "reason": "timeout"}
        except FileNotFoundError:
            return {"available": False, "reason": "not_found"}
        except PermissionError as exc:
            return {
                "available": False,
                "reason": "permission_denied",
                "detail": str(exc),
            }
        except OSError as exc:
            return {
                "available": False,
                "reason": "execution_error",
                "detail": str(exc),
            }
        output = "\n".join(
            part
            for part in (completed.stdout.strip(), completed.stderr.strip())
            if part
        )
        if completed.returncode == 0:
            return {
                "available": True,
                "reason": "",
                "version": limit_cli_output(output, limit=400),
            }
        return {
            "available": False,
            "reason": _cli_probe_failure_reason(output),
            "detail": limit_cli_output(output, limit=400),
            "exit_code": completed.returncode,
        }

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


def _account_progress(
    output: str,
    *,
    current: AgentAccountStatus,
) -> tuple[str, str] | None:
    urls = re.findall(r"https?://[^\s<>'\"]+", output)
    verification_url = urls[-1].rstrip(".,);]") if urls else ""
    codes = re.findall(
        r"\b[A-Z0-9]{3,}(?:-[A-Z0-9]{3,})+\b",
        output.upper(),
    )
    user_code = codes[-1] if codes else ""
    verification_url = verification_url or current.verification_url
    user_code = user_code or current.user_code
    if not verification_url and not user_code:
        return None
    if (
        verification_url == current.verification_url
        and user_code == current.user_code
        and current.phase == "waiting_for_user"
    ):
        return None
    return verification_url, user_code


def _bounded_account_output(current: str, line: str) -> str:
    combined = current + line
    if len(combined) <= 8_000:
        return combined
    return combined[-8_000:]
