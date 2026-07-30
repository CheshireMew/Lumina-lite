from __future__ import annotations

# Archived when Pi became the only built-in Agent execution kernel.

import json
import sys
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from lumina_lite.companion.action_executor import (
    ActionExecutor,
    ActionResult,
    AgentAction,
    agent_tool_schemas,
    parse_positive_finite_timeout,
    validate_agent_action,
)
from lumina_lite.companion.agent_models import limit_cli_output
from lumina_lite.config.ai_connections import valid_http_url
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads

MAX_MODEL_ROUNDS = 16
MAX_TOOL_CALLS = 64
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_EXECUTION_API_REQUEST_BYTES = 8 * 1024 * 1024
MAX_ERROR_BYTES = 16 * 1024
MAX_SUMMARY_CHARS = 16_000
MAX_EVENT_TEXT_CHARS = 4_000
MAX_REQUEST_CHARS = 8 * 1024 * 1024
MAX_PERMISSION_RESPONSE_CHARS = 64 * 1024
MAX_PROMPT_CHARS = 2 * 1024 * 1024
MAX_WORKSPACE_CHARS = 4_096
MAX_PROVIDER_URL_CHARS = 4_096
MAX_PROVIDER_KEY_CHARS = 32_768
MAX_PROVIDER_MODEL_CHARS = 512
MAX_TOOL_CALL_ID_CHARS = 256
MAX_TOOL_NAME_CHARS = 64
ALLOWED_PERMISSION_MODES = {"plan", "accept_edits", "auto"}
REQUEST_FIELDS = {
    "type",
    "prompt",
    "actions",
    "workspace",
    "allow_shell",
    "permission_mode",
    "timeout_seconds",
    "provider",
}
PROVIDER_FIELDS = {"base_url", "api_key", "model"}
ACTION_FIELDS = {"tool", "arguments"}
TOOL_CALL_FIELDS = {"id", "type", "function"}
TOOL_FUNCTION_FIELDS = {"name", "arguments"}
MUTATING_TOOLS = {"write_text", "move_path", "delete_path", "run_command"}


def main() -> int:
    line = sys.stdin.readline(MAX_REQUEST_CHARS + 1)
    if not line:
        _emit({"type": "error", "error": "missing task payload"})
        return 2
    if len(line) > MAX_REQUEST_CHARS:
        _emit(
            {
                "type": "error",
                "error": f"task payload exceeds {MAX_REQUEST_CHARS} characters",
            }
        )
        return 2
    try:
        request = strict_json_loads(line)
        if not isinstance(request, dict):
            raise ValueError("task payload must be an object")
        outcome = _run_task(request)
    except Exception as exc:
        _emit(
            {
                "type": "error",
                "error": limit_cli_output(
                    str(exc),
                    limit=MAX_EVENT_TEXT_CHARS,
                ),
                "exception_type": type(exc).__name__,
                "traceback": limit_cli_output(
                    traceback.format_exc(),
                    limit=MAX_ERROR_BYTES,
                ),
            }
        )
        return 1
    _emit({"type": "result", "result": json.dumps(outcome, ensure_ascii=False)})
    return 0


