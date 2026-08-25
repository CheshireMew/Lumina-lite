from __future__ import annotations

import hashlib
import heapq
import json
import os
import re
import threading
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from lumina_lite.atomic_io import atomic_write_text
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads
from lumina_lite.memory.corruption import StorageCorruption
from lumina_lite.memory.search_terms import extract_search_terms
from lumina_lite.memory.storage_boundaries import (
    MAX_HISTORY_FILE_BYTES,
    StorageBoundaryError,
    StorageBoundaryIssue,
    ensure_payload_within_boundary,
    read_bounded_bytes,
)
from lumina_lite.storage_transaction import (
    journal_append,
    journal_move,
    journal_replace,
    on_rollback,
    storage_transaction,
)

_SEGMENT_NAME = re.compile(
    r"^(?P<day>\d{4}-\d{2}-\d{2})\."
    r"(?P<sequence>\d{6})\."
    r"(?P<token>[0-9a-f]{16})\.jsonl$"
)
_LOCATION_CACHE_LIMIT = 1_024
_FILE_CACHE_LIMIT = 2_048


class CorruptHistoryError(RuntimeError):
    pass


class HistoryCursorNotFoundError(RuntimeError):
    pass


class HistoryStorageLimitError(RuntimeError):
    pass


@dataclass(frozen=True)
class HistoryCorruption(StorageCorruption):
    pass


@dataclass(frozen=True)
class _HistoryFileRead:
    items: tuple[dict[str, Any], ...]
    corruption: tuple[HistoryCorruption, ...]


@dataclass(frozen=True, order=True)
class _HistorySegment:
    day: str
    sequence: int
    token: str
    path: Path


@dataclass(frozen=True)
class _TurnLocation:
    segment: _HistorySegment
    index: int
    source_stamp: tuple[int, int] | None


@dataclass(frozen=True)
class _LocatedTurn:
    location: _TurnLocation
    item: dict[str, Any]


@dataclass(frozen=True)
class _SearchDocument:
    item: dict[str, Any]
    searchable: str
    terms: frozenset[str]


