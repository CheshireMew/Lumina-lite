from __future__ import annotations

from collections.abc import Iterator
from typing import Protocol

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack


class ProviderRequestError(RuntimeError):
    def __init__(
        self,
        kind: str,
        *,
        detail: str = "",
        status_code: int = 0,
    ) -> None:
        self.kind = kind
        self.detail = detail
        self.status_code = status_code
        super().__init__(detail or kind)


class LLMProvider(Protocol):
    provider_id: str
    context_window_tokens: int
    max_output_tokens: int

    def start(self) -> None:
        ...

    def generate_reply(self, context: CompanionContext, pack: ContextPack) -> str:
        ...

    def stream_reply(self, context: CompanionContext, pack: ContextPack) -> Iterator[str]:
        ...

    def stop(self) -> None:
        ...


class STTProvider(Protocol):
    provider_id: str

    @property
    def unavailable_reason(self) -> str:
        ...

    @property
    def model_ready(self) -> bool:
        ...

    @property
    def available(self) -> bool:
        ...

    def transcribe(self, audio_path: str) -> str:
        ...

    def transcribe_audio(self, audio_data: object) -> str:
        ...

    def start(self) -> None:
        ...

    def stop(self) -> None:
        ...


class TTSProvider(Protocol):
    provider_id: str

    @property
    def available(self) -> bool:
        ...

    def start(self) -> None:
        ...

    def speak(self, text: str, *, style: str = "natural") -> None:
        ...

    def stop(self) -> None:
        ...
