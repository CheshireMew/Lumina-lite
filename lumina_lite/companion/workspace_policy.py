from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


READ_ONLY_TOOLS = frozenset(
    {"read", "readtext", "listdir", "ls", "glob", "grep", "webfetch", "websearch"}
)
PATH_KEYS = frozenset(
    {
        "path",
        "file_path",
        "filepath",
        "directory",
        "cwd",
        "source",
        "target",
        "destination",
        "grantroot",
        "grant_root",
    }
)


@dataclass(frozen=True)
class WorkspacePolicyDecision:
    allowed: bool
    reason: str = ""
    outside_path: str = ""
    read_only: bool = False


def evaluate_tool_request(
    tool: str,
    tool_input: Any,
    workspace_root: str | Path,
) -> WorkspacePolicyDecision:
    """Allow outside reads while keeping every mutation inside the workspace."""
    normalized_tool = _normalize_tool(tool)
    if normalized_tool in READ_ONLY_TOOLS:
        return WorkspacePolicyDecision(allowed=True, read_only=True)

    root = Path(workspace_root).resolve()
    candidates = list(_structured_path_candidates(tool_input))
    if normalized_tool in {"bash", "powershell", "runcommand", "commandexecution"}:
        for command_text in _command_texts(tool_input):
            if contains_parent_path_segment(command_text):
                return _outside_mutation_decision(command_text, root)
        candidates.extend(_command_path_candidates(tool_input))
    for candidate in candidates:
        outside = outside_workspace_path(candidate, root)
        if outside:
            return _outside_mutation_decision(outside, root)
    return WorkspacePolicyDecision(allowed=True)


def outside_workspace_path(value: str, workspace_root: str | Path) -> str:
    text = str(value or "").strip().strip('"\'')
    if not text:
        return ""
    root = Path(workspace_root).resolve()
    raw = Path(text).expanduser()
    path = raw if raw.is_absolute() else root / raw
    try:
        resolved = path.resolve()
    except OSError:
        return text
    if resolved == root or root in resolved.parents:
        return ""
    return str(resolved)


def contains_parent_path_segment(value: str) -> bool:
    normalized = str(value).replace("\\", "/")
    return bool(re.search(r"(^|[\s\"'=:;(])\.\.(?:/|$|[\s\"');])", normalized))


def absolute_path_candidates(value: str) -> list[str]:
    text = str(value or "")
    candidates = re.findall(r"[A-Za-z]:[\\/][^\s\"']+", text)
    candidates.extend(re.findall(r"\\\\[^\s\"']+", text))
    candidates.extend(re.findall(r"(?<![\w:])/[^\s\"']+", text))
    return candidates


def _normalize_tool(tool: str) -> str:
    return str(tool or "").strip().lower().replace("_", "").replace("-", "")


def _structured_path_candidates(value: Any, *, key: str = "") -> Iterable[str]:
    normalized_key = key.strip().lower().replace("-", "_")
    if isinstance(value, dict):
        for child_key, child_value in value.items():
            yield from _structured_path_candidates(child_value, key=str(child_key))
    elif isinstance(value, list):
        for child in value:
            yield from _structured_path_candidates(child, key=key)
    elif normalized_key in PATH_KEYS and isinstance(value, (str, Path)):
        yield str(value)


def _command_path_candidates(value: Any) -> Iterable[str]:
    for text in _command_texts(value):
        yield from absolute_path_candidates(text)


def _command_texts(value: Any) -> Iterable[str]:
    if not isinstance(value, dict):
        return
    command = value.get("command")
    parts = command if isinstance(command, list) else [command] if isinstance(command, str) else []
    for part in parts:
        yield str(part)


def _outside_mutation_decision(value: str, root: Path) -> WorkspacePolicyDecision:
    return WorkspacePolicyDecision(
        allowed=False,
        outside_path=value,
        reason=(
            f"拒绝修改工作区外路径：{value}。允许读取工作区外文件，但创建、修改、"
            f"移动、删除和命令执行只能作用于工作区 {root}。请改为在该工作区内完成。"
        ),
    )
