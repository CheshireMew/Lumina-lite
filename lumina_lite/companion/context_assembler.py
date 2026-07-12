from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import replace

from lumina_lite.companion.context_pack import ContextMessage, ContextPack
from lumina_lite.memory.schemas import MemoryContextPack

DEFAULT_CONTEXT_WINDOW_TOKENS = 16_384
DEFAULT_MAX_OUTPUT_TOKENS = 2_048
CONTINUITY_TURN_LIMIT = 12
PROMPT_OVERHEAD_TOKENS = 96


def assemble_context_pack(
    *,
    memory: MemoryContextPack,
    history: list[dict[str, object]],
    relevant_history: list[dict[str, object]] | None = None,
    user_message: str,
    system_prompt: str,
    companion_state: str = "",
    capability_boundary: str = "",
    context_window_tokens: int = DEFAULT_CONTEXT_WINDOW_TOKENS,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
) -> ContextPack:
    window = max(2_048, int(context_window_tokens))
    output_reserve = max(256, min(int(max_output_tokens), window // 2))
    input_budget = max(1_024, window - output_reserve)
    projected_system_prompt = fit_text(system_prompt, max(128, int(input_budget * 0.25)))
    projected_companion_state = fit_text(companion_state, max(64, int(input_budget * 0.10)))
    projected_capability_boundary = fit_text(capability_boundary, max(64, int(input_budget * 0.08)))
    fixed_tokens = estimate_tokens(
        "\n\n".join(
            (
                projected_system_prompt,
                projected_companion_state,
                projected_capability_boundary,
            )
        )
    ) + PROMPT_OVERHEAD_TOKENS
    projected_user_message = fit_text(
        user_message,
        max(1, input_budget - fixed_tokens - 64),
    )
    essential_tokens = fixed_tokens + estimate_tokens(projected_user_message)
    available = max(0, input_budget - essential_tokens)

    stable_budget = min(int(input_budget * 0.28), available)
    stable_sections = _fit_sections(
        (
            ("profile", memory.profile),
            ("relationship", memory.prompt_relationship_text()),
            ("preferences", memory.preferences),
            ("instructions", memory.instructions),
        ),
        stable_budget,
    )
    stable_used = sum(estimate_tokens(value) for value in stable_sections.values())

    episode_budget = min(int(input_budget * 0.16), max(0, available - stable_used))
    episodes_context = fit_text(memory.prompt_episodes_text(), episode_budget, keep_tail=True)
    episode_used = estimate_tokens(episodes_context)

    dialogue_available = max(0, available - stable_used - episode_used)
    continuity_reserve = min(int(input_budget * 0.10), dialogue_available // 3)
    conversation_messages, selected_turn_ids = _select_recent_messages(
        history,
        token_budget=max(0, dialogue_available - continuity_reserve),
    )
    older_turns = [
        turn
        for turn in history
        if str(turn.get("id") or "") not in selected_turn_ids
    ]
    continuity_turns = _dedupe_turns(
        [*reversed(relevant_history or []), *reversed(older_turns)],
        exclude_ids=selected_turn_ids,
    )
    if continuity_turns:
        continuity_context = _fit_continuity_digest(
            continuity_turns[:CONTINUITY_TURN_LIMIT],
            token_budget=continuity_reserve,
        )
    else:
        continuity_context = ""
        conversation_messages, selected_turn_ids = _select_recent_messages(
            history,
            token_budget=dialogue_available,
        )

    pack = ContextPack(
        user_message=projected_user_message,
        system_prompt=projected_system_prompt,
        companion_state=projected_companion_state,
        profile_context=stable_sections.get("profile", ""),
        relationship_context=stable_sections.get("relationship", ""),
        preferences_context=stable_sections.get("preferences", ""),
        instructions_context=stable_sections.get("instructions", ""),
        episodes_context=episodes_context,
        continuity_context=continuity_context,
        capability_boundary=projected_capability_boundary,
        conversation_messages=conversation_messages,
        input_token_budget=input_budget,
    )
    return replace(
        pack,
        input_token_estimate=estimate_context_pack_tokens(pack),
    )


def estimate_context_pack_tokens(pack: ContextPack) -> int:
    values: list[str] = [
        pack.system_prompt,
        pack.companion_state,
        pack.profile_context,
        pack.relationship_context,
        pack.preferences_context,
        pack.instructions_context,
        pack.episodes_context,
        pack.continuity_context,
        pack.capability_boundary,
        pack.user_message,
    ]
    values.extend(message.content for message in pack.conversation_messages)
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


def _fit_sections(sections: Iterable[tuple[str, str]], token_budget: int) -> dict[str, str]:
    populated = [(key, value.strip()) for key, value in sections if value.strip()]
    if not populated or token_budget <= 0:
        return {}
    remaining = token_budget
    result: dict[str, str] = {}
    for index, (key, value) in enumerate(populated):
        section_budget = max(1, remaining // (len(populated) - index))
        fitted = fit_text(value, section_budget, keep_tail=key == "relationship")
        result[key] = fitted
        remaining = max(0, remaining - estimate_tokens(fitted))
    return result


def _select_recent_messages(
    history: list[dict[str, object]],
    *,
    token_budget: int,
) -> tuple[tuple[ContextMessage, ...], set[str]]:
    selected: list[tuple[ContextMessage, ContextMessage]] = []
    selected_ids: set[str] = set()
    remaining = token_budget
    if remaining <= 10:
        return (), set()
    for turn in reversed(history):
        turn_id = str(turn.get("id") or "")
        created_at = str(turn.get("time") or "")
        user_text = str(turn.get("user_message") or "").strip()
        assistant_text = str(turn.get("assistant_message") or "").strip()
        cost = estimate_tokens(user_text) + estimate_tokens(assistant_text) + 10
        if cost > remaining:
            if selected:
                break
            half = max(1, (remaining - 10) // 2)
            user_text = fit_text(user_text, half, keep_tail=True)
            assistant_text = fit_text(
                assistant_text,
                max(1, remaining - 10 - estimate_tokens(user_text)),
                keep_tail=True,
            )
        if not user_text and not assistant_text:
            continue
        selected.append(
            (
                ContextMessage("user", user_text, turn_id=turn_id, created_at=created_at),
                ContextMessage("assistant", assistant_text, turn_id=turn_id, created_at=created_at),
            )
        )
        selected_ids.add(turn_id)
        remaining -= min(cost, remaining)
        if remaining <= 10:
            break
    messages = tuple(message for pair in reversed(selected) for message in pair if message.content)
    return messages, selected_ids


def _fit_continuity_digest(turns: list[dict[str, object]], *, token_budget: int) -> str:
    header = "此前对话的可追溯接续记录："
    remaining = token_budget - estimate_tokens(header)
    if remaining <= 0:
        return ""
    lines: list[str] = []
    for turn in turns:
        turn_id = str(turn.get("id") or "unknown")
        created_at = str(turn.get("time") or "")
        user = _single_line(str(turn.get("user_message") or ""), limit=96)
        assistant = _single_line(str(turn.get("assistant_message") or ""), limit=96)
        line = f"- {turn_id} @ {created_at}｜用户：{user}｜夜希：{assistant}"
        fitted = fit_text(line, remaining)
        if not fitted:
            break
        lines.append(fitted)
        remaining -= estimate_tokens(fitted)
        if fitted != line or remaining <= 8:
            break
    return "\n".join((header, *reversed(lines))) if lines else ""


def _single_line(text: str, *, limit: int) -> str:
    value = " ".join(text.split())
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def _dedupe_turns(
    turns: list[dict[str, object]],
    *,
    exclude_ids: set[str],
) -> list[dict[str, object]]:
    by_id: dict[str, dict[str, object]] = {}
    for turn in turns:
        turn_id = str(turn.get("id") or "")
        if turn_id and turn_id not in exclude_ids:
            by_id[turn_id] = turn
    return list(by_id.values())
