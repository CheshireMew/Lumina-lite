from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from lumina_lite.atomic_io import atomic_write_text
from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.companion.agent_backend_base import ExternalCliBackendBase
from lumina_lite.companion.agent_cli_protocol import (
    CODEX_CLI_ARGV_POLICY,
    CODEX_CLI_ENGINE,
    _codex_app_server_command,
    _codex_permission_options,
    _message_error_text,
    _permission_tool_detail,
)
from lumina_lite.companion.agent_models import (
    AgentExecutionRequest,
    CliPermissionQuestion,
    CliProcessResult,
    CliRunState,
)
from lumina_lite.companion.agent_process import (
    start_cli_process,
    write_json_process_message,
)
from lumina_lite.companion.cli_capability_probe import JsonRpcProcessProbe
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.workspace_policy import (
    evaluate_tool_request,
    outside_workspace_path,
)
from lumina_lite.config.models import CliProviderConfig
from lumina_lite.subprocess_environment import (
    platform_process_command,
    run_external_process,
)

_CODEX_DISABLED_FEATURES = (
    "apps",
    "plugins",
    "hooks",
    "browser_use",
    "computer_use",
    "in_app_browser",
    "remote_plugin",
    "plugin_sharing",
    "skill_mcp_dependency_install",
    "multi_agent",
    "workspace_dependencies",
)

_CODEX_CONFIG = """\
[features]
apps = false
plugins = false
hooks = false
browser_use = false
computer_use = false
in_app_browser = false
remote_plugin = false
plugin_sharing = false
skill_mcp_dependency_install = false
multi_agent = false
workspace_dependencies = false

[mcp_servers]
"""


