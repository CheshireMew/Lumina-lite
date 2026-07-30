from __future__ import annotations

import math
import threading
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from lumina_lite.avatar.registry import resolve_registered_avatar
from lumina_lite.config.ai_connections import (
    EXECUTION_APIS,
    provider_definitions,
    valid_http_url,
)
from lumina_lite.config.cli_catalog import get_cli_definition
from lumina_lite.config.loader import load_config
from lumina_lite.config.models import (
    AgentSection,
    AiSection,
    AppConfig,
    AppSection,
    AudioSection,
    CompanionSection,
    ConfigRecoveryStatus,
    DesktopSection,
    MemorySection,
    ModelProviderProfile,
    ProvidersSection,
)
from lumina_lite.config.paths import AppPaths, workspace_boundary_conflict
from lumina_lite.config.value_boundaries import (
    MAX_AI_PROFILE_FIELDS,
    MAX_AI_PROFILES,
    MAX_NUMERIC_LITERAL_CHARACTERS,
    ConfigValueBoundaryError,
    numeric_boundary_for,
    require_collection_within_boundary,
    validate_section_value_boundaries,
)
from lumina_lite.config.voice_settings import valid_tts_pitch, valid_tts_rate
from lumina_lite.config.writer import (
    archive_config,
    restore_archived_config,
    save_config,
)
from lumina_lite.providers.stt.limits import SUPPORTED_VAD_FRAME_DURATIONS_MS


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
        _validate_config(config)
        self._config = self._paths.normalize_config(config)
        _validate_config(self._config)
        self._path = self._paths.config_path if path is not None else None
        if self._path is not None:
            _validate_workspace_boundary(self._config, config_path=self._path)
        archive_path = self._config.config_recovery.archive_path.strip()
        self._recovery_archive_path = Path(archive_path) if archive_path else None
        self._lock = threading.RLock()

    @classmethod
    def load(cls, path: str | Path | None = None) -> ConfigService:
        paths = AppPaths.discover(path)
        return cls(config=load_config(paths=paths), path=paths.config_path, paths=paths)

    @classmethod
    def in_memory(cls, config: AppConfig) -> ConfigService:
        """Create the test-only service that has no durable filesystem boundary."""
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
            normalized = self._paths.normalize_update(
                candidate,
                previous=self._config,
                patch=patch,
            )
            _validate_config(normalized)
            if self._path is not None:
                _validate_workspace_boundary(normalized, config_path=self._path)
            return normalized

    def commit(self, next_config: AppConfig, *, persist: bool = True) -> AppConfig:
        with self._lock:
            _validate_config(next_config)
            next_config = self._paths.normalize_config(next_config)
            _validate_config(next_config)
            if (
                next_config.companion.avatar_id
                != self._config.companion.avatar_id
            ):
                resolve_registered_avatar(
                    next_config.companion.avatar_id
                )
            if self._path is not None:
                _validate_workspace_boundary(next_config, config_path=self._path)
            if persist:
                if self._path is None:
                    raise RuntimeError("in-memory config cannot be persisted")
                next_config, new_archive = self._prepare_recovery_archive(next_config)
                try:
                    save_config(
                        next_config,
                        path=self._path,
                        application_root_path=self._paths.application_root,
                    )
                except Exception as write_error:
                    if new_archive is not None:
                        try:
                            restore_archived_config(new_archive, self._path)
                        except Exception as restore_error:
                            raise RuntimeError(
                                "Configuration write failed and the original config "
                                "could not be restored. The original remains at "
                                f"{new_archive}. Write error: {write_error}. "
                                f"Restore error: {restore_error}."
                            ) from restore_error
                        self._recovery_archive_path = None
                    raise
            self._config = next_config
            return next_config

    def restore(self, previous_config: AppConfig, *, persist: bool = True) -> AppConfig:
        """Restore the runtime source of truth even if disk rollback fails."""
        with self._lock:
            persistence_error: Exception | None = None
            if persist:
                if self._path is None:
                    persistence_error = RuntimeError(
                        "in-memory config cannot be persisted"
                    )
                else:
                    try:
                        save_config(
                            previous_config,
                            path=self._path,
                            application_root_path=self._paths.application_root,
                        )
                    except Exception as exc:
                        persistence_error = exc
            self._config = previous_config
            if persistence_error is not None:
                raise persistence_error
            return previous_config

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

    def _prepare_recovery_archive(
        self,
        next_config: AppConfig,
    ) -> tuple[AppConfig, Path | None]:
        recovery = self._config.config_recovery
        if not recovery.recovered or self._path is None:
            return next_config, None
        new_archive: Path | None = None
        if self._recovery_archive_path is None:
            if not self._path.is_file():
                return next_config, None
            self._recovery_archive_path = archive_config(self._path)
            new_archive = self._recovery_archive_path
        return (
            replace(
                next_config,
                config_recovery=replace(
                    next_config.config_recovery,
                    archive_path=str(self._recovery_archive_path),
                ),
            ),
            new_archive,
        )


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
        require_collection_within_boundary(
            "ai.profiles",
            profiles,
            maximum=MAX_AI_PROFILES,
        )
        normalized_profiles: list[ModelProviderProfile] = []
        for index, profile in enumerate(profiles):
            if isinstance(profile, ModelProviderProfile):
                normalized_profiles.append(profile)
            elif isinstance(profile, dict):
                require_collection_within_boundary(
                    f"ai.profiles.{index}",
                    profile,
                    maximum=MAX_AI_PROFILE_FIELDS,
                )
                normalized_profiles.append(
                    _profile_from_mapping(
                        profile,
                        field=f"ai.profiles.{index}",
                    )
                )
            else:
                raise ValueError("invalid ai connection profile")
        values["profiles"] = tuple(normalized_profiles)
    for field_name in ("data_dir", "workspace_root", "path"):
        if field_name in values:
            values[field_name] = _coerce_path(values[field_name], field_name)
    updated = replace(section, **values)
    _validate_section(updated)
    return updated


