from __future__ import annotations

from collections.abc import Iterator

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack


class EchoLLMProvider:
    provider_id = "echo"

    def start(self) -> None:
        return None

    def generate_reply(self, context: CompanionContext, pack: ContextPack) -> str:
        prefix = f"{context.user_name}，"
        context_hints = _context_hints(pack)
        if context_hints:
            return f"{prefix}我已经收到：{pack.user_message}\n\n{context_hints}"
        return f"{prefix}我已经收到：{pack.user_message}"

    def stream_reply(self, context: CompanionContext, pack: ContextPack) -> Iterator[str]:
        yield self.generate_reply(context, pack)

    def stop(self) -> None:
        return None


def _context_hints(pack: ContextPack) -> str:
    parts: list[str] = []
    relationship_focus = _state_value(pack.companion_state, "关系重点")
    relationship_contract = _state_value(pack.companion_state, "相处契约")
    recent_user_state = _state_value(pack.companion_state, "近期状态")
    session_context = _state_value(pack.companion_state, "会话接续")
    if pack.relationship_context.strip():
        excerpt = _memory_excerpt(pack.relationship_context)
        if excerpt:
            parts.append(f"我记得我们的相处方式：{excerpt}")
        else:
            parts.append("我记得我们的相处方式。")
    if relationship_focus:
        parts.append(f"我会把这轮对话放回这个重点里：{relationship_focus}")
    if relationship_contract:
        parts.append(f"我会按我们的相处契约：{relationship_contract}")
    if recent_user_state:
        parts.append(f"我记得你最近的状态：{recent_user_state}")
    if session_context == "new_session_recent_memory":
        parts.append("我会把最近记录当作接续线索，但不会假装一直在场。")
    if pack.preferences_context.strip():
        parts.append("我会按你已经说明的偏好来回应。")
    if pack.instructions_context.strip():
        parts.append("我会遵守你留下的长期指令。")
    if pack.episodes_context.strip():
        excerpt = _memory_excerpt(pack.episodes_context, limit=96)
        if excerpt:
            parts.append(f"我记得最近的重要进展：{excerpt}")
        else:
            parts.append("我记得最近的重要进展。")
    if pack.recent_turns.strip():
        parts.append("我也记得刚才我们聊过的内容。")
    if not parts and pack.companion_state.strip():
        parts.append("我也读到了当前伴侣判断。")
    if not parts and pack.memory_context.strip():
        parts.append("我也读到了当前 Markdown 记忆上下文。")
    return "\n".join(parts)


def _memory_excerpt(text: str, limit: int = 72) -> str:
    lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("## "):
            continue
        if line.startswith(("- id:", "- source:", "- status:")):
            continue
        lines.append(line)
    excerpt = " / ".join(lines).strip()
    if len(excerpt) <= limit:
        return excerpt
    return excerpt[:limit].rstrip() + "..."


def _state_value(text: str, label: str) -> str:
    prefix = f"- {label}:"
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith(prefix):
            return line.removeprefix(prefix).strip()
    return ""
