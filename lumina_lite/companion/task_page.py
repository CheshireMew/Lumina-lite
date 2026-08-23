from __future__ import annotations

from typing import TypedDict

from typing_extensions import NotRequired


class AgentTaskPage(TypedDict):
    page: int
    page_size: int
    total: int
    has_previous: bool
    has_next: bool
    items: list[dict[str, object]]
    owner: NotRequired[str]
    loading: NotRequired[bool]


def build_agent_task_page(
    items: list[dict[str, object]],
    *,
    page: int,
    page_size: int,
    total: int,
    owner: str = "",
    loading: bool = False,
) -> AgentTaskPage:
    normalized_page = max(1, int(page))
    normalized_size = max(1, min(200, int(page_size)))
    result: AgentTaskPage = {
        "page": normalized_page,
        "page_size": normalized_size,
        "total": max(0, int(total)),
        "has_previous": normalized_page > 1,
        "has_next": normalized_page * normalized_size < max(0, int(total)),
        "items": [dict(item) for item in items],
    }
    if owner:
        result["owner"] = owner
    if loading:
        result["loading"] = True
    return result
