from __future__ import annotations

from dataclasses import dataclass

from lumina_lite.avatar.registry import (
    AvatarResolution,
    resolve_available_avatar,
)
from lumina_lite.companion.agent_runtime import AgentRuntimeService
from lumina_lite.companion.continuity import ContinuityService, ContinuityStore
from lumina_lite.companion.role import RoleHarness
from lumina_lite.companion.role.state_store import RoleStateStore
from lumina_lite.companion.turn_repository import TurnRepository
from lumina_lite.companion.workspace_profiles import (
    WorkspaceProfileService,
    WorkspaceProfileStore,
)
from lumina_lite.config.ai_connections import (
    ResolvedChatConnection,
    resolve_chat_connection,
    resolve_cli_connection,
    resolve_cli_provider_config,
)
from lumina_lite.config.chat_availability import chat_availability_signature
from lumina_lite.config.cli_catalog import get_cli_definition
from lumina_lite.config.models import AppConfig
from lumina_lite.contracts.events import EventBus
from lumina_lite.memory.conversation_curator import ConversationCurator
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry


@dataclass(frozen=True, slots=True)
class RuntimeServiceGraph:
    providers: ProviderRegistry
    memory: MemoryService
    turns: TurnRepository
    role_harness: RoleHarness
    conversation_curator: ConversationCurator
    continuity: ContinuityService
    workspace_profiles: WorkspaceProfileService
    agent_runtime: AgentRuntimeService
    avatar: AvatarResolution

    @classmethod
    def create(
        cls,
        *,
        config: AppConfig,
        events: EventBus,
        memory: MemoryService | None = None,
        providers: ProviderRegistry | None = None,
        avatar: AvatarResolution | None = None,
    ) -> RuntimeServiceGraph:
        providers = providers or build_provider_registry(config)
        memory = memory or build_memory_service(config, events)
        avatar = avatar or resolve_available_avatar(
            config.companion.avatar_id,
            config.app.data_dir,
        )
        role_state = RoleStateStore(memory.root)
        workspace_profiles = WorkspaceProfileService(
            WorkspaceProfileStore(config.app.data_dir)
        )
        role_harness = build_role_harness(
            config,
            memory,
            providers,
            role_state=role_state,
            avatar_display_name=avatar.display_name,
            workspace_profiles=workspace_profiles,
        )
        return cls(
            providers=providers,
            memory=memory,
            turns=TurnRepository(memory.turns),
            role_harness=role_harness,
            conversation_curator=build_conversation_curator(
                memory,
                providers,
                role_state=role_state,
            ),
            continuity=ContinuityService(ContinuityStore(memory.root)),
            workspace_profiles=workspace_profiles,
            agent_runtime=build_agent_runtime(config, events),
            avatar=avatar,
        )


@dataclass(frozen=True, slots=True)
class ServiceGraphChanges:
    chat_connection: bool
    chat_llm: bool
    stt: bool
    tts: bool
    memory: bool
    agent_execution: bool
    role_harness: bool
    conversation_curator: bool
    avatar: bool
    display_name: bool

    @property
    def provider_registry(self) -> bool:
        return self.chat_connection or self.chat_llm or self.stt or self.tts

    @property
    def requires_background_idle(self) -> bool:
        return self.agent_execution or self.memory or self.role_harness

    @property
    def requires_foreground_idle(self) -> bool:
        return self.agent_execution or self.memory or self.role_harness

    @property
    def pauses_curation(self) -> bool:
        return self.memory or self.conversation_curator

    @property
    def stops_llm(self) -> bool:
        return self.pauses_curation


@dataclass(frozen=True, slots=True)
class ServiceGraphFingerprints:
    chat_connection: object
    chat_llm: object
    stt: object
    tts: object
    memory: object
    agent_execution: object
    role_harness: object
    conversation_curator: object
    avatar: object
    display_name: object


