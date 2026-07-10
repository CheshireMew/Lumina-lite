from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ConversationTurn:
    turn_id: str
    created_at: datetime
    user_id: str
    character_id: str
    user_message: str
    assistant_message: str


@dataclass(frozen=True)
class MemoryContextPack:
    profile: str = ""
    relationship: str = ""
    relationship_summary: str = ""
    relationship_card: str = ""
    preferences: str = ""
    instructions: str = ""
    episodes: str = ""
    recent_episodes: str = ""
    recent_turns: str = ""

    def stable_text(self) -> str:
        return "\n\n".join(
            part
            for part in (
                self.profile.strip(),
                self.relationship.strip(),
                self.preferences.strip(),
                self.instructions.strip(),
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
            )
            if part
        )

    def prompt_stable_text(self) -> str:
        return "\n\n".join(
            part
            for part in (
                self.profile.strip(),
                self.prompt_relationship_text(),
                self.preferences.strip(),
                self.instructions.strip(),
            )
            if part
        )

    def prompt_relationship_text(self) -> str:
        relationship_state = self.relationship_card.strip()
        relationship_details = (self.relationship_summary or self.relationship).strip()
        if relationship_state and relationship_details:
            return f"{relationship_state}\n\n关系细节:\n{relationship_details}"
        return relationship_state or relationship_details

    def prompt_full_text(self) -> str:
        return "\n\n".join(
            part
            for part in (
                self.prompt_stable_text(),
                self.prompt_episodes_text(),
            )
            if part
        )

    def prompt_episodes_text(self) -> str:
        return _join_prompt_memory_blocks(self.episodes, self.recent_episodes)

    def session_resume_hint(self) -> str:
        return _resume_hint_from_memory_blocks(self.recent_episodes)


@dataclass(frozen=True)
class MemoryWriteCandidate:
    category: str
    content: str
    source: str = "companion_turn"
    confidence: float = 0.70


@dataclass(frozen=True)
class MemoryCapture:
    memory_id: str
    category: str
    source: str
    content: str
    status: str = "active"
    explanation: str = ""

    def to_dict(self) -> dict[str, str]:
        data = {
            "memory_id": self.memory_id,
            "category": self.category,
            "source": self.source,
            "content": self.content,
            "status": self.status,
        }
        if self.explanation:
            data["explanation"] = self.explanation
        return data


def _join_prompt_memory_blocks(*values: str) -> str:
    seen: set[str] = set()
    blocks: list[str] = []
    for value in values:
        for block in _iter_memory_blocks(value):
            content = _prompt_memory_block_content(block)
            if not content or content in seen:
                continue
            seen.add(content)
            blocks.append(content)
    return "\n\n".join(blocks)


def _resume_hint_from_memory_blocks(value: str, limit: int = 220) -> str:
    blocks = [
        _prompt_memory_block_content(block)
        for block in _iter_memory_blocks(value)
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
        if not line or line in {"共同任务摘要:", "Task memory summary:"}:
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


def _iter_memory_blocks(value: str) -> Iterator[str]:
    text = value.strip()
    if not text:
        return
    if not any(line.startswith("## ") for line in text.splitlines()):
        yield text
        return

    current: list[str] = []
    for line in text.splitlines():
        if line.startswith("## "):
            if current:
                yield "\n".join(current)
            current = [line]
            continue
        if current:
            current.append(line)
    if current:
        yield "\n".join(current)


def _prompt_memory_block_content(block: str) -> str:
    lines: list[str] = []
    metadata_done = False
    for raw_line in block.splitlines():
        line = raw_line.strip()
        if line.startswith("## "):
            continue
        if not metadata_done:
            if not line:
                continue
            if line.startswith(("- id:", "- source:", "- status:", "- confidence:", "- episode_type:")):
                continue
            metadata_done = True
        lines.append(raw_line.rstrip())
    return "\n".join(lines).strip()
