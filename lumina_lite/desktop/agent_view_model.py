from __future__ import annotations

from dataclasses import dataclass, field

from lumina_lite.desktop import presentation


@dataclass
class AgentViewModel:
    """Authoritative Python state for the Agent task and turn projections."""

    turn_state_history: list[dict[str, object]] = field(default_factory=list)
    current_turn_state: dict[str, object] = field(default_factory=dict)
    last_role_turn_payload: dict[str, object] = field(default_factory=dict)
    last_context_pack_payload: dict[str, object] = field(default_factory=dict)
    permission_prompt: dict[str, object] = field(default_factory=dict)
    active_task_snapshots: dict[str, dict[str, object]] = field(default_factory=dict)
    task_history: list[dict[str, object]] = field(default_factory=list)
    task_history_page: int = 1
    task_history_page_size: int = 3
    task_history_has_previous: bool = False
    task_history_has_next: bool = False
    task_history_loading: bool = False
    task_history_generation: int = 0
    selected_task_id: str = ""
    selected_task_detail: dict[str, object] = field(default_factory=dict)
    task_detail_loading: bool = False
    task_detail_generation: int = 0
    capability_generation: int = 0
    capability_refresh_pending: bool = False
    shutdown_requested: bool = False

    def start_turn(self, turn_id: str) -> None:
        self.current_turn_state = {
            "turn_id": turn_id,
            "role_turn": {},
            "context_packs": [],
        }

    def matches_current_turn(self, payload: dict[str, object]) -> bool:
        current_turn_id = str(self.current_turn_state.get("turn_id") or "")
        event_turn_id = str(payload.get("turn_id") or "")
        return bool(current_turn_id and event_turn_id == current_turn_id)

    def record_role_turn(self, payload: dict[str, object]) -> bool:
        if not self.matches_current_turn(payload):
            return False
        self.last_role_turn_payload = dict(payload)
        self.current_turn_state["role_turn"] = dict(payload)
        return True

    def record_context_pack(self, payload: dict[str, object]) -> bool:
        if not self.matches_current_turn(payload):
            return False
        self.last_context_pack_payload = dict(payload)
        contexts = self.current_turn_state.setdefault("context_packs", [])
        if isinstance(contexts, list):
            contexts.append(dict(payload))
        return True

    def record_turn_history(self) -> bool:
        entry = presentation.normalized_turn_state_entry(self.current_turn_state)
        if not entry:
            return False
        self.turn_state_history.append(entry)
        self.turn_state_history = self.turn_state_history[-8:]
        self.current_turn_state = {}
        return True

    def turn_history_for_display(self) -> list[dict[str, object]]:
        history = list(self.turn_state_history)
        current = presentation.normalized_turn_state_entry(self.current_turn_state)
        if current:
            history.append(current)
        if history:
            return history[-8:]
        if self.last_role_turn_payload or self.last_context_pack_payload:
            return [
                {
                    "role_turn": dict(self.last_role_turn_payload),
                    "context_packs": [dict(self.last_context_pack_payload)]
                    if self.last_context_pack_payload
                    else [],
                }
            ]
        return []

    def begin_shutdown(self) -> None:
        self.shutdown_requested = True
        self.capability_generation += 1
        self.task_history_generation += 1
        self.task_detail_generation += 1
        self.task_history_loading = False
        self.task_detail_loading = False
        self.capability_refresh_pending = False
