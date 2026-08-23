from __future__ import annotations

import heapq
import json
import logging
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from lumina_lite.atomic_io import (
    atomic_write_json,
    atomic_write_text,
    durable_append_text,
)
from lumina_lite.companion.agent_models import MAX_AGENT_TASK_ID_CHARS
from lumina_lite.companion.agent_task_contract import (
    TASK_RECORD_SCHEMA_VERSION,
    normalize_task_plan,
    normalize_task_sources,
    normalize_verification_receipt,
    task_phase_code,
)
from lumina_lite.companion.task_brief import (
    MAX_TASK_GOAL_CHARS,
    TaskBriefValidationError,
    validate_task_brief_payload,
)
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads
from lumina_lite.memory.storage_boundaries import (
    MIB,
    StorageBoundaryError,
    ensure_payload_within_boundary,
    read_bounded_bytes,
)

MAX_AGENT_TASK_RECORD_BYTES = 2 * MIB
MAX_AGENT_TASK_INDEX_BYTES = 64 * 1024
MAX_AGENT_TASK_AUDIT_BYTES = 16 * MIB
MAX_TERMINAL_TASK_CACHE_RECORDS = 128
TASK_METADATA_INDEX_VERSION = 2
MAX_TASK_PHASE_CODE_CHARS = 64
MAX_TASK_DETAIL_CHARS = 32_000
MAX_TASK_RESULT_CHARS = 64_000
MAX_TASK_PATH_CHARS = 4_096
MAX_TASK_ARTIFACTS = 512
MAX_PERMISSION_OPTIONS = 32
MAX_PERMISSION_OPTION_CHARS = 512

_TASK_RECORD_FIELDS = frozenset(
    {
        "schema_version",
        "task_id",
        "retry_of",
        "origin_turn_id",
        "goal",
        "task_brief",
        "workspace_root",
        "cli_id",
        "permission_mode",
        "status",
        "phase_code",
        "detail",
        "timestamps",
        "result_summary",
        "error",
        "presentation_error",
        "artifacts",
        "plan",
        "sources",
        "verification",
        "execution_ok",
        "cancel_requested",
        "permission_question_id",
        "permission_options",
        "presentation_committed",
    }
)
_TIMESTAMP_FIELDS = frozenset(
    {"created_at", "started_at", "updated_at", "finished_at"}
)
_ARTIFACT_FIELDS = frozenset(
    {
        "path",
        "relative_path",
        "change",
        "before_sha256",
        "after_sha256",
        "before_size",
        "after_size",
    }
)
_METADATA_INDEX_FIELDS = frozenset(
    {"version", "task_id", "record_stamp", "summary"}
)
_RECORD_STAMP_FIELDS = frozenset({"mtime_ns", "ctime_ns", "size"})
_TASK_SUMMARY_FIELDS = frozenset(
    {
        "schema_version",
        "task_id",
        "retry_of",
        "goal",
        "workspace_root",
        "cli_id",
        "permission_mode",
        "status",
        "phase_code",
        "detail",
        "timestamps",
        "result_summary",
        "error",
        "presentation_error",
        "execution_ok",
        "cancel_requested",
        "permission_question_id",
        "permission_options",
        "presentation_committed",
    }
)

INTERRUPTED_ON_STARTUP = frozenset(
    {
        "reserved",
        "queued",
        "running",
        "waiting_permission",
        "cancelling",
        "finalizing",
    }
)
TASK_STATUSES = frozenset(
    {
        *INTERRUPTED_ON_STARTUP,
        "completed",
        "failed",
        "cancelled",
        "interrupted",
    }
)

logger = logging.getLogger("lumina_lite.runtime.agent_task_store")


