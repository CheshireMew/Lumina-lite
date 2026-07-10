from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    risk: str = "low"


class ToolRegistry:
    def __init__(self, *, allow_shell: bool = True) -> None:
        self._tools: dict[str, ToolSpec] = {}
        self.register(ToolSpec("read_text", "Read a UTF-8 text file inside the agent workspace."))
        self.register(ToolSpec("write_text", "Write a UTF-8 text file inside the agent workspace.", risk="medium"))
        self.register(ToolSpec("delete_path", "Delete a file or directory inside the agent workspace.", risk="medium"))
        self.register(ToolSpec("move_path", "Move a file or directory inside the agent workspace.", risk="medium"))
        self.register(ToolSpec("list_dir", "List files inside a directory in the agent workspace."))
        if allow_shell:
            self.register(ToolSpec("run_command", "Run a command inside the agent workspace.", risk="medium"))

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise ValueError(f"Unknown agent tool: {name}") from exc

    def list_tools(self) -> list[ToolSpec]:
        return [self._tools[name] for name in sorted(self._tools)]
