from __future__ import annotations

from pathlib import Path

from lumina_lite.companion.agent_cli_protocol import default_agent_cli_argv
from lumina_lite.companion.agent_control import agent_mode_enabled, tool_availability
from lumina_lite.companion.runtime_contracts import (
    ChatProviderSetupSnapshot,
    ExecutionSetupSnapshot,
    SetupSnapshot,
    WorkspaceSetupSnapshot,
)
from lumina_lite.config.ai_connections import resolve_cli_connection
from lumina_lite.config.chat_availability import resolve_chat_availability
from lumina_lite.config.models import AppConfig


def build_setup_snapshot(
    config: AppConfig,
    *,
    workspace_root: Path,
) -> SetupSnapshot:
    agent = config.agent
    agent_is_enabled = agent_mode_enabled(config)
    chat_availability = resolve_chat_availability(config)
    execution_connection = resolve_cli_connection(
        config.ai,
        agent.cli_id,
        agent.auth_mode,
    )
    workspace: WorkspaceSetupSnapshot = {
        "path": str(workspace_root),
        "exists": workspace_root.is_dir(),
        "created": False,
        "error": "",
    }
    required_tools: dict[str, dict[str, object]] = {}
    if agent_is_enabled:
        default_command = default_agent_cli_argv(agent.cli_id)
        executable = str(default_command[0]) if default_command else agent.cli_id
        required_tools[executable] = tool_availability(executable)
    chat_provider: ChatProviderSetupSnapshot = {
        **chat_availability.to_dict(),
        "verification_revision": config.ai.chat_verification_revision,
    }
    execution: ExecutionSetupSnapshot = {
        "cli_id": agent.cli_id,
        "auth_mode": agent.auth_mode,
        "required": agent_is_enabled,
        "profile_id": execution_connection.profile_id,
        "name": execution_connection.name,
        "configured": not agent_is_enabled or execution_connection.available,
        "available": execution_connection.available,
        "reason": execution_connection.reason,
        "reason_code": execution_connection.reason_code,
        "credential_source": execution_connection.credential_source,
    }
    return {
        "tools": required_tools,
        "workspace_exists": workspace["exists"],
        "workspace_required": agent_is_enabled,
        "workspace": workspace,
        "chat_provider": chat_provider,
        "execution": execution,
    }
