from __future__ import annotations

from pathlib import Path

from lumina_lite.config.models import AppConfig


def save_config(
    config: AppConfig,
    *,
    path: str | Path = "config/lumina-lite.toml",
    user_name: str,
    memory_path: str,
    character_id: str | None = None,
    llm: str,
    llm_model: str,
    llm_base_url: str,
    llm_api_key: str,
    recent_turn_limit: int | None = None,
    overflow_strategy: str | None = None,
    llm_mode: str | None = None,
    llm_platform: str | None = None,
    llm_temperature: float | None = None,
    llm_top_p: float | None = None,
    llm_presence_penalty: float | None = None,
    llm_frequency_penalty: float | None = None,
    llm_thinking_enabled: bool | None = None,
    tts: str | None = None,
) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    content = f"""[app]
name = {_toml_string(config.app.name)}
language = {_toml_string(config.app.language)}
data_dir = {_toml_string(str(config.app.data_dir))}

[desktop]
start_avatar_window = {_toml_bool(config.desktop.start_avatar_window)}
start_control_window = {_toml_bool(config.desktop.start_control_window)}
avatar_always_on_top = {_toml_bool(config.desktop.avatar_always_on_top)}

[companion]
character_id = {_toml_string(character_id or config.companion.character_id)}
user_id = {_toml_string(config.companion.user_id)}
user_name = {_toml_string(user_name)}

[memory]
store = {_toml_string(config.memory.store)}
path = {_toml_string(memory_path)}
recent_turn_limit = {recent_turn_limit if recent_turn_limit is not None else config.memory.recent_turn_limit}
overflow_strategy = {_toml_string(overflow_strategy or config.memory.overflow_strategy)}
enable_embedding_index = {_toml_bool(config.memory.enable_embedding_index)}

[providers]
llm = {_toml_string(llm)}
llm_mode = {_toml_string(llm_mode or config.providers.llm_mode)}
llm_platform = {_toml_string(llm_platform or config.providers.llm_platform)}
llm_model = {_toml_string(llm_model)}
llm_base_url = {_toml_string(llm_base_url)}
llm_api_key = {_toml_string(llm_api_key)}
llm_temperature = {llm_temperature if llm_temperature is not None else config.providers.llm_temperature}
llm_top_p = {llm_top_p if llm_top_p is not None else config.providers.llm_top_p}
llm_presence_penalty = {llm_presence_penalty if llm_presence_penalty is not None else config.providers.llm_presence_penalty}
llm_frequency_penalty = {llm_frequency_penalty if llm_frequency_penalty is not None else config.providers.llm_frequency_penalty}
llm_thinking_enabled = {_toml_bool(llm_thinking_enabled if llm_thinking_enabled is not None else config.providers.llm_thinking_enabled)}
tts = {_toml_string(tts if tts is not None else config.providers.tts)}
stt = {_toml_string(config.providers.stt)}
vision = {_toml_string(config.providers.vision)}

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
