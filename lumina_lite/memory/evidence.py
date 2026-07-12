from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable


MEMORY_EVIDENCE_ROLES = frozenset({"user", "assistant"})


@dataclass(frozen=True)
class MemoryEvidence:
    """One exact message that supports a durable memory item."""

    turn_id: str
    role: str

    def to_dict(self) -> dict[str, str]:
        return {"turn_id": self.turn_id, "role": self.role}


def normalize_memory_evidence(values: Iterable[Any] | None) -> tuple[MemoryEvidence, ...]:
    normalized: list[MemoryEvidence] = []
    seen: set[tuple[str, str]] = set()
    for value in values or ():
        if isinstance(value, MemoryEvidence):
            turn_id = value.turn_id.strip()
            role = value.role.strip().lower()
        elif isinstance(value, dict):
            turn_id = str(value.get("turn_id") or "").strip()
            role = str(value.get("role") or "").strip().lower()
        else:
            continue
        key = (turn_id, role)
        if not turn_id or role not in MEMORY_EVIDENCE_ROLES or key in seen:
            continue
        seen.add(key)
        normalized.append(MemoryEvidence(turn_id=turn_id, role=role))
    return tuple(normalized)
