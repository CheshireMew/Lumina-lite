from __future__ import annotations

import heapq
import logging
import math
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lumina_lite.atomic_io import atomic_write_text
from lumina_lite.companion.execution_lifecycle import ExecutionLifecycle
from lumina_lite.companion.failure_classification import (
    looks_like_configuration_failure,
    looks_like_dependency_failure,
)
from lumina_lite.companion.workspace_policy import (
    absolute_path_candidates,
    contains_parent_path_segment,
)
from lumina_lite.subprocess_environment import terminate_external_process

DEFAULT_OUTPUT_LIMIT = 20_000
MAX_OUTPUT_LIMIT = 100_000
MAX_ACTION_PATH_CHARS = 1_024
MAX_WRITE_CONTENT_BYTES = 4 * 1024 * 1024
MAX_COMMAND_PARTS = 256
MAX_COMMAND_PART_CHARS = 32_768
MAX_COMMAND_TOTAL_CHARS = 256 * 1024
MAX_ENVIRONMENT_ITEMS = 128
MAX_ENVIRONMENT_KEY_CHARS = 256
MAX_ENVIRONMENT_VALUE_CHARS = 32_768
MAX_ENVIRONMENT_TOTAL_CHARS = 256 * 1024
MAX_SUCCESS_EXIT_CODES = 32
SUPPORTED_AGENT_TOOLS = frozenset(
    {
        "delete_path",
        "list_dir",
        "move_path",
        "read_text",
        "run_command",
        "write_text",
    }
)
_ACTION_ARGUMENT_FIELDS = {
    "delete_path": frozenset({"path", "recursive"}),
    "list_dir": frozenset({"path", "output_limit"}),
    "move_path": frozenset({"source", "target"}),
    "read_text": frozenset({"path", "output_limit"}),
    "run_command": frozenset(
        {
            "command",
            "cwd",
            "env",
            "output_limit",
            "success_exit_codes",
            "timeout_seconds",
        }
    ),
    "write_text": frozenset({"content", "path"}),
}
_ACTION_REQUIRED_FIELDS = {
    "delete_path": frozenset({"path"}),
    "list_dir": frozenset({"path"}),
    "move_path": frozenset({"source", "target"}),
    "read_text": frozenset({"path"}),
    "run_command": frozenset({"command"}),
    "write_text": frozenset({"content", "path"}),
}
logger = logging.getLogger("lumina_lite.action_executor")


@dataclass(frozen=True)
class AgentAction:
    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ActionResult:
    tool: str
    ok: bool
    output: str = ""
    error: str = ""
    exit_code: int | None = None
    error_type: str = ""
    summary: str = ""
    verification_checks: tuple[dict[str, str], ...] = ()


def validate_agent_action(action: AgentAction) -> str:
    if not isinstance(action.tool, str):
        return "tool must be a string"
    if action.tool not in SUPPORTED_AGENT_TOOLS:
        return f"Unknown agent tool: {_bounded_field_text(action.tool)}"
    if not isinstance(action.arguments, dict):
        return "arguments must be an object"
    allowed = _ACTION_ARGUMENT_FIELDS[action.tool]
    required = _ACTION_REQUIRED_FIELDS[action.tool]
    unknown = [
        str(key)
        for key in action.arguments
        if not isinstance(key, str) or key not in allowed
    ]
    if unknown:
        return (
            f"{action.tool} contains unknown arguments: "
            + ", ".join(_bounded_field_text(item) for item in sorted(unknown)[:16])
        )
    missing = sorted(required - action.arguments.keys())
    if missing:
        return f"{action.tool} is missing required arguments: {', '.join(missing)}"

    for field_name in ("path", "source", "target", "cwd"):
        if field_name not in action.arguments:
            continue
        error = _validate_action_path(action.arguments[field_name], field_name)
        if error:
            return error

    if "output_limit" in action.arguments:
        output_limit_error = _parse_output_limit(action.arguments["output_limit"])
        if isinstance(output_limit_error, str):
            return output_limit_error

    if action.tool == "write_text":
        content = action.arguments["content"]
        if not isinstance(content, str):
            return "content must be a string"
        try:
            content_size = len(content.encode("utf-8"))
        except UnicodeEncodeError:
            return "content must be valid UTF-8 text"
        if content_size > MAX_WRITE_CONTENT_BYTES:
            return (
                "content exceeds the write limit of "
                f"{MAX_WRITE_CONTENT_BYTES} UTF-8 bytes"
            )
    elif action.tool == "delete_path":
        recursive = action.arguments.get("recursive", False)
        if not isinstance(recursive, bool):
            return "recursive must be a boolean"
    elif action.tool == "run_command":
        command_error = _validate_command(action.arguments["command"])
        if command_error:
            return command_error
        if "success_exit_codes" in action.arguments:
            success_codes_error = _parse_success_exit_codes(
                action.arguments["success_exit_codes"]
            )
            if isinstance(success_codes_error, str):
                return success_codes_error
        if "env" in action.arguments:
            environment_error = _parse_environment(action.arguments["env"])
            if isinstance(environment_error, str):
                return environment_error
        if "timeout_seconds" in action.arguments and parse_positive_finite_timeout(
            action.arguments["timeout_seconds"]
        ) is None:
            return "timeout_seconds must be a finite positive number"
    return ""


