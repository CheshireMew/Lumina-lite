from __future__ import annotations

import logging
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.avatar.sprite_player import SpritePlayer
from lumina_lite.companion.agent_control import normalize_agent_mode
from lumina_lite.companion.background_agent import BackgroundAgentCoordinator
from lumina_lite.companion.runtime_memory import RuntimeMemoryController
from lumina_lite.companion.runtime_service_graph import (
    RuntimeServiceGraph,
    describe_service_graph_changes,
    prepare_service_graph_update,
)
from lumina_lite.companion.speech_runtime import SpeechRuntime
from lumina_lite.config.exceptions import ConfigMutationBlockedError
from lumina_lite.config.service import ConfigService
from lumina_lite.contracts.events import EventBus, EventType
from lumina_lite.diagnostics import append_config_audit

logger = logging.getLogger("lumina_lite.runtime.config")


class RuntimeConfigCoordinator:
    """Atomically updates configuration and the runtime services derived from it."""

    def __init__(
        self,
        *,
        config_service: ConfigService,
        events: EventBus,
        services: Callable[[], RuntimeServiceGraph],
        replace_services: Callable[[RuntimeServiceGraph], None],
        avatar: AvatarDirector,
        speech: SpeechRuntime,
        runtime_memory: RuntimeMemoryController,
        background_agent: BackgroundAgentCoordinator,
        service_graph_lock: Any,
        turn_lock: Any,
        stop_llm: Callable[[], None],
        cancel_stt_model_preparation: Callable[[], None],
        cancel_agent_account_login: Callable[[], None],
    ) -> None:
        self._config_service = config_service
        self._events = events
        self._services = services
        self._replace_services = replace_services
        self._avatar = avatar
        self._speech = speech
        self._runtime_memory = runtime_memory
        self._background_agent = background_agent
        self._service_graph_lock = service_graph_lock
        self._turn_lock = turn_lock
        self._stop_llm = stop_llm
        self._cancel_stt_model_preparation = cancel_stt_model_preparation
        self._cancel_agent_account_login = cancel_agent_account_login
        self._mutation_lock = threading.Lock()

    def apply(self, patch: dict[str, object], *, persist: bool) -> Path | None:
        with self._mutation_lock:
            return self._apply_serialized(patch, persist=persist)

    def _apply_serialized(
        self,
        patch: dict[str, object],
        *,
        persist: bool,
    ) -> Path | None:
        previous = self._config_service.config
        next_config = self._config_service.prepare_update(patch)
        if next_config.app.data_dir != previous.app.data_dir:
            raise ValueError(
                "app.data_dir is a startup boundary and cannot change while Lumina is running."
            )

        changes = describe_service_graph_changes(previous, next_config)
        turn_lock_acquired = False
        prepared_task_manager: Any | None = None
        retired_task_manager: Any | None = None
        task_manager_swapped = False
        if changes.requires_foreground_idle:
            turn_lock_acquired = self._turn_lock.acquire(blocking=False)
            if not turn_lock_acquired:
                raise ConfigMutationBlockedError(
                    "foreground_turn_active",
                    "Settings that affect the active runtime cannot be changed "
                    "while a turn is running.",
                )
        try:
            curation_paused = False
            with self._service_graph_lock:
                if changes.requires_background_idle and (
                    self._background_agent.active_snapshots()
                    or not self._background_agent.can_reconfigure()
                ):
                    raise ConfigMutationBlockedError(
                        "background_task_active",
                        "Runtime services cannot change while a background task is active.",
                    )
                if changes.stt and self._speech.stt_session_active():
                    raise ConfigMutationBlockedError(
                        "voice_input_active",
                        "Speech recognition settings cannot be changed while a "
                        "voice input session is active.",
                    )
                previous_services = self._services()
                next_services, changes = prepare_service_graph_update(
                    previous_services,
                    previous=previous,
                    next_config=next_config,
                    events=self._events,
                    changes=changes,
                )
                if changes.agent_execution:
                    prepared_task_manager = self._background_agent.prepare_task_manager(
                        next_services.agent_runtime
                    )

                self._config_service.commit(next_config, persist=persist)
                try:
                    if changes.stops_llm:
                        self._stop_llm()
                    if changes.pauses_curation:
                        self._runtime_memory.pause_curation_for_service_change()
                        curation_paused = True
                    if changes.stt:
                        self._cancel_stt_model_preparation()
                        self._speech.stop_stt_for_provider_replacement()
                    if changes.tts:
                        self._speech.stop_tts_for_provider_replacement()
                    if changes.agent_execution:
                        self._cancel_agent_account_login()
                        previous_services.agent_runtime.cancel()

                    self._replace_services(next_services)
                    if prepared_task_manager is not None:
                        retired_task_manager = self._background_agent.replace_task_manager(
                            prepared_task_manager
                        )
                        task_manager_swapped = True
                    if changes.provider_registry:
                        self._speech.replace_providers(next_services.providers)
                    if changes.avatar:
                        next_avatar_manifest = next_services.avatar.manifest
                        if next_avatar_manifest is None:
                            raise RuntimeError(
                                "A configured avatar must have a manifest."
                            )
                        self._avatar.set_sprite_player(
                            SpritePlayer(next_avatar_manifest)
                        )
                    if changes.avatar or changes.display_name:
                        self._avatar.set_display_name(
                            next_config.companion.display_name
                        )
                        self._avatar.set_state("idle")
                except Exception as service_error:
                    if task_manager_swapped and retired_task_manager is not None:
                        failed_manager = self._background_agent.replace_task_manager(
                            retired_task_manager
                        )
                        self._background_agent.dispose_task_manager(failed_manager)
                        task_manager_swapped = False
                    self._replace_services(previous_services)
                    self._speech.replace_providers(
                        previous_services.providers
                    )
                    rollback_error: Exception | None = None
                    try:
                        self._config_service.restore(
                            previous,
                            persist=persist,
                        )
                    except Exception as exc:
                        rollback_error = exc
                    if rollback_error is not None:
                        raise RuntimeError(
                            "Runtime service change failed and the persisted "
                            "configuration could not be rolled back; the "
                            "in-memory runtime configuration was restored. "
                            f"service_error={service_error}; "
                            f"rollback_error={rollback_error}"
                        ) from rollback_error
                    raise
                finally:
                    if curation_paused:
                        self._runtime_memory.finish_service_change()
        except Exception:
            if prepared_task_manager is not None and not task_manager_swapped:
                current_manager = (
                    retired_task_manager
                    if retired_task_manager is prepared_task_manager
                    else prepared_task_manager
                )
                self._background_agent.dispose_task_manager(current_manager)
            raise
        finally:
            if turn_lock_acquired:
                self._turn_lock.release()

        if retired_task_manager is not None:
            self._background_agent.dispose_task_manager(retired_task_manager)

        try:
            audit = append_config_audit(
                data_dir=next_config.app.data_dir,
                config_path=self._config_service.path,
                before=previous,
                after=next_config,
                persisted=persist,
            )
        except OSError:
            logger.exception(
                "Failed to append config audit after a successful config commit"
            )
            audit = {"audit_path": "", "audit_written": False}
        self._events.publish(
            EventType.CONFIG_CHANGED,
            {
                "sections": sorted(str(key) for key in patch),
                "path": str(self._config_service.path or ""),
                **audit,
            },
        )
        return self._config_service.path

    def update_agent_settings(
        self,
        *,
        mode: str | None,
        workspace_root: str | Path | None,
        cli_id: str | None,
        auth_mode: str | None,
        permission_mode: str | None,
    ) -> None:
        current = self._config_service.config.agent
        next_agent = replace(
            current,
            mode=normalize_agent_mode(mode if mode is not None else current.mode),
            workspace_root=(
                Path(workspace_root)
                if workspace_root is not None
                else current.workspace_root
            ),
            cli_id=cli_id if cli_id is not None else current.cli_id,
            auth_mode=auth_mode if auth_mode is not None else current.auth_mode,
            permission_mode=(
                permission_mode
                if permission_mode is not None
                else current.permission_mode
            ),
        )
        self.apply({"agent": next_agent.__dict__}, persist=False)
