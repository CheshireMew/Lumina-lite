from __future__ import annotations

from collections.abc import Iterable
from copy import deepcopy
from dataclasses import replace
from importlib import import_module
from io import BytesIO
from pathlib import Path
from types import ModuleType
from typing import Any

from lumina_lite.config.ai_connections import (
    EXECUTION_APIS,
    provider_definitions,
    valid_http_url,
)
from lumina_lite.config.cli_catalog import get_cli_definition
from lumina_lite.config.defaults import (
    DEFAULT_CONFIG,
    DEFAULT_CONTEXT_WINDOW_TOKENS,
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_MODEL_PROFILE,
)
from lumina_lite.config.file_io import ConfigFileTooLargeError, read_config_bytes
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
from lumina_lite.config.schema import (
    agent_relation_violations,
    audio_relation_violations,
    config_value_is_valid,
    profile_token_budget_violations,
)
from lumina_lite.config.value_boundaries import (
    MAX_AI_PROFILE_FIELDS,
    MAX_AI_PROFILES,
    MAX_INVALID_FIELD_CHARACTERS,
    MAX_RECOVERY_INVALID_FIELDS,
    text_value_within_boundary,
)


def _load_toml_module() -> ModuleType | None:
    try:
        return import_module("tomllib")
    except ModuleNotFoundError:
        try:
            return import_module("tomli")
        except ModuleNotFoundError:
            return None


tomllib = _load_toml_module()


class _InvalidFields:
    _overflow_marker = "config.invalid_fields"
    _invalid_name_marker = "config.*"

    def __init__(self, values: tuple[str, ...] = ()) -> None:
        self._values: list[str] = []
        self._seen: set[str] = set()
        for value in values:
            self.add(value)

    def add(self, field: str) -> None:
        bounded_field = self._bounded_name(field)
        if bounded_field in self._seen:
            return
        if len(self._values) < MAX_RECOVERY_INVALID_FIELDS:
            self._values.append(bounded_field)
            self._seen.add(bounded_field)
            return
        if self._overflow_marker in self._seen:
            return
        removed = self._values[-1]
        self._seen.remove(removed)
        self._values[-1] = self._overflow_marker
        self._seen.add(self._overflow_marker)

    def extend(self, fields: Iterable[str]) -> None:
        for field in fields:
            self.add(field)

    def __contains__(self, field: object) -> bool:
        return field in self._seen

    def __bool__(self) -> bool:
        return bool(self._values)

    def as_tuple(self) -> tuple[str, ...]:
        return tuple(self._values)

    @classmethod
    def _bounded_name(cls, field: str) -> str:
        if len(field) <= MAX_INVALID_FIELD_CHARACTERS:
            return field
        parent, separator, _name = field.rpartition(".")
        parent_marker = f"{parent}.*" if separator else cls._invalid_name_marker
        if len(parent_marker) <= MAX_INVALID_FIELD_CHARACTERS:
            return parent_marker
        return cls._invalid_name_marker


def load_config(
    path: str | Path | None = None,
    *,
    paths: AppPaths | None = None,
) -> AppConfig:
    app_paths = paths or AppPaths.discover(path)
    data = deepcopy(DEFAULT_CONFIG)
    config_path = app_paths.config_path
    if config_path is None:
        raise ValueError("A config path is required when loading configuration.")
    recovery = ConfigRecoveryStatus(source_path=str(config_path))

    if config_path.exists():
        user_data, read_error = _read_user_config(config_path)
        if read_error:
            recovery = ConfigRecoveryStatus(
                recovered=True,
                reason=read_error,
                source_path=str(config_path),
            )
        if user_data:
            invalid_fields = _InvalidFields()
            _merge_valid_config(data, user_data, invalid_fields=invalid_fields)
            _validate_cross_fields(data, invalid_fields)
            if invalid_fields:
                recovery = ConfigRecoveryStatus(
                    recovered=True,
                    reason="invalid_fields",
                    source_path=str(config_path),
                    invalid_fields=invalid_fields.as_tuple(),
                )

    normalized = app_paths.normalize_config(
        _build_config(data, recovery=recovery)
    )
    return _recover_workspace_boundary(normalized, paths=app_paths)


