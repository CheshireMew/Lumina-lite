from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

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
from lumina_lite.providers.stt.limits import (
    MIN_SPEECH_FRAMES,
    SUPPORTED_VAD_FRAME_DURATIONS_MS,
    max_speech_frames,
)

MAX_ORDINARY_TEXT_CHARACTERS = 1_024
MAX_IDENTIFIER_CHARACTERS = 256
MAX_MODEL_NAME_CHARACTERS = 512
MAX_API_KEY_CHARACTERS = 16_384
MAX_URL_CHARACTERS = 4_096
MAX_PATH_CHARACTERS = 4_096
MAX_SYSTEM_PROMPT_CHARACTERS = 131_072
MAX_AI_PROFILES = 64
MAX_AI_PROFILE_FIELDS = len(ModelProviderProfile.__dataclass_fields__)
MAX_RECOVERY_INVALID_FIELDS = 256
MAX_INVALID_FIELD_CHARACTERS = 512
MAX_NUMERIC_LITERAL_CHARACTERS = 64

MAX_AGENT_COMMAND_TIMEOUT_SECONDS = 86_400.0
MIN_CONTEXT_WINDOW_TOKENS = 2_048
MAX_CONTEXT_WINDOW_TOKENS = 4_194_304
MIN_OUTPUT_TOKENS = 256
MAX_OUTPUT_TOKENS = 1_048_576
MAX_CHAT_VERIFICATION_REVISION = 2_147_483_647
MAX_RECENT_TURN_LIMIT = 1_000
MAX_MIN_SPEECH_FRAMES = max_speech_frames(
    min(SUPPORTED_VAD_FRAME_DURATIONS_MS)
)


@dataclass(frozen=True)
class TextBoundary:
    kind: str
    max_characters: int


@dataclass(frozen=True)
class NumericBoundary:
    kind: str
    minimum: int | float
    maximum: int | float
    integer: bool


class ConfigValueBoundaryError(ValueError):
    def __init__(self, field: str, detail: str) -> None:
        self.field = field
        super().__init__(f"{field}: {detail}")


_ORDINARY_TEXT = TextBoundary(
    "ordinary text",
    MAX_ORDINARY_TEXT_CHARACTERS,
)
_IDENTIFIER = TextBoundary(
    "identifier",
    MAX_IDENTIFIER_CHARACTERS,
)
_MODEL_NAME = TextBoundary(
    "model name",
    MAX_MODEL_NAME_CHARACTERS,
)
_API_KEY = TextBoundary(
    "API key",
    MAX_API_KEY_CHARACTERS,
)
_URL = TextBoundary(
    "URL",
    MAX_URL_CHARACTERS,
)
_PATH = TextBoundary(
    "path",
    MAX_PATH_CHARACTERS,
)
_SYSTEM_PROMPT = TextBoundary(
    "system prompt",
    MAX_SYSTEM_PROMPT_CHARACTERS,
)
_INVALID_FIELD = TextBoundary(
    "invalid-field name",
    MAX_INVALID_FIELD_CHARACTERS,
)


_CONFIG_TEXT_BOUNDARIES: dict[str, TextBoundary] = {
    "app.name": _ORDINARY_TEXT,
    "app.language": _IDENTIFIER,
    "app.data_dir": _PATH,
    "desktop.background_image": _PATH,
    "companion.avatar_id": _IDENTIFIER,
    "companion.display_name": _ORDINARY_TEXT,
    "companion.user_id": _IDENTIFIER,
    "companion.user_name": _ORDINARY_TEXT,
    "companion.system_prompt": _SYSTEM_PROMPT,
    "agent.mode": _IDENTIFIER,
    "agent.cli_id": _IDENTIFIER,
    "agent.auth_mode": _IDENTIFIER,
    "agent.workspace_root": _PATH,
    "agent.permission_mode": _IDENTIFIER,
    "ai.chat_profile_id": _IDENTIFIER,
    "ai.execution_profile_id": _IDENTIFIER,
    "ai.chat_verified_fingerprint": _IDENTIFIER,
    "memory.path": _PATH,
    "audio.input_device_id": _IDENTIFIER,
    "providers.tts": _IDENTIFIER,
    "providers.tts_voice": _MODEL_NAME,
    "providers.tts_rate": _IDENTIFIER,
    "providers.tts_pitch": _IDENTIFIER,
    "providers.stt": _IDENTIFIER,
    "providers.stt_device": _IDENTIFIER,
    "providers.stt_model_dir": _PATH,
    "config_recovery.reason": _IDENTIFIER,
    "config_recovery.source_path": _PATH,
    "config_recovery.archive_path": _PATH,
}

