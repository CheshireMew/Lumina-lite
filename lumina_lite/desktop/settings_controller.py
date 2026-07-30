from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.config.models import AppConfig
from lumina_lite.desktop.cli_catalog_service import CliCatalogService
from lumina_lite.desktop.connection_service import ConnectionService
from lumina_lite.desktop.i18n import Translator
from lumina_lite.desktop.settings_presentation import (
    build_settings_snapshot,
    build_setup_diagnostic_snapshot,
)
from lumina_lite.providers.stt.audio_capture import list_input_devices
from lumina_lite.providers.tts.voice_catalog import (
    default_edge_tts_voice,
    tts_voice_catalog,
)

logger = logging.getLogger("lumina_lite.desktop.settings")

INTEGER_FIELDS: dict[str, tuple[str, ...]] = {
    "memory": ("recent_turn_limit",),
    "audio": ("frame_duration_ms", "vad_aggressiveness", "min_speech_frames"),
}
FLOAT_FIELDS: dict[str, tuple[str, ...]] = {
    "audio": ("speech_start_threshold", "speech_end_threshold"),
    "agent": ("command_timeout_seconds",),
}


@dataclass(frozen=True, slots=True)
class SettingsSaveResult:
    path: str
    previous_language: str
    sections: frozenset[str]


class SettingsRuntime(Protocol):
    @property
    def config(self) -> AppConfig:
        ...

    def setup_snapshot(self) -> dict[str, object]:
        ...

    def role_state_snapshot(self) -> dict[str, object]:
        ...

    def apply_config_patch(
        self, patch: dict[str, object], *, persist: bool = True
    ) -> object:
        ...

    def clear_config_recovery_status(self) -> None:
        ...

    def agent_account_status(self) -> AgentAccountStatus:
        ...


