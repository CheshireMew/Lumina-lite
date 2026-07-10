from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from lumina_lite.companion.context import CompanionContext


class MarkdownMemoryStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.episodes_dir = self.root / "episodes"
        self.history_dir = self.root / "history"
        self.index_dir = self.root / "index"

    def ensure_initialized(self) -> None:
        self.episodes_dir.mkdir(parents=True, exist_ok=True)
        self.history_dir.mkdir(parents=True, exist_ok=True)
        self.index_dir.mkdir(parents=True, exist_ok=True)
        for name, heading in {
            "profile.md": "# Profile\n",
            "relationship.md": "# Relationship\n",
            "preferences.md": "# Preferences\n",
            "instructions.md": "# Instructions\n",
        }.items():
            path = self.root / name
            if not path.exists():
                path.write_text(heading + "\n", encoding="utf-8")

    def read_stable_sections(self) -> dict[str, str]:
        sections: dict[str, str] = {}
        for key, name in (
            ("profile", "profile.md"),
            ("relationship", "relationship.md"),
            ("preferences", "preferences.md"),
            ("instructions", "instructions.md"),
        ):
            sections[key] = _active_memory_text(_strip_stable_heading(name, self.read_text_file(name)))
        return sections

    def read_text_file(self, name: str) -> str:
        path = self.root / name
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8").strip()

    def list_memory_items(self, *, include_archived: bool = False) -> list[dict[str, str]]:
        items: list[dict[str, str]] = []
        for path in self._memory_files():
            for block in _memory_blocks(path.read_text(encoding="utf-8")):
                status = _memory_status(block)
                if status != "active" and not include_archived:
                    continue
                memory_id = _memory_field(block, "- id:")
                if not memory_id:
                    continue
                item = {
                    "id": memory_id,
                    "category": _memory_category(block),
                    "status": status,
                    "source": _memory_field(block, "- source:"),
                    "content": _memory_content(block),
                }
                episode_type = _memory_episode_type(block)
                if episode_type:
                    item["episode_type"] = episode_type
                items.append(item)
        return items

    def read_recent_turns(self, limit: int, *, since: datetime | None = None) -> str:
        turns = self.list_history_turns(limit, since=since)
        chunks: list[str] = []
        for item in turns:
            time_text = str(item.get("time") or "")
            user_message = str(item.get("user_message") or "")
            assistant_message = str(item.get("assistant_message") or "")
            chunks.append(
                f"## {time_text}\n\n### User\n\n{user_message}\n\n"
                f"### Assistant\n\n{assistant_message}"
            )
        return "\n\n".join(chunks)

    def list_history_turns(
        self,
        limit: int,
        *,
        since: datetime | None = None,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        turns: list[dict[str, Any]] = []
        files = sorted(self.history_dir.glob("*.jsonl"), reverse=True)
        for path in files:
            if len(turns) >= limit:
                break
            day_turns: list[dict[str, Any]] = []
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict):
                    if since is not None and not _is_after(item.get("time"), since):
                        continue
                    day_turns.append(item)
            turns.extend(reversed(day_turns[-(limit - len(turns)) :]))
        return list(reversed(turns[:limit]))

    def search_episodes(self, query: str, limit: int = 5) -> str:
        terms = [term.lower() for term in query.split() if len(term) >= 2]
        if not terms:
            return ""

        matches: list[str] = []
        for path in sorted(self.episodes_dir.glob("*.md"), reverse=True):
            text = _active_memory_text(path.read_text(encoding="utf-8"))
            lower = text.lower()
            if any(term in lower for term in terms):
                matches.append(text.strip())
            if len(matches) >= limit:
                break
        return "\n\n".join(matches)

    def read_recent_episodes(self, limit: int = 3) -> str:
        if limit <= 0:
            return ""
        matches: list[str] = []
        for path in sorted(self.episodes_dir.glob("*.md"), reverse=True):
            blocks = [
                block.strip()
                for block in _memory_blocks(path.read_text(encoding="utf-8"))
                if _memory_status(block) == "active"
            ]
            for block in reversed(blocks):
                matches.append(block)
                if len(matches) >= limit:
                    return "\n\n".join(matches)
        return "\n\n".join(matches)

    def append_history_turn(
        self,
        *,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
        created_at: datetime,
    ) -> str:
        day = created_at.strftime("%Y-%m-%d")
        turn_id = f"turn_{created_at.strftime('%Y%m%d_%H%M%S_%f')}"
        path = self.history_dir / f"{day}.jsonl"
        entry = {
            "id": turn_id,
            "time": created_at.isoformat(),
            "user_id": context.user_id,
            "character_id": context.character_id,
            "session_id": context.session_id,
            "user_message": user_message,
            "assistant_message": assistant_message,
        }
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return turn_id

    def append_memory_item(
        self,
        *,
        category: str,
        content: str,
        source: str = "manual",
        confidence: float = 1.0,
        status: str = "active",
        episode_type: str = "",
        created_at: datetime,
    ) -> str:
        safe_category = self._safe_category(category)
        safe_status = _safe_memory_status(status)
        safe_episode_type = _safe_episode_type(
            episode_type
            or _infer_episode_type(
                category=safe_category,
                source=source,
                content=content,
            )
        )
        target = self._category_path(safe_category, created_at)
        memory_id = f"mem_{created_at.strftime('%Y%m%d_%H%M%S_%f')}"
        episode_type_line = f"- episode_type: {safe_episode_type}\n" if safe_episode_type else ""
        entry = (
            f"\n## {created_at.strftime('%Y-%m-%d %H:%M')} | {safe_category} | "
            f"confidence: {confidence:.2f}\n\n"
            f"- id: {memory_id}\n"
            f"- source: {source}\n"
            f"- status: {safe_status}\n"
            f"{episode_type_line}"
            "\n"
            f"{content.strip()}\n"
        )
        with target.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(entry)
        return memory_id

    def archive_memory_item(self, memory_id: str) -> bool:
        return self.update_memory_item_status(memory_id, "archived")

    def confirm_memory_item(self, memory_id: str) -> bool:
        return self.update_memory_item_status(memory_id, "active")

    def update_memory_item_status(self, memory_id: str, status: str) -> bool:
        target_id = memory_id.strip()
        target_status = _safe_memory_status(status)
        if not target_id:
            return False
        for path in self._memory_files():
            text = path.read_text(encoding="utf-8")
            updated, changed = _replace_memory_status(text, target_id, target_status)
            if not changed:
                continue
            path.write_text(updated, encoding="utf-8", newline="\n")
            return True
        return False

    def update_memory_item_content(self, memory_id: str, content: str) -> bool:
        target_id = memory_id.strip()
        next_content = content.strip()
        if not target_id or not next_content:
            return False
        for path in self._memory_files():
            text = path.read_text(encoding="utf-8")
            updated, changed = _replace_memory_content(text, target_id, next_content)
            if not changed:
                continue
            path.write_text(updated, encoding="utf-8", newline="\n")
            return True
        return False

    def _category_path(self, category: str, created_at: datetime) -> Path:
        if category == "profile":
            return self.root / "profile.md"
        if category == "relationship":
            return self.root / "relationship.md"
        if category == "preference":
            return self.root / "preferences.md"
        if category == "instruction":
            return self.root / "instructions.md"
        return self.episodes_dir / f"{created_at.strftime('%Y-%m')}.md"

    def _safe_category(self, category: str) -> str:
        value = category.strip().lower()
        allowed = {"profile", "relationship", "preference", "instruction", "episode", "task"}
        return value if value in allowed else "episode"

    def _memory_files(self) -> list[Path]:
        stable = [
            self.root / "profile.md",
            self.root / "relationship.md",
            self.root / "preferences.md",
            self.root / "instructions.md",
        ]
        return [path for path in stable if path.exists()] + sorted(self.episodes_dir.glob("*.md"), reverse=True)


