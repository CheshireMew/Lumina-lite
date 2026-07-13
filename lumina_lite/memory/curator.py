from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack
from lumina_lite.memory.evidence import MemoryEvidence, normalize_memory_evidence
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.observability import observability_scope
from lumina_lite.providers.types import LLMProvider

logger = logging.getLogger("lumina_lite.memory.curator")

MEMORY_CURATION_BATCH_SIZE = 20
MEMORY_CATEGORIES = frozenset({"profile", "relationship", "preference", "instruction", "episode"})
USER_SUPPORTED_CATEGORIES = frozenset({"profile", "preference", "instruction"})
MEMORY_CURATOR_SYSTEM_PROMPT = """你是 Lumina Lite 的长期记忆整理器，不是聊天角色。
你会收到一批尚未整理的完整对话，以及当前有效记忆。
请跨多轮判断什么具有长期价值，并输出严格 JSON，禁止 Markdown 代码块和额外解释。

允许的操作：
- create：创建新记忆，需要 category、content、evidence、reason。
- update：修正已有记忆，需要 memory_id、content、evidence、reason。
- archive：停用错误、过时或被替代的记忆，需要 memory_id、evidence、reason。
- noop：整批没有值得长期保存的内容。

允许类别：
- profile：用户明确说出的稳定身份、处境或长期事实；每条必须只引用 user 消息。
- preference：用户明确表达的长期互动偏好；每条必须只引用 user 消息。
- instruction：用户明确给出的长期约定；每条必须只引用 user 消息。
- relationship：双方关系或共同目标发生的稳定变化；至少引用一条 user 消息。
- episode：值得以后想起的重要共同经历或明确未完成事项；至少引用一条 user 消息。

evidence 是消息级证据数组，每项格式为 {"turn_id":"turn_...","role":"user|assistant"}。role 必须与实际消息来源一致。
用户事实、偏好和指令的内容只能来自 user 原话；assistant 只能帮助理解语境，绝不能作为这些类别的事实来源。即使 assistant 在更早回合断言过某件事，或当前对话沿用了该断言，它也仍然不是用户事实或共同经历的证据。
只保存稳定身份、长期偏好、长期指令、关系变化、重要共同经历或明确未完成事项。
不要保存寒暄、临时问题、普通问答、模型措辞、测试结果、命令输出、Git 列表、系统诊断或内部自动检查。
不得把推测当事实；每个变更必须引用本批次内真实存在的消息证据。
新信息与旧记忆重复时返回 noop；更正旧记忆时使用 update 或 archive + create。

输出格式：
{"operations":[{"action":"create|update|archive|noop","category":"...","memory_id":"...","content":"...","evidence":[{"turn_id":"turn_...","role":"user"}],"reason":"..."}]}
"""


@dataclass(frozen=True)
class MemoryCurationOperation:
    action: str
    category: str = ""
    memory_id: str = ""
    content: str = ""
    evidence: tuple[MemoryEvidence, ...] = ()
    reason: str = ""


