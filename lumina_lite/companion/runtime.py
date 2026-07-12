from __future__ import annotations

import logging
import queue
import re
import threading
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.avatar.manifest import load_avatar_manifest
from lumina_lite.avatar.registry import resolve_avatar_manifest_path
from lumina_lite.avatar.sprite_player import SpritePlayer
from lumina_lite.companion.action_executor import AgentAction
from lumina_lite.companion.agent_control import (
    AGENT_RESULT_RESPONSE_PROTOCOL,
    AgentOperationRequest,
    agent_chat_boundary_payload,
    agent_cli_context_prompt,
    agent_decision_debug_payload,
    agent_mode_enabled,
    agent_operation_from_message,
    agent_result_handoff_prompt,
    append_agent_artifact_links,
    ensure_workspace_root,
    format_agent_companion_fallback,
    normalize_agent_mode,
    runtime_command_from_message,
    tool_availability,
)
from lumina_lite.companion.agent_runtime import (
    AgentExecutionRequest,
    AgentRuntimeService,
    default_agent_cli_argv,
)
from lumina_lite.companion.agent_task_service import AgentArtifact, AgentTaskResult
from lumina_lite.companion.assessment import CompanionTurnAssessment, assess_companion_turn
from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.companion.memory_commands import handle_pending_memory_command
from lumina_lite.companion.project_iteration import (
    IterationCheck,
    ProjectIterationResult,
    ProjectIterationService,
)
from lumina_lite.companion.response import CompanionResponse
from lumina_lite.companion.speech_pipeline import (
    COMPANION_RESPONSE_PROTOCOL,
    clean_spoken_text,
    estimate_speech_duration_ms,
    motion_hint_from_text,
    should_ignore_stt_text,
    speech_chunks,
    strip_emotion_tags,
    tts_style_for_assessment,
)
from lumina_lite.companion.turn_service import TurnService
from lumina_lite.config.ai_connections import (
    profile_supports_cli,
    resolve_cli_provider_config,
    resolve_profile,
)
from lumina_lite.config.defaults import DEFAULT_SYSTEM_PROMPT, render_system_prompt
from lumina_lite.config.models import AppConfig
from lumina_lite.config.service import ConfigService
from lumina_lite.diagnostics import append_config_audit, log_runtime_event
from lumina_lite.memory.curator import MEMORY_CURATION_BATCH_SIZE, MemoryCurator
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.observability import (
    ObservabilityContext,
    current_observability_context,
    new_trace_id,
    new_turn_id,
    observability_scope,
)
from lumina_lite.providers.registry import ProviderRegistry
from lumina_lite.providers.types import ProviderRequestError


logger = logging.getLogger("lumina_lite.runtime")


