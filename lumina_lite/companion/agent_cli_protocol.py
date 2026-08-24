from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lumina_lite.companion.agent_models import (
    AgentExecutionRequest,
    CliPermissionQuestion,
    CliRunState,
)
from lumina_lite.companion.failure_classification import (
    looks_like_configuration_failure,
    looks_like_dependency_failure,
)
from lumina_lite.config.lumina_cli_runtime import lumina_cli_command
from lumina_lite.config.models import CliProviderConfig
from lumina_lite.toml_values import escape_basic_string

LUMINA_CLI_ENGINE = "lumina_cli"
CLAUDE_CODE_ENGINE = "claude_code"
CODEX_CLI_ENGINE = "codex_cli"
GROK_BUILD_ENGINE = "grok_build"
SUPPORTED_AGENT_CLIS = frozenset(
    {LUMINA_CLI_ENGINE, CLAUDE_CODE_ENGINE, CODEX_CLI_ENGINE, GROK_BUILD_ENGINE}
)
CLI_LINE_TIMEOUT_SECONDS = 0.1
CLI_METADATA_NODE_LIMIT = 1_024


def normalize_cli_id(value: str) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_")
    aliases = {
        "claude": CLAUDE_CODE_ENGINE,
        "claude_cli": CLAUDE_CODE_ENGINE,
        "claude_code_cli": CLAUDE_CODE_ENGINE,
        "codex": CODEX_CLI_ENGINE,
        "grok": GROK_BUILD_ENGINE,
        "grok_cli": GROK_BUILD_ENGINE,
        "grok_build_cli": GROK_BUILD_ENGINE,
        "lumina": LUMINA_CLI_ENGINE,
        "builtin": LUMINA_CLI_ENGINE,
    }
    candidate = aliases.get(normalized, normalized)
    return candidate if candidate in SUPPORTED_AGENT_CLIS else LUMINA_CLI_ENGINE


@dataclass(frozen=True)
class _CliArgvPolicy:
    """Product-owned argv shape; a custom setting may replace only argv[0]."""

    default_executable: str
    fixed_arguments: tuple[str, ...]
    owned_options: frozenset[str]


CLAUDE_CLI_ARGV_POLICY = _CliArgvPolicy(
    default_executable="claude",
    fixed_arguments=(
        "--output-format",
        "stream-json",
        "--input-format",
        "stream-json",
        "--permission-prompt-tool",
        "stdio",
        "--print",
        "--verbose",
        "--safe-mode",
        "--no-session-persistence",
        "--disable-slash-commands",
        "--no-chrome",
    ),
    owned_options=frozenset(
        {
            "--output-format",
            "--input-format",
            "--permission-prompt-tool",
            "--print",
            "--verbose",
            "--safe-mode",
            "--no-session-persistence",
            "--disable-slash-commands",
            "--no-chrome",
            "--permission-mode",
            "--tools",
            "--allowedTools",
            "--model",
            "--effort",
            "--session-id",
            "--settings",
            "--setting-sources",
            "--mcp-config",
            "--strict-mcp-config",
        }
    ),
)

CODEX_CLI_ARGV_POLICY = _CliArgvPolicy(
    default_executable="codex",
    fixed_arguments=("app-server", "--stdio"),
    owned_options=frozenset(
        {
            "-c",
            "--disable",
            "--strict-config",
        }
    ),
)

GROK_CLI_ARGV_POLICY = _CliArgvPolicy(
    default_executable="grok",
    fixed_arguments=("agent", "stdio"),
    owned_options=frozenset(
        {
            "--no-auto-update",
            "--no-subagents",
            "--no-memory",
            "--disable-web-search",
            "--tools",
            "--deny",
            "--permission-mode",
            "--model",
            "--reasoning-effort",
        }
    ),
)


def default_agent_cli_argv(cli_id: str) -> tuple[str, ...]:
    normalized = normalize_cli_id(cli_id)
    if normalized == LUMINA_CLI_ENGINE:
        return lumina_cli_command()
    if normalized == CLAUDE_CODE_ENGINE:
        policy = CLAUDE_CLI_ARGV_POLICY
        return (policy.default_executable, *policy.fixed_arguments)
    if normalized == CODEX_CLI_ENGINE:
        policy = CODEX_CLI_ARGV_POLICY
        return (policy.default_executable, *policy.fixed_arguments)
    if normalized == GROK_BUILD_ENGINE:
        policy = GROK_CLI_ARGV_POLICY
        return (policy.default_executable, *policy.fixed_arguments)
    return ()


