from __future__ import annotations

import logging
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from threading import RLock
from typing import Any, Callable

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
    ROLE_TURN_DECIDED = "role_turn_decided"
    CONFIG_CHANGED = "config_changed"
    CONFIG_RECOVERY_NOTICE = "config_recovery_notice"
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


@dataclass(frozen=True)
class RuntimeEvent:
    type: EventType
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        if not isinstance(self.type, EventType):
            raise TypeError("RuntimeEvent.type must be an EventType")


EventHandler = Callable[[RuntimeEvent], None]


class EventBus:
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
        payload: Mapping[str, Any] | None = None,
    ) -> RuntimeEvent:
        if not isinstance(event_type, EventType):
            raise TypeError("event_type must be an EventType")
        # Event payload ownership transfers at publish time.  Keeping the
        # caller's mutable dictionary here lets a later caller mutation change
        # an event that subscribers have already observed or retained.
        event = RuntimeEvent(
            type=event_type,
            payload=deepcopy(dict(payload)) if payload is not None else {},
        )
        with self._lock:
            subscribers = tuple(self._subscribers)
        for handler in subscribers:
            try:
                handler(
                    RuntimeEvent(
                        type=event.type,
                        payload=deepcopy(event.payload),
                        created_at=event.created_at,
                    )
                )
            except Exception:
                logger.exception("Runtime event subscriber failed for %s", event_type.value)
        return event