def agent_tool_schemas(*, allow_shell: bool = False) -> list[dict[str, Any]]:
    path = {
        "type": "string",
        "minLength": 1,
        "maxLength": MAX_ACTION_PATH_CHARS,
        "description": "Path relative to the authorized workspace",
    }
    output_limit = {
        "type": "integer",
        "minimum": 1,
        "maximum": MAX_OUTPUT_LIMIT,
    }
    tools = [
        _agent_tool_schema(
            "list_dir",
            "List a directory",
            {"path": path, "output_limit": output_limit},
            ["path"],
        ),
        _agent_tool_schema(
            "read_text",
            "Read a UTF-8 text file",
            {"path": path, "output_limit": output_limit},
            ["path"],
        ),
        _agent_tool_schema(
            "write_text",
            "Write a complete UTF-8 text file",
            {
                "path": path,
                "content": {
                    "type": "string",
                    "description": (
                        "Complete file content, at most "
                        f"{MAX_WRITE_CONTENT_BYTES} UTF-8 bytes"
                    ),
                },
            },
            ["path", "content"],
        ),
        _agent_tool_schema(
            "delete_path",
            "Delete a file or directory",
            {"path": path, "recursive": {"type": "boolean"}},
            ["path"],
        ),
        _agent_tool_schema(
            "move_path",
            "Move a file or directory to an unused destination",
            {"source": path, "target": path},
            ["source", "target"],
        ),
    ]
    if allow_shell:
        tools.append(
            _agent_tool_schema(
                "run_command",
                "Run a command without a shell inside the workspace",
                {
                    "command": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "maxLength": MAX_COMMAND_PART_CHARS,
                        },
                        "minItems": 1,
                        "maxItems": MAX_COMMAND_PARTS,
                    },
                    "cwd": path,
                    "env": {
                        "type": "object",
                        "maxProperties": MAX_ENVIRONMENT_ITEMS,
                        "additionalProperties": {
                            "type": "string",
                            "maxLength": MAX_ENVIRONMENT_VALUE_CHARS,
                        },
                    },
                    "output_limit": output_limit,
                    "success_exit_codes": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "minItems": 1,
                        "maxItems": MAX_SUCCESS_EXIT_CODES,
                    },
                    "timeout_seconds": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                    },
                },
                ["command"],
            )
        )
    return tools


def _agent_tool_schema(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str],
) -> dict[str, Any]:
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


