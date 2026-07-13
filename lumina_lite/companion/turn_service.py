from __future__ import annotations

from collections.abc import Callable

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry


class TurnService:
    """Provider request lifecycle and history persistence; never composes role prompts."""

    def __init__(
        self,
        memory: MemoryService,
        providers: ProviderRegistry,
    ) -> None:
        self._memory = memory
        self._providers = providers

    def generate_reply(
        self,
        context: CompanionContext,
        pack: ContextPack,
        *,
        should_stop: Callable[[], bool] | None = None,
    ) -> str:
        provider = self._providers.llm
        if _stopped(should_stop):
            return ""
        with self._providers.llm_lock:
            provider.start()
            if _stopped(should_stop):
                provider.stop()
                return ""
            reply = provider.generate_reply(context, pack)
            if _stopped(should_stop):
                provider.stop()
                return ""
            return reply

    def record_turn(
        self,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
        role_metadata: dict[str, object] | None = None,
    ) -> str:
        return self._memory.record_turn(
            context=context,
            user_message=user_message,
            assistant_message=assistant_message,
            role_metadata=role_metadata,
        )


def _stopped(should_stop: Callable[[], bool] | None) -> bool:
    return should_stop is not None and should_stop()