# Every persisted leaf has a declared runtime owner.  Values outside the
# service graph are still explicit so a new config field cannot silently skip
# invalidation review.
CONFIG_FIELD_RUNTIME_OWNERS: dict[str, tuple[str, ...]] = {
    "app.name": ("desktop_shell",),
    "app.language": ("translation_model",),
    "app.data_dir": ("restart_boundary",),
    "app.setup_completed": ("setup_projection",),
    "desktop.start_avatar_window": ("startup_policy",),
    "desktop.start_control_window": ("startup_policy",),
    "desktop.avatar_always_on_top": ("desktop_shell",),
    "desktop.global_hotkeys_enabled": ("desktop_shell",),
    "desktop.background_image": ("desktop_shell",),
    "companion.avatar_id": ("avatar", "role_harness"),
    "companion.display_name": ("display_name", "role_harness"),
    "companion.user_id": ("conversation_context",),
    "companion.user_name": ("role_harness",),
    "companion.system_prompt": ("role_harness",),
    "memory.path": ("memory", "role_harness", "conversation_curator"),
    "memory.recent_turn_limit": ("memory", "role_harness", "conversation_curator"),
    "audio.input_device_id": ("speech_session",),
    "audio.frame_duration_ms": ("speech_session",),
    "audio.vad_aggressiveness": ("speech_session",),
    "audio.speech_start_threshold": ("speech_session",),
    "audio.speech_end_threshold": ("speech_session",),
    "audio.min_speech_frames": ("speech_session",),
    "ai.chat_profile_id": ("chat_connection", "chat_llm"),
    "ai.execution_profile_id": ("agent_execution",),
    "ai.chat_verified_fingerprint": ("chat_llm",),
    "ai.chat_verification_revision": ("chat_llm",),
    "ai.profiles": ("chat_connection", "chat_llm", "agent_execution"),
    "providers.tts": ("tts",),
    "providers.tts_voice": ("tts",),
    "providers.tts_rate": ("tts",),
    "providers.tts_pitch": ("tts",),
    "providers.stt": ("stt",),
    "providers.stt_device": ("stt",),
    "providers.stt_model_dir": ("stt",),
    "agent.mode": ("conversation_gate",),
    "agent.cli_id": ("agent_execution",),
    "agent.auth_mode": ("agent_execution",),
    "agent.workspace_root": ("agent_execution", "role_harness"),
    "agent.command_timeout_seconds": ("agent_execution",),
    "agent.permission_mode": ("agent_execution",),
    "config_recovery.recovered": ("diagnostics",),
    "config_recovery.reason": ("diagnostics",),
    "config_recovery.source_path": ("diagnostics",),
    "config_recovery.archive_path": ("diagnostics",),
    "config_recovery.invalid_fields": ("diagnostics",),
}


# These descriptors are consumed by fingerprint construction and by the
# exhaustiveness test. A service-affecting leaf therefore cannot be declared
# in the owner ledger without also participating in invalidation.
SERVICE_GRAPH_FINGERPRINT_FIELDS: dict[str, tuple[str, ...]] = {
    "chat_connection": (
        "ai.chat_profile_id",
        "ai.profiles",
    ),
    "chat_llm": (
        "ai.chat_profile_id",
        "ai.chat_verified_fingerprint",
        "ai.chat_verification_revision",
        "ai.profiles",
    ),
    "stt": (
        "providers.stt",
        "providers.stt_device",
        "providers.stt_model_dir",
    ),
    "tts": (
        "providers.tts",
        "providers.tts_voice",
        "providers.tts_rate",
        "providers.tts_pitch",
    ),
    "memory": (
        "memory.path",
        "memory.recent_turn_limit",
    ),
    "agent_execution": (
        "ai.execution_profile_id",
        "ai.profiles",
        "agent.cli_id",
        "agent.auth_mode",
        "agent.workspace_root",
        "agent.command_timeout_seconds",
        "agent.permission_mode",
    ),
    "role_harness": (
        "ai.chat_profile_id",
        "ai.chat_verified_fingerprint",
        "ai.chat_verification_revision",
        "ai.profiles",
        "memory.path",
        "memory.recent_turn_limit",
        "companion.avatar_id",
        "companion.display_name",
        "companion.user_name",
        "companion.system_prompt",
        "agent.workspace_root",
    ),
    "conversation_curator": (
        "ai.chat_profile_id",
        "ai.chat_verified_fingerprint",
        "ai.chat_verification_revision",
        "ai.profiles",
        "memory.path",
        "memory.recent_turn_limit",
    ),
    "avatar": ("companion.avatar_id",),
    "display_name": ("companion.display_name",),
}


