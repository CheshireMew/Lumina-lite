from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ConversationTurn:
    turn_id: str
    created_at: datetime
    user_id: str
    character_id: str
    user_message: str
    assistant_message: str
