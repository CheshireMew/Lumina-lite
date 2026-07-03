from __future__ import annotations

from datetime import datetime
from pathlib import Path

from lumina_lite.companion.context import CompanionContext


class MarkdownMemoryStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.episodes_dir = self.root / "episodes"
        self.raw_turns_dir = self.root / "raw_turns"
        self.index_dir = self.root / "index"

    def ensure_initialized(self) -> None:
        self.episodes_dir.mkdir(parents=True, exist_ok=True)
        self.raw_turns_dir.mkdir(parents=True, exist_ok=True)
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

    def read_recent_turns(self, limit: int) -> str:
        files = sorted(self.raw_turns_dir.glob("*.md"), reverse=True)
        chunks: list[str] = []
        remaining = limit
        for path in files:
            if remaining <= 0:
                break
            turns = [
                block.strip()
                for block in path.read_text(encoding="utf-8").split("\n## ")
                if block.strip()
            ]
            for turn in reversed(turns[-remaining:]):
                chunks.append(turn if turn.startswith("## ") else f"## {turn}")
            remaining = limit - len(chunks)
        return "\n\n".join(reversed(chunks))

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

    def append_raw_turn(
        self,
        *,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
        created_at: datetime,
    ) -> str:
        day = created_at.strftime("%Y-%m-%d")
        turn_id = f"turn_{created_at.strftime('%Y%m%d_%H%M%S_%f')}"
        path = self.raw_turns_dir / f"{day}.md"
        entry = (
            f"\n## {turn_id}\n\n"
            f"- time: {created_at.isoformat()}\n"
            f"- user_id: {context.user_id}\n"
            f"- character_id: {context.character_id}\n"
            f"- session_id: {context.session_id}\n\n"
            "### User\n\n"
            f"{user_message}\n\n"
            "### Assistant\n\n"
            f"{assistant_message}\n"
        )
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(entry)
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
