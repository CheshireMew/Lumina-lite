from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4


@dataclass
class ConversationSessionModel:
    """Python-owned state machine for the foreground conversation surface."""

    status_text: str
    status_kind: str = "idle"
    turn_running: bool = False
    current_turn_id: str = ""
    turn_generation: int = 0
    active_turn_generation: int = 0
    active_submission_id: str = ""
    terminal_warning_generation: int = 0
    attachment_generation: int = 0
    tts_generation: int = -1
    tts_active: bool = False
    shutdown_requested: bool = False

    def begin_submission(self) -> tuple[int, str]:
        self.turn_generation += 1
        submission_id = f"desktop-{uuid4().hex}"
        self.active_turn_generation = self.turn_generation
        self.active_submission_id = submission_id
        self.terminal_warning_generation = 0
        self.current_turn_id = ""
        self.turn_running = True
        return self.turn_generation, submission_id

    def note_turn_started(self, payload: dict[str, object]) -> bool:
        if self.active_submission_id and not self.matches_submission(payload):
            return False
        self.current_turn_id = str(payload.get("turn_id") or "")
        return True

    def matches_turn(self, payload: dict[str, object]) -> bool:
        return bool(
            self.current_turn_id
            and str(payload.get("turn_id") or "") == self.current_turn_id
        )

    def matches_submission(self, payload: dict[str, object]) -> bool:
        return bool(
            self.active_submission_id
            and str(payload.get("submission_id") or "")
            == self.active_submission_id
        )

    def matches_terminal(self, payload: dict[str, object]) -> bool:
        if self.active_submission_id:
            return self.matches_submission(payload)
        return self.matches_turn(payload)

    def release(self, generation: int, submission_id: str) -> bool:
        if (
            not self.turn_running
            or generation != self.active_turn_generation
            or submission_id != self.active_submission_id
        ):
            return False
        self.active_turn_generation = 0
        self.active_submission_id = ""
        self.current_turn_id = ""
        self.terminal_warning_generation = 0
        self.turn_running = False
        return True

    def begin_tts(self, generation: int) -> None:
        self.tts_generation = generation
        self.tts_active = True

    def finish_tts(self, generation: int) -> bool:
        if generation != self.tts_generation:
            return False
        self.tts_active = False
        return True
