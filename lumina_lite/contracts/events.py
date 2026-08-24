from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from threading import RLock
from typing import Callable, NoReturn, Union, cast

logger = logging.getLogger(__name__)


class EventType(str, Enum):
    AGENT_CLI_ERROR_DELTA = "agent_cli_error_delta"
    AGENT_CLI_JSON = "agent_cli_json"
    AGENT_CLI_OUTPUT_DELTA = "agent_cli_output_delta"
    AGENT_CLI_PERMISSION_REQUIRED = "agent_cli_permission_required"
    AGENT_DECISION_MADE = "agent_decision_made"
    AGENT_STEP_FINISHED = "agent_step_finished"
    AGENT_STEP_STARTED = "agent_step_started"
    AGENT_TASK_FINISHED = "agent_task_finished"
    AGENT_TASK_PLAN_CREATED = "agent_task_plan_created"
    AGENT_TASK_STARTED = "agent_task_started"
    AGENT_TASK_STATUS_CHANGED = "agent_task_status_changed"
    AGENT_TASK_PROJECTION_READY = "agent_task_projection_ready"
    ASSISTANT_MESSAGE_DELTA = "assistant_message_delta"
    ASSISTANT_MESSAGE_FINISHED = "assistant_message_finished"
    ASSISTANT_MESSAGE_INTERRUPTED = "assistant_message_interrupted"
    ASSISTANT_MESSAGE_STARTED = "assistant_message_started"
    AVATAR_MOTION_REQUESTED = "avatar_motion_requested"
    AVATAR_PACKAGE_IMPORTED = "avatar_package_imported"
    ROLE_TURN_DECIDED = "role_turn_decided"
    CONFIG_CHANGED = "config_changed"
    CONFIG_RECOVERY_NOTICE = "config_recovery_notice"
    CONTINUITY_CHANGED = "continuity_changed"
    CONTINUITY_DELIVERY_DUE = "continuity_delivery_due"
    CONTINUITY_DELIVERY_PRESENTED = "continuity_delivery_presented"
    DATA_BACKUP_CREATED = "data_backup_created"
    DATA_RESTORE_COMPLETED = "data_restore_completed"
    CONTEXT_PACK_BUILT = "context_pack_built"
    MEMORY_INDEX_REBUILT = "memory_index_rebuilt"
    MEMORY_ITEM_ARCHIVED = "memory_item_archived"
    MEMORY_ITEM_CONFIRMED = "memory_item_confirmed"
    MEMORY_ITEM_CREATED = "memory_item_created"
    MEMORY_ITEM_PENDING = "memory_item_pending"
    MEMORY_ITEM_UPDATED = "memory_item_updated"
    MEMORY_TURN_RECORDED = "memory_turn_recorded"
    RUNTIME_ERROR = "runtime_error"
    RUNTIME_READY = "runtime_ready"
    SETUP_CHECK_COMPLETED = "setup_check_completed"
    SYSTEM_NOTIFICATION = "system_notification"
    STT_FINISHED = "stt_finished"
    STT_STARTED = "stt_started"
    TTS_FINISHED = "tts_finished"
    TTS_STARTED = "tts_started"
    TURN_FINISHED = "turn_finished"
    TURN_FAILED = "turn_failed"
    TURN_REJECTED = "turn_rejected"
    TURN_STARTED = "turn_started"
    TURN_STATUS = "turn_status"
    USER_MESSAGE_RECORDED = "user_message_recorded"
    WORKSPACE_PROFILES_CHANGED = "workspace_profiles_changed"


class TurnStatusMessageCode(str, Enum):
    """Stable runtime meaning; presentation layers own localized text."""

    THINKING = "thinking"
    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    TASK_ACCEPTED = "task_accepted"


JsonScalar = Union[None, bool, int, float, str]
JsonValue = Union[JsonScalar, "FrozenDict", "FrozenList"]


def _immutable(*_args: object, **_kwargs: object) -> NoReturn:
    raise TypeError("runtime event payloads are immutable")


