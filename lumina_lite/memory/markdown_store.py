from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from lumina_lite.companion.context import CompanionContext


class MarkdownMemoryStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.episodes_dir = self.root / "episodes"
        self.history_dir = self.root / "history"
        self.index_dir = self.root / "index"

    def ensure_initialized(self) -> None:
        self.episodes_dir.mkdir(parents=True, exist_ok=True)
        self.history_dir.mkdir(parents=True, exist_ok=True)
        self.index_dir.mkdir(parents=True, exist_ok=True)
        for name, heading in {
            "profile.md": "# Profile\n",
            "relationship.md": "# Relationship\n",
            "preferences.md": "# Preferences\n",
            "instructions.md": "# Instructions\n",
        }.items():
            path = self.root / name
            if not path.exists():
                path.write_text(heading + "\n", encoding="utf-8")

    def read_stable_context(self) -> str:
        parts: list[str] = []
        for name in ("profile.md", "relationship.md", "preferences.md", "instructions.md"):
            path = self.root / name
            if path.exists():
                text = path.read_text(encoding="utf-8").strip()
                if text:
                    parts.append(text)
        return "\n\n".join(parts)

    def read_recent_turns(self, limit: int, *, since: datetime | None = None) -> str:
        turns = self.list_history_turns(limit, since=since)
        chunks: list[str] = []
        for item in turns:
            time_text = str(item.get("time") or "")
            user_message = str(item.get("user_message") or "")
            assistant_message = str(item.get("assistant_message") or "")
            chunks.append(
                f"## {time_text}\n\n### User\n\n{user_message}\n\n"
                f"### Assistant\n\n{assistant_message}"
            )
        return "\n\n".join(chunks)

    def list_history_turns(
        self,
        limit: int,
        *,
        since: datetime | None = None,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        turns: list[dict[str, Any]] = []
        files = sorted(self.history_dir.glob("*.jsonl"), reverse=True)
        for path in files:
            if len(turns) >= limit:
                break
            day_turns: list[dict[str, Any]] = []
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict):
                    if since is not None and not _is_after(item.get("time"), since):
                        continue
                    day_turns.append(item)
            turns.extend(reversed(day_turns[-(limit - len(turns)) :]))
        return list(reversed(turns[:limit]))

    def search_episodes(self, query: str, limit: int = 5) -> str:
        terms = [term.lower() for term in query.split() if len(term) >= 2]
        if not terms:
            return ""

        matches: list[str] = []
        for path in sorted(self.episodes_dir.glob("*.md"), reverse=True):
            text = path.read_text(encoding="utf-8")
            lower = text.lower()
            if any(term in lower for term in terms):
                matches.append(text.strip())
            if len(matches) >= limit:
                break
        return "\n\n".join(matches)

    def append_history_turn(
        self,
        *,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
        created_at: datetime,
    ) -> str:
        day = created_at.strftime("%Y-%m-%d")
        turn_id = f"turn_{created_at.strftime('%Y%m%d_%H%M%S_%f')}"
        path = self.history_dir / f"{day}.jsonl"
        entry = {
            "id": turn_id,
            "time": created_at.isoformat(),
            "user_id": context.user_id,
            "character_id": context.character_id,
            "session_id": context.session_id,
            "user_message": user_message,
            "assistant_message": assistant_message,
        }
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return turn_id

    def append_memory_item(
        self,
        *,
        category: str,
        content: str,
        source: str = "manual",
        confidence: float = 1.0,
        created_at: datetime,
    ) -> str:
        safe_category = self._safe_category(category)
        target = self._category_path(safe_category, created_at)
        memory_id = f"mem_{created_at.strftime('%Y%m%d_%H%M%S_%f')}"
        entry = (
            f"\n## {created_at.strftime('%Y-%m-%d %H:%M')} | {safe_category} | "
            f"confidence: {confidence:.2f}\n\n"
            f"- id: {memory_id}\n"
            f"- source: {source}\n"
            "- status: active\n\n"
            f"{content.strip()}\n"
        )
        with target.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(entry)
        return memory_id

    def _category_path(self, category: str, created_at: datetime) -> Path:
        if category == "profile":
            return self.root / "profile.md"
        if category == "relationship":
            return self.root / "relationship.md"
        if category == "preference":
            return self.root / "preferences.md"
        if category == "instruction":
            return self.root / "instructions.md"
        return self.episodes_dir / f"{created_at.strftime('%Y-%m')}.md"

    def _safe_category(self, category: str) -> str:
        value = category.strip().lower()
        allowed = {"profile", "relationship", "preference", "instruction", "episode"}
        return value if value in allowed else "episode"


def _is_after(value: object, cutoff: datetime) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        return datetime.fromisoformat(value) > cutoff
    except ValueError:
        return False
