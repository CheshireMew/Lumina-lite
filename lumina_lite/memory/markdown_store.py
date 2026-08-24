from __future__ import annotations

import heapq
import json
import math
import os
import re
import threading
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from lumina_lite.atomic_io import atomic_write_text
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads
from lumina_lite.memory.constants import (
    EPISODE_TYPES,
    MEMORY_CATEGORIES,
    MEMORY_ENTRY_SEPARATOR,
    MEMORY_SCOPE_KINDS,
    MEMORY_STATUSES,
)
from lumina_lite.memory.conversation_history_store import ConversationHistoryStore
from lumina_lite.memory.evidence import MemoryEvidence, normalize_memory_evidence
from lumina_lite.memory.indexer import (
    MarkdownMemoryIndex,
    MemoryFileStamp,
    MemoryIndexEntry,
)
from lumina_lite.memory.memory_audit_store import MemoryAuditStore
from lumina_lite.memory.search_terms import extract_search_terms
from lumina_lite.memory.storage_boundaries import (
    MAX_MEMORY_ITEM_CONTENT_CHARACTERS,
    MAX_MEMORY_ITEM_CONTENT_UTF8_BYTES,
    MAX_MEMORY_ITEM_FILE_BYTES,
    StorageBoundaryError,
    StorageBoundaryIssue,
    ensure_payload_within_boundary,
    read_bounded_bytes,
)
from lumina_lite.storage_transaction import journal_replace, on_rollback

MEMORY_HEADER_PREFIX = "<!-- lumina-memory-v3: "
MEMORY_HEADER_SUFFIX = " -->"
MAX_MEMORY_PAGE_SIZE = 200
MAX_STABLE_SECTION_ITEMS = 64
MAX_OPEN_LOOP_ITEMS = 64
_ENTRY_CACHE_SIZE = 1024
_CONTEXT_TRUNCATION_MARKER = "\n\n…上下文已按预算截断…\n\n"


class MemorySourceStorageLimitError(RuntimeError):
    pass


class MemoryContentLimitError(MemorySourceStorageLimitError):
    def __init__(
        self,
        *,
        reason_code: str,
        observed: int,
        limit: int,
    ) -> None:
        self.reason_code = reason_code
        self.observed = observed
        self.limit = limit
        super().__init__(f"{reason_code}:{observed}>{limit}")


def validate_memory_item_content(content: object) -> str:
    if not isinstance(content, str):
        raise TypeError("memory_content_must_be_string")
    character_count = len(content)
    if character_count > MAX_MEMORY_ITEM_CONTENT_CHARACTERS:
        raise MemoryContentLimitError(
            reason_code="memory_content_too_many_characters",
            observed=character_count,
            limit=MAX_MEMORY_ITEM_CONTENT_CHARACTERS,
        )
    normalized = content.strip()
    if not normalized:
        return ""
    encoded = normalized.encode("utf-8")
    if len(encoded) > MAX_MEMORY_ITEM_CONTENT_UTF8_BYTES:
        raise MemoryContentLimitError(
            reason_code="memory_content_too_many_utf8_bytes",
            observed=len(encoded),
            limit=MAX_MEMORY_ITEM_CONTENT_UTF8_BYTES,
        )
    return normalized


