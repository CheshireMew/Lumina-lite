from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from dataclasses import replace

from lumina_lite.companion.context_pack import ContextMessage, ContextPack
from lumina_lite.config.defaults import (
    DEFAULT_CONTEXT_WINDOW_TOKENS,
    DEFAULT_MAX_OUTPUT_TOKENS,
)
from lumina_lite.config.value_boundaries import (
    MIN_CONTEXT_WINDOW_TOKENS,
    MIN_OUTPUT_TOKENS,
)

PROMPT_OVERHEAD_TOKENS = 96
MAX_ROLE_CONTEXT_COLLECTION_ITEMS = 64
ROLE_SOURCE_CONTENT_TOKEN_LIMIT = 512
ROLE_TENDENCY_CONTENT_TOKEN_LIMIT = 128
ROLE_IDENTITY_NOTES_TOKEN_LIMIT = 512
ROLE_SOURCE_CRITICAL_KEYS = frozenset(
    {
        "id",
        "task_id",
        "turn_id",
        "status",
        "stage",
        "goal",
        "summary",
        "kind",
        "failure_type",
        "error_type",
        "error",
        "ok",
        "workspace_boundary",
        "workspace_root",
        "reason_code",
        "detail",
        "artifacts",
        "task_runtime",
        "recent_task_results",
        "agent_environment",
        "tasks",
        "results",
        "request",
        "source",
        "content",
        "instructions",
        "constraints",
        "expected_outputs",
        "missing_inputs",
        "relevant_context",
        "relative_path",
        "path",
    }
)