class FrozenList(list[JsonValue]):
    """List-compatible immutable JSON sequence for legacy UI consumers."""

    __setitem__ = _immutable
    __delitem__ = _immutable
    __iadd__ = _immutable
    __imul__ = _immutable
    append = _immutable
    clear = _immutable
    extend = _immutable
    insert = _immutable
    pop = _immutable
    remove = _immutable
    reverse = _immutable
    sort = _immutable

    def __deepcopy__(self, _memo: dict[int, object]) -> FrozenList:
        return self


class FrozenDict(dict[str, JsonValue]):
    """Dict-compatible immutable JSON object for existing projections."""

    __setitem__ = _immutable
    __delitem__ = _immutable
    __ior__ = _immutable
    clear = _immutable
    pop = _immutable
    popitem = _immutable
    setdefault = _immutable
    update = _immutable

    def __deepcopy__(self, _memo: dict[int, object]) -> FrozenDict:
        return self


def _freeze_json(value: object, *, path: str) -> JsonValue:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        frozen: dict[str, JsonValue] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"runtime event payload key at {path} must be text")
            frozen[key] = _freeze_json(item, path=f"{path}.{key}")
        return FrozenDict(frozen)
    if isinstance(value, (list, tuple)):
        return FrozenList(
            [_freeze_json(item, path=f"{path}[{index}]") for index, item in enumerate(value)]
        )
    raise TypeError(
        f"runtime event payload value at {path} is not JSON-compatible: "
        f"{type(value).__name__}"
    )


@dataclass(frozen=True)
class RuntimeEvent:
    type: EventType
    payload: dict[str, object] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        if not isinstance(self.type, EventType):
            raise TypeError("RuntimeEvent.type must be an EventType")
        if not isinstance(self.payload, FrozenDict):
            frozen = _freeze_json(self.payload, path="payload")
            if not isinstance(frozen, FrozenDict):
                raise TypeError("RuntimeEvent.payload must be a mapping")
            object.__setattr__(self, "payload", cast(dict[str, object], frozen))


EventHandler = Callable[[RuntimeEvent], None]


class EventBus:
    """Synchronous notification bus carrying one immutable event instance."""

    def __init__(self) -> None:
        self._subscribers: list[EventHandler] = []
        self._lock = RLock()

    def subscribe(self, handler: EventHandler) -> Callable[[], None]:
        with self._lock:
            self._subscribers.append(handler)

        def unsubscribe() -> None:
            with self._lock:
                if handler in self._subscribers:
                    self._subscribers.remove(handler)

        return unsubscribe

    def publish(
        self,
        event_type: EventType,
        payload: Mapping[str, object] | None = None,
    ) -> RuntimeEvent:
        if not isinstance(event_type, EventType):
            raise TypeError("event_type must be an EventType")
        frozen = _freeze_json(payload or {}, path="payload")
        if not isinstance(frozen, FrozenDict):
            raise TypeError("runtime event payload must be a mapping")
        event = RuntimeEvent(
            type=event_type,
            payload=cast(dict[str, object], frozen),
        )
        with self._lock:
            subscribers = tuple(self._subscribers)
        for handler in subscribers:
            try:
                handler(event)
            except Exception:
                logger.exception("Runtime event subscriber failed for %s", event_type.value)
        return event


def publish_runtime_error(
    events: EventBus,
    *,
    kind: str,
    scope: str,
    operation_id: str,
    message: str,
    details: Mapping[str, object] | None = None,
) -> RuntimeEvent:
    """Publish the one normalized runtime-error envelope."""

    payload: dict[str, object] = {
        "kind": kind.strip() or "runtime_error",
        "scope": scope.strip() or "runtime",
        "operation_id": operation_id.strip() or "unscoped",
        "message": message.strip() or "Runtime operation failed.",
    }
    if details:
        payload["details"] = dict(details)
    return events.publish(EventType.RUNTIME_ERROR, payload)
