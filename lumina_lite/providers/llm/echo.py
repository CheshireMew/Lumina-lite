from __future__ import annotations

from collections.abc import Iterator

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack


class EchoLLMProvider:
    provider_id = "echo"

    def generate_reply(self, context: CompanionContext, pack: ContextPack) -> str:
        prefix = f"{context.user_name}，"
        if pack.memory_context.strip():
            return f"{prefix}我已经收到：{pack.user_message}\n\n我也读到了当前 Markdown 记忆上下文。"
        return f"{prefix}我已经收到：{pack.user_message}"

    def stream_reply(self, context: CompanionContext, pack: ContextPack) -> Iterator[str]:
        yield self.generate_reply(context, pack)
