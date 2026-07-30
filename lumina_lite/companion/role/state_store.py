from __future__ import annotations

import json
import logging
import math
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from lumina_lite.atomic_io import (
    atomic_write_text,
    durable_append_text,
)
from lumina_lite.companion.role.models import (
    CharacterState,
    RelationshipState,
    RoleState,
    RoleTendency,
    RoleTendencyEvidence,
    TendencySource,
    TendencyStatus,
)
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads
from lumina_lite.memory.storage_boundaries import (
    MAX_ROLE_AUDIT_FILE_BYTES,
    MAX_ROLE_STATE_FILE_BYTES,
    StorageBoundaryError,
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

ROLE_STATE_HEADER_PREFIX = "<!-- lumina-role-state-v2: "
ROLE_STATE_HEADER_SUFFIX = " -->"
MAX_CHARACTER_STEP = 0.05
MAX_RELATIONSHIP_STEP = 0.02
MAX_ROLE_STATE_REVISION = 2_147_483_647
MAX_ROLE_TENDENCIES = 512
MAX_ROLE_TENDENCY_ID_CHARACTERS = 128
MAX_ROLE_TENDENCY_CONTENT_CHARACTERS = 4_000
MAX_ROLE_TENDENCY_EVIDENCE_ITEMS = 64
MAX_ROLE_EVIDENCE_TURN_ID_CHARACTERS = 128
MAX_ROLE_TENDENCY_TIMESTAMP_CHARACTERS = 64
MAX_ROLE_BATCH_ID_CHARACTERS = 128
MAX_ROLE_REASON_CHARACTERS = 2_000
logger = logging.getLogger("lumina_lite.role_state")


class CorruptRoleStateError(RuntimeError):
    pass


class RoleStateStorageLimitError(RuntimeError):
    pass


@dataclass(frozen=True)
class RoleStateCorruption:
    path: str
    reason_code: str
    line: int = 0
    observed_bytes: int = 0
    limit_bytes: int = 0

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "path": self.path,
            "reason_code": self.reason_code,
        }
        if self.line:
            result["line"] = self.line
        if self.observed_bytes:
            result["observed_bytes"] = self.observed_bytes
        if self.limit_bytes:
            result["limit_bytes"] = self.limit_bytes
        return result


class RoleStateValidationError(ValueError):
    def __init__(self, reason_code: str) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code


class RoleStateRevisionExhaustedError(RoleStateValidationError):
    pass


@dataclass(frozen=True)
class CuratorTendencyOperation:
    action: str
    tendency_id: str = ""
    content: str = ""
    confidence: float = 0.0
    evidence: tuple[RoleTendencyEvidence, ...] = ()
    evidence_mode: str = "implicit"


