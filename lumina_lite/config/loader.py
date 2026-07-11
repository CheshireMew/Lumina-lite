from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11 fallback.
    try:
        import tomli as tomllib
    except ModuleNotFoundError:
        tomllib = None

from lumina_lite.config.agent_policy import agent_cli_executable_matches_engine
from lumina_lite.config.ai_connections import connection_templates
from lumina_lite.config.defaults import DEFAULT_CONFIG
from lumina_lite.config.models import (
    AgentSection,
    AiConnectionProfile,
    AiSection,
    AppConfig,
    AppSection,
    AudioSection,
    CompanionSection,
    ConfigRecoveryStatus,
    DesktopSection,
    MemorySection,
    ProvidersSection,
)
from lumina_lite.config.paths import AppPaths


def load_config(
    path: str | Path | None = None,
    *,
    paths: AppPaths | None = None,
) -> AppConfig:
    app_paths = paths or AppPaths.discover(path or "config/lumina-lite.toml")
    data = deepcopy(DEFAULT_CONFIG)
    config_path = app_paths.config_path
    if config_path is None:
        raise ValueError("A config path is required when loading configuration.")
    recovery = ConfigRecoveryStatus(source_path=str(config_path))

    if config_path.exists():
        if tomllib is None:
            raise RuntimeError("TOML config loading requires Python 3.11 or newer.")
        user_data, read_error = _read_user_config(config_path)
        if read_error:
            recovery = ConfigRecoveryStatus(
                recovered=True,
                reason=read_error,
                source_path=str(config_path),
            )
        if user_data:
            invalid_fields: list[str] = []
            _merge_valid_config(data, user_data, invalid_fields=invalid_fields)
            _validate_cross_fields(data, invalid_fields)
            if invalid_fields:
                recovery = ConfigRecoveryStatus(
                    recovered=True,
                    reason="invalid_fields",
                    source_path=str(config_path),
                    invalid_fields=tuple(invalid_fields),
                )

    return app_paths.normalize_config(_build_config(data, recovery=recovery))


def _read_user_config(config_path: Path) -> tuple[dict[str, Any], str]:
    try:
        with config_path.open("rb") as handle:
            loaded = tomllib.load(handle)
    except tomllib.TOMLDecodeError:
        return {}, "damaged_toml"
    except OSError:
        return {}, "read_error"
    return (loaded, "") if isinstance(loaded, dict) else ({}, "invalid_root")


def _merge_valid_config(
    target: dict[str, Any],
    source: dict[str, Any],
    *,
    invalid_fields: list[str],
    prefix: str = "",
) -> None:
    for key, value in source.items():
        field = f"{prefix}.{key}" if prefix else str(key)
        if key not in target:
            invalid_fields.append(field)
            continue
        default = target[key]
        if field == "ai.profiles":
            profiles = _valid_ai_profiles(value, invalid_fields=invalid_fields)
            target[key] = profiles
            continue
        if isinstance(default, dict):
            if not isinstance(value, dict):
                invalid_fields.append(field)
                continue
            _merge_valid_config(default, value, invalid_fields=invalid_fields, prefix=field)
            continue
        if not _valid_config_value(field, default, value):
            invalid_fields.append(field)
            continue
        target[key] = value


def _valid_config_value(field: str, default: object, value: object) -> bool:
    if isinstance(default, list):
        valid_type = isinstance(value, list) and all(isinstance(item, str) and item for item in value)
        return valid_type
    if isinstance(default, bool):
        valid_type = isinstance(value, bool)
    elif isinstance(default, int):
        valid_type = isinstance(value, int) and not isinstance(value, bool)
    elif isinstance(default, float):
        valid_type = isinstance(value, (int, float)) and not isinstance(value, bool)
    elif isinstance(default, str):
        valid_type = isinstance(value, str)
    else:
        valid_type = isinstance(value, type(default))
    if not valid_type:
        return False
    choices = {
        "app.language": {"zh-CN", "en-US"},
        "agent.mode": {"chat", "agent"},
        "agent.engine": {"local_tools", "claude_code", "codex_cli"},
        "agent.permission_mode": {"plan", "accept_edits"},
        "memory.overflow_strategy": {"slide", "reset"},
        "providers.stt": {"none", "sensevoice"},
        "providers.stt_device": {"auto", "cpu", "cuda"},
        "providers.tts": {"none", "edge", "sapi"},
    }
    if field in choices and value not in choices[field]:
        return False
    if field in {
        "agent.command_timeout_seconds",
        "memory.recent_turn_limit",
        "audio.sample_rate",
        "audio.frame_duration_ms",
        "audio.min_speech_frames",
    } and float(str(value)) <= 0:
        return False
    if field == "audio.vad_aggressiveness" and not 0 <= int(str(value)) <= 3:
        return False
    if field in {"audio.speech_start_threshold", "audio.speech_end_threshold"} and not 0 <= float(str(value)) <= 1:
        return False
    return True


