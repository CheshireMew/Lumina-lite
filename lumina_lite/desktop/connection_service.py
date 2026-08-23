from __future__ import annotations

import threading
from dataclasses import asdict
from math import isfinite
from uuid import uuid4

from lumina_lite.companion.runtime_contracts import ConfigurationRuntimePort
from lumina_lite.config.ai_connections import (
    profile_supports_cli,
    provider_definitions,
)
from lumina_lite.config.chat_availability import test_provider_enabled
from lumina_lite.config.cli_catalog import cli_definitions, install_cli
from lumina_lite.config.defaults import (
    DEFAULT_CONTEXT_WINDOW_TOKENS,
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_MODEL_PROFILE,
)
from lumina_lite.config.models import ModelProviderProfile
from lumina_lite.config.value_boundaries import (
    numeric_boundary_for,
    text_boundary_for,
)
from lumina_lite.desktop.cli_catalog_service import CliCatalogService


class ConnectionService:
    def __init__(
        self,
        runtime: ConfigurationRuntimePort,
        cli_catalog: CliCatalogService,
    ) -> None:
        self._runtime = runtime
        self._cli_catalog = cli_catalog

    def snapshot(self) -> dict[str, object]:
        config = self._runtime.config
        definitions: list[dict[str, object]] = []
        for definition in provider_definitions():
            if definition.provider_id == "echo" and not test_provider_enabled():
                continue
            data = asdict(definition)
            data["profile_id"] = definition.profile_id
            definitions.append(data)
        profiles: list[dict[str, object]] = []
        for profile in config.ai.profiles:
            data = asdict(profile)
            data["chat_supported"] = bool(profile.chat_endpoint and profile.chat_model)
            data["execution_supported"] = profile_supports_cli(profile, config.agent.cli_id)
            data["supported_cli_ids"] = [
                definition.cli_id
                for definition in cli_definitions()
                if profile_supports_cli(profile, definition.cli_id)
            ]
            profiles.append(data)
        return {
            "chatProfileId": config.ai.chat_profile_id,
            "executionProfileId": config.ai.execution_profile_id,
            "cliId": config.agent.cli_id,
            "authMode": config.agent.auth_mode,
            "permissionMode": config.agent.permission_mode,
            "definitions": definitions,
            "profiles": profiles,
            "connectionItems": merge_provider_items(definitions, profiles),
            "clis": self._cli_catalog.snapshots(),
            "boundaries": _profile_editor_boundaries(),
        }

    def save_provider(self, raw_profile: dict[str, object], *, default_name: str) -> str:
        raw = dict(raw_profile)
        profile_id = str(raw.get("profile_id") or "").strip()
        if not profile_id or profile_id.startswith("builtin:"):
            profile_id = f"profile_{uuid4().hex[:10]}"
        current = {item.profile_id: item for item in self._runtime.config.ai.profiles}
        profile = model_profile_from_editor_fields(
            raw,
            profile_id=profile_id,
            default_name=default_name,
        )
        current[profile_id] = profile
        ai_patch: dict[str, object] = {"profiles": tuple(current.values())}
        config = self._runtime.config
        if (
            config.agent.auth_mode == "api"
            and not config.ai.execution_profile_id
            and profile_supports_cli(profile, config.agent.cli_id)
        ):
            ai_patch["execution_profile_id"] = profile_id
        self._runtime.apply_config_patch({"ai": ai_patch}, persist=True)
        return profile_id

    def delete_provider(self, profile_id: str) -> bool:
        config = self._runtime.config
        profiles = tuple(item for item in config.ai.profiles if item.profile_id != profile_id)
        if len(profiles) == len(config.ai.profiles):
            return False
        ai_patch: dict[str, object] = {"profiles": profiles}
        if config.ai.chat_profile_id == profile_id:
            ai_patch["chat_profile_id"] = ""
        if config.ai.execution_profile_id == profile_id:
            ai_patch["execution_profile_id"] = ""
        self._runtime.apply_config_patch({"ai": ai_patch}, persist=True)
        return True

    @staticmethod
    def install_cli(
        cli_id: str,
        *,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, object]:
        return install_cli(cli_id, cancel_event=cancel_event)


