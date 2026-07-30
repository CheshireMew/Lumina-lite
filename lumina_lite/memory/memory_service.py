from __future__ import annotations

import logging
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.memory.constants import MEMORY_ENTRY_SEPARATOR
from lumina_lite.memory.evidence import MemoryEvidence, normalize_memory_evidence
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.schemas import MemoryContextPack
from lumina_lite.memory.scope import workspace_scope_key
from lumina_lite.observability import current_observability_context
from lumina_lite.storage_transaction import storage_transaction

STABLE_SECTION_CHAR_LIMIT = 4_000
EPISODE_CONTEXT_CHAR_LIMIT = 6_000
RECENT_EPISODE_CONTEXT_CHAR_LIMIT = 4_000
ROLE_MEMORY_REFERENCE_LIMIT = 64
ROLE_MEMORY_REFERENCE_CHAR_LIMIT = 24_000
TASK_MEMORY_REFERENCE_LIMIT = 64
TASK_MEMORY_REFERENCE_CHAR_LIMIT = 16_000
CURATOR_MEMORY_REFERENCE_LIMIT = 64
CURATOR_MEMORY_REFERENCE_CHAR_LIMIT = 32_000
MEMORY_MUTATION_BATCH_SIZE = 200
logger = logging.getLogger("lumina_lite.memory")


def _bounded_context(text: str, limit: int, *, keep_tail: bool = False) -> str:
    value = text.strip()
    if len(value) <= limit:
        return value
    marker = "\n\n…上下文已按预算截断…\n\n"
    available = max(0, limit - len(marker))
    if keep_tail:
        return marker + value[-available:].lstrip()
    return value[:available].rstrip() + marker