def service_graph_fingerprints(config: AppConfig) -> ServiceGraphFingerprints:
    chat_connection = resolve_chat_connection(config.ai)
    chat_llm = (
        chat_connection,
        chat_availability_signature(config),
    )
    memory = config.memory
    avatar = config.companion.avatar_id
    display_name = config.companion.display_name
    role_harness = (
        chat_llm,
        memory,
        config.companion.system_prompt,
        avatar,
        display_name,
        config.companion.user_name,
        config.agent.workspace_root,
    )
    return ServiceGraphFingerprints(
        chat_connection=(
            _fingerprint_values(config, "chat_connection"),
            chat_connection,
        ),
        chat_llm=(_fingerprint_values(config, "chat_llm"), chat_llm),
        stt=(_fingerprint_values(config, "stt"), _stt_signature(config)),
        tts=(_fingerprint_values(config, "tts"), _tts_signature(config)),
        memory=(_fingerprint_values(config, "memory"), memory),
        agent_execution=(
            _fingerprint_values(config, "agent_execution"),
            _agent_execution_signature(config),
        ),
        role_harness=(
            _fingerprint_values(config, "role_harness"),
            role_harness,
        ),
        conversation_curator=(
            _fingerprint_values(config, "conversation_curator"),
            chat_llm,
            memory,
        ),
        avatar=(_fingerprint_values(config, "avatar"), avatar),
        display_name=(
            _fingerprint_values(config, "display_name"),
            display_name,
        ),
    )


def _fingerprint_values(
    config: AppConfig,
    service: str,
) -> tuple[object, ...]:
    values: list[object] = []
    for path in SERVICE_GRAPH_FINGERPRINT_FIELDS[service]:
        if path == "ai.profiles":
            if service == "agent_execution":
                values.append(_agent_execution_signature(config))
            else:
                connection = resolve_chat_connection(config.ai)
                values.append(
                    (
                        connection,
                        chat_availability_signature(config),
                    )
                )
            continue
        section_name, field_name = path.split(".", 1)
        values.append(getattr(getattr(config, section_name), field_name))
    return tuple(values)


def describe_service_graph_changes(
    previous: AppConfig,
    next_config: AppConfig,
) -> ServiceGraphChanges:
    before = service_graph_fingerprints(previous)
    after = service_graph_fingerprints(next_config)
    return ServiceGraphChanges(
        chat_connection=before.chat_connection != after.chat_connection,
        chat_llm=before.chat_llm != after.chat_llm,
        stt=before.stt != after.stt,
        tts=before.tts != after.tts,
        memory=before.memory != after.memory,
        agent_execution=before.agent_execution != after.agent_execution,
        role_harness=before.role_harness != after.role_harness,
        conversation_curator=(
            before.conversation_curator != after.conversation_curator
        ),
        avatar=before.avatar != after.avatar,
        display_name=before.display_name != after.display_name,
    )


def prepare_service_graph_update(
    current: RuntimeServiceGraph,
    *,
    previous: AppConfig,
    next_config: AppConfig,
    events: EventBus,
    changes: ServiceGraphChanges | None = None,
) -> tuple[RuntimeServiceGraph, ServiceGraphChanges]:
    changes = changes or describe_service_graph_changes(previous, next_config)
    next_providers = (
        ProviderRegistry.reconfigured(
            next_config,
            current.providers,
            replace_llm=changes.chat_llm,
            replace_stt=changes.stt,
            replace_tts=changes.tts,
        )
        if changes.provider_registry
        else current.providers
    )
    next_memory = (
        build_memory_service(next_config, events)
        if changes.memory
        else current.memory
    )
    role_state = (
        RoleStateStore(next_memory.root)
        if changes.memory
        else current.role_harness.state_store
    )
    next_avatar = (
        resolve_available_avatar(
            next_config.companion.avatar_id,
            next_config.app.data_dir,
        )
        if changes.avatar
        else current.avatar
    )
    next_role_harness = (
        build_role_harness(
            next_config,
            next_memory,
            next_providers,
            role_state=role_state,
            avatar_display_name=next_avatar.display_name,
            workspace_profiles=current.workspace_profiles,
        )
        if changes.role_harness
        else current.role_harness
    )
    graph = RuntimeServiceGraph(
        providers=next_providers,
        memory=next_memory,
        turns=(
            TurnRepository(next_memory.turns) if changes.memory else current.turns
        ),
        role_harness=next_role_harness,
        conversation_curator=(
            build_conversation_curator(
                next_memory,
                next_providers,
                role_state=role_state,
            )
            if changes.conversation_curator
            else current.conversation_curator
        ),
        continuity=(
            ContinuityService(ContinuityStore(next_memory.root))
            if changes.memory
            else current.continuity
        ),
        workspace_profiles=current.workspace_profiles,
        agent_runtime=(
            build_agent_runtime(next_config, events)
            if changes.agent_execution
            else current.agent_runtime
        ),
        avatar=next_avatar,
    )
    return graph, changes


