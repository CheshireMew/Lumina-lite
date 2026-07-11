from __future__ import annotations

import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from lumina_lite.companion.assessment import CompanionTurnAssessment, derive_relationship_state
from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.memory.markdown_store import MEMORY_ENTRY_SEPARATOR, MarkdownMemoryStore
from lumina_lite.memory.schemas import MemoryCapture, MemoryContextPack, MemoryWriteCandidate

TASK_PHASE_SUMMARY_THRESHOLD = 3
STABLE_SECTION_CHAR_LIMIT = 4_000
EPISODE_CONTEXT_CHAR_LIMIT = 6_000
RECENT_EPISODE_CONTEXT_CHAR_LIMIT = 4_000
RECENT_TURNS_CONTEXT_CHAR_LIMIT = 8_000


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
        overflow_strategy: str = "slide",
    ) -> None:
        self._store = store
        self._events = event_bus
        self._state_lock = threading.RLock()
        self._recent_turn_limit = recent_turn_limit
        self._overflow_strategy = overflow_strategy if overflow_strategy in {"slide", "reset"} else "slide"
        self._context_reset_at: datetime | None = None
        self._turns_since_reset = 0
        self._last_turn_created_at: datetime | None = None
        self._last_memory_created_at: datetime | None = None
        self._store.ensure_initialized()

    def reconfigure(self, *, recent_turn_limit: int, overflow_strategy: str) -> None:
        if recent_turn_limit < 1:
            raise ValueError("recent_turn_limit must be positive")
        if overflow_strategy not in {"slide", "reset"}:
            raise ValueError("overflow_strategy must be slide or reset")
        with self._state_lock:
            self._recent_turn_limit = recent_turn_limit
            self._overflow_strategy = overflow_strategy
            self._context_reset_at = None
            self._turns_since_reset = 0

    def build_context(self, query: str) -> str:
        return self.build_memory_context_pack(query).full_text()

    def build_memory_context_pack(self, query: str) -> MemoryContextPack:
        snapshot = self._store.read_snapshot()
        sections = self._store.read_stable_sections(snapshot=snapshot)
        profile = _bounded_context(sections.get("profile", ""), STABLE_SECTION_CHAR_LIMIT)
        relationship = _bounded_context(sections.get("relationship", ""), STABLE_SECTION_CHAR_LIMIT)
        preferences = _bounded_context(sections.get("preferences", ""), STABLE_SECTION_CHAR_LIMIT)
        instructions = _bounded_context(sections.get("instructions", ""), STABLE_SECTION_CHAR_LIMIT)
        return MemoryContextPack(
            profile=profile,
            relationship=relationship,
            relationship_summary=_summarize_relationship_context(relationship),
            relationship_card=_build_relationship_state_card(
                relationship_context=relationship,
                preferences_context=preferences,
                instructions_context=instructions,
            ),
            preferences=preferences,
            instructions=instructions,
            episodes=_bounded_context(
                self._store.search_episodes(query, snapshot=snapshot),
                EPISODE_CONTEXT_CHAR_LIMIT,
            ),
            recent_episodes=_bounded_context(
                self._store.read_recent_episodes(snapshot=snapshot),
                RECENT_EPISODE_CONTEXT_CHAR_LIMIT,
                keep_tail=True,
            ),
            recent_turns=_bounded_context(
                self.get_recent_turns_text(),
                RECENT_TURNS_CONTEXT_CHAR_LIMIT,
                keep_tail=True,
            ),
        )

    def get_recent_turns_text(self) -> str:
        with self._state_lock:
            since = self._context_reset_at if self._overflow_strategy == "reset" else None
            limit = self._recent_turn_limit
        return self._store.read_recent_turns(limit, since=since)

    def list_recent_turns(self, limit: int | None = None) -> list[dict[str, object]]:
        with self._state_lock:
            effective_limit = limit or self._recent_turn_limit
        return self._store.list_history_turns(effective_limit)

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

    def reset_session_context(self) -> None:
        with self._state_lock:
            reset_at = datetime.now(timezone.utc)
            self._context_reset_at = reset_at
            self._turns_since_reset = 0
        self._events.publish(EventType.MEMORY_CONTEXT_RESET, {"at": reset_at.isoformat()})

    def record_turn(
        self,
        *,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
    ) -> str:
        created_at = self._next_turn_created_at()
        turn_id = self._store.append_history_turn(
            context=context,
            user_message=user_message,
            assistant_message=assistant_message,
            created_at=created_at,
        )
        self._advance_context_window(created_at)
        self._events.publish(EventType.MEMORY_TURN_RECORDED, {"turn_id": turn_id})
        return turn_id

    def create_memory_item(
        self,
        *,
        category: str,
        content: str,
        source: str = "manual",
        confidence: float = 1.0,
        status: str = "active",
    ) -> str:
        memory_id = self._store.append_memory_item(
            category=category,
            content=content,
            source=source,
            confidence=confidence,
            status=status,
            created_at=self._next_memory_created_at(),
        )
        self._events.publish(
            EventType.MEMORY_ITEM_CREATED,
            {"memory_id": memory_id, "category": category, "status": status},
        )
        if status == "pending":
            self._events.publish(EventType.MEMORY_ITEM_PENDING, {"memory_id": memory_id, "category": category})
        return memory_id

    def archive_memory_item(self, memory_id: str) -> bool:
        archived = self._store.archive_memory_item(memory_id)
        if archived:
            self._events.publish(EventType.MEMORY_ITEM_ARCHIVED, {"memory_id": memory_id})
        return archived

    def confirm_memory_item(self, memory_id: str) -> bool:
        confirmed = self._store.confirm_memory_item(memory_id)
        if confirmed:
            self._events.publish(EventType.MEMORY_ITEM_CONFIRMED, {"memory_id": memory_id})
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

    def update_memory_item_content(self, memory_id: str, content: str) -> bool:
        updated = self._store.update_memory_item_content(memory_id, content)
        if updated:
            self._events.publish(EventType.MEMORY_ITEM_UPDATED, {"memory_id": memory_id})
        return updated

    def record_task_result(self, *, goal: str, result: str) -> str:
        memory_id = self.create_memory_item(
            category="task",
            content=f"{goal}\n\n{result}",
            source="agent_task",
            confidence=1.0,
        )
        self._maybe_record_task_phase_summary()
        return memory_id

    def capture_companion_turn_memory(
        self,
        *,
        user_message: str,
        assistant_message: str,
        assessment: CompanionTurnAssessment,
        source: str = "companion_turn",
    ) -> list[MemoryCapture]:
        captures: list[MemoryCapture] = []
        existing = self.build_memory_context_pack(user_message)
        review_items = self.list_memory_items(include_pending=True)
        plans = _build_memory_write_plans(
            user_message=user_message,
            assistant_message=assistant_message,
            assessment=assessment,
            active_items=review_items,
        )
        for plan in plans:
            candidate = plan.candidate
            for memory_id in plan.archive_ids:
                self.archive_memory_item(memory_id)
            if _candidate_already_listed(candidate, review_items):
                continue
            if _candidate_already_recorded(candidate, existing):
                continue
            capture_source = source or candidate.source
            memory_id = self.create_memory_item(
                category=candidate.category,
                content=candidate.content,
                source=capture_source,
                confidence=candidate.confidence,
                status=plan.status,
            )
            captures.append(
                MemoryCapture(
                    memory_id=memory_id,
                    category=candidate.category,
                    source=capture_source,
                    content=candidate.content,
                    status=plan.status,
                    explanation=_memory_write_explanation(
                        candidate=candidate,
                        status=plan.status,
                        active_items=review_items,
                    ),
                )
            )
        if captures:
            self._events.publish(
                EventType.COMPANION_MEMORY_CAPTURED,
                {
                    "memory_ids": [capture.memory_id for capture in captures],
                    "memory_updates": [capture.to_dict() for capture in captures],
                    "categories": [capture.category for capture in captures],
                    "source": source,
                },
            )
        return captures

    def rebuild_index(self) -> int:
        count = self._store.rebuild_index()
        self._events.publish(EventType.MEMORY_INDEX_REBUILT, {"count": count})
        return count

    def _advance_context_window(self, created_at: datetime) -> None:
        context_reset = False
        with self._state_lock:
            if self._overflow_strategy != "reset" or self._recent_turn_limit <= 0:
                return
            self._turns_since_reset += 1
            if self._turns_since_reset >= self._recent_turn_limit:
                self._context_reset_at = created_at
                self._turns_since_reset = 0
                context_reset = True
        if context_reset:
            self._events.publish(EventType.MEMORY_CONTEXT_RESET, {"at": created_at.isoformat()})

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

    def _maybe_record_task_phase_summary(self) -> str | None:
        task_items = [item for item in self.list_memory_items() if item.get("category") == "task"]
        if len(task_items) < TASK_PHASE_SUMMARY_THRESHOLD:
            return None
        phase_items = task_items[-TASK_PHASE_SUMMARY_THRESHOLD:]
        phase_summary = _build_task_phase_summary(phase_items)
        if not phase_summary:
            return None
        phase_id = self.create_memory_item(
            category="episode",
            content=phase_summary,
            source="task_phase_summary",
            confidence=0.92,
        )
        for item in phase_items:
            memory_id = item.get("id", "")
            if memory_id:
                self.archive_memory_item(memory_id)
        self._events.publish(
            EventType.MEMORY_TASK_PHASE_SUMMARY_CREATED,
            {
                "memory_id": phase_id,
                "source_memory_ids": [item.get("id", "") for item in phase_items if item.get("id")],
            },
        )
        return phase_id


