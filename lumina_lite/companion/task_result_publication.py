from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from lumina_lite.atomic_io import atomic_write_json
from lumina_lite.companion.turn_repository import TurnRepository
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.events import EventBus, EventType
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads
from lumina_lite.memory.storage_boundaries import MIB, StorageBoundaryError, read_bounded_bytes

PUBLICATION_SCHEMA_VERSION = 1
MAX_PUBLICATION_BYTES = 2 * MIB
PublicationStatus = Literal["staged", "history_committed", "presented", "acknowledged"]
_STATUS_ORDER: dict[PublicationStatus, int] = {
    "staged": 0,
    "history_committed": 1,
    "presented": 2,
    "acknowledged": 3,
}


def result_delivery_id(task_id: str, revision: int) -> str:
    return f"agent-result:{task_id}:r{max(1, revision)}"


def result_turn_id(delivery_id: str) -> str:
    digest = hashlib.sha256(delivery_id.encode("utf-8")).hexdigest()[:24]
    return f"turn_agent_result_{digest}"


def result_message_id(delivery_id: str) -> str:
    digest = hashlib.sha256(delivery_id.encode("utf-8")).hexdigest()[:20]
    return f"message_agent_result_{digest}"


@dataclass(frozen=True, slots=True)
class TaskResultPublication:
    delivery_id: str
    task_id: str
    revision: int
    context: CompanionContext
    assistant_message: str
    speech_message: str
    tts_style: str
    role_metadata: dict[str, object]
    task_result_summary: dict[str, object]
    status: PublicationStatus = "staged"
    last_error: str = ""
    created_at: str = ""
    updated_at: str = ""

    @property
    def turn_id(self) -> str:
        return result_turn_id(self.delivery_id)

    @property
    def message_id(self) -> str:
        return result_message_id(self.delivery_id)

    def to_dict(self) -> dict[str, object]:
        now = datetime.now(timezone.utc).isoformat()
        return {
            "schema_version": PUBLICATION_SCHEMA_VERSION,
            "delivery_id": self.delivery_id,
            "task_id": self.task_id,
            "revision": self.revision,
            "turn_id": self.turn_id,
            "message_id": self.message_id,
            "context": {
                "user_id": self.context.user_id,
                "user_name": self.context.user_name,
                "avatar_id": self.context.avatar_id,
                "session_id": self.context.session_id,
                "turn_id": self.turn_id,
                "trace_id": self.context.trace_id,
                "parent_trace_id": self.context.parent_trace_id,
                "workspace_root": self.context.workspace_root,
            },
            "assistant_message": self.assistant_message,
            "speech_message": self.speech_message,
            "tts_style": self.tts_style,
            "role_metadata": dict(self.role_metadata),
            "task_result_summary": dict(self.task_result_summary),
            "status": self.status,
            "last_error": self.last_error,
            "created_at": self.created_at or now,
            "updated_at": now,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> TaskResultPublication:
        if value.get("schema_version") != PUBLICATION_SCHEMA_VERSION:
            raise ValueError("unsupported_task_result_publication_schema")
        delivery_id = _required_text(value, "delivery_id")
        task_id = _required_text(value, "task_id")
        revision = value.get("revision")
        if type(revision) is not int or revision < 1:
            raise ValueError("invalid_task_result_publication_revision")
        status = value.get("status")
        if status not in _STATUS_ORDER:
            raise ValueError("invalid_task_result_publication_status")
        context_value = value.get("context")
        if not isinstance(context_value, dict):
            raise ValueError("task_result_publication_context_required")
        expected_turn_id = result_turn_id(delivery_id)
        expected_message_id = result_message_id(delivery_id)
        if value.get("turn_id") != expected_turn_id or value.get("message_id") != expected_message_id:
            raise ValueError("task_result_publication_identity_mismatch")
        context = CompanionContext(
            user_id=_required_text(context_value, "user_id"),
            user_name=_required_text(context_value, "user_name"),
            avatar_id=_required_text(context_value, "avatar_id"),
            session_id=_required_text(context_value, "session_id"),
            turn_id=expected_turn_id,
            trace_id=str(context_value.get("trace_id") or ""),
            parent_trace_id=str(context_value.get("parent_trace_id") or ""),
            workspace_root=str(context_value.get("workspace_root") or ""),
        )
        role_metadata = value.get("role_metadata")
        summary = value.get("task_result_summary")
        if not isinstance(role_metadata, dict) or not isinstance(summary, dict):
            raise ValueError("task_result_publication_payload_required")
        return cls(
            delivery_id=delivery_id,
            task_id=task_id,
            revision=revision,
            context=context,
            assistant_message=_required_text(value, "assistant_message"),
            speech_message=_required_text(value, "speech_message"),
            tts_style=str(value.get("tts_style") or "natural"),
            role_metadata=dict(role_metadata),
            task_result_summary=dict(summary),
            status=status,
            last_error=str(value.get("last_error") or ""),
            created_at=_required_text(value, "created_at"),
            updated_at=_required_text(value, "updated_at"),
        )


class TaskResultPublicationStore:
    """Durable outbox for task-result conversation publication and acknowledgement."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root) / "result-publications"
        self._lock = threading.RLock()
        self.root.mkdir(parents=True, exist_ok=True)

    def stage(self, publication: TaskResultPublication) -> TaskResultPublication:
        with self._lock:
            existing = self.get(publication.delivery_id)
            if existing is not None:
                return existing
            return self.save(publication)

    def save(self, publication: TaskResultPublication) -> TaskResultPublication:
        payload = publication.to_dict()
        encoded = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        if len(encoded) > MAX_PUBLICATION_BYTES:
            raise ValueError("task_result_publication_exceeds_storage_boundary")
        normalized = TaskResultPublication.from_dict(payload)
        with self._lock:
            atomic_write_json(self._path(normalized.delivery_id), normalized.to_dict())
        return normalized

    def get(self, delivery_id: str) -> TaskResultPublication | None:
        path = self._path(delivery_id)
        if not path.exists():
            return None
        try:
            raw = read_bounded_bytes(path, max_bytes=MAX_PUBLICATION_BYTES)
            value = strict_json_loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, JsonDocumentError, StorageBoundaryError) as exc:
            raise ValueError(f"task_result_publication_is_corrupt:{path.name}") from exc
        if not isinstance(value, dict):
            raise ValueError("task_result_publication_root_must_be_object")
        return TaskResultPublication.from_dict(value)

    def pending(self) -> list[TaskResultPublication]:
        records: list[TaskResultPublication] = []
        with self._lock:
            for path in sorted(self.root.glob("*.json")):
                record = self.get_by_path(path)
                if record.status != "acknowledged":
                    records.append(record)
        return records

    def get_by_path(self, path: Path) -> TaskResultPublication:
        try:
            raw = read_bounded_bytes(path, max_bytes=MAX_PUBLICATION_BYTES)
            value = strict_json_loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, JsonDocumentError, StorageBoundaryError) as exc:
            raise ValueError(f"task_result_publication_is_corrupt:{path.name}") from exc
        if not isinstance(value, dict):
            raise ValueError("task_result_publication_root_must_be_object")
        return TaskResultPublication.from_dict(value)

    def advance(
        self,
        delivery_id: str,
        status: PublicationStatus,
        *,
        last_error: str = "",
    ) -> TaskResultPublication:
        with self._lock:
            current = self.get(delivery_id)
            if current is None:
                raise ValueError(f"unknown_task_result_publication:{delivery_id}")
            if _STATUS_ORDER[status] < _STATUS_ORDER[current.status]:
                return current
            return self.save(replace(current, status=status, last_error=last_error))

    def enrich(
        self,
        delivery_id: str,
        *,
        assistant_message: str,
        speech_message: str,
        tts_style: str,
        role_metadata: dict[str, object],
    ) -> TaskResultPublication:
        with self._lock:
            current = self.get(delivery_id)
            if current is None:
                raise ValueError(f"unknown_task_result_publication:{delivery_id}")
            if current.status != "staged":
                return current
            return self.save(
                replace(
                    current,
                    assistant_message=assistant_message,
                    speech_message=speech_message,
                    tts_style=tts_style,
                    role_metadata=dict(role_metadata),
                    last_error="",
                )
            )

    def _path(self, delivery_id: str) -> Path:
        digest = hashlib.sha256(delivery_id.encode("utf-8")).hexdigest()
        return self.root / f"{digest}.json"


class TaskResultPublicationService:
    """Publishes one durable history result and then its replaceable live projections."""

    def __init__(
        self,
        *,
        store: TaskResultPublicationStore,
        turns: Callable[[], TurnRepository],
        events: EventBus,
        schedule_curation: Callable[[], None],
        queue_speech: Callable[[str, str], object],
    ) -> None:
        self.store = store
        self._turns = turns
        self._events = events
        self._schedule_curation = schedule_curation
        self._queue_speech = queue_speech

    def publish(self, delivery_id: str) -> None:
        record = self.store.get(delivery_id)
        if record is None:
            raise ValueError(f"unknown_task_result_publication:{delivery_id}")
        persisted_message = record.assistant_message
        if _STATUS_ORDER[record.status] < _STATUS_ORDER["history_committed"]:
            _turn_id, persisted, _created = self._turns().record_completed_idempotent(
                record.context,
                user_message="",
                assistant_message=record.assistant_message,
                role_metadata={
                    **record.role_metadata,
                    "task_result": dict(record.task_result_summary),
                    "result_delivery_id": record.delivery_id,
                },
                delivery_id=record.delivery_id,
            )
            persisted_message = str(persisted.get("assistant_message") or record.assistant_message)
            record = self.store.advance(delivery_id, "history_committed")
            self._schedule_curation()
        if _STATUS_ORDER[record.status] < _STATUS_ORDER["presented"]:
            # Durable history is the user-result truth. Mark this disposable live
            # projection before emitting it so an in-process retry cannot duplicate it.
            record = self.store.advance(delivery_id, "presented")
            context = {
                "message_id": record.message_id,
                "turn_id": record.turn_id,
                "phase": "task_result",
                "task_id": record.task_id,
            }
            self._events.publish(EventType.ASSISTANT_MESSAGE_STARTED, context)
            self._events.publish(
                EventType.ASSISTANT_MESSAGE_DELTA,
                {**context, "content": persisted_message},
            )
            summary = record.task_result_summary
            artifacts_value = summary.get("artifacts")
            omitted_value = summary.get("omitted_count")
            self._events.publish(
                EventType.ASSISTANT_MESSAGE_FINISHED,
                {
                    **context,
                    "content": persisted_message,
                    "artifacts": (
                        list(artifacts_value)
                        if isinstance(artifacts_value, list)
                        else []
                    ),
                    "omitted_count": (
                        dict(omitted_value)
                        if isinstance(omitted_value, dict)
                        else {}
                    ),
                },
            )
            self._queue_speech(record.speech_message, record.tts_style)


def _required_text(value: dict[str, Any], key: str) -> str:
    result = value.get(key)
    if not isinstance(result, str) or not result.strip():
        raise ValueError(f"task_result_publication_{key}_required")
    return result
