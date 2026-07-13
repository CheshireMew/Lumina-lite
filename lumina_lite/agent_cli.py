from __future__ import annotations

import json
import sys
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from lumina_lite.companion.action_executor import ActionExecutor, AgentAction

MAX_STEPS = 16
MUTATING_TOOLS = {"write_text", "move_path", "delete_path", "run_command"}


def main() -> int:
    line = sys.stdin.readline()
    if not line:
        _emit({"type": "error", "error": "missing task payload"})
        return 2
    try:
        request = json.loads(line)
        if not isinstance(request, dict):
            raise ValueError("task payload must be an object")
        summary = _run_task(request)
    except Exception as exc:
        _emit(
            {
                "type": "error",
                "error": str(exc),
                "exception_type": type(exc).__name__,
                "traceback": traceback.format_exc(),
            }
        )
        return 1
    _emit({"type": "result", "ok": True, "summary": summary})
    return 0


def _run_task(request: dict[str, Any]) -> str:
    prompt = str(request.get("prompt") or "").strip()
    workspace = Path(str(request.get("workspace") or ".")).resolve()
    permission_mode = str(request.get("permission_mode") or "plan")
    allow_shell = bool(request.get("allow_shell", False))
    timeout = float(request.get("timeout_seconds") or 120.0)
    workspace.mkdir(parents=True, exist_ok=True)
    executor = ActionExecutor(
        workspace_root=workspace,
        allow_shell=allow_shell,
        default_timeout_seconds=timeout,
    )
    direct_actions = request.get("actions")
    if isinstance(direct_actions, list) and direct_actions:
        results: list[str] = []
        for item in direct_actions:
            if not isinstance(item, dict) or not isinstance(item.get("arguments"), dict):
                raise ValueError("invalid structured action")
            action = AgentAction(str(item.get("tool") or ""), item["arguments"])
            if action.tool == "run_command" and not allow_shell:
                raise ValueError("run_command is disabled for conversational Agent tasks")
            if action.tool in MUTATING_TOOLS:
                if permission_mode == "plan":
                    results.append(f"{action.tool}: 只读计划模式拒绝修改")
                    continue
                must_ask = permission_mode != "auto" and action.tool == "delete_path"
                if must_ask and _ask_permission(action) not in {"yes", "yes-always", "allow", "允许"}:
                    results.append(f"{action.tool}: 用户拒绝")
                    continue
            _emit({"type": "tool_started", "tool": action.tool, "arguments": action.arguments})
            result = executor.execute(action)
            _emit({"type": "tool_finished", "tool": action.tool, "ok": result.ok, "output": result.output, "error": result.error, "exit_code": result.exit_code})
            if not result.ok:
                raise RuntimeError(result.error or f"{action.tool} failed")
            results.append(f"{action.tool}: {result.output or '完成'}")
        return "\n".join(results) or "任务已完成。"

    provider = request.get("provider")
    if not isinstance(provider, dict):
        raise ValueError("missing execution provider")
    base_url = str(provider.get("base_url") or "").strip()
    api_key = str(provider.get("api_key") or "").strip()
    model = str(provider.get("model") or "").strip()
    if not base_url or not api_key or not model:
        raise ValueError("execution API configuration is incomplete")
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
    for _ in range(MAX_STEPS):
        message = _chat_completion(base_url, api_key, model, messages, allow_shell=allow_shell)
        messages.append(message)
        tool_calls = message.get("tool_calls")
        if not isinstance(tool_calls, list) or not tool_calls:
            content = str(message.get("content") or "").strip()
            return content or "任务已完成。"
        for call in tool_calls:
            tool_call_id, action = _parse_tool_call(call)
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
            _emit({"type": "tool_started", "tool": action.tool, "arguments": action.arguments})
            result = executor.execute(action)
            _emit(
                {
                    "type": "tool_finished",
                    "tool": action.tool,
                    "ok": result.ok,
                    "output": result.output,
                    "error": result.error,
                    "exit_code": result.exit_code,
                }
            )
            result_text = result.output if result.ok else f"ERROR: {result.error}"
            messages.append({"role": "tool", "tool_call_id": tool_call_id, "content": result_text})
    raise RuntimeError(f"agent exceeded {MAX_STEPS} tool steps")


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
            "tools": _tool_schemas(allow_shell=allow_shell),
            "tool_choice": "auto",
            "temperature": 0.1,
        },
        ensure_ascii=False,
    ).encode("utf-8")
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
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1000]
        raise RuntimeError(f"execution API returned HTTP {exc.code}: {detail}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("execution API returned an invalid response")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise RuntimeError("execution API response has no choices")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise RuntimeError("execution API response has no assistant message")
    return message


def _chat_endpoint(base_url: str) -> str:
    normalized = base_url.rstrip("/")
    if normalized.endswith("/chat/completions"):
        return normalized
    return normalized + "/chat/completions"


def _parse_tool_call(call: object) -> tuple[str, AgentAction]:
    if not isinstance(call, dict):
        raise ValueError("invalid tool call")
    function = call.get("function")
    if not isinstance(function, dict):
        raise ValueError("invalid function call")
    name = str(function.get("name") or "").strip()
    try:
        arguments = json.loads(str(function.get("arguments") or "{}"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid arguments for {name}") from exc
    if not name or not isinstance(arguments, dict):
        raise ValueError("invalid tool call payload")
    return str(call.get("id") or name), AgentAction(name, arguments)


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
    raw = sys.stdin.readline().strip()
    if not raw:
        return "no"
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return raw.lower()
    if isinstance(payload, dict):
        return str(payload.get("answer") or payload.get("content") or "no").strip().lower()
    return str(payload).strip().lower()


def _tool_schemas(*, allow_shell: bool = False) -> list[dict[str, Any]]:
    def tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                },
            },
        }

    path = {"type": "string", "description": "Path relative to the authorized workspace"}
    tools = [
        tool("list_dir", "List a directory", {"path": path}, ["path"]),
        tool("read_text", "Read a UTF-8 text file", {"path": path}, ["path"]),
        tool(
            "write_text",
            "Write a complete UTF-8 text file",
            {"path": path, "content": {"type": "string"}},
            ["path", "content"],
        ),
        tool("delete_path", "Delete a file or empty directory", {"path": path}, ["path"]),
        tool(
            "move_path",
            "Move a file or directory",
            {"source": path, "target": path},
            ["source", "target"],
        ),
    ]
    if allow_shell:
        tools.append(
            tool(
                "run_command",
                "Run a command without a shell inside the workspace",
                {
                    "command": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                    },
                    "cwd": path,
                },
                ["command"],
            )
        )
    return tools


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