@dataclass(frozen=True)
class _MemoryWritePlan:
    candidate: MemoryWriteCandidate
    archive_ids: tuple[str, ...] = ()
    status: str = "active"


def _build_memory_write_plans(
    *,
    user_message: str,
    assistant_message: str,
    assessment: CompanionTurnAssessment,
    active_items: list[dict[str, str]],
) -> list[_MemoryWritePlan]:
    plans = _build_memory_correction_plans(user_message, active_items)
    existing_relationship = any(
        item.get("category") == "relationship" and item.get("status") == "active"
        for item in active_items
    )
    for candidate in _build_companion_memory_candidates(
        user_message=user_message,
        assistant_message=assistant_message,
        assessment=assessment,
    ):
        status = (
            "pending"
            if (
                candidate.category == "relationship"
                and existing_relationship
                and _looks_like_relationship_change(user_message)
            )
            else "active"
        )
        plans.append(_MemoryWritePlan(candidate, status=status))
    return _dedupe_memory_write_plans(plans)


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


def _memory_write_explanation(
    *,
    candidate: MemoryWriteCandidate,
    status: str,
    active_items: list[dict[str, str]],
) -> str:
    if status != "pending" or candidate.category != "relationship":
        return ""
    if not any(item.get("category") == "relationship" and item.get("status") == "active" for item in active_items):
        return ""
    return _pending_relationship_explanation()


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