def _read_user_config(config_path: Path) -> tuple[dict[str, Any], str]:
    parser = tomllib
    if parser is None:
        raise RuntimeError("TOML config loading requires tomllib or tomli.")
    try:
        loaded = parser.load(BytesIO(read_config_bytes(config_path)))
    except ConfigFileTooLargeError:
        return {}, "config_too_large"
    except (UnicodeDecodeError, RecursionError, ValueError):
        return {}, "damaged_toml"
    except OSError:
        return {}, "read_error"
    return (loaded, "") if isinstance(loaded, dict) else ({}, "invalid_root")


def _merge_valid_config(
    target: dict[str, Any],
    source: dict[str, Any],
    *,
    invalid_fields: _InvalidFields,
    prefix: str = "",
) -> None:
    for key, value in source.items():
        field = f"{prefix}.{key}" if prefix else str(key)
        if key not in target:
            invalid_fields.add(field)
            continue
        default = target[key]
        if field == "ai.profiles":
            profiles = _valid_provider_profiles(value, invalid_fields=invalid_fields)
            target[key] = profiles
            continue
        if isinstance(default, dict):
            if not isinstance(value, dict):
                invalid_fields.add(field)
                continue
            _merge_valid_config(default, value, invalid_fields=invalid_fields, prefix=field)
            continue
        if not _valid_config_value(field, default, value):
            invalid_fields.add(field)
            continue
        target[key] = value


def _valid_config_value(field: str, default: object, value: object) -> bool:
    if isinstance(default, list):
        return isinstance(value, list) and all(
            isinstance(item, str) and item for item in value
        )
    return config_value_is_valid(field, value)


