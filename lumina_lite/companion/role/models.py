from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from lumina_lite.companion.task_brief import TaskBrief, TaskControl


class TurnRoute(str, Enum):
    CONVERSATION = "conversation"
    CLARIFY = "clarify"
    TASK = "task"
    TASK_CONTROL = "task_control"
    RUNTIME_EVENT = "runtime_event"


class DialogueAct(str, Enum):
    RESPOND = "respond"
    RECALL = "recall"
    REPAIR = "repair"
    CLARIFY = "clarify"
    TASK_ACK = "task_ack"
    TASK_CONTROL = "task_control"
    PERMISSION = "permission"
    TASK_RESULT = "task_result"


class UserNeed(str, Enum):
    CONNECTION = "connection"
    INFORMATION = "information"
    LISTENING = "listening"
    COMFORT = "comfort"
    CELEBRATION = "celebration"
    DISCUSSION = "discussion"
    OPINION = "opinion"
    ACTION = "action"
    REPAIR = "repair"


class ResponseMode(str, Enum):
    ENGAGE = "engage"
    ANSWER = "answer"
    LISTEN = "listen"
    COMFORT = "comfort"
    CELEBRATE = "celebrate"
    EXPLORE = "explore"
    CHALLENGE = "challenge"
    CLARIFY = "clarify"
    ACKNOWLEDGE = "acknowledge"


class GroundingKind(str, Enum):
    MEMORY = "memory"
    CONVERSATION = "conversation"
    RUNTIME = "runtime"


class MemoryIntentAction(str, Enum):
    CREATE = "create"
    UPDATE = "update"
    ARCHIVE = "archive"
    CONFIRM = "confirm"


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
            for value in (raw_evidence if isinstance(raw_evidence, list) else [])
            if (item := RoleTendencyEvidence.from_dict(value)) is not None
        )
        confidence = 1.0 if source is TendencySource.MANUAL else _bounded_confidence(
            raw.get("confidence")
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
                for value in (
                    raw_tendencies if isinstance(raw_tendencies, list) else []
                )
                if (item := RoleTendency.from_dict(value)) is not None
            ),
        )


@dataclass(frozen=True)
class RoleEvidence:
    evidence_id: str
    kind: str
    content: str
    source: str

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.evidence_id,
            "kind": self.kind,
            "content": self.content,
            "source": self.source,
        }


@dataclass(frozen=True)
class GroundedClaim:
    kind: GroundingKind
    text: str
    source_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "text": self.text,
            "source_refs": list(self.source_refs),
        }


@dataclass(frozen=True)
class TurnGrounding:
    claims: tuple[GroundedClaim, ...] = ()
    uncertain_points: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "claims": [claim.to_dict() for claim in self.claims],
            "uncertain_points": list(self.uncertain_points),
        }


@dataclass(frozen=True)
class MemoryIntent:
    action: MemoryIntentAction
    category: str = ""
    memory_id: str = ""
    content: str = ""
    scope_kind: str = "global"
    source_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action.value,
            "category": self.category,
            "memory_id": self.memory_id,
            "content": self.content,
            "scope_kind": self.scope_kind,
            "source_refs": list(self.source_refs),
        }


@dataclass(frozen=True)
class ConversationTurnEnvelope:
    route: TurnRoute
    dialogue_act: DialogueAct
    user_need: UserNeed
    response_mode: ResponseMode
    speech: str
    affect: str = "neutral"
    grounding: TurnGrounding = field(default_factory=TurnGrounding)
    task: TaskBrief | None = None
    task_control: TaskControl | None = None
    memory_intent: MemoryIntent | None = None
    evidence_refs: tuple[str, ...] = ()
    runtime_refs: tuple[str, ...] = ()
    conversation_refs: tuple[str, ...] = ()
    validation_error: str = ""

    @property
    def should_execute(self) -> bool:
        return (
            self.route is TurnRoute.TASK
            and self.task is not None
            and self.task.is_ready
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "route": self.route.value,
            "dialogue_act": self.dialogue_act.value,
            "user_need": self.user_need.value,
            "response_mode": self.response_mode.value,
            "speech": self.speech,
            "affect": self.affect,
            "grounding": self.grounding.to_dict(),
            "task": self.task.to_dict() if self.task is not None else None,
            "task_control": (
                self.task_control.to_dict() if self.task_control is not None else None
            ),
            "memory_intent": (
                self.memory_intent.to_dict() if self.memory_intent is not None else None
            ),
        }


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
