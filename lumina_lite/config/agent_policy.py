from __future__ import annotations


def agent_cli_executable_matches_engine(engine: str, executable: str) -> bool:
    value = executable.strip()
    if not value:
        return True
    if engine == "local_tools":
        return False
    executable_name = value.replace("\\", "/").rsplit("/", 1)[-1].lower()
    allowed = {
        "claude_code": {"claude", "claude.exe", "claude.cmd", "claude.bat"},
        "codex_cli": {"codex", "codex.exe", "codex.cmd", "codex.bat"},
    }
    return executable_name in allowed.get(engine, set())
