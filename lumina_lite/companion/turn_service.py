from __future__ import annotations

from collections.abc import Callable, Iterator

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry


class TurnService:
    def __init__(
        self,
        memory: MemoryService,
        providers: ProviderRegistry,
        *,
        system_prompt: str = "",
    ) -> None:
        self._memory = memory
        self._providers = providers
        self._system_prompt = system_prompt

    def run_turn(self, context: CompanionContext, user_message: str) -> str:
        pack = self.build_context_pack(user_message)
        assistant_message = self._providers.llm.generate_reply(context, pack)
        self.record_turn(context, user_message, assistant_message)
        return assistant_message

    def stream_turn(
        self,
        context: CompanionContext,
        user_message: str,
        *,
        should_stop: Callable[[], bool] | None = None,
    ) -> Iterator[str]:
        pack = self.build_context_pack(user_message)
        stream_reply = getattr(self._providers.llm, "stream_reply", None)
        if callable(stream_reply):
            source = stream_reply(context, pack)
        else:
            source = _chunk_text(self._providers.llm.generate_reply(context, pack))

        for chunk in source:
            if should_stop is not None and should_stop():
                break
            if chunk:
                yield str(chunk)

    def build_context_pack(self, user_message: str) -> ContextPack:
        return ContextPack(
            memory_context=self._memory.build_context(user_message),
            recent_turns=self._memory.get_recent_turns_text(),
            user_message=user_message,
            system_prompt=self._system_prompt,
        )

    def record_turn(
        self,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
    ) -> str:
        return self._memory.record_turn(
            context=context,
            user_message=user_message,
            assistant_message=assistant_message,
        )


def _chunk_text(text: str, size: int = 32) -> Iterator[str]:
    for index in range(0, len(text), size):
        yield text[index : index + size]