class RoleStateStore:
    """The only durable source for learned personality and relationship state."""

    def __init__(self, memory_root: Path) -> None:
        self._root = Path(memory_root) / "role"
        self._path = self._root / "state.md"
        self._audit_path = self._root / "state-audit.jsonl"
        self._lock = threading.RLock()
        self._cached_state: RoleState | None = None
        self._source_stamp: tuple[int, int] | None = None
        self._cache_loaded = False
        self._corruption: RoleStateCorruption | None = None
        self._audit_corruption: tuple[RoleStateCorruption, ...] = ()
        self._audit_cached_records: list[dict[str, object]] = []
        self._audit_source_stamp: tuple[int, int, int] | None = None
        self._audit_cache_loaded = False
        self._ensure_initialized()

    @property
    def path(self) -> Path:
        return self._path

    @property
    def audit_path(self) -> Path:
        return self._audit_path

    def read(self) -> RoleState:
        with self._lock:
            stamp = self._current_source_stamp()
            if self._cache_loaded and stamp == self._source_stamp:
                return self._cached_state or RoleState()
            try:
                content = read_bounded_bytes(
                    self._path,
                    max_bytes=MAX_ROLE_STATE_FILE_BYTES,
                )
            except StorageBoundaryError as exc:
                issue = exc.issue
                return self._isolate_corruption(
                    stamp,
                    reason_code=issue.reason_code,
                    observed_bytes=issue.observed_bytes,
                    limit_bytes=issue.limit_bytes,
                )
            except OSError:
                return self._isolate_corruption(
                    stamp,
                    reason_code="source_unreadable",
                )
            try:
                text = (
                    content.decode("utf-8")
                    .replace("\r\n", "\n")
                    .replace("\r", "\n")
                )
            except UnicodeDecodeError:
                return self._isolate_corruption(
                    stamp,
                    reason_code="invalid_utf8",
                )
            first_line = text.partition("\n")[0]
            if not (
                first_line.startswith(ROLE_STATE_HEADER_PREFIX)
                and first_line.endswith(ROLE_STATE_HEADER_SUFFIX)
            ):
                return self._isolate_corruption(
                    stamp,
                    reason_code="invalid_header",
                )
            try:
                payload = strict_json_loads(
                    first_line[
                        len(ROLE_STATE_HEADER_PREFIX) : -len(ROLE_STATE_HEADER_SUFFIX)
                    ]
                )
            except (JsonDocumentError, TypeError):
                return self._isolate_corruption(
                    stamp,
                    reason_code="invalid_json",
                )
            try:
                self._cached_state = _strict_role_state(payload)
            except RoleStateValidationError as exc:
                return self._isolate_corruption(
                    stamp,
                    reason_code=exc.reason_code,
                )
            self._source_stamp = stamp
            self._cache_loaded = True
            self._corruption = None
            return self._cached_state

    def reload_from_disk(self) -> RoleState:
        with self._lock:
            self._cached_state = None
            self._source_stamp = None
            self._cache_loaded = False
            self._corruption = None
            return self.read()

    def corruption_status(self) -> list[dict[str, object]]:
        with self._lock:
            self.read()
            self.audit()
            issues: list[RoleStateCorruption] = []
            if self._corruption is not None:
                issues.append(self._corruption)
            issues.extend(self._audit_corruption)
            return [issue.to_dict() for issue in issues]

    def _ensure_initialized(self) -> None:
        with self._lock:
            if self._path.exists():
                return
            self._write(RoleState())

    def set_manual_character_axes(
        self,
        character_axes: CharacterState,
        *,
        reason: str = "用户手动调整人格滑杆",
    ) -> RoleState:
        _validate_axis_state(character_axes)
        with self._lock:
            before = self.read()
            after = RoleState(
                revision=_next_role_state_revision(before),
                character_axes=character_axes,
                relationship=before.relationship,
                tendencies=before.tendencies,
            )
            self._commit(
                before,
                after,
                operation="set_character_axes",
                source="manual",
                reason=reason,
            )
            return after

    def save_manual_tendency(
        self,
        content: str,
        *,
        tendency_id: str = "",
        reason: str = "用户编辑人格倾向",
    ) -> RoleTendency:
        normalized = content.strip()
        if not normalized:
            raise ValueError("manual_tendency_content_required")
        if len(normalized) > MAX_ROLE_TENDENCY_CONTENT_CHARACTERS:
            raise RoleStateValidationError("tendency_content_too_long")
        raw_tendency_id = tendency_id.strip()
        if len(raw_tendency_id) > MAX_ROLE_TENDENCY_ID_CHARACTERS:
            raise RoleStateValidationError("tendency_id_too_long")
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            before = self.read()
            target_id = raw_tendency_id or f"tendency_{uuid4().hex[:16]}"
            existing = next(
                (item for item in before.tendencies if item.id == target_id),
                None,
            )
            if (
                existing is not None
                and existing.source is not TendencySource.MANUAL
            ):
                raise RoleStateValidationError(
                    "curator_tendency_cannot_be_saved_as_manual"
                )
            tendency = RoleTendency(
                id=target_id,
                content=normalized,
                source=TendencySource.MANUAL,
                status=TendencyStatus.ACTIVE,
                confidence=1.0,
                evidence=existing.evidence if existing is not None else (),
                created_at=(existing.created_at if existing is not None else now),
                updated_at=now,
            )
            tendencies = tuple(
                tendency if item.id == target_id else item
                for item in before.tendencies
            )
            if existing is None:
                tendencies = (*tendencies, tendency)
            after = RoleState(
                revision=_next_role_state_revision(before),
                character_axes=before.character_axes,
                relationship=before.relationship,
                tendencies=tendencies,
            )
            self._commit(
                before,
                after,
                operation="save_tendency",
                source="manual",
                reason=reason,
            )
            return tendency

    def archive_manual_tendency(self, tendency_id: str) -> bool:
        with self._lock:
            before = self.read()
            target = next(
                (
                    item
                    for item in before.tendencies
                    if item.id == tendency_id and item.source is TendencySource.MANUAL
                ),
                None,
            )
            if target is None:
                return False
            now = datetime.now(timezone.utc).isoformat()
            tendencies = tuple(
                RoleTendency(
                    **{
                        **item.__dict__,
                        "status": TendencyStatus.ARCHIVED,
                        "updated_at": now,
                    }
                )
                if item.id == tendency_id
                else item
                for item in before.tendencies
            )
            after = RoleState(
                revision=_next_role_state_revision(before),
                character_axes=before.character_axes,
                relationship=before.relationship,
                tendencies=tendencies,
            )
            self._commit(
                before,
                after,
                operation="archive_tendency",
                source="manual",
                reason="用户归档人工人格倾向",
            )
            return True

    def apply_curator_batch(
        self,
        *,
        batch_id: str,
        character_target: CharacterState | None,
        relationship_target: RelationshipState | None,
        tendency_operations: tuple[CuratorTendencyOperation, ...],
        evidence: tuple[RoleTendencyEvidence, ...],
    ) -> RoleState:
        if not batch_id.strip():
            raise ValueError("curator_batch_id_required")
        if len(batch_id) > MAX_ROLE_BATCH_ID_CHARACTERS:
            raise RoleStateValidationError("batch_id_too_long")
        if len(tendency_operations) > 3:
            raise ValueError("too_many_tendency_operations")
        if character_target is not None:
            _validate_axis_state(character_target)
        if relationship_target is not None:
            _validate_axis_state(relationship_target)
        for operation in tendency_operations:
            _validate_tendency_confidence(operation.confidence)
            _validate_role_evidence_collection(operation.evidence)
        _validate_role_evidence_collection(evidence)
        with self._lock:
            if any(item.get("batch_id") == batch_id for item in self.audit()):
                return self.read()
            before = self.read()
            tendencies = list(before.tendencies)
            for operation in tendency_operations:
                tendencies = _apply_curator_tendency_operation(
                    tendencies,
                    operation,
                    batch_id=batch_id,
                )
            after = RoleState(
                revision=_next_role_state_revision(before),
                character_axes=(
                    _move_character_axes(
                        before.character_axes,
                        character_target,
                    )
                    if character_target is not None
                    else before.character_axes
                ),
                relationship=(
                    _move_relationship_axes(
                        before.relationship,
                        relationship_target,
                    )
                    if relationship_target is not None
                    else before.relationship
                ),
                tendencies=tuple(tendencies),
            )
            self._commit(
                before,
                after,
                operation="apply_curator_batch",
                source="curator",
                batch_id=batch_id,
                evidence=evidence,
                reason="后台对话整理批次",
            )
            return after

    def reset_automatic_growth(self) -> RoleState:
        with self._lock:
            before = self.read()
            now = datetime.now(timezone.utc).isoformat()
            tendencies = tuple(
                RoleTendency(
                    **{
                        **item.__dict__,
                        "status": TendencyStatus.ARCHIVED,
                        "updated_at": now,
                    }
                )
                if item.source is TendencySource.CURATOR
                else item
                for item in before.tendencies
            )
            after = RoleState(
                revision=_next_role_state_revision(before),
                character_axes=CharacterState(),
                relationship=RelationshipState(),
                tendencies=tendencies,
            )
            self._commit(
                before,
                after,
                operation="reset_automatic_growth",
                source="manual",
                reason="用户重置自动成长",
            )
            return after

    def audit(self) -> list[dict[str, object]]:
        with self._lock:
            records, corruption, _byte_size = self._read_audit_locked()
            self._audit_corruption = corruption
            return [dict(item) for item in records]

    def _read_audit_locked(
        self,
    ) -> tuple[
        list[dict[str, object]],
        tuple[RoleStateCorruption, ...],
        int,
    ]:
        stamp = self._current_audit_source_stamp()
        if (
            self._audit_cache_loaded
            and stamp == self._audit_source_stamp
        ):
            return (
                self._audit_cached_records,
                self._audit_corruption,
                stamp[2] if stamp is not None else 0,
            )
        try:
            content = read_bounded_bytes(
                self._audit_path,
                max_bytes=MAX_ROLE_AUDIT_FILE_BYTES,
            )
        except StorageBoundaryError as exc:
            issue = exc.issue
            return (
                [],
                (
                    RoleStateCorruption(
                        path=str(issue.path),
                        reason_code=issue.reason_code,
                        observed_bytes=issue.observed_bytes,
                        limit_bytes=issue.limit_bytes,
                    ),
                ),
                0,
            )
        except OSError:
            self._audit_cached_records = []
            self._audit_source_stamp = None
            self._audit_cache_loaded = True
            self._audit_corruption = ()
            return [], (), 0
        records: list[dict[str, object]] = []
        corruption: list[RoleStateCorruption] = []
        raw_lines = content.splitlines(keepends=True)
        for line_number, raw_line in enumerate(raw_lines, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                line = stripped.decode("utf-8")
            except UnicodeDecodeError:
                corruption.append(
                    RoleStateCorruption(
                        path=str(self._audit_path),
                        reason_code="invalid_utf8",
                        line=line_number,
                    )
                )
                continue
            try:
                item = strict_json_loads(line)
            except JsonDocumentError:
                corruption.append(
                    RoleStateCorruption(
                        path=str(self._audit_path),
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
            if isinstance(item, dict):
                records.append(item)
            else:
                corruption.append(
                    RoleStateCorruption(
                        path=str(self._audit_path),
                        reason_code="non_object_json",
                        line=line_number,
                    )
                )
        self._audit_cached_records = records
        self._audit_source_stamp = stamp
        self._audit_cache_loaded = True
        self._audit_corruption = tuple(corruption)
        return records, self._audit_corruption, len(content)

    def _commit(
        self,
        before: RoleState,
        after: RoleState,
        *,
        operation: str,
        source: str,
        reason: str,
        batch_id: str = "",
        evidence: tuple[RoleTendencyEvidence, ...] = (),
    ) -> None:
        _validate_role_state(after)
        if len(reason) > MAX_ROLE_REASON_CHARACTERS:
            raise RoleStateValidationError("reason_too_long")
        if len(batch_id) > MAX_ROLE_BATCH_ID_CHARACTERS:
            raise RoleStateValidationError("batch_id_too_long")
        _validate_role_evidence_collection(evidence)
        with storage_transaction():
            self._assert_source_writable()
            self._write(after)
            self._append_audit(
                {
                    "operation_id": f"role_op_{uuid4().hex[:16]}",
                    "time": datetime.now(timezone.utc).isoformat(),
                    "operation": operation,
                    "source": source,
                    "batch_id": batch_id,
                    "reason": reason,
                    "evidence": [item.to_dict() for item in evidence],
                    "before": before.to_dict(),
                    "after": after.to_dict(),
                }
            )

    def _write(self, state: RoleState) -> None:
        _validate_role_state(state)
        self._root.mkdir(parents=True, exist_ok=True)
        metadata = json.dumps(state.to_dict(), ensure_ascii=False, separators=(",", ":"))
        body = (
            "# Role State v2\n\n"
            "This file is the durable source for personality axes, relationship axes, and tendencies.\n"
        )
        payload = f"{ROLE_STATE_HEADER_PREFIX}{metadata}{ROLE_STATE_HEADER_SUFFIX}\n\n{body}"
        encoded = payload.encode("utf-8")
        try:
            ensure_payload_within_boundary(
                self._path,
                encoded,
                max_bytes=MAX_ROLE_STATE_FILE_BYTES,
            )
        except StorageBoundaryError as exc:
            raise RoleStateStorageLimitError(
                "Role state write would exceed its storage boundary."
            ) from exc
        journal_replace(
            self._path,
            reader=lambda path: read_bounded_bytes(
                path,
                max_bytes=MAX_ROLE_STATE_FILE_BYTES,
            ),
        )
        on_rollback(self._invalidate_caches)
        atomic_write_text(self._path, payload)
        self._cached_state = state
        self._source_stamp = self._current_source_stamp()
        self._cache_loaded = True
        self._corruption = None

    def _assert_source_writable(self) -> None:
        self.read()
        _records, audit_corruption, _byte_size = (
            self._read_audit_locked()
        )
        if (
            audit_corruption
            and all(
                issue.reason_code == "source_too_large"
                for issue in audit_corruption
            )
        ):
            self._rotate_audit_locked()
            audit_corruption = ()
        if self._corruption is not None or audit_corruption:
            raise CorruptRoleStateError(
                "Role state or audit source is corrupt and cannot be "
                "overwritten until it is repaired."
            )

    def _current_source_stamp(self) -> tuple[int, int] | None:
        try:
            stat = self._path.stat()
        except OSError:
            return None
        return stat.st_mtime_ns, stat.st_size

    def _isolate_corruption(
        self,
        stamp: tuple[int, int] | None,
        *,
        reason_code: str,
        observed_bytes: int = 0,
        limit_bytes: int = 0,
    ) -> RoleState:
        issue = RoleStateCorruption(
            path=str(self._path),
            reason_code=reason_code,
            observed_bytes=observed_bytes,
            limit_bytes=limit_bytes,
        )
        if issue != self._corruption:
            logger.error(
                "Role state source is corrupt and has been isolated: "
                "path=%s reason=%s",
                self._path,
                reason_code,
            )
        self._cached_state = None
        self._source_stamp = stamp
        self._cache_loaded = True
        self._corruption = issue
        return RoleState()

    def _append_audit(self, record: dict[str, object]) -> None:
        records, corruption, byte_size = self._read_audit_locked()
        self._audit_corruption = corruption
        if corruption:
            if all(
                issue.reason_code == "source_too_large"
                for issue in corruption
            ):
                self._rotate_audit_locked()
                records = []
                byte_size = 0
            else:
                raise CorruptRoleStateError(
                    "Role state audit is corrupt and cannot be appended until "
                    "it is repaired."
                )
        line = json.dumps(record, ensure_ascii=False) + "\n"
        encoded = line.encode("utf-8")
        try:
            ensure_payload_within_boundary(
                self._audit_path,
                encoded,
                max_bytes=MAX_ROLE_AUDIT_FILE_BYTES,
            )
        except StorageBoundaryError as exc:
            raise RoleStateStorageLimitError(
                "One role state audit record exceeds its storage boundary."
            ) from exc
        if byte_size + len(encoded) > MAX_ROLE_AUDIT_FILE_BYTES:
            self._rotate_audit_locked()
            records = []
        journal_append(self._audit_path)
        on_rollback(self._invalidate_caches)
        durable_append_text(
            self._audit_path,
            line,
        )
        persisted = strict_json_loads(line)
        if not isinstance(persisted, dict):
            raise RuntimeError(
                "Serialized role audit record did not decode to an object."
            )
        records.append(persisted)
        self._audit_cached_records = records
        self._audit_source_stamp = self._current_audit_source_stamp()
        self._audit_cache_loaded = True
        self._audit_corruption = ()

    def _rotate_audit_locked(self) -> Path | None:
        if not self._audit_path.is_file():
            self._invalidate_audit_cache()
            return None
        archive_dir = self._audit_path.parent / "archive"
        archive_dir.mkdir(parents=True, exist_ok=True)
        archive = archive_dir / (
            self._audit_path.stem
            + "."
            + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            + "."
            + uuid4().hex[:8]
            + self._audit_path.suffix
        )
        journal_move(self._audit_path, archive)
        on_rollback(self._invalidate_caches)
        os.replace(self._audit_path, archive)
        self._invalidate_audit_cache()
        return archive

    def _current_audit_source_stamp(self) -> tuple[int, int, int] | None:
        try:
            stat = self._audit_path.stat()
        except OSError:
            return None
        return stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size

    def _invalidate_audit_cache(self) -> None:
        self._audit_cached_records = []
        self._audit_source_stamp = None
        self._audit_cache_loaded = False
        self._audit_corruption = ()

    def _invalidate_caches(self) -> None:
        self._cached_state = None
        self._source_stamp = None
        self._cache_loaded = False
        self._corruption = None
        self._invalidate_audit_cache()


def _strict_role_state(value: object) -> RoleState:
    if not isinstance(value, dict):
        raise RoleStateValidationError("non_object_state")
    if set(value) != {
        "revision",
        "character_axes",
        "relationship",
        "tendencies",
    }:
        raise RoleStateValidationError("invalid_state_fields")
    revision = value["revision"]
    if (
        isinstance(revision, bool)
        or not isinstance(revision, int)
        or revision < 0
        or revision > MAX_ROLE_STATE_REVISION
    ):
        raise RoleStateValidationError("invalid_revision")
    _validate_persisted_axes(
        value["character_axes"],
        CharacterState,
    )
    _validate_persisted_axes(
        value["relationship"],
        RelationshipState,
    )
    raw_tendencies = value["tendencies"]
    if not isinstance(raw_tendencies, list):
        raise RoleStateValidationError("invalid_tendencies")
    if len(raw_tendencies) > MAX_ROLE_TENDENCIES:
        raise RoleStateValidationError("too_many_tendencies")
    tendency_ids: set[str] = set()
    for raw in raw_tendencies:
        if not isinstance(raw, dict):
            raise RoleStateValidationError("invalid_tendency")
        if set(raw) != {
            "id",
            "content",
            "source",
            "status",
            "confidence",
            "evidence",
            "created_at",
            "updated_at",
        }:
            raise RoleStateValidationError("invalid_tendency_fields")
        if (
            not isinstance(raw["id"], str)
            or not isinstance(raw["content"], str)
            or not isinstance(raw["source"], str)
            or not isinstance(raw["status"], str)
            or not isinstance(raw["created_at"], str)
            or not isinstance(raw["updated_at"], str)
        ):
            raise RoleStateValidationError("invalid_tendency")
        tendency_id = raw["id"].strip()
        content = raw["content"].strip()
        if (
            not tendency_id
            or len(tendency_id) > MAX_ROLE_TENDENCY_ID_CHARACTERS
            or not content
            or len(content) > MAX_ROLE_TENDENCY_CONTENT_CHARACTERS
            or tendency_id in tendency_ids
        ):
            raise RoleStateValidationError("invalid_tendency")
        tendency_ids.add(tendency_id)
        try:
            source = TendencySource(raw["source"])
            TendencyStatus(raw["status"])
        except ValueError as exc:
            raise RoleStateValidationError("invalid_tendency") from exc
        try:
            if isinstance(raw["confidence"], bool) or not isinstance(
                raw["confidence"],
                (int, float),
            ):
                raise TypeError
            confidence = float(raw["confidence"])
        except (TypeError, ValueError) as exc:
            raise RoleStateValidationError("invalid_tendency") from exc
        if (
            not math.isfinite(confidence)
            or confidence < 0.0
            or confidence > 1.0
            or (source is TendencySource.MANUAL and confidence != 1.0)
        ):
            raise RoleStateValidationError("invalid_tendency")
        raw_evidence = raw["evidence"]
        if not isinstance(raw_evidence, list):
            raise RoleStateValidationError("invalid_tendency")
        if len(raw_evidence) > MAX_ROLE_TENDENCY_EVIDENCE_ITEMS:
            raise RoleStateValidationError("too_many_tendency_evidence_items")
        for item in raw_evidence:
            if (
                not isinstance(item, dict)
                or set(item) != {"turn_id", "role"}
                or not isinstance(item["turn_id"], str)
                or not isinstance(item["role"], str)
            ):
                raise RoleStateValidationError("invalid_tendency_fields")
            if RoleTendencyEvidence.from_dict(item) is None:
                raise RoleStateValidationError("invalid_tendency")
            if len(item["turn_id"]) > MAX_ROLE_EVIDENCE_TURN_ID_CHARACTERS:
                raise RoleStateValidationError("invalid_tendency")
        if (
            len(raw["created_at"]) > MAX_ROLE_TENDENCY_TIMESTAMP_CHARACTERS
            or len(raw["updated_at"]) > MAX_ROLE_TENDENCY_TIMESTAMP_CHARACTERS
        ):
            raise RoleStateValidationError("invalid_tendency_timestamp")
        created_at = _strict_tendency_timestamp(raw["created_at"])
        updated_at = _strict_tendency_timestamp(raw["updated_at"])
        if updated_at < created_at:
            raise RoleStateValidationError("invalid_tendency")
        if RoleTendency.from_dict(raw) is None:
            raise RoleStateValidationError("invalid_tendency")
    return RoleState.from_dict(value)


def _validate_role_state(state: RoleState) -> None:
    if type(state) is not RoleState:
        raise RoleStateValidationError("invalid_state_type")
    if type(state.character_axes) is not CharacterState:
        raise RoleStateValidationError("invalid_axes")
    if type(state.relationship) is not RelationshipState:
        raise RoleStateValidationError("invalid_axes")
    if not isinstance(state.tendencies, tuple):
        raise RoleStateValidationError("invalid_tendencies")
    if any(type(item) is not RoleTendency for item in state.tendencies):
        raise RoleStateValidationError("invalid_tendency")
    try:
        payload = state.to_dict()
    except (AttributeError, TypeError, ValueError) as exc:
        raise RoleStateValidationError("invalid_state") from exc
    _strict_role_state(payload)


def _next_role_state_revision(before: RoleState) -> int:
    _validate_role_state(before)
    if before.revision >= MAX_ROLE_STATE_REVISION:
        raise RoleStateRevisionExhaustedError("revision_exhausted")
    return before.revision + 1


def _validate_role_evidence_collection(
    evidence: tuple[RoleTendencyEvidence, ...],
) -> None:
    if not isinstance(evidence, tuple):
        raise RoleStateValidationError("invalid_tendency_evidence")
    if len(evidence) > MAX_ROLE_TENDENCY_EVIDENCE_ITEMS:
        raise RoleStateValidationError("too_many_tendency_evidence_items")
    for item in evidence:
        if type(item) is not RoleTendencyEvidence:
            raise RoleStateValidationError("invalid_tendency_evidence")
        turn_id = item.turn_id.strip()
        if (
            not turn_id
            or turn_id != item.turn_id
            or len(turn_id) > MAX_ROLE_EVIDENCE_TURN_ID_CHARACTERS
            or item.role not in {"user", "assistant"}
        ):
            raise RoleStateValidationError("invalid_tendency_evidence")


def _validate_persisted_axes(
    value: object,
    model: type[CharacterState] | type[RelationshipState],
) -> None:
    raw = value if value is not None else {}
    if not isinstance(raw, dict):
        raise RoleStateValidationError("invalid_axes")
    fields = model.__dataclass_fields__
    if any(key not in fields for key in raw):
        raise RoleStateValidationError("invalid_axes")
    for raw_value in raw.values():
        if isinstance(raw_value, bool) or not isinstance(
            raw_value,
            (int, float),
        ):
            raise RoleStateValidationError("invalid_axes")
        try:
            number = float(raw_value)
        except (TypeError, ValueError) as exc:
            raise RoleStateValidationError("invalid_axes") from exc
        if not math.isfinite(number) or number < -1.0 or number > 1.0:
            raise RoleStateValidationError("invalid_axes")


def _strict_optional_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        raise RoleStateValidationError("invalid_tendency_timestamp")
    raw = value.strip()
    if not raw:
        return None
    if raw != value or len(raw) > MAX_ROLE_TENDENCY_TIMESTAMP_CHARACTERS:
        raise RoleStateValidationError("invalid_tendency_timestamp")
    try:
        timestamp = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise RoleStateValidationError("invalid_tendency_timestamp") from exc
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise RoleStateValidationError("invalid_tendency_timestamp")
    return timestamp.astimezone(timezone.utc)


def _strict_tendency_timestamp(value: object) -> datetime:
    timestamp = _strict_optional_timestamp(value)
    if timestamp is None:
        raise RoleStateValidationError("invalid_tendency_timestamp")
    return timestamp


def _apply_curator_tendency_operation(
    tendencies: list[RoleTendency],
    operation: CuratorTendencyOperation,
    *,
    batch_id: str,
) -> list[RoleTendency]:
    confidence = _validate_tendency_confidence(operation.confidence)
    action = operation.action.strip().lower()
    if action not in {"create", "update", "archive"}:
        raise ValueError("invalid_tendency_operation")
    if operation.evidence_mode not in {"explicit", "implicit"}:
        raise ValueError("invalid_tendency_evidence_mode")
    distinct_user_turns = {
        item.turn_id for item in operation.evidence if item.role == "user"
    }
    required_evidence = 1 if operation.evidence_mode == "explicit" else 3
    if len(distinct_user_turns) < required_evidence:
        raise ValueError("insufficient_tendency_evidence")
    now = datetime.now(timezone.utc).isoformat()
    target = next(
        (item for item in tendencies if item.id == operation.tendency_id),
        None,
    )
    if action == "create":
        content = operation.content.strip()
        if not content:
            raise ValueError("tendency_content_required")
        if len(content) > MAX_ROLE_TENDENCY_CONTENT_CHARACTERS:
            raise RoleStateValidationError("tendency_content_too_long")
        tendency_id = operation.tendency_id.strip() or (
            f"tendency_{batch_id.removeprefix('batch_')}_{len(tendencies) + 1}"
        )
        if len(tendency_id) > MAX_ROLE_TENDENCY_ID_CHARACTERS:
            raise RoleStateValidationError("tendency_id_too_long")
        if any(item.id == tendency_id for item in tendencies):
            return tendencies
        tendencies.append(
            RoleTendency(
                id=tendency_id,
                content=content,
                source=TendencySource.CURATOR,
                confidence=confidence,
                evidence=operation.evidence,
                created_at=now,
                updated_at=now,
            )
        )
        return tendencies
    if target is None:
        raise ValueError("unknown_tendency_id")
    if target.source is TendencySource.MANUAL:
        raise ValueError("manual_tendency_is_immutable_to_curator")
    replacement = RoleTendency(
        id=target.id,
        content=(operation.content.strip() if action == "update" else target.content),
        source=TendencySource.CURATOR,
        status=(
            TendencyStatus.ARCHIVED if action == "archive" else TendencyStatus.ACTIVE
        ),
        confidence=confidence,
        evidence=operation.evidence,
        created_at=target.created_at,
        updated_at=now,
    )
    if not replacement.content:
        raise ValueError("tendency_content_required")
    if len(replacement.content) > MAX_ROLE_TENDENCY_CONTENT_CHARACTERS:
        raise RoleStateValidationError("tendency_content_too_long")
    return [replacement if item.id == target.id else item for item in tendencies]


def _move_character_axes(
    current: CharacterState,
    observed: CharacterState,
) -> CharacterState:
    return CharacterState(
        **{
            key: _move_axis(
                getattr(current, key),
                getattr(observed, key),
                max_step=MAX_CHARACTER_STEP,
            )
            for key in CharacterState.__dataclass_fields__
        }
    )


def _move_relationship_axes(
    current: RelationshipState,
    observed: RelationshipState,
) -> RelationshipState:
    return RelationshipState(
        **{
            key: _move_axis(
                getattr(current, key),
                getattr(observed, key),
                max_step=MAX_RELATIONSHIP_STEP,
            )
            for key in RelationshipState.__dataclass_fields__
        }
    )


def _move_axis(current: float, observed: float, *, max_step: float) -> float:
    if not math.isfinite(current) or not math.isfinite(observed):
        raise ValueError("invalid_axis_value")
    delta = min(max_step, max(-max_step, observed - current))
    return round(min(1.0, max(-1.0, current + delta)), 4)


def _validate_axis_state(
    state: CharacterState | RelationshipState,
) -> None:
    if type(state) not in {CharacterState, RelationshipState}:
        raise ValueError("invalid_axis_value")
    for key in state.__dataclass_fields__:
        value = getattr(state, key)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            or float(value) < -1.0
            or float(value) > 1.0
        ):
            raise ValueError("invalid_axis_value")


def _validate_tendency_confidence(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("invalid_tendency_confidence")
    number = float(value)
    if not math.isfinite(number) or number < 0.0 or number > 1.0:
        raise ValueError("invalid_tendency_confidence")
    return number


def character_state_markdown(state: RoleState) -> str:
    axes = state.character_axes
    return "\n".join(
        (
            "角色状态（派生视图）:",
            f"- 主见: {axes.assertiveness:+.2f}",
            f"- 亲近表达: {axes.warmth:+.2f}",
            f"- 玩笑倾向: {axes.playfulness:+.2f}",
            f"- 直接程度: {axes.candor:+.2f}",
            f"- 主动程度: {axes.initiative:+.2f}",
        )
    )


def relationship_state_markdown(state: RoleState) -> str:
    return "\n".join(
        (
            "关系状态（派生视图）:",
            f"- 熟悉度: {state.relationship.familiarity:+.2f}",
            f"- 信任: {state.relationship.trust:+.2f}",
            f"- 摩擦: {state.relationship.friction:+.2f}",
        )
    )