def _run_task(request: dict[str, Any]) -> dict[str, object]:
    _reject_unknown_fields(request, REQUEST_FIELDS, "task payload")
    if request.get("type") != "task":
        raise ValueError("task payload type must be 'task'")
    prompt = _required_text(
        request.get("prompt"),
        "prompt",
        max_characters=MAX_PROMPT_CHARS,
    )
    workspace_text = _required_text(
        request.get("workspace"),
        "workspace",
        max_characters=MAX_WORKSPACE_CHARS,
    )
    workspace = Path(workspace_text).resolve()
    permission_mode = request.get("permission_mode", "plan")
    if not isinstance(permission_mode, str) or permission_mode not in ALLOWED_PERMISSION_MODES:
        raise ValueError("permission_mode must be plan, accept_edits, or auto")
    allow_shell = request.get("allow_shell", False)
    if not isinstance(allow_shell, bool):
        raise ValueError("allow_shell must be a boolean")
    timeout = parse_positive_finite_timeout(
        request.get("timeout_seconds", 120.0)
    )
    if timeout is None:
        raise ValueError("timeout_seconds must be a finite positive number")
    if not workspace.is_dir():
        raise FileNotFoundError(
            f"Authorized workspace does not exist: {workspace}"
        )
    executor = ActionExecutor(
        workspace_root=workspace,
        allow_shell=allow_shell,
        default_timeout_seconds=timeout,
    )
    direct_actions = request.get("actions", [])
    if not isinstance(direct_actions, list):
        raise ValueError("actions must be a list")
    if len(direct_actions) > MAX_TOOL_CALLS:
        raise ValueError(f"actions exceeds the {MAX_TOOL_CALLS}-action limit")
    if direct_actions:
        parsed_actions: list[AgentAction] = []
        for item in direct_actions:
            if not isinstance(item, dict) or not isinstance(item.get("arguments"), dict):
                raise ValueError("invalid structured action")
            _reject_unknown_fields(item, ACTION_FIELDS, "structured action")
            action = AgentAction(
                _required_text(
                    item.get("tool"),
                    "action.tool",
                    max_characters=MAX_TOOL_NAME_CHARS,
                ),
                item["arguments"],
            )
            validation_error = validate_agent_action(action)
            if validation_error:
                raise ValueError(validation_error)
            if action.tool == "run_command" and not allow_shell:
                raise ValueError(
                    "run_command is disabled for conversational Agent tasks"
                )
            parsed_actions.append(action)

        mutating_actions = [
            action for action in parsed_actions if action.tool in MUTATING_TOOLS
        ]
        if mutating_actions and permission_mode == "plan":
            return _task_outcome(
                "failed",
                f"{mutating_actions[0].tool}: 只读计划模式拒绝修改",
            )
        delete_always_allowed = False
        if permission_mode != "auto":
            for action in parsed_actions:
                if action.tool != "delete_path" or delete_always_allowed:
                    continue
                answer = _ask_permission(action)
                if answer == "yes-always":
                    delete_always_allowed = True
                elif answer not in {"yes", "allow", "允许"}:
                    return _task_outcome("failed", f"{action.tool}: 用户拒绝")

        results: list[str] = []
        direct_checks: list[dict[str, str]] = []
        for action in parsed_actions:
            _emit(_tool_started_event(action))
            result = executor.execute(action)
            _emit(_tool_finished_event(action, result))
            if not result.ok:
                raise RuntimeError(result.error or f"{action.tool} failed")
            results.append(f"{action.tool}: {result.output or '完成'}")
            direct_checks.extend(_action_result_checks(action))
        return _task_outcome(
            "completed",
            "\n".join(results) or "任务已完成。",
            direct_checks,
        )

    provider = request.get("provider")
    if not isinstance(provider, dict):
        raise ValueError("missing execution provider")
    _reject_unknown_fields(provider, PROVIDER_FIELDS, "execution provider")
    base_url = _required_text(
        provider.get("base_url"),
        "provider.base_url",
        max_characters=MAX_PROVIDER_URL_CHARS,
    )
    api_key = _required_text(
        provider.get("api_key"),
        "provider.api_key",
        max_characters=MAX_PROVIDER_KEY_CHARS,
    )
    model = _required_text(
        provider.get("model"),
        "provider.model",
        max_characters=MAX_PROVIDER_MODEL_CHARS,
    )
    if not valid_http_url(base_url):
        raise ValueError("provider.base_url must be a complete HTTP or HTTPS URL")
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                "You are Lumina Agent, a local task execution CLI. Work only inside the authorized "
                "workspace. Use tools to inspect and complete the task. Never invent successful changes. "
                "When finished, answer with a concise Chinese summary."
            ),
        },
        {"role": "user", "content": prompt},
    ]
    always_allowed: set[str] = set()
    tool_checks: list[dict[str, str]] = []
    successful_tool_calls = 0
    total_tool_calls = 0
    for _ in range(MAX_MODEL_ROUNDS):
        message = _chat_completion(base_url, api_key, model, messages, allow_shell=allow_shell)
        messages.append(message)
        tool_calls = message.get("tool_calls")
        if not isinstance(tool_calls, list) or not tool_calls:
            content = str(message.get("content") or "").strip()
            if successful_tool_calls == 0:
                return _task_outcome(
                    "failed",
                    "Agent 没有执行任何工具，无法确认任务已经完成。",
                )
            return _task_outcome(
                "completed",
                content or "任务已完成。",
                tool_checks,
            )
        if total_tool_calls + len(tool_calls) > MAX_TOOL_CALLS:
            raise RuntimeError(f"agent exceeded {MAX_TOOL_CALLS} total tool calls")
        total_tool_calls += len(tool_calls)
        for call in tool_calls:
            tool_call_id, action = _parse_tool_call(call)
            if action.tool == "run_command" and not allow_shell:
                raise ValueError("run_command is disabled for conversational Agent tasks")
            if action.tool in MUTATING_TOOLS and action.tool not in always_allowed:
                if permission_mode == "plan":
                    result_text = "当前是只读计划模式，不能执行修改操作。"
                    messages.append({"role": "tool", "tool_call_id": tool_call_id, "content": result_text})
                    continue
                must_ask = permission_mode != "auto" and action.tool == "delete_path"
                if must_ask:
                    answer = _ask_permission(action)
                    if answer == "yes-always":
                        always_allowed.add(action.tool)
                    elif answer not in {"yes", "allow", "允许"}:
                        result_text = "用户拒绝了这次操作。"
                        messages.append({"role": "tool", "tool_call_id": tool_call_id, "content": result_text})
                        continue
            _emit(_tool_started_event(action))
            result = executor.execute(action)
            _emit(_tool_finished_event(action, result))
            result_text = result.output if result.ok else f"ERROR: {result.error}"
            messages.append({"role": "tool", "tool_call_id": tool_call_id, "content": result_text})
            if result.ok:
                successful_tool_calls += 1
                tool_checks.extend(_action_result_checks(action))
    raise RuntimeError(f"agent exceeded {MAX_MODEL_ROUNDS} model rounds")


