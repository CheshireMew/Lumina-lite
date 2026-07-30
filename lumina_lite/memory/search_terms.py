from __future__ import annotations

import re


def extract_search_terms(text: str, *, min_ascii_length: int = 1) -> set[str]:
    normalized = text.casefold()
    terms = {
        token
        for token in re.findall(r"[a-z0-9_][a-z0-9_.-]+", normalized)
        if len(token) >= min_ascii_length
    }
    for run in re.findall(r"[\u3400-\u9fff]+", normalized):
        terms.add(run)
        if len(run) > 2:
            terms.update(run[index : index + 2] for index in range(len(run) - 1))
    return terms
