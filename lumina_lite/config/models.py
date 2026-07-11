from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from lumina_lite.config.defaults import DEFAULT_CONFIG


@dataclass(frozen=True)
class AppSection:
    name: str = str(DEFAULT_CONFIG["app"]["name"])
    language: str = str(DEFAULT_CONFIG["app"]["language"])
    data_dir: Path = Path(DEFAULT_CONFIG["app"]["data_dir"])


@dataclass(frozen=True)
class DesktopSection:
    start_avatar_window: bool = bool(DEFAULT_CONFIG["desktop"]["start_avatar_window"])
    start_control_window: bool = bool(DEFAULT_CONFIG["desktop"]["start_control_window"])
    avatar_always_on_top: bool = bool(DEFAULT_CONFIG["desktop"]["avatar_always_on_top"])
    background_image: str = str(DEFAULT_CONFIG["desktop"]["background_image"])


@dataclass(frozen=True)
class CompanionSection:
    character_id: str = str(DEFAULT_CONFIG["companion"]["character_id"])
    user_id: str = str(DEFAULT_CONFIG["companion"]["user_id"])
    user_name: str = str(DEFAULT_CONFIG["companion"]["user_name"])
    system_prompt: str = str(DEFAULT_CONFIG["companion"]["system_prompt"])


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
    mode: str = str(DEFAULT_CONFIG["agent"]["mode"])
    engine: str = str(DEFAULT_CONFIG["agent"]["engine"])
    workspace_root: Path = Path(DEFAULT_CONFIG["agent"]["workspace_root"])
    command_timeout_seconds: float = float(DEFAULT_CONFIG["agent"]["command_timeout_seconds"])
    permission_mode: str = str(DEFAULT_CONFIG["agent"]["permission_mode"])
    cli_executable: str = str(DEFAULT_CONFIG["agent"]["cli_executable"])


@dataclass(frozen=True)
class AiConnectionProfile:
    profile_id: str
    name: str
    template_id: str = "custom"
    api_key: str = ""
    chat_endpoint: str = ""
    chat_model: str = ""
    claude_base_url: str = ""
    claude_model: str = ""
    claude_heavy_model: str = ""
    claude_balanced_model: str = ""
    claude_light_model: str = ""
    claude_subagent_model: str = ""
    claude_effort_level: str = ""
    codex_base_url: str = ""
    codex_model: str = ""


@dataclass(frozen=True)
class AiSection:
    chat_connection_id: str = str(DEFAULT_CONFIG["ai"]["chat_connection_id"])
    agent_connection_id: str = str(DEFAULT_CONFIG["ai"]["agent_connection_id"])
    profiles: tuple[AiConnectionProfile, ...] = ()


@dataclass(frozen=True)
class MemorySection:
    path: Path = Path(DEFAULT_CONFIG["memory"]["path"])
    recent_turn_limit: int = int(DEFAULT_CONFIG["memory"]["recent_turn_limit"])
    overflow_strategy: str = str(DEFAULT_CONFIG["memory"]["overflow_strategy"])


@dataclass(frozen=True)
class AudioSection:
    device_name: str = str(DEFAULT_CONFIG["audio"]["device_name"])
    sample_rate: int = int(DEFAULT_CONFIG["audio"]["sample_rate"])
    frame_duration_ms: int = int(DEFAULT_CONFIG["audio"]["frame_duration_ms"])
    vad_aggressiveness: int = int(DEFAULT_CONFIG["audio"]["vad_aggressiveness"])
    speech_start_threshold: float = float(DEFAULT_CONFIG["audio"]["speech_start_threshold"])
    speech_end_threshold: float = float(DEFAULT_CONFIG["audio"]["speech_end_threshold"])
    min_speech_frames: int = int(DEFAULT_CONFIG["audio"]["min_speech_frames"])


@dataclass(frozen=True)
class ProvidersSection:
    tts: str = str(DEFAULT_CONFIG["providers"]["tts"])
    tts_voice: str = str(DEFAULT_CONFIG["providers"]["tts_voice"])
    tts_rate: str = str(DEFAULT_CONFIG["providers"]["tts_rate"])
    tts_pitch: str = str(DEFAULT_CONFIG["providers"]["tts_pitch"])
    stt: str = str(DEFAULT_CONFIG["providers"]["stt"])
    stt_device: str = str(DEFAULT_CONFIG["providers"]["stt_device"])
    stt_model_dir: str = str(DEFAULT_CONFIG["providers"]["stt_model_dir"])


@dataclass(frozen=True)
class ConfigRecoveryStatus:
    recovered: bool = False
    reason: str = ""
    source_path: str = ""
    invalid_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class AppConfig:
    app: AppSection = field(default_factory=AppSection)
    desktop: DesktopSection = field(default_factory=DesktopSection)
    companion: CompanionSection = field(default_factory=CompanionSection)
    memory: MemorySection = field(default_factory=MemorySection)
    audio: AudioSection = field(default_factory=AudioSection)
    ai: AiSection = field(default_factory=AiSection)
    providers: ProvidersSection = field(default_factory=ProvidersSection)
    agent: AgentSection = field(default_factory=AgentSection)
    config_recovery: ConfigRecoveryStatus = field(default_factory=ConfigRecoveryStatus)
