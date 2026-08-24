from __future__ import annotations

from dataclasses import asdict
from typing import Any

from lumina_lite.avatar.registry import list_available_avatars
from lumina_lite.companion.role.state_store import (
    MAX_ROLE_TENDENCY_CONTENT_CHARACTERS,
)
from lumina_lite.companion.runtime_contracts import SettingsRuntimePort
from lumina_lite.config.cli_catalog import get_cli_definition, permission_mode_options
from lumina_lite.config.defaults import DEFAULT_SYSTEM_PROMPT
from lumina_lite.config.value_boundaries import (
    numeric_boundary_for,
    text_boundary_for,
)
from lumina_lite.contracts.speech import (
    SUPPORTED_VAD_FRAME_DURATIONS_MS,
    max_speech_frames,
)
from lumina_lite.desktop.cli_catalog_service import CliCatalogService
from lumina_lite.desktop.config_recovery import config_recovery_location, config_recovery_text
from lumina_lite.desktop.connection_service import ConnectionService
from lumina_lite.desktop.i18n import Translator
from lumina_lite.diagnostics import log_file_path


def build_settings_snapshot(
    runtime: SettingsRuntimePort,
    tr: Translator,
    *,
    audio_devices: list[Any],
    tts_voice_catalog: dict[str, list[dict[str, str]]],
) -> dict[str, object]:
    config = runtime.config
    audio_options: list[dict[str, object]] = [
        {"label": tr.t("settings.default_mic"), "value": ""}
    ]
    audio_options.extend(
        {
            "label": f"{device.name} · {device.hostapi} · #{device.index}",
            "value": device.device_id,
        }
        for device in audio_devices
    )
    configured_audio_device = config.audio.input_device_id.strip()
    if configured_audio_device and all(
        option["value"] != configured_audio_device for option in audio_options
    ):
        audio_options.append(
            {
                "label": tr.t("settings.device_missing", device=configured_audio_device),
                "value": configured_audio_device,
            }
        )
    cli_definition = get_cli_definition(config.agent.cli_id)
    role_state = runtime.role_state_snapshot()
    provider_labels = {
        "none": tr.t("common.off"),
        "edge": "Edge TTS",
        "sapi": "Windows SAPI",
        "sensevoice": "SenseVoice",
    }
    return {
        "app": {
            "name": config.app.name,
            "language": config.app.language,
            "dataDir": str(config.app.data_dir),
            "setupCompleted": config.app.setup_completed,
        },
        "desktop": {
            "backgroundImage": config.desktop.background_image,
            "avatarAlwaysOnTop": config.desktop.avatar_always_on_top,
            "globalHotkeysEnabled": config.desktop.global_hotkeys_enabled,
        },
        "companion": {
            "avatarId": config.companion.avatar_id,
            "displayName": config.companion.display_name,
            "userName": config.companion.user_name,
            "systemPrompt": config.companion.system_prompt.strip() or DEFAULT_SYSTEM_PROMPT,
        },
        "roleState": role_state,
        "memory": {
            "path": str(config.memory.path),
            "recentTurnLimit": config.memory.recent_turn_limit,
        },
        "diagnostics": {"logPath": str(log_file_path(config.app.data_dir))},
        "providers": asdict(config.providers),
        "providerLabels": provider_labels,
        "audio": asdict(config.audio),
        "agent": {
            **asdict(config.agent),
            "workspace_root": str(config.agent.workspace_root),
            "cli_name": cli_definition.name if cli_definition is not None else config.agent.cli_id,
            "permission_options": permission_mode_options(
                config.agent.cli_id,
                language=config.app.language,
            ),
        },
        "avatars": [
            asdict(item) | {"manifest_path": str(item.manifest_path)}
            for item in list_available_avatars(config.app.data_dir)
        ],
        "ttsVoices": settings_voice_options(
            tts_voice_catalog,
            tr=tr,
            current_tts=config.providers.tts,
            configured_voice=config.providers.tts_voice,
        ),
        "audioDevices": audio_options,
        "recovery": {
            "visible": config.config_recovery.recovered,
            "text": config_recovery_text(config, tr) if config.config_recovery.recovered else "",
            "location": str(config_recovery_location(config) or ""),
        },
        "boundaries": _settings_boundaries(),
    }


def _settings_boundaries() -> dict[str, object]:
    text_fields = (
        "desktop.background_image",
        "companion.display_name",
        "companion.user_name",
        "companion.system_prompt",
        "memory.path",
        "providers.tts_rate",
        "providers.tts_pitch",
        "providers.stt_model_dir",
        "agent.workspace_root",
    )
    numeric_fields = (
        "memory.recent_turn_limit",
        "audio.vad_aggressiveness",
        "audio.speech_start_threshold",
        "audio.speech_end_threshold",
        "audio.min_speech_frames",
        "agent.command_timeout_seconds",
    )
    return {
        "text": {
            field: {
                "maxCharacters": text_boundary.max_characters,
            }
            for field in text_fields
            if (text_boundary := text_boundary_for(field)) is not None
        }
        | {
            "role.tendency_content": {
                "maxCharacters": MAX_ROLE_TENDENCY_CONTENT_CHARACTERS,
            }
        },
        "numeric": {
            field: {
                "minimum": numeric_boundary.minimum,
                "maximum": numeric_boundary.maximum,
                "integer": numeric_boundary.integer,
            }
            for field in numeric_fields
            if (numeric_boundary := numeric_boundary_for(field)) is not None
        },
        "minSpeechFramesByDuration": {
            str(duration): max_speech_frames(duration)
            for duration in SUPPORTED_VAD_FRAME_DURATIONS_MS
        },
    }


