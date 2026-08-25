from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from lumina_lite.companion.task_brief import TaskBrief, TaskControl
from lumina_lite.contracts.role_state import (
    CharacterState as CharacterState,
)
from lumina_lite.contracts.role_state import (
    RelationshipState as RelationshipState,
)
from lumina_lite.contracts.role_state import (
    RoleState as RoleState,
)
from lumina_lite.contracts.role_state import (
    RoleTendency as RoleTendency,
)
from lumina_lite.contracts.role_state import (
    RoleTendencyEvidence as RoleTendencyEvidence,
)
from lumina_lite.contracts.role_state import (
    TendencySource as TendencySource,
)
from lumina_lite.contracts.role_state import (
    TendencyStatus as TendencyStatus,
)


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
    REMINDER = "reminder"
    CHECK_IN = "check_in"
    WEEKLY_REVIEW = "weekly_review"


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


class CommitmentIntentAction(str, Enum):
    CREATE = "create"
    UPDATE = "update"
    CONFIRM = "confirm"
    SNOOZE = "snooze"
    COMPLETE = "complete"
    ARCHIVE = "archive"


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
class CommitmentIntent:
    action: CommitmentIntentAction
    commitment_id: str = ""
    title: str = ""
    notes: str = ""
    due_at: str = ""
    remind_at: str = ""
    recurrence: str = ""
    kind: str = ""
    source_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action.value,
            "commitment_id": self.commitment_id,
            "title": self.title,
            "notes": self.notes,
            "due_at": self.due_at,
            "remind_at": self.remind_at,
            "recurrence": self.recurrence,
            "kind": self.kind,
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
    commitment_intent: CommitmentIntent | None = None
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
            "commitment_intent": (
                self.commitment_intent.to_dict()
                if self.commitment_intent is not None
                else None
            ),
        }