_PROFILE_TEXT_BOUNDARIES: dict[str, TextBoundary] = {
    "profile_id": _IDENTIFIER,
    "name": _ORDINARY_TEXT,
    "provider_id": _IDENTIFIER,
    "api_key": _API_KEY,
    "chat_endpoint": _URL,
    "chat_model": _MODEL_NAME,
    "openai_base_url": _URL,
    "anthropic_base_url": _URL,
    "execution_api": _IDENTIFIER,
    "execution_model": _MODEL_NAME,
    "heavy_model": _MODEL_NAME,
    "balanced_model": _MODEL_NAME,
    "light_model": _MODEL_NAME,
    "subagent_model": _MODEL_NAME,
    "effort_level": _IDENTIFIER,
}

_CONFIG_NUMERIC_BOUNDARIES: dict[str, NumericBoundary] = {
    "agent.command_timeout_seconds": NumericBoundary(
        "command timeout",
        0.001,
        MAX_AGENT_COMMAND_TIMEOUT_SECONDS,
        False,
    ),
    "ai.chat_verification_revision": NumericBoundary(
        "chat verification revision",
        0,
        MAX_CHAT_VERIFICATION_REVISION,
        True,
    ),
    "memory.recent_turn_limit": NumericBoundary(
        "recent turn limit",
        1,
        MAX_RECENT_TURN_LIMIT,
        True,
    ),
    "audio.frame_duration_ms": NumericBoundary(
        "audio frame duration",
        10,
        30,
        True,
    ),
    "audio.vad_aggressiveness": NumericBoundary(
        "VAD aggressiveness",
        0,
        3,
        True,
    ),
    "audio.speech_start_threshold": NumericBoundary(
        "speech start threshold",
        0.1,
        1.0,
        False,
    ),
    "audio.speech_end_threshold": NumericBoundary(
        "speech end threshold",
        0.068,
        1.0,
        False,
    ),
    "audio.min_speech_frames": NumericBoundary(
        "minimum speech frames",
        MIN_SPEECH_FRAMES,
        MAX_MIN_SPEECH_FRAMES,
        True,
    ),
}

_PROFILE_NUMERIC_BOUNDARIES: dict[str, NumericBoundary] = {
    "context_window_tokens": NumericBoundary(
        "context window token budget",
        MIN_CONTEXT_WINDOW_TOKENS,
        MAX_CONTEXT_WINDOW_TOKENS,
        True,
    ),
    "max_output_tokens": NumericBoundary(
        "output token budget",
        MIN_OUTPUT_TOKENS,
        MAX_OUTPUT_TOKENS,
        True,
    ),
}


def text_boundary_for(field: str) -> TextBoundary | None:
    direct = _CONFIG_TEXT_BOUNDARIES.get(field)
    if direct is not None:
        return direct
    if field.startswith("ai.profiles."):
        return _PROFILE_TEXT_BOUNDARIES.get(field.rsplit(".", 1)[-1])
    if field.startswith("config_recovery.invalid_fields."):
        return _INVALID_FIELD
    return None


def numeric_boundary_for(field: str) -> NumericBoundary | None:
    direct = _CONFIG_NUMERIC_BOUNDARIES.get(field)
    if direct is not None:
        return direct
    if field.startswith("ai.profiles."):
        return _PROFILE_NUMERIC_BOUNDARIES.get(field.rsplit(".", 1)[-1])
    return None


def text_value_within_boundary(field: str, value: object) -> bool:
    boundary = text_boundary_for(field)
    if boundary is None:
        return True
    return isinstance(value, (str, Path)) and len(str(value)) <= boundary.max_characters


def require_text_value_within_boundary(field: str, value: object) -> None:
    boundary = text_boundary_for(field)
    if boundary is None:
        raise KeyError(f"no text boundary is defined for {field}")
    if not isinstance(value, (str, Path)):
        raise ConfigValueBoundaryError(field, f"{boundary.kind} must be text")
    if len(str(value)) > boundary.max_characters:
        raise ConfigValueBoundaryError(
            field,
            (
                f"{boundary.kind} exceeds the limit of "
                f"{boundary.max_characters} characters"
            ),
        )


def number_value_within_boundary(field: str, value: object) -> bool:
    boundary = numeric_boundary_for(field)
    if boundary is None:
        return True
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    if boundary.integer and not isinstance(value, int):
        return False
    return boundary.minimum <= value <= boundary.maximum


def require_number_value_within_boundary(field: str, value: object) -> None:
    boundary = numeric_boundary_for(field)
    if boundary is None:
        raise KeyError(f"no numeric boundary is defined for {field}")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        expected = "an integer" if boundary.integer else "a number"
        raise ConfigValueBoundaryError(field, f"{boundary.kind} must be {expected}")
    if isinstance(value, float) and not math.isfinite(value):
        raise ConfigValueBoundaryError(field, f"{boundary.kind} must be finite")
    if boundary.integer and not isinstance(value, int):
        raise ConfigValueBoundaryError(field, f"{boundary.kind} must be an integer")
    if value < boundary.minimum:
        raise ConfigValueBoundaryError(
            field,
            (
                f"{boundary.kind} must be at least {boundary.minimum:g} "
                f"and no more than {boundary.maximum:g}"
            ),
        )
    if value > boundary.maximum:
        raise ConfigValueBoundaryError(
            field,
            f"{boundary.kind} must be no more than {boundary.maximum:g}",
        )


