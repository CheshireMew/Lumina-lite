from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Protocol, TypedDict

from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.companion.task_page import AgentTaskPage
from lumina_lite.config.chat_availability import ChatAvailabilitySnapshot
from lumina_lite.config.models import AppConfig
from lumina_lite.contracts.speech import ModelPreparationStatus

CapabilitySnapshot = dict[str, dict[str, object]]


class WorkspaceSetupSnapshot(TypedDict):
    path: str
    exists: bool
    created: bool
    error: str


class ChatProviderSetupSnapshot(ChatAvailabilitySnapshot):
    verification_revision: int


class ExecutionSetupSnapshot(TypedDict):
    cli_id: str
    auth_mode: str
    required: bool
    profile_id: str
    name: str
    configured: bool
    available: bool
    reason: str
    reason_code: str
    credential_source: str


class SetupSnapshot(TypedDict):
    tools: dict[str, dict[str, object]]
    workspace_exists: bool
    workspace_required: bool
    workspace: WorkspaceSetupSnapshot
    chat_provider: ChatProviderSetupSnapshot
    execution: ExecutionSetupSnapshot


class ConfigMutationStatusSnapshot(TypedDict):
    blocked: bool
    reasons: list[str]
    active_background_task_count: int


class MemoryDiagnosticSnapshot(TypedDict):
    active_items: int
    pending_items: int
    audit_records: int
    storage_corruption: dict[str, list[dict[str, object]]]


class RuntimeDiagnosticSnapshot(TypedDict):
    session_id: str
    turn_count: int
    turn_active: bool
    stt_session_active: bool
    active_agent_tasks: list[dict[str, object]]
    agent_task_storage: dict[str, object]
    capabilities: CapabilitySnapshot
    setup: SetupSnapshot
    memory: MemoryDiagnosticSnapshot


class RuntimeConfigPort(Protocol):
    @property
    def config(self) -> AppConfig:
        ...


class ConversationRuntimePort(RuntimeConfigPort, Protocol):
    def submit_user_text(
        self,
        text: str,
        *,
        cancellation_token: int | None = None,
        parent_trace_id: str = "",
        submission_id: str = "",
    ) -> None:
        ...

    def turn_cancellation_token(self) -> int:
        ...

    def interrupt(self) -> None:
        ...

    def cancel_audio(self) -> None:
        ...

    def chat_availability_snapshot(self) -> ChatAvailabilitySnapshot:
        ...

    def recent_history(
        self,
        limit: int,
        *,
        before: str | None = None,
    ) -> list[dict[str, object]]:
        ...

    def search_history(
        self,
        query: str,
        *,
        limit: int = 50,
        filters: dict[str, str] | None = None,
    ) -> list[dict[str, object]]:
        ...

    def history_dates(self) -> list[str]:
        ...

    def history_for_date(
        self,
        day: str,
        *,
        limit: int,
        before: str | None = None,
    ) -> dict[str, object]:
        ...

    def clear_conversation_history(self) -> int:
        ...