def _augment_claude_command(
    command: list[str],
    config: CliProviderConfig,
    *,
    permission_mode: str,
    allow_shell: bool = False,
    session_id: str,
) -> list[str]:
    policy = CLAUDE_CLI_ARGV_POLICY
    augmented = _fixed_cli_argv(command, policy)
    if not augmented:
        return []
    if session_id:
        _append_owned_option(augmented, policy, "--session-id", session_id)
    if config.model:
        _append_owned_option(augmented, policy, "--model", config.model)
    if config.effort_level:
        _append_owned_option(augmented, policy, "--effort", config.effort_level)
    claude_permission = _claude_permission_mode(permission_mode)
    if claude_permission:
        _append_owned_option(augmented, policy, "--permission-mode", claude_permission)
    tools = _claude_tools(permission_mode, allow_shell=allow_shell)
    if tools:
        _append_owned_option(augmented, policy, "--tools", ",".join(tools))
    allowed_tools = _claude_allowed_tools(permission_mode)
    if allowed_tools:
        _append_owned_option(augmented, policy, "--allowedTools", ",".join(allowed_tools))
    return augmented


def _codex_app_server_command(command: list[str], config: CliProviderConfig) -> list[str]:
    policy = CODEX_CLI_ARGV_POLICY
    executable = _registry_executable(command, policy)
    if not executable:
        return []
    augmented = [executable, *policy.fixed_arguments]
    if config.base_url:
        provider_id = "lumina_execution"
        for value in (
            f'model_provider="{provider_id}"',
            f'model_providers.{provider_id}.name="Lumina execution provider"',
            f'model_providers.{provider_id}.base_url="{_toml_inline_string_value(config.base_url)}"',
            f'model_providers.{provider_id}.env_key="OPENAI_API_KEY"',
            f'model_providers.{provider_id}.wire_api="responses"',
        ):
            _append_owned_option(augmented, policy, "-c", value)
    return augmented


def _grok_acp_command(
    command: list[str],
    config: CliProviderConfig,
    *,
    permission_mode: str,
) -> list[str]:
    policy = GROK_CLI_ARGV_POLICY
    executable = _registry_executable(command, policy)
    if not executable:
        return []
    augmented = [executable]
    for option in (
        "--no-auto-update",
        "--no-subagents",
        "--no-memory",
        "--disable-web-search",
    ):
        _append_owned_flag(augmented, policy, option)
    _append_owned_option(
        augmented,
        policy,
        "--tools",
        "Read,Edit,Write,Glob,Grep,LS",
    )
    for rule in ("Bash(*)", "MCPTool(*)"):
        _append_owned_option(augmented, policy, "--deny", rule)
    _append_owned_option(
        augmented,
        policy,
        "--permission-mode",
        "plan" if permission_mode == "plan" else "default",
    )
    if config.model:
        _append_owned_option(augmented, policy, "--model", config.model)
    if config.effort_level:
        _append_owned_option(augmented, policy, "--reasoning-effort", config.effort_level)
    augmented.extend(policy.fixed_arguments)
    return augmented


def _fixed_cli_argv(command: list[str], policy: _CliArgvPolicy) -> list[str]:
    executable = _registry_executable(command, policy)
    if not executable:
        return []
    return [executable, *policy.fixed_arguments]


def _registry_executable(command: list[str], policy: _CliArgvPolicy) -> str:
    if not command:
        return ""
    # The executable is the only user-selectable part. Discarding every later
    # token also rejects future CLI flags that could add roots, load hooks/MCP,
    # override tool permissions, or write output outside the authorized root.
    return str(command[0]).strip()


def _append_owned_option(
    command: list[str],
    policy: _CliArgvPolicy,
    option: str,
    value: str,
) -> None:
    if option not in policy.owned_options:
        raise ValueError(f"CLI option is not product-owned for this engine: {option}")
    command.extend((option, value))


def _append_owned_flag(
    command: list[str],
    policy: _CliArgvPolicy,
    option: str,
) -> None:
    if option not in policy.owned_options:
        raise ValueError(f"CLI option is not product-owned for this engine: {option}")
    command.append(option)


