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
    GROK_BUILD_ENGINE,
    GROK_CLI_ARGV_POLICY,
    _grok_acp_command,
    _message_error_text,
    _permission_tool_detail,
)
from lumina_lite.companion.agent_cli_transport import CliProcessMonitor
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
from lumina_lite.config.models import CliProviderConfig
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads
from lumina_lite.subprocess_environment import (
    platform_process_command,
    run_external_process,
)

_GROK_COMPAT_ENVIRONMENT_KEYS = (
    "GROK_CURSOR_SKILLS_ENABLED",
    "GROK_CURSOR_RULES_ENABLED",
    "GROK_CURSOR_AGENTS_ENABLED",
    "GROK_CURSOR_MCPS_ENABLED",
    "GROK_CURSOR_HOOKS_ENABLED",
    "GROK_CURSOR_SESSIONS_ENABLED",
    "GROK_CLAUDE_SKILLS_ENABLED",
    "GROK_CLAUDE_RULES_ENABLED",
    "GROK_CLAUDE_AGENTS_ENABLED",
    "GROK_CLAUDE_MCPS_ENABLED",
    "GROK_CLAUDE_HOOKS_ENABLED",
    "GROK_CLAUDE_SESSIONS_ENABLED",
    "GROK_CODEX_SESSIONS_ENABLED",
)

_GROK_CONFIG = """\
[cli]
auto_update = false

[session]
load_envrc = false

[features]
web_fetch = false
lsp_tools = false
tool_search = false

[subagents]
enabled = false

[memory]
enabled = false

[compat.cursor]
skills = false
rules = false
agents = false
mcps = false
hooks = false

[compat.claude]
skills = false
rules = false
agents = false
mcps = false
hooks = false

[permission]
deny = ["Bash(*)", "MCPTool(*)"]
"""


