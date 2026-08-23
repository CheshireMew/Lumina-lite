from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from lumina_lite.companion.events import EventType
from lumina_lite.memory.context_service import STABLE_SECTION_CHAR_LIMIT
from lumina_lite.memory.evidence import MemoryEvidence, normalize_memory_evidence
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.scope import workspace_scope_key
from lumina_lite.memory.views import annotate_memory_items
from lumina_lite.observability import current_observability_context

MEMORY_MUTATION_BATCH_SIZE = 200
logger = logging.getLogger("lumina_lite.memory")


class MemoryItemService:
    """Owns durable memory-item mutations, audit records, and item projections."""

    def __init__(
        self,
        *,
        store: MarkdownMemoryStore,
        state_lock: threading.RLock,
        publish_event: Callable[[EventType, dict[str, object]], None],
    ) -> None:
        self._store = store
        self._audit = store.audit
        self._state_lock = state_lock
        self._publish_event = publish_event
        self._last_created_at: datetime | None = None

    def page(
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
            "items": annotate_memory_items(
                items,
                active_relationships=active_relationships,
            ),
        }

    def counts(self) -> dict[str, int]:
        return {
            status: self._store.count_items(status=status)
            for status in ("active", "pending", "archived", "invalid")
        }

    def create(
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
                created_at=self._next_created_at(),
            )
            self._append_audit(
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

    def archive(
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
            before = self._item(memory_id)
            archived = self._store.archive_memory_item(memory_id)
            if archived:
                self._append_audit(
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

    def confirm(self, memory_id: str, *, source: str = "manual") -> bool:
        with self._state_lock:
            before = self._item(memory_id)
            confirmed = self._store.confirm_memory_item(memory_id)
            if confirmed:
                self._append_audit(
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

    def confirm_latest_pending(
        self,
        *,
        category: str | None = None,
        index: int | None = None,
    ) -> dict[str, object] | None:
        item = self._pending_item(category=category, index=index)
        if item is None:
            return None
        memory_id = str(item.get("id") or "")
        if not memory_id or not self.confirm(memory_id):
            return None
        return {**item, "status": "active"}

    def archive_latest_pending(
        self,
        *,
        category: str | None = None,
        index: int | None = None,
    ) -> dict[str, object] | None:
        item = self._pending_item(category=category, index=index)
        if item is None:
            return None
        memory_id = str(item.get("id") or "")
        if not memory_id or not self.archive(memory_id):
            return None
        return {**item, "status": "archived"}

    def confirm_pending(
        self,
        *,
        category: str | None = None,
    ) -> list[dict[str, object]]:
        return self._mutate_all_pending(category=category, operation="confirm")

    def archive_pending(
        self,
        *,
        category: str | None = None,
    ) -> list[dict[str, object]]:
        return self._mutate_all_pending(category=category, operation="archive")

    def update_content(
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
            before = self._item(memory_id)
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
                after = self._item(memory_id)
                self._append_audit(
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

    def audit(self) -> list[dict[str, object]]:
        return self._audit.list_records()

    def audit_count(self) -> int:
        return self._audit.count_records()

    def corruption_status(self) -> list[dict[str, object]]:
        return self._store.corruption_status()

    def audit_corruption_status(self) -> list[dict[str, object]]:
        return self._audit.corruption_status()

    def rebuild_index(self) -> int:
        with self._state_lock:
            count = self._store.rebuild_index()
        self._publish_event(EventType.MEMORY_INDEX_REBUILT, {"count": count})
        return count

    def reload(self) -> None:
        with self._state_lock:
            self._store.invalidate_caches()
            self._last_created_at = None

    def _mutate_all_pending(
        self,
        *,
        category: str | None,
        operation: str,
    ) -> list[dict[str, object]]:
        changed: list[dict[str, object]] = []
        while True:
            batch = self._pending_batch(category=category)
            if not batch:
                break
            progressed = False
            for item in reversed(batch):
                memory_id = str(item.get("id") or "")
                if not memory_id:
                    continue
                success = (
                    self.confirm(memory_id)
                    if operation == "confirm"
                    else self.archive(memory_id)
                )
                if success:
                    status = "active" if operation == "confirm" else "archived"
                    changed.append({**item, "status": status})
                    progressed = True
            if not progressed:
                break
        return changed

    def _pending_batch(
        self,
        *,
        category: str | None = None,
    ) -> list[dict[str, object]]:
        result = self.page(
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

    def _pending_item(
        self,
        *,
        category: str | None,
        index: int | None,
    ) -> dict[str, object] | None:
        target_category = (category or "").strip().lower()
        first = self.page(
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
        elif index < 1 or index > total:
            return None
        else:
            rank_from_newest = total - index + 1
        target_page = ((rank_from_newest - 1) // MEMORY_MUTATION_BATCH_SIZE) + 1
        offset = (rank_from_newest - 1) % MEMORY_MUTATION_BATCH_SIZE
        result = (
            first
            if target_page == 1
            else self.page(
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

    def _item(self, memory_id: str) -> dict[str, object] | None:
        return self._store.find_memory_item(memory_id)

    def _append_audit(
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

    def _next_created_at(self) -> datetime:
        created_at = datetime.now(timezone.utc)
        if self._last_created_at is None:
            self._last_created_at = self._store.latest_valid_created_at()
        if self._last_created_at is not None and created_at <= self._last_created_at:
            created_at = self._last_created_at + timedelta(microseconds=1)
        self._last_created_at = created_at
        return created_at
