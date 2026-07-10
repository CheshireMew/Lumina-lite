from __future__ import annotations

import os
from copy import deepcopy
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11 fallback.
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]

from lumina_lite.config.defaults import DEFAULT_CONFIG
from lumina_lite.config.models import (
    AppConfig,
    AppSection,
    AudioSection,
    AgentSection,
    CompanionSection,
    ConfigRecoveryStatus,
    DesktopSection,
    MemorySection,
    PackagingSection,
    ProvidersSection,
)


LEGACY_COMPANION_SYSTEM_PROMPT = "你是 Lumina Lite，一个本地优先的 AI 伴侣。用自然、简洁的中文回复。"


def load_config(path: str | Path | None = None) -> AppConfig:
    data = deepcopy(DEFAULT_CONFIG)
    config_path = Path(path) if path else Path("config/lumina-lite.toml")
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
            invalid_sections: list[str] = []
            _deep_update(data, user_data, invalid_sections=invalid_sections)
            if invalid_sections:
                recovery = ConfigRecoveryStatus(
                    recovered=True,
                    reason="invalid_section",
                    source_path=str(config_path),
                    invalid_sections=tuple(invalid_sections),
                )

    _migrate_legacy_defaults(data)
    return _build_config(data, recovery=recovery)


def _read_user_config(config_path: Path) -> tuple[dict[str, Any], str]:
    try:
        with config_path.open("rb") as handle:
            loaded = tomllib.load(handle)
    except tomllib.TOMLDecodeError:
        return {}, "damaged_toml"
    except OSError:
        return {}, "read_error"
    return (loaded, "") if isinstance(loaded, dict) else ({}, "invalid_root")


def _deep_update(target: dict[str, Any], source: dict[str, Any], *, invalid_sections: list[str]) -> None:
    for key, value in source.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_update(target[key], value, invalid_sections=invalid_sections)
        elif isinstance(target.get(key), dict):
            invalid_sections.append(str(key))
            continue
        else:
            target[key] = value


def _migrate_legacy_defaults(data: dict[str, Any]) -> None:
    companion = data.get("companion")
    if not isinstance(companion, dict):
        return
    if companion.get("system_prompt") == LEGACY_COMPANION_SYSTEM_PROMPT:
        companion["system_prompt"] = DEFAULT_CONFIG["companion"]["system_prompt"]


def _build_config(data: dict[str, Any], *, recovery: ConfigRecoveryStatus | None = None) -> AppConfig:
    app = data["app"]
    agent = data.get("agent", {})
    memory = data["memory"]
    audio = data["audio"]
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
            workspace_root=Path(agent.get("workspace_root", "./data/agent-workspace")),
            allow_shell=bool(agent.get("allow_shell", False)),
            command_timeout_seconds=float(agent.get("command_timeout_seconds", 120.0)),
            permission_mode=str(agent.get("permission_mode", "default")),
            cli_command=str(agent.get("cli_command", "")),
            cli_platform=str(agent.get("cli_platform", "custom")),
            cli_base_url=str(agent.get("cli_base_url", "")),
            cli_api_key=str(agent.get("cli_api_key", "")),
            cli_model=str(agent.get("cli_model", "")),
            cli_heavy_model=str(agent.get("cli_heavy_model", "")),
            cli_balanced_model=str(agent.get("cli_balanced_model", "")),
            cli_light_model=str(agent.get("cli_light_model", "")),
            cli_subagent_model=str(agent.get("cli_subagent_model", "")),
            cli_effort_level=str(agent.get("cli_effort_level", "")),
        ),
        memory=MemorySection(
            store=str(memory.get("store", "markdown")),
            path=Path(memory.get("path", "./data/memory")),
            recent_turn_limit=int(memory.get("recent_turn_limit", 20)),
            overflow_strategy=str(memory.get("overflow_strategy", "slide")),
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
        providers=_build_providers(data["providers"]),
        packaging=PackagingSection(**data["packaging"]),
        config_recovery=recovery or ConfigRecoveryStatus(),
    )


def _build_providers(data: dict[str, Any]) -> ProvidersSection:
    provider_data = dict(data)
    env_api_key = os.environ.get("LUMINA_LITE_LLM_API_KEY")
    if env_api_key:
        provider_data["llm_api_key"] = env_api_key
    return ProvidersSection(
        llm=str(provider_data.get("llm", "pollinations")),
        llm_mode=str(provider_data.get("llm_mode", "free_tier")),
        llm_platform=str(provider_data.get("llm_platform", "pollinations")),
        llm_model=str(provider_data.get("llm_model", "openai-fast")),
        llm_base_url=str(provider_data.get("llm_base_url", "https://gen.pollinations.ai/v1")),
        llm_api_key=str(provider_data.get("llm_api_key", "")),
        llm_thinking_enabled=bool(provider_data.get("llm_thinking_enabled", False)),
        tts=str(provider_data.get("tts", "edge")),
        tts_voice=str(provider_data.get("tts_voice", "zh-CN-XiaoxiaoNeural")),
        tts_rate=str(provider_data.get("tts_rate", "+0%")),
        tts_pitch=str(provider_data.get("tts_pitch", "+0Hz")),
        stt=str(provider_data.get("stt", "sensevoice")),
        stt_device=str(provider_data.get("stt_device", "auto")),
        stt_model_dir=str(provider_data.get("stt_model_dir", "./data/models/sense-voice")),
    )
