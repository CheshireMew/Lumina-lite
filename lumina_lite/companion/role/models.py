from __future__ import annotations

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
class RoleState:
    revision: int = 0
    character: CharacterState = field(default_factory=CharacterState)
    relationship: RelationshipState = field(default_factory=RelationshipState)

    def to_dict(self) -> dict[str, object]:
        return {
            "revision": self.revision,
            "character": self.character.to_dict(),
            "relationship": self.relationship.to_dict(),
        }

    @classmethod
    def from_dict(cls, value: object) -> RoleState:
        raw = value if isinstance(value, dict) else {}
        return cls(
            revision=max(0, int(raw.get("revision") or 0)),
            character=CharacterState.from_dict(raw.get("character")),
            relationship=RelationshipState.from_dict(raw.get("relationship")),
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
    text: str
    source_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {"text": self.text, "source_refs": list(self.source_refs)}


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
class ConversationTurnEnvelope:
    route: TurnRoute
    dialogue_act: DialogueAct
    scene: str
    user_intent: str
    response_strategy: str
    speech: str
    affect: str = "neutral"
    stance: CharacterState = field(default_factory=CharacterState)
    relationship_observation: RelationshipState = field(default_factory=RelationshipState)
    grounding: TurnGrounding = field(default_factory=TurnGrounding)
    task: TaskBrief | None = None
    task_control: TaskControl | None = None
    evidence_refs: tuple[str, ...] = ()
    runtime_refs: tuple[str, ...] = ()
    conversation_refs: tuple[str, ...] = ()
    validation_error: str = ""

    @property
    def should_execute(self) -> bool:
        return self.route is TurnRoute.TASK and self.task is not None

    def to_dict(self) -> dict[str, object]:
        return {
            "route": self.route.value,
            "dialogue_act": self.dialogue_act.value,
            "scene": self.scene,
            "user_intent": self.user_intent,
            "response_strategy": self.response_strategy,
            "speech": self.speech,
            "affect": self.affect,
            "stance": self.stance.to_dict(),
            "relationship_observation": self.relationship_observation.to_dict(),
            "grounding": self.grounding.to_dict(),
            "task": self.task.to_dict() if self.task is not None else None,
            "task_control": (
                self.task_control.to_dict() if self.task_control is not None else None
            ),
        }


def _bounded_axis(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return round(min(1.0, max(-1.0, number)), 4)
