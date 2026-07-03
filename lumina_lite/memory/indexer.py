from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class MarkdownIndexEntry:
    path: str
    title: str
    size: int


class MarkdownMemoryIndexer:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.index_path = self.root / "index" / "memory_index.json"

    def rebuild(self) -> list[MarkdownIndexEntry]:
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        entries: list[MarkdownIndexEntry] = []
        for path in sorted(self.root.rglob("*.md")):
            if "index" in path.relative_to(self.root).parts:
                continue
            text = path.read_text(encoding="utf-8")
            title = self._title(text) or path.stem
            entries.append(
                MarkdownIndexEntry(
                    path=path.relative_to(self.root).as_posix(),
                    title=title,
                    size=len(text),
                )
            )

        self.index_path.write_text(
            json.dumps([asdict(entry) for entry in entries], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return entries

    def _title(self, text: str) -> str:
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                return stripped.lstrip("#").strip()
        return ""