def _build_memory_correction_plans(
    user_message: str,
    active_items: list[dict[str, str]],
) -> list[_MemoryWritePlan]:
    pairs = _explicit_correction_pairs(user_message)
    if not pairs:
        return []

    plans: list[_MemoryWritePlan] = []
    for old_text, new_text in pairs:
        for item in active_items:
            content = item.get("content", "")
            category = item.get("category", "")
            memory_id = item.get("id", "")
            if not category or not memory_id or old_text not in content:
                continue
            updated = content.replace(old_text, new_text, 1).strip()
            if not updated or updated == content:
                continue
            plans.append(
                _MemoryWritePlan(
                    candidate=MemoryWriteCandidate(
                        category=category,
                        content=updated,
                        source="memory_correction",
                        confidence=0.88,
                    ),
                    archive_ids=(memory_id,),
                )
            )
    return plans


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


def _build_companion_memory_candidates(
    *,
    user_message: str,
    assistant_message: str,
    assessment: CompanionTurnAssessment,
) -> list[MemoryWriteCandidate]:
    text = user_message.strip()
    if not text:
        return []

    candidates: list[MemoryWriteCandidate] = []
    profile_text = _matching_clause(text, _PROFILE_MARKERS)
    if profile_text:
        candidates.append(
            MemoryWriteCandidate(
                category="profile",
                content=f"用户自述：{profile_text}",
                confidence=0.78,
            )
        )
    for relationship_text in _relationship_clauses(text):
        candidates.append(
            MemoryWriteCandidate(
                category="relationship",
                content=f"关系定位：{relationship_text}",
                confidence=0.82,
            )
        )
    for feedback_text in _interaction_feedback_clauses(text):
        candidates.append(
            MemoryWriteCandidate(
                category="relationship",
                content=f"相处反馈：{feedback_text}",
                confidence=0.74,
            )
        )
    preference_text = _matching_clause(text, _PREFERENCE_MARKERS)
    if preference_text:
        candidates.append(
            MemoryWriteCandidate(
                category="preference",
                content=f"用户偏好：{preference_text}",
                confidence=0.80,
            )
        )
    instruction_text = _matching_clause(text, _INSTRUCTION_MARKERS)
    if instruction_text:
        candidates.append(
            MemoryWriteCandidate(
                category="instruction",
                content=f"长期互动指令：{instruction_text}",
                confidence=0.76,
            )
        )
    for state_text in _user_state_clauses(text, assessment):
        content = f"用户状态：{state_text}"
        reply = assistant_message.strip()
        if reply:
            content += f"\n\n当时回应：{reply}"
        candidates.append(
            MemoryWriteCandidate(
                category="episode",
                content=content,
                confidence=0.66,
            )
        )

    if candidates:
        return _dedupe_candidates(candidates)

    if assessment.memory_action != "consolidate_candidate" or assessment.intent == "agent_request":
        return []

    content = f"用户这轮提到：{text}"
    reply = assistant_message.strip()
    if reply:
        content += f"\n\n当时回应：{reply}"
    return [
        MemoryWriteCandidate(
            category="episode",
            content=content,
            confidence=0.62,
        )
    ]