class MemoryCurator:
    def __init__(
        self,
        *,
        memory: MemoryService,
        provider: LLMProvider,
        llm_lock: Any,
    ) -> None:
        self._memory = memory
        self._provider = provider
        self._llm_lock = llm_lock
        self._state_path = memory.root / "curation" / "state.json"
        self._state_lock = threading.RLock()

    def pending_turn_count(self) -> int:
        state = self._read_state()
        return len(self._memory.list_history_turns_after(str(state.get("last_processed_turn_id") or "")))

    def reset_state(self) -> None:
        self._write_state({})

    def process_available(self, context: CompanionContext, *, force: bool) -> int:
        processed = 0
        while True:
            state = self._read_state()
            turns = self._memory.list_history_turns_after(
                str(state.get("last_processed_turn_id") or ""),
                limit=MEMORY_CURATION_BATCH_SIZE,
            )
            if not turns:
                return processed
            if not force and len(turns) < MEMORY_CURATION_BATCH_SIZE:
                return processed
            if not self._process_batch(context, turns):
                return processed
            processed += len(turns)

    def _process_batch(self, context: CompanionContext, turns: list[dict[str, object]]) -> bool:
        turn_ids = tuple(str(turn.get("id") or "") for turn in turns)
        if not turn_ids or any(not turn_id for turn_id in turn_ids):
            return False
        batch_id = _batch_id(turn_ids)
        with observability_scope(
            trace_id=f"trace_{batch_id}",
            session_id=context.session_id,
            operation="memory_curator",
        ):
            return self._process_batch_traced(context, turns, turn_ids, batch_id)

    def _process_batch_traced(
        self,
        context: CompanionContext,
        turns: list[dict[str, object]],
        turn_ids: tuple[str, ...],
        batch_id: str,
    ) -> bool:
        curatable_turns = [
            turn
            for turn in turns
            if str(turn.get("role_dialogue_act") or "") != "recall"
        ]
        if not curatable_turns:
            self._write_state(
                {
                    "last_processed_turn_id": turn_ids[-1],
                    "last_batch_id": batch_id,
                    "processed_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            return True
        payload = {
            "batch_id": batch_id,
            "turns": [
                {
                    "turn_id": str(turn.get("id") or ""),
                    "time": str(turn.get("time") or ""),
                    "user": str(turn.get("user_message") or ""),
                    "assistant": str(turn.get("assistant_message") or ""),
                }
                for turn in curatable_turns
            ],
            "active_memories": [
                {
                    "id": item.get("id", ""),
                    "category": item.get("category", ""),
                    "status": item.get("status", ""),
                    "content": item.get("content", ""),
                }
                for item in self._memory.list_memory_items(include_pending=True)
            ],
        }
        pack = ContextPack(
            user_message=json.dumps(payload, ensure_ascii=False),
            request_purpose="memory_curator",
            system_prompt=MEMORY_CURATOR_SYSTEM_PROMPT,
        )
        try:
            with self._llm_lock:
                self._provider.start()
                response = self._provider.generate_reply(context, pack)
            operations = _parse_curation_operations(
                response,
                allowed_evidence=frozenset(
                    (str(turn.get("id") or ""), role)
                    for turn in curatable_turns
                    for role, key in (("user", "user_message"), ("assistant", "assistant_message"))
                    if str(turn.get("id") or "") and str(turn.get(key) or "").strip()
                ),
                existing_items=self._memory.list_memory_items(
                    include_pending=True,
                    include_archived=True,
                ),
            )
            self._apply_operations(batch_id, operations)
            self._write_state(
                {
                    "last_processed_turn_id": turn_ids[-1],
                    "last_batch_id": batch_id,
                    "processed_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            return True
        except Exception as exc:
            logger.exception("Memory curation batch failed: batch_id=%s error=%s", batch_id, exc)
            return False

    def _apply_operations(
        self,
        batch_id: str,
        operations: tuple[MemoryCurationOperation, ...],
    ) -> None:
        source = f"llm_curator:{batch_id}"
        all_items = self._memory.list_memory_items(include_pending=True, include_archived=True)
        active_relationship = any(
            item.get("category") == "relationship" and item.get("status") == "active"
            for item in all_items
        )
        for operation in operations:
            if operation.action == "noop":
                continue
            if operation.action == "create":
                duplicate = any(
                    item.get("category") == operation.category
                    and item.get("content", "").strip() == operation.content
                    and item.get("status") in {"active", "pending"}
                    for item in all_items
                )
                already_applied = any(
                    item.get("source") == source
                    and item.get("category") == operation.category
                    and item.get("content", "").strip() == operation.content
                    for item in all_items
                )
                if duplicate or already_applied:
                    continue
                status = (
                    "pending"
                    if operation.category == "relationship" and active_relationship
                    else "active"
                )
                self._memory.create_memory_item(
                    category=operation.category,
                    content=operation.content,
                    source=source,
                    confidence=0.90,
                    status=status,
                    evidence=operation.evidence,
                    reason=operation.reason,
                    batch_id=batch_id,
                )
                continue
            if operation.action == "update":
                if not self._memory.update_memory_item_content(
                    operation.memory_id,
                    operation.content,
                    source=source,
                    evidence=operation.evidence,
                    reason=operation.reason,
                    batch_id=batch_id,
                ):
                    raise ValueError(f"Memory update failed: {operation.memory_id}")
                continue
            if not self._memory.archive_memory_item(
                operation.memory_id,
                source=source,
                evidence=operation.evidence,
                reason=operation.reason,
                batch_id=batch_id,
            ):
                current = next(
                    (item for item in all_items if item.get("id") == operation.memory_id),
                    None,
                )
                if current is None or current.get("status") != "archived":
                    raise ValueError(f"Memory archive failed: {operation.memory_id}")

    def _read_state(self) -> dict[str, object]:
        with self._state_lock:
            try:
                value = json.loads(self._state_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return {}
            return value if isinstance(value, dict) else {}

    def _write_state(self, state: dict[str, object]) -> None:
        with self._state_lock:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = self._state_path.with_suffix(".tmp")
            with temp_path.open("w", encoding="utf-8", newline="\n") as handle:
                json.dump(state, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self._state_path)


def _batch_id(turn_ids: tuple[str, ...]) -> str:
    digest = hashlib.sha256("\n".join(turn_ids).encode("utf-8")).hexdigest()[:16]
    return f"batch_{digest}"


def _parse_curation_operations(
    response: str,
    *,
    allowed_evidence: frozenset[tuple[str, str]],
    existing_items: list[dict[str, str]],
) -> tuple[MemoryCurationOperation, ...]:
    text = response.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    payload = json.loads(text)
    if not isinstance(payload, dict) or not isinstance(payload.get("operations"), list):
        raise ValueError("Memory curator response must contain an operations list")
    known_items = {
        str(item.get("id") or ""): item
        for item in existing_items
        if str(item.get("id") or "")
    }
    operations: list[MemoryCurationOperation] = []
    for raw in payload["operations"]:
        if not isinstance(raw, dict):
            raise ValueError("Memory curator operation must be an object")
        action = str(raw.get("action") or "").strip().lower()
        if action not in {"create", "update", "archive", "noop"}:
            raise ValueError(f"Unsupported memory curator action: {action}")
        if action == "noop":
            operations.append(MemoryCurationOperation(action="noop"))
            continue
        evidence = normalize_memory_evidence(raw.get("evidence") if isinstance(raw.get("evidence"), list) else ())
        if not evidence or any((item.turn_id, item.role) not in allowed_evidence for item in evidence):
            raise ValueError("Memory curator evidence must reference exact messages in this batch")
        reason = str(raw.get("reason") or "").strip()
        if not reason:
            raise ValueError("Memory curator operation reason is required")
        category = str(raw.get("category") or "").strip().lower()
        memory_id = str(raw.get("memory_id") or "").strip()
        content = str(raw.get("content") or "").strip()
        if action == "create":
            if category not in MEMORY_CATEGORIES or not content or len(content) > 1_000:
                raise ValueError("Invalid memory create operation")
            target_category = category
        else:
            if memory_id not in known_items:
                raise ValueError(f"Unknown memory id: {memory_id}")
            if action == "update" and (not content or len(content) > 1_000):
                raise ValueError("Invalid memory update operation")
            target_category = str(known_items[memory_id].get("category") or "")
        _validate_memory_evidence(target_category, evidence, action=action)
        operations.append(
            MemoryCurationOperation(
                action=action,
                category=category,
                memory_id=memory_id,
                content=content,
                evidence=evidence,
                reason=reason,
            )
        )
    return tuple(operations)


def _validate_memory_evidence(
    category: str,
    evidence: tuple[MemoryEvidence, ...],
    *,
    action: str,
) -> None:
    roles = {item.role for item in evidence}
    if category == "character":
        raise ValueError("Character state is owned by Role State, not memory curation")
    if category in USER_SUPPORTED_CATEGORIES:
        if roles != {"user"}:
            raise ValueError(f"{category} memory may only use user-message evidence")
        return
    if category in {"relationship", "episode"} and "user" not in roles:
        raise ValueError(f"{category} memory requires user-message evidence")