class MemoryService:
    def __init__(
        self,
        store: MarkdownMemoryStore,
        event_bus: EventBus,
        recent_turn_limit: int,
    ) -> None:
        self._store = store
        self._history = store.history
        self._audit = store.audit
        self._events = event_bus
        self._state_lock = threading.RLock()
        self._recent_turn_limit = recent_turn_limit
        self._event_local = threading.local()
        self._store.ensure_initialized()
        self._last_turn_created_at = self._history.latest_turn_timestamp()
        # Generated IDs probe every category for collisions, so startup never
        # needs to materialize or scan the complete memory collection.
        self._last_memory_created_at: datetime | None = None
        self._recovered_turn_ids: tuple[str, ...] = ()
        self._startup_recovery_completed = False

    @property
    def recovered_turn_ids(self) -> tuple[str, ...]:
        return self._recovered_turn_ids

    def recover_incomplete_turns_at_startup(self) -> tuple[str, ...]:
        with self._state_lock:
            if not self._startup_recovery_completed:
                self._recovered_turn_ids = tuple(
                    self._history.recover_incomplete_turns()
                )
                self._startup_recovery_completed = True
            return self._recovered_turn_ids

    @contextmanager
    def mutation_transaction(self) -> Iterator[None]:
        """Serialize writes and lazily journal only paths actually touched."""

        with self._state_lock:
            with storage_transaction():
                yield

    @contextmanager
    def defer_events(self) -> Iterator[None]:
        previous = getattr(self._event_local, "buffer", None)
        buffer: list[tuple[EventType, dict[str, object]]] = []
        self._event_local.buffer = buffer
        committed = False
        try:
            yield
            committed = True
        finally:
            self._event_local.buffer = previous
            if committed:
                ordered = sorted(
                    buffer,
                    key=lambda item: (
                        item[0] is not EventType.MEMORY_TURN_RECORDED
                    ),
                )
                if previous is not None:
                    previous.extend(ordered)
                else:
                    for event_type, payload in ordered:
                        self._events.publish(event_type, payload)

    def _publish_event(
        self,
        event_type: EventType,
        payload: dict[str, object],
    ) -> None:
        buffer = getattr(self._event_local, "buffer", None)
        if buffer is not None:
            buffer.append((event_type, payload))
            return
        self._events.publish(event_type, payload)

    @property
    def recent_turn_limit(self) -> int:
        with self._state_lock:
            return self._recent_turn_limit

    def build_memory_context_pack(
        self,
        query: str,
        *,
        workspace_root: str | Path | None = None,
    ) -> MemoryContextPack:
        scope_key = workspace_scope_key(workspace_root)
        sections = self._store.read_stable_sections(
            workspace_scope_key=scope_key,
            section_char_limits={
                "profile": 2_000,
                "preferences": 1_000,
                "instructions": 1_000,
                "relationship": STABLE_SECTION_CHAR_LIMIT,
            },
        )
        user_profile = _bounded_context(
            _build_user_profile_view(
                facts=sections.get("profile", ""),
                preferences=sections.get("preferences", ""),
                instructions=sections.get("instructions", ""),
            ),
            STABLE_SECTION_CHAR_LIMIT,
        )
        relationship = _bounded_context(sections.get("relationship", ""), STABLE_SECTION_CHAR_LIMIT)
        return MemoryContextPack(
            user_profile=user_profile,
            relationship=relationship,
            relationship_summary=_summarize_relationship_context(relationship),
            episodes=_bounded_context(
                self._store.search_episodes(
                    query,
                    workspace_scope_key=scope_key,
                    char_limit=EPISODE_CONTEXT_CHAR_LIMIT,
                ),
                EPISODE_CONTEXT_CHAR_LIMIT,
            ),
            recent_episodes=_bounded_context(
                self._store.read_recent_episodes(
                    workspace_scope_key=scope_key,
                    char_limit=RECENT_EPISODE_CONTEXT_CHAR_LIMIT,
                ),
                RECENT_EPISODE_CONTEXT_CHAR_LIMIT,
                keep_tail=True,
            ),
            open_loops=_bounded_context(
                self._store.read_open_loops(
                    workspace_scope_key=scope_key,
                    char_limit=RECENT_EPISODE_CONTEXT_CHAR_LIMIT,
                ),
                RECENT_EPISODE_CONTEXT_CHAR_LIMIT,
                keep_tail=True,
            ),
        )

    def list_recent_turns(
        self,
        limit: int | None = None,
        *,
        before: str | None = None,
    ) -> list[dict[str, object]]:
        with self._state_lock:
            effective_limit = limit or self._recent_turn_limit
        return self._history.list_turns(effective_limit, before=before)

    def search_history_turns(self, query: str, limit: int = 5) -> list[dict[str, object]]:
        return self._history.search(query, limit)

    def history_dates(self) -> list[str]:
        return self._history.list_dates()

    def history_for_date(
        self,
        day: str,
        *,
        limit: int,
        before: str | None = None,
    ) -> dict[str, object]:
        return self._history.list_turns_for_date(
            day,
            limit=limit,
            before=before,
        )

    def history_archive_directory(self) -> str:
        return str(self._history.archive_directory)

    @property
    def root(self) -> Path:
        return self._store.root

    def list_history_turns_after(
        self,
        turn_id: str,
        *,
        limit: int,
    ) -> list[dict[str, object]]:
        return self._history.list_turns_after(turn_id, limit=limit)

    def count_history_turns_after(self, turn_id: str) -> int:
        return self._history.count_turns_after(turn_id)

    def clear_history(self) -> int:
        with self._state_lock:
            cleared_turns = self._history.clear()
            self._last_turn_created_at = None
        return cleared_turns

    def memory_items_page(
        self,
        *,
        status: str = "",
        category: str = "",
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, object]:
        result = self._store.memory_items_page(
            status=status,
            category=category,
            page=page,
            page_size=page_size,
        )
        raw_items = result.get("items")
        items = (
            [dict(item) for item in raw_items if isinstance(item, dict)]
            if isinstance(raw_items, list)
            else []
        )
        active_relationships: list[dict[str, object]] = []
        if any(
            item.get("category") == "relationship"
            and item.get("status") == "pending"
            for item in items
        ):
            active_relationships = self._store.select_recent_items(
                statuses=frozenset({"active"}),
                categories=frozenset({"relationship"}),
                limit=1,
                char_limit=STABLE_SECTION_CHAR_LIMIT,
            )
        return {
            **result,
            "items": _annotate_memory_items(
                items,
                active_relationships=active_relationships,
            ),
        }

    def memory_item_counts(self) -> dict[str, int]:
        return {
            "active": self._store.count_items(status="active"),
            "pending": self._store.count_items(status="pending"),
            "archived": self._store.count_items(status="archived"),
            "invalid": self._store.count_items(status="invalid"),
        }

    def list_role_evidence_candidates(
        self,
        *,
        workspace_root: str | Path | None = None,
        limit: int,
        char_limit: int,
    ) -> list[dict[str, object]]:
        """Return a bounded recent candidate set with Markdown provenance."""

        scope_key = workspace_scope_key(workspace_root)
        return self._store.select_recent_items(
            statuses=frozenset({"active"}),
            workspace_scope_key=scope_key,
            limit=limit,
            char_limit=char_limit,
        )

    def role_memory_controls(
        self,
        *,
        workspace_root: str | Path | None = None,
    ) -> list[dict[str, object]]:
        return self._store.select_recent_items(
            statuses=frozenset({"active", "pending"}),
            workspace_scope_key=workspace_scope_key(workspace_root),
            limit=ROLE_MEMORY_REFERENCE_LIMIT,
            char_limit=ROLE_MEMORY_REFERENCE_CHAR_LIMIT,
        )

    def curator_memory_references(self) -> list[dict[str, object]]:
        return self._store.select_recent_items(
            statuses=frozenset(
                {"active", "pending", "archived", "invalid"}
            ),
            limit=CURATOR_MEMORY_REFERENCE_LIMIT,
            char_limit=CURATOR_MEMORY_REFERENCE_CHAR_LIMIT,
        )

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
        return self._store.has_matching_item(
            category=category,
            content=content,
            scope_kind=scope_kind,
            scope_key=scope_key,
            statuses=statuses,
            source=source,
        )

    def memory_item(self, memory_id: str) -> dict[str, object] | None:
        return self._store.find_memory_item(memory_id)

    def task_execution_context_sources(
        self,
        *,
        workspace_root: str | Path | None = None,
    ) -> dict[str, str]:
        return {
            str(item["id"]): str(item["content"])
            for item in self.list_role_evidence_candidates(
                workspace_root=workspace_root,
                limit=TASK_MEMORY_REFERENCE_LIMIT,
                char_limit=TASK_MEMORY_REFERENCE_CHAR_LIMIT,
            )
            if (
                (
                    item.get("category") == "instruction"
                    and (
                        item.get("scope_kind") == "workspace"
                        or _is_task_instruction(str(item.get("content") or ""))
                    )
                )
                or (
                    item.get("category") == "preference"
                    and _is_artifact_preference(str(item.get("content") or ""))
                )
            )
            and _task_memory_source_is_eligible(item)
        }

    def record_turn(
        self,
        *,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
        role_metadata: dict[str, object] | None = None,
    ) -> str:
        with self._state_lock:
            created_at = self._next_turn_created_at()
            turn_id = self._history.append_turn(
                context=context,
                user_message=user_message,
                assistant_message=assistant_message,
                created_at=created_at,
                status="completed",
                role_metadata=role_metadata,
            )
        self._publish_event(
            EventType.MEMORY_TURN_RECORDED,
            {
                "turn_id": turn_id,
                "session_id": context.session_id,
                "status": "completed",
            },
        )
        return turn_id

    def begin_turn(
        self,
        *,
        context: CompanionContext,
        user_message: str,
    ) -> str:
        with self._state_lock:
            created_at = self._next_turn_created_at()
            return self._history.append_turn(
                context=context,
                user_message=user_message,
                assistant_message="",
                created_at=created_at,
                status="pending",
            )

    def complete_turn(
        self,
        turn_id: str,
        assistant_message: str,
        *,
        role_metadata: dict[str, object] | None = None,
    ) -> bool:
        with self._state_lock:
            completed = self._history.complete_turn(
                turn_id,
                assistant_message,
                role_metadata=role_metadata,
            )
        if completed:
            self._publish_event(
                EventType.MEMORY_TURN_RECORDED,
                {"turn_id": turn_id, "status": "completed"},
            )
        return completed

    def fail_turn(
        self,
        turn_id: str,
        *,
        kind: str,
        detail: str,
        exception_type: str = "",
        status_code: int = 0,
    ) -> bool:
        with self._state_lock:
            return self._history.fail_turn(
                turn_id,
                status="failed",
                failure={
                    "kind": kind,
                    "detail": detail,
                    "exception_type": exception_type,
                    "status_code": status_code,
                },
            )

    def interrupt_turn(
        self,
        turn_id: str,
        *,
        kind: str = "user_interrupt",
        detail: str = "用户中断了该回合；输入已保留，但没有生成完整回复。",
    ) -> bool:
        with self._state_lock:
            return self._history.fail_turn(
                turn_id,
                status="interrupted",
                failure={"kind": kind, "detail": detail},
            )

    def update_turn_assistant_message(
        self,
        turn_id: str,
        assistant_message: str,
    ) -> bool:
        with self._state_lock:
            return self._history.update_turn_assistant(
                turn_id,
                assistant_message,
            )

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
        with self._state_lock:
            normalized_scope_kind = scope_kind.strip().lower() or "global"
            normalized_scope_key = (
                scope_key.strip()
                if scope_key.strip()
                else workspace_scope_key(workspace_root)
            )
            if normalized_scope_kind == "global":
                normalized_scope_key = ""
            normalized_evidence = normalize_memory_evidence(evidence)
            memory_id = self._store.append_memory_item(
                category=category,
                content=content,
                source=source,
                confidence=confidence,
                status=status,
                episode_type=episode_type,
                scope_kind=normalized_scope_kind,
                scope_key=normalized_scope_key,
                evidence=normalized_evidence,
                created_at=self._next_memory_created_at(),
            )
            self._append_memory_audit(
                operation="create",
                memory_id=memory_id,
                category=category,
                source=source,
                before=None,
                after={"status": status, "content": content},
                evidence=normalized_evidence,
                reason=reason,
                batch_id=batch_id,
            )
        self._publish_event(
            EventType.MEMORY_ITEM_CREATED,
            {
                "memory_id": memory_id,
                "category": category,
                "status": status,
                "scope_kind": normalized_scope_kind,
                "scope_key": (
                    normalized_scope_key
                    if normalized_scope_kind == "workspace"
                    else ""
                ),
            },
        )
        if status == "pending":
            self._publish_event(
                EventType.MEMORY_ITEM_PENDING,
                {"memory_id": memory_id, "category": category},
            )
        return memory_id

    def archive_memory_item(
        self,
        memory_id: str,
        *,
        source: str = "manual",
        evidence: Iterable[MemoryEvidence] = (),
        reason: str = "",
        batch_id: str = "",
    ) -> bool:
        normalized_evidence = normalize_memory_evidence(evidence)
        with self._state_lock:
            before = self._memory_item_by_id(memory_id)
            archived = self._store.archive_memory_item(memory_id)
            if archived:
                self._append_memory_audit(
                    operation="archive",
                    memory_id=memory_id,
                    category=str((before or {}).get("category") or ""),
                    source=source,
                    before=before,
                    after={**(before or {}), "status": "archived"},
                    evidence=normalized_evidence,
                    reason=reason,
                    batch_id=batch_id,
                )
        if archived:
            self._publish_event(
                EventType.MEMORY_ITEM_ARCHIVED,
                {"memory_id": memory_id},
            )
        return archived

    def confirm_memory_item(self, memory_id: str, *, source: str = "manual") -> bool:
        with self._state_lock:
            before = self._memory_item_by_id(memory_id)
            confirmed = self._store.confirm_memory_item(memory_id)
            if confirmed:
                self._append_memory_audit(
                    operation="confirm",
                    memory_id=memory_id,
                    category=str((before or {}).get("category") or ""),
                    source=source,
                    before=before,
                    after={**(before or {}), "status": "active"},
                    reason="用户确认待定记忆",
                )
        if confirmed:
            self._publish_event(
                EventType.MEMORY_ITEM_CONFIRMED,
                {"memory_id": memory_id},
            )
        return confirmed

    def confirm_latest_pending_memory(
        self,
        *,
        category: str | None = None,
        index: int | None = None,
    ) -> dict[str, object] | None:
        item = self._pending_memory_item(category=category, index=index)
        if item is None:
            return None
        memory_id = str(item.get("id") or "")
        if not memory_id or not self.confirm_memory_item(memory_id):
            return None
        return {**item, "status": "active"}

    def archive_latest_pending_memory(
        self,
        *,
        category: str | None = None,
        index: int | None = None,
    ) -> dict[str, object] | None:
        item = self._pending_memory_item(category=category, index=index)
        if item is None:
            return None
        memory_id = str(item.get("id") or "")
        if not memory_id or not self.archive_memory_item(memory_id):
            return None
        return {**item, "status": "archived"}

    def confirm_pending_memories(self, *, category: str | None = None) -> list[dict[str, object]]:
        confirmed_items: list[dict[str, object]] = []
        while True:
            batch = self._pending_memory_batch(category=category)
            if not batch:
                break
            progressed = False
            for item in reversed(batch):
                memory_id = str(item.get("id") or "")
                if memory_id and self.confirm_memory_item(memory_id):
                    confirmed_items.append({**item, "status": "active"})
                    progressed = True
            if not progressed:
                break
        return confirmed_items

    def archive_pending_memories(self, *, category: str | None = None) -> list[dict[str, object]]:
        archived_items: list[dict[str, object]] = []
        while True:
            batch = self._pending_memory_batch(category=category)
            if not batch:
                break
            progressed = False
            for item in reversed(batch):
                memory_id = str(item.get("id") or "")
                if memory_id and self.archive_memory_item(memory_id):
                    archived_items.append({**item, "status": "archived"})
                    progressed = True
            if not progressed:
                break
        return archived_items

    def _pending_memory_batch(
        self,
        *,
        category: str | None = None,
    ) -> list[dict[str, object]]:
        result = self.memory_items_page(
            status="pending",
            category=(category or "").strip().lower(),
            page=1,
            page_size=MEMORY_MUTATION_BATCH_SIZE,
        )
        raw_items = result.get("items")
        return (
            [dict(item) for item in raw_items if isinstance(item, dict)]
            if isinstance(raw_items, list)
            else []
        )

    def _pending_memory_item(
        self,
        *,
        category: str | None,
        index: int | None,
    ) -> dict[str, object] | None:
        target_category = (category or "").strip().lower()
        first = self.memory_items_page(
            status="pending",
            category=target_category,
            page=1,
            page_size=MEMORY_MUTATION_BATCH_SIZE,
        )
        raw_total = first.get("total")
        total = raw_total if isinstance(raw_total, int) else 0
        if total <= 0:
            return None
        if index is None:
            rank_from_newest = 1
        else:
            if index < 1 or index > total:
                return None
            # Numbered pending memories retain their historical oldest-first
            # meaning even though the UI page is newest-first.
            rank_from_newest = total - index + 1
        target_page = (
            (rank_from_newest - 1) // MEMORY_MUTATION_BATCH_SIZE
        ) + 1
        offset = (rank_from_newest - 1) % MEMORY_MUTATION_BATCH_SIZE
        result = (
            first
            if target_page == 1
            else self.memory_items_page(
                status="pending",
                category=target_category,
                page=target_page,
                page_size=MEMORY_MUTATION_BATCH_SIZE,
            )
        )
        raw_items = result.get("items")
        if not isinstance(raw_items, list) or offset >= len(raw_items):
            return None
        item = raw_items[offset]
        return dict(item) if isinstance(item, dict) else None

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
        normalized_source = source.strip() or "manual"
        normalized_evidence = normalize_memory_evidence(evidence)
        with self._state_lock:
            before = self._memory_item_by_id(memory_id)
            updated = self._store.update_memory_item_content(
                memory_id,
                content,
                source=normalized_source,
                evidence=normalized_evidence,
                scope_kind=scope_kind,
                scope_key=(
                    scope_key.strip()
                    if scope_key.strip()
                    else workspace_scope_key(workspace_root)
                )
                if scope_kind == "workspace"
                else "" if scope_kind == "global" else None,
            )
            if updated:
                after = self._memory_item_by_id(memory_id)
                self._append_memory_audit(
                    operation="update",
                    memory_id=memory_id,
                    category=str((before or {}).get("category") or ""),
                    source=normalized_source,
                    before=before,
                    after=after,
                    evidence=normalized_evidence,
                    reason=reason,
                    batch_id=batch_id,
                )
        if updated:
            self._publish_event(
                EventType.MEMORY_ITEM_UPDATED,
                {"memory_id": memory_id},
            )
        return updated

    def memory_audit(self) -> list[dict[str, object]]:
        return self._audit.list_records()

    def memory_audit_count(self) -> int:
        return self._audit.count_records()

    def storage_corruption_status(self) -> dict[str, list[dict[str, object]]]:
        """Expose isolated JSONL damage without mutating the source files."""

        return {
            "memory_items": self._store.corruption_status(),
            "history": self._history.corruption_status(),
            "audit": self._audit.corruption_status(),
        }

    def _memory_item_by_id(self, memory_id: str) -> dict[str, object] | None:
        return self._store.find_memory_item(memory_id)

    def _append_memory_audit(
        self,
        *,
        operation: str,
        memory_id: str,
        category: str,
        source: str,
        before: dict[str, object] | None,
        after: dict[str, object] | None,
        evidence: Iterable[MemoryEvidence] = (),
        reason: str = "",
        batch_id: str = "",
    ) -> None:
        context = current_observability_context()
        try:
            self._audit.append(
                {
                    "operation_id": f"memory_op_{uuid4().hex[:16]}",
                    "time": datetime.now(timezone.utc).isoformat(),
                    "operation": operation,
                    "memory_id": memory_id,
                    "category": category,
                    "source": source,
                    "batch_id": batch_id,
                    "trace_id": context.trace_id,
                    "parent_trace_id": context.parent_trace_id,
                    "session_id": context.session_id,
                    "turn_id": context.turn_id,
                    "task_id": context.task_id,
                    "evidence": [
                        item.to_dict()
                        for item in normalize_memory_evidence(evidence)
                    ],
                    "reason": reason,
                    "before": before,
                    "after": after,
                }
            )
        except Exception:
            logger.exception(
                "Memory audit append failed after the Markdown source committed: "
                "operation=%s memory_id=%s",
                operation,
                memory_id,
            )

    def rebuild_index(self) -> int:
        with self._state_lock:
            count = self._store.rebuild_index()
        self._publish_event(EventType.MEMORY_INDEX_REBUILT, {"count": count})
        return count

    def reload_from_disk(self) -> None:
        with self._state_lock:
            self._store.invalidate_caches()
            self._last_memory_created_at = None

    def _next_turn_created_at(self) -> datetime:
        with self._state_lock:
            created_at = datetime.now(timezone.utc)
            if self._last_turn_created_at is not None and created_at <= self._last_turn_created_at:
                created_at = self._last_turn_created_at + timedelta(microseconds=1)
            self._last_turn_created_at = created_at
            return created_at

    def _next_memory_created_at(self) -> datetime:
        with self._state_lock:
            created_at = datetime.now(timezone.utc)
            if self._last_memory_created_at is None:
                self._last_memory_created_at = (
                    self._store.latest_valid_created_at()
                )
            if (
                self._last_memory_created_at is not None
                and created_at <= self._last_memory_created_at
            ):
                created_at = self._last_memory_created_at + timedelta(microseconds=1)
            self._last_memory_created_at = created_at
            return created_at


