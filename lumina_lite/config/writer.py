from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

from lumina_lite.config.models import AppConfig


def save_config(config: AppConfig, *, path: str | Path = "config/lumina-lite.toml") -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    content = config_to_toml(config)
    temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(content, encoding="utf-8", newline="\n")
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()
    return target


def config_to_toml(config: AppConfig) -> str:
    workspace_root = _data_path_spec(config.agent.workspace_root, config.app.data_dir)
    memory_path = _data_path_spec(config.memory.path, config.app.data_dir)
    stt_model_dir = _data_path_spec(config.providers.stt_model_dir, config.app.data_dir)
    return f"""[app]
name = {_toml_string(config.app.name)}
language = {_toml_string(config.app.language)}
data_dir = {_toml_string(str(config.app.data_dir))}
setup_completed = {_toml_bool(config.app.setup_completed)}

[desktop]
start_avatar_window = {_toml_bool(config.desktop.start_avatar_window)}
start_control_window = {_toml_bool(config.desktop.start_control_window)}
avatar_always_on_top = {_toml_bool(config.desktop.avatar_always_on_top)}
background_image = {_toml_string(config.desktop.background_image)}

[companion]
character_id = {_toml_string(config.companion.character_id)}
display_name = {_toml_string(config.companion.display_name)}
user_id = {_toml_string(config.companion.user_id)}
user_name = {_toml_string(config.companion.user_name)}
system_prompt = {_toml_multiline_string(config.companion.system_prompt)}

[agent]
mode = {_toml_string(config.agent.mode)}
cli_id = {_toml_string(config.agent.cli_id)}
auth_mode = {_toml_string(config.agent.auth_mode)}
workspace_root = {_toml_string(workspace_root)}
command_timeout_seconds = {config.agent.command_timeout_seconds}
permission_mode = {_toml_string(config.agent.permission_mode)}

[ai]
chat_profile_id = {_toml_string(config.ai.chat_profile_id)}
execution_profile_id = {_toml_string(config.ai.execution_profile_id)}

{_ai_profiles_toml(config)}

[memory]
path = {_toml_string(memory_path)}
recent_turn_limit = {config.memory.recent_turn_limit}

[audio]
input_device_id = {_toml_string(config.audio.input_device_id)}
frame_duration_ms = {config.audio.frame_duration_ms}
vad_aggressiveness = {config.audio.vad_aggressiveness}
speech_start_threshold = {config.audio.speech_start_threshold}
speech_end_threshold = {config.audio.speech_end_threshold}
min_speech_frames = {config.audio.min_speech_frames}

[providers]
tts = {_toml_string(config.providers.tts)}
tts_voice = {_toml_string(config.providers.tts_voice)}
tts_rate = {_toml_string(config.providers.tts_rate)}
tts_pitch = {_toml_string(config.providers.tts_pitch)}
stt = {_toml_string(config.providers.stt)}
stt_device = {_toml_string(config.providers.stt_device)}
stt_model_dir = {_toml_string(stt_model_dir)}
"""


def _toml_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _data_path_spec(value: str | Path, data_dir: Path) -> str:
    path = Path(value)
    try:
        relative = path.relative_to(data_dir)
    except ValueError:
        return str(path)
    return relative.as_posix() or "."


def _ai_profiles_toml(config: AppConfig) -> str:
    blocks: list[str] = []
    for profile in config.ai.profiles:
        lines = ["[[ai.profiles]]"]
        for field_name in profile.__dataclass_fields__:
            value = getattr(profile, field_name)
            if field_name in {"context_window_tokens", "max_output_tokens"}:
                lines.append(f"{field_name} = {int(value)}")
            else:
                lines.append(f"{field_name} = {_toml_string(str(value))}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _toml_bool(value: bool) -> str:
    return "true" if value else "false"


def _toml_multiline_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    return f'"""{escaped}"""'