class CodexCliBackend(ExternalCliBackendBase):
    def __init__(
        self,
        *,
        events: EventBus,
        workspace_root: str | Path,
        state_root: str | Path,
        allow_shell: bool = False,
        timeout_seconds: float,
        cli_config: CliProviderConfig | None = None,
        auth_mode: str = "api",
        permission_mode: str = "plan",
    ) -> None:
        super().__init__(
            engine=CODEX_CLI_ENGINE,
            events=events,
            workspace_root=workspace_root,
            state_root=state_root,
            allow_shell=allow_shell,
            timeout_seconds=timeout_seconds,
            cli_config=cli_config,
            auth_mode=auth_mode,
            permission_mode=permission_mode,
        )
        self._app_server_probe_cache: tuple[
            float,
            dict[str, object],
        ] | None = None

    def _command(self) -> list[str]:
        command = [CODEX_CLI_ARGV_POLICY.default_executable]
        command = _codex_app_server_command(command, self._cli_config)
        command[1:1] = _controlled_codex_options()
        return command

    def _process_env(self) -> dict[str, str]:
        self._prepare_isolated_home()
        env = super()._process_env()
        home = str(self._account_home())
        env["CODEX_HOME"] = home
        env["HOME"] = home
        env["USERPROFILE"] = home
        if self._auth_mode != "api":
            return env
        if self._cli_config.api_key:
            env["OPENAI_API_KEY"] = self._cli_config.api_key
        if self._cli_config.base_url:
            env["OPENAI_BASE_URL"] = self._cli_config.base_url
        return env

    def _account_home(self) -> Path:
        return self._state_root / "codex-home"

    def _prepare_isolated_home(self) -> None:
        home = self._account_home()
        home.mkdir(parents=True, exist_ok=True)
        atomic_write_text(home / "config.toml", _CODEX_CONFIG)

    def _account_login_command(self, executable: str) -> list[str]:
        return [executable, "login", "--device-auth"]

    def _probe_dedicated_account(self, executable: str) -> AgentAccountStatus:
        self._prepare_isolated_home()
        completed = run_external_process(
            platform_process_command([executable, "login", "status"]),
            cwd=self._state_root,
            env=self._process_env(),
            capture_output=True,
            text=True,
            timeout=3,
        )
        output = "\n".join(
            part.strip()
            for part in (completed.stdout, completed.stderr)
            if isinstance(part, str) and part.strip()
        )
        if completed.returncode == 0:
            return self._new_account_status(
                phase="authenticated",
                authenticated=True,
                message="Lumina 专用 Codex 账号已登录。",
            )
        return self._new_account_status(
            phase="logged_out",
            message="请登录 Lumina 专用 Codex 账号。",
            error=output,
            reason_code="dedicated_account_login_required",
        )

    def capability_status(self) -> dict[str, object]:
        status = super().capability_status()
        if not status.get("available"):
            return status
        isolation = self._cached_app_server_probe(
            str(status.get("resolved_path") or "")
        )
        status["isolation"] = isolation
        if not isolation["available"]:
            status["available"] = False
            status["reason"] = isolation["reason_code"]
            status["reason_code"] = isolation["reason_code"]
            status["detail"] = isolation["detail"]
            return status
        if self._auth_mode == "account":
            account = self.account_status()
            status["account"] = account.to_dict()
            if not account.authenticated:
                status["available"] = False
                status["reason"] = account.reason_code
                status["reason_code"] = account.reason_code
                status["detail"] = account.error or account.message
        return status

    def _cached_app_server_probe(
        self,
        executable: str,
    ) -> dict[str, object]:
        now = time.monotonic()
        cached = self._app_server_probe_cache
        if cached is not None and now < cached[0]:
            return dict(cached[1])
        result = self._probe_isolated_app_server(executable)
        ttl = 300.0 if result.get("available") else 15.0
        self._app_server_probe_cache = (now + ttl, dict(result))
        return result

    def _probe_isolated_app_server(self, executable: str) -> dict[str, object]:
        if not executable:
            return {
                "available": False,
                "reason_code": "codex_isolation_probe_failed",
                "detail": "Codex executable is unavailable.",
            }
        command = _codex_app_server_command(
            [executable],
            self._cli_config,
        )
        command[1:1] = _controlled_codex_options()
        probe_root = (
            self._workspace_root
            if self._workspace_root.is_dir()
            else self._state_root
        )
        probe_root.mkdir(parents=True, exist_ok=True)
        try:
            with JsonRpcProcessProbe(
                platform_process_command(command),
                cwd=probe_root,
                env=self._process_env(),
                timeout_seconds=5,
            ) as probe:
                probe.request(
                    "initialize",
                    {
                        "clientInfo": {
                            "name": "lumina-lite-capability-probe",
                            "title": "Lumina Lite",
                            "version": "1",
                        },
                        "capabilities": {"experimentalApi": True},
                    },
                )
                probe.notify("initialized")
                sandbox, approval = _codex_permission_options(
                    self._permissions.mode
                )
                thread_params: dict[str, object] = {
                    "cwd": str(probe_root),
                    "approvalPolicy": approval,
                    "approvalsReviewer": "user",
                    "sandbox": sandbox,
                    "runtimeWorkspaceRoots": [str(probe_root)],
                    "ephemeral": True,
                }
                if self._cli_config.model:
                    thread_params["model"] = self._cli_config.model
                response = probe.request("thread/start", thread_params)
                result = response.get("result")
                thread = (
                    result.get("thread")
                    if isinstance(result, dict)
                    else None
                )
                if not isinstance(thread, dict) or not thread.get("id"):
                    raise RuntimeError(
                        "Codex thread/start did not return a thread id."
                    )
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            return {
                "available": False,
                "reason_code": "codex_isolation_probe_failed",
                "detail": str(exc),
            }
        return {"available": True, "reason_code": "", "detail": ""}

    def _handle_json_message(self, message: dict[str, Any], state: CliRunState) -> None:
        if "id" in message and ("result" in message or "error" in message) and "method" not in message:
            state.record_json_rpc_response(message.get("id"), message)
            return
        method = str(message.get("method") or "")
        params = message.get("params")
        if not isinstance(params, dict):
            params = {}
        if method in {
            "item/commandExecution/requestApproval",
            "item/fileChange/requestApproval",
            "item/permissions/requestApproval",
        }:
            state.permission_question = self._codex_permission_question(
                method,
                message.get("id"),
                params,
            )
            return
        if method == "item/agentMessage/delta":
            delta = str(params.get("delta") or "")
            if delta:
                state.append_output(delta)
                self._stream_router.publish_output(delta)
            return
        if method == "turn/completed":
            state.saw_result = True
            turn = params.get("turn")
            if isinstance(turn, dict):
                status = str(turn.get("status") or "")
                error = turn.get("error")
                if status in {"failed", "interrupted"} or error:
                    state.set_cli_error(_message_error_text(turn))
            if not state.cli_reported_error:
                state.set_result("".join(state.output_parts))
            return
        if method == "error":
            state.set_cli_error(_message_error_text(params or message))

    def _permission_payload(
        self,
        answer: str,
        command: list[str],
        question: CliPermissionQuestion,
    ) -> str:
        del command
        normalized = answer.strip().lower()
        accepted = normalized in {
            "yes",
            "allow",
            "accept",
            "yes-always",
            "always",
        }
        if question.protocol == "codex_permissions_json_rpc":
            requested = question.tool_input.get("requested_permissions")
            permissions = (
                _granted_codex_permissions(
                    requested,
                    cwd=question.tool_input.get("cwd"),
                    workspace_root=self._workspace_root,
                )
                if accepted
                else {}
            )
            return json.dumps(
                {
                    "id": question.protocol_request_id,
                    "result": {"permissions": permissions or {}},
                },
                ensure_ascii=False,
            ) + "\n"
        workspace_decision = evaluate_tool_request(
            question.tool,
            question.tool_input,
            self._workspace_root,
        )
        if accepted and workspace_decision.allowed:
            decision = "accept"
        else:
            decision = "decline"
        return json.dumps(
            {"id": question.protocol_request_id, "result": {"decision": decision}},
            ensure_ascii=False,
        ) + "\n"

    def _codex_permission_question(
        self,
        method: str,
        request_id: Any,
        params: dict[str, Any],
    ) -> CliPermissionQuestion:
        if method == "item/commandExecution/requestApproval":
            tool = "CommandExecution"
            additional_permissions = params.get("additionalPermissions")
            tool_input = {
                "command": params.get("command") or [],
                "cwd": params.get("cwd") or str(self._workspace_root),
                "additional_permissions": (
                    additional_permissions
                    if isinstance(additional_permissions, dict)
                    else {}
                ),
                "grant_root": list(
                    _requested_codex_write_paths(additional_permissions)
                ),
            }
            title = "Codex 请求执行命令。"
            protocol = "codex_json_rpc"
        elif method == "item/fileChange/requestApproval":
            tool = "FileChange"
            tool_input = {"path": params.get("grantRoot") or str(self._workspace_root)}
            title = "Codex 请求修改文件。"
            protocol = "codex_json_rpc"
        else:
            tool = "Permissions"
            requested_permissions = params.get("permissions")
            tool_input = {
                "cwd": params.get("cwd") or str(self._workspace_root),
                "requested_permissions": (
                    requested_permissions
                    if isinstance(requested_permissions, dict)
                    else {}
                ),
                "grant_root": list(
                    _requested_codex_write_paths(requested_permissions)
                ),
            }
            title = "Codex 请求扩展权限。"
            protocol = "codex_permissions_json_rpc"
        reason = str(params.get("reason") or "").strip()
        return CliPermissionQuestion(
            text=title,
            options=["允许一次", "拒绝"],
            options_raw=[
                {"label": "允许一次", "value": "yes"},
                {"label": "拒绝", "value": "no"},
            ],
            tool=tool,
            tool_input=tool_input,
            protocol=protocol,
            protocol_request_id=request_id,
            detail=reason or _permission_tool_detail(tool, tool_input),
        )

    def _run_process(
        self,
        command: list[str],
        prompt: str,
        *,
        request: AgentExecutionRequest,
        execution_token: int,
    ) -> "CliProcessResult":
        del request
        state = CliRunState()
        session = start_cli_process(
            self._execution,
            execution_token,
            platform_process_command(command),
            cwd=self._workspace_root,
            env=self._process_env(),
            timeout_seconds=self._timeout_seconds,
        )
        if session is None:
            self._mark_cli_cancelled(state)
            return CliProcessResult(return_code=-1, state=state)
        proc = session.process
        monitor = self._new_process_monitor(
            session,
            state,
            command,
            execution_token=execution_token,
            protocol="Codex app-server",
        )
        try:
            init_id = f"init-{uuid4().hex}"
            state.expect_json_rpc_response(init_id)
            write_json_process_message(
                proc,
                {
                    "id": init_id,
                    "method": "initialize",
                    "params": {
                        "clientInfo": {"name": "lumina-lite", "title": "Lumina Lite", "version": "1"},
                        "capabilities": {"experimentalApi": True},
                    },
                },
                protocol="Codex app-server",
            )
            init_response = monitor.wait_for_value(
                lambda: state.take_json_rpc_response(init_id),
                exit_error="Codex app-server exited before responding.",
                timeout_command=["codex", "app-server"],
            )
            self._raise_rpc_error(init_response, "initialize")
            write_json_process_message(
                proc,
                {"method": "initialized"},
                protocol="Codex app-server",
            )

            thread_id_request = f"thread-{uuid4().hex}"
            state.expect_json_rpc_response(thread_id_request)
            sandbox, approval = _codex_permission_options(self._permissions.mode)
            thread_params: dict[str, Any] = {
                "cwd": str(self._workspace_root),
                "approvalPolicy": approval,
                "approvalsReviewer": "user",
                "sandbox": sandbox,
                "runtimeWorkspaceRoots": [str(self._workspace_root)],
                "ephemeral": True,
                "developerInstructions": (
                    f"You may read files outside {self._workspace_root}, but all creation, modification, "
                    "moves, deletions, and command working directories must remain inside that workspace."
                ),
            }
            if self._cli_config.model:
                thread_params["model"] = self._cli_config.model
            write_json_process_message(
                proc,
                {"id": thread_id_request, "method": "thread/start", "params": thread_params},
                protocol="Codex app-server",
            )
            thread_response = monitor.wait_for_value(
                lambda: state.take_json_rpc_response(thread_id_request),
                exit_error="Codex app-server exited before responding.",
                timeout_command=["codex", "app-server"],
            )
            self._raise_rpc_error(thread_response, "thread/start")
            result = thread_response.get("result")
            thread = result.get("thread") if isinstance(result, dict) else None
            thread_id = str(thread.get("id") or "") if isinstance(thread, dict) else ""
            if not thread_id:
                raise RuntimeError("Codex app-server did not return a thread id.")

            turn_request = f"turn-{uuid4().hex}"
            state.expect_json_rpc_response(turn_request)
            write_json_process_message(
                proc,
                {
                    "id": turn_request,
                    "method": "turn/start",
                    "params": {
                        "threadId": thread_id,
                        "input": [{"type": "text", "text": prompt}],
                    },
                },
                protocol="Codex app-server",
            )
            monitor.wait_for_value(
                lambda: state.take_json_rpc_response(turn_request),
                exit_error="Codex app-server exited before responding.",
                timeout_command=["codex", "app-server"],
            )
            monitor.wait_until(lambda: state.saw_result)
        finally:
            session.finish(close_input=True, wait_seconds=1)
        monitor.drain_all()
        return CliProcessResult(
            return_code=0 if state.saw_result and not state.cli_reported_error else (proc.returncode or -1),
            state=state,
            permission_question=state.permission_question,
        )

    @staticmethod
    def _raise_rpc_error(response: dict[str, Any], method: str) -> None:
        if response.get("error"):
            raise RuntimeError(f"Codex {method} failed: {_message_error_text(response)}")


