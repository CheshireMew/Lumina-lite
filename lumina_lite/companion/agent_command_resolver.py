from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from lumina_lite.config.cli_catalog import get_cli_definition, resolve_cli_executable
from lumina_lite.subprocess_environment import find_external_executable


class CliCommandResolver:
    """Owns registry-based executable resolution for one CLI adapter."""

    def __init__(
        self,
        *,
        engine: str,
        command: Callable[[], list[str]],
        environment: Callable[[], dict[str, str]],
    ) -> None:
        self._engine = engine
        self._command = command
        self._environment = environment

    def command(self) -> list[str]:
        command = self._command()
        if not command:
            return []
        definition = get_cli_definition(self._engine)
        if definition is None or definition.bundled:
            return command
        command_name = Path(command[0]).stem.lower()
        if command_name != definition.executable.lower():
            return command
        resolved = resolve_cli_executable(definition)
        if resolved:
            command[0] = resolved
        return command

    def executable(self) -> str:
        command = self.command()
        if not command:
            return ""
        executable = command[0]
        if Path(executable).is_file():
            return executable
        return find_external_executable(executable, env=self._environment()) or ""
