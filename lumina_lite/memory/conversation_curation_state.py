from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import NoReturn
from uuid import uuid4

from lumina_lite.atomic_io import atomic_write_json
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads
from lumina_lite.memory.storage_boundaries import (
    MAX_CONVERSATION_CURATION_STATE_FILE_BYTES,
    StorageBoundaryError,
    read_bounded_bytes,
)
from lumina_lite.storage_transaction import (
    journal_move,
    journal_replace,
    on_rollback,
    storage_transaction,
)


class CorruptConversationCurationStateError(RuntimeError):
    def __init__(self, reason_code: str) -> None:
        super().__init__(
            "Conversation curation state is corrupt and must be explicitly reset "
            f"before curation can continue: {reason_code}"
        )
        self.reason_code = reason_code


class ConversationCurationStateChangedError(RuntimeError):
    pass


@dataclass(frozen=True)
class ConversationCurationStateCorruption:
    path: str
    reason_code: str
    observed_bytes: int = 0
    limit_bytes: int = 0

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "path": self.path,
            "reason_code": self.reason_code,
        }
        if self.observed_bytes:
            result["observed_bytes"] = self.observed_bytes
        if self.limit_bytes:
            result["limit_bytes"] = self.limit_bytes
        return result


class ConversationCurationStateStore:
    """Owns the durable cursor for background conversation curation."""

    def __init__(self, memory_root: Path) -> None:
        self._path = Path(memory_root) / "curation" / "conversation-state.json"
        self._lock = threading.RLock()
        self._corruption: ConversationCurationStateCorruption | None = None

    @property
    def path(self) -> Path:
        return self._path

    def read(self) -> dict[str, object]:
        with self._lock:
            return self._read_locked()

    def write(
        self,
        state: dict[str, object],
        *,
        expected_state: dict[str, object] | None = None,
    ) -> None:
        normalized = _validate_state(state)
        with self._lock:
            current = self._read_locked()
            if expected_state is not None:
                expected = _validate_state(expected_state)
                if current != expected:
                    raise ConversationCurationStateChangedError(
                        "Conversation curation state changed while a batch was "
                        "being prepared."
                    )
            journal_replace(
                self._path,
                reader=lambda path: read_bounded_bytes(
                    path,
                    max_bytes=(
                        MAX_CONVERSATION_CURATION_STATE_FILE_BYTES
                    ),
                ),
            )
            on_rollback(self._invalidate_after_rollback)
            atomic_write_json(self._path, normalized)
            self._corruption = None

    def reset(self) -> Path | None:
        """Explicitly repair the cursor without deleting its source file."""

        with self._lock:
            archived_path: Path | None = None
            with storage_transaction():
                if self._path.exists():
                    archive_dir = self._path.parent / "archive"
                    archive_dir.mkdir(parents=True, exist_ok=True)
                    archived_path = archive_dir / (
                        self._path.stem
                        + "."
                        + datetime.now(timezone.utc).strftime(
                            "%Y%m%dT%H%M%S%fZ"
                        )
                        + "."
                        + uuid4().hex[:8]
                        + self._path.suffix
                    )
                    journal_move(self._path, archived_path)
                    on_rollback(self._invalidate_after_rollback)
                    os.replace(self._path, archived_path)
                journal_replace(
                    self._path,
                    reader=lambda path: read_bounded_bytes(
                        path,
                        max_bytes=(
                            MAX_CONVERSATION_CURATION_STATE_FILE_BYTES
                        ),
                    ),
                )
                on_rollback(self._invalidate_after_rollback)
                atomic_write_json(self._path, {})
            self._corruption = None
            return archived_path

    def corruption_status(self) -> list[dict[str, object]]:
        with self._lock:
            try:
                self._read_locked()
            except CorruptConversationCurationStateError:
                pass
            return (
                [self._corruption.to_dict()]
                if self._corruption is not None
                else []
            )

    def _read_locked(self) -> dict[str, object]:
        if not self._path.exists():
            self._corruption = None
            return {}
        try:
            content = read_bounded_bytes(
                self._path,
                max_bytes=MAX_CONVERSATION_CURATION_STATE_FILE_BYTES,
            )
        except StorageBoundaryError as exc:
            issue = exc.issue
            self._raise_corrupt(
                issue.reason_code,
                cause=exc,
                observed_bytes=issue.observed_bytes,
                limit_bytes=issue.limit_bytes,
            )
        except OSError as exc:
            self._raise_corrupt("source_unreadable", cause=exc)
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            self._raise_corrupt("invalid_utf8", cause=exc)
        try:
            value = strict_json_loads(text)
        except JsonDocumentError as exc:
            self._raise_corrupt("invalid_json", cause=exc)
        try:
            normalized = _validate_state(value)
        except ValueError as exc:
            self._raise_corrupt(str(exc), cause=exc)
        self._corruption = None
        return normalized

    def _invalidate_after_rollback(self) -> None:
        with self._lock:
            self._corruption = None

    def _raise_corrupt(
        self,
        reason_code: str,
        *,
        cause: Exception,
        observed_bytes: int = 0,
        limit_bytes: int = 0,
    ) -> NoReturn:
        self._corruption = ConversationCurationStateCorruption(
            path=str(self._path),
            reason_code=reason_code,
            observed_bytes=observed_bytes,
            limit_bytes=limit_bytes,
        )
        raise CorruptConversationCurationStateError(reason_code) from cause


def _validate_state(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError("non_object_json")
    if not value:
        return {}
    required = {
        "last_processed_turn_id",
        "last_batch_id",
        "processed_at",
    }
    if set(value) != required:
        raise ValueError("invalid_state_fields")
    turn_id = _bounded_nonempty_string(
        value.get("last_processed_turn_id"),
        reason_code="invalid_last_processed_turn_id",
        limit=256,
    )
    batch_id = _bounded_nonempty_string(
        value.get("last_batch_id"),
        reason_code="invalid_last_batch_id",
        limit=256,
    )
    processed_at = _bounded_nonempty_string(
        value.get("processed_at"),
        reason_code="invalid_processed_at",
        limit=128,
    )
    try:
        parsed_at = datetime.fromisoformat(processed_at)
    except ValueError as exc:
        raise ValueError("invalid_processed_at") from exc
    if parsed_at.tzinfo is None:
        raise ValueError("invalid_processed_at")
    return {
        "last_processed_turn_id": turn_id,
        "last_batch_id": batch_id,
        "processed_at": processed_at,
    }


def _bounded_nonempty_string(
    value: object,
    *,
    reason_code: str,
    limit: int,
) -> str:
    if not isinstance(value, str):
        raise ValueError(reason_code)
    normalized = value.strip()
    if not normalized or len(normalized) > limit:
        raise ValueError(reason_code)
    return normalized
