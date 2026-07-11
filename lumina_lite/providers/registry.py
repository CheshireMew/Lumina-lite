from __future__ import annotations

import os

from lumina_lite.config.ai_connections import resolve_chat_connection
from lumina_lite.config.models import AppConfig
from lumina_lite.providers.llm.echo import EchoLLMProvider
from lumina_lite.providers.llm.openai_compatible import OpenAICompatibleLLMProvider
from lumina_lite.providers.stt.none import NoneSTTProvider
from lumina_lite.providers.stt.sensevoice import SenseVoiceSTTProvider
from lumina_lite.providers.tts.edge import EdgeTTSProvider
from lumina_lite.providers.tts.none import NoneTTSProvider
from lumina_lite.providers.tts.sapi import SapiTTSProvider
from lumina_lite.providers.types import LLMProvider, STTProvider, TTSProvider


class ProviderRegistry:
    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._provider_errors: dict[str, str] = {}
        self.llm = self._create_llm()
        self.stt = self._create_stt(config.providers.stt)
        self.tts = self._create_tts(config.providers.tts)

    def _create_llm(self) -> LLMProvider:
        connection = resolve_chat_connection(self._config.ai)
        if connection is not None and connection.template_id == "echo":
            return EchoLLMProvider()
        if connection is not None:
            return OpenAICompatibleLLMProvider(
                connection_id=connection.profile_id,
                endpoint=connection.chat_endpoint,
                model=connection.chat_model,
                api_key=os.environ.get("LUMINA_LITE_LLM_API_KEY") or connection.api_key,
            )
        self._provider_errors["llm"] = "The selected chat connection is missing or incompatible."
        return EchoLLMProvider()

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
            )
        if provider_id == "sapi":
            return SapiTTSProvider()
        self._provider_errors["tts"] = f"Unsupported TTS provider: {provider_id}"
        return NoneTTSProvider()

    def capability_status(self) -> dict[str, dict[str, object]]:
        return {
            "llm": {
                "provider": getattr(self.llm, "provider_id", self._config.ai.chat_connection_id),
                "configured_provider": self._config.ai.chat_connection_id,
                "available": "llm" not in self._provider_errors,
                "reason": self._provider_errors.get("llm", ""),
            },
            "stt": {
                "provider": self.stt.provider_id,
                "configured_provider": self._config.providers.stt,
                "available": self.stt.available and "stt" not in self._provider_errors,
                "reason": self._provider_errors.get("stt", "")
                or getattr(self.stt, "unavailable_reason", ""),
            },
            "tts": {
                "provider": self.tts.provider_id,
                "configured_provider": self._config.providers.tts,
                "available": self.tts.available and "tts" not in self._provider_errors,
                "reason": self._provider_errors.get("tts", "")
                or getattr(self.tts, "unavailable_reason", ""),
            },
        }