def build_role_context_pack(
    *,
    user_message: str,
    request_role: str = "user",
    request_purpose: str,
    system_prompt: str,
    role_context: dict[str, object],
    conversation: tuple[ContextMessage, ...],
    context_window_tokens: int = DEFAULT_CONTEXT_WINDOW_TOKENS,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    retry_system_reserve_tokens: int = 0,
) -> ContextPack:
    window = max(MIN_CONTEXT_WINDOW_TOKENS, int(context_window_tokens))
    output_reserve = max(
        MIN_OUTPUT_TOKENS,
        min(int(max_output_tokens), window // 2),
    )
    input_budget = max(1_024, window - output_reserve)
    retry_reserve = max(
        0,
        min(int(retry_system_reserve_tokens), input_budget // 3),
    )
    first_attempt_budget = input_budget - retry_reserve
    fitted_system = fit_text(
        system_prompt,
        max(64, int(first_attempt_budget * 0.24)),
    )
    fitted_user = fit_text(
        user_message,
        max(64, int(first_attempt_budget * 0.20)),
        keep_tail=True,
    )
    state = deepcopy(role_context)
    _cap_role_context_collections(state)
    messages = _annotated_messages(conversation, state)

    def current_pack() -> ContextPack:
        return ContextPack(
            user_message=fitted_user,
            request_role=request_role,
            request_purpose=request_purpose,
            system_prompt=fitted_system,
            companion_state=json.dumps(state, ensure_ascii=False, separators=(",", ":")),
            conversation_messages=tuple(messages),
            input_token_budget=input_budget,
        )

    pack = current_pack()
    while estimate_context_pack_tokens(pack) > first_attempt_budget:
        if messages:
            messages.pop(0)
            _drop_oldest_conversation_source(state)
        elif _reduce_role_context_once(state):
            pass
        elif estimate_tokens(fitted_system) > 64:
            fitted_system = fit_text(
                fitted_system,
                max(64, estimate_tokens(fitted_system) // 2),
            )
        elif estimate_tokens(fitted_user) > 64:
            fitted_user = fit_text(
                fitted_user,
                max(64, estimate_tokens(fitted_user) // 2),
                keep_tail=True,
            )
        else:
            minimal = _minimal_role_context(state)
            if minimal == state:
                raise ValueError("role_context_cannot_fit_input_budget")
            state = minimal
        pack = current_pack()
    estimate = estimate_context_pack_tokens(pack)
    return replace(pack, input_token_estimate=estimate)


def estimate_context_pack_tokens(pack: ContextPack) -> int:
    values = [
        pack.system_prompt,
        pack.companion_state,
        pack.user_message,
        *(message.content for message in pack.conversation_messages),
    ]
    return PROMPT_OVERHEAD_TOKENS + sum(estimate_tokens(value) for value in values)


def estimate_tokens(text: str) -> int:
    value = text.strip()
    if not value:
        return 0
    cjk = sum(
        1
        for char in value
        if "\u3400" <= char <= "\u9fff"
        or "\u3040" <= char <= "\u30ff"
        or "\uac00" <= char <= "\ud7af"
    )
    latin_tokens = sum(
        max(1, math.ceil(len(token) / 4))
        for token in re.findall(r"[A-Za-z0-9_]+", value)
    )
    punctuation = sum(
        1
        for char in value
        if not char.isspace()
        and not char.isalnum()
        and not ("\u3400" <= char <= "\u9fff")
    )
    return max(1, cjk + latin_tokens + math.ceil(punctuation / 2))


def fit_text(text: str, token_budget: int, *, keep_tail: bool = False) -> str:
    value = text.strip()
    if not value or token_budget <= 0:
        return ""
    if estimate_tokens(value) <= token_budget:
        return value
    marker = "…上下文已按 token 预算截断…"
    marker_tokens = estimate_tokens(marker)
    if token_budget <= marker_tokens:
        return ""
    low = 0
    high = len(value)
    while low < high:
        middle = (low + high + 1) // 2
        fragment = value[-middle:] if keep_tail else value[:middle]
        if estimate_tokens(fragment) + marker_tokens <= token_budget:
            low = middle
        else:
            high = middle - 1
    fragment = value[-low:].lstrip() if keep_tail else value[:low].rstrip()
    return f"{marker}\n{fragment}" if keep_tail else f"{fragment}\n{marker}"


def _annotated_messages(
    conversation: tuple[ContextMessage, ...],
    role_context: dict[str, object],
) -> list[ContextMessage]:
    sources = _source_list(role_context, "recent_turns")
    messages: list[ContextMessage] = []
    for index, message in enumerate(conversation):
        candidate = sources[index] if index < len(sources) else None
        source_id = (
            str(candidate.get("id") or "")
            if isinstance(candidate, dict)
            else ""
        )
        content = f"[source_id={source_id}]\n{message.content}" if source_id else message.content
        messages.append(replace(message, content=content))
    return messages


def _drop_oldest_conversation_source(role_context: dict[str, object]) -> None:
    sources = _source_list(role_context, "recent_turns")
    if sources:
        sources.pop(0)


def _drop_last_source(role_context: dict[str, object], key: str) -> bool:
    values = _source_list(role_context, key)
    if not values:
        return False
    values.pop()
    return True


def _cap_role_context_collections(role_context: dict[str, object]) -> None:
    for key in ("manual_tendencies", "learned_tendencies"):
        values = role_context.get(key)
        if isinstance(values, list) and len(values) > MAX_ROLE_CONTEXT_COLLECTION_ITEMS:
            role_context[key] = values[-MAX_ROLE_CONTEXT_COLLECTION_ITEMS:]
        bounded_values = role_context.get(key)
        if isinstance(bounded_values, list):
            for raw in bounded_values:
                if isinstance(raw, dict) and str(raw.get("content") or "").strip():
                    raw["content"] = fit_text(
                        str(raw.get("content") or ""),
                        ROLE_TENDENCY_CONTENT_TOKEN_LIMIT,
                    )
    identity = role_context.get("identity")
    if isinstance(identity, dict):
        for key in ("user_authored_notes", "user_system_prompt"):
            if str(identity.get(key) or "").strip():
                identity[key] = fit_text(
                    str(identity.get(key) or ""),
                    ROLE_IDENTITY_NOTES_TOKEN_LIMIT,
                )
    sources = role_context.get("sources")
    if not isinstance(sources, dict):
        return
    for key in (
        "recent_turns",
        "memory",
        "memory_controls",
        "runtime_facts",
        "task_execution",
    ):
        values = sources.get(key)
        if not isinstance(values, list) or len(values) <= MAX_ROLE_CONTEXT_COLLECTION_ITEMS:
            continue
        if key in {"runtime_facts", "task_execution"}:
            sources[key] = values[:MAX_ROLE_CONTEXT_COLLECTION_ITEMS]
        else:
            sources[key] = values[-MAX_ROLE_CONTEXT_COLLECTION_ITEMS:]
    for key in (
        "memory",
        "memory_controls",
        "runtime_facts",
        "task_execution",
    ):
        values = sources.get(key)
        if not isinstance(values, list):
            continue
        for raw in values:
            if not isinstance(raw, dict):
                continue
            source_id = str(raw.get("id") or "")
            if source_id == "current_message":
                raw["content"] = "见当前 user message"
                continue
            content = _source_content_text(raw.get("content"))
            if content:
                raw["content"] = _bounded_source_content(
                    raw.get("content"),
                    ROLE_SOURCE_CONTENT_TOKEN_LIMIT,
                )


def _reduce_role_context_once(role_context: dict[str, object]) -> bool:
    return (
        _drop_last_source_except(
            role_context,
            "memory",
            keep_at_least=4,
        )
        or _drop_last_source_except(
            role_context,
            "memory_controls",
            keep_at_least=8,
        )
        or _drop_last_source_except(
            role_context,
            "task_execution",
            protected_id="current_message",
            keep_at_least=2,
        )
        or _drop_last_source_except(
            role_context,
            "runtime_facts",
            keep_at_least=1,
        )
        or _drop_collection_item_until(
            role_context,
            "learned_tendencies",
            keep_at_least=4,
        )
        or _drop_collection_item_until(
            role_context,
            "manual_tendencies",
            keep_at_least=4,
        )
        or _shrink_identity_notes(role_context)
        or _shrink_largest_source_content(
            role_context,
            ("runtime_facts", "task_execution", "memory_controls", "memory"),
        )
        or _shrink_largest_tendency_content(role_context)
        or _drop_last_source(role_context, "memory")
        or _drop_last_source(role_context, "memory_controls")
        or _drop_last_source_except(
            role_context,
            "task_execution",
            protected_id="current_message",
        )
        or _drop_last_source_except(
            role_context,
            "runtime_facts",
            keep_at_least=1,
        )
        or _drop_last_collection_item(role_context, "learned_tendencies")
        or _drop_last_collection_item(role_context, "manual_tendencies")
        or _drop_top_level_key(role_context, "state_scale")
        or _compact_contract_once(role_context)
        or _drop_top_level_key(role_context, "context_priority")
        or _drop_top_level_key(role_context, "relationship_state")
        or _drop_top_level_key(role_context, "character_axes")
    )


def _shrink_largest_source_content(
    role_context: dict[str, object],
    keys: tuple[str, ...],
) -> bool:
    candidates: list[tuple[int, dict[str, object]]] = []
    sources = role_context.get("sources")
    if not isinstance(sources, dict):
        return False
    for key in keys:
        values = sources.get(key)
        if not isinstance(values, list):
            continue
        for raw in values:
            if not isinstance(raw, dict):
                continue
            if str(raw.get("id") or "") == "current_message":
                if raw.get("content") != "见当前 user message":
                    raw["content"] = "见当前 user message"
                    return True
                continue
            serialized = _source_content_text(raw.get("content"))
            if serialized:
                candidates.append((estimate_tokens(serialized), raw))
    if not candidates:
        return False
    tokens, target = max(candidates, key=lambda item: item[0])
    current = target.get("content")
    smaller = (
        _bounded_source_content(current, tokens // 2)
        if tokens >= 16
        else ""
    )
    target["content"] = (
        ""
        if _source_content_text(smaller) == _source_content_text(current)
        else smaller
    )
    return True


def _source_content_text(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    if value is None:
        return ""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _bounded_source_content(
    value: object,
    token_budget: int,
    *,
    keep_tail: bool = False,
) -> object:
    if token_budget <= 0:
        return ""
    if isinstance(value, str):
        return fit_text(value, token_budget, keep_tail=keep_tail)
    if isinstance(value, dict):
        indexed_keys = list(enumerate(value))
        ordered_keys = [
            key
            for _index, key in sorted(
                indexed_keys,
                key=lambda item: (
                    str(item[1]) not in ROLE_SOURCE_CRITICAL_KEYS,
                    item[0],
                ),
            )
        ][:MAX_ROLE_CONTEXT_COLLECTION_ITEMS]
        child_budget = max(32, min(512, token_budget))
        dict_result: dict[str, object] = {
            str(key): _bounded_source_content(
                value[key],
                child_budget,
                keep_tail=str(key)
                in {"error", "detail", "path", "relative_path"},
            )
            for key in ordered_keys
        }
        while estimate_tokens(_source_content_text(dict_result)) > token_budget:
            removable = next(
                (
                    key
                    for key in reversed(tuple(dict_result))
                    if key not in ROLE_SOURCE_CRITICAL_KEYS
                ),
                "",
            )
            if removable:
                dict_result.pop(removable)
                continue
            shrinkable = max(
                dict_result,
                key=lambda key: estimate_tokens(
                    _source_content_text(dict_result[key])
                ),
                default="",
            )
            if not shrinkable:
                break
            current = dict_result[shrinkable]
            current_tokens = estimate_tokens(_source_content_text(current))
            if current_tokens <= 1:
                break
            smaller = _bounded_source_content(
                current,
                max(1, current_tokens // 2),
            )
            if _source_content_text(smaller) == _source_content_text(current):
                dict_result[shrinkable] = ""
            else:
                dict_result[shrinkable] = smaller
        return dict_result
    if isinstance(value, (list, tuple)):
        values = list(value)[-MAX_ROLE_CONTEXT_COLLECTION_ITEMS:]
        child_budget = max(32, min(512, token_budget))
        list_result = [
            _bounded_source_content(item, child_budget)
            for item in values
        ]
        while (
            len(list_result) > 1
            and estimate_tokens(_source_content_text(list_result)) > token_budget
        ):
            list_result.pop(0)
        if (
            list_result
            and estimate_tokens(_source_content_text(list_result)) > token_budget
        ):
            list_result[0] = _bounded_source_content(
                list_result[0],
                max(1, token_budget // 2),
            )
        return list_result
    return value


def _shrink_largest_tendency_content(
    role_context: dict[str, object],
) -> bool:
    candidates: list[tuple[int, dict[str, object]]] = []
    for key in ("learned_tendencies", "manual_tendencies"):
        values = role_context.get(key)
        if not isinstance(values, list):
            continue
        for raw in values:
            if not isinstance(raw, dict):
                continue
            content = str(raw.get("content") or "")
            if content.strip():
                candidates.append((estimate_tokens(content), raw))
    if not candidates:
        return False
    tokens, target = max(candidates, key=lambda item: item[0])
    current = str(target.get("content") or "")
    smaller = fit_text(current, tokens // 2) if tokens >= 16 else ""
    target["content"] = "" if smaller == current else smaller
    return True


def _drop_last_source_except(
    role_context: dict[str, object],
    key: str,
    *,
    protected_id: str = "",
    keep_at_least: int = 0,
) -> bool:
    values = _source_list(role_context, key)
    if len(values) <= keep_at_least:
        return False
    for index in range(len(values) - 1, -1, -1):
        raw = values[index]
        source_id = (
            str(raw.get("id") or "")
            if isinstance(raw, dict)
            else ""
        )
        if source_id == protected_id:
            continue
        if len(values) <= keep_at_least:
            return False
        values.pop(index)
        return True
    return False


def _drop_last_collection_item(
    role_context: dict[str, object],
    key: str,
) -> bool:
    values = role_context.get(key)
    if not isinstance(values, list) or not values:
        return False
    values.pop()
    return True


def _drop_collection_item_until(
    role_context: dict[str, object],
    key: str,
    *,
    keep_at_least: int,
) -> bool:
    values = role_context.get(key)
    if not isinstance(values, list) or len(values) <= keep_at_least:
        return False
    values.pop()
    return True


def _drop_top_level_key(
    role_context: dict[str, object],
    key: str,
) -> bool:
    if key not in role_context:
        return False
    role_context.pop(key)
    return True


def _compact_contract_once(role_context: dict[str, object]) -> bool:
    contract = role_context.get("contract")
    if not isinstance(contract, dict):
        return False
    for key in (
        "output_examples",
        "route_meanings",
        "dialogue_act_meanings",
        "speech_guidance",
        "memory_rules",
    ):
        if key in contract:
            contract.pop(key)
            return True
    return False


def _minimal_role_context(
    role_context: dict[str, object],
) -> dict[str, object]:
    identity = role_context.get("identity")
    raw_sources = role_context.get("sources")
    current_source = (
        raw_sources.get("current_message")
        if isinstance(raw_sources, dict)
        else None
    )
    contract = role_context.get("contract")
    minimal_contract: dict[str, object] = {}
    if isinstance(contract, dict):
        for key in (
            "allowed_routes",
            "forced_dialogue_act",
            "agent_enabled",
            "schema",
        ):
            if key in contract:
                minimal_contract[key] = deepcopy(contract[key])
    minimal_identity = (
        {
            key: identity[key]
            for key in ("companion_name", "user_name", "name")
            if key in identity
        }
        if isinstance(identity, dict)
        else {}
    )
    return {
        **({"identity": minimal_identity} if minimal_identity else {}),
        "sources": {
            "current_message": (
                deepcopy(current_source)
                if isinstance(current_source, dict)
                else {
                    "id": "current_message",
                    "content": "见当前 user message",
                }
            ),
            "recent_turns": [],
            "memory": [],
            "memory_controls": [],
            "runtime_facts": [],
            "task_execution": [
                {
                    "id": "current_message",
                    "content": "见当前 user message",
                }
            ],
        },
        "contract": minimal_contract,
    }


def _source_list(role_context: dict[str, object], key: str) -> list[object]:
    sources = role_context.get("sources")
    if not isinstance(sources, dict):
        return []
    values = sources.get(key)
    return values if isinstance(values, list) else []


def _shrink_identity_notes(role_context: dict[str, object]) -> bool:
    identity = role_context.get("identity")
    if not isinstance(identity, dict):
        return False
    for key in ("user_authored_notes", "user_system_prompt"):
        notes = str(identity.get(key) or "")
        if not notes:
            continue
        smaller = fit_text(notes, max(32, estimate_tokens(notes) // 2))
        if not smaller or smaller == notes:
            identity.pop(key, None)
        else:
            identity[key] = smaller
        return True
    return False
