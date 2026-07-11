from __future__ import annotations

import re
from dataclasses import dataclass

from lumina_lite.memory.memory_service import MemoryService


@dataclass(frozen=True)
class MemoryCommandResult:
    reply: str
    task_state: str


def handle_pending_memory_command(
    memory: MemoryService,
    message: str,
) -> MemoryCommandResult | None:
    if _looks_like_pending_memory_batch_rejection(message):
        archived = memory.archive_pending_memories()
        if archived:
            return MemoryCommandResult(
                reply=_format_memory_batch_archive_reply(archived),
                task_state="memory_rejected",
            )

    if _looks_like_pending_memory_batch_confirmation(message):
        confirmed = memory.confirm_pending_memories()
        if confirmed:
            return MemoryCommandResult(
                reply=_format_memory_batch_confirmation_reply(confirmed),
                task_state="memory_confirmed",
            )

    if _looks_like_pending_memory_rejection(message):
        archived_item = memory.archive_latest_pending_memory(
            index=_pending_memory_selection_index(message)
        )
        if archived_item is not None:
            return MemoryCommandResult(
                reply=_format_memory_archive_reply(archived_item),
                task_state="memory_rejected",
            )

    if _looks_like_pending_memory_confirmation(message):
        confirmed_item = memory.confirm_latest_pending_memory(
            index=_pending_memory_selection_index(message)
        )
        if confirmed_item is not None:
            return MemoryCommandResult(
                reply=_format_memory_confirmation_reply(confirmed_item),
                task_state="memory_confirmed",
            )
    return None


def _looks_like_pending_memory_confirmation(message: str) -> bool:
    text = message.strip()
    if not text:
        return False
    if _looks_like_pending_memory_batch_confirmation(text):
        return False
    return any(marker in text for marker in _PENDING_MEMORY_CONFIRMATION_MARKERS) or (
        "确认" in text and _pending_memory_selection_index(text) is not None
    )


def _looks_like_pending_memory_rejection(message: str) -> bool:
    text = message.strip()
    if not text:
        return False
    if _looks_like_pending_memory_batch_rejection(text):
        return False
    return any(marker in text for marker in _PENDING_MEMORY_REJECTION_MARKERS) or (
        any(marker in text for marker in ("撤销", "删除", "删掉"))
        and _pending_memory_selection_index(text) is not None
    )


def _looks_like_pending_memory_batch_confirmation(message: str) -> bool:
    text = message.strip()
    return any(marker in text for marker in _PENDING_MEMORY_BATCH_CONFIRMATION_MARKERS)


def _looks_like_pending_memory_batch_rejection(message: str) -> bool:
    text = message.strip()
    return any(marker in text for marker in _PENDING_MEMORY_BATCH_REJECTION_MARKERS)


def _pending_memory_selection_index(message: str) -> int | None:
    text = message.strip()
    for marker, index in _PENDING_MEMORY_ORDINAL_MARKERS:
        if marker in text:
            return index
    match = re.search(r"第\s*(\d{1,2})\s*条", text)
    if match:
        return int(match.group(1))
    match = re.search(r"(?:确认|撤销|删除|删掉|不要记|不用记)\s*(\d{1,2})\s*(?:条|个)?", text)
    if match:
        return int(match.group(1))
    return None


def _format_memory_confirmation_reply(item: dict[str, str]) -> str:
    category = str(item.get("category") or "记忆")
    content = _brief_memory_content(str(item.get("content") or ""), limit=120)
    if content:
        return f"我已经确认这条{_memory_category_label(category)}，之后会按它来理解我们的关系。\n{content}"
    return f"我已经确认这条{_memory_category_label(category)}，之后会按它来理解我们的关系。"


def _format_memory_batch_confirmation_reply(items: list[dict[str, str]]) -> str:
    count = len(items)
    sample = _brief_memory_content(str(items[0].get("content") or ""), limit=100) if items else ""
    if sample:
        return f"我已经确认 {count} 条待确认记忆，之后会按它们来理解我们的关系。\n例如：{sample}"
    return f"我已经确认 {count} 条待确认记忆，之后会按它们来理解我们的关系。"


def _format_memory_archive_reply(item: dict[str, str]) -> str:
    category = str(item.get("category") or "记忆")
    content = _brief_memory_content(str(item.get("content") or ""), limit=120)
    if content:
        return f"我已经不采用这条待确认的{_memory_category_label(category)}，它不会进入后续上下文。\n{content}"
    return f"我已经不采用这条待确认的{_memory_category_label(category)}，它不会进入后续上下文。"


def _format_memory_batch_archive_reply(items: list[dict[str, str]]) -> str:
    count = len(items)
    sample = _brief_memory_content(str(items[0].get("content") or ""), limit=100) if items else ""
    if sample:
        return f"我已经不采用这 {count} 条待确认记忆，它们不会进入后续上下文。\n例如：{sample}"
    return f"我已经不采用这 {count} 条待确认记忆，它们不会进入后续上下文。"


def _memory_category_label(category: str) -> str:
    return {
        "relationship": "关系记忆",
        "preference": "偏好记忆",
        "instruction": "长期指令",
        "profile": "用户画像",
        "episode": "事件记忆",
        "task": "任务记忆",
    }.get(category, "记忆")


def _brief_memory_content(detail: str, *, limit: int) -> str:
    text = detail.strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n...(已截断)"


_PENDING_MEMORY_CONFIRMATION_MARKERS = (
    "确认这条记忆",
    "确认这个记忆",
    "确认刚才的记忆",
    "确认刚才那条",
    "这条可以记",
    "这个可以记",
    "可以记住",
    "就按这个记",
    "确认这个关系方向",
    "这个方向可以记",
)

_PENDING_MEMORY_REJECTION_MARKERS = (
    "不用记这条",
    "不要记这条",
    "别记这条",
    "不用记刚才",
    "不要记刚才",
    "别记刚才",
    "删掉刚才那条",
    "删除刚才那条",
    "撤销刚才那条",
    "这条不要记",
    "这个不要记",
    "不用确认这条",
    "不要确认这条",
)

_PENDING_MEMORY_BATCH_CONFIRMATION_MARKERS = (
    "确认全部待确认",
    "确认所有待确认",
    "全部确认",
    "全都确认",
    "这些都可以记",
    "全部可以记住",
    "都可以记住",
)

_PENDING_MEMORY_BATCH_REJECTION_MARKERS = (
    "全部不用记",
    "全部不要记",
    "全都不用记",
    "全都不要记",
    "撤销全部待确认",
    "删除全部待确认",
    "这些都不要记",
    "这些不用记",
    "全部不要确认",
)

_PENDING_MEMORY_ORDINAL_MARKERS = (
    ("第一条", 1),
    ("第一个", 1),
    ("第 1 条", 1),
    ("第二条", 2),
    ("第二个", 2),
    ("第 2 条", 2),
    ("第三条", 3),
    ("第三个", 3),
    ("第 3 条", 3),
    ("第四条", 4),
    ("第四个", 4),
    ("第 4 条", 4),
    ("第五条", 5),
    ("第五个", 5),
    ("第 5 条", 5),
)
