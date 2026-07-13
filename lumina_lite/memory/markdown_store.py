from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from lumina_lite.companion.context import CompanionContext
from lumina_lite.memory.evidence import MemoryEvidence, normalize_memory_evidence
from lumina_lite.memory.indexer import (
    MarkdownMemoryIndex,
    MemoryFileStamp,
    MemoryIndexEntry,
)

MEMORY_HEADER_PREFIX = "<!-- lumina-memory: "
MEMORY_HEADER_SUFFIX = " -->"
MEMORY_ENTRY_SEPARATOR = "\n\n---\n\n"
MEMORY_CATEGORIES = {"profile", "relationship", "preference", "instruction", "character", "episode"}
MEMORY_STATUSES = {"active", "pending", "archived"}
EPISODE_TYPES = {"common_experience"}


@dataclass(frozen=True)
class MarkdownMemorySnapshot:
    """Immutable parsed view backed by a fingerprint of the Markdown sources."""

    source_files: tuple[MemoryFileStamp, ...]
    items: tuple[MemoryIndexEntry, ...]


class MarkdownMemoryStore:
    """Thread-safe Markdown memory store with one atomic file per memory item."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.items_dir = self.root / "items"
        self.history_dir = self.root / "history"
        self.index_dir = self.root / "index"
        self.audit_dir = self.root / "audit"
        self.audit_path = self.audit_dir / "memory_operations.jsonl"
        self._lock = threading.RLock()
        self._index = MarkdownMemoryIndex(self.root)
        self._snapshot: MarkdownMemorySnapshot | None = None
        self._history_source_stamp: tuple[tuple[str, int, int], ...] = ()
        self._history_turns: tuple[dict[str, Any], ...] = ()

    def ensure_initialized(self) -> None:
        with self._lock:
            self.items_dir.mkdir(parents=True, exist_ok=True)
            self.history_dir.mkdir(parents=True, exist_ok=True)
            self.index_dir.mkdir(parents=True, exist_ok=True)
            self.audit_dir.mkdir(parents=True, exist_ok=True)

    def append_memory_audit(self, record: dict[str, object]) -> None:
        with self._lock:
            self.audit_dir.mkdir(parents=True, exist_ok=True)
            with self.audit_path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
                handle.flush()
                os.fsync(handle.fileno())

    def list_memory_audit(self) -> list[dict[str, object]]:
        try:
            lines = self.audit_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        records: list[dict[str, object]] = []
        for line in lines:
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                records.append(value)
        return records

    def read_snapshot(self) -> MarkdownMemorySnapshot:
        """Return one reusable item view, refreshing only when Markdown sources changed."""

        with self._lock:
            return self._read_snapshot_locked()

    def read_stable_sections(
        self,
        *,
        snapshot: MarkdownMemorySnapshot | None = None,
    ) -> dict[str, str]:
        grouped: dict[str, list[str]] = {
            "profile": [],
            "relationship": [],
            "preferences": [],
            "instructions": [],
            "character": [],
        }
        key_for_category = {
            "profile": "profile",
            "relationship": "relationship",
            "preference": "preferences",
            "instruction": "instructions",
            "character": "character",
        }
        current = snapshot or self.read_snapshot()
        for item in current.items:
            if item.status != "active":
                continue
            target = key_for_category.get(item.category)
            if target:
                grouped[target].append(item.content)
        return {key: MEMORY_ENTRY_SEPARATOR.join(values) for key, values in grouped.items()}

    def list_memory_items(
        self,
        *,
        include_archived: bool = False,
        snapshot: MarkdownMemorySnapshot | None = None,
    ) -> list[dict[str, str]]:
        items = (snapshot or self.read_snapshot()).items
        if not include_archived:
            items = tuple(item for item in items if item.status == "active")
        return [_public_memory_item(item) for item in items]

    def list_history_turns(
        self,
        limit: int,
        *,
        before: str | None = None,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        with self._lock:
            turns = [
                item
                for item in self._read_history_turns_locked()
                if before is None or _is_before(item.get("time"), before)
            ]
        return turns[-limit:]

    def list_history_dates(self) -> list[str]:
        dates: set[str] = set()
        with self._lock:
            for item in self._read_history_turns_locked():
                local_day = _local_history_day(item.get("time"))
                if local_day:
                    dates.add(local_day)
        return sorted(dates, reverse=True)

    def list_history_turns_for_date(self, day: str) -> list[dict[str, Any]]:
        try:
            target = date.fromisoformat(day).isoformat()
        except ValueError:
            return []
        turns: list[dict[str, Any]] = []
        with self._lock:
            turns.extend(
                item
                for item in self._read_history_turns_locked()
                if _local_history_day(item.get("time")) == target
            )
        return sorted(turns, key=lambda item: str(item.get("time") or ""))

    def list_history_turns_after(
        self,
        turn_id: str,
        *,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            turns = list(self._read_history_turns_locked())
        cursor = turn_id.strip()
        start = 0
        if cursor:
            for index, item in enumerate(turns):
                if str(item.get("id") or "") == cursor:
                    start = index + 1
                    break
        pending = turns[start:]
        return pending if limit is None else pending[: max(0, limit)]

    def clear_history(self) -> int:
        """Atomically empty conversation logs while preserving long-term memory files."""
        cleared_turns = 0
        with self._lock:
            self.history_dir.mkdir(parents=True, exist_ok=True)
            for path in self.history_dir.glob("*.jsonl"):
                cleared_turns += sum(1 for _item in _read_history_file(path))
                temporary = path.with_suffix(path.suffix + ".clear.tmp")
                temporary.write_text("", encoding="utf-8", newline="\n")
                os.replace(temporary, path)
            self._invalidate_history_cache_locked()
        return cleared_turns

    def search_episodes(
        self,
        query: str,
        limit: int = 5,
        *,
        snapshot: MarkdownMemorySnapshot | None = None,
    ) -> str:
        terms = _search_terms(query)
        if not terms or limit <= 0:
            return ""
        matches: list[tuple[int, str, str]] = []
        for item in (snapshot or self.read_snapshot()).items:
            if item.status != "active":
                continue
            if item.category != "episode":
                continue
            searchable = item.content.casefold()
            score = sum(1 for term in terms if term in searchable)
            if score:
                matches.append((score, item.created_at, item.content))
        matches.sort(key=lambda match: (match[0], match[1]), reverse=True)
        return MEMORY_ENTRY_SEPARATOR.join(content for _, _, content in matches[:limit])

    def search_history_turns(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        terms = _search_terms(query)
        if not terms or limit <= 0:
            return []
        matches: list[tuple[int, str, dict[str, Any]]] = []
        with self._lock:
            for item in self._read_history_turns_locked():
                searchable = (
                    str(item.get("user_message") or "")
                    + "\n"
                    + str(item.get("assistant_message") or "")
                ).casefold()
                score = sum(1 for term in terms if term in searchable)
                if score:
                    matches.append((score, str(item.get("time") or ""), item))
        matches.sort(key=lambda match: (match[0], match[1]), reverse=True)
        selected = [item for _, _, item in matches[:limit]]
        return sorted(selected, key=lambda item: str(item.get("time") or ""))

    def read_recent_episodes(
        self,
        limit: int = 3,
        *,
        snapshot: MarkdownMemorySnapshot | None = None,
    ) -> str:
        if limit <= 0:
            return ""
        episodes = [
            item.content
            for item in (snapshot or self.read_snapshot()).items
            if item.status == "active" and item.category == "episode"
        ]
        return MEMORY_ENTRY_SEPARATOR.join(episodes[-limit:])

    def append_history_turn(
        self,
        *,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
        created_at: datetime,
        role_metadata: dict[str, object] | None = None,
    ) -> str:
        day = created_at.strftime("%Y-%m-%d")
        turn_id = context.turn_id.strip() or f"turn_{created_at.strftime('%Y%m%d_%H%M%S_%f')}"
        path = self.history_dir / f"{day}.jsonl"
        entry = {
            "id": turn_id,
            "time": created_at.isoformat(),
            "user_id": context.user_id,
            "character_id": context.character_id,
            "session_id": context.session_id,
            "trace_id": context.trace_id,
            "parent_trace_id": context.parent_trace_id,
            "user_message": user_message,
            "assistant_message": assistant_message,
            **(dict(role_metadata) if role_metadata else {}),
        }
        with self._lock:
            self.history_dir.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            self._invalidate_history_cache_locked()
        return turn_id

    def _read_history_turns_locked(self) -> tuple[dict[str, Any], ...]:
        stamp: list[tuple[str, int, int]] = []
        paths = sorted(self.history_dir.glob("*.jsonl"))
        for path in paths:
            try:
                stat = path.stat()
            except OSError:
                continue
            stamp.append((path.name, stat.st_mtime_ns, stat.st_size))
        source_stamp = tuple(stamp)
        if source_stamp != self._history_source_stamp:
            self._history_turns = tuple(
                item
                for path in paths
                for item in _read_history_file(path)
            )
            self._history_source_stamp = source_stamp
        return self._history_turns

    def _invalidate_history_cache_locked(self) -> None:
        self._history_source_stamp = ()
        self._history_turns = ()

    def append_memory_item(
        self,
        *,
        category: str,
        content: str,
        source: str = "manual",
        confidence: float = 1.0,
        status: str = "active",
        episode_type: str = "",
        evidence: tuple[MemoryEvidence, ...] = (),
        created_at: datetime,
    ) -> str:
        safe_category = _safe_category(category)
        with self._lock:
            snapshot = self._read_snapshot_locked()
            unique_created_at = created_at
            while True:
                memory_id = f"mem_{unique_created_at.strftime('%Y%m%d_%H%M%S_%f')}"
                path = self._item_path(safe_category, memory_id)
                if not path.exists():
                    break
                unique_created_at += timedelta(microseconds=1)
            metadata: dict[str, object] = {
                "id": memory_id,
                "category": safe_category,
                "status": _safe_memory_status(status),
                "source": source.strip() or "manual",
                "confidence": min(1.0, max(0.0, float(confidence))),
                "episode_type": _safe_episode_type(
                    episode_type
                    or _infer_episode_type(category=safe_category, source=source, content=content)
                ),
                "evidence": [item.to_dict() for item in normalize_memory_evidence(evidence)],
                "created_at": unique_created_at.isoformat(),
            }
            self._write_memory_file(path, metadata, content)
            item = self._read_memory_file(path)
            if item is None:
                self._snapshot = None
                raise OSError(f"Could not read written memory item: {path}")
            self._update_snapshot_after_write_locked(
                previous=snapshot,
                entry=MemoryIndexEntry.from_dict(path=self._relative_item_path(path), item=item),
            )
        return memory_id

    def archive_memory_item(self, memory_id: str) -> bool:
        return self.update_memory_item_status(memory_id, "archived")

    def confirm_memory_item(self, memory_id: str) -> bool:
        return self.update_memory_item_status(memory_id, "active")

    def update_memory_item_status(self, memory_id: str, status: str) -> bool:
        return self._update_memory_item(memory_id, status=_safe_memory_status(status))

    def update_memory_item_content(
        self,
        memory_id: str,
        content: str,
        *,
        evidence: tuple[MemoryEvidence, ...],
    ) -> bool:
        next_content = content.strip()
        if not next_content:
            return False
        return self._update_memory_item(
            memory_id,
            content=next_content,
            evidence=evidence,
        )

    def _update_memory_item(
        self,
        memory_id: str,
        *,
        status: str | None = None,
        content: str | None = None,
        evidence: tuple[MemoryEvidence, ...] | None = None,
    ) -> bool:
        target_id = memory_id.strip()
        if not _valid_memory_id(target_id):
            return False
        with self._lock:
            snapshot = self._read_snapshot_locked()
            matches = [item for item in snapshot.items if item.id == target_id]
            if len(matches) != 1:
                return False
            current = matches[0]
            path = self.root / current.path
            metadata: dict[str, object] = {
                "id": current.id,
                "category": current.category,
                "status": current.status,
                "source": current.source,
                "confidence": current.confidence,
                "episode_type": current.episode_type,
                "evidence": [item.to_dict() for item in current.evidence],
                "created_at": current.created_at,
            }
            if status is not None:
                metadata["status"] = status
            if evidence is not None:
                metadata["evidence"] = [item.to_dict() for item in normalize_memory_evidence(evidence)]
            self._write_memory_file(path, metadata, content if content is not None else current.content)
            item = self._read_memory_file(path)
            if item is None:
                self._snapshot = None
                return False
            self._update_snapshot_after_write_locked(
                previous=snapshot,
                entry=MemoryIndexEntry.from_dict(path=current.path, item=item),
            )
        return True

    def rebuild_index(self) -> int:
        """Force a source parse and atomically replace the disposable index."""

        with self._lock:
            source_files = self._memory_file_stamps()
            snapshot = self._snapshot_from_markdown_locked(source_files)
            self._index.write(snapshot.source_files, snapshot.items)
            self._snapshot = snapshot
            return len(snapshot.items)

    def _item_path(self, category: str, memory_id: str) -> Path:
        return self.items_dir / category / f"{memory_id}.md"

    def _read_snapshot_locked(self) -> MarkdownMemorySnapshot:
        source_files = self._memory_file_stamps()
        if self._snapshot is not None and self._snapshot.source_files == source_files:
            return self._snapshot
        indexed_items = self._index.load(source_files)
        if indexed_items is not None and all(_valid_index_entry(item) for item in indexed_items):
            snapshot = MarkdownMemorySnapshot(source_files=source_files, items=indexed_items)
            self._snapshot = snapshot
            return snapshot
        snapshot = self._snapshot_from_markdown_locked(source_files)
        self._snapshot = snapshot
        self._persist_snapshot_locked(snapshot)
        return snapshot

    def _snapshot_from_markdown_locked(
        self,
        source_files: tuple[MemoryFileStamp, ...],
    ) -> MarkdownMemorySnapshot:
        entries: list[MemoryIndexEntry] = []
        for stamp in source_files:
            path = self.root / stamp.path
            item = self._read_memory_file(path)
            if item is not None:
                entries.append(MemoryIndexEntry.from_dict(path=stamp.path, item=item))
        entries.sort(key=lambda item: (item.created_at, item.id))
        return MarkdownMemorySnapshot(source_files=source_files, items=tuple(entries))

    def _update_snapshot_after_write_locked(
        self,
        *,
        previous: MarkdownMemorySnapshot,
        entry: MemoryIndexEntry,
    ) -> None:
        source_files = self._memory_file_stamps()
        previous_other = {
            stamp.path: stamp
            for stamp in previous.source_files
            if stamp.path != entry.path
        }
        current_other = {
            stamp.path: stamp
            for stamp in source_files
            if stamp.path != entry.path
        }
        if previous_other != current_other:
            snapshot = self._snapshot_from_markdown_locked(source_files)
        else:
            items = [item for item in previous.items if item.path != entry.path]
            items.append(entry)
            items.sort(key=lambda item: (item.created_at, item.id))
            snapshot = MarkdownMemorySnapshot(source_files=source_files, items=tuple(items))
        self._snapshot = snapshot
        self._persist_snapshot_locked(snapshot)

    def _persist_snapshot_locked(self, snapshot: MarkdownMemorySnapshot) -> None:
        try:
            self._index.write(snapshot.source_files, snapshot.items)
        except OSError:
            # The Markdown write already succeeded; a disposable cache must not
            # turn that durable source write into a reported failure.
            pass

    def _relative_item_path(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _memory_file_stamps(self) -> tuple[MemoryFileStamp, ...]:
        stamps: list[MemoryFileStamp] = []
        for path in self._memory_files():
            try:
                stat = path.stat()
            except OSError:
                continue
            stamps.append(
                MemoryFileStamp(
                    path=self._relative_item_path(path),
                    size=stat.st_size,
                    modified_ns=stat.st_mtime_ns,
                )
            )
        return tuple(stamps)

    def _memory_files(self) -> list[Path]:
        if not self.items_dir.exists():
            return []
        return sorted(self.items_dir.glob("*/*.md"))

    def _read_memory_file(self, path: Path) -> dict[str, Any] | None:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return None
        first_line, separator, content = text.partition("\n")
        if not separator or not first_line.startswith(MEMORY_HEADER_PREFIX) or not first_line.endswith(MEMORY_HEADER_SUFFIX):
            return None
        try:
            raw = json.loads(first_line[len(MEMORY_HEADER_PREFIX) : -len(MEMORY_HEADER_SUFFIX)])
        except (json.JSONDecodeError, TypeError):
            return None
        if not isinstance(raw, dict):
            return None
        memory_id = str(raw.get("id") or "").strip()
        category = _safe_category(str(raw.get("category") or ""))
        if not _valid_memory_id(memory_id) or path.stem != memory_id or path.parent.name != category:
            return None
        return {
            "id": memory_id,
            "category": category,
            "status": _safe_memory_status(str(raw.get("status") or "")),
            "source": str(raw.get("source") or "manual"),
            "confidence": str(raw.get("confidence") if raw.get("confidence") is not None else 1.0),
            "episode_type": _safe_episode_type(str(raw.get("episode_type") or "")),
            "evidence": [item.to_dict() for item in normalize_memory_evidence(raw.get("evidence"))],
            "created_at": str(raw.get("created_at") or ""),
            "content": content.strip(),
        }

    def _write_memory_file(self, path: Path, metadata: dict[str, object], content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        header = json.dumps(metadata, ensure_ascii=False, separators=(",", ":"))
        payload = f"{MEMORY_HEADER_PREFIX}{header}{MEMORY_HEADER_SUFFIX}\n\n{content.strip()}\n"
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(payload, encoding="utf-8", newline="\n")
        os.replace(temporary, path)


def _search_terms(query: str) -> set[str]:
    normalized = query.casefold()
    terms = {token for token in re.findall(r"[a-z0-9_][a-z0-9_.-]+", normalized) if len(token) >= 2}
    for run in re.findall(r"[\u3400-\u9fff]+", normalized):
        if len(run) <= 2:
            terms.add(run)
        else:
            terms.add(run)
            terms.update(run[index : index + 2] for index in range(len(run) - 1))
    return terms


def _public_memory_item(item: MemoryIndexEntry) -> dict[str, str]:
    result = {
        "id": item.id,
        "category": item.category,
        "status": item.status,
        "source": item.source,
        "content": item.content,
    }
    if item.episode_type:
        result["episode_type"] = item.episode_type
    return result


def _valid_index_entry(item: MemoryIndexEntry) -> bool:
    return (
        _valid_memory_id(item.id)
        and item.category in MEMORY_CATEGORIES
        and item.status in MEMORY_STATUSES
        and item.episode_type in EPISODE_TYPES | {""}
        and item.path == f"items/{item.category}/{item.id}.md"
    )


def _valid_memory_id(value: str) -> bool:
    return re.fullmatch(r"mem_[A-Za-z0-9_-]+", value) is not None


def _safe_category(category: str) -> str:
    value = category.strip().lower()
    return value if value in MEMORY_CATEGORIES else "episode"


def _safe_memory_status(status: str) -> str:
    value = status.strip().lower()
    return value if value in MEMORY_STATUSES else "active"


def _safe_episode_type(value: str) -> str:
    normalized = value.strip().lower()
    return normalized if normalized in EPISODE_TYPES else ""


def _infer_episode_type(*, category: str, source: str, content: str) -> str:
    del source, content
    if category == "episode":
        return "common_experience"
    return ""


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


def _read_history_file(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    items: list[dict[str, Any]] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            items.append(item)
    return items
