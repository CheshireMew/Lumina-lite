from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Protocol, runtime_checkable
from uuid import uuid4

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.avatar.importer import AvatarPackageImporter
from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.companion.agent_task_store import AgentTaskStore, same_workspace
from lumina_lite.companion.background_agent import BackgroundAgentCoordinator
from lumina_lite.companion.continuity_runtime import ContinuityRuntimeController
from lumina_lite.companion.conversation_publisher import ConversationPublisher
from lumina_lite.companion.foreground_turn import ForegroundTurnCoordinator
from lumina_lite.companion.foreground_turn_session import ForegroundTurnSession
from lumina_lite.companion.role.models import CharacterState
from lumina_lite.companion.runtime_config_coordinator import RuntimeConfigCoordinator
from lumina_lite.companion.runtime_contracts import (
    CapabilitySnapshot,
    ConfigMutationStatusSnapshot,
    RuntimeDiagnosticSnapshot,
    SetupSnapshot,
)
from lumina_lite.companion.runtime_memory import RuntimeMemoryController
from lumina_lite.companion.runtime_service_graph import (
    RuntimeServiceGraph,
)
from lumina_lite.companion.runtime_setup import build_setup_snapshot
from lumina_lite.companion.speech_runtime import SpeechRuntime
from lumina_lite.companion.task_page import AgentTaskPage
from lumina_lite.companion.user_message import (
    USER_MESSAGE_CHARACTER_LIMIT as USER_MESSAGE_CHARACTER_LIMIT,
)
from lumina_lite.config.chat_availability import (
    ChatAvailabilitySnapshot,
    test_provider_enabled,
)
from lumina_lite.config.cli_catalog import cli_definitions
from lumina_lite.config.models import AppConfig
from lumina_lite.config.service import ConfigService
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.events import (
    EventBus,
    EventType,
    TurnStatusMessageCode,
    publish_runtime_error,
)
from lumina_lite.contracts.speech import ModelPreparationStatus
from lumina_lite.data_portability import DataPortabilityService
from lumina_lite.diagnostics import log_runtime_event
from lumina_lite.observability import (
    current_observability_context,
    new_trace_id,
    observability_scope,
)
from lumina_lite.providers.llm_scheduler import LLMRequestClass
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport

logger = logging.getLogger("lumina_lite.runtime")


@runtime_checkable
class _SttModelStatusPort(Protocol):
    def model_preparation_status(self) -> ModelPreparationStatus: ...


@runtime_checkable
class _SttModelPreparationPort(Protocol):
    def prepare_model(
        self,
        on_status: Callable[[ModelPreparationStatus], None] | None = None,
    ) -> ModelPreparationStatus: ...


@runtime_checkable
class _SttModelCancellationPort(Protocol):
    def cancel_model_preparation(self) -> None: ...

