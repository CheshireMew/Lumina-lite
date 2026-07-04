from __future__ import annotations

from lumina_lite.config.models import AppConfig
from lumina_lite.providers.llm.echo import EchoLLMProvider
from lumina_lite.providers.llm.pollinations import PollinationsLLMProvider
from lumina_lite.providers.stt.none import NoneSTTProvider
from lumina_lite.providers.stt.sensevoice import SenseVoiceSTTProvider
from lumina_lite.providers.tts.edge import EdgeTTSProvider
from lumina_lite.providers.tts.none import NoneTTSProvider
from lumina_lite.providers.tts.sapi import SapiTTSProvider
from lumina_lite.providers.types import LLMProvider, STTProvider, TTSProvider, VisionProvider
from lumina_lite.providers.vision.none import NoneVisionProvider


class ProviderRegistry:
    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self.llm = self._create_llm(config.providers.llm)
        self.stt = self._create_stt(config.providers.stt)
        self.tts = self._create_tts(config.providers.tts)
        self.vision = self._create_vision(config.providers.vision)

    def _create_llm(self, provider_id: str) -> LLMProvider:
        if provider_id == "echo":
            return EchoLLMProvider()
        if provider_id == "pollinations":
            providers = self._config.providers
            return PollinationsLLMProvider(
                model=providers.llm_model,
                base_url=providers.llm_base_url,
                api_key=providers.llm_api_key,
                temperature=providers.llm_temperature,
                top_p=providers.llm_top_p,
                presence_penalty=providers.llm_presence_penalty,
                frequency_penalty=providers.llm_frequency_penalty,
            )
        raise ValueError(f"Unsupported LLM provider: {provider_id}")

    def _create_stt(self, provider_id: str) -> STTProvider:
        if provider_id == "none":
            return NoneSTTProvider()
        if provider_id == "sensevoice":
            providers = self._config.providers
            return SenseVoiceSTTProvider(
                model_dir=providers.stt_model_dir,
                device=providers.stt_device,
            )
        raise ValueError(f"Unsupported STT provider: {provider_id}")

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
        raise ValueError(f"Unsupported TTS provider: {provider_id}")

    def _create_vision(self, provider_id: str) -> VisionProvider:
        if provider_id == "none":
            return NoneVisionProvider()
        raise ValueError(f"Unsupported Vision provider: {provider_id}")

    def capability_status(self) -> dict[str, dict[str, object]]:
        return {
            "llm": {
                "provider": getattr(self.llm, "provider_id", self._config.providers.llm),
                "available": True,
            },
            "stt": {
                "provider": self.stt.provider_id,
                "available": self.stt.available,
                "reason": getattr(self.stt, "unavailable_reason", ""),
            },
            "tts": {
                "provider": self.tts.provider_id,
                "available": self.tts.available,
                "reason": getattr(self.tts, "unavailable_reason", ""),
            },
            "vision": {
                "provider": self.vision.provider_id,
                "available": self.vision.available,
            },
        }
