from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Generic, TypeVar

from lumina_lite.contracts.providers import STTProvider, TTSProvider

ProviderT = TypeVar("ProviderT")


class LazyProvider(Generic[ProviderT]):
    """Construct an optional provider only when a real provider operation starts."""

    def __init__(
        self,
        *,
        provider_id: str,
        factory: Callable[[], ProviderT],
        availability: Callable[[], tuple[bool, str]],
    ) -> None:
        self.provider_id = provider_id
        self._factory = factory
        self._availability = availability
        self._instance: ProviderT | None = None
        self._instance_lock = threading.RLock()

    @property
    def available(self) -> bool:
        instance = self._instance
        if instance is not None:
            return bool(getattr(instance, "available", False))
        return self._availability()[0]

    @property
    def unavailable_reason(self) -> str:
        instance = self._instance
        if instance is not None:
            return str(getattr(instance, "unavailable_reason", ""))
        return self._availability()[1]

    @property
    def is_loaded(self) -> bool:
        return self._instance is not None

    def _load(self) -> ProviderT:
        with self._instance_lock:
            if self._instance is None:
                self._instance = self._factory()
            return self._instance

    def __getattr__(self, name: str) -> object:
        if name.startswith("__"):
            raise AttributeError(name)
        return getattr(self._load(), name)


class LazySTTProvider(LazyProvider[STTProvider]):
    @property
    def model_ready(self) -> bool:
        return bool(self._load().model_ready)

    def transcribe(self, audio_path: str) -> str:
        return str(self._load().transcribe(audio_path))

    def transcribe_audio(self, audio_data: object) -> str:
        return str(self._load().transcribe_audio(audio_data))

    def start(self) -> None:
        self._load().start()

    def stop(self) -> None:
        instance = self._instance
        if instance is not None:
            instance.stop()


class LazyTTSProvider(LazyProvider[TTSProvider]):
    def start(self) -> None:
        self._load().start()

    def speak(self, text: str, *, style: str = "natural") -> None:
        self._load().speak(text, style=style)

    def stop(self) -> None:
        instance = self._instance
        if instance is not None:
            instance.stop()
