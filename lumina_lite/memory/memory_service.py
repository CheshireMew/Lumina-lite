from __future__ import annotations

from datetime import datetime, timezone

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.events import EventBus
from lumina_lite.memory.indexer import MarkdownMemoryIndexer
from lumina_lite.memory.markdown_store import MarkdownMemoryStore


class MemoryService:
    def __init__(self, store: MarkdownMemoryStore, event_bus: EventBus, recent_turn_limit: int) -> None:
        self._store = store
        self._events = event_bus
        self._recent_turn_limit = recent_turn_limit
        self._indexer = MarkdownMemoryIndexer(store.root)
        self._store.ensure_initialized()

    def build_context(self, query: str) -> str:
        stable = self._store.read_stable_context()
        episodes = self._store.search_episodes(query)
        return "\n\n".join(part for part in (stable, episodes) if part.strip())

    def get_recent_turns_text(self) -> str:
        return self._store.read_recent_turns(self._recent_turn_limit)

    def record_turn(
        self,
        *,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
    ) -> str:
        turn_id = self._store.append_raw_turn(
            context=context,
            user_message=user_message,
            assistant_message=assistant_message,
            created_at=datetime.now(timezone.utc),
        )
        self._events.publish("memory_turn_recorded", {"turn_id": turn_id})
        return turn_id

    def create_memory_item(
        self,
        *,
        category: str,
        content: str,
        source: str = "manual",
        confidence: float = 1.0,
    ) -> str:
        memory_id = self._store.append_memory_item(
            category=category,
            content=content,
            source=source,
            confidence=confidence,
            created_at=datetime.now(timezone.utc),
        )
        self._events.publish("memory_item_created", {"memory_id": memory_id, "category": category})
        return memory_id

    def rebuild_index(self) -> int:
        entries = self._indexer.rebuild()
        self._events.publish("memory_index_rebuilt", {"count": len(entries)})
        return len(entries)