def _strip_stable_heading(name: str, text: str) -> str:
    heading = {
        "profile.md": "# Profile",
        "relationship.md": "# Relationship",
        "preferences.md": "# Preferences",
        "instructions.md": "# Instructions",
    }.get(name)
    if heading is None:
        return text.strip()
    lines = text.strip().splitlines()
    if lines and lines[0].strip() == heading:
        return "\n".join(lines[1:]).strip()
    return text.strip()


def _active_memory_text(text: str) -> str:
    blocks = _memory_blocks(text)
    if not blocks:
        return text.strip()
    active_blocks = [block for block in blocks if _memory_status(block) == "active"]
    return "\n\n".join(block.strip() for block in active_blocks).strip()


def _replace_memory_status(text: str, memory_id: str, status: str) -> tuple[str, bool]:
    blocks = _memory_blocks(text)
    if not blocks:
        return text, False

    prefix = text[: text.find("## ")] if "## " in text else ""
    changed = False
    updated_blocks: list[str] = []
    for block in blocks:
        if not _block_has_memory_id(block, memory_id):
            updated_blocks.append(block.strip())
            continue
        lines = block.splitlines()
        replaced_lines: list[str] = []
        replaced = False
        for line in lines:
            if line.strip().startswith("- status:"):
                replaced_lines.append(f"- status: {status}")
                replaced = True
            else:
                replaced_lines.append(line)
        if replaced:
            block = "\n".join(replaced_lines)
            changed = True
        updated_blocks.append(block.strip())

    if not changed:
        return text, False
    updated_text = prefix.rstrip()
    if updated_text:
        updated_text += "\n\n"
    updated_text += "\n\n".join(updated_blocks).strip()
    return updated_text.rstrip() + "\n", True