class DesktopSettingsController:
    """Owns settings data, connection profiles, and option catalogs."""

    def __init__(
        self,
        *,
        runtime: SettingsRuntime,
        translator: Callable[[], Translator],
        start_task: Callable[[str, Any, Any], None],
        is_task_running: Callable[[str], bool],
        emit_options_changed: Callable[[], None],
    ) -> None:
        self._runtime = runtime
        self._translator = translator
        self._start_task = start_task
        self._is_task_running = is_task_running
        self._emit_options_changed = emit_options_changed
        self._cli_catalog = CliCatalogService()
        self._connections = ConnectionService(runtime, self._cli_catalog)
        self._audio_devices: list[Any] = []
        self._tts_voice_options: dict[str, list[dict[str, str]]] = {}
        self._cli_refresh_pending = False
        self._shutdown_requested = False

    def load_catalogs(self) -> None:
        if self._shutdown_requested:
            return
        if not self._is_task_running("device-catalogs"):
            self._start_task(
                "device-catalogs",
                self._load_device_catalogs,
                self._finish_device_catalogs,
            )
        self.refresh_cli_catalogs()

    def settings_snapshot(self) -> dict[str, object]:
        settings = self._base_settings_snapshot()
        settings["setupStatus"] = build_setup_diagnostic_snapshot(
            self._runtime,
            self._cli_catalog,
            self._connections,
            settings,
        )
        return settings

    def _base_settings_snapshot(self) -> dict[str, object]:
        return build_settings_snapshot(
            self._runtime,
            self._translator(),
            audio_devices=self._audio_devices,
            tts_voice_catalog=self._tts_voice_options,
        )

    def setup_diagnostic_snapshot(self) -> dict[str, object]:
        settings = self._base_settings_snapshot()
        return build_setup_diagnostic_snapshot(
            self._runtime,
            self._cli_catalog,
            self._connections,
            settings,
        )

    def provider_snapshot(self) -> dict[str, object]:
        return self._connections.snapshot()

    def agent_account_snapshot(self) -> dict[str, object]:
        return self._cli_catalog.account_auth(self._runtime.config.agent.cli_id)

    def apply_agent_account_status(
        self,
        status: AgentAccountStatus,
    ) -> dict[str, object]:
        snapshot = self._cli_catalog.apply_account_status(status)
        self._emit_options_changed()
        return snapshot

    def save_provider(self, raw_profile: dict[str, object], *, default_name: str) -> str:
        return self._connections.save_provider(raw_profile, default_name=default_name)

    def delete_provider(self, profile_id: str) -> bool:
        return self._connections.delete_provider(profile_id)

    def install_cli(
        self,
        cli_id: str,
        *,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, object]:
        return self._connections.install_cli(
            cli_id,
            cancel_event=cancel_event,
        )

    def save(self, values: dict[str, object]) -> SettingsSaveResult:
        previous_language = self._runtime.config.app.language
        patch: dict[str, object] = {}
        for section in (
            "app",
            "desktop",
            "companion",
            "ai",
            "memory",
            "providers",
            "audio",
            "agent",
        ):
            value = values.get(section)
            if isinstance(value, dict):
                patch[section] = dict(value)
        normalized = normalize_settings_patch(patch)
        normalized = apply_language_voice_default(
            normalized,
            self._runtime.config,
        )
        path = self._runtime.apply_config_patch(normalized, persist=True)
        if self._runtime.config.config_recovery.recovered:
            self._runtime.clear_config_recovery_status()
        return SettingsSaveResult(
            path=str(path or ""),
            previous_language=previous_language,
            sections=frozenset(normalized),
        )

    def refresh_cli_catalogs(self, *, force: bool = False) -> bool:
        if self._shutdown_requested:
            return False
        if self._is_task_running("cli-catalogs"):
            self._cli_refresh_pending = self._cli_refresh_pending or force
            return False
        selected_cli_id = self._runtime.config.agent.cli_id
        self._cli_catalog.begin_probe(selected_cli_id)
        self._emit_options_changed()
        self._start_task(
            "cli-catalogs",
            lambda: self._probe_cli_catalogs(selected_cli_id),
            self._finish_cli_catalogs,
        )
        return True

    def request_shutdown(self) -> None:
        self._shutdown_requested = True
        self._cli_refresh_pending = False

    @staticmethod
    def _load_device_catalogs() -> dict[str, object]:
        try:
            audio_devices = list_input_devices()
        except Exception:
            logger.exception("AUDIO DEVICE ENUMERATION FAILED")
            audio_devices = []
        return {
            "audio_devices": audio_devices,
            "tts_voices": {
                provider_id: tts_voice_catalog(provider_id)
                for provider_id in ("none", "edge", "sapi")
            },
        }

    def _finish_device_catalogs(self, result: object) -> None:
        if self._shutdown_requested or not isinstance(result, dict):
            return
        audio_devices = result.get("audio_devices")
        voices = result.get("tts_voices")
        self._audio_devices = audio_devices if isinstance(audio_devices, list) else []
        self._tts_voice_options = voices if isinstance(voices, dict) else {}
        self._emit_options_changed()

    def _finish_cli_catalogs(self, result: object) -> None:
        if self._shutdown_requested or not isinstance(result, dict):
            return
        self._cli_catalog.apply_probe(result)
        status = result.get("account_status")
        if isinstance(status, AgentAccountStatus):
            self._cli_catalog.apply_account_status(status)
        self._emit_options_changed()
        if self._cli_refresh_pending:
            self._cli_refresh_pending = False
            self.refresh_cli_catalogs(force=True)

    def _probe_cli_catalogs(self, cli_id: str) -> dict[str, object]:
        result = self._cli_catalog.probe()
        try:
            status = self._runtime.agent_account_status()
        except Exception as exc:
            logger.exception("AGENT ACCOUNT STATUS PROBE FAILED")
            status = AgentAccountStatus(
                cli_id=cli_id,
                phase="error",
                error=str(exc),
                reason_code="account_status_probe_failed",
            )
        result["account_status"] = status
        return result


def normalize_settings_patch(patch: dict[str, object]) -> dict[str, object]:
    normalized: dict[str, object] = {}
    for section, raw_value in patch.items():
        if not isinstance(raw_value, dict):
            normalized[section] = raw_value
            continue
        values = dict(raw_value)
        for field in INTEGER_FIELDS.get(section, ()):
            if field in values:
                values[field] = int(values[field])
        for field in FLOAT_FIELDS.get(section, ()):
            if field in values:
                values[field] = float(values[field])
        normalized[section] = values
    return normalized


def apply_language_voice_default(
    patch: dict[str, object],
    current: AppConfig,
) -> dict[str, object]:
    app = patch.get("app")
    if not isinstance(app, dict):
        return patch
    next_language = str(app.get("language") or current.app.language)
    if next_language == current.app.language:
        return patch
    providers = patch.get("providers")
    raw_providers = dict(providers) if isinstance(providers, dict) else {}
    next_tts = str(raw_providers.get("tts") or current.providers.tts)
    next_voice = str(
        raw_providers.get("tts_voice") or current.providers.tts_voice
    )
    if (
        next_tts != "edge"
        or next_voice != default_edge_tts_voice(current.app.language)
    ):
        return patch
    updated = dict(patch)
    raw_providers["tts_voice"] = default_edge_tts_voice(next_language)
    updated["providers"] = raw_providers
    return updated
