from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class TendencySource(str, Enum):
    MANUAL = "manual"
    CURATOR = "curator"


class TendencyStatus(str, Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True)
class CharacterState:
    assertiveness: float = 0.0
    warmth: float = 0.0
    playfulness: float = 0.0
    candor: float = 0.0
    initiative: float = 0.0

    def to_dict(self) -> dict[str, float]:
        return {
            "assertiveness": self.assertiveness,
            "warmth": self.warmth,
            "playfulness": self.playfulness,
            "candor": self.candor,
            "initiative": self.initiative,
        }

    @classmethod
    def from_dict(cls, value: object) -> CharacterState:
        raw = value if isinstance(value, dict) else {}
        return cls(**{key: _bounded_axis(raw.get(key)) for key in cls.__dataclass_fields__})


@dataclass(frozen=True)
class RelationshipState:
    familiarity: float = 0.0
    trust: float = 0.0
    friction: float = 0.0

    def to_dict(self) -> dict[str, float]:
        return {
            "familiarity": self.familiarity,
            "trust": self.trust,
            "friction": self.friction,
        }

    @classmethod
    def from_dict(cls, value: object) -> RelationshipState:
        raw = value if isinstance(value, dict) else {}
        return cls(**{key: _bounded_axis(raw.get(key)) for key in cls.__dataclass_fields__})


@dataclass(frozen=True)
class RoleTendencyEvidence:
    turn_id: str
    role: str = "user"

    def to_dict(self) -> dict[str, str]:
        return {"turn_id": self.turn_id, "role": self.role}

    @classmethod
    def from_dict(cls, value: object) -> RoleTendencyEvidence | None:
        raw = value if isinstance(value, dict) else {}
        turn_id = str(raw.get("turn_id") or "").strip()
        role = str(raw.get("role") or "").strip().lower()
        if not turn_id or role not in {"user", "assistant"}:
            return None
        return cls(turn_id=turn_id, role=role)


@dataclass(frozen=True)
class RoleTendency:
    id: str
    content: str
    source: TendencySource
    status: TendencyStatus = TendencyStatus.ACTIVE
    confidence: float = 1.0
    evidence: tuple[RoleTendencyEvidence, ...] = ()
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "content": self.content,
            "source": self.source.value,
            "status": self.status.value,
            "confidence": self.confidence,
            "evidence": [item.to_dict() for item in self.evidence],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, value: object) -> RoleTendency | None:
        raw = value if isinstance(value, dict) else {}
        tendency_id = str(raw.get("id") or "").strip()
        content = str(raw.get("content") or "").strip()
        try:
            source = TendencySource(str(raw.get("source") or ""))
            status = TendencyStatus(str(raw.get("status") or "active"))
        except ValueError:
            return None
        if not tendency_id or not content:
            return None
        raw_evidence = raw.get("evidence")
        evidence = tuple(
            item
            for item_value in (raw_evidence if isinstance(raw_evidence, list) else [])
            if (item := RoleTendencyEvidence.from_dict(item_value)) is not None
        )
        confidence = (
            1.0
            if source is TendencySource.MANUAL
            else _bounded_confidence(raw.get("confidence"))
        )
        return cls(
            id=tendency_id,
            content=content,
            source=source,
            status=status,
            confidence=confidence,
            evidence=evidence,
            created_at=str(raw.get("created_at") or ""),
            updated_at=str(raw.get("updated_at") or ""),
        )


@dataclass(frozen=True)
class CuratorTendencyOperation:
    action: str
    tendency_id: str = ""
    content: str = ""
    confidence: float = 0.0
    evidence: tuple[RoleTendencyEvidence, ...] = ()
    evidence_mode: str = "implicit"


@dataclass(frozen=True)
class RoleState:
    revision: int = 0
    character_axes: CharacterState = field(default_factory=CharacterState)
    relationship: RelationshipState = field(default_factory=RelationshipState)
    tendencies: tuple[RoleTendency, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "revision": self.revision,
            "character_axes": self.character_axes.to_dict(),
            "relationship": self.relationship.to_dict(),
            "tendencies": [item.to_dict() for item in self.tendencies],
        }

    @classmethod
    def from_dict(cls, value: object) -> RoleState:
        raw = value if isinstance(value, dict) else {}
        raw_tendencies = raw.get("tendencies")
        return cls(
            revision=max(0, int(raw.get("revision") or 0)),
            character_axes=CharacterState.from_dict(raw.get("character_axes")),
            relationship=RelationshipState.from_dict(raw.get("relationship")),
            tendencies=tuple(
                item
                for item_value in (
                    raw_tendencies if isinstance(raw_tendencies, list) else []
                )
                if (item := RoleTendency.from_dict(item_value)) is not None
            ),
        )


def _bounded_axis(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number):
        return 0.0
    return round(min(1.0, max(-1.0, number)), 4)


def _bounded_confidence(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number):
        return 0.0
    return round(min(1.0, max(0.0, number)), 4)
