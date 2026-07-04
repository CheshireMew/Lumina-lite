from __future__ import annotations

from datetime import datetime, timezone

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.events import EventBus
from lumina_lite.memory.indexer import MarkdownMemoryIndexer
from lumina_lite.memory.markdown_store import MarkdownMemoryStore


class MemoryService:
    def __init__(
        self,
        store: MarkdownMemoryStore,
        event_bus: EventBus,
        recent_turn_limit: int,
        overflow_strategy: str = "slide",
    ) -> None:
        self._store = store
        self._events = event_bus
        self._recent_turn_limit = recent_turn_limit
        self._overflow_strategy = overflow_strategy if overflow_strategy in {"slide", "reset"} else "slide"
        self._context_reset_at: datetime | None = None
        self._turns_since_reset = 0
        self._indexer = MarkdownMemoryIndexer(store.root)
        self._store.ensure_initialized()

    def build_context(self, query: str) -> str:
        stable = self._store.read_stable_context()
        episodes = self._store.search_episodes(query)
        return "\n\n".join(part for part in (stable, episodes) if part.strip())

    def get_recent_turns_text(self) -> str:
        since = self._context_reset_at if self._overflow_strategy == "reset" else None
        return self._store.read_recent_turns(self._recent_turn_limit, since=since)

    def list_recent_turns(self, limit: int | None = None) -> list[dict[str, object]]:
        return self._store.list_history_turns(limit or self._recent_turn_limit)

    def record_turn(
        self,
        *,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
    ) -> str:
        created_at = datetime.now(timezone.utc)
        turn_id = self._store.append_history_turn(
            context=context,
            user_message=user_message,
            assistant_message=assistant_message,
            created_at=created_at,
        )
        self._advance_context_window(created_at)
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

    def _advance_context_window(self, created_at: datetime) -> None:
        if self._overflow_strategy != "reset" or self._recent_turn_limit <= 0:
            return
        self._turns_since_reset += 1
        if self._turns_since_reset >= self._recent_turn_limit:
            self._context_reset_at = created_at
            self._turns_since_reset = 0
            self._events.publish("memory_context_reset", {"at": created_at.isoformat()})