def _valid_provider_profiles(
    value: object,
    *,
    invalid_fields: _InvalidFields,
) -> list[dict[str, object]]:
    if not isinstance(value, list):
        invalid_fields.add("ai.profiles")
        return []
    if len(value) > MAX_AI_PROFILES:
        invalid_fields.add("ai.profiles")
        return []
    fields = ModelProviderProfile.__dataclass_fields__
    profiles: list[dict[str, object]] = []
    seen_ids: set[str] = set()
    supported_provider_ids = {
        definition.provider_id for definition in provider_definitions()
    }
    for index, raw in enumerate(value):
        prefix = f"ai.profiles.{index}"
        if not isinstance(raw, dict):
            invalid_fields.add(prefix)
            continue
        if len(raw) > MAX_AI_PROFILE_FIELDS:
            invalid_fields.add(prefix)
            continue
        unknown = sorted(str(key) for key in raw if key not in fields)
        if unknown:
            invalid_fields.extend(f"{prefix}.{key}" for key in unknown)
            continue
        normalized: dict[str, object] = {}
        invalid_text = False
        for field_name in fields:
            if field_name in {"context_window_tokens", "max_output_tokens"}:
                continue
            default = (
                str(DEFAULT_MODEL_PROFILE["provider_id"])
                if field_name == "provider_id"
                else (
                    str(DEFAULT_MODEL_PROFILE["execution_api"])
                    if field_name == "execution_api"
                    else ""
                )
            )
            raw_value = raw.get(field_name, default)
            if not isinstance(raw_value, str):
                invalid_fields.add(f"{prefix}.{field_name}")
                invalid_text = True
                continue
            if not text_value_within_boundary(
                f"{prefix}.{field_name}",
                raw_value,
            ):
                invalid_fields.add(f"{prefix}.{field_name}")
                invalid_text = True
                continue
            normalized[field_name] = raw_value
        if invalid_text:
            continue
        context_window_tokens = _strict_integer(
            raw.get("context_window_tokens", DEFAULT_CONTEXT_WINDOW_TOKENS)
        )
        max_output_tokens = _strict_integer(
            raw.get("max_output_tokens", DEFAULT_MAX_OUTPUT_TOKENS)
        )
        invalid_tokens = False
        if context_window_tokens is None:
            invalid_fields.add(f"{prefix}.context_window_tokens")
            invalid_tokens = True
        if max_output_tokens is None:
            invalid_fields.add(f"{prefix}.max_output_tokens")
            invalid_tokens = True
        if invalid_tokens:
            continue
        assert context_window_tokens is not None
        assert max_output_tokens is not None
        token_violations = profile_token_budget_violations(
            context_window_tokens,
            max_output_tokens,
        )
        if token_violations:
            invalid_fields.extend(
                f"{prefix}.{field_name}" for field_name in token_violations
            )
            continue
        normalized["context_window_tokens"] = context_window_tokens
        normalized["max_output_tokens"] = max_output_tokens
        provider_id = normalized["provider_id"]
        profile_id_value = normalized["profile_id"]
        name_value = normalized["name"]
        if (
            not isinstance(provider_id, str)
            or not isinstance(profile_id_value, str)
            or not isinstance(name_value, str)
        ):
            invalid_fields.add(prefix)
            continue
        normalized["provider_id"] = provider_id or str(
            DEFAULT_MODEL_PROFILE["provider_id"]
        )
        profile_id = profile_id_value.strip()
        name = name_value.strip()
        if not profile_id or profile_id.startswith("builtin:") or profile_id in seen_ids or not name:
            invalid_fields.add(prefix)
            continue
        if normalized["provider_id"] not in supported_provider_ids:
            invalid_fields.add(f"{prefix}.provider_id")
            continue
        if normalized["execution_api"] not in EXECUTION_APIS:
            invalid_fields.add(f"{prefix}.execution_api")
            continue
        invalid_endpoint = False
        for field_name in (
            "chat_endpoint",
            "openai_base_url",
            "anthropic_base_url",
        ):
            endpoint = normalized[field_name]
            if not isinstance(endpoint, str):
                invalid_fields.add(f"{prefix}.{field_name}")
                invalid_endpoint = True
            elif endpoint and not valid_http_url(endpoint):
                invalid_fields.add(f"{prefix}.{field_name}")
                invalid_endpoint = True
        if invalid_endpoint:
            continue
        normalized["profile_id"] = profile_id
        normalized["name"] = name
        seen_ids.add(profile_id)
        profiles.append(normalized)
    return profiles


