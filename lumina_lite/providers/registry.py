from __future__ import annotations

import importlib.util
import os
from collections.abc import Mapping
from pathlib import Path

from lumina_lite.config.ai_connections import resolve_chat_connection
from lumina_lite.config.chat_availability import resolve_chat_availability
from lumina_lite.config.models import AppConfig
from lumina_lite.contracts.providers import LLMProvider, STTProvider, TTSProvider
from lumina_lite.providers.lazy import LazySTTProvider, LazyTTSProvider
from lumina_lite.providers.llm.echo import EchoLLMProvider
from lumina_lite.providers.llm.openai_compatible import OpenAICompatibleLLMProvider
from lumina_lite.providers.llm.unavailable import UnavailableLLMProvider
from lumina_lite.providers.llm_scheduler import LLMRequestScheduler
from lumina_lite.providers.stt.none import NoneSTTProvider
from lumina_lite.providers.tts.none import NoneTTSProvider


class ProviderRegistry:
    def __init__(
        self,
        config: AppConfig,
        *,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        self._config = config
        self._provider_errors: dict[str, str] = {}
        self.llm_scheduler = LLMRequestScheduler()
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
            registry.llm_scheduler = LLMRequestScheduler()
            registry.llm = registry._create_llm()
        else:
            registry.llm_scheduler = current.llm_scheduler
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
            return LazySTTProvider(
                provider_id="sensevoice",
                availability=_sensevoice_availability,
                factory=lambda: _create_sensevoice_provider(
                    model_dir=providers.stt_model_dir,
                    device=providers.stt_device,
                ),
            )
        self._provider_errors["stt"] = f"Unsupported STT provider: {provider_id}"
        return NoneSTTProvider()

    def _create_tts(self, provider_id: str) -> TTSProvider:
        if provider_id == "none":
            return NoneTTSProvider()
        if provider_id == "edge":
            providers = self._config.providers
            return LazyTTSProvider(
                provider_id="edge",
                availability=_edge_tts_availability,
                factory=lambda: _create_edge_tts_provider(
                    voice=providers.tts_voice,
                    rate=providers.tts_rate,
                    pitch=providers.tts_pitch,
                    temp_root=self._config.app.data_dir / "cache" / "tts",
                ),
            )
        if provider_id == "sapi":
            voice = self._config.providers.tts_voice
            return LazyTTSProvider(
                provider_id="sapi",
                availability=_sapi_availability,
                factory=lambda: _create_sapi_provider(voice=voice),
            )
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


def _module_available(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def _sensevoice_availability() -> tuple[bool, str]:
    missing = [
        name
        for name in ("numpy", "sherpa_onnx")
        if not _module_available(name)
    ]
    if missing:
        return False, "缺少 STT 依赖：" + ", ".join(missing)
    return True, ""


def _edge_tts_availability() -> tuple[bool, str]:
    if not _module_available("edge_tts"):
        return False, "缺少 Edge TTS 依赖：edge-tts"
    if os.name != "nt":
        return False, "Edge TTS playback is currently wired for Windows."
    return True, ""


def _sapi_availability() -> tuple[bool, str]:
    if os.name != "nt":
        return False, "Windows SAPI TTS is only available on Windows."
    return True, ""


def _create_sensevoice_provider(
    *,
    model_dir: str | Path,
    device: str,
) -> STTProvider:
    from lumina_lite.providers.stt.sensevoice import SenseVoiceSTTProvider

    return SenseVoiceSTTProvider(model_dir=model_dir, device=device)


def _create_edge_tts_provider(
    *,
    voice: str,
    rate: str,
    pitch: str,
    temp_root: str | Path | None,
) -> TTSProvider:
    from lumina_lite.providers.tts.edge import EdgeTTSProvider

    return EdgeTTSProvider(
        voice=voice,
        rate=rate,
        pitch=pitch,
        temp_root=temp_root,
    )


def _create_sapi_provider(*, voice: str) -> TTSProvider:
    from lumina_lite.providers.tts.sapi import SapiTTSProvider

    return SapiTTSProvider(voice=voice)