class ActionExecutor:
    def __init__(
        self,
        *,
        workspace_root: str | Path,
        allow_shell: bool = False,
        default_timeout_seconds: float = 30,
    ) -> None:
        self._workspace_root = Path(workspace_root).resolve()
        if not self._workspace_root.is_dir():
            raise FileNotFoundError(
                f"Authorized workspace does not exist: {self._workspace_root}"
            )
        self._allow_shell = allow_shell
        parsed_timeout = parse_positive_finite_timeout(default_timeout_seconds)
        if parsed_timeout is None:
            raise ValueError(
                "default_timeout_seconds must be a finite positive number"
            )
        self._default_timeout_seconds = parsed_timeout
        self._execution = ExecutionLifecycle()

    @property
    def workspace_root(self) -> Path:
        return self._workspace_root

    def prepare_execution(self) -> int:
        """Start a fresh execution lifecycle and invalidate any older token."""
        return self._execution.prepare()

    def finish_execution(self, execution_token: int) -> None:
        self._execution.finish(execution_token)

    def is_execution_cancelled(self, execution_token: int) -> bool:
        return self._execution.is_cancelled(execution_token)

    def execute(
        self,
        action: AgentAction,
        *,
        execution_token: int | None = None,
    ) -> ActionResult:
        validation_error = validate_agent_action(action)
        if validation_error:
            error_type = (
                "unknown_tool"
                if isinstance(action.tool, str)
                and action.tool not in SUPPORTED_AGENT_TOOLS
                else "invalid_arguments"
            )
            return ActionResult(
                tool=str(action.tool),
                ok=False,
                error=validation_error,
                error_type=error_type,
            )
        owns_lifecycle = execution_token is None
        token = self.prepare_execution() if owns_lifecycle else execution_token
        if token is None:
            raise RuntimeError("execution lifecycle did not provide a token")
        try:
            if action.tool == "run_command":
                return self._run_command(action.arguments, execution_token=token)

            if action.tool in {"read_text", "list_dir"}:
                with self._execution.guard(token) as current:
                    if not current:
                        return _interrupted_action(action.tool)
                if action.tool == "read_text":
                    return self._read_text(
                        action.arguments,
                        execution_token=token,
                    )
                return self._list_dir(
                    action.arguments,
                    execution_token=token,
                )

            # Mutations stay under the lifecycle lock so their start is
            # linearizable with cancel(): either cancellation wins and no
            # mutation starts, or the mutation completes before cancel returns.
            with self._execution.guard(token) as current:
                if not current:
                    return _interrupted_action(action.tool)
                if action.tool == "write_text":
                    return self._write_text(action.arguments)
                if action.tool == "delete_path":
                    return self._delete_path(action.arguments)
                if action.tool == "move_path":
                    return self._move_path(action.arguments)
                raise AssertionError(
                    f"Validated action has no dispatcher: {action.tool}"
                )
        finally:
            if owns_lifecycle:
                self.finish_execution(token)

    def cancel(self) -> bool:
        return self._execution.cancel()

    def _read_text(
        self,
        arguments: dict[str, Any],
        *,
        execution_token: int,
    ) -> ActionResult:
        output_limit = int(arguments.get("output_limit", DEFAULT_OUTPUT_LIMIT))
        try:
            path = self._resolve_read_path(arguments["path"])
            output = _read_text_bounded(path, output_limit)
            if self.is_execution_cancelled(execution_token):
                return _interrupted_action("read_text")
            return ActionResult(tool="read_text", ok=True, output=output)
        except Exception as exc:
            return _failure("read_text", exc)

    def _write_text(self, arguments: dict[str, Any]) -> ActionResult:
        content = arguments["content"]
        try:
            path = self._resolve_mutation_path(arguments["path"])
            atomic_write_text(path, content)
            relative = path.relative_to(self._workspace_root)
            return ActionResult(tool="write_text", ok=True, output=f"Wrote {relative.as_posix()}")
        except Exception as exc:
            return _failure("write_text", exc)

    def _delete_path(self, arguments: dict[str, Any]) -> ActionResult:
        recursive_value = arguments.get("recursive", False)
        try:
            path = self._resolve_mutation_path(arguments["path"])
            if path == self._workspace_root:
                return ActionResult(
                    tool="delete_path",
                    ok=False,
                    error="Cannot delete the agent workspace root.",
                    error_type="workspace_boundary",
                )
            if path.is_dir():
                if not recursive_value and any(path.iterdir()):
                    return ActionResult(
                        tool="delete_path",
                        ok=False,
                        error="Refusing to delete a non-empty directory without recursive=true.",
                        error_type="permission_denied",
                    )
                shutil.rmtree(path)
            else:
                path.unlink()
            relative = path.relative_to(self._workspace_root)
            return ActionResult(tool="delete_path", ok=True, output=f"Deleted {relative.as_posix()}")
        except Exception as exc:
            return _failure("delete_path", exc)

    def _move_path(self, arguments: dict[str, Any]) -> ActionResult:
        try:
            source = self._resolve_mutation_path(arguments["source"])
            target = self._resolve_mutation_path(arguments["target"])
            if source == self._workspace_root:
                return ActionResult(
                    tool="move_path",
                    ok=False,
                    error="Cannot move the agent workspace root.",
                    error_type="workspace_boundary",
                )
            if target.exists() or target.is_symlink():
                return ActionResult(
                    tool="move_path",
                    ok=False,
                    error=(
                        "Move target already exists. Choose an exact unused "
                        f"destination inside the workspace: {target}"
                    ),
                    error_type="already_exists",
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
            relative_source = source.relative_to(self._workspace_root)
            relative_target = target.relative_to(self._workspace_root)
            return ActionResult(
                tool="move_path",
                ok=True,
                output=f"Moved {relative_source.as_posix()} to {relative_target.as_posix()}",
            )
        except Exception as exc:
            return _failure("move_path", exc)

    def _list_dir(
        self,
        arguments: dict[str, Any],
        *,
        execution_token: int,
    ) -> ActionResult:
        output_limit = int(arguments.get("output_limit", DEFAULT_OUTPUT_LIMIT))
        try:
            path = self._resolve_read_path(arguments["path"])
            output = _bounded_directory_listing(
                path,
                output_limit,
                cancelled=lambda: self.is_execution_cancelled(execution_token),
            )
            if output is None:
                return _interrupted_action("list_dir")
            return ActionResult(tool="list_dir", ok=True, output=output)
        except Exception as exc:
            return _failure("list_dir", exc)

    def _run_command(
        self,
        arguments: dict[str, Any],
        *,
        execution_token: int,
    ) -> ActionResult:
        if not self._allow_shell:
            return ActionResult(
                tool="run_command",
                ok=False,
                error="Shell command execution is disabled.",
                error_type="permission_denied",
            )
        command = arguments["command"]
        command_error = self._validate_command_paths(command)
        if command_error:
            return ActionResult(tool="run_command", ok=False, error=command_error, error_type="workspace_boundary")
        success_codes = set(arguments.get("success_exit_codes", [0]))
        output_limit = int(arguments.get("output_limit", DEFAULT_OUTPUT_LIMIT))
        environment = arguments.get("env", {})
        timeout = float(arguments.get("timeout_seconds", self._default_timeout_seconds))
        buffer = _BoundedOutput(output_limit)
        process: subprocess.Popen[str] | None = None
        reader: threading.Thread | None = None
        try:
            cwd = self._resolve_mutation_path(arguments.get("cwd", "."))
            env = None
            if environment:
                env = {**os.environ, **environment}
            process = self._execution.start_process(
                execution_token,
                command,
                cwd=cwd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            if process is None:
                return _interrupted_action("run_command")
            reader = threading.Thread(target=_read_process_output, args=(process, buffer), daemon=True)
            reader.start()
            deadline = time.monotonic() + timeout
            while process.poll() is None:
                if self.is_execution_cancelled(execution_token):
                    terminate_external_process(process)
                    break
                if time.monotonic() >= deadline:
                    terminate_external_process(process)
                    if reader is not None:
                        reader.join(timeout=1)
                    output = buffer.text()
                    return ActionResult(
                        tool="run_command",
                        ok=False,
                        output=output,
                        error=output or f"Command timed out after {timeout:g} seconds.",
                        error_type="timeout",
                    )
                time.sleep(0.05)
            if reader is not None:
                reader.join(timeout=1)
        except Exception as exc:
            if process is not None:
                terminate_external_process(process)
            if reader is not None:
                reader.join(timeout=1)
            return _failure("run_command", exc)
        finally:
            if process is not None:
                self._execution.release_process(process)
        if process is None:
            return ActionResult(
                tool="run_command",
                ok=False,
                error="Command process was not created.",
                error_type="execution_error",
            )
        output = buffer.text()
        if self.is_execution_cancelled(execution_token):
            return ActionResult(
                tool="run_command",
                ok=False,
                output=output,
                error=output or "Command was interrupted.",
                exit_code=process.returncode,
                error_type="interrupted",
            )
        return ActionResult(
            tool="run_command",
            ok=process.returncode in success_codes,
            output=output,
            exit_code=process.returncode,
            error="" if process.returncode in success_codes else output,
            error_type="" if process.returncode in success_codes else _classify_command_failure(command, output),
        )

    def _resolve_read_path(self, value: str) -> Path:
        raw = Path(value or ".").expanduser()
        path = raw if raw.is_absolute() else self._workspace_root / raw
        return path.resolve()

    def _resolve_mutation_path(self, value: str) -> Path:
        raw = Path(value or ".")
        path = raw if raw.is_absolute() else self._workspace_root / raw
        lexical = Path(os.path.abspath(path))
        resolved = lexical.resolve()
        if resolved != self._workspace_root and self._workspace_root not in resolved.parents:
            raise ValueError(
                f"Path escapes agent workspace: {value}. "
                f"Create, modify, move, and delete only inside {self._workspace_root}."
            )
        try:
            relative = lexical.relative_to(self._workspace_root)
        except ValueError as exc:
            raise ValueError(
                f"Path escapes agent workspace: {value}. "
                f"Create, modify, move, and delete only inside {self._workspace_root}."
            ) from exc
        current = self._workspace_root
        for part in relative.parts:
            current /= part
            if _is_link_or_junction(current):
                raise ValueError(
                    "Mutation paths cannot pass through a symbolic link or "
                    f"junction inside the workspace: {current}"
                )
        return lexical

    def _validate_command_paths(self, command: list[str]) -> str:
        for part in command[1:]:
            if contains_parent_path_segment(part):
                return f"Command path escapes agent workspace: {part}"
            for candidate in absolute_path_candidates(part):
                try:
                    resolved = Path(candidate).resolve()
                except OSError:
                    continue
                if resolved != self._workspace_root and self._workspace_root not in resolved.parents:
                    return f"Command path escapes agent workspace: {candidate}"
        return ""


def parse_positive_finite_timeout(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    timeout = float(value)
    return timeout if math.isfinite(timeout) and timeout > 0 else None


def _validate_action_path(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        return f"{field_name} must be a non-empty string"
    if len(value) > MAX_ACTION_PATH_CHARS:
        return (
            f"{field_name} exceeds the {MAX_ACTION_PATH_CHARS}-character "
            "path limit"
        )
    if "\x00" in value:
        return f"{field_name} cannot contain a NUL character"
    return ""


def _validate_command(value: object) -> str:
    if not isinstance(value, list) or not value:
        return "command must be a non-empty list of strings"
    if len(value) > MAX_COMMAND_PARTS:
        return f"command cannot contain more than {MAX_COMMAND_PARTS} arguments"
    total_characters = 0
    for index, part in enumerate(value):
        if not isinstance(part, str):
            return "command must be a non-empty list of strings"
        if index == 0 and not part.strip():
            return "command executable must be a non-empty string"
        if "\x00" in part:
            return "command arguments cannot contain a NUL character"
        if len(part) > MAX_COMMAND_PART_CHARS:
            return (
                "each command argument must be no longer than "
                f"{MAX_COMMAND_PART_CHARS} characters"
            )
        total_characters += len(part)
        if total_characters > MAX_COMMAND_TOTAL_CHARS:
            return (
                "command exceeds the total "
                f"{MAX_COMMAND_TOTAL_CHARS}-character limit"
            )
    return ""


def _parse_success_exit_codes(value: Any) -> set[int] | str:
    if not isinstance(value, list) or not value:
        return "success_exit_codes must be a non-empty list of integers"
    if len(value) > MAX_SUCCESS_EXIT_CODES:
        return (
            "success_exit_codes cannot contain more than "
            f"{MAX_SUCCESS_EXIT_CODES} integers"
        )
    codes: set[int] = set()
    for code in value:
        if isinstance(code, bool) or not isinstance(code, int):
            return "success_exit_codes must be a non-empty list of integers"
        codes.add(code)
    return codes


def _failure(tool: str, exc: Exception) -> ActionResult:
    logger.warning(
        "AGENT ACTION FAILED | tool=%s | exception_type=%s",
        tool,
        type(exc).__name__,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return ActionResult(tool=tool, ok=False, error=str(exc), error_type=_classify_exception(exc))


def _interrupted_action(tool: str) -> ActionResult:
    return ActionResult(
        tool=tool,
        ok=False,
        error="Action was interrupted.",
        error_type="interrupted",
    )


def _classify_exception(exc: Exception) -> str:
    message = str(exc).lower()
    if isinstance(exc, ValueError) and (
        "escapes agent workspace" in message
        or "symbolic link or junction" in message
    ):
        return "workspace_boundary"
    if isinstance(exc, FileNotFoundError):
        return "not_found"
    if isinstance(exc, PermissionError):
        return "permission_denied"
    if isinstance(exc, subprocess.TimeoutExpired):
        return "timeout"
    if isinstance(exc, OSError):
        return "filesystem_error"
    if isinstance(exc, ValueError):
        return "invalid_arguments"
    return "execution_error"


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(callable(is_junction) and is_junction())


def _classify_command_failure(command: list[str], output: str) -> str:
    command_text = " ".join(command).lower()
    output_text = output.lower()
    if _looks_like_provider_failure(output_text):
        return "provider_unavailable"
    if looks_like_configuration_failure(output_text):
        return "config_missing"
    if _looks_like_packaging_failure(command_text, output_text):
        return "packaging_failed"
    if looks_like_dependency_failure(output_text):
        return "dependency_missing"
    if _looks_like_test_failure(command_text, output_text):
        return "test_failed"
    return "command_failed"


def _looks_like_provider_failure(output_text: str) -> bool:
    return any(
        marker in output_text
        for marker in (
            "provider unavailable",
            "provider is unavailable",
            "llm provider unavailable",
            "stt provider unavailable",
            "tts provider unavailable",
            "provider not configured",
            "api key is required",
            "missing api key",
        )
    )


def _looks_like_packaging_failure(command_text: str, output_text: str) -> bool:
    if any(marker in command_text for marker in ("pyinstaller", "build_lite", "npm run build")):
        return True
    return any(
        marker in output_text
        for marker in (
            "pyinstaller",
            "build failed",
            "packaging failed",
            "failed to build",
            "could not build",
            "error building",
            "hook-",
        )
    )


def _looks_like_test_failure(command_text: str, output_text: str) -> bool:
    if "pytest" in command_text:
        return True
    return any(
        marker in output_text
        for marker in (
            "short test summary info",
            "failed tests",
            "test failed",
            "tests failed",
            "assertionerror",
        )
    )


def _parse_output_limit(value: Any) -> int | str:
    if isinstance(value, bool) or not isinstance(value, int):
        return "output_limit must be a positive integer"
    limit = value
    if limit <= 0 or limit > MAX_OUTPUT_LIMIT:
        return (
            "output_limit must be a positive integer no greater than "
            f"{MAX_OUTPUT_LIMIT}"
        )
    return limit


def _parse_environment(value: Any) -> dict[str, str] | str:
    if not isinstance(value, dict):
        return "env must be a mapping of strings to strings"
    if len(value) > MAX_ENVIRONMENT_ITEMS:
        return f"env cannot contain more than {MAX_ENVIRONMENT_ITEMS} entries"
    environment: dict[str, str] = {}
    total_characters = 0
    for key, item in value.items():
        if not isinstance(key, str) or not isinstance(item, str):
            return "env must be a mapping of strings to strings"
        if not key or len(key) > MAX_ENVIRONMENT_KEY_CHARS:
            return (
                "env names must be non-empty and no longer than "
                f"{MAX_ENVIRONMENT_KEY_CHARS} characters"
            )
        if "=" in key or "\x00" in key or "\x00" in item:
            return "env names cannot contain '=' or NUL, and values cannot contain NUL"
        if len(item) > MAX_ENVIRONMENT_VALUE_CHARS:
            return (
                "env values must be no longer than "
                f"{MAX_ENVIRONMENT_VALUE_CHARS} characters"
            )
        total_characters += len(key) + len(item)
        if total_characters > MAX_ENVIRONMENT_TOTAL_CHARS:
            return (
                "env exceeds the total "
                f"{MAX_ENVIRONMENT_TOTAL_CHARS}-character limit"
            )
        environment[key] = item
    return environment


def _bounded_field_text(value: str) -> str:
    if len(value) <= 256:
        return value
    return value[:256] + "…[truncated]"


def _limit_output(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    omitted = len(value) - limit
    return value[:limit].rstrip() + f"\n...[truncated {omitted} chars]"


def _read_text_bounded(path: Path, limit: int) -> str:
    with path.open("r", encoding="utf-8") as handle:
        content = handle.read(limit + 1)
    if len(content) <= limit:
        return content
    try:
        byte_size = path.stat().st_size
    except OSError:
        byte_size = 0
    size_detail = f"; file size {byte_size} bytes" if byte_size else ""
    return (
        content[:limit].rstrip()
        + f"\n...[truncated after {limit} chars{size_detail}]"
    )


def _bounded_directory_listing(
    path: Path,
    limit: int,
    *,
    cancelled: Any,
) -> str | None:
    entry_count = 0

    class _ListingCancelled(Exception):
        pass

    def names() -> Any:
        nonlocal entry_count
        with os.scandir(path) as entries:
            for entry in entries:
                entry_count += 1
                if entry_count % 256 == 0 and cancelled():
                    raise _ListingCancelled
                yield entry.name + ("/" if entry.is_dir() else "")

    try:
        candidates = heapq.nsmallest(limit + 1, names())
    except _ListingCancelled:
        return None
    if cancelled():
        return None
    visible: list[str] = []
    used = 0
    partial = ""
    for name in candidates:
        separator = 1 if visible else 0
        available = limit - used - separator
        if available <= 0:
            break
        if len(name) > available:
            partial = name[:available]
            break
        visible.append(name)
        used += separator + len(name)
    output = "\n".join(visible)
    if partial:
        output += ("\n" if output else "") + partial
    omitted = max(0, entry_count - len(visible))
    if omitted:
        output = output.rstrip() + (
            f"\n...[directory listing truncated; {omitted} entries omitted]"
        )
    return output


class _BoundedOutput:
    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._head_limit = max(1, limit // 2)
        self._tail_limit = limit - self._head_limit
        self._head = ""
        self._tail = ""
        self._total = 0
        self._lock = threading.Lock()

    def append(self, value: str) -> None:
        if not value:
            return
        with self._lock:
            self._total += len(value)
            remaining_head = max(0, self._head_limit - len(self._head))
            if remaining_head:
                self._head += value[:remaining_head]
                value = value[remaining_head:]
            if value and self._tail_limit:
                self._tail = (self._tail + value)[-self._tail_limit :]

    def text(self) -> str:
        with self._lock:
            head = self._head
            tail = self._tail
            total = self._total
        kept = len(head) + len(tail)
        if total > kept:
            omitted = total - kept
            return (
                head.rstrip()
                + f"\n...[truncated {omitted} chars; final output follows]\n"
                + tail.lstrip()
            )
        return (head + tail).strip()


def _read_process_output(process: subprocess.Popen[str], buffer: _BoundedOutput) -> None:
    stream = process.stdout
    if stream is None:
        return
    for chunk in iter(lambda: stream.read(4096), ""):
        buffer.append(chunk)