def _validate_section(section: Any) -> None:
    validate_section_value_boundaries(section)
    if isinstance(section, AppSection):
        _require_text(section.name, "app name")
        if not section.name.strip():
            raise ValueError("app name must not be empty")
        _require_text(section.language, "app language")
        if section.language not in {"zh-CN", "en-US"}:
            raise ValueError("unsupported app language")
        _require_path(section.data_dir, "app data_dir")
        _require_bool(section.setup_completed, "app setup_completed")
    elif isinstance(section, DesktopSection):
        _require_bool(section.start_avatar_window, "desktop start_avatar_window")
        _require_bool(section.start_control_window, "desktop start_control_window")
        _require_bool(section.avatar_always_on_top, "desktop avatar_always_on_top")
        _require_text(section.background_image, "desktop background_image")
    elif isinstance(section, CompanionSection):
        for field_name in (
            "avatar_id",
            "display_name",
            "user_id",
            "user_name",
            "system_prompt",
        ):
            _require_text(getattr(section, field_name), f"companion {field_name}")
        if not section.avatar_id.strip():
            raise ValueError("avatar_id must not be empty")
        if not section.user_id.strip():
            raise ValueError("user_id must not be empty")
        if not section.user_name.strip():
            raise ValueError("user_name must not be empty")
    elif isinstance(section, MemorySection):
        _require_path(section.path, "memory path")
        if not _integer(section.recent_turn_limit) or section.recent_turn_limit < 1:
            raise ValueError("recent_turn_limit must be positive")
    elif isinstance(section, AudioSection):
        _require_text(section.input_device_id, "audio input_device_id")
        if not all(
            _integer(value)
            for value in (
                section.frame_duration_ms,
                section.vad_aggressiveness,
                section.min_speech_frames,
            )
        ):
            raise ValueError("audio frame settings must be integers")
        if not all(
            _finite_number(value)
            for value in (
                section.speech_start_threshold,
                section.speech_end_threshold,
            )
        ):
            raise ValueError("speech thresholds must be finite numbers")
        if section.frame_duration_ms not in SUPPORTED_VAD_FRAME_DURATIONS_MS:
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
    elif isinstance(section, AgentSection):
        for field_name in ("mode", "cli_id", "auth_mode", "permission_mode"):
            _require_text(getattr(section, field_name), f"agent {field_name}")
        _require_path(section.workspace_root, "agent workspace_root")
        if (
            not _finite_number(section.command_timeout_seconds)
            or section.command_timeout_seconds <= 0
        ):
            raise ValueError("command_timeout_seconds must be positive")
        if section.mode not in {"chat", "agent"}:
            raise ValueError("agent mode must be chat or agent")
        if section.cli_id not in {"lumina_cli", "claude_code", "codex_cli", "grok_build"}:
            raise ValueError("unsupported agent cli")
        if section.auth_mode not in {"account", "api"}:
            raise ValueError("unsupported agent auth mode")
        definition = get_cli_definition(section.cli_id)
        if definition is None or section.auth_mode not in definition.auth_modes:
            raise ValueError("selected CLI does not support this model source")
        supported_permission_modes = {item.mode for item in definition.permission_modes}
        if section.permission_mode not in supported_permission_modes:
            raise ValueError("unsupported agent permission mode")
    elif isinstance(section, AiSection):
        _require_text(section.chat_profile_id, "ai chat_profile_id")
        _require_text(section.execution_profile_id, "ai execution_profile_id")
        _require_text(
            section.chat_verified_fingerprint,
            "ai chat_verified_fingerprint",
        )
        if (
            not isinstance(section.chat_verification_revision, int)
            or isinstance(section.chat_verification_revision, bool)
            or section.chat_verification_revision < 0
        ):
            raise ValueError("ai chat_verification_revision must be a non-negative integer")
        fingerprint = section.chat_verified_fingerprint
        if fingerprint and (
            not fingerprint.startswith("sha256:")
            or len(fingerprint) != 71
            or any(
                character not in "0123456789abcdef"
                for character in fingerprint.removeprefix("sha256:")
            )
        ):
            raise ValueError("ai chat_verified_fingerprint must be a SHA-256 fingerprint")
        if not isinstance(section.profiles, tuple):
            raise ValueError("ai profiles must be a tuple")
        if not all(isinstance(profile, ModelProviderProfile) for profile in section.profiles):
            raise ValueError("ai profiles must contain connection profiles")
        if not all(
            isinstance(getattr(profile, field_name), str)
            for profile in section.profiles
            for field_name in ModelProviderProfile.__dataclass_fields__
            if field_name not in {"context_window_tokens", "max_output_tokens"}
        ):
            raise ValueError("ai connection text fields must be text")
        profile_ids = [profile.profile_id for profile in section.profiles]
        if len(profile_ids) != len(set(profile_ids)):
            raise ValueError("ai connection profile ids must be unique")
        if any(not profile_id or profile_id.startswith("builtin:") for profile_id in profile_ids):
            raise ValueError("user ai connection profile ids are invalid")
        if any(not profile.name.strip() for profile in section.profiles):
            raise ValueError("ai connection profile names must not be empty")
        supported_provider_ids = {
            definition.provider_id for definition in provider_definitions()
        }
        if any(
            profile.provider_id not in supported_provider_ids
            for profile in section.profiles
        ):
            raise ValueError("ai connection provider ids are invalid")
        if any(profile.execution_api not in EXECUTION_APIS for profile in section.profiles):
            raise ValueError("ai connection execution APIs are invalid")
        if any(
            value and not valid_http_url(value)
            for profile in section.profiles
            for value in (
                profile.chat_endpoint,
                profile.openai_base_url,
                profile.anthropic_base_url,
            )
        ):
            raise ValueError("ai connection endpoints must be complete HTTP or HTTPS URLs")
        if any(
            not _integer(profile.context_window_tokens)
            or not _integer(profile.max_output_tokens)
            or profile.context_window_tokens < 2_048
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
    elif isinstance(section, ProvidersSection):
        for field_name in (
            "tts",
            "tts_voice",
            "tts_rate",
            "tts_pitch",
            "stt",
            "stt_device",
            "stt_model_dir",
        ):
            _require_text(getattr(section, field_name), f"providers {field_name}")
        if not section.stt_model_dir.strip():
            raise ValueError("stt_model_dir must not be empty")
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
    elif isinstance(section, ConfigRecoveryStatus):
        _require_bool(section.recovered, "config recovery recovered")
        for field_name in ("reason", "source_path", "archive_path"):
            _require_text(
                getattr(section, field_name),
                f"config recovery {field_name}",
            )
        if not isinstance(section.invalid_fields, tuple) or not all(
            isinstance(value, str) for value in section.invalid_fields
        ):
            raise ValueError("config recovery invalid_fields must be text")
    else:
        raise ValueError(f"unsupported config section: {type(section).__name__}")


def _profile_from_mapping(
    raw: dict[object, object],
    *,
    field: str,
) -> ModelProviderProfile:
    values = {str(key): value for key, value in raw.items()}
    fields = ModelProviderProfile.__dataclass_fields__
    unknown = sorted(key for key in values if key not in fields)
    if unknown:
        raise ValueError(f"{field}: unknown fields: {', '.join(unknown)}")
    return ModelProviderProfile(
        profile_id=_profile_text(values, "profile_id"),
        name=_profile_text(values, "name"),
        provider_id=_profile_text(values, "provider_id", default="custom"),
        api_key=_profile_text(values, "api_key"),
        chat_endpoint=_profile_text(values, "chat_endpoint"),
        chat_model=_profile_text(values, "chat_model"),
        context_window_tokens=_coerce_integer(
            values.get("context_window_tokens", 16_384),
            field=f"{field}.context_window_tokens",
        ),
        max_output_tokens=_coerce_integer(
            values.get("max_output_tokens", 2_048),
            field=f"{field}.max_output_tokens",
        ),
        openai_base_url=_profile_text(values, "openai_base_url"),
        anthropic_base_url=_profile_text(values, "anthropic_base_url"),
        execution_api=_profile_text(
            values,
            "execution_api",
            default="openai-completions",
        ),
        execution_model=_profile_text(values, "execution_model"),
        heavy_model=_profile_text(values, "heavy_model"),
        balanced_model=_profile_text(values, "balanced_model"),
        light_model=_profile_text(values, "light_model"),
        subagent_model=_profile_text(values, "subagent_model"),
        effort_level=_profile_text(values, "effort_level"),
    )


def _profile_text(
    values: dict[str, object],
    field_name: str,
    *,
    default: str = "",
) -> str:
    value = values.get(field_name, default)
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be text")
    return value


def _coerce_integer(value: object, *, field: str) -> int:
    if isinstance(value, bool):
        raise ConfigValueBoundaryError(field, "integer setting must not be boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            _require_decimal_integer_in_boundary(field, Decimal(str(value)))
            return int(value)
        raise ConfigValueBoundaryError(
            field,
            "integer setting must be finite and whole",
        )
    if isinstance(value, str):
        normalized = value.strip()
        if len(normalized) > MAX_NUMERIC_LITERAL_CHARACTERS:
            raise ConfigValueBoundaryError(
                field,
                (
                    "integer literal exceeds the limit of "
                    f"{MAX_NUMERIC_LITERAL_CHARACTERS} characters"
                ),
            )
        try:
            parsed = Decimal(normalized)
        except InvalidOperation as exc:
            raise ConfigValueBoundaryError(
                field,
                "integer setting is invalid",
            ) from exc
        if parsed.is_finite() and parsed == parsed.to_integral_value():
            _require_decimal_integer_in_boundary(field, parsed)
            return int(parsed)
    raise ConfigValueBoundaryError(
        field,
        "integer setting must be finite and whole",
    )


def _require_decimal_integer_in_boundary(field: str, value: Decimal) -> None:
    boundary = numeric_boundary_for(field)
    if boundary is None:
        raise KeyError(f"no numeric boundary is defined for {field}")
    minimum = Decimal(str(boundary.minimum))
    maximum = Decimal(str(boundary.maximum))
    if not minimum <= value <= maximum:
        raise ConfigValueBoundaryError(
            field,
            (
                f"{boundary.kind} must be between "
                f"{boundary.minimum:g} and {boundary.maximum:g}"
            ),
        )


def _validate_config(config: AppConfig) -> None:
    if not isinstance(config, AppConfig):
        raise ValueError("config must be an AppConfig")
    for section in (
        config.app,
        config.desktop,
        config.companion,
        config.agent,
        config.ai,
        config.memory,
        config.audio,
        config.providers,
        config.config_recovery,
    ):
        _validate_section(section)


def _validate_workspace_boundary(
    config: AppConfig,
    *,
    config_path: str | Path | None,
) -> None:
    conflict = workspace_boundary_conflict(
        config,
        config_path=config_path,
    )
    if conflict is None:
        return
    raise ValueError(
        "agent workspace_root must not overlap Lumina's internal "
        f"{conflict.boundary}: {conflict.path}"
    )


def _coerce_path(value: object, field_name: str) -> Path:
    if not isinstance(value, (str, Path)):
        raise ValueError(f"{field_name} must be a path")
    if not str(value).strip():
        raise ValueError(f"{field_name} must not be empty")
    return Path(value)


def _require_path(value: object, field_name: str) -> None:
    if not isinstance(value, (str, Path)):
        raise ValueError(f"{field_name} must be a path")
    if not str(value).strip():
        raise ValueError(f"{field_name} must not be empty")


def _require_text(value: object, field_name: str) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be text")


def _require_bool(value: object, field_name: str) -> None:
    if not isinstance(value, bool):
        raise ValueError(f"{field_name} must be boolean")


def _finite_number(value: object) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def _integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