def _chat_llm_signature(connection: ResolvedChatConnection) -> tuple[object, ...]:
    if not connection.available:
        return ("unavailable", connection.reason)
    if connection.provider_id == "echo":
        return ("echo",)
    return (
        "openai-compatible",
        connection.profile_id,
        connection.endpoint,
        connection.model,
        connection.api_key,
        connection.streaming,
        connection.context_window_tokens,
        connection.max_output_tokens,
    )


def _stt_signature(config: AppConfig) -> tuple[object, ...]:
    providers = config.providers
    if providers.stt == "sensevoice":
        return (
            providers.stt,
            providers.stt_device,
            providers.stt_model_dir,
        )
    return (providers.stt,)


def _tts_signature(config: AppConfig) -> tuple[object, ...]:
    providers = config.providers
    if providers.tts == "edge":
        return (
            providers.tts,
            providers.tts_voice,
            providers.tts_rate,
            providers.tts_pitch,
        )
    if providers.tts == "sapi":
        return (providers.tts, providers.tts_voice)
    return (providers.tts,)


def _agent_execution_signature(config: AppConfig) -> tuple[object, ...]:
    agent = config.agent
    cli_definition = get_cli_definition(agent.cli_id)
    connection = resolve_cli_connection(
        config.ai,
        agent.cli_id,
        agent.auth_mode,
    )
    cli_config = connection.config if connection.available else None
    return (
        agent.cli_id,
        agent.auth_mode,
        agent.workspace_root,
        agent.permission_mode,
        agent.command_timeout_seconds,
        bool(cli_definition and cli_definition.sandboxed_shell),
        cli_config,
    )


def build_agent_runtime(config: AppConfig, events: EventBus) -> AgentRuntimeService:
    cli_definition = get_cli_definition(config.agent.cli_id)
    return AgentRuntimeService(
        cli_id=config.agent.cli_id,
        events=events,
        workspace_root=config.agent.workspace_root,
        state_root=config.app.data_dir / "agent-cli",
        allow_shell=bool(cli_definition and cli_definition.sandboxed_shell),
        command_timeout_seconds=config.agent.command_timeout_seconds,
        cli_config=resolve_cli_provider_config(
            config.ai,
            config.agent.cli_id,
            config.agent.auth_mode,
        ),
        auth_mode=config.agent.auth_mode,
        permission_mode=config.agent.permission_mode,
    )


def build_provider_registry(config: AppConfig) -> ProviderRegistry:
    return ProviderRegistry(config)


def build_memory_service(config: AppConfig, events: EventBus) -> MemoryService:
    return MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=config.memory.recent_turn_limit,
    )


def build_role_harness(
    config: AppConfig,
    memory: MemoryService,
    providers: ProviderRegistry,
    *,
    role_state: RoleStateStore | None = None,
    avatar_display_name: str | None = None,
    workspace_profiles: WorkspaceProfileService | None = None,
) -> RoleHarness:
    resolved_display_name = (
        avatar_display_name
        if avatar_display_name is not None
        else resolve_available_avatar(
            config.companion.avatar_id,
            config.app.data_dir,
        ).display_name
    )
    profile_service = workspace_profiles or WorkspaceProfileService(
        WorkspaceProfileStore(config.app.data_dir)
    )
    active_profile = profile_service.find_matching(
        workspace_root=config.agent.workspace_root,
        cli_id=config.agent.cli_id,
        auth_mode=config.agent.auth_mode,
        permission_mode=config.agent.permission_mode,
        execution_profile_id=config.ai.execution_profile_id,
    )
    return RoleHarness(
        memory=memory,
        providers=providers,
        display_name=role_display_name(
            config,
            avatar_display_name=resolved_display_name,
        ),
        user_name=config.companion.user_name,
        workspace_root=config.agent.workspace_root,
        identity_notes=config.companion.system_prompt,
        workspace_profile_description=(
            active_profile.description if active_profile is not None else ""
        ),
        state_store=role_state,
    )


def build_conversation_curator(
    memory: MemoryService,
    providers: ProviderRegistry,
    *,
    role_state: RoleStateStore,
) -> ConversationCurator:
    return ConversationCurator(
        memory=memory,
        role_state=role_state,
        provider=providers.llm,
        scheduler=providers.llm_scheduler,
    )


def role_display_name(
    config: AppConfig,
    *,
    avatar_display_name: str,
) -> str:
    configured = config.companion.display_name.strip()
    if configured:
        return configured
    return avatar_display_name
