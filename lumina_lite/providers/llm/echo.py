from __future__ import annotations

import json
from collections.abc import Iterator

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack


class EchoLLMProvider:
    provider_id = "echo"
    context_window_tokens = 16_384
    max_output_tokens = 2_048

    def start(self) -> None:
        return None

    def generate_reply(self, context: CompanionContext, pack: ContextPack) -> str:
        prefix = f"{context.user_name}，"
        if pack.request_purpose in {"conversation_turn", "runtime_event_turn"}:
            try:
                role_context = json.loads(pack.companion_state or "{}")
            except json.JSONDecodeError:
                role_context = {}
            contract = role_context.get("contract", {})
            forced_act = str(contract.get("forced_dialogue_act") or "")
            runtime_sources = role_context.get("sources", {}).get("runtime_facts", [])
            runtime_refs = [
                str(item.get("id") or "")
                for item in runtime_sources
                if isinstance(item, dict) and item.get("id")
            ]
            dialogue_act = forced_act or "respond"
            route = "runtime_event" if forced_act else "conversation"
            source_refs = runtime_refs[:1] if forced_act else ["current_message"]
            return json.dumps(
                {
                    "route": route,
                    "dialogue_act": dialogue_act,
                    "scene": "对方刚发来一条消息",
                    "user_intent": "希望得到当前回应",
                    "response_strategy": "直接确认已收到的信息",
                    "speech": f"{prefix}我已经收到：{pack.user_message}",
                    "affect": "neutral",
                    "stance": {},
                    "relationship_observation": {},
                    "grounding": {
                        "claims": [
                            {"text": "已收到当前信息", "source_refs": source_refs}
                        ],
                        "uncertain_points": [],
                    },
                    "task": None,
                    "task_control": None,
                },
                ensure_ascii=False,
            )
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
    if pack.user_profile_context.strip():
        parts.append("我会按你已经说明的偏好来回应。")
    if pack.character_profile_context.strip():
        parts.append("我会自然延续我们相处中慢慢形成的样子。")
    if pack.episodes_context.strip():
        excerpt = _memory_excerpt(pack.episodes_context, limit=96)
        if excerpt:
            parts.append(f"我记得最近的重要进展：{excerpt}")
        else:
            parts.append("我记得最近的重要进展。")
    if pack.conversation_messages:
        parts.append("我也记得刚才我们聊过的内容。")
    if not parts and pack.companion_state.strip():
        parts.append("我也读到了当前伴侣判断。")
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
