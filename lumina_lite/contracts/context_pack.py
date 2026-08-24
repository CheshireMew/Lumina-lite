from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ContextMessage:
    role: str
    content: str
    turn_id: str = ""
    created_at: str = ""


@dataclass(frozen=True)
class ContextPack:
    user_message: str
    request_role: str = "user"
    request_purpose: str = "chat"
    system_prompt: str = ""
    companion_state: str = ""
    conversation_messages: tuple[ContextMessage, ...] = ()
    input_token_budget: int = 0
    input_token_estimate: int = 0

    def conversation_text(self) -> str:
        labels = {"user": "User", "assistant": "Assistant"}
        return "\n\n".join(
            f"### {labels.get(message.role, message.role.title())}\n\n{message.content.strip()}"
            for message in self.conversation_messages
            if message.content.strip()
        )