def _normalize_permission_mode(value: str) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_")
    if normalized in {"auto", "automatic", "full_auto", "workspace_auto"}:
        return "auto"
    if normalized in {"edit", "edits", "accept_edits", "acceptedits"}:
        return "accept_edits"
    return "plan"


def _claude_permission_mode(permission_mode: str) -> str:
    if permission_mode in {"accept_edits", "auto"}:
        return "manual"
    return "plan"


def _claude_tools(permission_mode: str, *, allow_shell: bool = False) -> list[str]:
    tools = ["Read", "Grep", "Glob", "LS"]
    if permission_mode in {"accept_edits", "auto"}:
        tools.extend(("Edit", "Write"))
        if allow_shell:
            tools.append("Bash")
    return tools


def _claude_allowed_tools(permission_mode: str) -> list[str]:
    del permission_mode
    return ["Read", "Grep", "Glob", "LS"]


def _codex_permission_options(permission_mode: str) -> tuple[str, str]:
    if permission_mode == "plan":
        return "read-only", "never"
    if permission_mode == "accept_edits":
        return "workspace-write", "on-request"
    if permission_mode == "auto":
        return "workspace-write", "never"
    return "read-only", "never"


def _toml_inline_string_value(value: str) -> str:
    return escape_basic_string(value)


def _command_display(command: list[str]) -> str:
    return " ".join(_redact_command_display(command))


def _redact_command_display(command: list[str]) -> list[str]:
    return [_redact_inline_secret(part) for part in command]


def _redact_inline_secret(value: str) -> str:
    markers = ("api_key=", "apikey=", "auth_token=", "token=", "key=")
    lower = value.lower()
    if any(marker in lower for marker in markers):
        return value.split("=", 1)[0] + "=[redacted]" if "=" in value else "[redacted]"
    return value


def _diagnostic_process_environment(environment: dict[str, str]) -> dict[str, str]:
    prefixes = (
        "ANTHROPIC_",
        "CLAUDE_",
        "OPENAI_",
        "XAI_",
        "LUMINA_",
        "NO_COLOR",
        "NODE_NO_WARNINGS",
    )
    result: dict[str, str] = {}
    for key, value in sorted(environment.items()):
        if not key.upper().startswith(prefixes):
            continue
        normalized = key.upper()
        if normalized.endswith(("API_KEY", "AUTH_TOKEN", "ACCESS_TOKEN", "_TOKEN", "PASSWORD", "SECRET")):
            result[key] = "[redacted]"
        else:
            result[key] = value
    return result


def _uses_stream_json_input(command: list[str]) -> bool:
    lowered = [part.lower() for part in command]
    for index, part in enumerate(lowered):
        if part == "--input-format" and index + 1 < len(lowered):
            return lowered[index + 1] == "stream-json"
        if part.startswith("--input-format="):
            return part.split("=", 1)[1] == "stream-json"
    return False


def _assistant_text_blocks(message: dict[str, Any]) -> list[str]:
    payload = message.get("message")
    if isinstance(payload, dict):
        content = payload.get("content")
    else:
        content = message.get("content")
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    texts: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = str(block.get("text") or "").strip()
            if text:
                texts.append(text)
    return texts


def _generic_json_text(message: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    for key in ("delta", "text", "output", "content", "message"):
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            texts.append(value.strip())
    return texts


def _collect_cli_metadata(message: dict[str, Any], state: CliRunState) -> None:
    pending: list[Any] = [message]
    visited = 0
    while pending and visited < CLI_METADATA_NODE_LIMIT:
        value = pending.pop()
        visited += 1
        if isinstance(value, dict):
            model = value.get("model")
            if isinstance(model, str):
                state.record_model(model)
            usage = value.get("usage")
            if isinstance(usage, dict):
                state.record_usage(usage)
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)


def _first_json_text(message: dict[str, Any], *, keys: tuple[str, ...]) -> str:
    for key in keys:
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            text = _first_json_text(value, keys=keys)
            if text:
                return text
    return ""


def _json_message_reports_error(message: dict[str, Any]) -> bool:
    if bool(message.get("is_error")) or bool(message.get("error")):
        return True
    status = str(message.get("status") or message.get("subtype") or "").lower()
    return status in {"error", "failed", "failure", "error_during_execution"}