class ConversationHistoryStore:
    """Segmented JSONL conversation history with bounded per-file reads."""

    def __init__(self, memory_root: Path) -> None:
        self.root = Path(memory_root) / "history"
        self._lock = threading.RLock()
        self._turn_locations: OrderedDict[str, _TurnLocation] = OrderedDict()
        self._next_sequences: dict[str, int] = {}
        self._sequence_directory_stamp: int | None = None
        self._segments_cache: tuple[_HistorySegment, ...] | None = None
        self._segments_directory_stamp: int | None = None
        self._file_cache: OrderedDict[
            str,
            tuple[tuple[int, int] | None, _HistoryFileRead],
        ] = OrderedDict()
        self._search_documents: dict[str, _SearchDocument] = {}
        self._search_terms: dict[str, set[str]] = {}
        self._search_segment_keys: dict[str, set[str]] = {}
        self._search_directory_stamp: int | None = None
        self._corruption: tuple[HistoryCorruption, ...] = ()

    def ensure_initialized(self) -> None:
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)

    @property
    def archive_directory(self) -> Path:
        return self.root / "archive"

    def invalidate_cache(self) -> None:
        with self._lock:
            self._turn_locations.clear()
            self._next_sequences.clear()
            self._sequence_directory_stamp = None
            self._segments_cache = None
            self._segments_directory_stamp = None
            self._file_cache.clear()
            self._clear_search_index_locked()
            self._corruption = ()

    def list_turns(
        self,
        limit: int,
        *,
        before: str | None = None,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        selected: list[dict[str, Any]] = []
        with self._lock:
            for located in self._iter_located_turns_locked(reverse=True):
                if before is not None and not _is_before(
                    located.item.get("time"),
                    before,
                ):
                    continue
                selected.append(dict(located.item))
                if len(selected) >= limit:
                    break
        selected.reverse()
        return selected

    def list_dates(self) -> list[str]:
        with self._lock:
            return sorted(
                {segment.day for segment in self._segments_locked()},
                reverse=True,
            )

    def list_turns_for_date(
        self,
        day: str,
        *,
        limit: int,
        before: str | None = None,
    ) -> dict[str, object]:
        if limit <= 0:
            raise ValueError("history page limit must be positive")
        try:
            target_day = date.fromisoformat(day).isoformat()
        except ValueError:
            return {
                "items": [],
                "next_before": "",
                "has_more": False,
            }
        cursor = _decode_page_cursor(before, expected_day=target_day)
        if before and cursor is None:
            return {
                "items": [],
                "next_before": "",
                "has_more": False,
            }
        selected: list[_LocatedTurn] = []
        with self._lock:
            for located in self._iter_located_turns_locked(
                reverse=True,
                day=target_day,
                before_location=cursor,
            ):
                selected.append(located)
                if len(selected) > limit:
                    break
        has_more = len(selected) > limit
        page = selected[:limit]
        items = [dict(located.item) for located in reversed(page)]
        next_before = (
            _encode_page_cursor(page[-1].location)
            if has_more and page
            else ""
        )
        return {
            "items": items,
            "next_before": next_before,
            "has_more": has_more,
        }

    def list_turns_after(
        self,
        turn_id: str,
        *,
        limit: int,
        statuses: frozenset[str] | None = frozenset({"completed"}),
    ) -> list[dict[str, Any]]:
        if limit < 0:
            raise ValueError("history cursor limit must not be negative")
        cursor = turn_id.strip()
        with self._lock:
            start = self._find_turn_location_locked(cursor) if cursor else None
            if cursor and start is None:
                raise HistoryCursorNotFoundError(
                    "The conversation curation cursor does not reference an "
                    "existing history turn."
                )
            selected: list[dict[str, Any]] = []
            for located in self._iter_located_turns_locked(
                reverse=False,
                after_location=start,
            ):
                if statuses is not None and _turn_status(
                    located.item
                ) not in statuses:
                    continue
                if limit == 0:
                    break
                selected.append(dict(located.item))
                if len(selected) >= limit:
                    break
            return selected

    def count_turns_after(
        self,
        turn_id: str,
        *,
        statuses: frozenset[str] | None = frozenset({"completed"}),
    ) -> int:
        cursor = turn_id.strip()
        with self._lock:
            start = self._find_turn_location_locked(cursor) if cursor else None
            if cursor and start is None:
                raise HistoryCursorNotFoundError(
                    "The conversation curation cursor does not reference an "
                    "existing history turn."
                )
            count = 0
            for located in self._iter_located_turns_locked(
                reverse=False,
                after_location=start,
            ):
                if (
                    statuses is None
                    or _turn_status(located.item) in statuses
                ):
                    count += 1
            return count

    def latest_turn_timestamp(self) -> datetime | None:
        with self._lock:
            for located in self._iter_located_turns_locked(reverse=True):
                value = located.item.get("time")
                if not isinstance(value, str):
                    continue
                try:
                    timestamp = datetime.fromisoformat(value)
                except ValueError:
                    continue
                if (
                    timestamp.tzinfo is not None
                    and timestamp.utcoffset() is not None
                ):
                    return timestamp
        return None

    def clear(self) -> int:
        with self._lock:
            segments = self._segments_locked()
            corruption: list[HistoryCorruption] = []
            cleared_turns = 0
            for segment in segments:
                result = self._read_segment_locked(segment)
                corruption.extend(result.corruption)
                cleared_turns += len(result.items)
            if corruption:
                self._corruption = tuple(corruption)
                raise CorruptHistoryError(
                    "Conversation history contains corrupt source data and "
                    "cannot be cleared until it is repaired."
                )
            archive_root = (
                self.archive_directory
                / (
                    "cleared-"
                    + datetime.now(timezone.utc).strftime(
                        "%Y%m%dT%H%M%S%fZ"
                    )
                    + "-"
                    + uuid4().hex[:8]
                )
            )
            with storage_transaction():
                for segment in segments:
                    destination = archive_root / segment.path.name
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    journal_move(segment.path, destination)
                    on_rollback(self.invalidate_cache)
                    os.replace(segment.path, destination)
            self.invalidate_cache()
            return cleared_turns

    def search(
        self,
        query: str,
        limit: int = 5,
        *,
        date_from: str = "",
        date_to: str = "",
        kind: str = "all",
        workspace_root: str = "",
    ) -> list[dict[str, Any]]:
        terms = extract_search_terms(query, min_ascii_length=2)
        if limit <= 0:
            return []
        start_day = _normalized_search_day(date_from, field_name="date_from")
        end_day = _normalized_search_day(date_to, field_name="date_to")
        normalized_kind = str(kind or "all").strip().lower()
        if normalized_kind not in {"all", "conversation", "memory", "task"}:
            raise ValueError("invalid_history_kind")
        if start_day and end_day and start_day > end_day:
            raise ValueError("invalid_history_date_range")
        if not terms:
            selected: list[dict[str, Any]] = []
            with self._lock:
                for located in self._iter_located_turns_locked(reverse=True):
                    if not _matches_history_filters(
                        located.item,
                        date_from=start_day,
                        date_to=end_day,
                        kind=normalized_kind,
                        workspace_root=workspace_root,
                    ):
                        continue
                    selected.append(dict(located.item))
                    if len(selected) >= limit:
                        break
            selected.reverse()
            return selected
        matches: list[tuple[int, str, str, dict[str, Any]]] = []
        with self._lock:
            self._ensure_search_index_locked()
            candidate_keys: set[str] = set()
            vocabulary = tuple(self._search_terms)
            for term in terms:
                for indexed_term in vocabulary:
                    if term in indexed_term:
                        candidate_keys.update(self._search_terms[indexed_term])
            for key in candidate_keys:
                document = self._search_documents.get(key)
                if document is None:
                    continue
                if not _matches_history_filters(
                    document.item,
                    date_from=start_day,
                    date_to=end_day,
                    kind=normalized_kind,
                    workspace_root=workspace_root,
                ):
                    continue
                score = sum(1 for term in terms if term in document.searchable)
                if not score:
                    continue
                candidate = (
                    score,
                    str(document.item.get("time") or ""),
                    key,
                    dict(document.item),
                )
                if len(matches) < limit:
                    heapq.heappush(matches, candidate)
                elif candidate[:3] > matches[0][:3]:
                    heapq.heapreplace(matches, candidate)
        selected = [item for _score, _time, _key, item in matches]
        return sorted(
            selected,
            key=lambda item: str(item.get("time") or ""),
        )

    def append_turn(
        self,
        *,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
        created_at: datetime,
        status: Literal["pending", "completed"] = "completed",
        role_metadata: dict[str, object] | None = None,
    ) -> str:
        turn_id = (
            context.turn_id.strip()
            or f"turn_{created_at.strftime('%Y%m%d_%H%M%S_%f')}"
        )
        entry = {
            "id": turn_id,
            "time": created_at.isoformat(),
            "user_id": context.user_id,
            "avatar_id": context.avatar_id,
            "workspace_root": context.workspace_root,
            "session_id": context.session_id,
            "trace_id": context.trace_id,
            "parent_trace_id": context.parent_trace_id,
            "user_message": user_message,
            "assistant_message": assistant_message,
            "status": status,
            "failure": {},
            **(dict(role_metadata) if role_metadata else {}),
        }
        line = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            ensure_payload_within_boundary(
                self.root,
                line,
                max_bytes=MAX_HISTORY_FILE_BYTES,
            )
        except StorageBoundaryError as exc:
            raise HistoryStorageLimitError(
                "Conversation turn exceeds the history segment boundary."
            ) from exc
        local_day = _history_day(created_at)
        with self._lock:
            self.ensure_initialized()
            sequence = self._next_sequence_locked(local_day)
            token = _turn_token(turn_id)
            path = self.root / _segment_filename(
                local_day,
                sequence,
                token,
            )
            journal_append(path)
            on_rollback(self.invalidate_cache)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("ab") as handle:
                handle.write(line)
                handle.flush()
                os.fsync(handle.fileno())
            self._next_sequences[local_day] = sequence + 1
            self._sequence_directory_stamp = (
                self._current_directory_stamp_locked()
            )
            segment = _segment_from_path(path)
            if segment is None:
                raise RuntimeError(f"invalid history segment path: {path}")
            self._remember_segment_locked(segment)
            parsed = _HistoryFileRead((dict(entry),), ())
            self._cache_file_read_locked(segment.path, parsed)
            if self._search_directory_stamp is not None:
                self._index_search_segment_locked(segment, parsed)
                self._search_directory_stamp = self._current_directory_stamp_locked()
            self._remember_location_locked(
                turn_id,
                _TurnLocation(
                    segment=segment,
                    index=0,
                    source_stamp=_path_source_stamp(path),
                ),
            )
        return turn_id

    def append_completed_turn_idempotent(
        self,
        *,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
        created_at: datetime,
        role_metadata: dict[str, object],
        delivery_id: str,
    ) -> tuple[str, dict[str, Any], bool]:
        """Append a completed delivery once, returning the persisted winner."""

        turn_id = context.turn_id.strip()
        if not turn_id or not delivery_id.strip():
            raise ValueError("idempotent history delivery requires stable identities")
        with self._lock:
            existing_location = self._find_turn_location_locked(turn_id)
            if existing_location is not None:
                parsed = self._read_segment_locked(existing_location.segment)
                if parsed.corruption:
                    self._corruption = parsed.corruption
                    raise CorruptHistoryError(
                        "Conversation history segment is corrupt and cannot be read: "
                        f"{existing_location.segment.path}"
                    )
                existing = next(
                    (
                        dict(item)
                        for item in parsed.items
                        if str(item.get("id") or "") == turn_id
                    ),
                    None,
                )
                if existing is None:
                    self._turn_locations.pop(turn_id, None)
                else:
                    if str(existing.get("result_delivery_id") or "") != delivery_id:
                        raise CorruptHistoryError(
                            "Conversation turn identity is already owned by another delivery."
                        )
                    if _turn_status(existing) != "completed":
                        raise CorruptHistoryError(
                            "Task-result delivery points to a non-completed history turn."
                        )
                    return turn_id, existing, False
            # Keep the lookup and append under the same re-entrant lock.  A
            # duplicate retry can otherwise pass the lookup before the first
            # writer appends the deterministic turn id.
            self.append_turn(
                context=context,
                user_message=user_message,
                assistant_message=assistant_message,
                created_at=created_at,
                status="completed",
                role_metadata={**role_metadata, "result_delivery_id": delivery_id},
            )
            location = self._find_turn_location_locked(turn_id)
            if location is None:
                raise RuntimeError("idempotent history append was not readable")
            parsed = self._read_segment_locked(location.segment)
            persisted = next(
                dict(item)
                for item in parsed.items
                if str(item.get("id") or "") == turn_id
            )
            return turn_id, persisted, True

    def complete_turn(
        self,
        turn_id: str,
        assistant_message: str,
        *,
        role_metadata: dict[str, object] | None = None,
    ) -> bool:
        return self._update_turn(
            turn_id,
            status="completed",
            assistant_message=assistant_message,
            failure={},
            role_metadata=role_metadata,
        )

    def fail_turn(
        self,
        turn_id: str,
        *,
        status: Literal["failed", "interrupted"],
        failure: dict[str, object],
    ) -> bool:
        return self._update_turn(
            turn_id,
            status=status,
            failure=dict(failure),
        )

    def update_turn_assistant(
        self,
        turn_id: str,
        assistant_message: str,
    ) -> bool:
        return self._update_turn(
            turn_id,
            assistant_message=assistant_message,
        )

    def recover_incomplete_turns(self) -> list[str]:
        recovered: list[str] = []
        with self._lock:
            for segment in reversed(self._segments_locked()):
                parsed = self._read_segment_locked(segment)
                if parsed.corruption:
                    self._corruption = parsed.corruption
                    break
                entries = list(parsed.items)
                pending = [
                    (index, entry)
                    for index, entry in enumerate(entries)
                    if _turn_status(entry) == "pending"
                ]
                if not pending:
                    break
                for index, entry in pending:
                    turn_id = str(entry.get("id") or "").strip()
                    if not turn_id:
                        continue
                    entries[index] = {
                        **entry,
                        "status": "interrupted",
                        "failure": {
                            "kind": "application_restart",
                            "detail": (
                                "应用在该回合完成前退出；输入已保留，但不会自动重试。"
                            ),
                        },
                    }
                    recovered.append(turn_id)
                if pending:
                    self._write_entries_locked(segment, entries)
            return recovered

    def corruption_status(self) -> list[dict[str, object]]:
        with self._lock:
            corruption: list[HistoryCorruption] = []
            for segment in self._segments_locked():
                corruption.extend(
                    self._read_segment_locked(segment, force=True).corruption
                )
            self._corruption = tuple(corruption)
            return [issue.to_dict() for issue in self._corruption]

    def _update_turn(
        self,
        turn_id: str,
        *,
        status: Literal["completed", "failed", "interrupted"] | None = None,
        assistant_message: str | None = None,
        failure: dict[str, object] | None = None,
        role_metadata: dict[str, object] | None = None,
    ) -> bool:
        target = turn_id.strip()
        if not target:
            return False
        with self._lock:
            location = self._find_turn_location_locked(target)
            if location is None:
                return False
            parsed = self._read_segment_locked(location.segment)
            if parsed.corruption:
                self._corruption = parsed.corruption
                raise CorruptHistoryError(
                    "Conversation history segment is corrupt and cannot be "
                    f"updated: {location.segment.path}"
                )
            entries = list(parsed.items)
            index = (
                location.index
                if location.index < len(entries)
                and str(entries[location.index].get("id") or "") == target
                else next(
                    (
                        position
                        for position, entry in enumerate(entries)
                        if str(entry.get("id") or "") == target
                    ),
                    -1,
                )
            )
            if index < 0:
                self._turn_locations.pop(target, None)
                return False
            current = entries[index]
            current_status = _turn_status(current)
            if status is not None and current_status != "pending":
                return current_status == status
            updated = dict(current)
            if status is not None:
                updated["status"] = status
            if assistant_message is not None:
                updated["assistant_message"] = assistant_message
            if failure is not None:
                updated["failure"] = dict(failure)
            if role_metadata:
                updated.update(role_metadata)
            entries[index] = updated
            self._write_entries_locked(location.segment, entries)
            self._remember_location_locked(
                target,
                _TurnLocation(
                    segment=location.segment,
                    index=index,
                    source_stamp=_path_source_stamp(
                        location.segment.path
                    ),
                ),
            )
            return True

    def _write_entries_locked(
        self,
        segment: _HistorySegment,
        entries: list[dict[str, Any]],
    ) -> None:
        payload = "".join(
            json.dumps(entry, ensure_ascii=False) + "\n"
            for entry in entries
        )
        encoded = payload.encode("utf-8")
        try:
            ensure_payload_within_boundary(
                segment.path,
                encoded,
                max_bytes=MAX_HISTORY_FILE_BYTES,
            )
        except StorageBoundaryError as exc:
            raise HistoryStorageLimitError(
                "Updated conversation turn exceeds the history segment "
                "boundary."
            ) from exc
        journal_replace(
            segment.path,
            reader=lambda path: read_bounded_bytes(
                path,
                max_bytes=MAX_HISTORY_FILE_BYTES,
            ),
        )
        on_rollback(self.invalidate_cache)
        atomic_write_text(segment.path, payload)
        parsed = _HistoryFileRead(tuple(dict(entry) for entry in entries), ())
        self._cache_file_read_locked(segment.path, parsed)
        if self._search_directory_stamp is not None:
            self._index_search_segment_locked(segment, parsed)

    def _iter_located_turns_locked(
        self,
        *,
        reverse: bool,
        day: str | None = None,
        before_location: tuple[str, int] | None = None,
        after_location: _TurnLocation | None = None,
    ) -> Iterator[_LocatedTurn]:
        segments = self._segments_locked(day=day)
        if reverse:
            segments = list(reversed(segments))
        after_key = (
            _segment_sort_key(after_location.segment)
            if after_location is not None
            else None
        )
        before_name, before_index = (
            before_location
            if before_location is not None
            else ("", -1)
        )
        before_reached = before_location is None
        for segment in segments:
            segment_key = _segment_sort_key(segment)
            if after_key is not None and segment_key < after_key:
                continue
            parsed = self._read_segment_locked(segment)
            if parsed.corruption:
                self._corruption = (
                    *self._corruption,
                    *parsed.corruption,
                )
            indexes = range(len(parsed.items) - 1, -1, -1) if reverse else range(
                len(parsed.items)
            )
            for index in indexes:
                if after_location is not None:
                    if segment_key == after_key and index <= after_location.index:
                        continue
                if not before_reached:
                    if segment.path.name == before_name:
                        before_reached = True
                        if index >= before_index:
                            continue
                    else:
                        continue
                item = parsed.items[index]
                location = _TurnLocation(
                    segment=segment,
                    index=index,
                    source_stamp=_path_source_stamp(segment.path),
                )
                turn_id = str(item.get("id") or "").strip()
                if turn_id:
                    self._remember_location_locked(turn_id, location)
                yield _LocatedTurn(location=location, item=item)

    def _find_turn_location_locked(
        self,
        turn_id: str,
    ) -> _TurnLocation | None:
        cached = self._turn_locations.get(turn_id)
        if (
            cached is not None
            and _path_source_stamp(cached.segment.path)
            == cached.source_stamp
        ):
            self._turn_locations.move_to_end(turn_id)
            return cached
        self._turn_locations.pop(turn_id, None)
        token = _turn_token(turn_id)
        candidates = [
            segment
            for segment in self._segments_locked()
            if segment.token == token
        ]
        for segment in candidates:
            parsed = self._read_segment_locked(segment)
            for index, item in enumerate(parsed.items):
                if str(item.get("id") or "") != turn_id:
                    continue
                location = _TurnLocation(
                    segment=segment,
                    index=index,
                    source_stamp=_path_source_stamp(segment.path),
                )
                self._remember_location_locked(turn_id, location)
                return location
        return None

    def _remember_location_locked(
        self,
        turn_id: str,
        location: _TurnLocation,
    ) -> None:
        self._turn_locations[turn_id] = location
        self._turn_locations.move_to_end(turn_id)
        while len(self._turn_locations) > _LOCATION_CACHE_LIMIT:
            self._turn_locations.popitem(last=False)

    def _segments_locked(
        self,
        *,
        day: str | None = None,
    ) -> list[_HistorySegment]:
        directory_stamp = self._current_directory_stamp_locked()
        if (
            self._segments_cache is None
            or directory_stamp != self._segments_directory_stamp
        ):
            segments: list[_HistorySegment] = []
            for path in self.root.glob("*.jsonl"):
                segment = _segment_from_path(path)
                if segment is not None:
                    segments.append(segment)
            self._segments_cache = tuple(sorted(segments, key=_segment_sort_key))
            self._segments_directory_stamp = directory_stamp
        segments = self._segments_cache
        if day is None:
            return list(segments)
        return [segment for segment in segments if segment.day == day]

    def _remember_segment_locked(self, segment: _HistorySegment) -> None:
        if self._segments_cache is None:
            return
        by_path = {item.path: item for item in self._segments_cache}
        by_path[segment.path] = segment
        self._segments_cache = tuple(
            sorted(by_path.values(), key=_segment_sort_key)
        )
        self._segments_directory_stamp = self._current_directory_stamp_locked()

    def _read_segment_locked(
        self,
        segment: _HistorySegment,
        *,
        force: bool = False,
    ) -> _HistoryFileRead:
        key = str(segment.path)
        stamp = _path_source_stamp(segment.path)
        if not force:
            cached = self._file_cache.get(key)
            if cached is not None and cached[0] == stamp:
                self._file_cache.move_to_end(key)
                return cached[1]
        parsed = _read_history_file(segment.path)
        self._cache_file_read_locked(segment.path, parsed, stamp=stamp)
        return parsed

    def _cache_file_read_locked(
        self,
        path: Path,
        parsed: _HistoryFileRead,
        *,
        stamp: tuple[int, int] | None = None,
    ) -> None:
        key = str(path)
        self._file_cache[key] = (
            _path_source_stamp(path) if stamp is None else stamp,
            parsed,
        )
        self._file_cache.move_to_end(key)
        while len(self._file_cache) > _FILE_CACHE_LIMIT:
            self._file_cache.popitem(last=False)

    def _ensure_search_index_locked(self) -> None:
        directory_stamp = self._current_directory_stamp_locked()
        if self._search_directory_stamp == directory_stamp:
            return
        self._clear_search_index_locked()
        for segment in self._segments_locked():
            self._index_search_segment_locked(
                segment,
                self._read_segment_locked(segment),
            )
        self._search_directory_stamp = directory_stamp

    def _clear_search_index_locked(self) -> None:
        self._search_documents.clear()
        self._search_terms.clear()
        self._search_segment_keys.clear()
        self._search_directory_stamp = None

    def _index_search_segment_locked(
        self,
        segment: _HistorySegment,
        parsed: _HistoryFileRead,
    ) -> None:
        segment_key = str(segment.path)
        for document_key in self._search_segment_keys.pop(segment_key, set()):
            previous = self._search_documents.pop(document_key, None)
            if previous is None:
                continue
            for term in previous.terms:
                owners = self._search_terms.get(term)
                if owners is None:
                    continue
                owners.discard(document_key)
                if not owners:
                    self._search_terms.pop(term, None)
        keys: set[str] = set()
        for index, item in enumerate(parsed.items):
            searchable = (
                str(item.get("user_message") or "")
                + "\n"
                + str(item.get("assistant_message") or "")
            ).casefold()
            indexed_terms = frozenset(
                extract_search_terms(searchable, min_ascii_length=1)
            )
            document_key = f"{segment.path.name}#{index}"
            document = _SearchDocument(
                item=dict(item),
                searchable=searchable,
                terms=indexed_terms,
            )
            self._search_documents[document_key] = document
            keys.add(document_key)
            for term in indexed_terms:
                self._search_terms.setdefault(term, set()).add(document_key)
        self._search_segment_keys[segment_key] = keys

    def _next_sequence_locked(self, day: str) -> int:
        directory_stamp = self._current_directory_stamp_locked()
        if directory_stamp != self._sequence_directory_stamp:
            next_sequences: dict[str, int] = {}
            for segment in self._segments_locked():
                next_sequences[segment.day] = max(
                    next_sequences.get(segment.day, 1),
                    segment.sequence + 1,
                )
            self._next_sequences = next_sequences
            self._sequence_directory_stamp = directory_stamp
        return self._next_sequences.get(day, 1)

    def _current_directory_stamp_locked(self) -> int | None:
        try:
            return self.root.stat().st_mtime_ns
        except OSError:
            return None

def _segment_filename(
    day: str,
    sequence: int,
    token: str,
) -> str:
    return f"{day}.{sequence:06d}.{token}.jsonl"


def _segment_from_path(path: Path) -> _HistorySegment | None:
    match = _SEGMENT_NAME.fullmatch(path.name)
    if match is None:
        return None
    return _HistorySegment(
        day=match.group("day"),
        sequence=int(match.group("sequence")),
        token=match.group("token"),
        path=path,
    )


def _segment_sort_key(segment: _HistorySegment) -> tuple[str, int, str]:
    return segment.day, segment.sequence, segment.token


def _turn_token(turn_id: str) -> str:
    return hashlib.sha256(turn_id.encode("utf-8")).hexdigest()[:16]


def _encode_page_cursor(location: _TurnLocation) -> str:
    return f"{location.segment.path.name}#{location.index}"


def _decode_page_cursor(
    value: str | None,
    *,
    expected_day: str,
) -> tuple[str, int] | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    name, separator, raw_index = raw.rpartition("#")
    if not separator:
        return None
    segment = _segment_from_path(Path(name))
    if segment is None or segment.day != expected_day:
        return None
    try:
        index = int(raw_index)
    except ValueError:
        return None
    if index < 0:
        return None
    return name, index


def _normalized_search_day(value: str, *, field_name: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise ValueError(f"invalid_history_{field_name}") from exc


def _matches_history_filters(
    item: dict[str, Any],
    *,
    date_from: str,
    date_to: str,
    kind: str,
    workspace_root: str,
) -> bool:
    raw_time = str(item.get("time") or "")
    try:
        local_day = datetime.fromisoformat(raw_time).astimezone().date().isoformat()
    except ValueError:
        return False
    if date_from and local_day < date_from:
        return False
    if date_to and local_day > date_to:
        return False
    raw_workspace = str(workspace_root or "").strip()
    if raw_workspace:
        expected_workspace = os.path.normcase(os.path.normpath(raw_workspace))
        actual_workspace = os.path.normcase(
            os.path.normpath(str(item.get("workspace_root") or ""))
        )
        if actual_workspace != expected_workspace:
            return False
    has_task = bool(
        isinstance(item.get("task_result"), dict)
        or str(item.get("role_turn_route") or "") in {"task", "task_control"}
    )
    has_memory = isinstance(item.get("role_memory_intent"), dict)
    if kind == "task" and not has_task:
        return False
    if kind == "memory" and not has_memory:
        return False
    if kind == "conversation" and (has_task or has_memory):
        return False
    return True


def _history_day(created_at: datetime) -> str:
    timestamp = created_at
    if timestamp.tzinfo is not None:
        timestamp = timestamp.astimezone()
    return timestamp.date().isoformat()


def _is_before(value: object, cutoff: str) -> bool:
    if not isinstance(value, str) or not value or not cutoff:
        return False
    try:
        return datetime.fromisoformat(value) < datetime.fromisoformat(cutoff)
    except ValueError:
        return False


def _local_history_day(value: object) -> str:
    if not isinstance(value, str) or not value:
        return ""
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return ""
    if timestamp.tzinfo is not None:
        timestamp = timestamp.astimezone()
    return timestamp.date().isoformat()


def _read_history_file(path: Path) -> _HistoryFileRead:
    try:
        content = read_bounded_bytes(
            path,
            max_bytes=MAX_HISTORY_FILE_BYTES,
        )
    except StorageBoundaryError as exc:
        return _HistoryFileRead(
            (),
            (_history_boundary_corruption(exc.issue),),
        )
    except OSError:
        return _HistoryFileRead((), ())
    return _read_history_bytes(content, path=path)


def _path_source_stamp(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def _history_boundary_corruption(
    issue: StorageBoundaryIssue,
) -> HistoryCorruption:
    return HistoryCorruption(
        path=str(issue.path),
        reason_code=issue.reason_code,
        line=0,
        observed_bytes=issue.observed_bytes,
        limit_bytes=issue.limit_bytes,
    )


def _read_history_bytes(
    content: bytes,
    *,
    path: Path,
) -> _HistoryFileRead:
    items: list[dict[str, Any]] = []
    corruption: list[HistoryCorruption] = []
    raw_lines = content.splitlines(keepends=True)
    for line_number, raw_line in enumerate(raw_lines, start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            line = stripped.decode("utf-8")
        except UnicodeDecodeError:
            corruption.append(
                HistoryCorruption(
                    path=str(path),
                    reason_code="invalid_utf8",
                    line=line_number,
                )
            )
            continue
        try:
            item = strict_json_loads(line)
        except JsonDocumentError:
            is_truncated_tail = (
                line_number == len(raw_lines)
                and not content.endswith((b"\n", b"\r"))
            )
            corruption.append(
                HistoryCorruption(
                    path=str(path),
                    reason_code=(
                        "truncated_json"
                        if is_truncated_tail
                        else "invalid_json"
                    ),
                    line=line_number,
                )
            )
            continue
        if isinstance(item, dict):
            items.append(item)
        else:
            corruption.append(
                HistoryCorruption(
                    path=str(path),
                    reason_code="non_object_json",
                    line=line_number,
                )
            )
    return _HistoryFileRead(tuple(items), tuple(corruption))


def _decode_history_line(raw_line: bytes) -> dict[str, Any] | None:
    try:
        value = strict_json_loads(raw_line.strip().decode("utf-8"))
    except (UnicodeDecodeError, JsonDocumentError):
        return None
    return value if isinstance(value, dict) else None


def _history_line_corruption(
    raw_line: bytes,
    *,
    path: Path,
    line_number: int,
) -> HistoryCorruption | None:
    stripped = raw_line.strip()
    if not stripped:
        return None
    try:
        line = stripped.decode("utf-8")
    except UnicodeDecodeError:
        return HistoryCorruption(
            path=str(path),
            reason_code="invalid_utf8",
            line=line_number,
        )
    try:
        value = strict_json_loads(line)
    except JsonDocumentError:
        return HistoryCorruption(
            path=str(path),
            reason_code=(
                "truncated_json"
                if not raw_line.endswith((b"\n", b"\r"))
                else "invalid_json"
            ),
            line=line_number,
        )
    if not isinstance(value, dict):
        return HistoryCorruption(
            path=str(path),
            reason_code="non_object_json",
            line=line_number,
        )
    return None


def _turn_status(item: dict[str, Any]) -> str:
    return str(item.get("status") or "completed").strip().lower()
