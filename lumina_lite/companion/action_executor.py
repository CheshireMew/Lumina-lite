from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


DEFAULT_OUTPUT_LIMIT = 20_000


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


class ActionExecutor:
    def __init__(
        self,
        *,
        workspace_root: str | Path,
        allow_shell: bool = True,
        default_timeout_seconds: float = 30,
    ) -> None:
        self._workspace_root = Path(workspace_root).resolve()
        self._allow_shell = allow_shell
        self._default_timeout_seconds = default_timeout_seconds

    @property
    def workspace_root(self) -> Path:
        return self._workspace_root

    def execute(self, action: AgentAction) -> ActionResult:
        if action.tool == "read_text":
            return self._read_text(action.arguments)
        if action.tool == "write_text":
            return self._write_text(action.arguments)
        if action.tool == "delete_path":
            return self._delete_path(action.arguments)
        if action.tool == "move_path":
            return self._move_path(action.arguments)
        if action.tool == "list_dir":
            return self._list_dir(action.arguments)
        if action.tool == "run_command":
            return self._run_command(action.arguments)
        return ActionResult(
            tool=action.tool,
            ok=False,
            error=f"Unknown agent tool: {action.tool}",
            error_type="unknown_tool",
        )

    def _read_text(self, arguments: dict[str, Any]) -> ActionResult:
        output_limit = _parse_output_limit(arguments.get("output_limit", DEFAULT_OUTPUT_LIMIT))
        if isinstance(output_limit, str):
            return ActionResult(tool="read_text", ok=False, error=output_limit, error_type="invalid_arguments")
        try:
            path = self._resolve_workspace_path(str(arguments.get("path") or ""))
            output = _limit_output(path.read_text(encoding="utf-8"), output_limit)
            return ActionResult(tool="read_text", ok=True, output=output)
        except Exception as exc:
            return _failure("read_text", exc)

    def _write_text(self, arguments: dict[str, Any]) -> ActionResult:
        content = arguments.get("content", "")
        if not isinstance(content, str):
            return ActionResult(
                tool="write_text",
                ok=False,
                error="content must be a string",
                error_type="invalid_arguments",
            )
        try:
            path = self._resolve_workspace_path(str(arguments.get("path") or ""))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="\n")
            relative = path.relative_to(self._workspace_root)
            return ActionResult(tool="write_text", ok=True, output=f"Wrote {relative.as_posix()}")
        except Exception as exc:
            return _failure("write_text", exc)

    def _delete_path(self, arguments: dict[str, Any]) -> ActionResult:
        try:
            path = self._resolve_workspace_path(str(arguments.get("path") or ""))
            if path == self._workspace_root:
                return ActionResult(
                    tool="delete_path",
                    ok=False,
                    error="Cannot delete the agent workspace root.",
                    error_type="workspace_boundary",
                )
            if path.is_dir():
                recursive = bool(arguments.get("recursive", False))
                if not recursive and any(path.iterdir()):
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
            source = self._resolve_workspace_path(str(arguments.get("source") or ""))
            target = self._resolve_workspace_path(str(arguments.get("target") or ""))
            if source == self._workspace_root:
                return ActionResult(
                    tool="move_path",
                    ok=False,
                    error="Cannot move the agent workspace root.",
                    error_type="workspace_boundary",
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

    def _list_dir(self, arguments: dict[str, Any]) -> ActionResult:
        output_limit = _parse_output_limit(arguments.get("output_limit", DEFAULT_OUTPUT_LIMIT))
        if isinstance(output_limit, str):
            return ActionResult(tool="list_dir", ok=False, error=output_limit, error_type="invalid_arguments")
        try:
            path = self._resolve_workspace_path(str(arguments.get("path") or "."))
            entries = sorted(item.name + ("/" if item.is_dir() else "") for item in path.iterdir())
            output = _limit_output("\n".join(entries), output_limit)
            return ActionResult(tool="list_dir", ok=True, output=output)
        except Exception as exc:
            return _failure("list_dir", exc)

    def _run_command(self, arguments: dict[str, Any]) -> ActionResult:
        if not self._allow_shell:
            return ActionResult(
                tool="run_command",
                ok=False,
                error="Shell command execution is disabled.",
                error_type="permission_denied",
            )
        command = arguments.get("command")
        if not isinstance(command, list) or not command or not all(isinstance(part, str) for part in command):
            return ActionResult(
                tool="run_command",
                ok=False,
                error="command must be a non-empty list of strings",
                error_type="invalid_arguments",
            )
        command_error = self._validate_command_paths(command)
        if command_error:
            return ActionResult(tool="run_command", ok=False, error=command_error, error_type="workspace_boundary")
        success_codes = _parse_success_exit_codes(arguments.get("success_exit_codes", [0]))
        if isinstance(success_codes, str):
            return ActionResult(tool="run_command", ok=False, error=success_codes, error_type="invalid_arguments")
        output_limit = _parse_output_limit(arguments.get("output_limit", DEFAULT_OUTPUT_LIMIT))
        if isinstance(output_limit, str):
            return ActionResult(tool="run_command", ok=False, error=output_limit, error_type="invalid_arguments")
        environment = _parse_environment(arguments.get("env"))
        if isinstance(environment, str):
            return ActionResult(tool="run_command", ok=False, error=environment, error_type="invalid_arguments")
        try:
            cwd = self._resolve_workspace_path(str(arguments.get("cwd") or "."))
            timeout = float(arguments.get("timeout_seconds") or self._default_timeout_seconds)
            env = None
            if environment:
                env = {**os.environ, **environment}
            completed = subprocess.run(
                command,
                cwd=cwd,
                env=env,
                text=True,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except Exception as exc:
            return _failure("run_command", exc)
        output = _limit_output(
            "\n".join(part for part in (completed.stdout.strip(), completed.stderr.strip()) if part),
            output_limit,
        )
        return ActionResult(
            tool="run_command",
            ok=completed.returncode in success_codes,
            output=output,
            exit_code=completed.returncode,
            error="" if completed.returncode in success_codes else output,
            error_type="" if completed.returncode in success_codes else _classify_command_failure(command, output),
        )

    def _resolve_workspace_path(self, value: str) -> Path:
        raw = Path(value or ".")
        path = raw if raw.is_absolute() else self._workspace_root / raw
        resolved = path.resolve()
        if resolved != self._workspace_root and self._workspace_root not in resolved.parents:
            raise ValueError(f"Path escapes agent workspace: {value}")
        return resolved

    def _validate_command_paths(self, command: list[str]) -> str:
        for part in command:
            if _contains_parent_path_segment(part):
                return f"Command path escapes agent workspace: {part}"
            for candidate in _absolute_path_candidates(part):
                try:
                    resolved = Path(candidate).resolve()
                except OSError:
                    continue
                if resolved != self._workspace_root and self._workspace_root not in resolved.parents:
                    return f"Command path escapes agent workspace: {candidate}"
        return ""


def _parse_success_exit_codes(value: Any) -> set[int] | str:
    if not isinstance(value, list) or not value:
        return "success_exit_codes must be a non-empty list of integers"
    codes: set[int] = set()
    for code in value:
        try:
            codes.add(int(code))
        except (TypeError, ValueError):
            return "success_exit_codes must be a non-empty list of integers"
    return codes


def _failure(tool: str, exc: Exception) -> ActionResult:
    return ActionResult(tool=tool, ok=False, error=str(exc), error_type=_classify_exception(exc))


def _classify_exception(exc: Exception) -> str:
    message = str(exc).lower()
    if isinstance(exc, ValueError) and "escapes agent workspace" in message:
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


def _classify_command_failure(command: list[str], output: str) -> str:
    command_text = " ".join(command).lower()
    output_text = output.lower()
    if _looks_like_provider_failure(output_text):
        return "provider_unavailable"
    if _looks_like_config_failure(output_text):
        return "config_missing"
    if _looks_like_packaging_failure(command_text, output_text):
        return "packaging_failed"
    if _looks_like_dependency_failure(output_text):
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


def _looks_like_config_failure(output_text: str) -> bool:
    return any(
        marker in output_text
        for marker in (
            "config file not found",
            "configuration file not found",
            "missing config",
            "missing configuration",
            "no such config",
            "failed to load config",
            "toml decode",
            "tomldecodeerror",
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


def _looks_like_dependency_failure(output_text: str) -> bool:
    return any(
        marker in output_text
        for marker in (
            "modulenotfounderror",
            "no module named",
            "importerror:",
            "cannot find module",
            "command not found",
            "is not recognized as an internal or external command",
            "no such file or directory",
            "could not find a version that satisfies the requirement",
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
    try:
        limit = int(value)
    except (TypeError, ValueError):
        return "output_limit must be a positive integer"
    if limit <= 0:
        return "output_limit must be a positive integer"
    return limit


def _parse_environment(value: Any) -> dict[str, str] | str:
    if value is None:
        return {}
    if not isinstance(value, dict):
        return "env must be a mapping of strings to strings"
    environment: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not isinstance(item, str):
            return "env must be a mapping of strings to strings"
        environment[key] = item
    return environment


def _limit_output(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    omitted = len(value) - limit
    return value[:limit].rstrip() + f"\n...[truncated {omitted} chars]"


def _contains_parent_path_segment(value: str) -> bool:
    normalized = value.replace("\\", "/")
    return normalized == ".." or normalized.startswith("../") or "/../" in normalized or normalized.endswith("/..")


def _absolute_path_candidates(value: str) -> list[str]:
    candidates = re.findall(r"[A-Za-z]:[\\/][^\s\"']+", value)
    candidates.extend(re.findall(r"\\\\[^\s\"']+", value))
    candidates.extend(re.findall(r"(?<![\w:])/[^\s\"']+", value))
    return candidates