def _detect_cli_permission_question(message: dict[str, Any]) -> CliPermissionQuestion | None:
    if str(message.get("type") or "") == "control_request":
        request = message.get("request")
        if isinstance(request, dict) and str(request.get("subtype") or "") == "can_use_tool":
            tool = str(request.get("tool_name") or request.get("tool") or "tool")
            tool_input = request.get("input")
            if not isinstance(tool_input, dict):
                tool_input = {}
            suggestions = request.get("permission_suggestions")
            if not isinstance(suggestions, list):
                suggestions = []
            detail = _permission_tool_detail(tool, tool_input)
            return CliPermissionQuestion(
                text=f'Claude Code 请求使用“{tool}”工具。',
            options=["允许一次", "拒绝"],
            options_raw=[
                {"label": "允许一次", "value": "yes"},
                {"label": "拒绝", "value": "no"},
                ],
                tool=tool,
                tool_input=dict(tool_input),
                protocol="claude_control",
                protocol_request_id=str(message.get("request_id") or ""),
                permission_suggestions=list(suggestions),
                detail=detail,
            )
    text = str(
        message.get("text")
        or message.get("prompt")
        or message.get("question")
        or message.get("message")
        or ""
    ).strip()
    raw_options = message.get("options")
    if text and isinstance(raw_options, list) and raw_options:
        options = [_option_label(option) for option in raw_options]
        tool = str(message.get("tool") or "")
        tool_input = message.get("tool_input")
        return CliPermissionQuestion(
            text=text,
            options=options,
            options_raw=raw_options,
            tool=tool,
            tool_input=dict(tool_input) if isinstance(tool_input, dict) else {},
        )
    return None


def _permission_tool_detail(tool: str, tool_input: dict[str, Any]) -> str:
    for key in ("file_path", "path", "cwd", "command", "source", "target"):
        value = tool_input.get(key)
        if isinstance(value, list):
            value = " ".join(str(part) for part in value)
        text = str(value or "").strip()
        if text:
            return f"{key}: {text}"
    return tool


def _option_label(option: Any) -> str:
    if isinstance(option, str):
        return option
    if isinstance(option, dict):
        return str(option.get("label") or option.get("value") or option)
    return str(option)


def _message_error_text(message: dict[str, Any]) -> str:
    for key in ("error", "message", "result", "summary"):
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return json.dumps(message, ensure_ascii=False)


def _cli_probe_failure_reason(output_text: str) -> str:
    text = output_text.lower()
    if not text:
        return "command_failed"
    if looks_like_dependency_failure(text):
        return "dependency_missing"
    if looks_like_configuration_failure(text, include_authentication=True):
        return "config_missing"
    if "access is denied" in text or "permission denied" in text or "拒绝访问" in text:
        return "permission_denied"
    return "command_failed"


def _external_cli_prompt(
    request: AgentExecutionRequest,
    *,
    workspace_root: Path,
    permission_mode: str,
    allow_shell: bool,
) -> str:
    lines = [
        "You are running inside Lumina Lite Agent mode.",
        f"Authorized workspace root: {workspace_root}",
        "You may inspect and read files outside the authorized workspace when needed.",
    ]
    if permission_mode == "plan":
        lines.append("This is read-only plan mode. Do not create, modify, move, or delete files.")
    else:
        lines.append("Create, modify, move, and delete files only inside the authorized workspace.")
    if allow_shell and permission_mode != "plan":
        lines.append(
            "Run commands from the authorized workspace and do not use a command to mutate paths outside it."
        )
    else:
        lines.append("Shell command execution is unavailable in this run.")
    lines.extend(
        [
            "Verify the requested outcome before finishing.",
            "Your final response must contain only one JSON object with this schema:",
            '{"status":"completed|failed","summary":"concise result",'
            '"checks":[{"kind":"path_exists|path_absent","path":"workspace-relative path"}]}',
            "Use path checks for every file outcome you claim. Use an empty checks list for outcomes that are not file-state claims.",
            "Report completed only when the requested outcome is actually true; otherwise report failed.",
        ]
    )
    if request.task_brief:
        lines.extend(
            [
                "",
                "Structured task brief:",
                json.dumps(request.task_brief, ensure_ascii=False, indent=2),
            ]
        )
    else:
        lines.extend(["", f"Goal: {request.goal}"])
    if request.user_message:
        lines.extend(["", "User message:", request.user_message])
    return "\n".join(lines).rstrip() + "\n"


def _looks_like_session_lock(text: str) -> bool:
    lowered = text.lower()
    return "session" in lowered and ("in use" in lowered or "locked" in lowered or "already active" in lowered)
