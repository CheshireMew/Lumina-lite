from __future__ import annotations

import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from lumina_lite.contracts.events import EventBus
from lumina_lite.memory.context_service import MemoryContextService
from lumina_lite.memory.event_dispatcher import MemoryEventDispatcher
from lumina_lite.memory.evidence import MemoryEvidence
from lumina_lite.memory.item_service import MemoryItemService
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.schemas import MemoryContextPack
from lumina_lite.memory.turn_service import ConversationTurnService
from lumina_lite.storage_transaction import storage_transaction


class MemoryService:
    def __init__(
        self,
        store: MarkdownMemoryStore,
        event_bus: EventBus,
        recent_turn_limit: int,
    ) -> None:
        self._store = store
        self._state_lock = threading.RLock()
        self._event_dispatcher = MemoryEventDispatcher(event_bus)
        self._store.ensure_initialized()
        self.turns = ConversationTurnService(
            history=store.history,
            state_lock=self._state_lock,
            recent_turn_limit=recent_turn_limit,
            publish_event=self._event_dispatcher.publish,
        )
        self.context = MemoryContextService(store)
        self.items = MemoryItemService(
            store=store,
            state_lock=self._state_lock,
            publish_event=self._event_dispatcher.publish,
        )

    @property
    def recovered_turn_ids(self) -> tuple[str, ...]:
        return self.turns.recovered_turn_ids

    def recover_incomplete_turns_at_startup(self) -> tuple[str, ...]:
        return self.turns.recover_incomplete_at_startup()

    @contextmanager
    def mutation_transaction(self) -> Iterator[None]:
        """Serialize writes and lazily journal only paths actually touched."""

        with self._state_lock:
            with storage_transaction():
                yield

    @contextmanager
    def defer_events(self) -> Iterator[None]:
        with self._event_dispatcher.defer():
            yield

    @contextmanager
    def read_snapshot(self) -> Iterator[None]:
        with self._store.read_snapshot():
            yield

    @property
    def recent_turn_limit(self) -> int:
        return self.turns.recent_turn_limit

    def build_memory_context_pack(
        self,
        query: str,
        *,
        workspace_root: str | Path | None = None,
    ) -> MemoryContextPack:
        return self.context.build(query, workspace_root=workspace_root)

    def list_recent_turns(
        self,
        limit: int | None = None,
        *,
        before: str | None = None,
    ) -> list[dict[str, object]]:
        return self.turns.list_recent(limit, before=before)

    def search_history_turns(
        self,
        query: str,
        limit: int = 5,
        **filters: str,
    ) -> list[dict[str, object]]:
        return self.turns.search(query, limit, **filters)

    def history_dates(self) -> list[str]:
        return self.turns.dates()

    def history_for_date(
        self,
        day: str,
        *,
        limit: int,
        before: str | None = None,
    ) -> dict[str, object]:
        return self.turns.for_date(day, limit=limit, before=before)

    def history_archive_directory(self) -> str:
        return self.turns.archive_directory

    @property
    def root(self) -> Path:
        return self._store.root

    def list_history_turns_after(
        self,
        turn_id: str,
        *,
        limit: int,
    ) -> list[dict[str, object]]:
        return self.turns.list_after(turn_id, limit=limit)

    def count_history_turns_after(self, turn_id: str) -> int:
        return self.turns.count_after(turn_id)

    def clear_history(self) -> int:
        return self.turns.clear()

    def memory_items_page(
        self,
        *,
        status: str = "",
        category: str = "",
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, object]:
        return self.items.page(
            status=status,
            category=category,
            page=page,
            page_size=page_size,
        )

    def memory_item_counts(self) -> dict[str, int]:
        return self.items.counts()

    def list_role_evidence_candidates(
        self,
        *,
        workspace_root: str | Path | None = None,
        limit: int,
        char_limit: int,
    ) -> list[dict[str, object]]:
        return self.context.role_evidence_candidates(
            workspace_root=workspace_root,
            limit=limit,
            char_limit=char_limit,
        )

    def role_memory_controls(
        self,
        *,
        workspace_root: str | Path | None = None,
    ) -> list[dict[str, object]]:
        return self.context.role_controls(workspace_root=workspace_root)

    def curator_memory_references(self) -> list[dict[str, object]]:
        return self.context.curator_references()

    def memory_item_matches(
        self,
        *,
        category: str,
        content: str = "",
        scope_kind: str = "",
        scope_key: str = "",
        statuses: frozenset[str] = frozenset({"active", "pending"}),
        source: str = "",
    ) -> bool:
        return self.context.item_matches(
            category=category,
            content=content,
            scope_kind=scope_kind,
            scope_key=scope_key,
            statuses=statuses,
            source=source,
        )

    def memory_item(self, memory_id: str) -> dict[str, object] | None:
        return self.context.item(memory_id)

    def task_execution_context_sources(
        self,
        *,
        workspace_root: str | Path | None = None,
    ) -> dict[str, str]:
        return self.context.task_execution_sources(workspace_root=workspace_root)

    def create_memory_item(
        self,
        *,
        category: str,
        content: str,
        source: str = "manual",
        confidence: float = 1.0,
        status: str = "active",
        episode_type: str = "",
        scope_kind: str = "global",
        workspace_root: str | Path | None = None,
        scope_key: str = "",
        evidence: Iterable[MemoryEvidence] = (),
        reason: str = "",
        batch_id: str = "",
    ) -> str:
        return self.items.create(
            category=category,
            content=content,
            source=source,
            confidence=confidence,
            status=status,
            episode_type=episode_type,
            scope_kind=scope_kind,
            workspace_root=workspace_root,
            scope_key=scope_key,
            evidence=evidence,
            reason=reason,
            batch_id=batch_id,
        )

    def archive_memory_item(
        self,
        memory_id: str,
        *,
        source: str = "manual",
        evidence: Iterable[MemoryEvidence] = (),
        reason: str = "",
        batch_id: str = "",
    ) -> bool:
        return self.items.archive(
            memory_id,
            source=source,
            evidence=evidence,
            reason=reason,
            batch_id=batch_id,
        )

    def confirm_memory_item(self, memory_id: str, *, source: str = "manual") -> bool:
        return self.items.confirm(memory_id, source=source)

    def confirm_latest_pending_memory(
        self,
        *,
        category: str | None = None,
        index: int | None = None,
    ) -> dict[str, object] | None:
        return self.items.confirm_latest_pending(category=category, index=index)

    def archive_latest_pending_memory(
        self,
        *,
        category: str | None = None,
        index: int | None = None,
    ) -> dict[str, object] | None:
        return self.items.archive_latest_pending(category=category, index=index)

    def confirm_pending_memories(self, *, category: str | None = None) -> list[dict[str, object]]:
        return self.items.confirm_pending(category=category)

    def archive_pending_memories(self, *, category: str | None = None) -> list[dict[str, object]]:
        return self.items.archive_pending(category=category)

    def update_memory_item_content(
        self,
        memory_id: str,
        content: str,
        *,
        source: str = "manual",
        evidence: Iterable[MemoryEvidence] = (),
        reason: str = "",
        batch_id: str = "",
        scope_kind: str | None = None,
        workspace_root: str | Path | None = None,
        scope_key: str = "",
    ) -> bool:
        return self.items.update_content(
            memory_id,
            content,
            source=source,
            evidence=evidence,
            reason=reason,
            batch_id=batch_id,
            scope_kind=scope_kind,
            workspace_root=workspace_root,
            scope_key=scope_key,
        )

    def memory_audit(self) -> list[dict[str, object]]:
        return self.items.audit()

    def memory_audit_count(self) -> int:
        return self.items.audit_count()

    def storage_corruption_status(self) -> dict[str, list[dict[str, object]]]:
        """Expose isolated JSONL damage without mutating the source files."""

        return {
            "memory_items": self.items.corruption_status(),
            "history": self.turns.corruption_status(),
            "audit": self.items.audit_corruption_status(),
        }

    def rebuild_index(self) -> int:
        return self.items.rebuild_index()

    def reload_from_disk(self) -> None:
        self.items.reload()