def _valid_ai_profiles(value: object, *, invalid_fields: list[str]) -> list[dict[str, str]]:
    if not isinstance(value, list):
        invalid_fields.append("ai.profiles")
        return []
    fields = AiConnectionProfile.__dataclass_fields__
    profiles: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(value):
        prefix = f"ai.profiles.{index}"
        if not isinstance(raw, dict):
            invalid_fields.append(prefix)
            continue
        unknown = sorted(str(key) for key in raw if key not in fields)
        if unknown:
            invalid_fields.extend(f"{prefix}.{key}" for key in unknown)
            continue
        normalized = {name: str(raw.get(name, "")) for name in fields}
        normalized["template_id"] = normalized["template_id"] or "custom"
        profile_id = normalized["profile_id"].strip()
        name = normalized["name"].strip()
        if not profile_id or profile_id.startswith("builtin:") or profile_id in seen_ids or not name:
            invalid_fields.append(prefix)
            continue
        normalized["profile_id"] = profile_id
        normalized["name"] = name
        seen_ids.add(profile_id)
        profiles.append(normalized)
    return profiles


def _validate_cross_fields(data: dict[str, Any], invalid_fields: list[str]) -> None:
    audio = data["audio"]
    if audio["speech_end_threshold"] > audio["speech_start_threshold"]:
        for field in ("speech_start_threshold", "speech_end_threshold"):
            path = f"audio.{field}"
            if path not in invalid_fields:
                invalid_fields.append(path)
            audio[field] = DEFAULT_CONFIG["audio"][field]

    agent = data["agent"]
    if agent["engine"] == "claude_code" and agent["permission_mode"] != "plan":
        invalid_fields.append("agent.permission_mode")
        agent["permission_mode"] = "plan"
    if not agent_cli_executable_matches_engine(
        str(agent["engine"]),
        str(agent["cli_executable"]),
    ):
        invalid_fields.append("agent.cli_executable")
        agent["cli_executable"] = ""

    ai = data["ai"]
    user_ids = {str(profile.get("profile_id") or "") for profile in ai["profiles"]}
    builtin_ids = {template.connection_id for template in connection_templates() if template.template_id != "custom"}
    valid_ids = user_ids | builtin_ids
    if ai["chat_connection_id"] not in valid_ids:
        invalid_fields.append("ai.chat_connection_id")
        ai["chat_connection_id"] = DEFAULT_CONFIG["ai"]["chat_connection_id"]
    if ai["agent_connection_id"] and ai["agent_connection_id"] not in valid_ids:
        invalid_fields.append("ai.agent_connection_id")
        ai["agent_connection_id"] = ""


def _build_config(data: dict[str, Any], *, recovery: ConfigRecoveryStatus | None = None) -> AppConfig:
    app = data["app"]
    agent = data.get("agent", {})
    memory = data["memory"]
    audio = data["audio"]
    ai = data["ai"]
    return AppConfig(
        app=AppSection(
            name=str(app.get("name", "Lumina Lite")),
            language=str(app.get("language", "zh-CN")),
            data_dir=Path(app.get("data_dir", "./data")),
        ),
        desktop=DesktopSection(**data["desktop"]),
        companion=CompanionSection(**data["companion"]),
        agent=AgentSection(
            mode=str(agent.get("mode", "chat")),
            engine=str(agent.get("engine", "local_tools")),
            workspace_root=Path(agent.get("workspace_root", "agent-workspace")),
            command_timeout_seconds=float(agent.get("command_timeout_seconds", 120.0)),
            permission_mode=str(agent.get("permission_mode", "plan")),
            cli_executable=str(agent.get("cli_executable", "")),
        ),
        memory=MemorySection(
            path=Path(memory.get("path", "memory")),
            recent_turn_limit=max(1, int(memory.get("recent_turn_limit", 20))),
            overflow_strategy=_choice(memory.get("overflow_strategy"), {"slide", "reset"}, "slide"),
        ),
        audio=AudioSection(
            device_name=str(audio.get("device_name", "")),
            sample_rate=int(audio.get("sample_rate", 16000)),
            frame_duration_ms=int(audio.get("frame_duration_ms", 30)),
            vad_aggressiveness=int(audio.get("vad_aggressiveness", 2)),
            speech_start_threshold=float(audio.get("speech_start_threshold", 0.8)),
            speech_end_threshold=float(audio.get("speech_end_threshold", 0.15)),
            min_speech_frames=int(audio.get("min_speech_frames", 15)),
        ),
        ai=AiSection(
            chat_connection_id=str(ai.get("chat_connection_id", "builtin:pollinations")),
            agent_connection_id=str(ai.get("agent_connection_id", "")),
            profiles=tuple(AiConnectionProfile(**profile) for profile in ai.get("profiles", [])),
        ),
        providers=_build_providers(data["providers"]),
        config_recovery=recovery or ConfigRecoveryStatus(),
    )


def _build_providers(data: dict[str, Any]) -> ProvidersSection:
    return ProvidersSection(
        tts=str(data.get("tts", "edge")),
        tts_voice=str(data.get("tts_voice", "zh-CN-XiaoxiaoNeural")),
        tts_rate=str(data.get("tts_rate", "+0%")),
        tts_pitch=str(data.get("tts_pitch", "+0Hz")),
        stt=str(data.get("stt", "sensevoice")),
        stt_device=str(data.get("stt_device", "auto")),
        stt_model_dir=str(data.get("stt_model_dir", "models/sense-voice")),
    )


def _choice(value: object, allowed: set[str], default: str) -> str:
    normalized = str(value or "").strip().lower()
    return normalized if normalized in allowed else default