class AgentTaskRuntimePort(RuntimeConfigPort, Protocol):
    def answer_agent_permission(self, question_id: str, answer: str) -> bool:
        ...

    def active_agent_tasks(self) -> list[dict[str, object]]:
        ...

    def agent_task_history(
        self,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> AgentTaskPage:
        ...

    def agent_task_detail(self, task_id: str) -> dict[str, object] | None:
        ...

    def retry_agent_task(self, task_id: str) -> str:
        ...

    def cancel_agent_task(self, task_id: str = "") -> bool:
        ...

    def revise_agent_task(self, task_id: str, instruction: str) -> bool:
        ...

    def capability_snapshot(self) -> CapabilitySnapshot:
        ...


class AgentConnectionRuntimePort(RuntimeConfigPort, Protocol):
    def agent_account_status(self) -> AgentAccountStatus:
        ...

    def agent_extension_snapshot(self) -> dict[str, object]:
        ...

    def login_agent_account(
        self,
        on_status: Callable[[AgentAccountStatus], None] | None = None,
    ) -> AgentAccountStatus:
        ...

    def cancel_agent_account_login(self) -> None:
        ...


class ConfigurationRuntimePort(RuntimeConfigPort, Protocol):
    def setup_snapshot(self) -> Mapping[str, object]:
        ...

    def config_mutation_status(self) -> ConfigMutationStatusSnapshot:
        ...

    def apply_config_patch(
        self,
        patch: dict[str, object],
        *,
        persist: bool = True,
    ) -> Path | None:
        ...

    def clear_config_recovery_status(self) -> None:
        ...


class RoleRuntimePort(Protocol):
    def role_state_snapshot(self) -> dict[str, object]:
        ...

    def set_manual_character_axes(
        self,
        values: dict[str, object],
    ) -> dict[str, object]:
        ...

    def save_manual_role_tendency(
        self,
        content: str,
        *,
        tendency_id: str = "",
    ) -> dict[str, object]:
        ...

    def archive_manual_role_tendency(self, tendency_id: str) -> bool:
        ...

    def reset_automatic_role_growth(self) -> dict[str, object]:
        ...


class MemoryRuntimePort(Protocol):
    def memory_snapshot(self) -> dict[str, str]:
        ...

    def conversation_curation_recovery(self) -> dict[str, object]:
        ...

    def reset_conversation_curation_state(self) -> str:
        ...

    def memory_items_page(
        self,
        *,
        status: str = "",
        category: str = "",
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, object]:
        ...

    def create_memory_item(
        self,
        *,
        category: str,
        content: str,
        scope_kind: str = "global",
    ) -> str:
        ...

    def confirm_memory_item(self, memory_id: str) -> bool:
        ...

    def archive_memory_item(self, memory_id: str) -> bool:
        ...

    def update_memory_item_content(
        self,
        memory_id: str,
        content: str,
        *,
        scope_kind: str | None = None,
    ) -> bool:
        ...

    def confirm_pending_memory_items(self) -> list[dict[str, object]]:
        ...

    def archive_pending_memory_items(self) -> list[dict[str, object]]:
        ...

    def rebuild_memory_index(self) -> int:
        ...


class ContinuityRuntimePort(Protocol):
    def continuity_snapshot(self) -> dict[str, object]:
        ...

    def update_continuity_settings(
        self,
        changes: dict[str, object],
    ) -> dict[str, object]:
        ...

    def create_commitment(
        self,
        *,
        title: str,
        notes: str = "",
        due_at: str = "",
        remind_at: str = "",
        recurrence: str = "none",
        source_turn_id: str = "",
        workspace_scope_key: str = "global",
    ) -> dict[str, object]:
        ...

    def update_commitment(
        self,
        commitment_id: str,
        changes: dict[str, object],
    ) -> dict[str, object]:
        ...

    def set_commitment_status(
        self,
        commitment_id: str,
        status: str,
    ) -> dict[str, object]:
        ...

    def set_continuity_review_status(
        self,
        review_id: str,
        status: str,
    ) -> dict[str, object]:
        ...


class WorkspaceProfileRuntimePort(Protocol):
    def workspace_profiles_snapshot(self) -> dict[str, object]:
        ...

    def create_workspace_profile(
        self,
        values: dict[str, object],
    ) -> dict[str, object]:
        ...

    def update_workspace_profile(
        self,
        profile_id: str,
        changes: dict[str, object],
    ) -> dict[str, object]:
        ...

    def archive_workspace_profile(self, profile_id: str) -> dict[str, object]:
        ...

    def activate_workspace_profile(self, profile_id: str) -> dict[str, object]:
        ...


class SpeechRuntimePort(RuntimeConfigPort, Protocol):
    def stt_cancellation_token(self) -> int:
        ...

    def stt_available(self) -> bool:
        ...

    def stt_unavailable_reason(self) -> str:
        ...

    def start_stt_session(self, cancellation_token: int) -> None:
        ...

    def stt_model_ready(self) -> bool:
        ...

    def stt_model_preparation_status(self) -> ModelPreparationStatus:
        ...

    def prepare_stt_model(
        self,
        on_status: Callable[[ModelPreparationStatus], None] | None = None,
    ) -> ModelPreparationStatus:
        ...

    def cancel_stt_model_preparation(self) -> None:
        ...

    def transcribe_user_audio(self, audio_data: object) -> str:
        ...

    def stt_trace_id(self) -> str:
        ...

    def finish_stt_session(self) -> None:
        ...

    def cancel_stt(self) -> None:
        ...


class AvatarRuntimePort(RuntimeConfigPort, Protocol):
    def preview_avatar_import(self, source_dir: str) -> dict[str, object]:
        ...

    def import_avatar_package(
        self,
        source_dir: str,
        affect_mapping: dict[str, str] | None = None,
    ) -> dict[str, object]:
        ...

    def play_avatar_motion(
        self,
        motion: str,
        *,
        loop: bool | None = None,
    ) -> int:
        ...

    def return_avatar_idle(self) -> None:
        ...


class ConversationUiRuntimePort(
    ConversationRuntimePort,
    SpeechRuntimePort,
    AvatarRuntimePort,
    Protocol,
):
    pass


class SystemRuntimePort(RuntimeConfigPort, Protocol):
    @property
    def session_id(self) -> str:
        ...

    @property
    def config_path(self) -> Path | None:
        ...

    def history_archive_directory(self) -> str:
        ...

    def diagnostic_snapshot(self) -> RuntimeDiagnosticSnapshot:
        ...

    def create_data_backup(
        self,
        destination: str = "",
        *,
        include_credentials: bool = False,
    ) -> dict[str, object]:
        ...

    def preview_data_restore(self, backup_path: str) -> dict[str, object]:
        ...

    def restore_data_backup(
        self,
        backup_path: str,
        *,
        expected_manifest_digest: str,
    ) -> dict[str, object]:
        ...


class SettingsRuntimePort(
    ConfigurationRuntimePort,
    AgentConnectionRuntimePort,
    RoleRuntimePort,
    Protocol,
):
    pass


class DesktopRuntimePort(
    ConversationRuntimePort,
    AgentTaskRuntimePort,
    AgentConnectionRuntimePort,
    ConfigurationRuntimePort,
    RoleRuntimePort,
    MemoryRuntimePort,
    ContinuityRuntimePort,
    WorkspaceProfileRuntimePort,
    SpeechRuntimePort,
    AvatarRuntimePort,
    SystemRuntimePort,
    Protocol,
):
    """Full desktop composition contract; leaf controllers use narrower ports."""

    pass