def _annotate_memory_items(
    items: list[dict[str, object]],
    *,
    active_relationships: list[dict[str, object]],
) -> list[dict[str, object]]:
    annotated: list[dict[str, object]] = []
    for item in items:
        next_item = dict(item)
        if item.get("status") == "invalid":
            next_item["explanation"] = (
                "该 Markdown 记忆的状态、时间或内容损坏，已隔离且不会进入对话上下文。"
            )
        if item.get("category") == "relationship" and item.get("status") == "pending" and active_relationships:
            next_item["explanation"] = _pending_relationship_explanation()
            related = _latest_memory_content(active_relationships)
            if related:
                next_item["related_active"] = f"当前已启用关系：{related}"
                next_item["current_relationship"] = related
            pending = _truncate_memory_content(str(item.get("content") or ""))
            if pending:
                next_item["pending_relationship"] = pending
        annotated.append(next_item)
    return annotated


def _task_memory_source_is_eligible(item: dict[str, object]) -> bool:
    source = str(item.get("source") or "")
    if source in {"manual", "control_window", "role_memory_intent"}:
        return True
    evidence = item.get("evidence")
    values = evidence if isinstance(evidence, list) else []
    return bool(values) and all(
        isinstance(value, dict) and value.get("role") == "user"
        for value in values
    )


