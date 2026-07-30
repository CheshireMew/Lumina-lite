from __future__ import annotations

from collections.abc import Iterator

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack
from lumina_lite.providers.types import ProviderRequestError


class UnavailableLLMProvider:
    provider_id = "unavailable"
    context_window_tokens = 16_384
    max_output_tokens = 2_048

    def __init__(self, reason: str) -> None:
        self.unavailable_reason = reason.strip() or "The selected chat connection is unavailable."

    def start(self) -> None:
        return None

    def generate_reply(self, context: CompanionContext, pack: ContextPack) -> str:
        del context, pack
        raise ProviderRequestError("unavailable", detail=self.unavailable_reason)

    def stream_reply(self, context: CompanionContext, pack: ContextPack) -> Iterator[str]:
        del context, pack
        raise ProviderRequestError("unavailable", detail=self.unavailable_reason)
        yield ""

    def stop(self) -> None:
        return None
