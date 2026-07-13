from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class CompanionResponse:
    text: str
    emotion: str
    avatar_motion: str
    tts_style: str
    memory_updates: list[str] = field(default_factory=list)
    memory_update_categories: list[str] = field(default_factory=list)
    memory_update_details: list[dict[str, str]] = field(default_factory=list)
    task_state: str = "chat_completed"
    assessment: dict[str, object] = field(default_factory=dict)
    artifacts: list[dict[str, object]] = field(default_factory=list)
    message_phase: str = "final"
    task_id: str = ""

    def to_event_payload(self) -> dict[str, object]:
        return {
            "content": self.text,
            "text": self.text,
            "emotion": self.emotion,
            "avatar_motion": self.avatar_motion,
            "tts_style": self.tts_style,
            "memory_updates": list(self.memory_updates),
            "memory_update_categories": list(self.memory_update_categories),
            "memory_update_details": [dict(item) for item in self.memory_update_details],
            "task_state": self.task_state,
            "assessment": dict(self.assessment),
            "artifacts": [dict(item) for item in self.artifacts],
            "message_phase": self.message_phase,
            "task_id": self.task_id,
            "relationship_state": _relationship_state(self.assessment),
        }


def _relationship_state(assessment: dict[str, object]) -> dict[str, str]:
    return {
        "role": str(assessment.get("relationship_role") or "companion"),
        "stage": str(assessment.get("relationship_stage") or "new"),
        "focus": str(assessment.get("relationship_focus") or ""),
        "contract": str(assessment.get("relationship_contract") or ""),
    }
