from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ContextPack:
    memory_context: str
    recent_turns: str
    user_message: str
    system_prompt: str = ""
    companion_state: str = ""
    profile_context: str = ""
    relationship_context: str = ""
    preferences_context: str = ""
    instructions_context: str = ""
    episodes_context: str = ""
    capability_boundary: str = ""
