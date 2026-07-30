from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from lumina_lite.atomic_io import atomic_write_text
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads
from lumina_lite.memory.evidence import MemoryEvidence, normalize_memory_evidence
from lumina_lite.memory.storage_boundaries import (
    MAX_MEMORY_INDEX_ENTRY_FILE_BYTES,
    StorageBoundaryError,
    ensure_payload_within_boundary,
    read_bounded_bytes,
)

MEMORY_INDEX_VERSION = 4


@dataclass(frozen=True)
class MemoryFileStamp:
    """Stat fingerprint proving which Markdown source produced one index entry."""

    path: str
    size: int
    modified_ns: int


@dataclass(frozen=True)
class MemoryIndexEntry:
    """Parsed view of one Markdown item stored in a disposable per-item index."""

    path: str
    id: str
    category: str
    status: str
    source: str
    confidence: str
    scope_kind: str
    scope_key: str
    episode_type: str
    evidence: tuple[MemoryEvidence, ...]
    created_at: str
    updated_at: str
    content: str

    @classmethod
    def from_dict(cls, *, path: str, item: dict[str, Any]) -> MemoryIndexEntry:
        return cls(
            path=path,
            id=item["id"],
            category=item["category"],
            status=item["status"],
            source=item["source"],
            confidence=item["confidence"],
            scope_kind=item["scope_kind"],
            scope_key=item["scope_key"],
            episode_type=item["episode_type"],
            evidence=normalize_memory_evidence(item.get("evidence")),
            created_at=item["created_at"],
            updated_at=item["updated_at"],
            content=item["content"],
        )


class MarkdownMemoryIndex:
    """Independent derived records; never a collection-wide snapshot."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.index_dir = self.root / "index" / "items"

    def ensure_initialized(self) -> None:
        self.index_dir.mkdir(parents=True, exist_ok=True)

    def load_entry(
        self,
        source_stamp: MemoryFileStamp,
    ) -> MemoryIndexEntry | None:
        index_path = self._entry_path(source_stamp.path)
        try:
            content = read_bounded_bytes(
                index_path,
                max_bytes=MAX_MEMORY_INDEX_ENTRY_FILE_BYTES,
            )
            payload = strict_json_loads(content.decode("utf-8"))
        except (
            OSError,
            UnicodeDecodeError,
            JsonDocumentError,
            StorageBoundaryError,
        ):
            return None
        if (
            not isinstance(payload, dict)
            or payload.get("version") != MEMORY_INDEX_VERSION
            or payload.get("source") != "markdown"
            or payload.get("source_file") != asdict(source_stamp)
        ):
            return None
        entry = _index_entry(payload.get("item"))
        if entry is None or entry.path != source_stamp.path:
            return None
        return entry

    def write_entry(
        self,
        source_stamp: MemoryFileStamp,
        entry: MemoryIndexEntry,
    ) -> None:
        if entry.path != source_stamp.path:
            raise ValueError("index entry path does not match its Markdown source")
        index_path = self._entry_path(source_stamp.path)
        index_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": MEMORY_INDEX_VERSION,
            "source": "markdown",
            "source_file": asdict(source_stamp),
            "item": asdict(entry),
        }
        content = (
            json.dumps(payload, ensure_ascii=False, indent=2, default=str).rstrip()
            + "\n"
        )
        encoded = content.encode("utf-8")
        try:
            ensure_payload_within_boundary(
                index_path,
                encoded,
                max_bytes=MAX_MEMORY_INDEX_ENTRY_FILE_BYTES,
            )
        except StorageBoundaryError:
            # The Markdown source remains authoritative. An unusually large
            # derived record may simply be parsed directly on future reads.
            return
        atomic_write_text(index_path, content)

    def _entry_path(self, source_path: str) -> Path:
        path = Path(source_path)
        if (
            len(path.parts) != 3
            or path.parts[0] != "items"
            or path.suffix != ".md"
        ):
            raise ValueError(f"invalid Markdown memory source path: {source_path}")
        return self.index_dir / path.parts[1] / f"{path.stem}.json"

def _index_entry(value: Any) -> MemoryIndexEntry | None:
    if not isinstance(value, dict):
        return None
    fields = (
        "path",
        "id",
        "category",
        "status",
        "source",
        "confidence",
        "scope_kind",
        "scope_key",
        "episode_type",
        "created_at",
        "updated_at",
        "content",
    )
    if set(value) != {*fields, "evidence"}:
        return None
    if any(not isinstance(value.get(field), str) for field in fields):
        return None
    return MemoryIndexEntry(
        **{field: value[field] for field in fields},
        evidence=normalize_memory_evidence(value.get("evidence")),
    )
