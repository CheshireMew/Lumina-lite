from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CompanionContext:
    user_id: str
    user_name: str
    avatar_id: str
    session_id: str = "default"
    turn_id: str = ""
    trace_id: str = ""
    parent_trace_id: str = ""
    workspace_root: str = ""
