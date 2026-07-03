from __future__ import annotations

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry


class TurnService:
    def __init__(self, memory: MemoryService, providers: ProviderRegistry) -> None:
        self._memory = memory
        self._providers = providers

    def run_turn(self, context: CompanionContext, user_message: str) -> str:
        pack = ContextPack(
            memory_context=self._memory.build_context(user_message),
            recent_turns=self._memory.get_recent_turns_text(),
            user_message=user_message,
        )
        assistant_message = self._providers.llm.generate_reply(context, pack)
        self._memory.record_turn(
            context=context,
            user_message=user_message,
            assistant_message=assistant_message,
        )
        return assistant_message
