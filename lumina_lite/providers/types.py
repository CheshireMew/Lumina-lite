from __future__ import annotations

from typing import Protocol

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack


class LLMProvider(Protocol):
    provider_id: str

    def generate_reply(self, context: CompanionContext, pack: ContextPack) -> str:
        ...


class STTProvider(Protocol):
    provider_id: str
    available: bool

    def transcribe(self, audio_path: str) -> str:
        ...


class TTSProvider(Protocol):
    provider_id: str
    available: bool

    def speak(self, text: str) -> None:
        ...


class VisionProvider(Protocol):
    provider_id: str
    available: bool

    def describe_image(self, image_path: str) -> str:
        ...
