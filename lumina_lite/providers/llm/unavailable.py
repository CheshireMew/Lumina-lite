from __future__ import annotations

from collections.abc import Iterator

from lumina_lite.config.defaults import (
    DEFAULT_CONTEXT_WINDOW_TOKENS,
    DEFAULT_MAX_OUTPUT_TOKENS,
)
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.context_pack import ContextPack
from lumina_lite.contracts.providers import ProviderRequestError


class UnavailableLLMProvider:
    provider_id = "unavailable"
    context_window_tokens = DEFAULT_CONTEXT_WINDOW_TOKENS
    max_output_tokens = DEFAULT_MAX_OUTPUT_TOKENS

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