def _replace_memory_content(text: str, memory_id: str, content: str) -> tuple[str, bool]:
    blocks = _memory_blocks(text)
    if not blocks:
        return text, False

    prefix = text[: text.find("## ")] if "## " in text else ""
    changed = False
    updated_blocks: list[str] = []
    for block in blocks:
        if not _block_has_memory_id(block, memory_id):
            updated_blocks.append(block.strip())
            continue
        updated_blocks.append(_block_with_content(block, content).strip())
        changed = True

    if not changed:
        return text, False
    updated_text = prefix.rstrip()
    if updated_text:
        updated_text += "\n\n"
    updated_text += "\n\n".join(updated_blocks).strip()
    return updated_text.rstrip() + "\n", True


def _block_with_content(block: str, content: str) -> str:
    lines = block.splitlines()
    content_start = _memory_content_start_index(lines)
    if content_start >= len(lines):
        return block.rstrip() + "\n\n" + content.strip()
    return "\n".join(lines[:content_start]).rstrip() + "\n\n" + content.strip()


def _memory_content_start_index(lines: list[str]) -> int:
    for index, raw_line in enumerate(lines[1:], start=1):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(("- id:", "- source:", "- status:", "- episode_type:")):
            continue
        return index
    return len(lines)


def _memory_blocks(text: str) -> list[str]:
    blocks: list[str] = []
    current: list[str] = []
    for line in text.splitlines():
        if line.startswith("## "):
            if current:
                blocks.append("\n".join(current))
            current = [line]
            continue
        if current:
            current.append(line)
    if current:
        blocks.append("\n".join(current))
    return blocks


def _memory_status(block: str) -> str:
    for line in block.splitlines():
        stripped = line.strip()
        if stripped.startswith("- status:"):
            return stripped.split(":", 1)[1].strip().lower() or "active"
    return "active"


def _safe_memory_status(status: str) -> str:
    value = status.strip().lower()
    return value if value in {"active", "pending", "archived"} else "active"


def _memory_field(block: str, prefix: str) -> str:
    for line in block.splitlines():
        stripped = line.strip()
        if stripped.startswith(prefix):
            return stripped.split(":", 1)[1].strip()
    return ""


def _block_has_memory_id(block: str, memory_id: str) -> bool:
    return _memory_field(block, "- id:") == memory_id


def _memory_category(block: str) -> str:
    first_line = block.splitlines()[0].strip() if block.splitlines() else ""
    parts = [part.strip() for part in first_line.removeprefix("## ").split("|")]
    if len(parts) >= 2:
        return parts[1]
    return "episode"


def _memory_content(block: str) -> str:
    lines: list[str] = []
    metadata_done = False
    for raw_line in block.splitlines()[1:]:
        line = raw_line.strip()
        if not metadata_done:
            if not line:
                continue
            if line.startswith(("- id:", "- source:", "- status:", "- episode_type:")):
                continue
            metadata_done = True
        lines.append(raw_line.rstrip())
    return "\n".join(lines).strip()


def _memory_episode_type(block: str) -> str:
    explicit = _safe_episode_type(_memory_field(block, "- episode_type:"))
    if explicit:
        return explicit
    return _infer_episode_type(
        category=_memory_category(block),
        source=_memory_field(block, "- source:"),
        content=_memory_content(block),
    )


def _safe_episode_type(value: str) -> str:
    normalized = value.strip().lower()
    allowed = {"task_result", "common_experience", "phase_milestone"}
    return normalized if normalized in allowed else ""


def _infer_episode_type(*, category: str, source: str, content: str) -> str:
    if source == "task_phase_summary" or "阶段任务摘要：" in content:
        return "phase_milestone"
    if category == "task" or source == "agent_task":
        return "task_result"
    if category == "episode":
        return "common_experience"
    return ""


def _is_after(value: object, cutoff: datetime) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        return datetime.fromisoformat(value) > cutoff
    except ValueError:
        return False
