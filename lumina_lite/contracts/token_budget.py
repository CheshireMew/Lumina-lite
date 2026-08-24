from __future__ import annotations

import math
import re

from lumina_lite.contracts.context_pack import ContextPack

PROMPT_OVERHEAD_TOKENS = 96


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
