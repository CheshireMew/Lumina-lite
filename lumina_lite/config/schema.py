from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from lumina_lite.config.cli_catalog import cli_definitions, get_cli_definition
from lumina_lite.config.defaults import DEFAULT_CONFIG
from lumina_lite.config.models import (
    AgentSection,
    AiSection,
    AppSection,
    AudioSection,
    CompanionSection,
    ConfigRecoveryStatus,
    DesktopSection,
    MemorySection,
    ProvidersSection,
)
from lumina_lite.config.value_boundaries import (
    number_value_within_boundary,
    text_boundary_for,
    text_value_within_boundary,
    validate_section_value_boundaries,
)
from lumina_lite.config.voice_settings import valid_tts_pitch, valid_tts_rate
from lumina_lite.providers.stt.limits import (
    SUPPORTED_VAD_FRAME_DURATIONS_MS,
    max_speech_frames,
)

_FIELD_CHOICES: dict[str, frozenset[str]] = {
    "app.language": frozenset({"zh-CN", "en-US"}),
    "agent.mode": frozenset({"chat", "agent"}),
    "agent.cli_id": frozenset(item.cli_id for item in cli_definitions()),
    "agent.auth_mode": frozenset({"account", "api"}),
    "agent.permission_mode": frozenset({"plan", "accept_edits", "auto"}),
    "providers.stt": frozenset({"none", "sensevoice"}),
    "providers.stt_device": frozenset({"auto", "cpu", "cuda"}),
    "providers.tts": frozenset({"none", "edge", "sapi"}),
}


def config_default(field: str) -> object:
    section_name, field_name = field.split(".", 1)
    section = DEFAULT_CONFIG.get(section_name)
    if not isinstance(section, Mapping) or field_name not in section:
        raise KeyError(f"unknown config field: {field}")
    return section[field_name]


def config_value_error(field: str, value: object) -> str:
    try:
        default = config_default(field)
    except KeyError:
        return "unknown config field"
    boundary = text_boundary_for(field)
    if boundary is not None and boundary.kind == "path":
        valid_type = isinstance(value, (str, Path))
    elif isinstance(default, bool):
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
        return f"must have the same value type as {field}"
    if boundary is not None and not text_value_within_boundary(field, value):
        return f"exceeds the {boundary.kind} length limit"
    if not number_value_within_boundary(field, value):
        return "is outside the supported numeric range"
    if field in _FIELD_CHOICES and value not in _FIELD_CHOICES[field]:
        return "is not a supported option"
    if field == "audio.frame_duration_ms" and value not in SUPPORTED_VAD_FRAME_DURATIONS_MS:
        return "must be 10, 20, or 30"
    if field == "providers.tts_rate" and not valid_tts_rate(str(value)):
        return "must be a signed percentage between -100% and +100%"
    if field == "providers.tts_pitch" and not valid_tts_pitch(str(value)):
        return "must be signed Hz between -100Hz and +100Hz"
    return ""


def config_value_is_valid(field: str, value: object) -> bool:
    return not config_value_error(field, value)


def require_config_value(field: str, value: object) -> None:
    detail = config_value_error(field, value)
    if detail:
        raise ValueError(f"{field} {detail}")


def audio_relation_violations(
    *,
    frame_duration_ms: int,
    min_speech_frames: int,
    speech_start_threshold: float,
    speech_end_threshold: float,
) -> tuple[str, ...]:
    violations: list[str] = []
    if speech_end_threshold > speech_start_threshold:
        violations.extend(
            ("audio.speech_start_threshold", "audio.speech_end_threshold")
        )
    if (
        frame_duration_ms in SUPPORTED_VAD_FRAME_DURATIONS_MS
        and min_speech_frames > max_speech_frames(frame_duration_ms)
    ):
        violations.append("audio.min_speech_frames")
    return tuple(violations)


def agent_relation_violations(
    *,
    cli_id: str,
    auth_mode: str,
    permission_mode: str,
) -> tuple[str, ...]:
    definition = get_cli_definition(cli_id)
    violations: list[str] = []
    if definition is None or auth_mode not in definition.auth_modes:
        violations.append("agent.auth_mode")
    supported_permissions = (
        {item.mode for item in definition.permission_modes}
        if definition is not None
        else set()
    )
    if permission_mode not in supported_permissions:
        violations.append("agent.permission_mode")
    return tuple(violations)


def profile_token_budgets_valid(
    context_window_tokens: object,
    max_output_tokens: object,
) -> bool:
    return not profile_token_budget_violations(
        context_window_tokens,
        max_output_tokens,
    )


def profile_token_budget_violations(
    context_window_tokens: object,
    max_output_tokens: object,
) -> tuple[str, ...]:
    violations: list[str] = []
    if (
        isinstance(context_window_tokens, bool)
        or not isinstance(context_window_tokens, int)
        or not number_value_within_boundary(
            "ai.profiles.0.context_window_tokens",
            context_window_tokens,
        )
    ):
        violations.append("context_window_tokens")
    if (
        isinstance(max_output_tokens, bool)
        or not isinstance(max_output_tokens, int)
        or not number_value_within_boundary(
            "ai.profiles.0.max_output_tokens",
            max_output_tokens,
        )
    ):
        violations.append("max_output_tokens")
    if (
        not violations
        and isinstance(context_window_tokens, int)
        and not isinstance(context_window_tokens, bool)
        and isinstance(max_output_tokens, int)
        and not isinstance(max_output_tokens, bool)
        and max_output_tokens > context_window_tokens // 2
    ):
        violations.append("max_output_tokens")
    return tuple(violations)


def validate_section_schema(section: object) -> None:
    validate_section_value_boundaries(section)
    if isinstance(section, AppSection):
        values = vars(section)
        prefix = "app"
    elif isinstance(section, DesktopSection):
        values = vars(section)
        prefix = "desktop"
    elif isinstance(section, CompanionSection):
        values = vars(section)
        prefix = "companion"
    elif isinstance(section, AgentSection):
        values = vars(section)
        prefix = "agent"
    elif isinstance(section, AiSection):
        values = {
            "chat_profile_id": section.chat_profile_id,
            "execution_profile_id": section.execution_profile_id,
            "chat_verified_fingerprint": section.chat_verified_fingerprint,
            "chat_verification_revision": section.chat_verification_revision,
        }
        prefix = "ai"
    elif isinstance(section, MemorySection):
        values = vars(section)
        prefix = "memory"
    elif isinstance(section, AudioSection):
        values = vars(section)
        prefix = "audio"
    elif isinstance(section, ProvidersSection):
        values = vars(section)
        prefix = "providers"
    elif isinstance(section, ConfigRecoveryStatus):
        return
    else:
        raise ValueError(f"unsupported config section: {type(section).__name__}")
    for field_name, value in values.items():
        require_config_value(f"{prefix}.{field_name}", value)