def build_setup_diagnostic_snapshot(
    runtime: SettingsRuntimePort,
    cli_catalog: CliCatalogService,
    connections: ConnectionService,
    settings: dict[str, object],
) -> dict[str, object]:
    setup = runtime.setup_snapshot()
    provider = connections.snapshot()
    raw_clis = provider.get("clis")
    clis = raw_clis if isinstance(raw_clis, list) else []
    selected_cli: dict[str, object] = next(
        (
            dict(item)
            for item in clis
            if isinstance(item, dict) and item.get("cli_id") == runtime.config.agent.cli_id
        ),
        {},
    )
    raw_audio_devices = settings.get("audioDevices")
    audio_devices = raw_audio_devices if isinstance(raw_audio_devices, list) else []
    actual_audio_devices = [
        item
        for item in audio_devices
        if isinstance(item, dict) and str(item.get("value") or "").strip()
    ]
    voices_by_provider = settings.get("ttsVoices")
    current_voices = (
        voices_by_provider.get(runtime.config.providers.tts, [])
        if isinstance(voices_by_provider, dict)
        else []
    )
    tts_enabled = runtime.config.providers.tts not in {"", "none"}
    workspace_ok = bool(setup.get("workspace_exists")) or not bool(
        setup.get("workspace_required")
    )
    raw_chat = setup.get("chat_provider")
    raw_execution = setup.get("execution")
    chat = dict(raw_chat) if isinstance(raw_chat, dict) else {}
    execution = dict(raw_execution) if isinstance(raw_execution, dict) else {}
    if bool(execution.get("required")) and runtime.config.agent.auth_mode == "account":
        account_auth = dict(cli_catalog.account_auth(runtime.config.agent.cli_id))
    else:
        account_auth = {
            "cli_id": runtime.config.agent.cli_id,
            "phase": "not_required",
            "authenticated": bool(execution.get("configured")),
            "active": False,
            "verification_url": "",
            "user_code": "",
            "message": "",
            "error": "",
            "reason_code": "",
            "dedicated_home": "",
        }
    execution_required = bool(execution.get("required"))
    cli_ok = bool(selected_cli.get("installed")) if execution_required else True
    execution_ok = (
        bool(execution.get("configured")) and bool(account_auth.get("authenticated"))
        if execution_required
        else True
    )
    missing_checks: list[str] = []
    if not bool(chat.get("configured")):
        missing_checks.append("chat")
    elif not bool(chat.get("verified")):
        missing_checks.append("chat_verification")
    if not cli_ok:
        missing_checks.append("cli")
    if not execution_ok:
        missing_checks.append("execution")
    if not workspace_ok:
        missing_checks.append("workspace")
    raw_agent = settings.get("agent")
    agent_settings = raw_agent if isinstance(raw_agent, dict) else {}
    raw_permission_options = agent_settings.get("permission_options")
    permission_options = (
        raw_permission_options if isinstance(raw_permission_options, list) else []
    )
    permission_label = next(
        (
            str(option.get("label") or "")
            for option in permission_options
            if isinstance(option, dict)
            and option.get("value") == runtime.config.agent.permission_mode
        ),
        "",
    )
    raw_provider_labels = settings.get("providerLabels")
    provider_labels = (
        raw_provider_labels if isinstance(raw_provider_labels, dict) else {}
    )
    return {
        "ready": not missing_checks,
        "missing_checks": missing_checks,
        "chat": chat,
        "execution": execution,
        "account_auth": account_auth,
        "workspace": setup.get("workspace", {}),
        "workspace_ok": workspace_ok,
        "selected_cli": selected_cli,
        "permission_mode": runtime.config.agent.permission_mode,
        "permission_label": permission_label,
        "audio_device_count": len(actual_audio_devices),
        "selected_audio_device": runtime.config.audio.input_device_id or "auto",
        "tts_provider": runtime.config.providers.tts,
        "tts_provider_label": str(
            provider_labels.get(runtime.config.providers.tts)
            or runtime.config.providers.tts
        ),
        "tts_voice": runtime.config.providers.tts_voice,
        "tts_voice_count": (
            len(current_voices)
            if tts_enabled and isinstance(current_voices, list)
            else 0
        ),
        "stt_provider": runtime.config.providers.stt,
    }


def settings_voice_options(
    catalog: dict[str, list[dict[str, str]]],
    *,
    tr: Translator,
    current_tts: str,
    configured_voice: str,
) -> dict[str, list[dict[str, str]]]:
    options: dict[str, list[dict[str, str]]] = {}
    preferred_locale = tr.normalized_language()
    for provider_id in ("none", "edge", "sapi"):
        localized: list[dict[str, str]] = []
        raw_items = list(catalog.get(provider_id, []))
        if provider_id == "edge":
            raw_items.sort(
                key=lambda item: (
                    0
                    if str(item.get("locale") or "") == preferred_locale
                    else 1
                )
            )
        for raw in raw_items:
            value = str(raw.get("value") or "")
            kind = str(raw.get("kind") or "")
            name_key = str(raw.get("name_key") or "")
            if kind == "system_default":
                label = tr.t("settings.voice_option.system_default")
            elif kind == "edge_voice":
                name = tr.t(f"settings.voice_name.{name_key}")
                gender = tr.t(
                    f"settings.voice_gender.{str(raw.get('gender') or '')}"
                )
                label = tr.t(
                    "settings.voice_option.edge",
                    name=name,
                    gender=gender,
                    voice_id=value,
                )
            else:
                label = name_key or value
            localized.append({"label": label, "value": value})
        options[provider_id] = localized
    configured = configured_voice.strip()
    current = options.setdefault(current_tts, [])
    if configured and all(item.get("value") != configured for item in current):
        current.append(
            {
                "label": tr.t(
                    "settings.voice_option.configured",
                    voice=configured,
                ),
                "value": configured,
            }
        )
    return options
