from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class CompanionResponse:
    text: str
    artifacts: list[dict[str, object]] = field(default_factory=list)
    omitted_count: dict[str, int] = field(default_factory=dict)
    phase: str = "final"
    task_id: str = ""
    message_id: str = ""
    turn_id: str = ""

    def to_event_payload(self) -> dict[str, object]:
        return {
            "content": self.text,
            "artifacts": [dict(item) for item in self.artifacts],
            "omitted_count": dict(self.omitted_count),
            "phase": self.phase,
            "task_id": self.task_id,
            "message_id": self.message_id,
            "turn_id": self.turn_id,
        }