def _candidate_already_recorded(candidate: MemoryWriteCandidate, existing: MemoryContextPack) -> bool:
    if candidate.category == "profile":
        target = existing.profile
    elif candidate.category == "relationship":
        target = existing.relationship
    elif candidate.category == "preference":
        target = existing.preferences
    elif candidate.category == "instruction":
        target = existing.instructions
    else:
        target = existing.episodes
    return bool(candidate.content.strip() and candidate.content.strip() in target)


def _candidate_already_listed(candidate: MemoryWriteCandidate, items: list[dict[str, str]]) -> bool:
    content = candidate.content.strip()
    if not content:
        return False
    return any(
        item.get("category") == candidate.category
        and item.get("content", "").strip() == content
        and item.get("status") in {"active", "pending"}
        for item in items
    )


def _dedupe_memory_write_plans(plans: list[_MemoryWritePlan]) -> list[_MemoryWritePlan]:
    merged: dict[tuple[str, str], _MemoryWritePlan] = {}
    order: list[tuple[str, str]] = []
    for plan in plans:
        key = (plan.candidate.category, plan.candidate.content)
        if key not in merged:
            merged[key] = plan
            order.append(key)
            continue
        current = merged[key]
        archive_ids = tuple(dict.fromkeys((*current.archive_ids, *plan.archive_ids)))
        status = "pending" if "pending" in {current.status, plan.status} else current.status
        merged[key] = _MemoryWritePlan(candidate=current.candidate, archive_ids=archive_ids, status=status)
    return [merged[key] for key in order]


def _dedupe_candidates(candidates: list[MemoryWriteCandidate]) -> list[MemoryWriteCandidate]:
    seen: set[tuple[str, str]] = set()
    result: list[MemoryWriteCandidate] = []
    for candidate in candidates:
        key = (candidate.category, candidate.content)
        if key in seen:
            continue
        seen.add(key)
        result.append(candidate)
    return result


