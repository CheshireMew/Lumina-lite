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


@dataclass(frozen=True)
class CompanionSection:
    character_id: str = "yexi"
    user_id: str = "default_user"
    user_name: str = "User"


@dataclass(frozen=True)
class MemorySection:
    store: str = "markdown"
    path: Path = Path("./data/memory")
    recent_turn_limit: int = 20
    overflow_strategy: str = "slide"
    enable_embedding_index: bool = False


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
    tts: str = "none"
    stt: str = "none"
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
    providers: ProvidersSection
    packaging: PackagingSection
