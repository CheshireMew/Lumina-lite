from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from lumina_lite.memory.evidence import MemoryEvidence, normalize_memory_evidence

MEMORY_INDEX_VERSION = 2


@dataclass(frozen=True)
class MemoryFileStamp:
    """Cheap source fingerprint used to prove that a derived index is current."""

    path: str
    size: int
    modified_ns: int


@dataclass(frozen=True)
class MemoryIndexEntry:
    """Parsed view of one Markdown item stored in the derived index."""

    path: str
    id: str
    category: str
    status: str
    source: str
    confidence: str
    episode_type: str
    evidence: tuple[MemoryEvidence, ...]
    created_at: str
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
            episode_type=item["episode_type"],
            evidence=normalize_memory_evidence(item.get("evidence")),
            created_at=item["created_at"],
            content=item["content"],
        )

class MarkdownMemoryIndex:
    """Persistent, disposable snapshot derived exclusively from Markdown files."""

    def __init__(self, root: str | Path) -> None:
        self.index_path = Path(root) / "index" / "memory_index.json"

    def load(self, source_files: tuple[MemoryFileStamp, ...]) -> tuple[MemoryIndexEntry, ...] | None:
        try:
            payload = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if (
            not isinstance(payload, dict)
            or payload.get("version") != MEMORY_INDEX_VERSION
            or payload.get("source") != "markdown"
        ):
            return None
        raw_sources = payload.get("source_files")
        if raw_sources != [asdict(stamp) for stamp in source_files]:
            return None
        raw_items = payload.get("items")
        if not isinstance(raw_items, list):
            return None
        expected_paths = {stamp.path for stamp in source_files}
        entries: list[MemoryIndexEntry] = []
        for raw_item in raw_items:
            entry = _index_entry(raw_item)
            if entry is None or entry.path not in expected_paths:
                return None
            entries.append(entry)
        if {entry.path for entry in entries} != expected_paths:
            return None
        entries.sort(key=lambda entry: (entry.created_at, entry.id))
        return tuple(entries)

    def write(
        self,
        source_files: tuple[MemoryFileStamp, ...],
        entries: tuple[MemoryIndexEntry, ...],
    ) -> None:
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": MEMORY_INDEX_VERSION,
            "source": "markdown",
            "source_files": [asdict(stamp) for stamp in source_files],
            "items": [asdict(entry) for entry in entries],
        }
        temporary = self.index_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temporary, self.index_path)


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
        "episode_type",
        "created_at",
        "content",
    )
    if any(not isinstance(value.get(field), str) for field in fields):
        return None
    return MemoryIndexEntry(
        **{field: value[field] for field in fields},
        evidence=normalize_memory_evidence(value.get("evidence")),
    )
