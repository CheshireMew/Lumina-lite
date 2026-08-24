from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from lumina_lite.config.value_boundaries import MIN_CONTEXT_WINDOW_TOKENS
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.context_pack import ContextPack
from lumina_lite.contracts.providers import LLMProvider
from lumina_lite.contracts.role_state import (
    CharacterState,
    CuratorTendencyOperation,
    RelationshipState,
    RoleState,
    RoleTendencyEvidence,
    TendencySource,
)
from lumina_lite.contracts.token_budget import (
    estimate_context_pack_tokens,
    estimate_tokens,
    fit_text,
)
from lumina_lite.json_boundary import strict_json_loads
from lumina_lite.memory.constants import EPISODE_TYPES, MEMORY_CATEGORIES
from lumina_lite.memory.conversation_curation_state import (
    ConversationCurationStateStore,
    CorruptConversationCurationStateError,
)
from lumina_lite.memory.conversation_history_store import (
    HistoryCursorNotFoundError,
)
from lumina_lite.memory.evidence import MemoryEvidence, normalize_memory_evidence
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.memory.scope import workspace_scope_key
from lumina_lite.observability import observability_scope
from lumina_lite.providers.llm_scheduler import (
    LLMRequestCancelled,
    LLMRequestClass,
    LLMRequestScheduler,
)

logger = logging.getLogger("lumina_lite.conversation_curator")

CONVERSATION_CURATION_BATCH_SIZE = 20
CURATOR_MAX_MEMORY_REFERENCES = 64
CURATOR_MAX_TENDENCY_REFERENCES = 32
CURATOR_TURN_MESSAGE_TOKEN_LIMIT = 512
CURATOR_MEMORY_CONTENT_TOKEN_LIMIT = 160
CURATOR_TENDENCY_CONTENT_TOKEN_LIMIT = 128
USER_SUPPORTED_CATEGORIES = frozenset({"profile", "preference", "instruction"})
ROLE_INELIGIBLE_ACTS = frozenset(
    {"task_ack", "task_control", "permission", "task_result"}
)

CONVERSATION_CURATOR_SYSTEM_PROMPT = """你是 Lumina Lite 唯一的后台对话整理器，不是聊天角色。
一次读取尚未整理的真实对话，同时整理长期记忆和缓慢成长的人格。只返回严格 JSON。

memory_operations 可 create、update、archive 或为空。只保存稳定 profile、preference、instruction、relationship，
以及 shared_experience、milestone、open_loop 类型的重要 episode。不要保存 Agent 原始输出、测试日志、Git 状态、
文件内容、普通问答、模型措辞或诊断信息。profile、preference、relationship 只能是 global；instruction、episode
可使用 global 或本批次 turns 中给出的 workspace_scope_key。完成的 open_loop 必须 update 或 archive，不能另建并存版本。
profile、preference、instruction 的证据只能引用 user 消息；relationship、episode 至少引用一条 user 消息。

role_observations 表示人格轴或关系轴的长期信号。显式反馈 evidence_mode=explicit，至少引用一条可学习 user 消息；
隐式反馈 evidence_mode=implicit，至少引用三个不同且方向一致的可学习 user 回合。沉默、继续聊天、任务成功、
接单回复、权限提示、取消回复和任务结果本身都不是认可。一次情绪不是长期人格。

tendency_operations 可 create、update、archive；每批最多三条。必须满足与 role_observations 相同的证据规则，
且不能修改 source=manual 的倾向。只有用户对角色表达方式的偏好或反馈才形成倾向。

输出对象固定为：
{"memory_operations":[{"action":"create|update|archive","category":"仅 create 使用","memory_id":"仅 update/archive 使用","content":"create/update 使用","scope_kind":"global|workspace","scope_key":"workspace 时使用","episode_type":"episode create 时使用","evidence":[],"reason":""}],"role_observations":[{"character_axes":{"warmth":0.0},"relationship":{"trust":0.0},"evidence_mode":"explicit|implicit","evidence":[],"reason":""}],"tendency_operations":[{"action":"create|update|archive","tendency_id":"update/archive 使用","content":"create/update 使用","confidence":0.0,"evidence_mode":"explicit|implicit","evidence":[]}]}
没有操作时对应数组为空。evidence 项固定为 {"turn_id":"turn_...","role":"user|assistant"}，
且必须引用本批次存在的消息。轴对象只填写确有证据的目标轴，数值范围 -1 到 1。
"""


