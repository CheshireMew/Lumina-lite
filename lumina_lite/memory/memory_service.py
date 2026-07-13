from __future__ import annotations

import threading
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from lumina_lite.companion.assessment import derive_relationship_state
from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.memory.evidence import MemoryEvidence, normalize_memory_evidence
from lumina_lite.memory.markdown_store import MEMORY_ENTRY_SEPARATOR, MarkdownMemoryStore
from lumina_lite.memory.schemas import MemoryContextPack
from lumina_lite.observability import current_observability_context

STABLE_SECTION_CHAR_LIMIT = 4_000
EPISODE_CONTEXT_CHAR_LIMIT = 6_000
RECENT_EPISODE_CONTEXT_CHAR_LIMIT = 4_000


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
        self._events = event_bus
        self._state_lock = threading.RLock()
        self._recent_turn_limit = recent_turn_limit
        self._last_turn_created_at: datetime | None = None
        self._last_memory_created_at: datetime | None = None
        self._store.ensure_initialized()

    def reconfigure(self, *, recent_turn_limit: int) -> None:
        if recent_turn_limit < 1:
            raise ValueError("recent_turn_limit must be positive")
        with self._state_lock:
            self._recent_turn_limit = recent_turn_limit

    @property
    def recent_turn_limit(self) -> int:
        with self._state_lock:
            return self._recent_turn_limit

    def build_context(self, query: str) -> str:
        return self.build_memory_context_pack(query).full_text()

    def build_memory_context_pack(self, query: str) -> MemoryContextPack:
        snapshot = self._store.read_snapshot()
        sections = self._store.read_stable_sections(snapshot=snapshot)
        user_profile = _bounded_context(
            _build_user_profile_view(
                facts=sections.get("profile", ""),
                preferences=sections.get("preferences", ""),
                instructions=sections.get("instructions", ""),
            ),
            STABLE_SECTION_CHAR_LIMIT,
        )
        character_profile = _bounded_context(
            _build_character_profile_view(sections.get("character", "")),
            STABLE_SECTION_CHAR_LIMIT,
        )
        relationship = _bounded_context(sections.get("relationship", ""), STABLE_SECTION_CHAR_LIMIT)
        return MemoryContextPack(
            user_profile=user_profile,
            character_profile=character_profile,
            relationship=relationship,
            relationship_summary=_summarize_relationship_context(relationship),
            relationship_card=_build_relationship_state_card(
                relationship_context=relationship,
                user_profile_context=user_profile,
            ),
            episodes=_bounded_context(
                self._store.search_episodes(query, snapshot=snapshot),
                EPISODE_CONTEXT_CHAR_LIMIT,
            ),
            recent_episodes=_bounded_context(
                self._store.read_recent_episodes(snapshot=snapshot),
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
        return self._store.list_history_turns(effective_limit, before=before)

    def search_history_turns(self, query: str, limit: int = 5) -> list[dict[str, object]]:
        return self._store.search_history_turns(query, limit)

    def history_dates(self) -> list[str]:
        return self._store.list_history_dates()

    def history_for_date(self, day: str) -> list[dict[str, object]]:
        return self._store.list_history_turns_for_date(day)

    @property
    def root(self) -> Path:
        return self._store.root

    def list_history_turns_after(
        self,
        turn_id: str,
        *,
        limit: int | None = None,
    ) -> list[dict[str, object]]:
        return self._store.list_history_turns_after(turn_id, limit=limit)

    def clear_history(self) -> int:
        with self._state_lock:
            cleared_turns = self._store.clear_history()
            self._last_turn_created_at = None
        return cleared_turns

    def list_memory_items(
        self,
        *,
        include_pending: bool = False,
        include_archived: bool = False,
    ) -> list[dict[str, str]]:
        items = self._store.list_memory_items(include_archived=include_pending or include_archived)
        allowed_statuses = {"active"}
        if include_pending:
            allowed_statuses.add("pending")
        if include_archived:
            allowed_statuses.add("archived")
        visible_items = [item for item in items if item.get("status") in allowed_statuses]
        return _annotate_memory_items(visible_items, all_items=items)

    def list_role_evidence_candidates(self) -> list[dict[str, object]]:
        """Expose active Markdown memories with provenance for Role Harness."""

        snapshot = self._store.read_snapshot()
        return [
            {
                "id": item.id,
                "category": item.category,
                "status": item.status,
                "source": item.source,
                "content": item.content,
                "evidence": [evidence.to_dict() for evidence in item.evidence],
            }
            for item in snapshot.items
            if item.status == "active"
        ]

    def record_turn(
        self,
        *,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
        role_metadata: dict[str, object] | None = None,
    ) -> str:
        created_at = self._next_turn_created_at()
        turn_id = self._store.append_history_turn(
            context=context,
            user_message=user_message,
            assistant_message=assistant_message,
            created_at=created_at,
            role_metadata=role_metadata,
        )
        self._events.publish(
            EventType.MEMORY_TURN_RECORDED,
            {"turn_id": turn_id, "session_id": context.session_id},
        )
        return turn_id

    def create_memory_item(
        self,
        *,
        category: str,
        content: str,
        source: str = "manual",
        confidence: float = 1.0,
        status: str = "active",
        episode_type: str = "",
        evidence: Iterable[MemoryEvidence] = (),
        reason: str = "",
        batch_id: str = "",
    ) -> str:
        memory_id = self._store.append_memory_item(
            category=category,
            content=content,
            source=source,
            confidence=confidence,
            status=status,
            episode_type=episode_type,
            evidence=normalize_memory_evidence(evidence),
            created_at=self._next_memory_created_at(),
        )
        self._events.publish(
            EventType.MEMORY_ITEM_CREATED,
            {"memory_id": memory_id, "category": category, "status": status},
        )
        if status == "pending":
            self._events.publish(EventType.MEMORY_ITEM_PENDING, {"memory_id": memory_id, "category": category})
        self._append_memory_audit(
            operation="create",
            memory_id=memory_id,
            category=category,
            source=source,
            before=None,
            after={"status": status, "content": content},
            evidence=evidence,
            reason=reason,
            batch_id=batch_id,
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
        before = self._memory_item_by_id(memory_id)
        archived = self._store.archive_memory_item(memory_id)
        if archived:
            self._events.publish(EventType.MEMORY_ITEM_ARCHIVED, {"memory_id": memory_id})
            self._append_memory_audit(
                operation="archive",
                memory_id=memory_id,
                category=str((before or {}).get("category") or ""),
                source=source,
                before=before,
                after={**(before or {}), "status": "archived"},
                evidence=evidence,
                reason=reason,
                batch_id=batch_id,
            )
        return archived

    def confirm_memory_item(self, memory_id: str, *, source: str = "manual") -> bool:
        before = self._memory_item_by_id(memory_id)
        confirmed = self._store.confirm_memory_item(memory_id)
        if confirmed:
            self._events.publish(EventType.MEMORY_ITEM_CONFIRMED, {"memory_id": memory_id})
            self._append_memory_audit(
                operation="confirm",
                memory_id=memory_id,
                category=str((before or {}).get("category") or ""),
                source=source,
                before=before,
                after={**(before or {}), "status": "active"},
                reason="用户确认待定记忆",
            )
        return confirmed

    def confirm_latest_pending_memory(
        self,
        *,
        category: str | None = None,
        index: int | None = None,
    ) -> dict[str, str] | None:
        pending_items = self._pending_memory_items(category=category)
        item = _select_pending_memory_item(pending_items, index=index)
        if item is None:
            return None
        memory_id = item.get("id", "")
        if not memory_id or not self.confirm_memory_item(memory_id):
            return None
        return {**item, "status": "active"}

    def archive_latest_pending_memory(
        self,
        *,
        category: str | None = None,
        index: int | None = None,
    ) -> dict[str, str] | None:
        pending_items = self._pending_memory_items(category=category)
        item = _select_pending_memory_item(pending_items, index=index)
        if item is None:
            return None
        memory_id = item.get("id", "")
        if not memory_id or not self.archive_memory_item(memory_id):
            return None
        return {**item, "status": "archived"}

    def confirm_pending_memories(self, *, category: str | None = None) -> list[dict[str, str]]:
        confirmed_items: list[dict[str, str]] = []
        for item in self._pending_memory_items(category=category):
            memory_id = item.get("id", "")
            if memory_id and self.confirm_memory_item(memory_id):
                confirmed_items.append({**item, "status": "active"})
        return confirmed_items

    def archive_pending_memories(self, *, category: str | None = None) -> list[dict[str, str]]:
        archived_items: list[dict[str, str]] = []
        for item in self._pending_memory_items(category=category):
            memory_id = item.get("id", "")
            if memory_id and self.archive_memory_item(memory_id):
                archived_items.append({**item, "status": "archived"})
        return archived_items

    def _pending_memory_items(self, *, category: str | None = None) -> list[dict[str, str]]:
        target_category = (category or "").strip().lower()
        return [
            item
            for item in self.list_memory_items(include_pending=True)
            if item.get("status") == "pending"
            and (not target_category or item.get("category") == target_category)
        ]

    def update_memory_item_content(
        self,
        memory_id: str,
        content: str,
        *,
        source: str = "manual",
        evidence: Iterable[MemoryEvidence] = (),
        reason: str = "",
        batch_id: str = "",
    ) -> bool:
        before = self._memory_item_by_id(memory_id)
        normalized_evidence = normalize_memory_evidence(evidence)
        updated = self._store.update_memory_item_content(
            memory_id,
            content,
            evidence=normalized_evidence,
        )
        if updated:
            self._events.publish(EventType.MEMORY_ITEM_UPDATED, {"memory_id": memory_id})
            self._append_memory_audit(
                operation="update",
                memory_id=memory_id,
                category=str((before or {}).get("category") or ""),
                source=source,
                before=before,
                after={**(before or {}), "content": content},
                evidence=normalized_evidence,
                reason=reason,
                batch_id=batch_id,
            )
        return updated

    def memory_audit(self) -> list[dict[str, object]]:
        return self._store.list_memory_audit()

    def _memory_item_by_id(self, memory_id: str) -> dict[str, object] | None:
        return next(
            (
                dict(item)
                for item in self._store.list_memory_items(include_archived=True)
                if item.get("id") == memory_id
            ),
            None,
        )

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
        self._store.append_memory_audit(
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
                "evidence": [item.to_dict() for item in normalize_memory_evidence(evidence)],
                "reason": reason,
                "before": before,
                "after": after,
            }
        )

    def rebuild_index(self) -> int:
        count = self._store.rebuild_index()
        self._events.publish(EventType.MEMORY_INDEX_REBUILT, {"count": count})
        return count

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
            if self._last_memory_created_at is not None and created_at <= self._last_memory_created_at:
                created_at = self._last_memory_created_at + timedelta(microseconds=1)
            self._last_memory_created_at = created_at
            return created_at

def _annotate_memory_items(
    items: list[dict[str, str]],
    *,
    all_items: list[dict[str, str]],
) -> list[dict[str, str]]:
    active_relationships = [
        item
        for item in all_items
        if item.get("category") == "relationship" and item.get("status") == "active"
    ]
    annotated: list[dict[str, str]] = []
    for item in items:
        next_item = dict(item)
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


def _pending_relationship_explanation() -> str:
    return "这看起来会调整已有关系记忆；确认后才进入上下文，不确认就不会影响后续回应。"


def _latest_memory_content(items: list[dict[str, str]], *, limit: int = 120) -> str:
    if not items:
        return ""
    return _truncate_memory_content(str(items[-1].get("content") or ""), limit=limit)


def _truncate_memory_content(text: str, *, limit: int = 120) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _select_pending_memory_item(
    pending_items: list[dict[str, str]],
    *,
    index: int | None,
) -> dict[str, str] | None:
    if not pending_items:
        return None
    if index is None:
        return pending_items[-1]
    if index < 1 or index > len(pending_items):
        return None
    return pending_items[index - 1]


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


def _build_relationship_state_card(
    *,
    relationship_context: str,
    user_profile_context: str,
) -> str:
    state = derive_relationship_state(
        relationship_context=relationship_context,
        user_profile_context=user_profile_context,
    )
    if state.is_empty() and not relationship_context.strip():
        return ""
    lines = [
        f"关系角色：{_relationship_role_label(state.role)}",
        f"关系阶段：{_relationship_stage_label(state.stage)}",
    ]
    if state.focus:
        lines.append(f"共同重点：{state.focus}")
    if state.contract:
        lines.append(f"相处约定：{state.contract}")
    if not state.focus and relationship_context.strip():
        summary = _summarize_relationship_context(relationship_context, max_items=3, max_chars=240)
        if summary:
            lines.append("当前关系摘要：")
            lines.extend(summary.splitlines())
    return "\n".join(lines)


def _build_user_profile_view(*, facts: str, preferences: str, instructions: str) -> str:
    return _build_derived_view(
        (
            ("用户事实", facts),
            ("互动偏好", preferences),
            ("长期约定", instructions),
        )
    )


def _build_character_profile_view(character_traits: str) -> str:
    return _build_derived_view((("相处中逐渐形成的角色特质", character_traits),))


def _build_derived_view(sections: Iterable[tuple[str, str]]) -> str:
    blocks: list[str] = []
    for title, source in sections:
        items = _readable_memory_items(source)
        if not items:
            continue
        blocks.append("\n".join((f"{title}：", *(f"- {item}" for item in items))))
    return "\n\n".join(blocks)


def _relationship_role_label(role: str) -> str:
    return {
        "long_term_companion": "长期伙伴",
        "companion": "陪伴者",
    }.get(role, role or "陪伴者")


def _relationship_stage_label(stage: str) -> str:
    return {
        "established": "已建立",
        "new": "新的关系",
    }.get(stage, stage or "新的关系")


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