def _is_artifact_preference(content: str) -> bool:
    normalized = content.casefold()
    return any(
        marker in normalized
        for marker in (
            "产物",
            "输出",
            "文件",
            "文档",
            "代码",
            "格式",
            "命名",
            "目录",
            "扩展名",
            "编码",
            "测试",
            "artifact",
            "output",
            "file",
            "document",
            "code",
            "format",
            "naming",
            "encoding",
        )
    )


def _is_task_instruction(content: str) -> bool:
    normalized = content.casefold()
    return _is_artifact_preference(content) or any(
        marker in normalized
        for marker in (
            "工作区",
            "项目",
            "删除",
            "修改",
            "依赖",
            "构建",
            "打包",
            "命令",
            "路径",
            "权限",
            "只读",
            "workspace",
            "project",
            "delete",
            "modify",
            "dependency",
            "build",
            "package",
            "command",
            "path",
            "permission",
            "read-only",
        )
    )


def _pending_relationship_explanation() -> str:
    return "这看起来会调整已有关系记忆；确认后才进入上下文，不确认就不会影响后续回应。"


def _latest_memory_content(items: list[dict[str, object]], *, limit: int = 120) -> str:
    if not items:
        return ""
    return _truncate_memory_content(str(items[-1].get("content") or ""), limit=limit)


