from __future__ import annotations


def escape_basic_string(value: str) -> str:
    """Escape a value for the contents of a TOML basic string."""

    return value.replace("\\", "\\\\").replace('"', '\\"')


def basic_string(value: str) -> str:
    return f'"{escape_basic_string(value)}"'
