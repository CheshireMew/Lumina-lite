from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from lumina_lite.atomic_io import atomic_write_text
from lumina_lite.companion.agent_backend_base import ExternalCliBackendBase
from lumina_lite.companion.agent_cli_protocol import (
    CLAUDE_CLI_ARGV_POLICY,
    CLAUDE_CODE_ENGINE,
    _assistant_text_blocks,
    _augment_claude_command,
    _detect_cli_permission_question,
    _first_json_text,
    _message_error_text,
    _uses_stream_json_input,
)
from lumina_lite.companion.agent_models import (
    AgentExecutionRequest,
    CliPermissionQuestion,
    CliRunState,
)
from lumina_lite.config.models import CliProviderConfig
from lumina_lite.contracts.events import EventBus
from lumina_lite.subprocess_environment import run_external_process

_CLAUDE_SETTINGS = """{
  "hooks": {},
  "enabledPlugins": {},
  "permissions": {
    "deny": [
      "Bash(*)",
      "WebFetch(*)",
      "WebSearch(*)"
    ]
  }
}
"""
_CLAUDE_MCP_CONFIG = """{
  "mcpServers": {}
}
"""


class ClaudeCodeBackend(ExternalCliBackendBase):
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
        if str(auth_mode or "").strip().lower() != "api":
            raise ValueError(
                "Claude Code only supports Lumina's isolated API connection."
            )
        super().__init__(
            engine=CLAUDE_CODE_ENGINE,
            events=events,
            workspace_root=workspace_root,
            state_root=state_root,
            allow_shell=allow_shell,
            timeout_seconds=timeout_seconds,
            cli_config=cli_config,
            auth_mode=auth_mode,
            permission_mode=permission_mode,
        )
        self._help_probe_lock = threading.RLock()
        self._help_probe_key: tuple[str, tuple[str, ...]] | None = None
        self._help_probe_result: tuple[str, ...] | None = None
        self._help_probe_succeeded = False
        self._help_probe_deadline = 0.0
        self._prepare_isolated_home()

    def _command(self) -> list[str]:
        command = [CLAUDE_CLI_ARGV_POLICY.default_executable]
        command = _augment_claude_command(
            command,
            self._cli_config,
            permission_mode=self._permissions.mode,
            allow_shell=self._allow_shell,
            session_id=self._cli_session_id,
        )
        command.extend(
            (
                "--settings",
                str(self._claude_settings_path()),
                "--setting-sources",
                "user",
                "--mcp-config",
                str(self._claude_mcp_path()),
                "--strict-mcp-config",
            )
        )
        return command

    def capability_status(self) -> dict[str, object]:
        status = super().capability_status()
        if not bool(status.get("available")):
            return status
        executable = str(status.get("resolved_path") or "").strip()
        if not executable:
            status.update(
                {
                    "available": False,
                    "reason": "not_found",
                }
            )
            return status
        missing = self._unsupported_command_options(executable)
        if missing is None:
            status.update(
                {
                    "available": False,
                    "reason": "help_probe_failed",
                    "detail": "无法读取 Claude Code CLI 的参数帮助。",
                }
            )
        elif missing:
            status.update(
                {
                    "available": False,
                    "reason": "unsupported_cli_options",
                    "detail": (
                        "当前 Claude Code CLI 不支持 Lumina 需要的参数："
                        + ", ".join(missing)
                    ),
                }
            )
        return status

    def _unsupported_command_options(
        self,
        executable: str,
    ) -> tuple[str, ...] | None:
        command = self._command()
        required = tuple(
            option
            for option in sorted(CLAUDE_CLI_ARGV_POLICY.owned_options)
            if option in command and option != "--permission-prompt-tool"
        )
        cache_key = (executable, required)
        with self._help_probe_lock:
            if (
                self._help_probe_key == cache_key
                and time.monotonic() < self._help_probe_deadline
            ):
                return (
                    self._help_probe_result
                    if self._help_probe_succeeded
                    else None
                )
            try:
                completed = run_external_process(
                    [executable, "--help"],
                    env=self._process_env(),
                    capture_output=True,
                    text=True,
                    timeout=3,
                )
            except (OSError, subprocess.TimeoutExpired):
                result = None
            else:
                if completed.returncode != 0:
                    result = None
                else:
                    help_text = "\n".join(
                        part
                        for part in (
                            str(completed.stdout or ""),
                            str(completed.stderr or ""),
                        )
                        if part
                    )
                    result = tuple(
                        option for option in required if option not in help_text
                    )
            self._help_probe_key = cache_key
            self._help_probe_result = result
            self._help_probe_succeeded = result is not None
            self._help_probe_deadline = time.monotonic() + (
                30.0 if result is not None else 5.0
            )
            return result

    def _process_env(self) -> dict[str, str]:
        self._prepare_isolated_home()
        env = super()._process_env()
        home = str(self._claude_home())
        env["CLAUDE_CONFIG_DIR"] = home
        env["HOME"] = home
        env["USERPROFILE"] = home
        env["DISABLE_AUTOUPDATER"] = "1"
        env["DISABLE_ERROR_REPORTING"] = "1"
        env["DISABLE_TELEMETRY"] = "1"
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        env["CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY"] = "1"
        env.update(self._claude_env_overrides())
        env["NO_COLOR"] = "1"
        env["NODE_NO_WARNINGS"] = "1"
        return env

    def _claude_home(self) -> Path:
        return self._state_root / "claude-home"

    def _claude_settings_path(self) -> Path:
        return self._claude_home() / "settings.json"

    def _claude_mcp_path(self) -> Path:
        return self._claude_home() / "mcp.json"

    def _prepare_isolated_home(self) -> None:
        home = self._claude_home()
        home.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self._claude_settings_path(), _CLAUDE_SETTINGS)
        atomic_write_text(self._claude_mcp_path(), _CLAUDE_MCP_CONFIG)

    def _claude_env_overrides(self) -> dict[str, str]:
        if self._auth_mode != "api":
            return {}
        config = self._cli_config
        values: dict[str, str] = {}
        if config.base_url:
            values["ANTHROPIC_BASE_URL"] = config.base_url
        if config.api_key:
            values["ANTHROPIC_AUTH_TOKEN"] = config.api_key
            values["ANTHROPIC_API_KEY"] = config.api_key
        if config.model:
            values["ANTHROPIC_MODEL"] = config.model
        if config.heavy_model:
            values["ANTHROPIC_DEFAULT_OPUS_MODEL"] = config.heavy_model
        if config.balanced_model:
            values["ANTHROPIC_DEFAULT_SONNET_MODEL"] = config.balanced_model
        if config.light_model:
            values["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = config.light_model
        if config.subagent_model:
            values["CLAUDE_CODE_SUBAGENT_MODEL"] = config.subagent_model
        if config.effort_level:
            values["CLAUDE_CODE_EFFORT_LEVEL"] = config.effort_level
        return values

    def _input_payload(
        self,
        prompt: str,
        command: list[str],
        request: AgentExecutionRequest,
    ) -> str:
        del request
        if _uses_stream_json_input(command):
            message = {"type": "user", "message": {"role": "user", "content": prompt}}
            return json.dumps(message, ensure_ascii=False) + "\n"
        return prompt

    def _permission_payload(
        self,
        answer: str,
        command: list[str],
        question: CliPermissionQuestion,
    ) -> str:
        if question.protocol == "claude_control":
            normalized = answer.strip().lower()
            if normalized in {"yes", "allow", "accept"}:
                permission_response: dict[str, Any] = {
                    "behavior": "allow",
                    "updatedInput": question.tool_input,
                }
            else:
                permission_response = {
                    "behavior": "deny",
                    "message": str(
                        question.tool_input.get("lumina_denial_reason")
                        or "用户拒绝了这次操作。请不要重试同一工作区外写操作。"
                    ),
                }
            message = {
                "type": "control_response",
                "response": {
                    "subtype": "success",
                    "request_id": question.protocol_request_id,
                    "response": permission_response,
                },
            }
            return json.dumps(message, ensure_ascii=False) + "\n"
        return super()._permission_payload(answer, command, question)

    def _keep_stdin_open(self, command: list[str]) -> bool:
        return _uses_stream_json_input(command)

    def _handle_json_message(self, message: dict[str, Any], state: CliRunState) -> None:
        message_type = str(message.get("type") or "")
        if message_type == "control_request":
            question = _detect_cli_permission_question(message)
            if question is not None:
                state.permission_question = question
            return
        if message_type == "assistant":
            for text in _assistant_text_blocks(message):
                state.append_output(text)
                self._stream_router.publish_output(text)
            return
        if message_type == "system":
            return
        if message_type == "user":
            for error in _tool_result_errors(message):
                state.append_tool_error(error)
            return
        if message_type == "result":
            state.saw_result = True
            if message.get("is_error") or str(message.get("subtype") or "").startswith("error"):
                state.set_cli_error(_message_error_text(message))
            else:
                result_text = _first_json_text(message, keys=("result", "summary", "message", "output", "text"))
                if result_text:
                    state.set_result(result_text)
            return
        if message_type in {"error", "failure"}:
            state.set_cli_error(_message_error_text(message))
            return
        super()._handle_json_message(message, state)


def _tool_result_errors(message: dict[str, Any]) -> list[str]:
    payload = message.get("message")
    if not isinstance(payload, dict):
        return []
    content = payload.get("content")
    if not isinstance(content, list):
        return []
    errors: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        if str(item.get("type") or "") != "tool_result" or not bool(item.get("is_error")):
            continue
        detail = item.get("content")
        if isinstance(detail, str):
            text = detail.strip()
        else:
            text = json.dumps(detail, ensure_ascii=False, default=str)
        if text:
            if text.startswith("<tool_use_error>") and text.endswith("</tool_use_error>"):
                text = text[len("<tool_use_error>") : -len("</tool_use_error>")].strip()
            errors.append(text)
    return errors