@dataclass(frozen=True)
class MemoryCurationOperation:
    action: str
    category: str = ""
    memory_id: str = ""
    content: str = ""
    scope_kind: str = "global"
    scope_key: str = ""
    episode_type: str = ""
    evidence: tuple[MemoryEvidence, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class RoleAxisObservation:
    character_axes: dict[str, float]
    relationship: dict[str, float]
    evidence: tuple[RoleTendencyEvidence, ...]
    evidence_mode: str
    reason: str


@dataclass(frozen=True)
class ConversationCurationPlan:
    memory_operations: tuple[MemoryCurationOperation, ...]
    role_observations: tuple[RoleAxisObservation, ...]
    tendency_operations: tuple[CuratorTendencyOperation, ...]


class RoleStateStorePort(Protocol):
    def read(self) -> RoleState: ...

    def apply_curator_batch(
        self,
        *,
        batch_id: str,
        character_target: CharacterState | None,
        relationship_target: RelationshipState | None,
        tendency_operations: tuple[CuratorTendencyOperation, ...],
        evidence: tuple[RoleTendencyEvidence, ...],
    ) -> RoleState: ...


class ConversationCurator:
    def __init__(
        self,
        *,
        memory: MemoryService,
        role_state: RoleStateStorePort,
        provider: LLMProvider,
        scheduler: LLMRequestScheduler,
    ) -> None:
        self._memory = memory
        self._role_state = role_state
        self._provider = provider
        self._scheduler = scheduler
        self._state = ConversationCurationStateStore(memory.root)

    def pending_turn_count(self) -> int:
        state = self._state.read()
        try:
            return self._memory.count_history_turns_after(
                str(state.get("last_processed_turn_id") or "")
            )
        except HistoryCursorNotFoundError as exc:
            raise CorruptConversationCurationStateError(
                "cursor_not_found"
            ) from exc

    def storage_corruption_status(self) -> list[dict[str, object]]:
        issues = self._state.corruption_status()
        if issues:
            return issues
        state = self._state.read()
        try:
            self._memory.list_history_turns_after(
                str(state.get("last_processed_turn_id") or ""),
                limit=0,
            )
        except HistoryCursorNotFoundError:
            return [
                {
                    "path": str(self._state.path),
                    "reason_code": "cursor_not_found",
                }
            ]
        return []

    def _turns_after_state(
        self,
        state: dict[str, object],
        *,
        limit: int,
    ) -> list[dict[str, object]]:
        try:
            return self._memory.list_history_turns_after(
                str(state.get("last_processed_turn_id") or ""),
                limit=limit,
            )
        except HistoryCursorNotFoundError as exc:
            raise CorruptConversationCurationStateError(
                "cursor_not_found"
            ) from exc

    def reset_state(self) -> Path | None:
        return self._state.reset()

    def process_available(
        self,
        context: CompanionContext,
        *,
        force: bool,
        should_stop: Callable[[], bool] | None = None,
    ) -> int:
        stop_requested = should_stop or (lambda: False)
        processed = 0
        while not stop_requested():
            state = self._state.read()
            turns = self._turns_after_state(
                state,
                limit=CONVERSATION_CURATION_BATCH_SIZE,
            )
            if not turns or (
                not force and len(turns) < CONVERSATION_CURATION_BATCH_SIZE
            ):
                return processed
            batch_processed = self._process_batch(
                context,
                turns,
                curation_state=state,
                should_stop=stop_requested,
            )
            if batch_processed <= 0:
                return processed
            processed += batch_processed
            # A full threshold may need several bounded provider requests.
            # Once processing starts, drain the selected source batch instead
            # of leaving a smaller remainder stranded below the threshold.
            force = True
        return processed

    def _process_batch(
        self,
        context: CompanionContext,
        turns: list[dict[str, object]],
        *,
        curation_state: dict[str, object],
        should_stop: Callable[[], bool],
    ) -> int:
        turn_ids = tuple(str(turn.get("id") or "") for turn in turns)
        batch_id = _batch_id(turn_ids)
        try:
            with self._memory.mutation_transaction():
                return self._process_batch_transaction(
                    context,
                    turns,
                    curation_state=curation_state,
                    should_stop=should_stop,
                )
        except Exception as exc:
            if should_stop():
                return 0
            logger.exception(
                "Conversation curation batch failed: batch_id=%s error=%s",
                batch_id,
                exc,
            )
            return 0

    def _process_batch_transaction(
        self,
        context: CompanionContext,
        turns: list[dict[str, object]],
        *,
        curation_state: dict[str, object],
        should_stop: Callable[[], bool],
    ) -> int:
        initial_turn_ids = tuple(str(turn.get("id") or "") for turn in turns)
        if not initial_turn_ids or any(not turn_id for turn_id in initial_turn_ids):
            return 0
        try:
            if should_stop():
                return 0
            existing_items = self._memory.curator_memory_references()
            existing_role_state = self._role_state.read()
            pack, selected_turns = _build_curator_context_pack(
                turns=turns,
                memories=existing_items,
                role_state=existing_role_state.to_dict(),
                context_window_tokens=self._provider.context_window_tokens,
                max_output_tokens=self._provider.max_output_tokens,
            )
            turn_ids = tuple(
                str(turn.get("id") or "")
                for turn in selected_turns
            )
            batch_id = _batch_id(turn_ids)
            with observability_scope(
                trace_id=f"trace_{batch_id}",
                session_id=context.session_id,
                operation="conversation_curator",
            ):
                with self._scheduler.request(
                    LLMRequestClass.CURATION,
                    self._provider,
                    should_stop=should_stop,
                ):
                    self._provider.start()
                    response = self._provider.generate_reply(context, pack)
                if should_stop():
                    return 0
                all_evidence, role_evidence = _allowed_evidence(selected_turns)
                plan = _parse_curation_plan(
                    response,
                    allowed_evidence=all_evidence,
                    allowed_role_evidence=role_evidence,
                    existing_items=existing_items,
                    existing_tendencies=existing_role_state.tendencies,
                    allowed_workspace_scope_keys=frozenset(
                        key
                        for turn in selected_turns
                        if (
                            key := workspace_scope_key(
                                str(turn.get("workspace_root") or "") or None
                            )
                        )
                    ),
                )
                with self._memory.defer_events():
                    self._apply_plan(batch_id, plan)
                    self._state.write(
                        {
                            "last_processed_turn_id": turn_ids[-1],
                            "last_batch_id": batch_id,
                            "processed_at": datetime.now(timezone.utc).isoformat(),
                        },
                        expected_state=curation_state,
                    )
                return len(selected_turns)
        except LLMRequestCancelled:
            return 0
        except Exception:
            # The exception must cross mutation_transaction so its lazy
            # journal restores every source touched by this batch.
            raise

    def _apply_plan(self, batch_id: str, plan: ConversationCurationPlan) -> None:
        self._apply_memory_operations(batch_id, plan.memory_operations)
        character, relationship, evidence = _merge_role_observations(
            self._role_state.read(),
            plan.role_observations,
        )
        self._role_state.apply_curator_batch(
            batch_id=batch_id,
            character_target=character,
            relationship_target=relationship,
            tendency_operations=plan.tendency_operations,
            evidence=evidence,
        )

    def _apply_memory_operations(
        self,
        batch_id: str,
        operations: tuple[MemoryCurationOperation, ...],
    ) -> None:
        source = f"conversation_curator:{batch_id}"
        for operation in operations:
            if operation.action == "create":
                duplicate = self._memory.memory_item_matches(
                    category=operation.category,
                    content=operation.content,
                    scope_kind=operation.scope_kind,
                    scope_key=operation.scope_key,
                )
                already_applied = self._memory.memory_item_matches(
                    category=operation.category,
                    content=operation.content,
                    statuses=frozenset(
                        {"active", "pending", "archived", "invalid"}
                    ),
                    source=source,
                )
                if duplicate or already_applied:
                    continue
                status = (
                    "pending"
                    if operation.category == "relationship"
                    and self._memory.memory_item_matches(
                        category="relationship",
                        statuses=frozenset({"active"}),
                    )
                    else "active"
                )
                self._memory.create_memory_item(
                    category=operation.category,
                    content=operation.content,
                    source=source,
                    confidence=0.9,
                    status=status,
                    episode_type=operation.episode_type,
                    scope_kind=operation.scope_kind,
                    scope_key=operation.scope_key,
                    evidence=operation.evidence,
                    reason=operation.reason,
                    batch_id=batch_id,
                )
            elif operation.action == "update":
                if not self._memory.update_memory_item_content(
                    operation.memory_id,
                    operation.content,
                    source=source,
                    evidence=operation.evidence,
                    reason=operation.reason,
                    batch_id=batch_id,
                ):
                    raise ValueError(f"memory_update_failed:{operation.memory_id}")
            elif not self._memory.archive_memory_item(
                operation.memory_id,
                source=source,
                evidence=operation.evidence,
                reason=operation.reason,
                batch_id=batch_id,
            ):
                current = self._memory.memory_item(operation.memory_id)
                if current is None or current.get("status") != "archived":
                    raise ValueError(f"memory_archive_failed:{operation.memory_id}")

def _curator_payload(
    *,
    batch_id: str,
    turns: list[dict[str, object]],
    memories: list[dict[str, object]],
    role_state: dict[str, object],
) -> dict[str, object]:
    return {
        "batch_id": batch_id,
        "turns": [_curator_turn(turn) for turn in turns],
        "memories": memories,
        "role_state": role_state,
    }


def _build_curator_context_pack(
    *,
    turns: list[dict[str, object]],
    memories: list[dict[str, object]],
    role_state: dict[str, object],
    context_window_tokens: int,
    max_output_tokens: int,
) -> tuple[ContextPack, list[dict[str, object]]]:
    input_budget = _curator_input_budget(
        context_window_tokens=context_window_tokens,
        max_output_tokens=max_output_tokens,
    )
    selected_turns: list[dict[str, object]] = []
    for count in range(len(turns), 0, -1):
        candidate_turns = turns[:count]
        candidate_payload = _curator_payload(
            batch_id=_batch_id(
                tuple(str(turn.get("id") or "") for turn in candidate_turns)
            ),
            turns=[
                {
                    **turn,
                    "user_message": "",
                    "assistant_message": "",
                }
                for turn in candidate_turns
            ],
            memories=[],
            role_state={},
        )
        if (
            estimate_context_pack_tokens(
                _curator_pack(
                    candidate_payload,
                    input_budget=input_budget,
                )
            )
            <= input_budget
        ):
            selected_turns = candidate_turns
            break
    if not selected_turns:
        raise ValueError("curator_context_budget_too_small")

    batch_id = _batch_id(
        tuple(str(turn.get("id") or "") for turn in selected_turns)
    )
    payload = _curator_payload(
        batch_id=batch_id,
        turns=selected_turns,
        memories=_curator_memories(memories),
        role_state=_curator_role_state(role_state),
    )
    pack = _curator_pack(payload, input_budget=input_budget)
    while estimate_context_pack_tokens(pack) > input_budget:
        payload_memories = payload["memories"]
        payload_role_state = payload["role_state"]
        payload_turns = payload["turns"]
        assert isinstance(payload_memories, list)
        assert isinstance(payload_role_state, dict)
        assert isinstance(payload_turns, list)
        tendencies = payload_role_state.get("tendencies")
        tendency_values = tendencies if isinstance(tendencies, list) else []
        changed = (
            _drop_last_matching(
                payload_memories,
                lambda item: item.get("status") == "archived",
            )
            or _drop_last_matching(
                tendency_values,
                lambda item: item.get("status") != "active",
            )
            or _shrink_largest_field(payload_memories, "content")
            or _shrink_largest_field(payload_turns, "assistant")
            or _drop_last_value(payload_memories)
            or _drop_last_matching(
                tendency_values,
                lambda item: item.get("source") != "manual",
            )
            or _drop_last_value(tendency_values)
            or _shrink_largest_field(payload_turns, "user")
            or _drop_optional_role_state(payload_role_state)
        )
        if not changed:
            raise ValueError("curator_context_budget_cannot_fit")
        pack = _curator_pack(payload, input_budget=input_budget)
    estimate = estimate_context_pack_tokens(pack)
    return replace(pack, input_token_estimate=estimate), selected_turns


def _curator_input_budget(
    *,
    context_window_tokens: int,
    max_output_tokens: int,
) -> int:
    window = max(MIN_CONTEXT_WINDOW_TOKENS, int(context_window_tokens))
    output_reserve = max(256, min(int(max_output_tokens), window // 2))
    return max(1_024, window - output_reserve)


def _curator_pack(
    payload: dict[str, object],
    *,
    input_budget: int,
) -> ContextPack:
    return ContextPack(
        user_message=json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        request_purpose="conversation_curator",
        system_prompt=CONVERSATION_CURATOR_SYSTEM_PROMPT,
        input_token_budget=input_budget,
    )


def _curator_turn(turn: dict[str, object]) -> dict[str, object]:
    dialogue_act = str(turn.get("role_dialogue_act") or "")
    learning_eligible = dialogue_act not in ROLE_INELIGIBLE_ACTS
    result: dict[str, object] = {
        "turn_id": str(turn.get("id") or ""),
        "dialogue_act": dialogue_act,
        "role_learning_eligible": learning_eligible,
        "user": (
            fit_text(
                str(turn.get("user_message") or ""),
                CURATOR_TURN_MESSAGE_TOKEN_LIMIT,
            )
            if learning_eligible
            else ""
        ),
        "assistant": (
            fit_text(
                str(turn.get("assistant_message") or ""),
                CURATOR_TURN_MESSAGE_TOKEN_LIMIT,
            )
            if learning_eligible
            else ""
        ),
    }
    timestamp = str(turn.get("time") or "")
    if timestamp:
        result["time"] = timestamp
    scope_key = workspace_scope_key(
        str(turn.get("workspace_root") or "") or None
    )
    if scope_key:
        result["workspace_scope_key"] = scope_key
    return result


def _curator_memories(
    memories: list[dict[str, object]],
) -> list[dict[str, object]]:
    prioritized = sorted(
        memories,
        key=lambda item: (
            item.get("status") == "active",
            item.get("episode_type") == "open_loop",
            str(item.get("updated_at") or item.get("created_at") or ""),
        ),
        reverse=True,
    )[:CURATOR_MAX_MEMORY_REFERENCES]
    result: list[dict[str, object]] = []
    for item in prioritized:
        memory_id = str(item.get("id") or "")
        if not memory_id:
            continue
        entry: dict[str, object] = {
            "id": memory_id,
            "category": str(item.get("category") or ""),
            "status": str(item.get("status") or ""),
            "scope_kind": str(item.get("scope_kind") or "global"),
            "content": fit_text(
                str(item.get("content") or ""),
                CURATOR_MEMORY_CONTENT_TOKEN_LIMIT,
            ),
        }
        for key in ("scope_key", "episode_type", "updated_at"):
            value = str(item.get(key) or "")
            if value:
                entry[key] = value
        result.append(entry)
    return result


def _curator_role_state(
    role_state: dict[str, object],
) -> dict[str, object]:
    raw_character = role_state.get("character_axes")
    raw_relationship = role_state.get("relationship")
    result: dict[str, object] = {
        "revision": role_state.get("revision", 0),
        "character_axes": (
            dict(raw_character)
            if isinstance(raw_character, dict)
            else {}
        ),
        "relationship": (
            dict(raw_relationship)
            if isinstance(raw_relationship, dict)
            else {}
        ),
    }
    raw_tendencies = role_state.get("tendencies")
    tendencies: list[dict[str, object]] = []
    for raw in (
        raw_tendencies
        if isinstance(raw_tendencies, list)
        else []
    )[-CURATOR_MAX_TENDENCY_REFERENCES:]:
        if not isinstance(raw, dict):
            continue
        tendency_id = str(raw.get("id") or "")
        if not tendency_id:
            continue
        tendencies.append(
            {
                "id": tendency_id,
                "source": str(raw.get("source") or ""),
                "status": str(raw.get("status") or ""),
                "confidence": raw.get("confidence", 0.0),
                "content": fit_text(
                    str(raw.get("content") or ""),
                    CURATOR_TENDENCY_CONTENT_TOKEN_LIMIT,
                ),
            }
        )
    if tendencies:
        result["tendencies"] = tendencies
    return result


def _drop_last_matching(
    values: list[dict[str, object]],
    predicate: Callable[[dict[str, object]], bool],
) -> bool:
    for index in range(len(values) - 1, -1, -1):
        if predicate(values[index]):
            values.pop(index)
            return True
    return False


def _drop_last_value(values: list[dict[str, object]]) -> bool:
    if not values:
        return False
    values.pop()
    return True


def _shrink_largest_field(
    values: list[dict[str, object]],
    field: str,
) -> bool:
    candidates = [
        (estimate_tokens(str(item.get(field) or "")), index)
        for index, item in enumerate(values)
        if str(item.get(field) or "").strip()
    ]
    if not candidates:
        return False
    tokens, index = max(candidates)
    current = str(values[index].get(field) or "")
    smaller = (
        fit_text(current, tokens // 2)
        if tokens >= 16
        else ""
    )
    values[index][field] = "" if smaller == current else smaller
    return True


def _drop_optional_role_state(role_state: dict[str, object]) -> bool:
    for key in ("tendencies", "revision", "relationship", "character_axes"):
        if key in role_state:
            role_state.pop(key)
            return True
    return False


def _allowed_evidence(
    turns: list[dict[str, object]],
) -> tuple[frozenset[tuple[str, str]], frozenset[tuple[str, str]]]:
    all_evidence: set[tuple[str, str]] = set()
    role_evidence: set[tuple[str, str]] = set()
    for turn in turns:
        turn_id = str(turn.get("id") or "")
        if not turn_id:
            continue
        if str(turn.get("role_dialogue_act") or "") in ROLE_INELIGIBLE_ACTS:
            continue
        if str(turn.get("user_message") or "").strip():
            all_evidence.add((turn_id, "user"))
            role_evidence.add((turn_id, "user"))
        if str(turn.get("assistant_message") or "").strip():
            all_evidence.add((turn_id, "assistant"))
    return frozenset(all_evidence), frozenset(role_evidence)


def _parse_curation_plan(
    response: str,
    *,
    allowed_evidence: frozenset[tuple[str, str]],
    allowed_role_evidence: frozenset[tuple[str, str]],
    existing_items: list[dict[str, object]],
    existing_tendencies: tuple[object, ...],
    allowed_workspace_scope_keys: frozenset[str],
) -> ConversationCurationPlan:
    text = response.strip()
    fenced = re.fullmatch(
        r"```(?:json)?\s*(.*?)\s*```",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if fenced:
        text = fenced.group(1).strip()
    payload = strict_json_loads(text)
    if not isinstance(payload, dict):
        raise ValueError("conversation_curator_response_must_be_object")
    raw_memory = payload.get("memory_operations")
    raw_role = payload.get("role_observations")
    raw_tendencies = payload.get("tendency_operations")
    if not isinstance(raw_memory, list):
        raise ValueError("conversation_curator_lists_required")
    if not isinstance(raw_role, list):
        raise ValueError("conversation_curator_lists_required")
    if not isinstance(raw_tendencies, list):
        raise ValueError("conversation_curator_lists_required")
    return ConversationCurationPlan(
        memory_operations=_parse_memory_operations(
            raw_memory,
            allowed_evidence=allowed_evidence,
            existing_items=existing_items,
            allowed_workspace_scope_keys=allowed_workspace_scope_keys,
        ),
        role_observations=_parse_role_observations(
            raw_role,
            allowed_evidence=allowed_role_evidence,
        ),
        tendency_operations=_parse_tendency_operations(
            raw_tendencies,
            allowed_evidence=allowed_role_evidence,
            existing_tendencies=existing_tendencies,
        ),
    )


def _parse_memory_operations(
    values: list[object],
    *,
    allowed_evidence: frozenset[tuple[str, str]],
    existing_items: list[dict[str, object]],
    allowed_workspace_scope_keys: frozenset[str],
) -> tuple[MemoryCurationOperation, ...]:
    known_items = {
        str(item.get("id") or ""): item
        for item in existing_items
        if str(item.get("id") or "")
    }
    operations: list[MemoryCurationOperation] = []
    for raw in values:
        if not isinstance(raw, dict):
            raise ValueError("memory_operation_must_be_object")
        action = str(raw.get("action") or "").strip().lower()
        if action not in {"create", "update", "archive"}:
            raise ValueError("invalid_memory_operation")
        evidence = normalize_memory_evidence(
            raw.get("evidence") if isinstance(raw.get("evidence"), list) else ()
        )
        if not evidence or any(
            (item.turn_id, item.role) not in allowed_evidence for item in evidence
        ):
            raise ValueError("invalid_memory_evidence")
        reason = str(raw.get("reason") or "").strip()
        if not reason:
            raise ValueError("memory_operation_reason_required")
        memory_id = str(raw.get("memory_id") or "").strip()
        content = str(raw.get("content") or "").strip()
        if action == "create":
            category = str(raw.get("category") or "").strip().lower()
            if category not in MEMORY_CATEGORIES or not content or len(content) > 1_000:
                raise ValueError("invalid_memory_create")
            scope_kind = str(raw.get("scope_kind") or "global").strip().lower()
            scope_key = str(raw.get("scope_key") or "").strip()
            if category not in {"instruction", "episode"} and scope_kind != "global":
                raise ValueError("memory_category_requires_global_scope")
            if scope_kind == "workspace":
                if scope_key not in allowed_workspace_scope_keys:
                    raise ValueError("unknown_workspace_scope")
            elif scope_kind == "global":
                scope_key = ""
            else:
                raise ValueError("invalid_memory_scope")
            episode_type = str(raw.get("episode_type") or "").strip().lower()
            if category == "episode" and episode_type not in EPISODE_TYPES:
                raise ValueError("episode_type_required")
            if category != "episode":
                episode_type = ""
            target_category = category
        else:
            if memory_id not in known_items:
                raise ValueError("unknown_memory_id")
            if action == "update" and (not content or len(content) > 1_000):
                raise ValueError("invalid_memory_update")
            target = known_items[memory_id]
            target_category = str(target.get("category") or "")
            category = ""
            scope_kind = str(target.get("scope_kind") or "global")
            scope_key = str(target.get("scope_key") or "")
            episode_type = str(target.get("episode_type") or "")
        _validate_memory_evidence(target_category, evidence)
        operations.append(
            MemoryCurationOperation(
                action=action,
                category=category,
                memory_id=memory_id,
                content=content,
                scope_kind=scope_kind,
                scope_key=scope_key,
                episode_type=episode_type,
                evidence=evidence,
                reason=reason,
            )
        )
    return tuple(operations)


def _validate_memory_evidence(
    category: str,
    evidence: tuple[MemoryEvidence, ...],
) -> None:
    roles = {item.role for item in evidence}
    if category in USER_SUPPORTED_CATEGORIES and roles != {"user"}:
        raise ValueError(f"{category}_requires_user_evidence")
    if category in {"relationship", "episode"} and "user" not in roles:
        raise ValueError(f"{category}_requires_user_evidence")


def _parse_role_observations(
    values: list[object],
    *,
    allowed_evidence: frozenset[tuple[str, str]],
) -> tuple[RoleAxisObservation, ...]:
    observations: list[RoleAxisObservation] = []
    for raw in values:
        if not isinstance(raw, dict):
            raise ValueError("role_observation_must_be_object")
        evidence, mode = _parse_role_evidence(raw, allowed_evidence)
        character = _axis_values(raw.get("character_axes"), CharacterState)
        relationship = _axis_values(raw.get("relationship"), RelationshipState)
        reason = str(raw.get("reason") or "").strip()
        if (not character and not relationship) or not reason:
            raise ValueError("invalid_role_observation")
        observations.append(
            RoleAxisObservation(
                character_axes=character,
                relationship=relationship,
                evidence=evidence,
                evidence_mode=mode,
                reason=reason,
            )
        )
    return tuple(observations)


def _parse_tendency_operations(
    values: list[object],
    *,
    allowed_evidence: frozenset[tuple[str, str]],
    existing_tendencies: tuple[object, ...],
) -> tuple[CuratorTendencyOperation, ...]:
    if len(values) > 3:
        raise ValueError("too_many_tendency_operations")
    known = {
        str(getattr(item, "id", "")): item
        for item in existing_tendencies
        if str(getattr(item, "id", ""))
    }
    operations: list[CuratorTendencyOperation] = []
    for raw in values:
        if not isinstance(raw, dict):
            raise ValueError("tendency_operation_must_be_object")
        action = str(raw.get("action") or "").strip().lower()
        if action not in {"create", "update", "archive"}:
            raise ValueError("invalid_tendency_operation")
        evidence, mode = _parse_role_evidence(raw, allowed_evidence)
        tendency_id = str(raw.get("tendency_id") or "").strip()
        content = str(raw.get("content") or "").strip()
        if action == "create":
            if not content:
                raise ValueError("tendency_content_required")
        else:
            target = known.get(tendency_id)
            if target is None:
                raise ValueError("unknown_tendency_id")
            if getattr(target, "source", None) is TendencySource.MANUAL:
                raise ValueError("manual_tendency_is_immutable_to_curator")
            if action == "update" and not content:
                raise ValueError("tendency_content_required")
        try:
            confidence_value = float(raw.get("confidence") or 0.0)
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid_tendency_confidence") from exc
        if not math.isfinite(confidence_value):
            raise ValueError("invalid_tendency_confidence")
        confidence = min(1.0, max(0.0, confidence_value))
        operations.append(
            CuratorTendencyOperation(
                action=action,
                tendency_id=tendency_id,
                content=content,
                confidence=confidence,
                evidence=evidence,
                evidence_mode=mode,
            )
        )
    return tuple(operations)


def _parse_role_evidence(
    raw: dict[str, object],
    allowed_evidence: frozenset[tuple[str, str]],
) -> tuple[tuple[RoleTendencyEvidence, ...], str]:
    mode = str(raw.get("evidence_mode") or "").strip().lower()
    if mode not in {"explicit", "implicit"}:
        raise ValueError("invalid_role_evidence_mode")
    values = raw.get("evidence")
    evidence: list[RoleTendencyEvidence] = []
    seen: set[tuple[str, str]] = set()
    for value in values if isinstance(values, list) else []:
        item = RoleTendencyEvidence.from_dict(value)
        if item is None or (item.turn_id, item.role) not in allowed_evidence:
            raise ValueError("invalid_role_evidence")
        key = (item.turn_id, item.role)
        if key not in seen:
            seen.add(key)
            evidence.append(item)
    distinct_user_turns = {item.turn_id for item in evidence if item.role == "user"}
    required = 1 if mode == "explicit" else 3
    if len(distinct_user_turns) < required:
        raise ValueError("insufficient_role_evidence")
    return tuple(evidence), mode


def _axis_values(
    value: object,
    model: type[CharacterState] | type[RelationshipState],
) -> dict[str, float]:
    raw = value if isinstance(value, dict) else {}
    values: dict[str, float] = {}
    model_fields = (
        CharacterState.__dataclass_fields__
        if model is CharacterState
        else RelationshipState.__dataclass_fields__
    )
    for key in model_fields:
        if key not in raw:
            continue
        try:
            number = float(raw[key])
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid_axis_value") from exc
        if not math.isfinite(number):
            raise ValueError("invalid_axis_value")
        if number < -1.0 or number > 1.0:
            raise ValueError("axis_value_out_of_range")
        values[key] = number
    return values


def _merge_role_observations(
    state: RoleState,
    observations: tuple[RoleAxisObservation, ...],
) -> tuple[
    CharacterState | None,
    RelationshipState | None,
    tuple[RoleTendencyEvidence, ...],
]:
    if not observations:
        return None, None, ()
    character_values: dict[str, list[float]] = {}
    relationship_values: dict[str, list[float]] = {}
    evidence: list[RoleTendencyEvidence] = []
    seen: set[tuple[str, str]] = set()
    for observation in observations:
        for axis_name, value in observation.character_axes.items():
            character_values.setdefault(axis_name, []).append(value)
        for axis_name, value in observation.relationship.items():
            relationship_values.setdefault(axis_name, []).append(value)
        for item in observation.evidence:
            evidence_key = (item.turn_id, item.role)
            if evidence_key not in seen:
                seen.add(evidence_key)
                evidence.append(item)
    current_character = state.character_axes
    current_relationship = state.relationship
    character = (
        CharacterState(
            **{
                key: sum(character_values.get(key, [getattr(current_character, key)]))
                / len(character_values.get(key, [getattr(current_character, key)]))
                for key in CharacterState.__dataclass_fields__
            }
        )
        if character_values
        else None
    )
    relationship = (
        RelationshipState(
            **{
                key: sum(relationship_values.get(key, [getattr(current_relationship, key)]))
                / len(relationship_values.get(key, [getattr(current_relationship, key)]))
                for key in RelationshipState.__dataclass_fields__
            }
        )
        if relationship_values
        else None
    )
    return character, relationship, tuple(evidence)


def _batch_id(turn_ids: tuple[str, ...]) -> str:
    digest = hashlib.sha256("\n".join(turn_ids).encode("utf-8")).hexdigest()[:16]
    return f"batch_{digest}"