def _truncate_memory_content(text: str, *, limit: int = 120) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _contains_any(text: str, markers: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(marker in text or marker in lowered for marker in markers)




def _dedupe_texts(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        key = value.strip()
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(key)
    return result


def _summarize_relationship_context(text: str, *, max_items: int = 6, max_chars: int = 700) -> str:
    items = _readable_memory_items(text)
    if not items:
        return ""

    grouped = _group_relationship_summary_items(items[-max_items:])
    lines: list[str] = []
    used = 0
    for title, group_items in grouped:
        if not group_items:
            continue
        section_lines = [f"{title}:"]
        section_lines.extend(item if item.startswith("- ") else f"- {item}" for item in group_items)
        for line in section_lines:
            if used and used + len(line) + 1 > max_chars:
                return "\n".join(lines).strip()
            if not used and len(line) > max_chars:
                line = line[: max_chars - 1].rstrip() + "…"
            lines.append(line)
            used += len(line) + 1
    return "\n".join(lines).strip()


def _build_user_profile_view(*, facts: str, preferences: str, instructions: str) -> str:
    return _build_derived_view(
        (
            ("用户事实", facts),
            ("互动偏好", preferences),
            ("长期约定", instructions),
        )
    )


def _build_derived_view(sections: Iterable[tuple[str, str]]) -> str:
    blocks: list[str] = []
    for title, source in sections:
        items = _readable_memory_items(source)
        if not items:
            continue
        blocks.append("\n".join((f"{title}：", *(f"- {item}" for item in items))))
    return "\n\n".join(blocks)


def _group_relationship_summary_items(items: list[str]) -> list[tuple[str, list[str]]]:
    grouped: dict[str, list[str]] = {
        "关系事实": [],
        "用户偏好": [],
        "相处约定": [],
        "共同目标": [],
    }
    for item in items:
        group = _relationship_summary_group(item)
        if item not in grouped[group]:
            grouped[group].append(item)
    return [
        ("关系事实", grouped["关系事实"]),
        ("用户偏好", grouped["用户偏好"]),
        ("相处约定", grouped["相处约定"]),
        ("共同目标", grouped["共同目标"]),
    ]


def _relationship_summary_group(item: str) -> str:
    if _contains_any(item, _RELATIONSHIP_SUMMARY_GOAL_MARKERS):
        return "共同目标"
    if _contains_any(item, _RELATIONSHIP_SUMMARY_PREFERENCE_MARKERS):
        return "用户偏好"
    if _contains_any(item, _RELATIONSHIP_SUMMARY_AGREEMENT_MARKERS):
        return "相处约定"
    return "关系事实"


def _readable_memory_items(text: str) -> list[str]:
    items = [
        _normalize_memory_item(entry.splitlines())
        for entry in text.split(MEMORY_ENTRY_SEPARATOR)
        if entry.strip()
    ]
    return _dedupe_texts([item for item in items if item])


def _normalize_memory_item(lines: list[str]) -> str:
    return " ".join(line.strip() for line in lines if line.strip())


_RELATIONSHIP_SUMMARY_GOAL_MARKERS = (
    "共同目标",
    "产品北极星",
    "最终目标",
    "目标是",
    "方向是",
    "追求",
    "有记忆",
    "有温度",
    "虚拟伴侣",
)

_RELATIONSHIP_SUMMARY_PREFERENCE_MARKERS = (
    "用户偏好",
    "偏好",
    "喜欢",
    "不喜欢",
    "默认",
    "用中文",
    "直接",
)

_RELATIONSHIP_SUMMARY_AGREEMENT_MARKERS = (
    "相处约定",
    "相处反馈",
    "关系定位",
    "希望夜希",
    "我希望你",
    "你要",
    "长期伙伴",
    "陪伴",
    "不要",
    "先接住",
    "保持温和",
)