def _validate_cross_fields(data: dict[str, Any], invalid_fields: _InvalidFields) -> None:
    audio = data["audio"]
    for path in audio_relation_violations(
        frame_duration_ms=audio["frame_duration_ms"],
        min_speech_frames=audio["min_speech_frames"],
        speech_start_threshold=audio["speech_start_threshold"],
        speech_end_threshold=audio["speech_end_threshold"],
    ):
        invalid_fields.add(path)
        field_name = path.removeprefix("audio.")
        audio[field_name] = DEFAULT_CONFIG["audio"][field_name]

    agent = data["agent"]
    definition = get_cli_definition(str(agent["cli_id"]))
    for path in agent_relation_violations(
        cli_id=str(agent["cli_id"]),
        auth_mode=str(agent["auth_mode"]),
        permission_mode=str(agent["permission_mode"]),
    ):
        invalid_fields.add(path)
        if path == "agent.auth_mode":
            agent["auth_mode"] = (
                "api"
                if definition is None or "api" in definition.auth_modes
                else definition.auth_modes[0]
            )
        else:
            agent["permission_mode"] = (
                definition.permission_modes[0].mode
                if definition is not None
                else "plan"
            )

    ai = data["ai"]
    user_ids = {str(profile.get("profile_id") or "") for profile in ai["profiles"]}
    builtin_ids = {definition.profile_id for definition in provider_definitions() if definition.provider_id != "custom"}
    valid_ids = user_ids | builtin_ids
    if ai["chat_profile_id"] and ai["chat_profile_id"] not in valid_ids:
        invalid_fields.add("ai.chat_profile_id")
        ai["chat_profile_id"] = DEFAULT_CONFIG["ai"]["chat_profile_id"]
    if ai["execution_profile_id"] and ai["execution_profile_id"] not in valid_ids:
        invalid_fields.add("ai.execution_profile_id")
        ai["execution_profile_id"] = ""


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
            setup_completed=bool(app.get("setup_completed", False)),
        ),
        desktop=DesktopSection(**data["desktop"]),
        companion=CompanionSection(**data["companion"]),
        agent=AgentSection(
            mode=str(agent.get("mode", "chat")),
            cli_id=str(agent.get("cli_id", "lumina_cli")),
            auth_mode=str(agent.get("auth_mode", "api")),
            workspace_root=Path(agent.get("workspace_root", "agent-workspace")),
            command_timeout_seconds=float(agent.get("command_timeout_seconds", 120.0)),
            permission_mode=str(agent.get("permission_mode", "plan")),
        ),
        memory=MemorySection(
            path=Path(memory.get("path", "memory")),
            recent_turn_limit=max(1, int(memory.get("recent_turn_limit", 20))),
        ),
        audio=AudioSection(
            input_device_id=str(audio.get("input_device_id", "")),
            frame_duration_ms=int(audio.get("frame_duration_ms", 30)),
            vad_aggressiveness=int(audio.get("vad_aggressiveness", 2)),
            speech_start_threshold=float(audio.get("speech_start_threshold", 0.8)),
            speech_end_threshold=float(audio.get("speech_end_threshold", 0.15)),
            min_speech_frames=int(audio.get("min_speech_frames", 15)),
        ),
        ai=AiSection(
            chat_profile_id=str(ai.get("chat_profile_id", "")),
            execution_profile_id=str(ai.get("execution_profile_id", "")),
            chat_verified_fingerprint=str(
                ai.get("chat_verified_fingerprint", "")
            ),
            chat_verification_revision=max(
                0,
                int(ai.get("chat_verification_revision", 0)),
            ),
            profiles=tuple(ModelProviderProfile(**profile) for profile in ai.get("profiles", [])),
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


def _recover_workspace_boundary(
    config: AppConfig,
    *,
    paths: AppPaths,
) -> AppConfig:
    conflict = workspace_boundary_conflict(
        config,
        config_path=paths.config_path,
    )
    if conflict is None:
        return config

    data_dir = config.app.data_dir.resolve()
    candidates = [data_dir / "agent-workspace"]
    candidates.extend(
        data_dir / f"agent-workspace-{index}"
        for index in range(1, 33)
    )
    sibling_prefix = f"{data_dir.name}-agent-workspace"
    candidates.append(data_dir.parent / sibling_prefix)
    candidates.extend(
        data_dir.parent / f"{sibling_prefix}-{index}"
        for index in range(1, 33)
    )
    recovered: AppConfig | None = None
    for candidate in candidates:
        next_config = replace(
            config,
            agent=replace(
                config.agent,
                workspace_root=candidate.resolve(),
            ),
        )
        if (
            workspace_boundary_conflict(
                next_config,
                config_path=paths.config_path,
            )
            is None
        ):
            recovered = next_config
            break
    if recovered is None:
        raise ValueError(
            "No safe Agent workspace can be derived without overlapping "
            f"Lumina's internal {conflict.boundary}: {conflict.path}"
        )

    invalid_fields = _InvalidFields(config.config_recovery.invalid_fields)
    invalid_fields.add("agent.workspace_root")
    return replace(
        recovered,
        config_recovery=ConfigRecoveryStatus(
            recovered=True,
            reason="invalid_fields",
            source_path=str(paths.config_path or ""),
            archive_path=config.config_recovery.archive_path,
            invalid_fields=invalid_fields.as_tuple(),
        ),
    )


def _strict_integer(value: object) -> int | None:
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    return value
