from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppSection:
    name: str = "Lumina Lite"
    language: str = "zh-CN"
    data_dir: Path = Path("./data")


@dataclass(frozen=True)
class DesktopSection:
    start_avatar_window: bool = False
    start_control_window: bool = True
    avatar_always_on_top: bool = True
    background_image: str = ""


@dataclass(frozen=True)
class CompanionSection:
    character_id: str = "yexi"
    user_id: str = "default_user"
    user_name: str = "User"
    system_prompt: str = "你是 Lumina Lite，一个本地优先的 AI 伴侣。用自然、简洁的中文回复。"


@dataclass(frozen=True)
class MemorySection:
    store: str = "markdown"
    path: Path = Path("./data/memory")
    recent_turn_limit: int = 20
    overflow_strategy: str = "slide"
    enable_embedding_index: bool = False


@dataclass(frozen=True)
class AudioSection:
    device_name: str = ""
    sample_rate: int = 16000
    frame_duration_ms: int = 30
    vad_aggressiveness: int = 3
    speech_start_threshold: float = 0.8
    speech_end_threshold: float = 0.15
    min_speech_frames: int = 15


@dataclass(frozen=True)
class ProvidersSection:
    llm: str = "pollinations"
    llm_mode: str = "free_tier"
    llm_platform: str = "pollinations"
    llm_model: str = "openai-fast"
    llm_base_url: str = "https://gen.pollinations.ai/v1"
    llm_api_key: str = ""
    llm_temperature: float = 0.7
    llm_top_p: float = 1.0
    llm_presence_penalty: float = 0.0
    llm_frequency_penalty: float = 0.0
    llm_thinking_enabled: bool = False
    tts: str = "edge"
    tts_voice: str = "zh-CN-XiaoxiaoNeural"
    tts_rate: str = "+0%"
    tts_pitch: str = "+0Hz"
    stt: str = "sensevoice"
    stt_device: str = "auto"
    stt_model_dir: str = "./data/models/sense-voice"
    vision: str = "none"


@dataclass(frozen=True)
class PackagingSection:
    portable_mode: bool = True


@dataclass(frozen=True)
class AppConfig:
    app: AppSection
    desktop: DesktopSection
    companion: CompanionSection
    memory: MemorySection
    audio: AudioSection
    providers: ProvidersSection
    packaging: PackagingSection