def _task_outcome(
    status: str,
    summary: str,
    checks: list[dict[str, str]] | None = None,
) -> dict[str, object]:
    if status not in {"completed", "failed"}:
        raise ValueError("task outcome status is invalid")
    deduplicated: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for check in checks or []:
        key = (check["kind"], check["path"])
        if key in seen:
            continue
        seen.add(key)
        deduplicated.append(check)
    return {
        "status": status,
        "summary": limit_cli_output(summary, limit=MAX_SUMMARY_CHARS),
        "checks": deduplicated,
    }


def _action_result_checks(action: AgentAction) -> list[dict[str, str]]:
    if action.tool == "write_text":
        return [{"kind": "path_exists", "path": str(action.arguments.get("path") or "")}]
    if action.tool == "delete_path":
        return [{"kind": "path_absent", "path": str(action.arguments.get("path") or "")}]
    if action.tool == "move_path":
        return [
            {"kind": "path_absent", "path": str(action.arguments.get("source") or "")},
            {"kind": "path_exists", "path": str(action.arguments.get("target") or "")},
        ]
    return []


def _chat_completion(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    *,
    allow_shell: bool,
) -> dict[str, Any]:
    endpoint = _chat_endpoint(base_url)
    body = json.dumps(
        {
            "model": model,
            "messages": messages,
            "tools": agent_tool_schemas(allow_shell=allow_shell),
            "tool_choice": "auto",
            "temperature": 0.1,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    if len(body) > MAX_EXECUTION_API_REQUEST_BYTES:
        raise RuntimeError(
            "execution API request exceeds "
            f"{MAX_EXECUTION_API_REQUEST_BYTES} bytes"
        )
    request = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "LuminaAgent/1",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            raw_payload = _read_bounded_response(response, MAX_RESPONSE_BYTES)
    except urllib.error.HTTPError as exc:
        detail = exc.read(MAX_ERROR_BYTES + 1).decode("utf-8", errors="replace")
        if len(detail) > MAX_ERROR_BYTES:
            detail = detail[:MAX_ERROR_BYTES] + "\n...[response truncated]"
        detail = limit_cli_output(detail, limit=1_000)
        raise RuntimeError(f"execution API returned HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"execution API request failed: {exc.reason}") from exc
    try:
        payload = strict_json_loads(raw_payload.decode("utf-8"))
    except (UnicodeDecodeError, JsonDocumentError) as exc:
        raise RuntimeError("execution API returned invalid UTF-8 JSON") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("execution API returned an invalid response")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise RuntimeError("execution API response has no choices")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise RuntimeError("execution API response has no assistant message")
    if message.get("role") != "assistant":
        raise RuntimeError("execution API response message role is not assistant")
    content = message.get("content")
    if content is not None and not isinstance(content, str):
        raise RuntimeError("execution API assistant content must be text or null")
    tool_calls = message.get("tool_calls")
    if tool_calls is not None and not isinstance(tool_calls, list):
        raise RuntimeError("execution API tool_calls must be a list")
    canonical: dict[str, Any] = {
        "role": "assistant",
        "content": content,
    }
    if tool_calls is not None:
        canonical["tool_calls"] = tool_calls
    return canonical


def _chat_endpoint(base_url: str) -> str:
    normalized = base_url.rstrip("/")
    if normalized.endswith("/chat/completions"):
        return normalized
    return normalized + "/chat/completions"


def _parse_tool_call(call: object) -> tuple[str, AgentAction]:
    if not isinstance(call, dict):
        raise ValueError("invalid tool call")
    _reject_unknown_fields(call, TOOL_CALL_FIELDS, "tool call")
    if call.get("type") != "function":
        raise ValueError("tool call type must be 'function'")
    function = call.get("function")
    if not isinstance(function, dict):
        raise ValueError("invalid function call")
    _reject_unknown_fields(function, TOOL_FUNCTION_FIELDS, "tool function")
    call_id = _required_text(
        call.get("id"),
        "tool call id",
        max_characters=MAX_TOOL_CALL_ID_CHARS,
    )
    name = _required_text(
        function.get("name"),
        "tool call function name",
        max_characters=MAX_TOOL_NAME_CHARS,
    )
    raw_arguments = function.get("arguments")
    if not isinstance(raw_arguments, str):
        raise ValueError(f"invalid arguments for {name}")
    try:
        arguments = strict_json_loads(raw_arguments)
    except JsonDocumentError as exc:
        raise ValueError(f"invalid arguments for {name}") from exc
    if not isinstance(arguments, dict):
        raise ValueError("invalid tool call payload")
    action = AgentAction(name, arguments)
    validation_error = validate_agent_action(action)
    if validation_error:
        raise ValueError(validation_error)
    return call_id, action


def _ask_permission(action: AgentAction) -> str:
    _emit(
        {
            "type": "permission_request",
            "text": f"是否允许 Lumina Agent 执行 {action.tool}？",
            "tool": action.tool,
            "options": [
                {"label": "允许一次", "value": "yes"},
                {"label": "本次任务总是允许", "value": "yes-always"},
                {"label": "拒绝", "value": "no"},
            ],
        }
    )
    raw = sys.stdin.readline(MAX_PERMISSION_RESPONSE_CHARS + 1)
    if len(raw) > MAX_PERMISSION_RESPONSE_CHARS:
        return "no"
    raw = raw.strip()
    if not raw:
        return "no"
    try:
        payload = strict_json_loads(raw)
    except JsonDocumentError:
        return raw.lower()
    if isinstance(payload, dict):
        return str(payload.get("answer") or payload.get("content") or "no").strip().lower()
    return str(payload).strip().lower()


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def _required_text(
    value: object,
    field: str,
    *,
    max_characters: int | None = None,
) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    if max_characters is not None and len(value) > max_characters:
        raise ValueError(
            f"{field} exceeds the {max_characters}-character limit"
        )
    return value.strip()


def _reject_unknown_fields(
    value: dict[str, Any],
    allowed: set[str],
    boundary: str,
) -> None:
    unknown = sorted(
        str(key)
        for key in value
        if not isinstance(key, str) or key not in allowed
    )
    if unknown:
        shown = [
            item if len(item) <= 256 else item[:256] + "…[truncated]"
            for item in unknown[:16]
        ]
        suffix = (
            f" (+{len(unknown) - len(shown)} more)"
            if len(unknown) > len(shown)
            else ""
        )
        raise ValueError(
            f"{boundary} contains unknown fields: {', '.join(shown)}{suffix}"
        )


def _read_bounded_response(response: Any, limit: int) -> bytes:
    content = response.read(limit + 1)
    if len(content) > limit:
        raise RuntimeError(f"execution API response exceeds {limit} bytes")
    return content


def _tool_started_event(action: AgentAction) -> dict[str, Any]:
    arguments: dict[str, object] = {}
    for key, value in action.arguments.items():
        if key == "content" and isinstance(value, str):
            arguments[key] = {
                "characters": len(value),
                "preview": limit_cli_output(value, limit=240),
            }
        elif isinstance(value, str):
            arguments[key] = limit_cli_output(value, limit=1_000)
        elif isinstance(value, list):
            arguments[key] = [
                limit_cli_output(item, limit=1_000) if isinstance(item, str) else item
                for item in value[:64]
            ]
            if len(value) > 64:
                arguments[f"{key}_omitted_count"] = len(value) - 64
        elif isinstance(value, (bool, int, float)) or value is None:
            arguments[key] = value
        else:
            arguments[key] = f"<{type(value).__name__}>"
    return {
        "type": "tool_started",
        "tool": action.tool,
        "arguments": arguments,
    }


def _tool_finished_event(action: AgentAction, result: ActionResult) -> dict[str, Any]:
    return {
        "type": "tool_finished",
        "tool": action.tool,
        "ok": result.ok,
        "output": limit_cli_output(result.output, limit=MAX_EVENT_TEXT_CHARS),
        "error": limit_cli_output(result.error, limit=MAX_EVENT_TEXT_CHARS),
        "exit_code": result.exit_code,
    }


if __name__ == "__main__":
    raise SystemExit(main())