class GrokBuildBackend(ExternalCliBackendBase):
    """Grok Build adapter using the official bidirectional ACP stdio protocol."""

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
            engine=GROK_BUILD_ENGINE,
            events=events,
            workspace_root=workspace_root,
            state_root=state_root,
            allow_shell=allow_shell,
            timeout_seconds=timeout_seconds,
            cli_config=cli_config,
            auth_mode=auth_mode,
            permission_mode=permission_mode,
        )
        self._acp_probe_cache: tuple[
            float,
            dict[str, object],
        ] | None = None

    def _command(self) -> list[str]:
        return _grok_acp_command(
            [GROK_CLI_ARGV_POLICY.default_executable],
            self._cli_config,
            permission_mode=self._permissions.mode,
        )

    def _process_env(self) -> dict[str, str]:
        self._prepare_isolated_home()
        env = super()._process_env()
        home = str(self._account_home())
        env["GROK_HOME"] = home
        env["HOME"] = home
        env["USERPROFILE"] = home
        env["GROK_DISABLE_AUTOUPDATER"] = "1"
        env["GROK_MEMORY"] = "0"
        env["GROK_SUBAGENTS"] = "0"
        env["GROK_TOOL_SEARCH"] = "0"
        env["GROK_LSP_TOOLS"] = "0"
        env["GROK_WEB_FETCH"] = "0"
        for key in _GROK_COMPAT_ENVIRONMENT_KEYS:
            env[key] = "0"
        if self._auth_mode != "api":
            return env
        if self._cli_config.api_key:
            env["XAI_API_KEY"] = self._cli_config.api_key
        if self._cli_config.base_url:
            env["GROK_XAI_API_BASE_URL"] = self._cli_config.base_url
        return env

    def _account_home(self) -> Path:
        return self._state_root / "grok-home"

    def _prepare_isolated_home(self) -> None:
        home = self._account_home()
        home.mkdir(parents=True, exist_ok=True)
        atomic_write_text(home / "config.toml", _GROK_CONFIG)

    def _account_login_command(self, executable: str) -> list[str]:
        return [executable, "login", "--device-auth"]

    def _probe_dedicated_account(self, executable: str) -> AgentAccountStatus:
        self._prepare_isolated_home()
        completed = run_external_process(
            platform_process_command(
                [executable, "--no-auto-update", "models"]
            ),
            cwd=self._state_root,
            env=self._process_env(),
            capture_output=True,
            text=True,
            timeout=5,
        )
        output = "\n".join(
            part.strip()
            for part in (completed.stdout, completed.stderr)
            if isinstance(part, str) and part.strip()
        )
        authenticated = (
            completed.returncode == 0
            and "not authenticated" not in output.lower()
        )
        if authenticated:
            return self._new_account_status(
                phase="authenticated",
                authenticated=True,
                message="Lumina 专用 Grok 账号已登录。",
            )
        return self._new_account_status(
            phase="logged_out",
            message="请登录 Lumina 专用 Grok 账号。",
            error=output,
            reason_code="dedicated_account_login_required",
        )

    def capability_status(self) -> dict[str, object]:
        status = super().capability_status()
        if not status.get("available"):
            return status
        isolation = self._inspect_isolation(str(status.get("resolved_path") or ""))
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
        protocol = self._cached_acp_session(
            str(status.get("resolved_path") or "")
        )
        status["protocol"] = protocol
        if not protocol["available"]:
            status["available"] = False
            status["reason"] = protocol["reason_code"]
            status["reason_code"] = protocol["reason_code"]
            status["detail"] = protocol["detail"]
        return status

    def _cached_acp_session(self, executable: str) -> dict[str, object]:
        now = time.monotonic()
        cached = self._acp_probe_cache
        if cached is not None and now < cached[0]:
            return dict(cached[1])
        result = self._probe_acp_session(executable)
        ttl = 300.0 if result.get("available") else 15.0
        self._acp_probe_cache = (now + ttl, dict(result))
        return result

    def _probe_acp_session(self, executable: str) -> dict[str, object]:
        if not executable:
            return {
                "available": False,
                "reason_code": "grok_acp_probe_failed",
                "detail": "Grok executable is unavailable.",
            }
        command = _grok_acp_command(
            [executable],
            self._cli_config,
            permission_mode=self._permissions.mode,
        )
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
                timeout_seconds=12,
            ) as probe:
                initialized = probe.request(
                    "initialize",
                    {
                        "protocolVersion": 1,
                        "clientCapabilities": {},
                        "clientInfo": {
                            "name": "lumina-lite-capability-probe",
                            "title": "Lumina Lite",
                            "version": "1",
                        },
                    },
                )
                init_result = self._acp_result(
                    initialized,
                    "initialize",
                )
                auth_methods = init_result.get("authMethods")
                method_ids = {
                    str(item.get("id") or "")
                    for item in auth_methods
                    if isinstance(item, dict)
                } if isinstance(auth_methods, list) else set()
                preferred_auth = (
                    "xai.api_key"
                    if self._cli_config.api_key
                    else "grok.com"
                )
                if preferred_auth not in method_ids:
                    raise RuntimeError(
                        f"Grok ACP auth method is unavailable: "
                        f"{preferred_auth}"
                    )
                self._acp_result(
                    probe.request(
                        "authenticate",
                        {
                            "methodId": preferred_auth,
                            "_meta": {"headless": True},
                        },
                    ),
                    "authenticate",
                )
                session = self._acp_result(
                    probe.request(
                        "session/new",
                        {
                            "cwd": str(probe_root),
                            "mcpServers": [],
                        },
                    ),
                    "session/new",
                )
                if not str(session.get("sessionId") or ""):
                    raise RuntimeError(
                        "Grok ACP session/new did not return a session id."
                    )
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            return {
                "available": False,
                "reason_code": "grok_acp_probe_failed",
                "detail": str(exc),
            }
        return {"available": True, "reason_code": "", "detail": ""}

    def _inspect_isolation(self, executable: str) -> dict[str, object]:
        if not executable:
            return {
                "available": False,
                "reason_code": "grok_inspect_failed",
                "detail": "Grok executable is unavailable.",
            }
        inspect_command = _grok_acp_command(
            [executable],
            CliProviderConfig(),
            permission_mode=self._permissions.mode,
        )
        inspect_command[-2:] = ["inspect", "--json"]
        try:
            completed = run_external_process(
                platform_process_command(inspect_command),
                cwd=self._workspace_root,
                env=self._process_env(),
                capture_output=True,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return {
                "available": False,
                "reason_code": "grok_inspect_failed",
                "detail": str(exc),
            }
        if completed.returncode != 0:
            detail = "\n".join(
                part.strip()
                for part in (completed.stdout, completed.stderr)
                if isinstance(part, str) and part.strip()
            )
            return {
                "available": False,
                "reason_code": "grok_inspect_failed",
                "detail": detail,
            }
        try:
            payload = strict_json_loads(completed.stdout)
        except (JsonDocumentError, TypeError):
            return {
                "available": False,
                "reason_code": "grok_inspect_failed",
                "detail": "Grok inspect did not return valid JSON.",
            }
        if not isinstance(payload, dict):
            return {
                "available": False,
                "reason_code": "grok_inspect_failed",
                "detail": "Grok inspect returned an invalid document.",
            }
        violations = _grok_isolation_violations(
            payload,
            controlled_config=self._account_home() / "config.toml",
        )
        if violations:
            return {
                "available": False,
                "reason_code": "grok_extensions_not_isolated",
                "detail": "; ".join(violations),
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
        if method == "session/request_permission" and "id" in message:
            state.permission_question = self._grok_permission_question(message.get("id"), params)
            return
        if method != "session/update":
            return
        update = params.get("update")
        if not isinstance(update, dict):
            return
        update_type = str(update.get("sessionUpdate") or "")
        if update_type == "agent_message_chunk":
            content = update.get("content")
            delta = str(content.get("text") or "") if isinstance(content, dict) else ""
            if delta:
                state.append_output(delta)
                self._stream_router.publish_output(delta)
        elif update_type == "usage_update":
            state.record_usage(update)

    def _grok_permission_question(
        self,
        request_id: Any,
        params: dict[str, Any],
    ) -> CliPermissionQuestion:
        tool_call = params.get("toolCall")
        if not isinstance(tool_call, dict):
            tool_call = {}
        kind = str(tool_call.get("kind") or "").strip().lower()
        title = str(tool_call.get("title") or "Grok Build 请求使用工具。").strip()
        raw_input = tool_call.get("rawInput")
        tool_input = dict(raw_input) if isinstance(raw_input, dict) else {}
        locations = tool_call.get("locations")
        location_paths = [
            str(item.get("path") or "")
            for item in locations
            if isinstance(item, dict) and item.get("path")
        ] if isinstance(locations, list) else []
        if location_paths:
            tool_input["file_path"] = location_paths
        if kind == "execute":
            tool = "CommandExecution"
        elif kind in {"edit", "delete", "move"}:
            tool = "FileChange"
        elif kind in {"read", "search", "fetch"}:
            tool = "Read"
        else:
            tool = title
        raw_options = params.get("options")
        options = [item for item in raw_options if isinstance(item, dict)] if isinstance(raw_options, list) else []
        labels = [str(item.get("name") or item.get("optionId") or "") for item in options]
        return CliPermissionQuestion(
            text=f"Grok Build 请求：{title}",
            options=[label for label in labels if label],
            options_raw=options,
            tool=tool,
            tool_input=tool_input,
            protocol="grok_acp",
            protocol_request_id=request_id,
            detail=_permission_tool_detail(tool, tool_input),
        )

    def _permission_payload(
        self,
        answer: str,
        command: list[str],
        question: CliPermissionQuestion,
    ) -> str:
        del command
        normalized = answer.strip().lower()
        allow = normalized in {"yes", "allow", "accept", "yes-always", "always"}
        options = [item for item in question.options_raw if isinstance(item, dict)]
        desired_kind = "allow_once" if allow else "reject_once"
        selected = next(
            (item for item in options if str(item.get("kind") or "") == desired_kind),
            None,
        )
        if selected is None and not allow:
            selected = next(
                (item for item in options if str(item.get("kind") or "").startswith("reject")),
                None,
            )
        if selected is None and allow:
            selected = next(
                (item for item in options if str(item.get("kind") or "").startswith("allow")),
                None,
            )
        option_id = str(selected.get("optionId") or "") if selected is not None else ""
        outcome: dict[str, Any]
        if option_id:
            outcome = {"outcome": "selected", "optionId": option_id}
        else:
            outcome = {"outcome": "cancelled"}
        return json.dumps(
            {
                "jsonrpc": "2.0",
                "id": question.protocol_request_id,
                "result": {"outcome": outcome},
            },
            ensure_ascii=False,
        ) + "\n"

    def _run_process(
        self,
        command: list[str],
        prompt: str,
        *,
        request: AgentExecutionRequest,
        execution_token: int,
    ) -> "CliProcessResult":
        del request
        isolation = self._inspect_isolation(command[0] if command else "")
        if not isolation["available"]:
            raise RuntimeError(
                "Grok isolation preflight failed: "
                f"{isolation['reason_code']}: {isolation['detail']}"
            )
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
            protocol="Grok ACP",
        )
        try:
            init_response = self._acp_request(
                monitor,
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "lumina-lite", "title": "Lumina Lite", "version": "1"},
                },
            )
            init_result = self._acp_result(init_response, "initialize")
            auth_methods = init_result.get("authMethods")
            method_ids = {
                str(item.get("id") or "")
                for item in auth_methods
                if isinstance(item, dict)
            } if isinstance(auth_methods, list) else set()
            preferred_auth = "xai.api_key" if self._cli_config.api_key else "grok.com"
            if preferred_auth not in method_ids:
                raise RuntimeError("Run `grok login` first, or configure an xAI API key.")
            self._acp_result(
                self._acp_request(
                    monitor,
                    "authenticate",
                    {"methodId": preferred_auth, "_meta": {"headless": True}},
                ),
                "authenticate",
            )
            session_result = self._acp_result(
                self._acp_request(
                    monitor,
                    "session/new",
                    {"cwd": str(self._workspace_root), "mcpServers": []},
                ),
                "session/new",
            )
            session_id = str(session_result.get("sessionId") or "")
            if not session_id:
                raise RuntimeError("Grok ACP did not return a session id.")
            prompt_result = self._acp_result(
                self._acp_request(
                    monitor,
                    "session/prompt",
                    {"sessionId": session_id, "prompt": [{"type": "text", "text": prompt}]},
                ),
                "session/prompt",
            )
            stop_reason = str(prompt_result.get("stopReason") or "")
            if stop_reason in {"cancelled", "refusal"}:
                state.set_cli_error(f"Grok ACP stopped: {stop_reason}")
            if not state.cli_reported_error:
                state.set_result("".join(state.output_parts))
            state.saw_result = True
        finally:
            session.finish(close_input=True, wait_seconds=1)
        monitor.drain_all()
        return CliProcessResult(
            return_code=0 if state.saw_result and not state.cli_reported_error else (proc.returncode or -1),
            state=state,
            permission_question=state.permission_question,
        )

    def _acp_request(
        self,
        monitor: CliProcessMonitor,
        method: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        request_id = f"grok-{uuid4().hex}"
        monitor.state.expect_json_rpc_response(request_id)
        write_json_process_message(
            monitor.process,
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
            protocol="Grok ACP",
        )
        return monitor.wait_for_value(
            lambda: monitor.state.take_json_rpc_response(request_id),
            exit_error=f"Grok ACP exited during {method}.",
            timeout_command=["grok", "agent", "stdio"],
        )

    @staticmethod
    def _acp_result(response: dict[str, Any], method: str) -> dict[str, Any]:
        if response.get("error"):
            raise RuntimeError(f"Grok ACP {method} failed: {_message_error_text(response)}")
        result = response.get("result")
        return result if isinstance(result, dict) else {}


def _grok_isolation_violations(
    payload: dict[str, Any],
    *,
    controlled_config: Path,
) -> list[str]:
    violations: list[str] = []
    for field in (
        "hooks",
        "plugins",
        "marketplaces",
        "mcpServers",
        "lspServers",
    ):
        value = payload.get(field)
        if isinstance(value, list) and value:
            violations.append(f"{field}={len(value)}")

    external_compat = payload.get("externalCompat")
    if isinstance(external_compat, dict):
        cells = external_compat.get("cells")
        enabled_cells = [
            item
            for item in cells
            if isinstance(item, dict) and item.get("enabled") is True
        ] if isinstance(cells, list) else []
        if external_compat.get("remoteSettingsLoaded") is True:
            violations.append("externalCompat.remoteSettingsLoaded")
        if enabled_cells:
            labels = sorted(
                {
                    f"{item.get('vendor', '?')}.{item.get('surface', '?')}"
                    for item in enabled_cells
                }
            )
            violations.append(f"externalCompat={','.join(labels)}")

    for field in ("skills", "agents"):
        value = payload.get(field)
        if not isinstance(value, list):
            continue
        external_items = [
            item
            for item in value
            if isinstance(item, dict)
            and isinstance(item.get("source"), dict)
            and str(item["source"].get("type") or "").lower() != "builtin"
        ]
        if external_items:
            violations.append(f"external_{field}={len(external_items)}")

    config_sources = payload.get("configSources")
    layers = (
        config_sources.get("layers")
        if isinstance(config_sources, dict)
        else None
    )
    expected = controlled_config.resolve(strict=False)
    unexpected_layers: list[str] = []
    if isinstance(layers, list):
        for item in layers:
            if not isinstance(item, dict):
                unexpected_layers.append("<invalid>")
                continue
            raw_path = str(item.get("path") or "").strip()
            if not raw_path:
                unexpected_layers.append("<missing>")
                continue
            try:
                layer_path = Path(raw_path).resolve(strict=False)
            except (OSError, RuntimeError):
                unexpected_layers.append(raw_path)
                continue
            if layer_path != expected:
                unexpected_layers.append(raw_path)
    if unexpected_layers:
        violations.append(f"unexpected_config_layers={len(unexpected_layers)}")
    return violations
