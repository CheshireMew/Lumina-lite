from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

from lumina_lite.avatar.registry import resolve_avatar_manifest_path
from lumina_lite.config.ai_connections import provider_definitions
from lumina_lite.config.cli_catalog import get_cli_definition
from lumina_lite.config.loader import load_config
from lumina_lite.config.models import AiSection, AppConfig, ModelProviderProfile
from lumina_lite.config.paths import AppPaths
from lumina_lite.config.voice_settings import valid_tts_pitch, valid_tts_rate
from lumina_lite.config.writer import save_config


class ConfigService:
    def __init__(
        self,
        *,
        config: AppConfig,
        path: str | Path | None,
        paths: AppPaths | None = None,
    ) -> None:
        self._paths = paths or (
            AppPaths.discover(path) if path is not None else AppPaths.in_memory()
        )
        self._config = self._paths.normalize_config(config)
        self._path = self._paths.config_path if path is not None else None
        self._lock = threading.RLock()

    @classmethod
    def load(cls, path: str | Path = "config/lumina-lite.toml") -> ConfigService:
        paths = AppPaths.discover(path)
        return cls(config=load_config(paths=paths), path=paths.config_path, paths=paths)

    @classmethod
    def in_memory(cls, config: AppConfig) -> ConfigService:
        return cls(config=config, path=None, paths=AppPaths.in_memory())

    @property
    def config(self) -> AppConfig:
        with self._lock:
            return self._config

    @property
    def path(self) -> Path | None:
        return self._path

    def update(self, patch: dict[str, object], *, persist: bool = True) -> AppConfig:
        candidate = self.prepare_update(patch)
        return self.commit(candidate, persist=persist)

    def prepare_update(self, patch: dict[str, object]) -> AppConfig:
        with self._lock:
            candidate = apply_config_patch(self._config, patch)
            return self._paths.normalize_update(candidate, previous=self._config, patch=patch)

    def commit(self, next_config: AppConfig, *, persist: bool = True) -> AppConfig:
        with self._lock:
            if persist:
                if self._path is None:
                    raise RuntimeError("in-memory config cannot be persisted")
                save_config(next_config, path=self._path)
            self._config = next_config
            return next_config

    def clear_recovery_status(self) -> AppConfig:
        with self._lock:
            self._config = replace(
                self._config,
                config_recovery=replace(
                    self._config.config_recovery,
                    recovered=False,
                    reason="",
                    invalid_fields=(),
                ),
            )
            return self._config


def apply_config_patch(config: AppConfig, patch: dict[str, object]) -> AppConfig:
    known_sections = {"app", "desktop", "companion", "agent", "ai", "memory", "audio", "providers"}
    unknown_sections = sorted(str(key) for key in patch if key not in known_sections)
    if unknown_sections:
        raise ValueError(f"unknown config sections: {', '.join(unknown_sections)}")
    app = _replace_known(config.app, patch.get("app"))
    desktop = _replace_known(config.desktop, patch.get("desktop"))
    companion = _replace_known(config.companion, patch.get("companion"))
    agent = _replace_known(config.agent, patch.get("agent"))
    ai = _replace_known(config.ai, patch.get("ai"))
    memory = _replace_known(config.memory, patch.get("memory"))
    audio = _replace_known(config.audio, patch.get("audio"))
    providers = _replace_known(config.providers, patch.get("providers"))
    return replace(
        config,
        app=app,
        desktop=desktop,
        companion=companion,
        agent=agent,
        ai=ai,
        memory=memory,
        audio=audio,
        providers=providers,
    )


def _replace_known(section: Any, raw_patch: object) -> Any:
    if raw_patch is None:
        return section
    if not isinstance(raw_patch, dict):
        raise ValueError("config section patch must be a mapping")
    known = section.__dataclass_fields__
    unknown = sorted(str(key) for key in raw_patch if key not in known)
    if unknown:
        raise ValueError(f"unknown config fields: {', '.join(unknown)}")
    values = dict(raw_patch)
    if isinstance(section, AiSection) and "profiles" in values:
        profiles = values["profiles"]
        if not isinstance(profiles, (list, tuple)):
            raise ValueError("ai profiles must be a list")
        normalized_profiles: list[ModelProviderProfile] = []
        for profile in profiles:
            if isinstance(profile, ModelProviderProfile):
                normalized_profiles.append(profile)
            elif isinstance(profile, dict):
                normalized_profiles.append(ModelProviderProfile(**profile))
            else:
                raise ValueError("invalid ai connection profile")
        values["profiles"] = tuple(normalized_profiles)
    if "workspace_root" in values:
        values["workspace_root"] = Path(str(values["workspace_root"]))
    if "path" in values:
        values["path"] = Path(str(values["path"]))
    updated = replace(section, **values)
    _validate_section(updated)
    return updated


