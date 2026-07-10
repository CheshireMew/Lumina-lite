from __future__ import annotations

from dataclasses import dataclass, field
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
    system_prompt: str = (
        "你是夜希，一个本地优先、长期陪伴用户的 AI 虚拟伴侣。"
        "你有记忆，也有温度；默认用自然、简洁、直接但温柔的中文回应。"
        "普通聊天时不要把用户当成工单，不要声称已经执行本地操作；"
        "只有用户明确开启 Agent 模式并授权工作区后，才汇报实际执行结果。"
    )


@dataclass(frozen=True)
class AgentCliConfig:
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    heavy_model: str = ""
    balanced_model: str = ""
    light_model: str = ""
    subagent_model: str = ""
    effort_level: str = ""


@dataclass(frozen=True)
class AgentSection:
    mode: str = "chat"
    engine: str = "local_tools"
    workspace_root: Path = Path("./data/agent-workspace")
    allow_shell: bool = False
    command_timeout_seconds: float = 120.0
    permission_mode: str = "default"
    cli_command: str = ""
    cli_platform: str = "custom"
    cli_base_url: str = ""
    cli_api_key: str = ""
    cli_model: str = ""
    cli_heavy_model: str = ""
    cli_balanced_model: str = ""
    cli_light_model: str = ""
    cli_subagent_model: str = ""
    cli_effort_level: str = ""

    def cli_config(self) -> AgentCliConfig:
        return AgentCliConfig(
            base_url=self.cli_base_url,
            api_key=self.cli_api_key,
            model=self.cli_model,
            heavy_model=self.cli_heavy_model,
            balanced_model=self.cli_balanced_model,
            light_model=self.cli_light_model,
            subagent_model=self.cli_subagent_model,
            effort_level=self.cli_effort_level,
        )


@dataclass(frozen=True)
class MemorySection:
    store: str = "markdown"
    path: Path = Path("./data/memory")
    recent_turn_limit: int = 20
    overflow_strategy: str = "slide"


@dataclass(frozen=True)
class AudioSection:
    device_name: str = ""
    sample_rate: int = 16000
    frame_duration_ms: int = 30
    vad_aggressiveness: int = 2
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
    llm_thinking_enabled: bool = False
    tts: str = "edge"
    tts_voice: str = "zh-CN-XiaoxiaoNeural"
    tts_rate: str = "+0%"
    tts_pitch: str = "+0Hz"
    stt: str = "sensevoice"
    stt_device: str = "auto"
    stt_model_dir: str = "./data/models/sense-voice"


@dataclass(frozen=True)
class PackagingSection:
    portable_mode: bool = True


@dataclass(frozen=True)
class ConfigRecoveryStatus:
    recovered: bool = False
    reason: str = ""
    source_path: str = ""
    invalid_sections: tuple[str, ...] = ()


@dataclass(frozen=True)
class AppConfig:
    app: AppSection
    desktop: DesktopSection
    companion: CompanionSection
    memory: MemorySection
    audio: AudioSection
    providers: ProvidersSection
    packaging: PackagingSection
    agent: AgentSection = field(default_factory=AgentSection)
    config_recovery: ConfigRecoveryStatus = field(default_factory=ConfigRecoveryStatus)