def _contains_any(text: str, markers: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(marker in text or marker in lowered for marker in markers)


def _matching_clause(text: str, markers: tuple[str, ...]) -> str:
    for clause in _split_memory_clauses(text):
        if _contains_any(clause, markers):
            return clause
    return ""


def _relationship_clauses(text: str) -> list[str]:
    clauses: list[str] = []
    for clause in _split_memory_clauses(text):
        if _contains_any(clause, _RELATIONSHIP_MARKERS) or _looks_like_project_companion_goal(clause):
            clauses.append(clause)
    return _dedupe_texts(clauses)


def _interaction_feedback_clauses(text: str) -> list[str]:
    clauses: list[str] = []
    for clause in _split_memory_clauses(text):
        if _contains_any(clause, _RELATIONSHIP_MARKERS):
            continue
        if _contains_any(clause, _INTERACTION_FEEDBACK_MARKERS):
            clauses.append(clause)
    return _dedupe_texts(clauses)


def _user_state_clauses(text: str, assessment: CompanionTurnAssessment) -> list[str]:
    if assessment.intent == "agent_request":
        return []
    if assessment.emotion not in {"low", "frustrated"}:
        return []

    clauses: list[str] = []
    for clause in _split_memory_clauses(text):
        if _contains_any(clause, _PERSISTENT_STATE_MARKERS) and _contains_any(clause, _USER_STATE_MARKERS):
            clauses.append(clause)
    return _dedupe_texts(clauses)


def _looks_like_project_companion_goal(clause: str) -> bool:
    return _contains_any(clause, _PROJECT_GOAL_MARKERS) and _contains_any(clause, _COMPANION_GOAL_MARKERS)


def _looks_like_relationship_change(text: str) -> bool:
    return _contains_any(text, _RELATIONSHIP_CHANGE_MARKERS) and (
        _contains_any(text, _RELATIONSHIP_MARKERS)
        or _contains_any(text, _PROJECT_GOAL_MARKERS)
        or _contains_any(text, _COMPANION_GOAL_MARKERS)
    )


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


def _build_task_phase_summary(items: list[dict[str, str]]) -> str:
    if not items:
        return ""
    goals = _dedupe_texts([_task_goal_from_item(item) for item in items])
    source_ids = [item.get("id", "").strip() for item in items if item.get("id", "").strip()]
    next_steps = _dedupe_texts(
        step
        for item in items
        for step in _task_next_steps(item.get("content", ""))
    )
    status_text = _task_phase_status_text(items)
    lines = [
        "阶段任务摘要：",
        f"- 覆盖任务：{_join_limited(goals, fallback='未命名任务')}",
        f"- 我们完成了什么：连续完成或记录了 {len(items)} 个任务，已经合并为一段共同阶段经历。",
        f"- 结果状态：{status_text}",
        f"- 下一步：{_join_limited(next_steps, fallback='继续基于这个阶段结果推进。')}",
        f"- 来源任务：{', '.join(source_ids)}",
    ]
    return "\n".join(lines)


def _task_goal_from_item(item: dict[str, str]) -> str:
    content = item.get("content", "")
    for line in content.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:120]
    memory_id = item.get("id", "").strip()
    return memory_id or "未命名任务"


def _task_next_steps(content: str) -> list[str]:
    steps: list[str] = []
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        for marker in ("- 下一步:", "- 下一步：", "下一步:", "下一步："):
            if line.startswith(marker):
                value = line[len(marker) :].strip()
                if value:
                    steps.append(value)
                break
    return steps


def _task_phase_status_text(items: list[dict[str, str]]) -> str:
    failed_goals: list[str] = []
    blocked_goals: list[str] = []
    for item in items:
        content = item.get("content", "").lower()
        goal = _task_goal_from_item(item)
        if any(marker in content for marker in ("status: failed", "结果状态: 未完成", "结果状态：未完成", "failed")):
            failed_goals.append(goal)
        elif any(marker in content for marker in ("blocked", "error", "失败", "阻塞")):
            blocked_goals.append(goal)
    if failed_goals:
        return f"包含未完成或失败任务：{_join_limited(failed_goals)}。"
    if blocked_goals:
        return f"包含需要后续处理的阻塞：{_join_limited(blocked_goals)}。"
    return "这些任务已经完成或记录完毕，没有记录到阻塞。"


