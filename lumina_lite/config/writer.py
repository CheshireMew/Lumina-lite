from __future__ import annotations

from pathlib import Path

from lumina_lite.config.models import AppConfig


def save_config(
    config: AppConfig,
    *,
    path: str | Path = "config/lumina-lite.toml",
    language: str | None = None,
    user_name: str | None = None,
    memory_path: str | None = None,
    character_id: str | None = None,
    system_prompt: str | None = None,
    background_image: str | None = None,
    llm: str | None = None,
    llm_model: str | None = None,
    llm_base_url: str | None = None,
    llm_api_key: str | None = None,
    recent_turn_limit: int | None = None,
    overflow_strategy: str | None = None,
    llm_mode: str | None = None,
    llm_platform: str | None = None,
    llm_thinking_enabled: bool | None = None,
    tts: str | None = None,
    tts_voice: str | None = None,
    tts_rate: str | None = None,
    tts_pitch: str | None = None,
    stt: str | None = None,
    audio_device_name: str | None = None,
    vad_aggressiveness: int | None = None,
    speech_start_threshold: float | None = None,
    speech_end_threshold: float | None = None,
    min_speech_frames: int | None = None,
    agent_mode: str | None = None,
    agent_engine: str | None = None,
    agent_workspace_root: str | None = None,
    agent_allow_shell: bool | None = None,
    agent_permission_mode: str | None = None,
    agent_cli_command: str | None = None,
    agent_cli_platform: str | None = None,
    agent_cli_base_url: str | None = None,
    agent_cli_api_key: str | None = None,
    agent_cli_model: str | None = None,
    agent_cli_heavy_model: str | None = None,
    agent_cli_balanced_model: str | None = None,
    agent_cli_light_model: str | None = None,
    agent_cli_subagent_model: str | None = None,
    agent_cli_effort_level: str | None = None,
) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    content = f"""[app]
name = {_toml_string(config.app.name)}
language = {_toml_string(language if language is not None else config.app.language)}
data_dir = {_toml_string(str(config.app.data_dir))}

[desktop]
start_avatar_window = {_toml_bool(config.desktop.start_avatar_window)}
start_control_window = {_toml_bool(config.desktop.start_control_window)}
avatar_always_on_top = {_toml_bool(config.desktop.avatar_always_on_top)}
background_image = {_toml_string(background_image if background_image is not None else config.desktop.background_image)}

[companion]
character_id = {_toml_string(character_id or config.companion.character_id)}
user_id = {_toml_string(config.companion.user_id)}
user_name = {_toml_string(user_name if user_name is not None else config.companion.user_name)}
system_prompt = {_toml_multiline_string(system_prompt if system_prompt is not None else config.companion.system_prompt)}

[agent]
mode = {_toml_string(agent_mode if agent_mode is not None else config.agent.mode)}
engine = {_toml_string(agent_engine if agent_engine is not None else config.agent.engine)}
workspace_root = {_toml_string(agent_workspace_root if agent_workspace_root is not None else str(config.agent.workspace_root))}
allow_shell = {_toml_bool(agent_allow_shell if agent_allow_shell is not None else config.agent.allow_shell)}
command_timeout_seconds = {config.agent.command_timeout_seconds}
permission_mode = {_toml_string(agent_permission_mode if agent_permission_mode is not None else config.agent.permission_mode)}
cli_command = {_toml_string(agent_cli_command if agent_cli_command is not None else config.agent.cli_command)}
cli_platform = {_toml_string(agent_cli_platform if agent_cli_platform is not None else config.agent.cli_platform)}
cli_base_url = {_toml_string(agent_cli_base_url if agent_cli_base_url is not None else config.agent.cli_base_url)}
cli_api_key = {_toml_string(agent_cli_api_key if agent_cli_api_key is not None else config.agent.cli_api_key)}
cli_model = {_toml_string(agent_cli_model if agent_cli_model is not None else config.agent.cli_model)}
cli_heavy_model = {_toml_string(agent_cli_heavy_model if agent_cli_heavy_model is not None else config.agent.cli_heavy_model)}
cli_balanced_model = {_toml_string(agent_cli_balanced_model if agent_cli_balanced_model is not None else config.agent.cli_balanced_model)}
cli_light_model = {_toml_string(agent_cli_light_model if agent_cli_light_model is not None else config.agent.cli_light_model)}
cli_subagent_model = {_toml_string(agent_cli_subagent_model if agent_cli_subagent_model is not None else config.agent.cli_subagent_model)}
cli_effort_level = {_toml_string(agent_cli_effort_level if agent_cli_effort_level is not None else config.agent.cli_effort_level)}

[memory]
store = {_toml_string(config.memory.store)}
path = {_toml_string(memory_path if memory_path is not None else str(config.memory.path))}
recent_turn_limit = {recent_turn_limit if recent_turn_limit is not None else config.memory.recent_turn_limit}
overflow_strategy = {_toml_string(overflow_strategy or config.memory.overflow_strategy)}

[audio]
device_name = {_toml_string(audio_device_name if audio_device_name is not None else config.audio.device_name)}
sample_rate = {config.audio.sample_rate}
frame_duration_ms = {config.audio.frame_duration_ms}
vad_aggressiveness = {vad_aggressiveness if vad_aggressiveness is not None else config.audio.vad_aggressiveness}
speech_start_threshold = {speech_start_threshold if speech_start_threshold is not None else config.audio.speech_start_threshold}
speech_end_threshold = {speech_end_threshold if speech_end_threshold is not None else config.audio.speech_end_threshold}
min_speech_frames = {min_speech_frames if min_speech_frames is not None else config.audio.min_speech_frames}

[providers]
llm = {_toml_string(llm if llm is not None else config.providers.llm)}
llm_mode = {_toml_string(llm_mode or config.providers.llm_mode)}
llm_platform = {_toml_string(llm_platform or config.providers.llm_platform)}
llm_model = {_toml_string(llm_model if llm_model is not None else config.providers.llm_model)}
llm_base_url = {_toml_string(llm_base_url if llm_base_url is not None else config.providers.llm_base_url)}
llm_api_key = {_toml_string(llm_api_key if llm_api_key is not None else config.providers.llm_api_key)}
llm_thinking_enabled = {_toml_bool(llm_thinking_enabled if llm_thinking_enabled is not None else config.providers.llm_thinking_enabled)}
tts = {_toml_string(tts if tts is not None else config.providers.tts)}
tts_voice = {_toml_string(tts_voice if tts_voice is not None else config.providers.tts_voice)}
tts_rate = {_toml_string(tts_rate if tts_rate is not None else config.providers.tts_rate)}
tts_pitch = {_toml_string(tts_pitch if tts_pitch is not None else config.providers.tts_pitch)}
stt = {_toml_string(stt if stt is not None else config.providers.stt)}
stt_device = {_toml_string(config.providers.stt_device)}
stt_model_dir = {_toml_string(config.providers.stt_model_dir)}

[packaging]
portable_mode = {_toml_bool(config.packaging.portable_mode)}
"""
    target.write_text(content, encoding="utf-8", newline="\n")
    return target


def _toml_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _toml_bool(value: bool) -> str:
    return "true" if value else "false"


def _toml_multiline_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    return f'"""{escaped}"""'
