from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ContextPack:
    memory_context: str
    recent_turns: str
    user_message: str
    system_prompt: str = ""
