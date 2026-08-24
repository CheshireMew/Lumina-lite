from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from lumina_lite.atomic_io import atomic_write_bytes
from lumina_lite.config.file_io import CONFIG_MAX_BYTES, ConfigFileTooLargeError
from lumina_lite.config.models import AppConfig
from lumina_lite.config.paths import application_root
from lumina_lite.config.value_boundaries import validate_config_value_boundaries
from lumina_lite.toml_values import basic_string


def save_config(
    config: AppConfig,
    *,
    path: str | Path = "config/lumina-lite.toml",
    application_root_path: str | Path | None = None,
) -> Path:
    target = Path(path)
    content = config_to_toml(
        config,
        application_root_path=application_root_path,
    )
    payload = content.encode("utf-8")
    if len(payload) > CONFIG_MAX_BYTES:
        raise ConfigFileTooLargeError(target)
    atomic_write_bytes(target, payload)
    return target


def archive_config(path: str | Path) -> Path:
    source = Path(path)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    archive = (
        source.parent
        / "archive"
        / f"{source.name}.{timestamp}.{uuid4().hex[:8]}.recovered"
    )
    archive.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, archive)
    return archive


def restore_archived_config(archive: str | Path, path: str | Path) -> None:
    os.replace(Path(archive), Path(path))


def config_to_toml(
    config: AppConfig,
    *,
    application_root_path: str | Path | None = None,
) -> str:
    validate_config_value_boundaries(config)
    root = (
        Path(application_root_path).expanduser().resolve()
        if application_root_path is not None
        else application_root()
    )
    data_dir = _application_path_spec(config.app.data_dir, root)
    workspace_root = _data_path_spec(config.agent.workspace_root, config.app.data_dir)
    memory_path = _data_path_spec(config.memory.path, config.app.data_dir)
    stt_model_dir = _data_path_spec(config.providers.stt_model_dir, config.app.data_dir)
    return f"""[app]
name = {_toml_string(config.app.name)}
language = {_toml_string(config.app.language)}
data_dir = {_toml_string(data_dir)}
setup_completed = {_toml_bool(config.app.setup_completed)}

[desktop]
start_avatar_window = {_toml_bool(config.desktop.start_avatar_window)}
start_control_window = {_toml_bool(config.desktop.start_control_window)}
avatar_always_on_top = {_toml_bool(config.desktop.avatar_always_on_top)}
global_hotkeys_enabled = {_toml_bool(config.desktop.global_hotkeys_enabled)}
background_image = {_toml_string(config.desktop.background_image)}

[companion]
avatar_id = {_toml_string(config.companion.avatar_id)}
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
chat_verified_fingerprint = {_toml_string(config.ai.chat_verified_fingerprint)}
chat_verification_revision = {config.ai.chat_verification_revision}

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
    return basic_string(value)


def _data_path_spec(value: str | Path, data_dir: Path) -> str:
    path = Path(value)
    try:
        relative = path.relative_to(data_dir)
    except ValueError:
        return str(path)
    return relative.as_posix() or "."


def _application_path_spec(value: str | Path, root: Path) -> str:
    path = Path(value)
    if not path.is_absolute():
        relative = path.as_posix()
    else:
        try:
            relative = path.relative_to(root).as_posix()
        except ValueError:
            return str(path)
    if relative in {"", "."}:
        return "."
    return relative if relative.startswith(("./", "../")) else f"./{relative}"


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
