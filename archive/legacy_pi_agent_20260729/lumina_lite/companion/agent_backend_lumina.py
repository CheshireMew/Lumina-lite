from __future__ import annotations

# Archived when PiAgentBackend replaced the Python Lumina Agent backend.

import json
import os
import sys
from pathlib import Path
from typing import Any

from lumina_lite.companion.action_executor import ActionResult
from lumina_lite.companion.agent_backend_base import ExternalCliBackendBase
from lumina_lite.companion.agent_cli_protocol import (
    LUMINA_AGENT_CLI,
    _first_json_text,
    _message_error_text,
    default_agent_cli_argv,
)
from lumina_lite.companion.agent_models import AgentExecutionRequest, CliRunState
from lumina_lite.companion.events import EventBus
from lumina_lite.config.models import CliProviderConfig


class LuminaAgentBackend(ExternalCliBackendBase):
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
            engine=LUMINA_AGENT_CLI,
            events=events,
            workspace_root=workspace_root,
            state_root=state_root,
            allow_shell=allow_shell,
            timeout_seconds=timeout_seconds,
            cli_config=cli_config,
            auth_mode=auth_mode,
            permission_mode=permission_mode,
        )

    def _command(self) -> list[str]:
        return list(default_agent_cli_argv(LUMINA_AGENT_CLI))

    def _process_env(self) -> dict[str, str]:
        env = super()._process_env()
        if not getattr(sys, "frozen", False):
            project_root = str(Path(__file__).resolve().parents[2])
            existing = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = project_root + (os.pathsep + existing if existing else "")
        return env

    def capability_status(self) -> dict[str, object]:
        status = super().capability_status()
        configuration_error = self._configuration_error()
        if configuration_error:
            status.update({"available": False, "reason": "config_missing"})
        return status

    def _run_cli(
        self,
        request: AgentExecutionRequest,
        *,
        execution_token: int,
    ) -> ActionResult:
        configuration_error = (
            self._configuration_error()
            if not request.actions
            else ""
        )
        if configuration_error:
            return ActionResult(
                tool=self.engine,
                ok=False,
                error=configuration_error,
                error_type="config_missing",
                summary=self._summary(),
            )
        return super()._run_cli(request, execution_token=execution_token)

    def _configuration_error(self) -> str:
        if (
            not self._cli_config.api_key
            or not self._cli_config.base_url
            or not self._cli_config.model
        ):
            return "execution API configuration is incomplete"
        return ""

    def _input_payload(
        self,
        prompt: str,
        command: list[str],
        request: AgentExecutionRequest,
    ) -> str:
        del command
        return json.dumps(
            {
                "type": "task",
                "prompt": prompt,
                "actions": [
                    {"tool": action.tool, "arguments": action.arguments}
                    for action in (request.actions or [])
                ],
                "workspace": str(self._workspace_root),
                "allow_shell": self._allow_shell,
                "permission_mode": self._permissions.mode,
                "timeout_seconds": self._timeout_seconds,
                "provider": {
                    "base_url": self._cli_config.base_url,
                    "api_key": self._cli_config.api_key,
                    "model": self._cli_config.model,
                },
            },
            ensure_ascii=False,
        ) + "\n"

    def _keep_stdin_open(self, command: list[str]) -> bool:
        del command
        return True

    def _handle_json_message(self, message: dict[str, Any], state: CliRunState) -> None:
        message_type = str(message.get("type") or "")
        if message_type == "result":
            state.saw_result = True
            if not bool(message.get("ok", True)):
                state.set_cli_error(_message_error_text(message))
                return
            result_text = _first_json_text(message, keys=("summary", "result", "message", "output"))
            if result_text:
                state.set_result(result_text)
            return
        if message_type == "error":
            state.set_cli_error(_message_error_text(message))
            return
        super()._handle_json_message(message, state)
