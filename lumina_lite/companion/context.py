from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CompanionContext:
    user_id: str
    user_name: str
    character_id: str
    session_id: str = "default"