def require_collection_within_boundary(
    field: str,
    value: object,
    *,
    maximum: int,
) -> None:
    try:
        size = len(value)  # type: ignore[arg-type]
    except TypeError as exc:
        raise ConfigValueBoundaryError(field, "collection has no bounded length") from exc
    if size > maximum:
        raise ConfigValueBoundaryError(
            field,
            f"contains {size} entries; the limit is {maximum}",
        )


def validate_section_value_boundaries(section: object) -> None:
    if isinstance(section, AppSection):
        _require_fields(
            "app",
            section,
            ("name", "language", "data_dir"),
        )
    elif isinstance(section, DesktopSection):
        _require_fields("desktop", section, ("background_image",))
    elif isinstance(section, CompanionSection):
        _require_fields(
            "companion",
            section,
            ("avatar_id", "display_name", "user_id", "user_name", "system_prompt"),
        )
    elif isinstance(section, AgentSection):
        _require_fields(
            "agent",
            section,
            ("mode", "cli_id", "auth_mode", "workspace_root", "permission_mode"),
        )
        require_number_value_within_boundary(
            "agent.command_timeout_seconds",
            section.command_timeout_seconds,
        )
    elif isinstance(section, AiSection):
        _require_fields(
            "ai",
            section,
            (
                "chat_profile_id",
                "execution_profile_id",
                "chat_verified_fingerprint",
            ),
        )
        require_number_value_within_boundary(
            "ai.chat_verification_revision",
            section.chat_verification_revision,
        )
        require_collection_within_boundary(
            "ai.profiles",
            section.profiles,
            maximum=MAX_AI_PROFILES,
        )
        for index, profile in enumerate(section.profiles):
            if not isinstance(profile, ModelProviderProfile):
                raise ConfigValueBoundaryError(
                    f"ai.profiles.{index}",
                    "entry must be a connection profile",
                )
            for field_name in _PROFILE_TEXT_BOUNDARIES:
                require_text_value_within_boundary(
                    f"ai.profiles.{index}.{field_name}",
                    getattr(profile, field_name),
                )
            for field_name in _PROFILE_NUMERIC_BOUNDARIES:
                require_number_value_within_boundary(
                    f"ai.profiles.{index}.{field_name}",
                    getattr(profile, field_name),
                )
    elif isinstance(section, MemorySection):
        _require_fields("memory", section, ("path",))
        require_number_value_within_boundary(
            "memory.recent_turn_limit",
            section.recent_turn_limit,
        )
    elif isinstance(section, AudioSection):
        _require_fields("audio", section, ("input_device_id",))
        for field_name in _CONFIG_NUMERIC_BOUNDARIES:
            if not field_name.startswith("audio."):
                continue
            require_number_value_within_boundary(
                field_name,
                getattr(section, field_name.removeprefix("audio.")),
            )
        if section.frame_duration_ms in SUPPORTED_VAD_FRAME_DURATIONS_MS:
            maximum = max_speech_frames(section.frame_duration_ms)
            if section.min_speech_frames > maximum:
                raise ConfigValueBoundaryError(
                    "audio.min_speech_frames",
                    (
                        "minimum speech frames must be no more than "
                        f"{maximum} when frame_duration_ms is "
                        f"{section.frame_duration_ms}"
                    ),
                )
    elif isinstance(section, ProvidersSection):
        _require_fields(
            "providers",
            section,
            (
                "tts",
                "tts_voice",
                "tts_rate",
                "tts_pitch",
                "stt",
                "stt_device",
                "stt_model_dir",
            ),
        )
    elif isinstance(section, ConfigRecoveryStatus):
        _require_fields(
            "config_recovery",
            section,
            ("reason", "source_path", "archive_path"),
        )
        require_collection_within_boundary(
            "config_recovery.invalid_fields",
            section.invalid_fields,
            maximum=MAX_RECOVERY_INVALID_FIELDS,
        )
        for index, field in enumerate(section.invalid_fields):
            require_text_value_within_boundary(
                f"config_recovery.invalid_fields.{index}",
                field,
            )


def validate_config_value_boundaries(config: AppConfig) -> None:
    if not isinstance(config, AppConfig):
        raise ConfigValueBoundaryError("config", "must be an AppConfig")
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
        validate_section_value_boundaries(section)


def _require_fields(
    prefix: str,
    section: object,
    field_names: tuple[str, ...],
) -> None:
    for field_name in field_names:
        require_text_value_within_boundary(
            f"{prefix}.{field_name}",
            getattr(section, field_name),
        )