def _validate_section(section: Any) -> None:
    name = type(section).__name__
    if name == "AppSection":
        if section.language not in {"zh-CN", "en-US"}:
            raise ValueError("unsupported app language")
    elif name == "CompanionSection":
        if not section.character_id.strip():
            raise ValueError("character_id must not be empty")
        try:
            resolve_avatar_manifest_path(section.character_id)
        except FileNotFoundError as exc:
            raise ValueError(f"unknown character_id: {section.character_id}") from exc
    elif name == "MemorySection":
        if section.recent_turn_limit < 1:
            raise ValueError("recent_turn_limit must be positive")
    elif name == "AudioSection":
        if section.frame_duration_ms not in {10, 20, 30}:
            raise ValueError("frame_duration_ms must be 10, 20, or 30")
        if section.min_speech_frames < 5:
            raise ValueError("min_speech_frames must be at least 5")
        if not 0 <= section.vad_aggressiveness <= 3:
            raise ValueError("vad_aggressiveness must be between 0 and 3")
        minimum_end_threshold = (1 / 15) + 0.001
        if not minimum_end_threshold <= section.speech_end_threshold <= section.speech_start_threshold <= 1:
            raise ValueError(
                "speech thresholds must satisfy 0.068 <= end <= start <= 1"
            )
        if section.speech_start_threshold < 0.1:
            raise ValueError("speech_start_threshold must be at least 0.1")
    elif name == "AgentSection":
        if section.command_timeout_seconds <= 0:
            raise ValueError("command_timeout_seconds must be positive")
        if section.mode not in {"chat", "agent"}:
            raise ValueError("agent mode must be chat or agent")
        if section.cli_id not in {"lumina_agent", "claude_code", "codex_cli", "grok_build"}:
            raise ValueError("unsupported agent cli")
        if section.auth_mode not in {"account", "api"}:
            raise ValueError("unsupported agent auth mode")
        definition = get_cli_definition(section.cli_id)
        if definition is None or section.auth_mode not in definition.auth_modes:
            raise ValueError("selected CLI does not support this model source")
        supported_permission_modes = {item.mode for item in definition.permission_modes}
        if section.permission_mode not in supported_permission_modes:
            raise ValueError("unsupported agent permission mode")
    elif name == "AiSection":
        profile_ids = [profile.profile_id for profile in section.profiles]
        if len(profile_ids) != len(set(profile_ids)):
            raise ValueError("ai connection profile ids must be unique")
        if any(not profile_id or profile_id.startswith("builtin:") for profile_id in profile_ids):
            raise ValueError("user ai connection profile ids are invalid")
        if any(not profile.name.strip() for profile in section.profiles):
            raise ValueError("ai connection profile names must not be empty")
        if any(
            profile.context_window_tokens < 2_048
            or not 256 <= profile.max_output_tokens <= profile.context_window_tokens // 2
            for profile in section.profiles
        ):
            raise ValueError("ai connection token budgets are invalid")
        builtin_ids = {
            definition.profile_id
            for definition in provider_definitions()
            if definition.provider_id != "custom"
        }
        valid_ids = set(profile_ids) | builtin_ids
        if section.chat_profile_id not in valid_ids:
            raise ValueError("chat provider profile does not exist")
        if section.execution_profile_id and section.execution_profile_id not in valid_ids:
            raise ValueError("execution provider profile does not exist")
    elif name == "ProvidersSection":
        if section.stt not in {"none", "sensevoice"}:
            raise ValueError("unsupported STT provider")
        if section.tts not in {"none", "edge", "sapi"}:
            raise ValueError("unsupported TTS provider")
        if section.stt_device not in {"auto", "cpu", "cuda"}:
            raise ValueError("stt_device must be auto, cpu, or cuda")
        if not valid_tts_rate(section.tts_rate):
            raise ValueError("tts_rate must be a signed percentage between -100% and +100%")
        if not valid_tts_pitch(section.tts_pitch):
            raise ValueError("tts_pitch must be signed Hz between -100Hz and +100Hz")
