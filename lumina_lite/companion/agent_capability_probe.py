from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

from lumina_lite.companion.agent_cli_protocol import (
    _cli_probe_failure_reason,
    _command_display,
)
from lumina_lite.companion.agent_models import limit_cli_output
from lumina_lite.subprocess_environment import (
    find_external_executable,
    run_external_process,
)


class CliCapabilityProbe:
    """Resolves and probes one external CLI without owning task execution."""

    def __init__(
        self,
        *,
        engine: str,
        workspace_root: Path,
        command: Callable[[], list[str]],
        environment: Callable[[], dict[str, str]],
    ) -> None:
        self._engine = engine
        self._workspace_root = workspace_root
        self._command = command
        self._environment = environment

    def snapshot(self) -> dict[str, object]:
        command = self._command()
        status: dict[str, object] = {
            "engine": self._engine,
            "available": False,
            "reason": "",
            "command": _command_display(command),
            "command_source": "registry",
            "workspace_root": str(self._workspace_root),
        }
        if not command:
            status["reason"] = "invalid_command"
            return status
        executable = command[0]
        resolved = (
            executable
            if Path(executable).is_file()
            else find_external_executable(executable, env=self._environment()) or ""
        )
        status["executable"] = executable
        status["resolved_path"] = resolved
        if not resolved:
            status["reason"] = "not_found"
            return status
        status.update(self._probe_version(resolved))
        return status

    def _probe_version(self, executable: str) -> dict[str, object]:
        try:
            completed = run_external_process(
                [executable, "--version"],
                env=self._environment(),
                text=True,
                capture_output=True,
                timeout=3,
            )
        except subprocess.TimeoutExpired:
            return {"available": False, "reason": "timeout"}
        except FileNotFoundError:
            return {"available": False, "reason": "not_found"}
        except PermissionError as exc:
            return {
                "available": False,
                "reason": "permission_denied",
                "detail": str(exc),
            }
        except OSError as exc:
            return {
                "available": False,
                "reason": "execution_error",
                "detail": str(exc),
            }
        output = "\n".join(
            part
            for part in (completed.stdout.strip(), completed.stderr.strip())
            if part
        )
        if completed.returncode == 0:
            return {
                "available": True,
                "reason": "",
                "version": limit_cli_output(output, limit=400),
            }
        return {
            "available": False,
            "reason": _cli_probe_failure_reason(output),
            "detail": limit_cli_output(output, limit=400),
            "exit_code": completed.returncode,
        }