class CompanionRuntime:
    def __init__(
        self,
        *,
        config_service: ConfigService,
        event_bus: EventBus,
        service_graph: RuntimeServiceGraph,
        avatar_director: AvatarDirector,
    ) -> None:
        self._config_service = config_service
        config = config_service.config
        self._events = event_bus
        self._events.subscribe(log_runtime_event)
        self._avatar = avatar_director
        self._avatar.set_display_name(config.companion.display_name)
        self._services = service_graph
        self._services.memory.recover_incomplete_turns_at_startup()
        self._session_id = f"session_{uuid4().hex[:12]}"
        self._turn_lock = threading.RLock()
        self._turn_active = threading.Event()
        self._service_graph_lock = threading.RLock()
        self._turn_cancellation_lock = threading.Lock()
        self._turn_cancellation_generation = 0
        self._shutdown_event = threading.Event()
        self._shutdown_lock = threading.Lock()
        self._shutdown_prepared = False
        self._config_recovery_notice_emitted = False
        self._storage_notices_emitted = False
        self._background_agent: BackgroundAgentCoordinator
        self._speech = SpeechRuntime(
            providers=self._services.providers,
            events=event_bus,
            avatar=avatar_director,
            session_id=self._session_id,
            shutdown_event=self._shutdown_event,
            service_graph_lock=self._service_graph_lock,
        )
        self._runtime_memory = RuntimeMemoryController(
            services=lambda: self._services,
            context_factory=self._context,
            shutdown_event=self._shutdown_event,
            session_id=self._session_id,
            turn_lock=self._turn_lock,
            service_graph_lock=self._service_graph_lock,
            cancel_curation_llm=lambda: self._services.providers.llm_scheduler.cancel(
                LLMRequestClass.CURATION
            ),
            foreground_turn_active=self._turn_active.is_set,
            background_tasks_active=lambda: bool(
                self._background_agent.active_snapshots()
            ),
            task_resume_hint=lambda: self._background_agent.session_resume_hint(),
        )
        self._conversation = ConversationPublisher(
            events=event_bus,
            services=lambda: self._services,
            avatar=avatar_director,
            schedule_conversation_curation=self._runtime_memory.schedule_curation,
        )
        self._background_agent = BackgroundAgentCoordinator(
            events=event_bus,
            services=lambda: self._services,
            speech=self._speech,
            avatar=avatar_director,
            session_id=self._session_id,
            shutdown_event=self._shutdown_event,
            context_factory=self._context,
            schedule_conversation_curation=self._runtime_memory.schedule_curation,
            conversation=self._conversation,
            task_store=AgentTaskStore(config.app.data_dir / "tasks"),
        )
        self._config_updates = RuntimeConfigCoordinator(
            config_service=config_service,
            events=event_bus,
            services=lambda: self._services,
            replace_services=self._replace_service_graph,
            avatar=avatar_director,
            speech=self._speech,
            runtime_memory=self._runtime_memory,
            background_agent=self._background_agent,
            service_graph_lock=self._service_graph_lock,
            turn_lock=self._turn_lock,
            stop_llm=self._stop_all_llm,
            cancel_stt_model_preparation=self.cancel_stt_model_preparation,
            cancel_agent_account_login=self.cancel_agent_account_login,
        )
        self._foreground_turn = ForegroundTurnCoordinator(
            events=event_bus,
            services=lambda: self._services,
            config=lambda: self.config,
            update_agent_settings=self.update_agent_settings,
            speech=self._speech,
            background_agent=self._background_agent,
            conversation=self._conversation,
            turn_cancelled=self._turn_cancelled,
        )
        self._foreground_session = ForegroundTurnSession(
            events=event_bus,
            services=lambda: self._services,
            config=lambda: self.config,
            context_factory=self._context,
            chat_availability=self.chat_availability_snapshot,
            shutting_down=self._is_shutting_down,
            turn_lock=self._turn_lock,
            turn_active=self._turn_active,
            runtime_memory=self._runtime_memory,
            turn_runner=self._foreground_turn,
            avatar=avatar_director,
            session_id=self._session_id,
            cancellation_token=self.turn_cancellation_token,
            turn_cancelled=self._turn_cancelled,
        )
        self._continuity = ContinuityRuntimeController(
            services=lambda: self._services,
            events=event_bus,
            avatar=avatar_director,
            context_factory=self._context,
            queue_speech=lambda text, style: self._speech.queue_speech(
                text,
                self._speech.current_tts_generation(),
                style,
            ),
            turn_active=self._turn_active.is_set,
            shutdown_event=self._shutdown_event,
            session_id=self._session_id,
        )

    def start(self) -> None:
        recovered_turn_ids = self._services.memory.recovered_turn_ids
        self._events.publish(
            EventType.RUNTIME_READY,
            {
                "session_id": self._session_id,
                "recovered_turn_count": len(recovered_turn_ids),
                "recovered_turn_ids": list(recovered_turn_ids),
            },
        )
        self._events.publish(EventType.SETUP_CHECK_COMPLETED, self.setup_snapshot())
        self._publish_storage_notices_if_needed()
        self._publish_config_recovery_notice_if_needed()
        self._avatar.set_state("idle")
        self._continuity.start()

    def submit_user_text(
        self,
        text: str,
        *,
        cancellation_token: int | None = None,
        parent_trace_id: str = "",
        submission_id: str = "",
    ) -> None:
        self._foreground_session.submit(
            text,
            cancellation_token=cancellation_token,
            parent_trace_id=parent_trace_id,
            submission_id=submission_id,
        )

    def interrupt(self) -> None:
        self._cancel_turns()
        self._cancel_foreground_llm()
        self._speech.invalidate_tts()
        self._events.publish(
            EventType.TURN_STATUS,
            {
                "status": "idle",
                "message_code": TurnStatusMessageCode.INTERRUPTED.value,
            },
        )
        self._avatar.set_state("idle")

    def cancel_audio(self) -> None:
        self._speech.cancel_audio()

    def cancel_stt(self) -> None:
        self._speech.cancel_stt()

    def turn_active(self) -> bool:
        return self._turn_active.is_set()

    def turn_cancellation_token(self) -> int:
        with self._turn_cancellation_lock:
            return self._turn_cancellation_generation

    def _cancel_turns(self) -> int:
        with self._turn_cancellation_lock:
            self._turn_cancellation_generation += 1
            return self._turn_cancellation_generation

    def _turn_cancelled(self, cancellation_token: int) -> bool:
        with self._turn_cancellation_lock:
            return cancellation_token != self._turn_cancellation_generation

    def _cancel_foreground_llm(self) -> None:
        with self._service_graph_lock:
            self._services.providers.llm_scheduler.cancel(
                LLMRequestClass.FOREGROUND
            )

    def _stop_all_llm(self) -> None:
        with self._service_graph_lock:
            self._services.providers.llm.stop()

    def _is_shutting_down(self) -> bool:
        with self._shutdown_lock:
            return self._shutdown_prepared or self._shutdown_event.is_set()

    def request_shutdown(self) -> None:
        with self._shutdown_lock:
            first_request = not self._shutdown_event.is_set()
            self._shutdown_event.set()
        if not first_request:
            return
        self._cancel_turns()
        self._stop_all_llm()
        self.cancel_stt_model_preparation()
        self.cancel_agent_account_login()
        self._continuity.request_shutdown()
        self._background_agent.request_shutdown()
        with self._service_graph_lock:
            self._services.agent_runtime.cancel()
        self._speech.request_shutdown()
        self._runtime_memory.request_shutdown()

    def prepare_for_shutdown(self) -> None:
        """Stop user work before persisted GUI mutations are drained."""

        with self._shutdown_lock:
            if self._shutdown_prepared or self._shutdown_event.is_set():
                return
            self._shutdown_prepared = True
        self._cancel_turns()
        self._stop_all_llm()
        self.cancel_stt_model_preparation()
        self.cancel_agent_account_login()
        self._continuity.request_shutdown()
        self._background_agent.request_shutdown()
        with self._service_graph_lock:
            self._services.agent_runtime.cancel()
        self._speech.cancel_audio()

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        continuity_report = self._continuity.wait_for_shutdown(deadline)
        agent_report = self._background_agent.wait_for_shutdown(deadline)
        speech_report = self._speech.wait_for_shutdown(deadline)
        curation_report = self._runtime_memory.wait_for_shutdown(deadline)
        return ShutdownReport.combine(
            agent_report,
            speech_report,
            curation_report,
            continuity_report,
        )

    def _context(self) -> CompanionContext:
        companion = self.config.companion
        observability = current_observability_context()
        return CompanionContext(
            user_id=companion.user_id,
            user_name=companion.user_name,
            avatar_id=(
                self._services.avatar.active_avatar_id
                or companion.avatar_id
            ),
            session_id=self._session_id,
            turn_id=observability.turn_id,
            trace_id=observability.trace_id,
            parent_trace_id=observability.parent_trace_id,
            workspace_root=str(self.config.agent.workspace_root),
        )

    @property
    def config(self) -> AppConfig:
        with self._service_graph_lock:
            return self._config_service.config

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def config_path(self) -> Path | None:
        return self._config_service.path

    def diagnostic_snapshot(self) -> RuntimeDiagnosticSnapshot:
        with self._service_graph_lock:
            services = self._services
            storage_corruption: dict[str, list[dict[str, object]]] = {
                source: [dict(item) for item in issues]
                for source, issues in services.memory.storage_corruption_status().items()
            }
            storage_corruption["role_state"] = [
                dict(item)
                for item in services.role_harness.state_store.corruption_status()
            ]
            storage_corruption["conversation_curation_state"] = [
                dict(item)
                for item in services.conversation_curator.storage_corruption_status()
            ]
            memory_counts = services.memory.memory_item_counts()
            return {
                "session_id": self._session_id,
                "turn_count": self._foreground_session.turn_count,
                "turn_active": self._turn_active.is_set(),
                "stt_session_active": self.stt_session_active(),
                "active_agent_tasks": self._background_agent.active_snapshots(),
                "agent_task_storage": self._background_agent.storage_diagnostics(),
                "capabilities": self.capability_snapshot(),
                "setup": self.setup_snapshot(),
                "memory": {
                    "active_items": memory_counts["active"],
                    "pending_items": memory_counts["pending"],
                    "audit_records": services.memory.memory_audit_count(),
                    "storage_corruption": storage_corruption,
                },
            }

    def memory_snapshot(self) -> dict[str, str]:
        return self._runtime_memory.memory_snapshot()

    def conversation_curation_recovery(self) -> dict[str, object]:
        return self._runtime_memory.conversation_curation_recovery()

    def reset_conversation_curation_state(self) -> str:
        return self._runtime_memory.reset_conversation_curation_state()

    def recent_history(
        self,
        limit: int = 50,
        *,
        before: str | None = None,
    ) -> list[dict[str, object]]:
        return self._runtime_memory.recent_history(limit, before=before)

    def search_history(
        self,
        query: str,
        *,
        limit: int = 50,
        filters: dict[str, str] | None = None,
    ) -> list[dict[str, object]]:
        return self._runtime_memory.search_history(
            query,
            limit=limit,
            filters=filters,
        )

    def history_dates(self) -> list[str]:
        return self._runtime_memory.history_dates()

    def history_for_date(
        self,
        day: str,
        *,
        limit: int,
        before: str | None = None,
    ) -> dict[str, object]:
        return self._runtime_memory.history_for_date(
            day,
            limit=limit,
            before=before,
        )

    def history_archive_directory(self) -> str:
        return self._runtime_memory.history_archive_directory()

    def clear_conversation_history(self) -> int:
        return self._runtime_memory.clear_conversation_history()

    def memory_items_page(
        self,
        *,
        status: str = "",
        category: str = "",
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, object]:
        return self._runtime_memory.memory_items_page(
            status=status,
            category=category,
            page=page,
            page_size=page_size,
        )

    def _publish_config_recovery_notice_if_needed(self) -> None:
        if self._config_recovery_notice_emitted:
            return
        recovery = self.config.config_recovery
        if not recovery.recovered:
            return
        self._config_recovery_notice_emitted = True
        self._events.publish(
            EventType.CONFIG_RECOVERY_NOTICE,
            {
                "session_id": self._session_id,
                "reason": recovery.reason,
                "source_path": recovery.source_path,
                "invalid_fields": list(recovery.invalid_fields),
            },
        )

    def _publish_storage_notices_if_needed(self) -> None:
        if self._storage_notices_emitted:
            return
        self._storage_notices_emitted = True
        self._background_agent.publish_storage_notice()
        issues = self._services.conversation_curator.storage_corruption_status()
        if not issues:
            return
        files = sorted(
            {
                Path(str(item.get("path") or "")).name
                for item in issues
                if str(item.get("path") or "")
            }
        )
        publish_runtime_error(
            self._events,
            kind="conversation_curation_state_corrupt",
            scope="conversation_curation",
            operation_id="startup_recovery",
            message=(
                "对话整理进度记录已损坏。原文件已保留；显式重置前，"
                "后台整理不会运行，也不会重放旧对话。"
            ),
            details={"files": files, "count": len(issues)},
        )

    def create_memory_item(
        self,
        *,
        category: str,
        content: str,
        scope_kind: str = "global",
    ) -> str:
        return self._runtime_memory.create_memory_item(
            category=category,
            content=content,
            scope_kind=scope_kind,
        )

    def archive_memory_item(self, memory_id: str) -> bool:
        return self._runtime_memory.archive_memory_item(memory_id)

    def confirm_memory_item(self, memory_id: str) -> bool:
        return self._runtime_memory.confirm_memory_item(memory_id)

    def confirm_pending_memory_items(self) -> list[dict[str, object]]:
        return self._runtime_memory.confirm_pending_memory_items()

    def archive_pending_memory_items(self) -> list[dict[str, object]]:
        return self._runtime_memory.archive_pending_memory_items()

    def update_memory_item_content(
        self,
        memory_id: str,
        content: str,
        *,
        scope_kind: str | None = None,
    ) -> bool:
        return self._runtime_memory.update_memory_item_content(
            memory_id,
            content,
            scope_kind=scope_kind,
        )

    def rebuild_memory_index(self) -> int:
        return self._runtime_memory.rebuild_memory_index()

    def preview_avatar_import(self, source_dir: str) -> dict[str, object]:
        importer = AvatarPackageImporter(self.config.app.data_dir)
        return importer.inspect(source_dir).as_dict()

    def import_avatar_package(
        self,
        source_dir: str,
        affect_mapping: dict[str, str] | None = None,
    ) -> dict[str, object]:
        importer = AvatarPackageImporter(self.config.app.data_dir)
        result = importer.import_package(
            source_dir,
            affect_mapping=affect_mapping,
        ).as_dict()
        self._events.publish(EventType.AVATAR_PACKAGE_IMPORTED, result)
        return result

    def continuity_snapshot(self) -> dict[str, object]:
        with self._service_graph_lock:
            return self._services.continuity.snapshot()

    def update_continuity_settings(
        self,
        changes: dict[str, object],
    ) -> dict[str, object]:
        with self._service_graph_lock:
            settings = self._services.continuity.update_settings(**changes)
        self._events.publish(
            EventType.CONTINUITY_CHANGED,
            {"kind": "settings", "settings": settings.to_dict()},
        )
        return settings.to_dict()

    def create_commitment(
        self,
        *,
        title: str,
        notes: str = "",
        due_at: str = "",
        remind_at: str = "",
        recurrence: str = "none",
        kind: str = "task",
        source_turn_id: str = "",
        workspace_scope_key: str = "global",
    ) -> dict[str, object]:
        with self._service_graph_lock:
            item = self._services.continuity.create_commitment(
                title=title,
                notes=notes,
                due_at=due_at,
                remind_at=remind_at,
                recurrence=recurrence,  # type: ignore[arg-type]
                kind=kind,  # type: ignore[arg-type]
                source_turn_id=source_turn_id,
                workspace_scope_key=workspace_scope_key,
            )
        payload = item.to_dict()
        self._events.publish(
            EventType.CONTINUITY_CHANGED,
            {"kind": "commitment_created", "commitment": payload},
        )
        return payload

    def update_commitment(
        self,
        commitment_id: str,
        changes: dict[str, object],
    ) -> dict[str, object]:
        allowed = {"title", "notes", "due_at", "remind_at", "recurrence", "kind"}
        if set(changes) - allowed:
            raise ValueError("unknown_commitment_field")
        with self._service_graph_lock:
            item = self._services.continuity.update_commitment(
                commitment_id,
                **changes,  # type: ignore[arg-type]
            )
        payload = item.to_dict()
        self._events.publish(
            EventType.CONTINUITY_CHANGED,
            {"kind": "commitment_updated", "commitment": payload},
        )
        return payload

    def set_commitment_status(
        self,
        commitment_id: str,
        status: str,
    ) -> dict[str, object]:
        with self._service_graph_lock:
            item = self._services.continuity.set_commitment_status(
                commitment_id,
                status,  # type: ignore[arg-type]
            )
        payload = item.to_dict()
        self._events.publish(
            EventType.CONTINUITY_CHANGED,
            {"kind": "commitment_status", "commitment": payload},
        )
        return payload

    def set_continuity_review_status(
        self,
        review_id: str,
        status: str,
    ) -> dict[str, object]:
        with self._service_graph_lock:
            item = self._services.continuity.set_review_status(
                review_id,
                status,  # type: ignore[arg-type]
            )
        payload = item.to_dict()
        self._events.publish(
            EventType.CONTINUITY_CHANGED,
            {"kind": "review_status", "review": payload},
        )
        return payload

    def workspace_profiles_snapshot(self) -> dict[str, object]:
        with self._service_graph_lock:
            service = self._services.workspace_profiles
            config = self._config_service.config
            profiles = service.list_profiles(include_archived=True)
        active = service.find_matching(
            workspace_root=config.agent.workspace_root,
            cli_id=config.agent.cli_id,
            auth_mode=config.agent.auth_mode,
            permission_mode=config.agent.permission_mode,
            execution_profile_id=config.ai.execution_profile_id,
        )
        def recent_tasks(workspace_root: str) -> list[dict[str, object]]:
            page = self._background_agent.task_history(
                workspace_root=workspace_root,
                page=1,
                page_size=3,
            )
            raw_history = page.get("items")
            history = raw_history if isinstance(raw_history, list) else []
            selected = [
                {
                    "task_id": str(item.get("task_id") or ""),
                    "goal": str(item.get("goal") or ""),
                    "status": str(item.get("status") or ""),
                    "updated_at": str(item.get("updated_at") or item.get("created_at") or ""),
                }
                for item in history
                if isinstance(item, dict)
                and same_workspace(
                    str(item.get("workspace_root") or ""),
                    workspace_root,
                )
            ]
            return selected[:3]

        return {
            "active_profile_id": active.profile_id if active is not None else "",
            "profiles": [
                {
                    **item.to_dict(),
                    "active": active is not None and item.profile_id == active.profile_id,
                    "workspace_exists": Path(item.workspace_root).is_dir(),
                    "recent_tasks": recent_tasks(item.workspace_root),
                }
                for item in profiles
            ],
            "cli_options": [
                {
                    "label": definition.name,
                    "value": definition.cli_id,
                    "auth_modes": list(definition.auth_modes),
                    "permission_modes": [
                        item.mode for item in definition.permission_modes
                    ],
                }
                for definition in cli_definitions()
            ],
            "execution_profile_options": [
                {"label": profile.name, "value": profile.profile_id}
                for profile in config.ai.profiles
            ],
            "defaults": {
                "cli_id": config.agent.cli_id,
                "auth_mode": config.agent.auth_mode,
                "permission_mode": config.agent.permission_mode,
                "execution_profile_id": config.ai.execution_profile_id,
            },
        }

    def create_workspace_profile(
        self,
        values: dict[str, object],
    ) -> dict[str, object]:
        config = self.config
        with self._service_graph_lock:
            item = self._services.workspace_profiles.create(
                name=str(values.get("name") or ""),
                workspace_root=(
                    str(values.get("workspace_root") or "")
                    or config.agent.workspace_root
                ),
                cli_id=str(values.get("cli_id") or config.agent.cli_id),
                auth_mode=str(values.get("auth_mode") or config.agent.auth_mode),
                permission_mode=str(
                    values.get("permission_mode")
                    or config.agent.permission_mode
                ),
                execution_profile_id=str(
                    values.get("execution_profile_id")
                    if "execution_profile_id" in values
                    else config.ai.execution_profile_id
                ),
                description=str(values.get("description") or ""),
            )
            config = self._config_service.config
            if item.matches(
                workspace_root=config.agent.workspace_root,
                cli_id=config.agent.cli_id,
                auth_mode=config.agent.auth_mode,
                permission_mode=config.agent.permission_mode,
                execution_profile_id=config.ai.execution_profile_id,
            ):
                self._services.role_harness.set_workspace_profile_description(
                    item.description
                )
        payload = item.to_dict()
        self._events.publish(
            EventType.WORKSPACE_PROFILES_CHANGED,
            {"kind": "created", "profile": payload},
        )
        return payload

    def create_data_backup(
        self,
        destination: str = "",
        *,
        include_credentials: bool = False,
    ) -> dict[str, object]:
        if self._turn_active.is_set() or self._background_agent.active_snapshots():
            raise RuntimeError("data_backup_requires_idle_runtime")
        if not self._turn_lock.acquire(blocking=False):
            raise RuntimeError("data_backup_requires_idle_runtime")
        try:
            self._runtime_memory.pause_for_foreground_turn()
            service = self._data_portability_service()
            result = service.create_backup(
                destination=(destination or None),
                include_credentials=include_credentials,
            )
        finally:
            self._turn_lock.release()
            self._runtime_memory.schedule_curation()
        self._events.publish(EventType.DATA_BACKUP_CREATED, result)
        return result

    def preview_data_restore(self, backup_path: str) -> dict[str, object]:
        return self._data_portability_service().preview_restore(backup_path)

    def restore_data_backup(
        self,
        backup_path: str,
        *,
        expected_manifest_digest: str,
    ) -> dict[str, object]:
        if self._turn_active.is_set() or self._background_agent.active_snapshots():
            raise RuntimeError("data_restore_requires_idle_runtime")
        if not self._turn_lock.acquire(blocking=False):
            raise RuntimeError("data_restore_requires_idle_runtime")
        try:
            self.prepare_for_shutdown()
            self._runtime_memory.request_shutdown()
            self._speech.request_shutdown()
            result = self._data_portability_service().restore(
                backup_path,
                expected_manifest_digest=expected_manifest_digest,
            )
        finally:
            self._turn_lock.release()
        self._events.publish(EventType.DATA_RESTORE_COMPLETED, result)
        return result

    def _data_portability_service(self) -> DataPortabilityService:
        config = self.config
        return DataPortabilityService(
            data_root=config.app.data_dir,
            config_path=self.config_path,
            config=config,
        )

    def update_workspace_profile(
        self,
        profile_id: str,
        changes: dict[str, object],
    ) -> dict[str, object]:
        with self._service_graph_lock:
            item = self._services.workspace_profiles.update(
                profile_id,
                **changes,
            )
            config = self._config_service.config
            if item.matches(
                workspace_root=config.agent.workspace_root,
                cli_id=config.agent.cli_id,
                auth_mode=config.agent.auth_mode,
                permission_mode=config.agent.permission_mode,
                execution_profile_id=config.ai.execution_profile_id,
            ):
                self._services.role_harness.set_workspace_profile_description(
                    item.description
                )
        payload = item.to_dict()
        self._events.publish(
            EventType.WORKSPACE_PROFILES_CHANGED,
            {"kind": "updated", "profile": payload},
        )
        return payload

    def archive_workspace_profile(self, profile_id: str) -> dict[str, object]:
        snapshot = self.workspace_profiles_snapshot()
        if snapshot.get("active_profile_id") == profile_id:
            raise RuntimeError("active_workspace_profile_cannot_be_archived")
        with self._service_graph_lock:
            item = self._services.workspace_profiles.archive(profile_id)
        payload = item.to_dict()
        self._events.publish(
            EventType.WORKSPACE_PROFILES_CHANGED,
            {"kind": "archived", "profile": payload},
        )
        return payload

    def activate_workspace_profile(self, profile_id: str) -> dict[str, object]:
        with self._service_graph_lock:
            item = self._services.workspace_profiles.get(profile_id)
        if item.archived:
            raise ValueError("archived_workspace_profile_cannot_be_activated")
        self.apply_config_patch(
            {
                "agent": {
                    "workspace_root": item.workspace_root,
                    "cli_id": item.cli_id,
                    "auth_mode": item.auth_mode,
                    "permission_mode": item.permission_mode,
                },
                "ai": {
                    "execution_profile_id": item.execution_profile_id,
                },
            },
            persist=True,
        )
        payload = item.to_dict()
        self._events.publish(
            EventType.WORKSPACE_PROFILES_CHANGED,
            {"kind": "activated", "profile": payload},
        )
        return payload

    def capability_snapshot(self) -> CapabilitySnapshot:
        with self._service_graph_lock:
            providers = self._services.providers
            agent_runtime = self._services.agent_runtime
        status = providers.capability_status()
        status["agent"] = agent_runtime.capability_status()
        return status

    def agent_account_status(self) -> AgentAccountStatus:
        with self._service_graph_lock:
            agent_runtime = self._services.agent_runtime
        return agent_runtime.account_status()

    def agent_extension_snapshot(self) -> dict[str, object]:
        with self._service_graph_lock:
            agent_runtime = self._services.agent_runtime
        return agent_runtime.extension_catalog()

    def login_agent_account(
        self,
        on_status: Callable[[AgentAccountStatus], None] | None = None,
    ) -> AgentAccountStatus:
        with self._service_graph_lock:
            agent_runtime = self._services.agent_runtime
        return agent_runtime.login_account(on_status)

    def cancel_agent_account_login(self) -> None:
        with self._service_graph_lock:
            agent_runtime = self._services.agent_runtime
        agent_runtime.cancel_account_login()

    def setup_snapshot(self) -> SetupSnapshot:
        with self._service_graph_lock:
            config = self._config_service.config
            workspace_root = self._services.agent_runtime.workspace_root
        return build_setup_snapshot(config, workspace_root=workspace_root)

    def chat_availability_snapshot(self) -> ChatAvailabilitySnapshot:
        with self._service_graph_lock:
            providers = self._services.providers
            availability = providers.chat_availability
            snapshot = availability.to_dict()
            if (
                not snapshot["available"]
                and test_provider_enabled()
                and providers.llm.provider_id != "unavailable"
            ):
                snapshot.update(
                    {
                        "configured": True,
                        "verified": True,
                        "available": True,
                        "reason": "",
                        "reason_code": "",
                    }
                )
        return snapshot

    def answer_agent_permission(self, question_id: str, answer: str) -> bool:
        with self._service_graph_lock:
            return self._background_agent.answer_permission(question_id, answer)

    def active_agent_tasks(self) -> list[dict[str, object]]:
        with self._service_graph_lock:
            return self._background_agent.active_snapshots()

    def agent_task_history(
        self,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> AgentTaskPage:
        with self._service_graph_lock:
            return self._background_agent.task_history(page=page, page_size=page_size)

    def agent_task_detail(self, task_id: str) -> dict[str, object] | None:
        with self._service_graph_lock:
            return self._background_agent.task_detail(task_id)

    def retry_agent_task(self, task_id: str) -> str:
        with self._service_graph_lock:
            return self._background_agent.retry(task_id)

    def cancel_agent_task(self, task_id: str = "") -> bool:
        with self._service_graph_lock:
            return self._background_agent.cancel(task_id)

    def revise_agent_task(self, task_id: str, instruction: str) -> bool:
        with self._service_graph_lock:
            return self._background_agent.revise(task_id, instruction)

    def wait_for_agent_tasks(self, timeout: float | None = None) -> bool:
        return self._background_agent.wait_for_idle(timeout)

    def role_state_snapshot(self) -> dict[str, object]:
        with self._service_graph_lock:
            return self._services.role_harness.state_store.read().to_dict()

    def set_manual_character_axes(self, values: dict[str, object]) -> dict[str, object]:
        with self._service_graph_lock:
            with self._services.memory.mutation_transaction():
                state = self._services.role_harness.state_store.set_manual_character_axes(
                    CharacterState.from_dict(values)
                )
            return state.to_dict()

    def save_manual_role_tendency(
        self,
        content: str,
        *,
        tendency_id: str = "",
    ) -> dict[str, object]:
        with self._service_graph_lock:
            with self._services.memory.mutation_transaction():
                return self._services.role_harness.state_store.save_manual_tendency(
                    content,
                    tendency_id=tendency_id,
                ).to_dict()

    def archive_manual_role_tendency(self, tendency_id: str) -> bool:
        with self._service_graph_lock:
            with self._services.memory.mutation_transaction():
                return self._services.role_harness.state_store.archive_manual_tendency(
                    tendency_id
                )

    def reset_automatic_role_growth(self) -> dict[str, object]:
        with self._service_graph_lock:
            with self._services.memory.mutation_transaction():
                return (
                    self._services.role_harness.state_store.reset_automatic_growth().to_dict()
                )

    def clear_config_recovery_status(self) -> None:
        self._config_service.clear_recovery_status()
        self._config_recovery_notice_emitted = False

    def config_mutation_status(self) -> ConfigMutationStatusSnapshot:
        """Report runtime activity that can unblock a deferred configuration write."""

        reasons: list[str] = []
        turn_lock_available = self._turn_lock.acquire(blocking=False)
        if turn_lock_available:
            self._turn_lock.release()
        if self._turn_active.is_set() or not turn_lock_available:
            reasons.append("foreground_turn_active")
        if self._speech.stt_session_active():
            reasons.append("voice_input_active")
        with self._service_graph_lock:
            active_background_tasks = self._background_agent.active_snapshots()
            if active_background_tasks:
                reasons.append("background_task_active")
            elif not self._background_agent.can_reconfigure():
                reasons.append("background_task_projection_loading")
        return {
            "blocked": bool(reasons),
            "reasons": reasons,
            "active_background_task_count": len(active_background_tasks),
        }

    def apply_config_patch(self, patch: dict[str, object], *, persist: bool = True) -> Path | None:
        current_trace = current_observability_context()
        with observability_scope(
            trace_id=current_trace.trace_id or new_trace_id("trace_config"),
            session_id=self._session_id,
            operation="config_change",
        ):
            return self._apply_config_patch_scoped(patch, persist=persist)

    def _apply_config_patch_scoped(
        self,
        patch: dict[str, object],
        *,
        persist: bool,
    ) -> Path | None:
        return self._config_updates.apply(patch, persist=persist)

    def update_agent_settings(
        self,
        *,
        mode: str | None = None,
        workspace_root: str | Path | None = None,
        cli_id: str | None = None,
        auth_mode: str | None = None,
        permission_mode: str | None = None,
    ) -> None:
        self._config_updates.update_agent_settings(
            mode=mode,
            workspace_root=workspace_root,
            cli_id=cli_id,
            auth_mode=auth_mode,
            permission_mode=permission_mode,
        )

    def _replace_service_graph(self, services: RuntimeServiceGraph) -> None:
        self._services = services

    def stt_available(self) -> bool:
        return self._speech.stt_available()

    def stt_unavailable_reason(self) -> str:
        return self._speech.stt_unavailable_reason()

    def stt_model_ready(self) -> bool:
        return self._speech.stt_model_ready()

    def stt_model_preparation_status(self) -> ModelPreparationStatus:
        with self._service_graph_lock:
            provider = self._services.providers.stt
            configured_provider = self._config_service.config.providers.stt
        if isinstance(provider, _SttModelStatusPort):
            status = provider.model_preparation_status()
            if isinstance(status, ModelPreparationStatus):
                return status
            return ModelPreparationStatus(
                phase="unavailable",
                message="STT 模型准备状态无效。",
                error="invalid_model_preparation_status",
            )
        if configured_provider == "none":
            return ModelPreparationStatus(
                phase="not_required",
                message="语音输入已关闭，不需要准备模型。",
            )
        if provider.available:
            return ModelPreparationStatus(
                phase="not_required",
                message="当前语音识别服务不需要单独准备模型。",
            )
        reason = provider.unavailable_reason.strip()
        return ModelPreparationStatus(
            phase="unavailable",
            message=reason or "当前语音识别服务不可用。",
            error=reason or "stt_provider_unavailable",
        )

    def prepare_stt_model(
        self,
        on_status: Callable[[ModelPreparationStatus], None] | None = None,
    ) -> ModelPreparationStatus:
        with self._service_graph_lock:
            provider = self._services.providers.stt
        if not isinstance(provider, _SttModelPreparationPort):
            status = self.stt_model_preparation_status()
            if on_status is not None:
                on_status(status)
            return status
        status = provider.prepare_model(on_status=on_status)
        if isinstance(status, ModelPreparationStatus):
            return status
        return ModelPreparationStatus(
            phase="unavailable",
            message="STT 模型准备结果无效。",
            error="invalid_model_preparation_status",
        )

    def cancel_stt_model_preparation(self) -> None:
        with self._service_graph_lock:
            provider = self._services.providers.stt
        if isinstance(provider, _SttModelCancellationPort):
            provider.cancel_model_preparation()

    def stt_cancellation_token(self) -> int:
        return self._speech.stt_cancellation_token()

    def start_stt_session(self, cancellation_token: int) -> None:
        self._speech.start_stt_session(cancellation_token)

    def finish_stt_session(self) -> None:
        self._speech.finish_stt_session()

    def stt_session_active(self) -> bool:
        return self._speech.stt_session_active()

    def stt_trace_id(self) -> str:
        return self._speech.stt_trace_id()

    def transcribe_user_audio(self, audio_data: object) -> str:
        return self._speech.transcribe_user_audio(audio_data)

    def play_avatar_motion(self, motion: str, *, loop: bool | None = None) -> int:
        return self._avatar.set_state(motion, loop=loop)

    def return_avatar_idle(self) -> None:
        self._avatar.set_state("idle")
