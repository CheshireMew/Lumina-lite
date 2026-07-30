from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from lumina_lite.memory.constants import MEMORY_ENTRY_SEPARATOR


@dataclass(frozen=True)
class MemoryContextPack:
    user_profile: str = ""
    relationship: str = ""
    relationship_summary: str = ""
    episodes: str = ""
    recent_episodes: str = ""
    open_loops: str = ""

    def stable_text(self) -> str:
        return "\n\n".join(
            part
            for part in (
                self.user_profile.strip(),
                self.relationship.strip(),
            )
            if part
        )

    def full_text(self) -> str:
        return "\n\n".join(
            part
            for part in (
                self.stable_text(),
                self.episodes.strip(),
                self.recent_episodes.strip(),
                self.open_loops.strip(),
            )
            if part
        )

    def session_resume_hint(self) -> str:
        return _resume_hint_from_memory_blocks(self.open_loops)


def _resume_hint_from_memory_blocks(value: str, limit: int = 220) -> str:
    blocks = [
        block
        for block in _iter_memory_entries(value)
    ]
    for block in reversed([item for item in blocks if item.strip()]):
        hint = _resume_hint_from_content(block)
        if hint:
            return _truncate_hint(hint, limit=limit)
    return ""


def _resume_hint_from_content(content: str) -> str:
    parts: list[str] = []
    fallback: list[str] = []
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line == "共同任务摘要:":
            continue
        if line.startswith("- 完成了什么:"):
            parts.append(line.removeprefix("- 完成了什么:").strip())
            continue
        if line.startswith("- 下一步:"):
            parts.append("下一步：" + line.removeprefix("- 下一步:").strip())
            continue
        if line.startswith("- Goal:"):
            parts.append(line.removeprefix("- Goal:").strip())
            continue
        if line.startswith("- 我们完成了什么："):
            parts.append(line.removeprefix("- 我们完成了什么：").strip())
            continue
        if line.startswith("- 下一步："):
            parts.append("下一步：" + line.removeprefix("- 下一步：").strip())
            continue
        if not line.startswith("- "):
            fallback.append(line)
    return "；".join(_dedupe_hint_parts(parts or fallback[:2]))


def _dedupe_hint_parts(parts: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for part in parts:
        text = " ".join(part.split())
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def _truncate_hint(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _iter_memory_entries(value: str) -> Iterator[str]:
    text = value.strip()
    if not text:
        return
    for entry in text.split(MEMORY_ENTRY_SEPARATOR):
        if entry.strip():
            yield entry.strip()