def _join_limited(values: list[str], *, fallback: str = "", max_items: int = 5, max_chars: int = 240) -> str:
    selected = [value.strip() for value in values if value.strip()][:max_items]
    if not selected:
        return fallback
    text = "；".join(selected)
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip("；,， ") + "…"


def _split_memory_clauses(text: str) -> list[str]:
    parts = re.split(r"[，,。；;！!？?\n]+", text)
    return [part.strip() for part in parts if part.strip()]


def _explicit_correction_pairs(text: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for match in re.finditer(
        r"(?:不是|并不是)(?P<old>[^，,。；;！!？?\n]{2,80})[，,；;\s]*(?:而是|(?:我|我们|这个项目|项目|它)?是)(?P<new>[^，,。；;！!？?\n]{2,120})",
        text,
    ):
        old_text = _normalize_correction_phrase(match.group("old"))
        new_text = _normalize_correction_phrase(match.group("new"))
        if old_text and new_text and old_text != new_text:
            pairs.append((old_text, new_text))
    return _dedupe_correction_pairs(pairs)


def _normalize_correction_phrase(value: str) -> str:
    trim_chars = " ：:，,。；;！!？?\n\t "
    return value.strip(trim_chars)


def _dedupe_correction_pairs(values: list[tuple[str, str]]) -> list[tuple[str, str]]:
    seen: set[tuple[str, str]] = set()
    result: list[tuple[str, str]] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


_PROFILE_MARKERS = (
    "我叫",
    "我的名字",
    "我是",
    "我在做",
    "我正在",
    "我的项目",
)

_RELATIONSHIP_MARKERS = (
    "我希望你",
    "我想让你",
    "你要像",
    "我们的关系",
    "长期伙伴",
    "陪伴我",
)

_PROJECT_GOAL_MARKERS = (
    "我们这个项目",
    "这个项目",
    "产品北极星",
    "最终目标",
    "目标应该",
    "追求的方向",
)

_COMPANION_GOAL_MARKERS = (
    "有记忆",
    "有温度",
    "虚拟伴侣",
    "长期陪伴",
    "陪伴用户",
)

_RELATIONSHIP_CHANGE_MARKERS = (
    "改成",
    "改为",
    "调整为",
    "调整成",
    "重新定义",
    "换成",
    "以后方向",
    "新的方向",
    "方向变成",
    "目标改",
)

_PREFERENCE_MARKERS = (
    "我喜欢",
    "我不喜欢",
    "我偏好",
    "我更喜欢",
    "我希望默认",
    "默认用",
    "用中文",
    "直接说",
)

_INSTRUCTION_MARKERS = (
    "以后请",
    "以后你",
    "请记住",
    "记住",
    "必须",
    "每次",
)

_INTERACTION_FEEDBACK_MARKERS = (
    "太像工单",
    "像工单",
    "太冷",
    "有点冷",
    "太啰嗦",
    "太官方",
    "太机械",
    "太快给方案",
    "没有接住",
    "先接住",
    "更像伙伴",
)

_PERSISTENT_STATE_MARKERS = (
    "最近",
    "这段时间",
    "一直",
    "总是",
    "经常",
    "每次",
    "长期",
    "连续",
)

_USER_STATE_MARKERS = (
    "焦虑",
    "压力",
    "难受",
    "低落",
    "不安",
    "心慌",
    "害怕",
    "累",
    "撑不住",
    "睡不着",
    "失眠",
    "烦",
    "崩溃",
    "卡住",
)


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
    preferences_context: str,
    instructions_context: str,
) -> str:
    state = derive_relationship_state(
        relationship_context=relationship_context,
        preferences_context=preferences_context,
        instructions_context=instructions_context,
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