def _controlled_codex_options() -> list[str]:
    options = ["--strict-config"]
    for feature in _CODEX_DISABLED_FEATURES:
        options.extend(("--disable", feature))
    return options


def _requested_codex_write_paths(value: object) -> tuple[str, ...]:
    if not isinstance(value, dict):
        return ()
    file_system = value.get("fileSystem")
    if not isinstance(file_system, dict):
        return ()
    raw_paths = file_system.get("write")
    values = raw_paths if isinstance(raw_paths, list) else [raw_paths]
    return tuple(
        path
        for item in values
        if (path := str(item or "").strip())
    )


def _granted_codex_permissions(
    value: object,
    *,
    cwd: object,
    workspace_root: Path,
) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return {}
    root = workspace_root.resolve()
    raw_cwd = str(cwd or root).strip()
    cwd_path = Path(raw_cwd).expanduser()
    cwd_path = (
        cwd_path.resolve()
        if cwd_path.is_absolute()
        else (root / cwd_path).resolve()
    )
    if outside_workspace_path(str(cwd_path), root):
        return None
    write_paths: list[str] = []
    for raw_path in _requested_codex_write_paths(value):
        path = Path(raw_path).expanduser()
        resolved = (
            path.resolve()
            if path.is_absolute()
            else (cwd_path / path).resolve()
        )
        if outside_workspace_path(str(resolved), root):
            return None
        normalized = str(resolved)
        if normalized not in write_paths:
            write_paths.append(normalized)
    granted: dict[str, object] = {}
    if write_paths:
        granted["fileSystem"] = {"write": write_paths}
    network = value.get("network")
    if isinstance(network, dict) and network.get("enabled") is True:
        granted["network"] = {"enabled": True}
    return granted
