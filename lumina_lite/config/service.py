from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

from lumina_lite.config.agent_policy import agent_cli_executable_matches_engine
from lumina_lite.config.ai_connections import connection_templates
from lumina_lite.config.loader import load_config
from lumina_lite.config.models import AiConnectionProfile, AiSection, AppConfig
from lumina_lite.config.paths import AppPaths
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
        with self._lock:
            candidate = apply_config_patch(self._config, patch)
            next_config = self._paths.normalize_update(candidate, previous=self._config, patch=patch)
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
        normalized_profiles: list[AiConnectionProfile] = []
        for profile in profiles:
            if isinstance(profile, AiConnectionProfile):
                normalized_profiles.append(profile)
            elif isinstance(profile, dict):
                normalized_profiles.append(AiConnectionProfile(**profile))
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
        if not section.character_id.strip() or not section.system_prompt.strip():
            raise ValueError("character_id and system_prompt must not be empty")
    elif name == "MemorySection":
        if section.recent_turn_limit < 1:
            raise ValueError("recent_turn_limit must be positive")
        if section.overflow_strategy not in {"slide", "reset"}:
            raise ValueError("overflow_strategy must be slide or reset")
    elif name == "AudioSection":
        if section.sample_rate <= 0 or section.frame_duration_ms <= 0 or section.min_speech_frames <= 0:
            raise ValueError("audio frame settings must be positive")
        if not 0 <= section.vad_aggressiveness <= 3:
            raise ValueError("vad_aggressiveness must be between 0 and 3")
        if not 0 <= section.speech_end_threshold <= section.speech_start_threshold <= 1:
            raise ValueError("speech thresholds must be ordered between 0 and 1")
    elif name == "AgentSection":
        if section.command_timeout_seconds <= 0:
            raise ValueError("command_timeout_seconds must be positive")
        if section.mode not in {"chat", "agent"}:
            raise ValueError("agent mode must be chat or agent")
        if section.engine not in {"local_tools", "claude_code", "codex_cli"}:
            raise ValueError("unsupported agent engine")
        if section.permission_mode not in {"plan", "accept_edits"}:
            raise ValueError("unsupported agent permission mode")
        if section.engine == "claude_code" and section.permission_mode != "plan":
            raise ValueError("Claude Code is restricted to read-only plan mode")
        if not agent_cli_executable_matches_engine(section.engine, section.cli_executable):
            raise ValueError("Agent CLI executable does not match the selected engine")
    elif name == "AiSection":
        profile_ids = [profile.profile_id for profile in section.profiles]
        if len(profile_ids) != len(set(profile_ids)):
            raise ValueError("ai connection profile ids must be unique")
        if any(not profile_id or profile_id.startswith("builtin:") for profile_id in profile_ids):
            raise ValueError("user ai connection profile ids are invalid")
        if any(not profile.name.strip() for profile in section.profiles):
            raise ValueError("ai connection profile names must not be empty")
        builtin_ids = {
            template.connection_id
            for template in connection_templates()
            if template.template_id != "custom"
        }
        valid_ids = set(profile_ids) | builtin_ids
        if section.chat_connection_id not in valid_ids:
            raise ValueError("chat connection does not exist")
        if section.agent_connection_id and section.agent_connection_id not in valid_ids:
            raise ValueError("agent connection does not exist")
    elif name == "ProvidersSection":
        if section.stt not in {"none", "sensevoice"}:
            raise ValueError("unsupported STT provider")
        if section.tts not in {"none", "edge", "sapi"}:
            raise ValueError("unsupported TTS provider")