class CompanionRuntime:
    def __init__(
        self,
        *,
        config_service: ConfigService,
        event_bus: EventBus,
        memory: MemoryService,
        providers: ProviderRegistry,
        avatar_director: AvatarDirector,
    ) -> None:
        self._config_service = config_service
        config = config_service.config
        self._events = event_bus
        self._events.subscribe(log_runtime_event)
        self._avatar = avatar_director
        self._avatar.set_display_name(config.companion.display_name)
        self._memory = memory
        self._providers = providers
        self._turns = TurnService(
            memory=memory,
            providers=providers,
            system_prompt=self._effective_chat_system_prompt(config),
        )
        self._memory_curator = MemoryCurator(
            memory=memory,
            provider=providers.llm,
            llm_lock=providers.llm_lock,
        )
        self._agent_runtime = AgentRuntimeService(
            cli_id=config.agent.cli_id,
            events=event_bus,
            memory=memory,
            workspace_root=config.agent.workspace_root,
            allow_shell=False,
            command_timeout_seconds=config.agent.command_timeout_seconds,
            cli_config=resolve_cli_provider_config(
                config.ai,
                config.agent.cli_id,
                config.agent.auth_mode,
            ),
            permission_mode=config.agent.permission_mode,
        )
        self._iteration_agent_runtime = AgentRuntimeService(
            cli_id=config.agent.cli_id,
            events=event_bus,
            memory=memory,
            workspace_root=config.agent.workspace_root,
            allow_shell=True,
            command_timeout_seconds=config.agent.command_timeout_seconds,
            cli_config=resolve_cli_provider_config(
                config.ai,
                config.agent.cli_id,
                config.agent.auth_mode,
            ),
            permission_mode=config.agent.permission_mode,
        )
        self._project_iteration = ProjectIterationService(agent_runtime=self._iteration_agent_runtime)
        self._session_id = f"session_{uuid4().hex[:12]}"
        self._turn_count = 0
        self._turn_lock = threading.RLock()
        self._turn_active = threading.Event()
        self._service_graph_lock = threading.RLock()
        self._stt_session_active = False
        self._stt_trace_id = ""
        self._stt_cancellation_generation = 0
        self._turn_cancellation_lock = threading.Lock()
        self._turn_cancellation_generation = 0
        self._shutdown_event = threading.Event()
        self._shutdown_lock = threading.Lock()
        self._memory_curation_lock = threading.Lock()
        self._memory_curation_thread: threading.Thread | None = None
        self._memory_curation_force_requested = False
        self._tts_queue: queue.Queue[
            tuple[int, str, str, int, int, ObservabilityContext] | None
        ] = queue.Queue()
        self._tts_generation = 0
        self._tts_generation_lock = threading.Lock()
        self._config_recovery_notice_emitted = False
        self._tts_thread = threading.Thread(target=self._tts_worker, daemon=True)
        self._tts_thread.start()

    def start(self) -> None:
        self._events.publish(EventType.RUNTIME_READY, {"session_id": self._session_id})
        self._events.publish(EventType.SETUP_CHECK_COMPLETED, self.setup_snapshot())
        self._publish_config_recovery_notice_if_needed()
        self._avatar.set_state("idle")
        self._schedule_memory_curation(force=True)

    def submit_user_text(
        self,
        text: str,
        *,
        cancellation_token: int | None = None,
        parent_trace_id: str = "",
    ) -> None:
        if self._shutdown_event.is_set():
            return
        message = text.strip()
        if not message:
            return
        turn_token = (
            self.turn_cancellation_token()
            if cancellation_token is None
            else cancellation_token
        )
        if self._turn_cancelled(turn_token):
            self._events.publish(EventType.TURN_STATUS, {"status": "idle", "message": "已中断"})
            return
        if not self._turn_lock.acquire(blocking=False):
            self._events.publish(
                EventType.TURN_REJECTED,
                {"reason": "turn_already_running", "message": message},
            )
            return
        self._turn_active.set()
        trace_id = new_trace_id()
        turn_id = new_turn_id()
        with observability_scope(
            trace_id=trace_id,
            parent_trace_id=parent_trace_id,
            session_id=self._session_id,
            turn_id=turn_id,
            operation="companion_turn",
        ):
            try:
                self._run_turn(message, turn_token)
            except Exception as exc:
                self._publish_turn_failure(exc)
            finally:
                try:
                    try:
                        self._avatar.set_state("idle")
                    finally:
                        self._turn_count += 1
                        self._events.publish(
                            EventType.TURN_FINISHED,
                            {
                                "session_id": self._session_id,
                                "trace_id": trace_id,
                                "parent_trace_id": parent_trace_id,
                                "turn_id": turn_id,
                            },
                        )
                finally:
                    self._turn_active.clear()
                    self._turn_lock.release()

    def _run_turn(self, message: str, cancellation_token: int) -> None:
        if self._turn_cancelled(cancellation_token):
            self._events.publish(EventType.TURN_STATUS, {"status": "idle", "message": "已中断"})
            return
        tts_generation = self._invalidate_tts()
        context = self._context()
        self._events.publish(
            EventType.TURN_STARTED,
            {
                "session_id": context.session_id,
                "trace_id": current_observability_context().trace_id,
                "parent_trace_id": current_observability_context().parent_trace_id,
                "turn_id": context.turn_id,
            },
        )
        self._events.publish(EventType.USER_MESSAGE_RECORDED, {"content": message})
        memory_pack = self._memory.build_memory_context_pack(message)
        session_context = (
            "new_session_recent_memory"
            if self._turn_count == 0 and memory_pack.recent_episodes.strip()
            else ""
        )
        session_resume_hint = memory_pack.session_resume_hint() if session_context else ""
        assessment = assess_companion_turn(
            message,
            agent_enabled=agent_mode_enabled(self.config),
            relationship_context=memory_pack.prompt_relationship_text(),
            preferences_context=memory_pack.preferences,
            instructions_context=memory_pack.instructions,
            episodes_context=memory_pack.prompt_episodes_text(),
            session_context=session_context,
        )
        self._events.publish(EventType.COMPANION_TURN_ASSESSED, assessment.to_event_payload())
        if session_resume_hint:
            self._events.publish(
                EventType.SESSION_RESUME_HINT_BUILT,
                {
                    "hint": session_resume_hint,
                    "source": "recent_episodes",
                    "session_context": session_context,
                },
            )
        self._events.publish(EventType.EMOTION_CHANGED, {"emotion": assessment.emotion})
        self._events.publish(EventType.TURN_STATUS, {"status": "thinking", "message": "正在思考"})
        assessment_motion = self._set_avatar_cue(assessment.avatar_cue)

        try:
            if self._turn_cancelled(cancellation_token):
                self._events.publish(EventType.TURN_STATUS, {"status": "idle", "message": "已中断"})
                return
            memory_command = handle_pending_memory_command(self._memory, message)
            if memory_command is not None:
                self._finish_memory_confirmation_reply(
                    context,
                    message,
                    memory_command.reply,
                    assessment,
                    task_state=memory_command.task_state,
                )
                self._queue_speech(
                    memory_command.reply,
                    tts_generation,
                    tts_style_for_assessment(assessment),
                )
                return

            runtime_command = runtime_command_from_message(
                message,
                cli_id=self.config.agent.cli_id,
            )
            if runtime_command is not None:
                if runtime_command.mode is not None or runtime_command.permission_mode is not None:
                    self.update_agent_settings(
                        mode=runtime_command.mode,
                        permission_mode=runtime_command.permission_mode,
                    )
                self._finish_direct_reply(context, message, runtime_command.reply, assessment)
                self._queue_speech(
                    runtime_command.reply,
                    tts_generation,
                    tts_style_for_assessment(assessment),
                )
                return

            agent_decision = None
            if agent_mode_enabled(self.config):
                if assessment.intent == "agent_request":
                    agent_decision = self._agent_decision(
                        context,
                        message,
                        assessment,
                        cancellation_token=cancellation_token,
                    )
                else:
                    self._publish_agent_chat_boundary_debug(assessment)
            if self._turn_cancelled(cancellation_token):
                self._events.publish(EventType.TURN_STATUS, {"status": "idle", "message": "已中断"})
                return
            if isinstance(agent_decision, AgentOperationRequest):
                agent_execution_token = self._agent_runtime.prepare_execution()
                if self._turn_cancelled(cancellation_token):
                    self._agent_runtime.cancel()
                    self._events.publish(
                        EventType.TURN_STATUS,
                        {"status": "idle", "message": "已中断"},
                    )
                    return
                self._run_agent_operation(
                    context,
                    message,
                    agent_decision,
                    assessment,
                    cancellation_token=cancellation_token,
                    agent_execution_token=agent_execution_token,
                    tts_generation=tts_generation,
                )
                return
            assistant_raw = ""
            assistant_message = ""
            last_motion = ""
            self._events.publish(EventType.ASSISTANT_MESSAGE_STARTED, {})
            for chunk in self._turns.stream_turn(
                context,
                message,
                assessment=assessment,
                should_stop=lambda: self._turn_cancelled(cancellation_token),
                on_context_pack=lambda pack: self._publish_context_pack_debug(
                    pack,
                    assessment,
                    phase="chat",
                ),
            ):
                if self._turn_cancelled(cancellation_token):
                    break
                assistant_raw += chunk
                assistant_message = strip_emotion_tags(assistant_raw)
                motion = motion_hint_from_text(assistant_raw)
                if motion and motion != last_motion:
                    last_motion = motion
                    self._avatar.set_state(motion, loop=False)
                self._events.publish(
                    EventType.ASSISTANT_MESSAGE_DELTA,
                    {"content": assistant_message, "delta": chunk},
                )

            if self._turn_cancelled(cancellation_token):
                self._events.publish(EventType.ASSISTANT_MESSAGE_INTERRUPTED, {"content": assistant_message})
                self._events.publish(EventType.TURN_STATUS, {"status": "idle", "message": "已中断"})
                return

            self._queue_speech(
                assistant_raw,
                tts_generation,
                tts_style_for_assessment(assessment),
            )
            if assistant_message:
                self._turns.record_turn(context, message, assistant_message)
                self._schedule_memory_curation()
            self._publish_assistant_finished(
                text=assistant_message,
                assessment=assessment,
                avatar_motion=last_motion or assessment_motion,
                task_state="chat_completed",
            )
            self._events.publish(EventType.TURN_STATUS, {"status": "idle", "message": "完成"})
        except Exception as exc:
            self._publish_turn_failure(exc)

    def _publish_turn_failure(self, exc: Exception) -> None:
        logger.error(
            "TURN FAILED | exception_type=%s",
            type(exc).__name__,
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        if isinstance(exc, ProviderRequestError):
            payload = {
                "kind": exc.kind,
                "exception_type": type(exc).__name__,
                "detail": exc.detail,
                "status_code": exc.status_code,
            }
        else:
            payload = {
                "kind": "unexpected",
                "exception_type": type(exc).__name__,
                "detail": str(exc),
                "status_code": 0,
            }
        self._events.publish(EventType.TURN_FAILED, payload)

    def interrupt(self) -> None:
        self._cancel_turns()
        self._stop_llm()
        self._agent_runtime.cancel()
        self._invalidate_tts()
        self._events.publish(EventType.TURN_STATUS, {"status": "idle", "message": "已中断"})
        self._avatar.set_state("idle")

    def cancel_audio(self) -> None:
        self.cancel_stt()
        self._invalidate_tts()

    def cancel_stt(self) -> None:
        with self._service_graph_lock:
            self._stt_cancellation_generation += 1
            stop_stt = getattr(self._providers.stt, "stop", None)
            if callable(stop_stt):
                stop_stt()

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

    def _stop_llm(self) -> None:
        stop_llm = getattr(self._providers.llm, "stop", None)
        if callable(stop_llm):
            stop_llm()

    def shutdown(self) -> None:
        with self._shutdown_lock:
            if self._shutdown_event.is_set():
                return
            self._shutdown_event.set()
        self._cancel_turns()
        self._stop_llm()
        self._agent_runtime.cancel()
        self._iteration_agent_runtime.cancel()
        self.cancel_audio()
        self._tts_queue.put(None)
        self._join_memory_curation()
        if self._tts_thread is not threading.current_thread():
            self._tts_thread.join(timeout=5)

    def _join_memory_curation(self) -> None:
        with self._memory_curation_lock:
            memory_curation_thread = self._memory_curation_thread
        if (
            memory_curation_thread is not None
            and memory_curation_thread is not threading.current_thread()
        ):
            memory_curation_thread.join(timeout=5)
        with self._memory_curation_lock:
            if self._memory_curation_thread is memory_curation_thread:
                self._memory_curation_thread = None
            self._memory_curation_force_requested = False

    def _schedule_memory_curation(self, *, force: bool = False) -> None:
        if self._shutdown_event.is_set():
            return
        if not force and self._memory_curator.pending_turn_count() < MEMORY_CURATION_BATCH_SIZE:
            return
        if force and self._memory_curator.pending_turn_count() == 0:
            return
        with self._memory_curation_lock:
            thread = self._memory_curation_thread
            if thread is not None and thread.is_alive():
                self._memory_curation_force_requested = self._memory_curation_force_requested or force
                return
            self._memory_curation_force_requested = False
            thread = threading.Thread(
                target=self._memory_curation_worker,
                args=(force,),
                daemon=True,
                name="lumina-memory-curator",
            )
            self._memory_curation_thread = thread
            thread.start()

    def _memory_curation_worker(self, force: bool) -> None:
        next_force = force
        while not self._shutdown_event.is_set():
            self._memory_curator.process_available(self._context(), force=next_force)
            with self._memory_curation_lock:
                if self._memory_curation_force_requested:
                    self._memory_curation_force_requested = False
                    next_force = True
                    continue
                self._memory_curation_thread = None
                return

    def _context(self) -> CompanionContext:
        companion = self.config.companion
        observability = current_observability_context()
        return CompanionContext(
            user_id=companion.user_id,
            user_name=companion.user_name,
            character_id=companion.character_id,
            session_id=self._session_id,
            turn_id=observability.turn_id,
            trace_id=observability.trace_id,
            parent_trace_id=observability.parent_trace_id,
        )

    def _effective_system_prompt(self, config: AppConfig | None = None) -> str:
        active_config = config or self.config
        template = active_config.companion.system_prompt.strip() or DEFAULT_SYSTEM_PROMPT
        return render_system_prompt(template, name=self._avatar.display_name)

    def _effective_chat_system_prompt(self, config: AppConfig | None = None) -> str:
        sections = [self._effective_system_prompt(config), COMPANION_RESPONSE_PROTOCOL]
        return "\n\n".join(section for section in sections if section)

    @property
    def config(self) -> AppConfig:
        return self._config_service.config

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def config_path(self) -> Path | None:
        return self._config_service.path

    def diagnostic_snapshot(self) -> dict[str, object]:
        return {
            "session_id": self._session_id,
            "turn_count": self._turn_count,
            "turn_active": self._turn_active.is_set(),
            "stt_session_active": self.stt_session_active(),
            "capabilities": self.capability_snapshot(),
            "setup": self.setup_snapshot(),
            "memory": {
                "active_items": len(self.memory_items()),
                "pending_items": len(self.memory_items(include_pending=True))
                - len(self.memory_items()),
                "audit_records": len(self._memory.memory_audit()),
            },
        }

    def memory_snapshot(self) -> dict[str, str]:
        pack = self._memory.build_memory_context_pack("")
        return {
            "context": pack.full_text(),
            "profile": pack.profile,
            "relationship": pack.relationship,
            "relationship_summary": pack.relationship_summary,
            "relationship_card": pack.relationship_card,
            "preferences": pack.preferences,
            "instructions": pack.instructions,
            "episodes": pack.episodes,
            "recent_episodes": pack.recent_episodes,
            "session_resume_hint": pack.session_resume_hint(),
        }

    def recent_history(
        self,
        limit: int = 50,
        *,
        before: str | None = None,
    ) -> list[dict[str, object]]:
        return self._memory.list_recent_turns(limit, before=before)

    def history_dates(self) -> list[str]:
        return self._memory.history_dates()

    def history_for_date(self, day: str) -> list[dict[str, object]]:
        return self._memory.history_for_date(day)

    def clear_conversation_history(self) -> int:
        if not self._turn_lock.acquire(blocking=False):
            raise RuntimeError("Conversation history cannot be cleared while a turn is running.")
        try:
            self._stop_llm()
            self._join_memory_curation()
            cleared = self._memory.clear_history()
            self._memory_curator.reset_state()
            return cleared
        finally:
            self._turn_lock.release()

    def memory_items(
        self,
        *,
        include_pending: bool = False,
        include_archived: bool = False,
    ) -> list[dict[str, str]]:
        return self._memory.list_memory_items(
            include_pending=include_pending,
            include_archived=include_archived,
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

    def create_memory_item(self, *, category: str, content: str) -> str:
        with self._memory_operation_scope("memory_create"):
            return self._memory.create_memory_item(
                category=category,
                content=content,
                source="control_window",
            )

    def archive_memory_item(self, memory_id: str) -> bool:
        with self._memory_operation_scope("memory_archive"):
            return self._memory.archive_memory_item(memory_id, source="control_window")

    def confirm_memory_item(self, memory_id: str) -> bool:
        with self._memory_operation_scope("memory_confirm"):
            return self._memory.confirm_memory_item(memory_id, source="control_window")

    def confirm_pending_memory_items(self) -> list[dict[str, str]]:
        with self._memory_operation_scope("memory_confirm_all"):
            return self._memory.confirm_pending_memories()

    def archive_pending_memory_items(self) -> list[dict[str, str]]:
        with self._memory_operation_scope("memory_archive_all"):
            return self._memory.archive_pending_memories()

    def update_memory_item_content(self, memory_id: str, content: str) -> bool:
        with self._memory_operation_scope("memory_update"):
            return self._memory.update_memory_item_content(
                memory_id,
                content,
                source="control_window",
            )

    def rebuild_memory_index(self) -> int:
        with self._memory_operation_scope("memory_index_rebuild"):
            return self._memory.rebuild_index()

    def _memory_operation_scope(self, operation: str):
        current_trace = current_observability_context()
        return observability_scope(
            trace_id=current_trace.trace_id or new_trace_id("trace_memory"),
            session_id=self._session_id,
            operation=operation,
        )

    def capability_snapshot(self) -> dict[str, dict[str, object]]:
        status = self._providers.capability_status()
        status["agent"] = self._agent_runtime.capability_status()
        return status

    def setup_snapshot(self) -> dict[str, object]:
        agent = self.config.agent
        agent_is_enabled = agent_mode_enabled(self.config)
        chat_profile = resolve_profile(self.config.ai, self.config.ai.chat_profile_id)
        execution_profile = resolve_profile(self.config.ai, self.config.ai.execution_profile_id)
        workspace = ensure_workspace_root(self._agent_runtime.workspace_root)
        required_tools: dict[str, dict[str, object]] = {}
        if agent_is_enabled:
            default_command = default_agent_cli_argv(agent.cli_id)
            executable = str(default_command[0]) if default_command else agent.cli_id
            required_tools[executable] = tool_availability(executable)
        return {
            "tools": required_tools,
            "workspace_exists": bool(workspace.get("exists")),
            "workspace_required": agent_is_enabled,
            "workspace": workspace,
            "chat_provider": {
                "profile_id": self.config.ai.chat_profile_id,
                "name": chat_profile.name if chat_profile is not None else "",
                "model": chat_profile.chat_model if chat_profile is not None else "",
                "endpoint": chat_profile.chat_endpoint if chat_profile is not None else "",
                "configured": bool(
                    chat_profile is not None
                    and (
                        chat_profile.provider_id == "echo"
                        or (
                            chat_profile.chat_model
                            and chat_profile.chat_endpoint
                        )
                    )
                ),
            },
            "execution": {
                "cli_id": agent.cli_id,
                "auth_mode": agent.auth_mode,
                "required": agent_is_enabled,
                "profile_id": self.config.ai.execution_profile_id,
                "name": execution_profile.name if execution_profile is not None else "",
                "configured": bool(
                    not agent_is_enabled
                    or agent.auth_mode == "account"
                    or (
                        execution_profile is not None
                        and bool(execution_profile.api_key)
                        and profile_supports_cli(execution_profile, agent.cli_id)
                    )
                ),
            },
        }

    def available_agent_tools(self) -> list[str]:
        return self._agent_runtime.available_tools()

    def run_agent_task(self, *, goal: str, actions: list[AgentAction]) -> AgentTaskResult:
        return self._agent_runtime.run_actions(goal=goal.strip(), actions=actions)

    def answer_agent_permission(self, question_id: str, answer: str) -> bool:
        return self._agent_runtime.answer_permission(question_id, answer)

    def update_app_language(self, language: str) -> None:
        self.apply_config_patch({"app": {"language": language}}, persist=False)

    def clear_config_recovery_status(self) -> None:
        self._config_service.clear_recovery_status()
        self._config_recovery_notice_emitted = False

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
        if not self._turn_lock.acquire(blocking=False):
            raise RuntimeError("Settings cannot be changed while a turn is running.")
        try:
            with self._service_graph_lock:
                if self._stt_session_active:
                    raise RuntimeError(
                        "Settings cannot be changed while a voice input session is active."
                    )
                return self._apply_config_patch_locked(patch, persist=persist)
        finally:
            self._turn_lock.release()

    def _apply_config_patch_locked(self, patch: dict[str, object], *, persist: bool) -> Path | None:
        previous = self.config
        next_config = self._config_service.update(patch, persist=persist)
        agent_changed = next_config.agent != previous.agent
        ai_changed = next_config.ai != previous.ai
        providers_changed = next_config.providers != previous.providers
        memory_changed = next_config.memory != previous.memory
        prompt_changed = next_config.companion.system_prompt != previous.companion.system_prompt
        character_changed = next_config.companion.character_id != previous.companion.character_id
        display_name_changed = next_config.companion.display_name != previous.companion.display_name

        if providers_changed or ai_changed or memory_changed:
            self._stop_llm()
            self._join_memory_curation()
        if providers_changed or ai_changed:
            stop_stt = getattr(self._providers.stt, "stop", None)
            if callable(stop_stt):
                stop_stt()
            self._invalidate_tts()
            self._providers = ProviderRegistry(next_config)
        if memory_changed:
            if next_config.memory.path != previous.memory.path:
                self._memory = MemoryService(
                    store=MarkdownMemoryStore(next_config.memory.path),
                    event_bus=self._events,
                    recent_turn_limit=next_config.memory.recent_turn_limit,
                )
            else:
                self._memory.reconfigure(
                    recent_turn_limit=next_config.memory.recent_turn_limit,
                )
        if character_changed:
            manifest = load_avatar_manifest(
                resolve_avatar_manifest_path(next_config.companion.character_id)
            )
            self._avatar.set_sprite_player(SpritePlayer(manifest))
        if character_changed or display_name_changed:
            self._avatar.set_display_name(next_config.companion.display_name)
        if (
            providers_changed
            or ai_changed
            or memory_changed
            or prompt_changed
            or character_changed
            or display_name_changed
        ):
            self._turns = TurnService(
                memory=self._memory,
                providers=self._providers,
                system_prompt=self._effective_chat_system_prompt(next_config),
            )
        if providers_changed or ai_changed or memory_changed:
            self._memory_curator = MemoryCurator(
                memory=self._memory,
                provider=self._providers.llm,
                llm_lock=self._providers.llm_lock,
            )
        if agent_changed or ai_changed or memory_changed:
            self._replace_agent_runtimes()
        if character_changed or display_name_changed:
            self._avatar.set_state("idle")
        audit = append_config_audit(
            data_dir=next_config.app.data_dir,
            config_path=self._config_service.path,
            before=previous,
            after=next_config,
            persisted=persist,
        )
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
        mode: str | None = None,
        workspace_root: str | Path | None = None,
        cli_id: str | None = None,
        auth_mode: str | None = None,
        permission_mode: str | None = None,
    ) -> None:
        if not self._turn_lock.acquire(blocking=False):
            raise RuntimeError("Agent settings cannot be changed while another turn is running.")
        try:
            with self._service_graph_lock:
                if self._stt_session_active:
                    raise RuntimeError(
                        "Agent settings cannot be changed while a voice input session is active."
                    )
                self._update_agent_settings_locked(
                    mode=mode,
                    workspace_root=workspace_root,
                    cli_id=cli_id,
                    auth_mode=auth_mode,
                    permission_mode=permission_mode,
                )
        finally:
            self._turn_lock.release()

    def _update_agent_settings_locked(
        self,
        *,
        mode: str | None,
        workspace_root: str | Path | None,
        cli_id: str | None,
        auth_mode: str | None,
        permission_mode: str | None,
    ) -> None:
        current = self.config.agent
        next_mode = normalize_agent_mode(mode if mode is not None else current.mode)
        next_workspace_root = Path(workspace_root) if workspace_root is not None else current.workspace_root
        next_agent = replace(
            current,
            mode=next_mode,
            workspace_root=next_workspace_root,
            cli_id=cli_id if cli_id is not None else current.cli_id,
            auth_mode=auth_mode if auth_mode is not None else current.auth_mode,
            permission_mode=permission_mode if permission_mode is not None else current.permission_mode,
        )
        self._config_service.update({"agent": next_agent.__dict__}, persist=False)
        self._replace_agent_runtimes()

    def _replace_agent_runtimes(self) -> None:
        self._agent_runtime.cancel()
        self._iteration_agent_runtime.cancel()
        next_agent = self.config.agent
        self._agent_runtime = AgentRuntimeService(
            cli_id=next_agent.cli_id,
            events=self._events,
            memory=self._memory,
            workspace_root=next_agent.workspace_root,
            allow_shell=False,
            command_timeout_seconds=next_agent.command_timeout_seconds,
            cli_config=resolve_cli_provider_config(
                self.config.ai,
                next_agent.cli_id,
                next_agent.auth_mode,
            ),
            permission_mode=next_agent.permission_mode,
        )
        self._iteration_agent_runtime = AgentRuntimeService(
            cli_id=next_agent.cli_id,
            events=self._events,
            memory=self._memory,
            workspace_root=next_agent.workspace_root,
            allow_shell=True,
            command_timeout_seconds=next_agent.command_timeout_seconds,
            cli_config=resolve_cli_provider_config(
                self.config.ai,
                next_agent.cli_id,
                next_agent.auth_mode,
            ),
            permission_mode=next_agent.permission_mode,
        )
        self._project_iteration = ProjectIterationService(agent_runtime=self._iteration_agent_runtime)

    def _agent_decision(
        self,
        context: CompanionContext,
        message: str,
        assessment: CompanionTurnAssessment,
        *,
        cancellation_token: int,
    ) -> AgentOperationRequest | None:
        del context, assessment
        if self._turn_cancelled(cancellation_token):
            return None
        decision = agent_operation_from_message(message)
        source = "explicit_command" if decision is not None else "execution_cli"
        if decision is None:
            decision = AgentOperationRequest(goal=message.strip(), actions=[])
        self._publish_agent_decision_debug(
            decision,
            source=source,
            raw_decision="",
        )
        return decision

    def _finish_memory_confirmation_reply(
        self,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
        assessment: CompanionTurnAssessment,
        *,
        task_state: str,
    ) -> None:
        self._events.publish(EventType.ASSISTANT_MESSAGE_STARTED, {})
        self._events.publish(
            EventType.ASSISTANT_MESSAGE_DELTA,
            {"content": assistant_message, "delta": assistant_message},
        )
        self._turns.record_turn(context, user_message, assistant_message)
        self._schedule_memory_curation()
        self._publish_assistant_finished(
            text=assistant_message,
            assessment=assessment,
            avatar_motion=self._set_avatar_cue(assessment.avatar_cue),
            task_state=task_state,
        )
        self._events.publish(EventType.TURN_STATUS, {"status": "idle", "message": "完成"})

    def _finish_direct_reply(
        self,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
        assessment: CompanionTurnAssessment,
    ) -> None:
        self._events.publish(EventType.ASSISTANT_MESSAGE_STARTED, {})
        self._events.publish(
            EventType.ASSISTANT_MESSAGE_DELTA,
            {"content": assistant_message, "delta": assistant_message},
        )
        self._turns.record_turn(context, user_message, assistant_message)
        self._schedule_memory_curation()
        self._publish_assistant_finished(
            text=assistant_message,
            assessment=assessment,
            avatar_motion=self._set_avatar_cue(assessment.avatar_cue),
            task_state="direct_reply",
        )
        self._events.publish(EventType.TURN_STATUS, {"status": "idle", "message": "完成"})

    def _run_agent_operation(
        self,
        context: CompanionContext,
        user_message: str,
        request: AgentOperationRequest,
        assessment: CompanionTurnAssessment,
        *,
        cancellation_token: int,
        agent_execution_token: int,
        tts_generation: int,
    ) -> str | None:
        task_id = f"task_{uuid4().hex[:12]}"
        with observability_scope(task_id=task_id, operation="agent_task"):
            return self._run_agent_operation_traced(
                context,
                user_message,
                request,
                assessment,
                cancellation_token=cancellation_token,
                agent_execution_token=agent_execution_token,
                task_id=task_id,
                tts_generation=tts_generation,
            )

    def _run_agent_operation_traced(
        self,
        context: CompanionContext,
        user_message: str,
        request: AgentOperationRequest,
        assessment: CompanionTurnAssessment,
        *,
        cancellation_token: int,
        agent_execution_token: int,
        task_id: str,
        tts_generation: int,
    ) -> str | None:
        if self._turn_cancelled(cancellation_token) or self._agent_runtime.is_execution_cancelled(
            agent_execution_token
        ):
            return None
        self._events.publish(EventType.ASSISTANT_MESSAGE_STARTED, {})
        agent_context = agent_cli_context_prompt(
            self._turns.build_context_pack(user_message, assessment=assessment),
            system_prompt=self._effective_system_prompt(),
        )
        if self._turn_cancelled(cancellation_token):
            self._agent_runtime.cancel()
        if self._turn_cancelled(cancellation_token) or self._agent_runtime.is_execution_cancelled(
            agent_execution_token
        ):
            self._events.publish(EventType.ASSISTANT_MESSAGE_INTERRUPTED, {"content": ""})
            self._events.publish(EventType.TURN_STATUS, {"status": "idle", "message": "已中断"})
            return None
        task_result = self._agent_runtime.run(
            AgentExecutionRequest(
                goal=request.goal,
                task_id=task_id,
                user_message=user_message,
                actions=request.actions,
                context_prompt=agent_context,
            ),
            execution_token=agent_execution_token,
        )
        if (
            task_result.interrupted
            or self._turn_cancelled(cancellation_token)
            or self._agent_runtime.is_execution_cancelled(agent_execution_token)
        ):
            self._events.publish(EventType.ASSISTANT_MESSAGE_INTERRUPTED, {"content": ""})
            self._events.publish(EventType.TURN_STATUS, {"status": "idle", "message": "已中断"})
            return None
        assistant_speech, assistant_message, response_motion = self._agent_companion_reply(
            context,
            user_message,
            task_result,
            assessment,
            cancellation_token=cancellation_token,
        )
        if self._turn_cancelled(cancellation_token):
            self._events.publish(EventType.ASSISTANT_MESSAGE_INTERRUPTED, {"content": ""})
            self._events.publish(EventType.TURN_STATUS, {"status": "idle", "message": "已中断"})
            return None
        display_message = append_agent_artifact_links(assistant_message, task_result)
        self._events.publish(
            EventType.ASSISTANT_MESSAGE_DELTA,
            {"content": display_message, "delta": display_message},
        )
        self._turns.record_turn(context, user_message, display_message)
        self._schedule_memory_curation()
        self._publish_assistant_finished(
            text=display_message,
            assessment=assessment,
            avatar_motion=response_motion or self._set_avatar_cue(assessment.avatar_cue),
            task_state="agent_completed" if task_result.ok else "agent_failed",
            artifacts=task_result.artifacts,
        )
        self._events.publish(EventType.TURN_STATUS, {"status": "idle", "message": "完成"})
        self._queue_speech(
            assistant_speech,
            tts_generation,
            tts_style_for_assessment(assessment),
        )
        return assistant_speech

    def _agent_companion_reply(
        self,
        context: CompanionContext,
        user_message: str,
        task_result: AgentTaskResult,
        assessment: CompanionTurnAssessment,
        *,
        cancellation_token: int,
    ) -> tuple[str, str, str]:
        fallback = format_agent_companion_fallback(task_result)
        provider_id = str(getattr(self._providers.llm, "provider_id", ""))
        if provider_id == "echo":
            return fallback, fallback, ""
        system_prompt = "\n\n".join(
            (self._effective_chat_system_prompt(), AGENT_RESULT_RESPONSE_PROTOCOL)
        )
        pack = self._turns.build_context_pack(
            user_message,
            assessment=assessment,
            system_prompt=system_prompt,
        )
        pack = replace(
            pack,
            request_purpose="agent_result_response",
            user_message=agent_result_handoff_prompt(user_message, task_result),
            capability_boundary=(
                "本轮 Agent 操作已经执行完毕。只能依据交接结果汇报，不得新增、重试或声称其他本地操作。"
            ),
        )
        self._publish_context_pack_debug(pack, assessment, phase="agent_result_response")
        try:
            raw = self._turns.generate_reply(
                context,
                pack,
                should_stop=lambda: self._turn_cancelled(cancellation_token),
            ).strip()
        except Exception:
            logger.exception("AGENT RESULT RESPONSE FAILED; using deterministic fallback")
            raw = ""
        if not raw:
            return fallback, fallback, ""
        message = strip_emotion_tags(raw).strip() or fallback
        motion = motion_hint_from_text(raw)
        if motion:
            self._avatar.set_state(motion, loop=False)
        return raw, message, motion

    def _publish_assistant_finished(
        self,
        *,
        text: str,
        assessment: CompanionTurnAssessment,
        avatar_motion: str,
        task_state: str,
        artifacts: tuple[AgentArtifact, ...] = (),
    ) -> None:
        response = CompanionResponse(
            text=text,
            emotion=assessment.emotion,
            avatar_motion=avatar_motion,
            tts_style=tts_style_for_assessment(assessment),
            memory_updates=[],
            memory_update_categories=[],
            memory_update_details=[],
            task_state=task_state,
            assessment=assessment.to_event_payload(),
            artifacts=[artifact.to_dict() for artifact in artifacts],
        )
        self._events.publish(EventType.ASSISTANT_MESSAGE_FINISHED, response.to_event_payload())

    def run_project_iteration_checks(
        self,
        checks: list[IterationCheck] | None = None,
    ) -> ProjectIterationResult:
        return self._project_iteration.run_checks(checks=checks)

    def stt_available(self) -> bool:
        return self._providers.stt.available

    def stt_unavailable_reason(self) -> str:
        return str(getattr(self._providers.stt, "unavailable_reason", ""))

    def stt_model_ready(self) -> bool:
        return bool(getattr(self._providers.stt, "model_ready", True))

    def stt_cancellation_token(self) -> int:
        with self._service_graph_lock:
            return self._stt_cancellation_generation

    def start_stt_session(self, cancellation_token: int) -> None:
        with self._service_graph_lock:
            if cancellation_token != self._stt_cancellation_generation:
                raise InterruptedError("Voice input session was cancelled before it started.")
            if self._stt_session_active:
                raise RuntimeError("A voice input session is already active.")
            self._stt_session_active = True
            self._stt_trace_id = new_trace_id("trace_stt")
            start_stt = getattr(self._providers.stt, "start", None)
            try:
                if callable(start_stt):
                    start_stt()
            except Exception:
                self._stt_session_active = False
                self._stt_trace_id = ""
                raise

    def finish_stt_session(self) -> None:
        with self._service_graph_lock:
            self._stt_session_active = False
            self._stt_trace_id = ""

    def stt_session_active(self) -> bool:
        with self._service_graph_lock:
            return self._stt_session_active

    def stt_trace_id(self) -> str:
        with self._service_graph_lock:
            return self._stt_trace_id

    def transcribe_user_audio(self, audio_data: object) -> str:
        trace_id = self._stt_trace_id or new_trace_id("trace_stt")
        with observability_scope(
            trace_id=trace_id,
            session_id=self._session_id,
            turn_id="",
            task_id="",
            operation="stt",
        ):
            return self._transcribe_user_audio_traced(audio_data)

    def _transcribe_user_audio_traced(self, audio_data: object) -> str:
        stt = self._providers.stt
        if not stt.available:
            reason = str(getattr(stt, "unavailable_reason", "")) or "STT is disabled."
            raise RuntimeError(reason)
        provider = stt.provider_id
        audio_size = len(audio_data) if isinstance(audio_data, (bytes, bytearray, memoryview)) else 0
        self._events.publish(
            EventType.STT_STARTED,
            {"provider": provider, "audio_type": type(audio_data).__name__, "audio_bytes": audio_size},
        )
        try:
            text = stt.transcribe_audio(audio_data).strip()
            if should_ignore_stt_text(text):
                self._events.publish(EventType.STT_FINISHED, {"provider": provider, "text": ""})
                return ""
            self._events.publish(EventType.STT_FINISHED, {"provider": provider, "text": text})
            return text
        except Exception as exc:
            logger.error(
                "STT FAILED | exception_type=%s",
                type(exc).__name__,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            self._events.publish(EventType.RUNTIME_ERROR, {"message": f"STT failed: {exc}"})
            raise

    def play_avatar_motion(self, motion: str, *, loop: bool | None = None) -> int:
        return self._avatar.set_state(motion, loop=loop)

    def return_avatar_idle(self) -> None:
        self._avatar.set_state("idle")

    def _set_avatar_cue(self, cue: str) -> str:
        self._avatar.set_companion_cue(cue)
        return self._avatar.state

    def _publish_context_pack_debug(
        self,
        pack: ContextPack,
        assessment: CompanionTurnAssessment,
        *,
        phase: str,
    ) -> None:
        self._events.publish(
            EventType.CONTEXT_PACK_BUILT,
            _context_pack_debug_payload(pack, assessment=assessment, phase=phase),
        )

    def _publish_agent_decision_debug(
        self,
        decision: AgentOperationRequest | None,
        *,
        source: str,
        raw_decision: str,
    ) -> None:
        self._events.publish(
            EventType.AGENT_DECISION_MADE,
            agent_decision_debug_payload(decision, source=source, raw_decision=raw_decision),
        )

    def _publish_agent_chat_boundary_debug(self, assessment: CompanionTurnAssessment) -> None:
        self._events.publish(EventType.AGENT_DECISION_MADE, agent_chat_boundary_payload(assessment))

    def _queue_speech(self, text: str, generation: int, style: str) -> None:
        if self._shutdown_event.is_set():
            return
        message = clean_spoken_text(text)
        if not message or not self._providers.tts.available:
            return
        chunks = speech_chunks(message)
        trace_context = current_observability_context()
        for index, chunk in enumerate(chunks, start=1):
            self._tts_queue.put((generation, chunk, style, index, len(chunks), trace_context))

    def _tts_worker(self) -> None:
        while True:
            item = self._tts_queue.get()
            try:
                if item is None:
                    return
                generation, text, style, chunk_index, chunk_count, trace_context = item
                if generation != self._current_tts_generation():
                    continue
                with observability_scope(
                    trace_id=trace_context.trace_id,
                    parent_trace_id=trace_context.parent_trace_id,
                    session_id=trace_context.session_id,
                    turn_id=trace_context.turn_id,
                    task_id=trace_context.task_id,
                    operation="tts",
                ):
                    self._speak_assistant_message(
                        text,
                        generation,
                        style,
                        chunk_index=chunk_index,
                        chunk_count=chunk_count,
                    )
            finally:
                self._tts_queue.task_done()

    def _drain_tts_queue(self) -> None:
        while True:
            try:
                self._tts_queue.get_nowait()
            except queue.Empty:
                return
            else:
                self._tts_queue.task_done()

    def _stop_tts(self) -> None:
        stop = getattr(self._providers.tts, "stop", None)
        if callable(stop):
            stop()

    def _invalidate_tts(self) -> int:
        with self._tts_generation_lock:
            self._tts_generation += 1
            generation = self._tts_generation
        self._drain_tts_queue()
        self._stop_tts()
        return generation

    def _current_tts_generation(self) -> int:
        with self._tts_generation_lock:
            return self._tts_generation

    def _speak_assistant_message(
        self,
        assistant_message: str,
        generation: int,
        style: str,
        *,
        chunk_index: int,
        chunk_count: int,
    ) -> None:
        tts = self._providers.tts
        if (
            self._shutdown_event.is_set()
            or not tts.available
            or generation != self._current_tts_generation()
        ):
            return

        start = getattr(tts, "start", None)
        try:
            if callable(start):
                start()
        except Exception as exc:
            logger.error(
                "TTS START FAILED | exception_type=%s",
                type(exc).__name__,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            self._events.publish(EventType.RUNTIME_ERROR, {"message": f"TTS failed to start: {exc}"})
            return
        if self._shutdown_event.is_set() or generation != self._current_tts_generation():
            stop = getattr(tts, "stop", None)
            if callable(stop):
                stop()
            return

        speech_duration_ms = estimate_speech_duration_ms(assistant_message)
        self._events.publish(
            EventType.TTS_STARTED,
            {
                "provider": tts.provider_id,
                "estimated_duration_ms": speech_duration_ms,
                "style": style,
                "chunk_index": chunk_index,
                "chunk_count": chunk_count,
                "generation": generation,
            },
        )
        self._avatar.set_state("speaking", loop=False, duration_ms=speech_duration_ms)
        try:
            tts.speak(assistant_message, style=style)
        except Exception as exc:
            logger.error(
                "TTS FAILED | exception_type=%s",
                type(exc).__name__,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            self._events.publish(EventType.RUNTIME_ERROR, {"message": f"TTS failed: {exc}"})
        finally:
            self._events.publish(
                EventType.TTS_FINISHED,
                {
                    "provider": tts.provider_id,
                    "generation": generation,
                    "chunk_index": chunk_index,
                    "chunk_count": chunk_count,
                },
            )


def _context_pack_debug_payload(
    pack: ContextPack,
    *,
    assessment: CompanionTurnAssessment,
    phase: str,
) -> dict[str, object]:
    response_strategy = (
        assessment.response_strategy.to_dict()
        if assessment.response_strategy is not None
        else {}
    )
    sections = {
        "recent_turns": pack.conversation_text(),
        "continuity_context": pack.continuity_context,
        "profile_context": pack.profile_context,
        "relationship_context": pack.relationship_context,
        "preferences_context": pack.preferences_context,
        "instructions_context": pack.instructions_context,
        "episodes_context": pack.episodes_context,
        "companion_state": pack.companion_state,
        "capability_boundary": pack.capability_boundary,
    }
    return {
        "phase": phase,
        "intent": assessment.intent,
        "emotion": assessment.emotion,
        "response_style": assessment.response_style,
        "response_strategy": response_strategy,
        "user_message_chars": len(pack.user_message),
        "input_token_budget": pack.input_token_budget,
        "input_token_estimate": pack.input_token_estimate,
        "section_lengths": {key: len(value.strip()) for key, value in sections.items()},
        "section_present": {key: bool(value.strip()) for key, value in sections.items()},
        "previews": {
            key: _debug_preview(value)
            for key, value in sections.items()
            if value.strip()
        },
    }


def _debug_preview(value: str, limit: int = 160) -> str:
    text = re.sub(r"\s+", " ", value.strip())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"