class MarkdownMemoryStore:
    """Unbounded Markdown truth read through bounded, per-item records."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.items_dir = self.root / "items"
        self.index_dir = self.root / "index"
        self.history = ConversationHistoryStore(self.root)
        self.audit = MemoryAuditStore(self.root)
        self._lock = threading.RLock()
        self._index = MarkdownMemoryIndex(self.root)
        self._entry_cache: OrderedDict[
            str,
            tuple[MemoryFileStamp, MemoryIndexEntry],
        ] = OrderedDict()
        self._source_snapshot_depth = 0
        self._source_snapshot_entries: tuple[MemoryIndexEntry, ...] | None = None
        self._memory_boundary_issues: tuple[StorageBoundaryIssue, ...] = ()

    def ensure_initialized(self) -> None:
        with self._lock:
            self.items_dir.mkdir(parents=True, exist_ok=True)
            self.index_dir.mkdir(parents=True, exist_ok=True)
            self._index.ensure_initialized()
            self.history.ensure_initialized()

    def invalidate_caches(self) -> None:
        with self._lock:
            self._entry_cache.clear()
            self._source_snapshot_entries = None
        self.history.invalidate_cache()

    @contextmanager
    def read_snapshot(self) -> Iterator[None]:
        """Reuse one immutable Markdown projection across a logical read operation."""

        with self._lock:
            self._source_snapshot_depth += 1
            if self._source_snapshot_depth == 1:
                self._source_snapshot_entries = None
                self._memory_boundary_issues = ()
        try:
            yield
        finally:
            with self._lock:
                self._source_snapshot_depth = max(
                    0,
                    self._source_snapshot_depth - 1,
                )
                if self._source_snapshot_depth == 0:
                    self._source_snapshot_entries = None

    def read_stable_sections(
        self,
        *,
        workspace_scope_key: str = "",
        section_char_limits: dict[str, int] | None = None,
    ) -> dict[str, str]:
        limits = {
            "profile": 2_000,
            "relationship": 4_000,
            "preferences": 1_000,
            "instructions": 1_000,
            **(section_char_limits or {}),
        }
        category_targets = {
            "profile": "profile",
            "relationship": "relationship",
            "preference": "preferences",
            "instruction": "instructions",
        }
        heaps: dict[
            str,
            list[tuple[float, str, str, MemoryIndexEntry]],
        ] = {name: [] for name in limits}
        with self._lock:
            self._begin_source_scan_locked()
            for item in self._iter_entries_locked():
                if item.status != "active":
                    continue
                if (
                    item.scope_kind == "workspace"
                    and item.scope_key != workspace_scope_key
                ):
                    continue
                target = category_targets.get(item.category)
                if target not in heaps:
                    continue
                _keep_latest(
                    heaps[target],
                    item,
                    limit=MAX_STABLE_SECTION_ITEMS,
                )
        result: dict[str, str] = {}
        for target, heap in heaps.items():
            ordered = [
                value[3]
                for value in sorted(heap)
            ]
            result[target] = _join_with_budget(
                [item.content for item in ordered],
                max(0, limits[target]),
            )
        return result

    def memory_items_page(
        self,
        *,
        status: str = "",
        category: str = "",
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, object]:
        normalized_status = status.strip().lower()
        normalized_category = category.strip().lower()
        if normalized_status and normalized_status not in MEMORY_STATUSES:
            raise ValueError(f"unsupported memory status filter: {status}")
        if normalized_category and normalized_category not in MEMORY_CATEGORIES:
            raise ValueError(f"unsupported memory category filter: {category}")
        if page < 1:
            raise ValueError("memory page must be at least 1")
        if not 1 <= page_size <= MAX_MEMORY_PAGE_SIZE:
            raise ValueError(
                f"memory page_size must be between 1 and {MAX_MEMORY_PAGE_SIZE}"
            )

        def matches(item: MemoryIndexEntry) -> bool:
            return (
                (not normalized_status or item.status == normalized_status)
                and (
                    not normalized_category
                    or item.category == normalized_category
                )
            )

        with self._lock:
            self._begin_source_scan_locked()
            total = 0
            # The heap stores only lightweight ordering keys and source paths,
            # never all memory contents. The requested page's Markdown records
            # are loaded after the single collection scan.
            requested_end = page * page_size
            candidates: list[tuple[float, str, str]] = []
            for item in self._iter_entries_locked():
                if not matches(item):
                    continue
                total += 1
                candidate = _entry_sort_key(item)
                if len(candidates) < requested_end:
                    heapq.heappush(candidates, candidate)
                elif candidate > candidates[0]:
                    heapq.heapreplace(candidates, candidate)
            ordered_paths = [
                value[2]
                for value in sorted(candidates, reverse=True)[
                    (page - 1) * page_size : requested_end
                ]
            ]
            page_entries = []
            for relative_path in ordered_paths:
                loaded_item = self._entry_for_path_locked(
                    self.root / relative_path,
                )
                if loaded_item is not None and matches(loaded_item):
                    page_entries.append(loaded_item)
        return {
            "items": [_public_memory_item(item) for item in page_entries],
            "page": page,
            "page_size": page_size,
            "total": total,
            "has_previous": page > 1 and total > 0,
            "has_next": page * page_size < total,
        }

    def find_memory_item(
        self,
        memory_id: str,
    ) -> dict[str, object] | None:
        target_id = memory_id.strip()
        if not _valid_memory_id(target_id):
            return None
        with self._lock:
            self._begin_source_scan_locked()
            matches: list[MemoryIndexEntry] = []
            for category in MEMORY_CATEGORIES:
                path = self._item_path(category, target_id)
                if not path.is_file():
                    continue
                item = self._entry_for_path_locked(path)
                if item is not None:
                    matches.append(item)
            if len(matches) != 1:
                return None
            return _public_memory_item(matches[0])

    def select_recent_items(
        self,
        *,
        statuses: frozenset[str],
        workspace_scope_key: str | None = None,
        categories: frozenset[str] | None = None,
        limit: int,
        char_limit: int,
    ) -> list[dict[str, object]]:
        if limit <= 0 or char_limit <= 0:
            return []
        heap: list[tuple[float, str, str, MemoryIndexEntry]] = []
        with self._lock:
            self._begin_source_scan_locked()
            for item in self._iter_entries_locked():
                if item.status not in statuses:
                    continue
                if categories is not None and item.category not in categories:
                    continue
                if (
                    workspace_scope_key is not None
                    and item.scope_kind == "workspace"
                    and item.scope_key != workspace_scope_key
                ):
                    continue
                _keep_latest(heap, item, limit=limit)
        selected: list[dict[str, object]] = []
        remaining = char_limit
        for value in sorted(heap, reverse=True):
            item = value[3]
            if remaining <= 0:
                break
            public = _public_memory_item(item)
            content = str(public.get("content") or "")
            if len(content) > remaining:
                content = content[:remaining].rstrip()
                if not content:
                    break
                public["content"] = content
            selected.append(public)
            remaining -= len(content)
        return selected

    def count_items(self, *, status: str = "") -> int:
        normalized_status = status.strip().lower()
        if normalized_status and normalized_status not in MEMORY_STATUSES:
            raise ValueError(f"unsupported memory status filter: {status}")
        count = 0
        with self._lock:
            self._begin_source_scan_locked()
            for item in self._iter_entries_locked():
                if not normalized_status or item.status == normalized_status:
                    count += 1
        return count

    def has_matching_item(
        self,
        *,
        category: str,
        content: str = "",
        scope_kind: str = "",
        scope_key: str = "",
        statuses: frozenset[str] = frozenset({"active", "pending"}),
        source: str = "",
    ) -> bool:
        normalized_content = content.strip()
        with self._lock:
            self._begin_source_scan_locked()
            for item in self._iter_entries_locked():
                if item.category != category or item.status not in statuses:
                    continue
                if normalized_content and item.content.strip() != normalized_content:
                    continue
                if scope_kind and item.scope_kind != scope_kind:
                    continue
                if scope_key and item.scope_key != scope_key:
                    continue
                if source and item.source != source:
                    continue
                return True
        return False

    def search_episodes(
        self,
        query: str,
        limit: int = 5,
        *,
        workspace_scope_key: str = "",
        char_limit: int,
    ) -> str:
        terms = extract_search_terms(query, min_ascii_length=2)
        if not terms or limit <= 0 or char_limit <= 0:
            return ""
        heap: list[
            tuple[int, float, str, str, MemoryIndexEntry]
        ] = []
        with self._lock:
            self._begin_source_scan_locked()
            for item in self._iter_entries_locked():
                if item.status != "active" or item.category != "episode":
                    continue
                if (
                    item.scope_kind == "workspace"
                    and item.scope_key != workspace_scope_key
                ):
                    continue
                searchable = item.content.casefold()
                score = sum(1 for term in terms if term in searchable)
                if not score:
                    continue
                sort_key = _entry_sort_key(item)
                candidate = (
                    score,
                    sort_key[0],
                    sort_key[1],
                    sort_key[2],
                    item,
                )
                if len(heap) < limit:
                    heapq.heappush(heap, candidate)
                elif candidate[:4] > heap[0][:4]:
                    heapq.heapreplace(heap, candidate)
        ordered = [
            value[4].content
            for value in sorted(heap, reverse=True)
        ]
        return _join_with_budget(ordered, char_limit)

    def read_recent_episodes(
        self,
        limit: int = 3,
        *,
        workspace_scope_key: str = "",
        char_limit: int,
    ) -> str:
        if limit <= 0 or char_limit <= 0:
            return ""
        heap: list[tuple[float, str, str, MemoryIndexEntry]] = []
        with self._lock:
            self._begin_source_scan_locked()
            for item in self._iter_entries_locked():
                if (
                    item.status == "active"
                    and item.category == "episode"
                    and item.episode_type != "open_loop"
                    and (
                        item.scope_kind == "global"
                        or item.scope_key == workspace_scope_key
                    )
                ):
                    _keep_latest(heap, item, limit=limit)
        ordered = [
            value[3].content
            for value in sorted(heap)
        ]
        return _join_with_budget(ordered, char_limit, keep_tail=True)

    def read_open_loops(
        self,
        *,
        workspace_scope_key: str = "",
        char_limit: int,
    ) -> str:
        if char_limit <= 0:
            return ""
        heap: list[tuple[float, str, str, MemoryIndexEntry]] = []
        with self._lock:
            self._begin_source_scan_locked()
            for item in self._iter_entries_locked():
                if (
                    item.status == "active"
                    and item.category == "episode"
                    and item.episode_type == "open_loop"
                    and (
                        item.scope_kind == "global"
                        or item.scope_key == workspace_scope_key
                    )
                ):
                    _keep_latest(heap, item, limit=MAX_OPEN_LOOP_ITEMS)
        ordered = [
            value[3].content
            for value in sorted(heap)
        ]
        return _join_with_budget(ordered, char_limit, keep_tail=True)

    def append_memory_item(
        self,
        *,
        category: str,
        content: str,
        source: str = "manual",
        confidence: float = 1.0,
        status: str = "active",
        episode_type: str = "",
        scope_kind: str = "global",
        scope_key: str = "",
        evidence: tuple[MemoryEvidence, ...] = (),
        created_at: datetime,
    ) -> str:
        safe_category = _safe_category(category)
        normalized_content = validate_memory_item_content(content)
        if not normalized_content:
            raise ValueError("memory content must not be empty")
        if created_at.tzinfo is None or created_at.utcoffset() is None:
            raise ValueError("memory created_at must include a timezone")
        normalized_scope_kind = _safe_scope_kind(
            scope_kind,
            category=safe_category,
            scope_key=scope_key,
        )
        with self._lock:
            unique_created_at = created_at
            while True:
                memory_id = (
                    f"mem_{unique_created_at.strftime('%Y%m%d_%H%M%S_%f')}"
                )
                if not any(
                    self._item_path(candidate, memory_id).exists()
                    for candidate in MEMORY_CATEGORIES
                ):
                    break
                unique_created_at += timedelta(microseconds=1)
            path = self._item_path(safe_category, memory_id)
            metadata: dict[str, object] = {
                "id": memory_id,
                "category": safe_category,
                "status": _validated_memory_status(status),
                "source": source.strip() or "manual",
                "confidence": _bounded_confidence(confidence),
                "scope_kind": normalized_scope_kind,
                "scope_key": (
                    scope_key.strip()
                    if normalized_scope_kind == "workspace"
                    else ""
                ),
                "episode_type": _safe_episode_type(
                    episode_type
                    or _infer_episode_type(
                        category=safe_category,
                        source=source,
                        content=content,
                    )
                ),
                "evidence": [
                    item.to_dict()
                    for item in normalize_memory_evidence(evidence)
                ],
                "created_at": unique_created_at.isoformat(),
                "updated_at": unique_created_at.isoformat(),
            }
            self._write_memory_file(path, metadata, normalized_content)
            item = self._entry_for_path_locked(path, force_source=True)
            if item is None:
                self._entry_cache.pop(self._relative_item_path(path), None)
                raise OSError(f"Could not read written memory item: {path}")
            self._persist_entry_index_locked(path, item)
        return memory_id

    def archive_memory_item(self, memory_id: str) -> bool:
        return self.update_memory_item_status(memory_id, "archived")

    def confirm_memory_item(self, memory_id: str) -> bool:
        return self.update_memory_item_status(memory_id, "active")

    def update_memory_item_status(self, memory_id: str, status: str) -> bool:
        return self._update_memory_item(
            memory_id,
            status=_validated_memory_status(status),
        )

    def update_memory_item_content(
        self,
        memory_id: str,
        content: str,
        *,
        source: str,
        evidence: tuple[MemoryEvidence, ...],
        scope_kind: str | None = None,
        scope_key: str | None = None,
    ) -> bool:
        next_content = validate_memory_item_content(content)
        if not next_content:
            return False
        return self._update_memory_item(
            memory_id,
            content=next_content,
            source=source,
            evidence=evidence,
            scope_kind=scope_kind,
            scope_key=scope_key,
        )

    def _update_memory_item(
        self,
        memory_id: str,
        *,
        status: str | None = None,
        content: str | None = None,
        source: str | None = None,
        evidence: tuple[MemoryEvidence, ...] | None = None,
        scope_kind: str | None = None,
        scope_key: str | None = None,
    ) -> bool:
        target_id = memory_id.strip()
        if not _valid_memory_id(target_id):
            return False
        with self._lock:
            matches: list[tuple[Path, MemoryIndexEntry]] = []
            for category in MEMORY_CATEGORIES:
                path = self._item_path(category, target_id)
                if not path.is_file():
                    continue
                current = self._entry_for_path_locked(path)
                if current is not None:
                    matches.append((path, current))
            if len(matches) != 1:
                return False
            path, current = matches[0]
            metadata: dict[str, object] = {
                "id": current.id,
                "category": current.category,
                "status": current.status,
                "source": current.source,
                "confidence": current.confidence,
                "scope_kind": current.scope_kind,
                "scope_key": current.scope_key,
                "episode_type": current.episode_type,
                "evidence": [
                    item.to_dict()
                    for item in current.evidence
                ],
                "created_at": current.created_at,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            if status is not None:
                metadata["status"] = status
            if source is not None:
                metadata["source"] = source
            if evidence is not None:
                metadata["evidence"] = [
                    item.to_dict()
                    for item in normalize_memory_evidence(evidence)
                ]
            if scope_kind is not None:
                normalized_scope_kind = _safe_scope_kind(
                    scope_kind,
                    category=current.category,
                    scope_key=scope_key or "",
                )
                metadata["scope_kind"] = normalized_scope_kind
                metadata["scope_key"] = (
                    (scope_key or "").strip()
                    if normalized_scope_kind == "workspace"
                    else ""
                )
            self._write_memory_file(
                path,
                metadata,
                content if content is not None else current.content,
            )
            item = self._entry_for_path_locked(path, force_source=True)
            if item is None:
                self._entry_cache.pop(current.path, None)
                return False
            self._persist_entry_index_locked(path, item)
        return True

    def rebuild_index(self) -> int:
        count = 0
        with self._lock:
            self._entry_cache.clear()
            self._begin_source_scan_locked()
            for path in self._iter_memory_paths_locked():
                item = self._entry_for_path_locked(path, force_source=True)
                if item is None:
                    continue
                self._persist_entry_index_locked(path, item)
                count += 1
        return count

    def corruption_status(self) -> list[dict[str, object]]:
        with self._lock:
            self._begin_source_scan_locked()
            for _item in self._iter_entries_locked():
                pass
            return [
                issue.to_dict()
                for issue in self._memory_boundary_issues
            ]

    def latest_valid_created_at(self) -> datetime | None:
        latest: datetime | None = None
        with self._lock:
            for path in self._iter_memory_paths_locked():
                try:
                    stat = path.stat()
                except OSError:
                    continue
                if stat.st_size > MAX_MEMORY_ITEM_FILE_BYTES:
                    continue
                stamp = MemoryFileStamp(
                    path=self._relative_item_path(path),
                    size=stat.st_size,
                    modified_ns=stat.st_mtime_ns,
                )
                indexed = self._index.load_entry(stamp)
                created_at = (
                    indexed.created_at
                    if indexed is not None and _valid_index_entry(indexed)
                    else _memory_created_at_from_header(path)
                )
                if not created_at:
                    continue
                try:
                    candidate = datetime.fromisoformat(created_at)
                except ValueError:
                    continue
                if (
                    candidate.tzinfo is None
                    or candidate.utcoffset() is None
                ):
                    continue
                if latest is None or candidate > latest:
                    latest = candidate
        return latest

    def _begin_source_scan_locked(self) -> None:
        if (
            self._source_snapshot_depth > 0
            and self._source_snapshot_entries is not None
        ):
            return
        self._memory_boundary_issues = ()

    def _iter_entries_locked(self) -> Iterable[MemoryIndexEntry]:
        if self._source_snapshot_depth > 0:
            if self._source_snapshot_entries is None:
                self._source_snapshot_entries = tuple(
                    item
                    for path in self._iter_memory_paths_locked()
                    if (item := self._entry_for_path_locked(path)) is not None
                )
            yield from self._source_snapshot_entries
            return
        for path in self._iter_memory_paths_locked():
            item = self._entry_for_path_locked(path)
            if item is not None:
                yield item

    def _iter_memory_paths_locked(self) -> Iterable[Path]:
        if not self.items_dir.exists():
            return
        for category in sorted(MEMORY_CATEGORIES):
            category_dir = self.items_dir / category
            try:
                entries = os.scandir(category_dir)
            except OSError:
                continue
            with entries:
                for entry in entries:
                    try:
                        is_file = entry.is_file(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_file and entry.name.endswith(".md"):
                        yield Path(entry.path)

    def _entry_for_path_locked(
        self,
        path: Path,
        *,
        force_source: bool = False,
    ) -> MemoryIndexEntry | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        if stat.st_size > MAX_MEMORY_ITEM_FILE_BYTES:
            self._record_memory_boundary_issue_locked(
                StorageBoundaryIssue(
                    path=path,
                    reason_code="source_too_large",
                    observed_bytes=stat.st_size,
                    limit_bytes=MAX_MEMORY_ITEM_FILE_BYTES,
                )
            )
            return None
        stamp = MemoryFileStamp(
            path=self._relative_item_path(path),
            size=stat.st_size,
            modified_ns=stat.st_mtime_ns,
        )
        if not force_source:
            cached = self._entry_cache.get(stamp.path)
            if cached is not None and cached[0] == stamp:
                self._entry_cache.move_to_end(stamp.path)
                return cached[1]
            indexed = self._index.load_entry(stamp)
            if indexed is not None and _valid_index_entry(indexed):
                self._cache_entry_locked(stamp, indexed)
                return indexed
        item = self._read_memory_file(path)
        if item is None:
            return None
        entry = MemoryIndexEntry.from_dict(path=stamp.path, item=item)
        if not _valid_index_entry(entry):
            return None
        self._cache_entry_locked(stamp, entry)
        try:
            self._index.write_entry(stamp, entry)
        except OSError:
            pass
        return entry

    def _cache_entry_locked(
        self,
        stamp: MemoryFileStamp,
        entry: MemoryIndexEntry,
    ) -> None:
        self._entry_cache[stamp.path] = (stamp, entry)
        self._entry_cache.move_to_end(stamp.path)
        while len(self._entry_cache) > _ENTRY_CACHE_SIZE:
            self._entry_cache.popitem(last=False)

    def _persist_entry_index_locked(
        self,
        path: Path,
        entry: MemoryIndexEntry,
    ) -> None:
        self._source_snapshot_entries = None
        try:
            stat = path.stat()
            stamp = MemoryFileStamp(
                path=self._relative_item_path(path),
                size=stat.st_size,
                modified_ns=stat.st_mtime_ns,
            )
            self._cache_entry_locked(stamp, entry)
            self._index.write_entry(stamp, entry)
        except OSError:
            pass

    def _item_path(self, category: str, memory_id: str) -> Path:
        return self.items_dir / category / f"{memory_id}.md"

    def _relative_item_path(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _record_memory_boundary_issue_locked(
        self,
        issue: StorageBoundaryIssue,
    ) -> None:
        by_key = {
            (item.path, item.reason_code): item
            for item in self._memory_boundary_issues
        }
        by_key[(issue.path, issue.reason_code)] = issue
        self._memory_boundary_issues = tuple(
            by_key[key]
            for key in sorted(
                by_key,
                key=lambda item: (str(item[0]), item[1]),
            )
        )

    def _ensure_memory_write_fits_locked(
        self,
        *,
        path: Path,
        payload: bytes,
    ) -> None:
        try:
            ensure_payload_within_boundary(
                path,
                payload,
                max_bytes=MAX_MEMORY_ITEM_FILE_BYTES,
            )
        except StorageBoundaryError as exc:
            raise MemorySourceStorageLimitError(
                "Markdown memory write would exceed its per-item boundary."
            ) from exc

    def _read_memory_file(self, path: Path) -> dict[str, Any] | None:
        try:
            content_bytes = read_bounded_bytes(
                path,
                max_bytes=MAX_MEMORY_ITEM_FILE_BYTES,
            )
            text = (
                content_bytes.decode("utf-8")
                .replace("\r\n", "\n")
                .replace("\r", "\n")
            )
        except StorageBoundaryError as exc:
            self._record_memory_boundary_issue_locked(exc.issue)
            return None
        except (OSError, UnicodeDecodeError):
            return None
        first_line, separator, content = text.partition("\n")
        if (
            not separator
            or not first_line.startswith(MEMORY_HEADER_PREFIX)
            or not first_line.endswith(MEMORY_HEADER_SUFFIX)
        ):
            return None
        raw = _decode_memory_header(first_line)
        if raw is None:
            return None
        memory_id = str(raw.get("id") or "").strip()
        category = str(raw.get("category") or "").strip().lower()
        if category not in MEMORY_CATEGORIES:
            return None
        if (
            not _valid_memory_id(memory_id)
            or path.stem != memory_id
            or path.parent.name != category
        ):
            return None
        try:
            scope_kind = _read_scope_kind(
                raw.get("scope_kind"),
                category=category,
                scope_key=raw.get("scope_key"),
            )
        except ValueError:
            return None
        normalized_status = _read_memory_status(raw.get("status"))
        normalized_content = content.strip()
        created_at = str(raw.get("created_at") or "").strip()
        updated_at = str(raw.get("updated_at") or "").strip()
        if (
            not normalized_content
            or not _valid_memory_timestamp(created_at)
            or not _valid_memory_timestamp(updated_at)
            or (
                _valid_memory_timestamp(created_at)
                and _valid_memory_timestamp(updated_at)
                and datetime.fromisoformat(updated_at)
                < datetime.fromisoformat(created_at)
            )
        ):
            normalized_status = "invalid"
        return {
            "id": memory_id,
            "category": category,
            "status": normalized_status,
            "source": str(raw.get("source") or "manual"),
            "confidence": str(
                _bounded_confidence(
                    raw.get("confidence")
                    if raw.get("confidence") is not None
                    else 1.0
                )
            ),
            "scope_kind": scope_kind,
            "scope_key": str(raw.get("scope_key") or "").strip(),
            "episode_type": _safe_episode_type(
                str(raw.get("episode_type") or "")
            ),
            "evidence": [
                item.to_dict()
                for item in normalize_memory_evidence(raw.get("evidence"))
            ],
            "created_at": created_at,
            "updated_at": updated_at,
            "content": normalized_content,
        }

    def _write_memory_file(
        self,
        path: Path,
        metadata: dict[str, object],
        content: str,
    ) -> None:
        header = json.dumps(
            metadata,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        payload = (
            f"{MEMORY_HEADER_PREFIX}{header}{MEMORY_HEADER_SUFFIX}\n\n"
            f"{content.strip()}\n"
        )
        encoded = payload.encode("utf-8")
        self._ensure_memory_write_fits_locked(path=path, payload=encoded)
        path.parent.mkdir(parents=True, exist_ok=True)
        journal_replace(
            path,
            reader=lambda target: read_bounded_bytes(
                target,
                max_bytes=MAX_MEMORY_ITEM_FILE_BYTES,
            ),
        )
        on_rollback(self.invalidate_caches)
        self._entry_cache.pop(self._relative_item_path(path), None)
        atomic_write_text(path, payload)


def _public_memory_item(item: MemoryIndexEntry) -> dict[str, object]:
    result: dict[str, object] = {
        "id": item.id,
        "category": item.category,
        "status": item.status,
        "source": item.source,
        "confidence": item.confidence,
        "scope_kind": item.scope_kind,
        "scope_key": item.scope_key,
        "content": item.content,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        "evidence": [
            evidence.to_dict()
            for evidence in item.evidence
        ],
    }
    if item.episode_type:
        result["episode_type"] = item.episode_type
    return result


def _entry_sort_key(item: MemoryIndexEntry) -> tuple[float, str, str]:
    try:
        timestamp = datetime.fromisoformat(item.created_at).timestamp()
    except ValueError:
        timestamp = 0.0
    return (
        timestamp,
        item.id,
        item.path,
    )


def _keep_latest(
    heap: list[tuple[float, str, str, MemoryIndexEntry]],
    item: MemoryIndexEntry,
    *,
    limit: int,
) -> None:
    candidate = (*_entry_sort_key(item), item)
    if len(heap) < limit:
        heapq.heappush(heap, candidate)
    elif candidate[:3] > heap[0][:3]:
        heapq.heapreplace(heap, candidate)


def _join_with_budget(
    values: list[str],
    char_limit: int,
    *,
    keep_tail: bool = False,
) -> str:
    if char_limit <= 0:
        return ""
    source = list(reversed(values)) if keep_tail else values

    def build(budget: int) -> tuple[str, bool]:
        selected: list[str] = []
        used = 0
        consumed = 0
        separator_size = len(MEMORY_ENTRY_SEPARATOR)
        non_empty = [value.strip() for value in source if value.strip()]
        for value in non_empty:
            separator = separator_size if selected else 0
            remaining = budget - used - separator
            if remaining <= 0:
                break
            content = value
            complete_item = len(content) <= remaining
            if not complete_item:
                content = (
                    content[-remaining:].lstrip()
                    if keep_tail
                    else content[:remaining].rstrip()
                )
            if not content:
                break
            selected.append(content)
            used += separator + len(content)
            if not complete_item:
                break
            consumed += 1
        complete = consumed == len(non_empty)
        if keep_tail:
            selected.reverse()
        return MEMORY_ENTRY_SEPARATOR.join(selected), complete

    text, complete = build(char_limit)
    if complete:
        return text
    body_budget = max(0, char_limit - len(_CONTEXT_TRUNCATION_MARKER))
    body, _complete = build(body_budget)
    return (
        _CONTEXT_TRUNCATION_MARKER + body
        if keep_tail
        else body + _CONTEXT_TRUNCATION_MARKER
    )[:char_limit]


def _valid_index_entry(item: MemoryIndexEntry) -> bool:
    structurally_valid = (
        _valid_memory_id(item.id)
        and item.category in MEMORY_CATEGORIES
        and item.status in MEMORY_STATUSES
        and item.scope_kind in MEMORY_SCOPE_KINDS
        and (
            (item.scope_kind == "global" and not item.scope_key)
            or (
                item.scope_kind == "workspace"
                and bool(item.scope_key)
            )
        )
        and (
            item.category in {"instruction", "episode"}
            or item.scope_kind == "global"
        )
        and item.episode_type in EPISODE_TYPES | {""}
        and item.path == f"items/{item.category}/{item.id}.md"
        and _valid_confidence(item.confidence)
    )
    if not structurally_valid:
        return False
    if item.status == "invalid":
        return True
    return (
        _valid_memory_timestamp(item.created_at)
        and _valid_memory_timestamp(item.updated_at)
        and bool(item.content)
    )


def _bounded_confidence(value: object) -> float:
    if not isinstance(value, (int, float, str)):
        return 0.0
    try:
        number = float(value)
    except ValueError:
        return 0.0
    if not math.isfinite(number):
        return 0.0
    return min(1.0, max(0.0, number))


def _valid_confidence(value: str) -> bool:
    try:
        number = float(value)
    except ValueError:
        return False
    return math.isfinite(number) and 0.0 <= number <= 1.0


def _valid_memory_id(value: str) -> bool:
    return re.fullmatch(r"mem_[A-Za-z0-9_-]+", value) is not None


def _safe_category(category: str) -> str:
    value = category.strip().lower()
    if value not in MEMORY_CATEGORIES:
        raise ValueError(f"unsupported memory category: {category}")
    return value


def _validated_memory_status(status: str) -> str:
    value = status.strip().lower()
    if value not in {"active", "pending", "archived"}:
        raise ValueError(f"unsupported memory status: {status}")
    return value


def _read_memory_status(status: object) -> str:
    value = str(status or "").strip().lower()
    return (
        value
        if value in {"active", "pending", "archived"}
        else "invalid"
    )


def _valid_memory_timestamp(value: str) -> bool:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def _memory_created_at_from_header(path: Path) -> str:
    try:
        with path.open("rb") as source:
            raw_line = source.readline(MAX_MEMORY_ITEM_FILE_BYTES + 1)
    except OSError:
        return ""
    if len(raw_line) > MAX_MEMORY_ITEM_FILE_BYTES:
        return ""
    try:
        first_line = raw_line.decode("utf-8").rstrip("\r\n")
    except UnicodeDecodeError:
        return ""
    raw = _decode_memory_header(first_line)
    return str((raw or {}).get("created_at") or "").strip()


def _decode_memory_header(first_line: str) -> dict[str, Any] | None:
    if (
        not first_line.startswith(MEMORY_HEADER_PREFIX)
        or not first_line.endswith(MEMORY_HEADER_SUFFIX)
    ):
        return None
    try:
        raw = strict_json_loads(
            first_line[
                len(MEMORY_HEADER_PREFIX) : -len(MEMORY_HEADER_SUFFIX)
            ]
        )
    except (JsonDocumentError, TypeError):
        return None
    return raw if isinstance(raw, dict) else None


def _safe_episode_type(value: str) -> str:
    normalized = value.strip().lower()
    return normalized if normalized in EPISODE_TYPES else ""


def _safe_scope_kind(
    value: str,
    *,
    category: str,
    scope_key: str,
) -> str:
    normalized = value.strip().lower()
    if normalized not in MEMORY_SCOPE_KINDS:
        raise ValueError(f"unsupported memory scope: {value}")
    if category not in {"instruction", "episode"} and normalized != "global":
        raise ValueError(f"{category} memory must be global")
    if normalized == "workspace" and not scope_key.strip():
        raise ValueError("workspace memory requires scope_key")
    return normalized


def _read_scope_kind(
    value: object,
    *,
    category: str,
    scope_key: object,
) -> str:
    normalized = str(value or "").strip().lower()
    key = str(scope_key or "").strip()
    if normalized not in MEMORY_SCOPE_KINDS:
        raise ValueError("memory v3 scope metadata is required")
    if normalized == "workspace" and (
        category not in {"instruction", "episode"}
        or not key
    ):
        raise ValueError("invalid workspace memory scope")
    if normalized == "global" and key:
        raise ValueError("global memory cannot have scope_key")
    return normalized


def _infer_episode_type(
    *,
    category: str,
    source: str,
    content: str,
) -> str:
    del source, content
    if category == "episode":
        return "shared_experience"
    return ""
