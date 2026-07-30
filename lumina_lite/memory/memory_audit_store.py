from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from lumina_lite.atomic_io import durable_append_text
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads
from lumina_lite.memory.storage_boundaries import (
    MAX_MEMORY_AUDIT_FILE_BYTES,
    StorageBoundaryError,
    ensure_payload_within_boundary,
    read_bounded_bytes,
)
from lumina_lite.storage_transaction import (
    journal_append,
    journal_move,
    on_rollback,
)


class CorruptMemoryAuditError(RuntimeError):
    pass


class MemoryAuditStorageLimitError(RuntimeError):
    pass


@dataclass(frozen=True)
class MemoryAuditCorruption:
    path: str
    reason_code: str
    line: int
    observed_bytes: int = 0
    limit_bytes: int = 0

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "path": self.path,
            "reason_code": self.reason_code,
            "line": self.line,
        }
        if self.observed_bytes:
            result["observed_bytes"] = self.observed_bytes
        if self.limit_bytes:
            result["limit_bytes"] = self.limit_bytes
        return result


class MemoryAuditStore:
    """Owns the append-only memory operation audit."""

    def __init__(self, memory_root: Path) -> None:
        self.path = Path(memory_root) / "audit" / "memory_operations.jsonl"
        self._lock = threading.RLock()
        self._corruption: tuple[MemoryAuditCorruption, ...] = ()
        self._cached_records: list[dict[str, object]] = []
        self._source_stamp: tuple[int, int, int] | None = None
        self._cache_loaded = False

    def append(self, record: dict[str, object]) -> None:
        with self._lock:
            records, corruption, byte_size = self._read_locked()
            if corruption:
                if all(
                    issue.reason_code == "source_too_large"
                    for issue in corruption
                ):
                    self._rotate_locked()
                    records = []
                    byte_size = 0
                else:
                    self._corruption = corruption
                    raise CorruptMemoryAuditError(
                        "Memory audit contains corrupt source data and cannot "
                        "be appended until it is repaired."
                    )
            line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
            encoded = line.encode("utf-8")
            try:
                ensure_payload_within_boundary(
                    self.path,
                    encoded,
                    max_bytes=MAX_MEMORY_AUDIT_FILE_BYTES,
                )
            except StorageBoundaryError as exc:
                raise MemoryAuditStorageLimitError(
                    "One memory audit record exceeds its storage boundary."
                ) from exc
            if byte_size + len(encoded) > MAX_MEMORY_AUDIT_FILE_BYTES:
                self._rotate_locked()
                records = []
            journal_append(self.path)
            on_rollback(self.invalidate_cache)
            durable_append_text(
                self.path,
                line,
            )
            persisted = strict_json_loads(line)
            if not isinstance(persisted, dict):
                raise RuntimeError(
                    "Serialized memory audit record did not decode to an object."
                )
            records.append(persisted)
            self._cached_records = records
            self._source_stamp = self._current_source_stamp()
            self._cache_loaded = True
            self._corruption = ()

    def list_records(self) -> list[dict[str, object]]:
        with self._lock:
            records, corruption, _byte_size = self._read_locked()
            self._corruption = corruption
            return [dict(item) for item in records]

    def count_records(self) -> int:
        with self._lock:
            records, corruption, _byte_size = self._read_locked()
            self._corruption = corruption
            return len(records)

    def corruption_status(self) -> list[dict[str, object]]:
        with self._lock:
            _records, corruption, _byte_size = self._read_locked()
            self._corruption = corruption
            return [issue.to_dict() for issue in corruption]

    def invalidate_cache(self) -> None:
        with self._lock:
            self._cached_records = []
            self._source_stamp = None
            self._cache_loaded = False
            self._corruption = ()

    def _read_locked(
        self,
    ) -> tuple[
        list[dict[str, object]],
        tuple[MemoryAuditCorruption, ...],
        int,
    ]:
        stamp = self._current_source_stamp()
        if self._cache_loaded and stamp == self._source_stamp:
            return (
                self._cached_records,
                self._corruption,
                stamp[2] if stamp is not None else 0,
            )
        try:
            content = read_bounded_bytes(
                self.path,
                max_bytes=MAX_MEMORY_AUDIT_FILE_BYTES,
            )
        except StorageBoundaryError as exc:
            issue = exc.issue
            return (
                [],
                (
                    MemoryAuditCorruption(
                        path=str(issue.path),
                        reason_code=issue.reason_code,
                        line=0,
                        observed_bytes=issue.observed_bytes,
                        limit_bytes=issue.limit_bytes,
                    ),
                ),
                0,
            )
        except OSError:
            self._cached_records = []
            self._source_stamp = None
            self._cache_loaded = True
            self._corruption = ()
            return [], (), 0
        records: list[dict[str, object]] = []
        corruption: list[MemoryAuditCorruption] = []
        raw_lines = content.splitlines(keepends=True)
        for line_number, raw_line in enumerate(raw_lines, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                line = stripped.decode("utf-8")
            except UnicodeDecodeError:
                corruption.append(
                    MemoryAuditCorruption(
                        path=str(self.path),
                        reason_code="invalid_utf8",
                        line=line_number,
                    )
                )
                continue
            try:
                value = strict_json_loads(line)
            except JsonDocumentError:
                corruption.append(
                    MemoryAuditCorruption(
                        path=str(self.path),
                        reason_code=(
                            "truncated_json"
                            if line_number == len(raw_lines)
                            and not content.endswith((b"\n", b"\r"))
                            else "invalid_json"
                        ),
                        line=line_number,
                    )
                )
                continue
            if isinstance(value, dict):
                records.append(value)
            else:
                corruption.append(
                    MemoryAuditCorruption(
                        path=str(self.path),
                        reason_code="non_object_json",
                        line=line_number,
                    )
                )
        self._cached_records = records
        self._source_stamp = stamp
        self._cache_loaded = True
        self._corruption = tuple(corruption)
        return records, self._corruption, len(content)

    def _rotate_locked(self) -> Path | None:
        if not self.path.is_file():
            self.invalidate_cache()
            return None
        archive_dir = self.path.parent / "archive"
        archive_dir.mkdir(parents=True, exist_ok=True)
        archive = archive_dir / (
            self.path.stem
            + "."
            + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            + "."
            + uuid4().hex[:8]
            + self.path.suffix
        )
        journal_move(self.path, archive)
        on_rollback(self.invalidate_cache)
        os.replace(self.path, archive)
        self.invalidate_cache()
        return archive

    def _current_source_stamp(self) -> tuple[int, int, int] | None:
        try:
            stat = self.path.stat()
        except OSError:
            return None
        return stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size
