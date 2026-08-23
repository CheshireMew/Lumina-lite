from __future__ import annotations

import threading
from collections.abc import Mapping

from lumina_lite.config.ai_connections import resolve_chat_connection
from lumina_lite.config.chat_availability import resolve_chat_availability
from lumina_lite.config.models import AppConfig
from lumina_lite.providers.llm.echo import EchoLLMProvider
from lumina_lite.providers.llm.openai_compatible import OpenAICompatibleLLMProvider
from lumina_lite.providers.llm.unavailable import UnavailableLLMProvider
from lumina_lite.providers.stt.none import NoneSTTProvider
from lumina_lite.providers.stt.sensevoice import SenseVoiceSTTProvider
from lumina_lite.providers.tts.edge import EdgeTTSProvider
from lumina_lite.providers.tts.none import NoneTTSProvider
from lumina_lite.providers.tts.sapi import SapiTTSProvider
from lumina_lite.providers.types import LLMProvider, STTProvider, TTSProvider


class ProviderRegistry:
    def __init__(
        self,
        config: AppConfig,
        *,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        self._config = config
        self._provider_errors: dict[str, str] = {}
        self.llm_lock = threading.RLock()
        self.chat_connection = resolve_chat_connection(
            config.ai,
            environment=environment,
        )
        self.chat_availability = resolve_chat_availability(
            config,
            environment=environment,
        )
        self.llm = self._create_llm()
        self.stt = self._create_stt(config.providers.stt)
        self.tts = self._create_tts(config.providers.tts)

    @classmethod
    def reconfigured(
        cls,
        config: AppConfig,
        current: ProviderRegistry,
        *,
        replace_llm: bool,
        replace_stt: bool,
        replace_tts: bool,
        environment: Mapping[str, str] | None = None,
    ) -> ProviderRegistry:
        """Build the next registry while preserving unaffected provider instances."""

        registry = cls.__new__(cls)
        registry._config = config
        registry._provider_errors = {}
        registry.chat_connection = resolve_chat_connection(
            config.ai,
            environment=environment,
        )
        registry.chat_availability = resolve_chat_availability(
            config,
            environment=environment,
        )

        if replace_llm:
            registry.llm_lock = threading.RLock()
            registry.llm = registry._create_llm()
        else:
            registry.llm_lock = current.llm_lock
            registry.llm = current.llm
            registry._copy_provider_error(current, "llm")

        if replace_stt:
            registry.stt = registry._create_stt(config.providers.stt)
        else:
            registry.stt = current.stt
            registry._copy_provider_error(current, "stt")

        if replace_tts:
            registry.tts = registry._create_tts(config.providers.tts)
        else:
            registry.tts = current.tts
            registry._copy_provider_error(current, "tts")
        return registry

    def _copy_provider_error(
        self,
        current: ProviderRegistry,
        capability: str,
    ) -> None:
        reason = current._provider_errors.get(capability)
        if reason:
            self._provider_errors[capability] = reason

    def _create_llm(self) -> LLMProvider:
        connection = self.chat_connection
        availability = self.chat_availability
        if availability.available and connection.provider_id == "echo":
            return EchoLLMProvider()
        if availability.available:
            return OpenAICompatibleLLMProvider.from_connection(connection)
        reason = availability.reason or "The selected chat connection is unavailable."
        self._provider_errors["llm"] = reason
        return UnavailableLLMProvider(reason)

    def _create_stt(self, provider_id: str) -> STTProvider:
        if provider_id == "none":
            return NoneSTTProvider()
        if provider_id == "sensevoice":
            providers = self._config.providers
            return SenseVoiceSTTProvider(
                model_dir=providers.stt_model_dir,
                device=providers.stt_device,
            )
        self._provider_errors["stt"] = f"Unsupported STT provider: {provider_id}"
        return NoneSTTProvider()

    def _create_tts(self, provider_id: str) -> TTSProvider:
        if provider_id == "none":
            return NoneTTSProvider()
        if provider_id == "edge":
            providers = self._config.providers
            return EdgeTTSProvider(
                voice=providers.tts_voice,
                rate=providers.tts_rate,
                pitch=providers.tts_pitch,
                temp_root=self._config.app.data_dir / "cache" / "tts",
            )
        if provider_id == "sapi":
            return SapiTTSProvider(voice=self._config.providers.tts_voice)
        self._provider_errors["tts"] = f"Unsupported TTS provider: {provider_id}"
        return NoneTTSProvider()

    def capability_status(self) -> dict[str, dict[str, object]]:
        return {
            "llm": {
                "provider": self.llm.provider_id,
                "configured_provider": self._config.ai.chat_profile_id,
                "available": "llm" not in self._provider_errors,
                "reason": self._provider_errors.get("llm", ""),
                "reason_code": self.chat_availability.reason_code,
                "configured": self.chat_availability.configured,
                "verified": self.chat_availability.verified,
            },
            "stt": {
                "provider": self.stt.provider_id,
                "configured_provider": self._config.providers.stt,
                "available": self.stt.available and "stt" not in self._provider_errors,
                "reason": self._provider_errors.get("stt", "")
                or getattr(self.stt, "unavailable_reason", ""),
                "reason_code": "",
            },
            "tts": {
                "provider": self.tts.provider_id,
                "configured_provider": self._config.providers.tts,
                "available": self.tts.available and "tts" not in self._provider_errors,
                "reason": self._provider_errors.get("tts", "")
                or getattr(self.tts, "unavailable_reason", ""),
                "reason_code": "",
            },
        }
