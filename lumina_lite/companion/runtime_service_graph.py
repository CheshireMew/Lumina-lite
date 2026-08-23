from __future__ import annotations

from dataclasses import dataclass

from lumina_lite.avatar.registry import (
    AvatarResolution,
    resolve_registered_avatar,
)
from lumina_lite.companion.agent_runtime import AgentRuntimeService
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.role import RoleHarness
from lumina_lite.companion.role.state_store import RoleStateStore
from lumina_lite.companion.turn_repository import TurnRepository
from lumina_lite.config.ai_connections import (
    ResolvedChatConnection,
    resolve_chat_connection,
    resolve_cli_connection,
    resolve_cli_provider_config,
)
from lumina_lite.config.chat_availability import chat_availability_signature
from lumina_lite.config.cli_catalog import get_cli_definition
from lumina_lite.config.models import AppConfig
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
        avatar = avatar or resolve_registered_avatar(
            config.companion.avatar_id
        )
        role_state = RoleStateStore(memory.root)
        role_harness = build_role_harness(
            config,
            memory,
            providers,
            role_state=role_state,
            avatar_display_name=avatar.display_name,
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


def describe_service_graph_changes(
    previous: AppConfig,
    next_config: AppConfig,
) -> ServiceGraphChanges:
    previous_chat = resolve_chat_connection(previous.ai)
    next_chat = resolve_chat_connection(next_config.ai)
    chat_connection_changed = next_chat != previous_chat
    chat_llm_changed = chat_availability_signature(
        next_config
    ) != chat_availability_signature(previous)
    stt_changed = _stt_signature(next_config) != _stt_signature(previous)
    tts_changed = _tts_signature(next_config) != _tts_signature(previous)
    memory_changed = next_config.memory != previous.memory
    workspace_changed = (
        next_config.agent.workspace_root != previous.agent.workspace_root
    )
    prompt_changed = (
        next_config.companion.system_prompt != previous.companion.system_prompt
    )
    avatar_changed = (
        next_config.companion.avatar_id != previous.companion.avatar_id
    )
    display_name_changed = (
        next_config.companion.display_name != previous.companion.display_name
    )
    user_name_changed = (
        next_config.companion.user_name != previous.companion.user_name
    )
    agent_execution_changed = _agent_execution_signature(
        next_config
    ) != _agent_execution_signature(previous)
    role_harness_changed = any(
        (
            chat_llm_changed,
            memory_changed,
            prompt_changed,
            avatar_changed,
            display_name_changed,
            user_name_changed,
            workspace_changed,
        )
    )
    return ServiceGraphChanges(
        chat_connection=chat_connection_changed,
        chat_llm=chat_llm_changed,
        stt=stt_changed,
        tts=tts_changed,
        memory=memory_changed,
        agent_execution=agent_execution_changed,
        role_harness=role_harness_changed,
        conversation_curator=chat_llm_changed or memory_changed,
        avatar=avatar_changed,
        display_name=display_name_changed,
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
        resolve_registered_avatar(next_config.companion.avatar_id)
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
) -> RoleHarness:
    resolved_display_name = (
        avatar_display_name
        if avatar_display_name is not None
        else resolve_registered_avatar(
            config.companion.avatar_id
        ).display_name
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
        llm_lock=providers.llm_lock,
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