class AgentTaskRecordError(ValueError):
    """Raised when a task record cannot be trusted without changing its meaning."""

    def __init__(
        self,
        message: str,
        *,
        related_task_ids: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.related_task_ids = related_task_ids


@dataclass(frozen=True, slots=True)
class _RecordStamp:
    mtime_ns: int
    ctime_ns: int
    size: int

    def to_dict(self) -> dict[str, int]:
        return {
            "mtime_ns": self.mtime_ns,
            "ctime_ns": self.ctime_ns,
            "size": self.size,
        }


@dataclass(frozen=True, slots=True)
class _TaskRecordMetadata:
    task_id: str
    path: Path
    stamp: _RecordStamp
    summary: dict[str, object]


class AgentTaskStore:
    """Bounded task records with metadata-only terminal history at rest."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.records_dir = self.root / "records"
        self.index_dir = self.root / "index"
        self.audit_path = self.root / "task-events.jsonl"
        self._lock = threading.RLock()
        self._corrupt_records: dict[str, str] = {}
        self._corrupt_task_ids: set[str] = set()
        self._audit_warnings: list[str] = []
        self._index_warnings: list[str] = []
        self._metadata: dict[str, _TaskRecordMetadata] = {}
        self._active_records: dict[str, dict[str, object]] = {}
        self._terminal_cache: OrderedDict[
            str,
            tuple[_RecordStamp, dict[str, object]],
        ] = OrderedDict()
        self.records_dir.mkdir(parents=True, exist_ok=True)
        self.index_dir.mkdir(parents=True, exist_ok=True)
        self._load_metadata()
        self._interrupt_abandoned_tasks()

    def save(self, record: dict[str, object]) -> dict[str, object]:
        normalized = _normalize_record(record)
        task_id = str(normalized["task_id"])
        with self._lock:
            path = self._record_path(task_id)
            corruption = self._corrupt_records.get(path.name)
            if corruption or task_id in self._corrupt_task_ids:
                raise AgentTaskRecordError(
                    "corrupt_task_record_must_be_repaired:"
                    f"{task_id}:{corruption or 'related_record_is_corrupt'}"
                )
            previous_metadata = self._metadata.get(task_id)
            previous_summary = (
                previous_metadata.summary
                if previous_metadata is not None
                else None
            )
            payload = (
                json.dumps(normalized, ensure_ascii=False, indent=2).rstrip()
                + "\n"
            )
            encoded = payload.encode("utf-8")
            try:
                ensure_payload_within_boundary(
                    path,
                    encoded,
                    max_bytes=MAX_AGENT_TASK_RECORD_BYTES,
                )
            except StorageBoundaryError as exc:
                raise AgentTaskRecordError(
                    "task_record_exceeds_storage_boundary"
                ) from exc
            atomic_write_text(path, payload)
            stamp = _record_stamp(path)
            metadata = _TaskRecordMetadata(
                task_id=task_id,
                path=path,
                stamp=stamp,
                summary=_record_summary(normalized),
            )
            try:
                self._write_metadata_index(metadata)
            except OSError as exc:
                warning = (
                    "task_index_write_failed:"
                    f"{type(exc).__name__}:{str(exc).strip()}"
                )
                self._index_warnings.append(warning)
                del self._index_warnings[:-20]
                logger.warning(
                    "Agent task truth was saved, but its metadata index "
                    "could not be refreshed | task_id=%s exception_type=%s",
                    task_id,
                    type(exc).__name__,
                )
            self._metadata[task_id] = metadata
            status = str(normalized["status"])
            if status in INTERRUPTED_ON_STARTUP:
                self._active_records[task_id] = normalized
                self._terminal_cache.pop(task_id, None)
            else:
                self._active_records.pop(task_id, None)
                self._cache_terminal(task_id, stamp, normalized)
            event: dict[str, object] = {
                "time": datetime.now(timezone.utc).isoformat(),
                "task_id": task_id,
                "from_status": str(
                    (previous_summary or {}).get("status") or ""
                ),
                "to_status": str(normalized.get("status") or ""),
                "phase_code": str(normalized.get("phase_code") or ""),
            }
            lifecycle_changed = (
                previous_summary is None
                or previous_summary.get("status") != normalized.get("status")
                or previous_summary.get("phase_code")
                != normalized.get("phase_code")
            )
            if not lifecycle_changed:
                return normalized
            try:
                self._append_event(event)
            except OSError as exc:
                warning = (
                    "task_audit_append_failed:"
                    f"{type(exc).__name__}:{str(exc).strip()}"
                )
                self._audit_warnings.append(warning)
                del self._audit_warnings[:-20]
                logger.error(
                    "Agent task truth was saved, but lifecycle audit append failed "
                    "| task_id=%s exception_type=%s",
                    task_id,
                    type(exc).__name__,
                    exc_info=(type(exc), exc, exc.__traceback__),
                )
        return normalized

    def storage_diagnostics(self) -> dict[str, object]:
        with self._lock:
            return {
                "corrupt_records": [
                    {"file": name, "reason": reason}
                    for name, reason in sorted(self._corrupt_records.items())
                ],
                "audit_warnings": list(self._audit_warnings),
                "index_warnings": list(self._index_warnings),
            }

    def get(
        self,
        task_id: str,
        *,
        workspace_root: str | Path | None = None,
    ) -> dict[str, object] | None:
        target = task_id.strip()
        if not target:
            return None
        with self._lock:
            metadata = self._metadata.get(target)
            if metadata is None:
                return None
            if workspace_root is not None and not same_workspace(
                str(metadata.summary.get("workspace_root") or ""),
                workspace_root,
            ):
                return None
            current_stamp = _try_record_stamp(metadata.path)
            if current_stamp != metadata.stamp:
                value = self._reload_record(metadata.path)
                if value is None:
                    return None
                metadata = self._metadata[target]
            else:
                value = self._active_records.get(target)
                if value is None:
                    cached = self._terminal_cache.get(target)
                    if cached is not None and cached[0] == metadata.stamp:
                        self._terminal_cache.move_to_end(target)
                        value = cached[1]
                    else:
                        value = self._read_path(metadata.path)
                        self._cache_terminal(
                            target,
                            metadata.stamp,
                            value,
                        )
            return dict(value)

    def records_page(
        self,
        *,
        page: int = 1,
        page_size: int = 50,
        workspace_root: str | Path | None = None,
        statuses: set[str] | None = None,
    ) -> dict[str, object]:
        normalized_page = max(1, int(page))
        normalized_page_size = min(200, max(1, int(page_size)))
        stop = normalized_page * normalized_page_size
        with self._lock:
            selected: list[
                tuple[tuple[str, str], dict[str, object]]
            ] = []
            total = 0
            for metadata in self._metadata.values():
                summary = metadata.summary
                if workspace_root is not None and not same_workspace(
                    str(summary.get("workspace_root") or ""),
                    workspace_root,
                ):
                    continue
                if statuses is not None and str(
                    summary.get("status") or ""
                ) not in statuses:
                    continue
                total += 1
                entry = (
                    (
                        _record_created_at(summary),
                        str(summary.get("task_id") or ""),
                    ),
                    summary,
                )
                if len(selected) < stop:
                    heapq.heappush(selected, entry)
                elif entry[0] > selected[0][0]:
                    heapq.heapreplace(selected, entry)
            selected.sort(key=lambda item: item[0], reverse=True)
            start = (normalized_page - 1) * normalized_page_size
            items = [
                dict(summary)
                for _key, summary in selected[
                    start : start + normalized_page_size
                ]
            ]
        return {
            "items": items,
            "page": normalized_page,
            "page_size": normalized_page_size,
            "total": total,
            "has_previous": normalized_page > 1,
            "has_next": normalized_page * normalized_page_size < total,
        }

    def latest_resume_record(
        self,
        *,
        workspace_root: str | Path,
    ) -> dict[str, object] | None:
        with self._lock:
            eligible = (
                metadata.summary
                for metadata in self._metadata.values()
                if str(metadata.summary.get("status") or "")
                in {"interrupted", "running", "waiting_permission"}
                and same_workspace(
                    str(metadata.summary.get("workspace_root") or ""),
                    workspace_root,
                )
            )
            latest = max(eligible, key=_record_created_at, default=None)
            return dict(latest) if latest is not None else None

    def _interrupt_abandoned_tasks(self) -> None:
        for record in tuple(self._active_records.values()):
            record = dict(record)
            previous_status = str(record.get("status") or "")
            raw_timestamps = record.get("timestamps")
            timestamps = (
                dict(raw_timestamps) if isinstance(raw_timestamps, dict) else {}
            )
            now = datetime.now(timezone.utc).isoformat()
            timestamps["updated_at"] = now
            timestamps["finished_at"] = now
            if previous_status == "finalizing":
                execution_ok = record.get("execution_ok")
                recovered_status = (
                    "completed" if execution_ok is True else "failed"
                )
                record.update(
                    {
                        "status": recovered_status,
                        "phase_code": recovered_status,
                        "presentation_error": (
                            "应用在任务收尾阶段退出；实际任务不会自动重试，"
                            "请查看会话历史和授权文件夹确认结果。"
                        ),
                        "cancel_requested": False,
                        "permission_question_id": "",
                        "permission_options": [],
                        "timestamps": timestamps,
                    }
                )
                self.save(record)
                continue
            record.update(
                {
                    "status": "interrupted",
                    "phase_code": "interrupted",
                    "error": "任务在应用退出时尚未结束；为避免重复副作用，不会自动重试。",
                    "permission_question_id": "",
                    "permission_options": [],
                    "timestamps": timestamps,
                }
            )
            self.save(record)

    def _record_path(self, task_id: str) -> Path:
        _validate_task_id(task_id)
        return self.records_dir / f"{task_id}.json"

    def _read_path(self, path: Path) -> dict[str, object]:
        try:
            content = read_bounded_bytes(
                path,
                max_bytes=MAX_AGENT_TASK_RECORD_BYTES,
            )
            value = strict_json_loads(content.decode("utf-8"))
        except OSError as exc:
            raise AgentTaskRecordError(
                f"record_read_failed:{type(exc).__name__}"
            ) from exc
        except StorageBoundaryError as exc:
            raise AgentTaskRecordError(
                "record_exceeds_storage_boundary"
            ) from exc
        except (UnicodeDecodeError, JsonDocumentError) as exc:
            raise AgentTaskRecordError("record_is_not_valid_utf8_json") from exc
        if not isinstance(value, dict):
            raise AgentTaskRecordError("record_root_must_be_object")
        migrated_value, migrated = _migrate_record_payload(value)
        record = _normalize_record(migrated_value)
        if str(record["task_id"]) != path.stem:
            raise AgentTaskRecordError(
                "record_task_id_does_not_match_filename",
                related_task_ids=(str(record["task_id"]),),
            )
        if migrated:
            try:
                atomic_write_json(path, record)
            except OSError as exc:
                raise AgentTaskRecordError(
                    "task_record_migration_write_failed:"
                    f"{type(exc).__name__}"
                ) from exc
        return record

    def _load_metadata(self) -> None:
        for path in self.records_dir.glob("task_*.json"):
            metadata = self._read_current_metadata_index(path)
            if (
                metadata is not None
                and str(metadata.summary.get("status") or "")
                not in INTERRUPTED_ON_STARTUP
            ):
                self._metadata[metadata.task_id] = metadata
                continue
            try:
                record = self._read_path(path)
            except AgentTaskRecordError as exc:
                self._remember_corruption(path, exc)
                continue
            task_id = str(record["task_id"])
            stamp = _record_stamp(path)
            metadata = _TaskRecordMetadata(
                task_id=task_id,
                path=path,
                stamp=stamp,
                summary=_record_summary(record),
            )
            self._metadata[task_id] = metadata
            if str(record["status"]) in INTERRUPTED_ON_STARTUP:
                self._active_records[task_id] = record
            else:
                self._cache_terminal(task_id, stamp, record)
            try:
                self._write_metadata_index(metadata)
            except OSError as exc:
                logger.warning(
                    "Agent task metadata index could not be refreshed "
                    "| task_id=%s exception_type=%s",
                    task_id,
                    type(exc).__name__,
                )

    def _reload_record(self, path: Path) -> dict[str, object] | None:
        try:
            record = self._read_path(path)
        except AgentTaskRecordError as exc:
            self._remember_corruption(path, exc)
            self._metadata.pop(path.stem, None)
            self._active_records.pop(path.stem, None)
            self._terminal_cache.pop(path.stem, None)
            return None
        task_id = str(record["task_id"])
        stamp = _record_stamp(path)
        metadata = _TaskRecordMetadata(
            task_id=task_id,
            path=path,
            stamp=stamp,
            summary=_record_summary(record),
        )
        self._metadata[task_id] = metadata
        if str(record["status"]) in INTERRUPTED_ON_STARTUP:
            self._active_records[task_id] = record
            self._terminal_cache.pop(task_id, None)
        else:
            self._active_records.pop(task_id, None)
            self._cache_terminal(task_id, stamp, record)
        try:
            self._write_metadata_index(metadata)
        except OSError as exc:
            self._index_warnings.append(
                "task_index_write_failed:"
                f"{type(exc).__name__}:{str(exc).strip()}"
            )
            del self._index_warnings[:-20]
        return record

    def _read_current_metadata_index(
        self,
        record_path: Path,
    ) -> _TaskRecordMetadata | None:
        index_path = self.index_dir / record_path.name
        try:
            content = read_bounded_bytes(
                index_path,
                max_bytes=MAX_AGENT_TASK_INDEX_BYTES,
            )
            value = strict_json_loads(content.decode("utf-8"))
            if not isinstance(value, dict):
                return None
            if set(value) != _METADATA_INDEX_FIELDS:
                return None
            if value.get("version") != TASK_METADATA_INDEX_VERSION:
                return None
            task_id = value.get("task_id")
            if not isinstance(task_id, str) or task_id != record_path.stem:
                return None
            raw_stamp = value.get("record_stamp")
            if not isinstance(raw_stamp, dict) or set(raw_stamp) != _RECORD_STAMP_FIELDS:
                return None
            if any(type(raw_stamp[name]) is not int for name in _RECORD_STAMP_FIELDS):
                return None
            stamp = _RecordStamp(
                mtime_ns=int(raw_stamp["mtime_ns"]),
                ctime_ns=int(raw_stamp["ctime_ns"]),
                size=int(raw_stamp["size"]),
            )
            if stamp != _try_record_stamp(record_path):
                return None
            raw_summary = value.get("summary")
            if not isinstance(raw_summary, dict):
                return None
            summary = _normalize_summary(raw_summary)
            if str(summary["task_id"]) != task_id:
                return None
            return _TaskRecordMetadata(
                task_id=task_id,
                path=record_path,
                stamp=stamp,
                summary=summary,
            )
        except (
            OSError,
            StorageBoundaryError,
            UnicodeDecodeError,
            JsonDocumentError,
            AgentTaskRecordError,
        ):
            return None

    def _write_metadata_index(
        self,
        metadata: _TaskRecordMetadata,
    ) -> None:
        payload = {
            "version": TASK_METADATA_INDEX_VERSION,
            "task_id": metadata.task_id,
            "record_stamp": metadata.stamp.to_dict(),
            "summary": metadata.summary,
        }
        encoded = (
            json.dumps(payload, ensure_ascii=False, indent=2).rstrip() + "\n"
        ).encode("utf-8")
        try:
            ensure_payload_within_boundary(
                self.index_dir / f"{metadata.task_id}.json",
                encoded,
                max_bytes=MAX_AGENT_TASK_INDEX_BYTES,
            )
        except StorageBoundaryError as exc:
            raise AgentTaskRecordError(
                "task_metadata_index_exceeds_storage_boundary"
            ) from exc
        atomic_write_json(
            self.index_dir / f"{metadata.task_id}.json",
            payload,
        )

    def _remember_corruption(
        self,
        path: Path,
        exc: AgentTaskRecordError,
    ) -> None:
        self._corrupt_records[path.name] = str(exc)
        self._corrupt_task_ids.add(path.stem)
        self._corrupt_task_ids.update(exc.related_task_ids)
        logger.error(
            "Corrupt Agent task record was preserved and excluded "
            "| file=%s reason=%s",
            path.name,
            exc,
        )

    def _cache_terminal(
        self,
        task_id: str,
        stamp: _RecordStamp,
        record: dict[str, object],
    ) -> None:
        self._terminal_cache[task_id] = (stamp, record)
        self._terminal_cache.move_to_end(task_id)
        while len(self._terminal_cache) > MAX_TERMINAL_TASK_CACHE_RECORDS:
            self._terminal_cache.popitem(last=False)

    def _append_event(self, event: dict[str, object]) -> None:
        line = json.dumps(event, ensure_ascii=False) + "\n"
        encoded = line.encode("utf-8")
        if len(encoded) > MAX_AGENT_TASK_AUDIT_BYTES:
            raise OSError("task_audit_event_exceeds_storage_boundary")
        try:
            current_size = self.audit_path.stat().st_size
        except FileNotFoundError:
            current_size = 0
        if (
            current_size > MAX_AGENT_TASK_AUDIT_BYTES
            or current_size + len(encoded) > MAX_AGENT_TASK_AUDIT_BYTES
        ):
            self._rotate_audit()
        durable_append_text(
            self.audit_path,
            line,
        )

    def _rotate_audit(self) -> Path | None:
        if not self.audit_path.is_file():
            return None
        archive_dir = self.root / "archive"
        archive_dir.mkdir(parents=True, exist_ok=True)
        archive = archive_dir / (
            self.audit_path.stem
            + "."
            + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            + "."
            + uuid4().hex[:8]
            + self.audit_path.suffix
        )
        os.replace(self.audit_path, archive)
        return archive


def _migrate_record_payload(
    value: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    version = value.get("schema_version")
    if version == TASK_RECORD_SCHEMA_VERSION:
        return value, False
    if version not in {None, 1}:
        raise AgentTaskRecordError(
            f"unsupported_task_record_schema:{version}"
        )
    migrated = dict(value)
    migrated.pop("stage", None)
    migrated["schema_version"] = TASK_RECORD_SCHEMA_VERSION
    migrated["phase_code"] = task_phase_code(migrated.get("status"))
    return migrated, True


def _normalize_record(value: dict[str, Any]) -> dict[str, object]:
    unknown = sorted(str(key) for key in value if key not in _TASK_RECORD_FIELDS)
    if unknown:
        raise AgentTaskRecordError(
            "task_record_has_unknown_fields:" + ",".join(unknown)
        )
    task_id = _text_field(
        value,
        "task_id",
        required=True,
        limit=MAX_AGENT_TASK_ID_CHARS,
    ).strip()
    if not task_id:
        raise AgentTaskRecordError("task_id_required")
    _validate_task_id(task_id)
    timestamps = _object_field(value, "timestamps")
    timestamp_unknown = sorted(
        str(key) for key in timestamps if key not in _TIMESTAMP_FIELDS
    )
    if timestamp_unknown:
        raise AgentTaskRecordError(
            "timestamps_has_unknown_fields:" + ",".join(timestamp_unknown)
        )
    status = _text_field(value, "status", default="queued")
    if status not in TASK_STATUSES:
        raise AgentTaskRecordError(f"invalid_task_status:{status}")
    normalized_timestamps, parsed_timestamps = _normalize_timestamps(
        timestamps
    )
    _validate_task_timeline(
        status,
        normalized_timestamps,
        parsed_timestamps,
    )
    try:
        task_brief = validate_task_brief_payload(
            value.get("task_brief", {}),
        )
    except TaskBriefValidationError as exc:
        raise AgentTaskRecordError(str(exc)) from exc
    artifacts = _artifact_list_field(value, "artifacts")
    permission_options = _string_list_field(
        value,
        "permission_options",
        max_items=MAX_PERMISSION_OPTIONS,
        item_limit=MAX_PERMISSION_OPTION_CHARS,
    )
    retry_of = _text_field(
        value,
        "retry_of",
        limit=MAX_AGENT_TASK_ID_CHARS,
    )
    if retry_of:
        _validate_task_id(retry_of)
    schema_version = value.get("schema_version")
    if schema_version != TASK_RECORD_SCHEMA_VERSION:
        raise AgentTaskRecordError(
            f"invalid_task_record_schema:{schema_version}"
        )
    phase_code = _text_field(
        value,
        "phase_code",
        required=True,
        limit=MAX_TASK_PHASE_CODE_CHARS,
    )
    if phase_code != task_phase_code(status):
        raise AgentTaskRecordError(
            f"invalid_task_phase_code:{status}:{phase_code}"
        )
    return {
        "schema_version": TASK_RECORD_SCHEMA_VERSION,
        "task_id": task_id,
        "retry_of": retry_of,
        "origin_turn_id": _text_field(value, "origin_turn_id", limit=256),
        "goal": _text_field(value, "goal", limit=MAX_TASK_GOAL_CHARS),
        "task_brief": task_brief,
        "workspace_root": canonical_workspace_root(
            _text_field(
                value,
                "workspace_root",
                limit=MAX_TASK_PATH_CHARS,
            )
        ),
        "cli_id": _text_field(value, "cli_id", limit=256),
        "permission_mode": _text_field(
            value,
            "permission_mode",
            limit=128,
        ),
        "status": status,
        "phase_code": phase_code,
        "detail": _text_field(
            value,
            "detail",
            limit=MAX_TASK_DETAIL_CHARS,
        ),
        "timestamps": normalized_timestamps,
        "result_summary": _text_field(
            value,
            "result_summary",
            limit=MAX_TASK_RESULT_CHARS,
        ),
        "error": _text_field(
            value,
            "error",
            limit=MAX_TASK_RESULT_CHARS,
        ),
        "presentation_error": _text_field(
            value,
            "presentation_error",
            limit=MAX_TASK_DETAIL_CHARS,
        ),
        "artifacts": artifacts,
        "plan": normalize_task_plan(value.get("plan")),
        "sources": normalize_task_sources(value.get("sources")),
        "verification": normalize_verification_receipt(
            value.get("verification")
        ),
        "execution_ok": _nullable_bool_field(value, "execution_ok"),
        "cancel_requested": _bool_field(value, "cancel_requested"),
        "permission_question_id": _text_field(
            value,
            "permission_question_id",
            limit=256,
        ),
        "permission_options": permission_options,
        "presentation_committed": _bool_field(
            value,
            "presentation_committed",
        ),
    }


def _record_summary(record: dict[str, object]) -> dict[str, object]:
    return {
        name: record[name]
        for name in (
            "schema_version",
            "task_id",
            "retry_of",
            "goal",
            "workspace_root",
            "cli_id",
            "permission_mode",
            "status",
            "phase_code",
            "detail",
            "timestamps",
            "result_summary",
            "error",
            "presentation_error",
            "execution_ok",
            "cancel_requested",
            "permission_question_id",
            "permission_options",
            "presentation_committed",
        )
    }


def _normalize_summary(value: dict[str, Any]) -> dict[str, object]:
    if set(value) != _TASK_SUMMARY_FIELDS:
        raise AgentTaskRecordError("task_metadata_summary_schema_is_invalid")
    return _record_summary(_normalize_record(value))


def _record_stamp(path: Path) -> _RecordStamp:
    stamp = _try_record_stamp(path)
    if stamp is None:
        raise OSError(f"task_record_disappeared:{path.name}")
    return stamp


def _try_record_stamp(path: Path) -> _RecordStamp | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return _RecordStamp(
        mtime_ns=stat.st_mtime_ns,
        ctime_ns=stat.st_ctime_ns,
        size=stat.st_size,
    )


def _record_created_at(record: dict[str, object]) -> str:
    timestamps = record.get("timestamps")
    return (
        str(timestamps.get("created_at") or "")
        if isinstance(timestamps, dict)
        else ""
    )


def _normalize_timestamps(
    timestamps: dict[str, object],
) -> tuple[dict[str, str], dict[str, datetime | None]]:
    normalized: dict[str, str] = {}
    parsed: dict[str, datetime | None] = {}
    for name in (
        "created_at",
        "started_at",
        "updated_at",
        "finished_at",
    ):
        value = _text_field(timestamps, name, limit=128)
        if not value:
            normalized[name] = ""
            parsed[name] = None
            continue
        try:
            timestamp = datetime.fromisoformat(value)
            offset = timestamp.utcoffset()
        except (OverflowError, ValueError) as exc:
            raise AgentTaskRecordError(f"invalid_timestamp:{name}") from exc
        if timestamp.tzinfo is None or offset is None:
            raise AgentTaskRecordError(f"timestamp_requires_timezone:{name}")
        utc_timestamp = timestamp.astimezone(timezone.utc)
        normalized[name] = utc_timestamp.isoformat()
        parsed[name] = utc_timestamp
    return normalized, parsed


def _validate_task_timeline(
    status: str,
    timestamps: dict[str, str],
    parsed: dict[str, datetime | None],
) -> None:
    created_at = parsed["created_at"]
    updated_at = parsed["updated_at"]
    started_at = parsed["started_at"]
    finished_at = parsed["finished_at"]
    if created_at is None:
        raise AgentTaskRecordError("created_at_required")
    if updated_at is None:
        raise AgentTaskRecordError("updated_at_required")
    if updated_at < created_at:
        raise AgentTaskRecordError("updated_at_precedes_created_at")
    if started_at is not None:
        if started_at < created_at:
            raise AgentTaskRecordError("started_at_precedes_created_at")
        if started_at > updated_at:
            raise AgentTaskRecordError("started_at_follows_updated_at")
    if finished_at is not None:
        if finished_at < updated_at:
            raise AgentTaskRecordError("finished_at_precedes_updated_at")
        if started_at is not None and finished_at < started_at:
            raise AgentTaskRecordError("finished_at_precedes_started_at")

    requires_started = {
        "running",
        "waiting_permission",
        "cancelling",
        "finalizing",
    }
    terminal = {"completed", "failed", "cancelled", "interrupted"}
    if status in requires_started and started_at is None:
        raise AgentTaskRecordError(f"started_at_required_for_status:{status}")
    if status in {"reserved", "queued"} and started_at is not None:
        raise AgentTaskRecordError(f"started_at_forbidden_for_status:{status}")
    if status in terminal and finished_at is None:
        raise AgentTaskRecordError(f"finished_at_required_for_status:{status}")
    if status not in terminal and finished_at is not None:
        raise AgentTaskRecordError(f"finished_at_forbidden_for_status:{status}")
def _text_field(
    value: dict[str, Any],
    name: str,
    *,
    default: str = "",
    required: bool = False,
    limit: int | None = None,
) -> str:
    if name not in value:
        if required:
            raise AgentTaskRecordError(f"{name}_required")
        return default
    raw = value[name]
    if not isinstance(raw, str):
        raise AgentTaskRecordError(f"{name}_must_be_string")
    if limit is not None and len(raw) > limit:
        raise AgentTaskRecordError(f"{name}_exceeds_{limit}_characters")
    return raw


def _bool_field(value: dict[str, Any], name: str) -> bool:
    if name not in value:
        return False
    raw = value[name]
    if type(raw) is not bool:
        raise AgentTaskRecordError(f"{name}_must_be_boolean")
    return raw


def _nullable_bool_field(
    value: dict[str, Any],
    name: str,
) -> bool | None:
    if name not in value or value[name] is None:
        return None
    raw = value[name]
    if type(raw) is not bool:
        raise AgentTaskRecordError(f"{name}_must_be_boolean_or_null")
    return raw


def _object_field(value: dict[str, Any], name: str) -> dict[str, object]:
    if name not in value:
        return {}
    raw = value[name]
    if not isinstance(raw, dict):
        raise AgentTaskRecordError(f"{name}_must_be_object")
    return dict(raw)


def _artifact_list_field(
    value: dict[str, Any],
    name: str,
) -> list[dict[str, object]]:
    if name not in value:
        return []
    raw = value[name]
    if not isinstance(raw, list) or any(not isinstance(item, dict) for item in raw):
        raise AgentTaskRecordError(f"{name}_must_be_object_list")
    if len(raw) > MAX_TASK_ARTIFACTS:
        raise AgentTaskRecordError(
            f"{name}_exceeds_{MAX_TASK_ARTIFACTS}_items"
        )
    normalized: list[dict[str, object]] = []
    for index, item in enumerate(raw):
        unknown = sorted(
            str(key) for key in item if key not in _ARTIFACT_FIELDS
        )
        if unknown:
            raise AgentTaskRecordError(
                f"{name}[{index}]_has_unknown_fields:" + ",".join(unknown)
            )
        artifact: dict[str, object] = {
            "path": _text_field(
                item,
                "path",
                required=True,
                limit=MAX_TASK_PATH_CHARS,
            ),
            "relative_path": _text_field(
                item,
                "relative_path",
                required=True,
                limit=MAX_TASK_PATH_CHARS,
            ),
            "change": _text_field(
                item,
                "change",
                required=True,
                limit=32,
            ),
        }
        if artifact["change"] not in {"created", "modified", "deleted"}:
            raise AgentTaskRecordError(
                f"{name}[{index}].change_is_invalid"
            )
        for hash_name in ("before_sha256", "after_sha256"):
            hash_value = _text_field(item, hash_name, limit=128)
            if hash_value:
                artifact[hash_name] = hash_value
        for size_name in ("before_size", "after_size"):
            if size_name not in item:
                continue
            size_value = item[size_name]
            if (
                size_value is not None
                and (
                    type(size_value) is not int
                    or int(size_value) < 0
                )
            ):
                raise AgentTaskRecordError(
                    f"{name}[{index}].{size_name}_must_be_non_negative_integer_or_null"
                )
            if size_value is not None:
                artifact[size_name] = int(size_value)
        normalized.append(artifact)
    return normalized


def _string_list_field(
    value: dict[str, Any],
    name: str,
    *,
    max_items: int,
    item_limit: int,
) -> list[str]:
    if name not in value:
        return []
    raw = value[name]
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise AgentTaskRecordError(f"{name}_must_be_string_list")
    if len(raw) > max_items:
        raise AgentTaskRecordError(f"{name}_exceeds_{max_items}_items")
    for index, item in enumerate(raw):
        if len(item) > item_limit:
            raise AgentTaskRecordError(
                f"{name}[{index}]_exceeds_{item_limit}_characters"
            )
    return list(raw)


def _validate_task_id(task_id: str) -> None:
    if len(task_id) > MAX_AGENT_TASK_ID_CHARS:
        raise AgentTaskRecordError(
            f"task_id_exceeds_{MAX_AGENT_TASK_ID_CHARS}_characters"
        )
    if not task_id.startswith("task_") or any(
        character
        not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
        for character in task_id
    ):
        raise AgentTaskRecordError("invalid_task_id")


def canonical_workspace_root(value: str | Path) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        resolved = Path(text).expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        resolved = Path(text).expanduser().absolute()
    return os.path.normcase(str(resolved))


def same_workspace(left: str | Path, right: str | Path) -> bool:
    left_root = canonical_workspace_root(left)
    right_root = canonical_workspace_root(right)
    return bool(left_root and right_root and left_root == right_root)