def model_profile_from_editor_fields(
    raw_profile: dict[str, object],
    *,
    profile_id: str,
    default_name: str,
) -> ModelProviderProfile:
    raw = dict(raw_profile)
    return ModelProviderProfile(
        profile_id=profile_id,
        name=str(raw.get("name") or default_name).strip(),
        provider_id=str(
            raw.get("provider_id") or DEFAULT_MODEL_PROFILE["provider_id"]
        ),
        api_key=str(raw.get("api_key") or ""),
        chat_endpoint=str(raw.get("chat_endpoint") or ""),
        chat_model=str(raw.get("chat_model") or ""),
        context_window_tokens=_positive_whole_number(
            raw.get("context_window_tokens"),
            default=DEFAULT_CONTEXT_WINDOW_TOKENS,
            field="context_window_tokens",
        ),
        max_output_tokens=_positive_whole_number(
            raw.get("max_output_tokens"),
            default=DEFAULT_MAX_OUTPUT_TOKENS,
            field="max_output_tokens",
        ),
        openai_base_url=str(raw.get("openai_base_url") or ""),
        anthropic_base_url=str(raw.get("anthropic_base_url") or ""),
        execution_api=str(
            raw.get("execution_api") or DEFAULT_MODEL_PROFILE["execution_api"]
        ),
        execution_model=str(raw.get("execution_model") or ""),
        heavy_model=str(raw.get("heavy_model") or ""),
        balanced_model=str(raw.get("balanced_model") or ""),
        light_model=str(raw.get("light_model") or ""),
        subagent_model=str(raw.get("subagent_model") or ""),
        effort_level=str(raw.get("effort_level") or ""),
    )


def _positive_whole_number(raw: object, *, default: int, field: str) -> int:
    """Normalize QML numbers without accepting fractional token counts."""

    value = default if raw is None or str(raw).strip() == "" else raw
    try:
        numeric = float(str(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a positive whole number") from exc
    boundary = numeric_boundary_for(f"ai.profiles.{field}")
    if (
        not isfinite(numeric)
        or not numeric.is_integer()
        or boundary is None
        or numeric < boundary.minimum
        or numeric > boundary.maximum
    ):
        minimum = boundary.minimum if boundary is not None else 1
        maximum = boundary.maximum if boundary is not None else "unbounded"
        raise ValueError(
            f"{field} must be a whole number from {minimum} to {maximum}"
        )
    return int(numeric)


def _profile_editor_boundaries() -> dict[str, object]:
    text_fields = (
        "profile_id",
        "provider_id",
        "name",
        "api_key",
        "chat_endpoint",
        "chat_model",
        "openai_base_url",
        "anthropic_base_url",
        "execution_api",
        "execution_model",
        "heavy_model",
        "balanced_model",
        "light_model",
        "subagent_model",
        "effort_level",
    )
    numeric_fields = (
        "context_window_tokens",
        "max_output_tokens",
    )
    return {
        "text": {
            field: {"maxCharacters": text_boundary.max_characters}
            for field in text_fields
            if (
                text_boundary := text_boundary_for(
                    f"ai.profiles.{field}"
                )
            )
            is not None
        },
        "numeric": {
            field: {
                "minimum": numeric_boundary.minimum,
                "maximum": numeric_boundary.maximum,
                "integer": numeric_boundary.integer,
            }
            for field in numeric_fields
            if (
                numeric_boundary := numeric_boundary_for(
                    f"ai.profiles.{field}"
                )
            )
            is not None
        },
    }


def merge_provider_items(
    definitions: list[dict[str, object]],
    profiles: list[dict[str, object]],
) -> list[dict[str, object]]:
    profiles_by_provider: dict[str, list[dict[str, object]]] = {}
    for profile in profiles:
        provider_id = str(profile.get("provider_id") or "custom")
        profiles_by_provider.setdefault(provider_id, []).append(profile)
    merged: list[dict[str, object]] = []
    known_provider_ids: set[str] = set()
    for definition in definitions:
        provider_id = str(definition.get("provider_id") or "")
        known_provider_ids.add(provider_id)
        saved = profiles_by_provider.get(provider_id, [])
        merged.extend(saved or [definition])
    for profile in profiles:
        if str(profile.get("provider_id") or "custom") not in known_provider_ids:
            merged.append(profile)
    return merged
