from __future__ import annotations

import json
import queue
import re
import shlex
import shutil
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.companion.action_executor import AgentAction
from lumina_lite.companion.assessment import CompanionTurnAssessment, assess_companion_turn
from lumina_lite.companion.agent_runtime import AgentExecutionRequest, AgentRuntimeService
from lumina_lite.companion.agent_runtime import LOCAL_TOOLS_ENGINE
from lumina_lite.companion.agent_task_service import (
    AgentTaskResult,
    agent_failure_label,
    agent_failure_next_step,
)
from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.project_iteration import (
    IterationCheck,
    ProjectIterationResult,
    ProjectIterationService,
)
from lumina_lite.companion.response import CompanionResponse
from lumina_lite.companion.turn_service import TurnService
from lumina_lite.config.models import AppConfig, ConfigRecoveryStatus
from lumina_lite.memory.schemas import MemoryCapture
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry


EMOTION_TAGS = {
    "joy",
    "happy",
    "sad",
    "angry",
    "surprised",
    "surprise",
    "neutral",
    "thinking",
    "shy",
    "love",
    "sleepy",
    "confused",
    "serious",
    "embarrassed",
    "wave",
    "listening",
}

SPEECH_CHUNK_TARGET_CHARS = 80
SPEECH_CHUNK_HARD_LIMIT_CHARS = 140


@dataclass(frozen=True)
class AgentOperationRequest:
    goal: str
    actions: list[AgentAction]


@dataclass(frozen=True)
class AgentDirectReply:
    content: str


@dataclass(frozen=True)
class RuntimeCommand:
    reply: str
    mode: str | None = None
    permission_mode: str | None = None


class CompanionRuntime:
    def __init__(
        self,
        *,
        config: AppConfig,
        event_bus: EventBus,
        memory: MemoryService,
        providers: ProviderRegistry,
        avatar_director: AvatarDirector,
    ) -> None:
        self._config = config
        self._events = event_bus
        self._avatar = avatar_director
        self._memory = memory
        self._providers = providers
        self._turns = TurnService(
            memory=memory,
            providers=providers,
            system_prompt=config.companion.system_prompt,
        )
        self._agent_runtime = AgentRuntimeService(
            engine=config.agent.engine,
            events=event_bus,
            memory=memory,
            workspace_root=config.agent.workspace_root,
            allow_shell=config.agent.allow_shell,
            command_timeout_seconds=config.agent.command_timeout_seconds,
            cli_command=config.agent.cli_command,
            cli_config=config.agent.cli_config(),
            permission_mode=config.agent.permission_mode,
        )
        self._iteration_agent_runtime = AgentRuntimeService(
            engine=LOCAL_TOOLS_ENGINE,
            events=event_bus,
            memory=memory,
            workspace_root=config.agent.workspace_root,
            allow_shell=config.agent.allow_shell,
            command_timeout_seconds=config.agent.command_timeout_seconds,
        )
        self._project_iteration = ProjectIterationService(agent_runtime=self._iteration_agent_runtime)
        self._session_id = f"session_{uuid4().hex[:12]}"
        self._turn_count = 0
        self._interrupt_event = threading.Event()
        self._tts_queue: queue.Queue[tuple[int, str, str, int, int] | None] = queue.Queue()
        self._tts_generation = 0
        self._tts_generation_lock = threading.Lock()
        self._onboarding_hint_emitted = False
        self._config_recovery_notice_emitted = False
        self._tts_thread = threading.Thread(target=self._tts_worker, daemon=True)
        self._tts_thread.start()

    def start(self) -> None:
        self._events.publish("runtime_ready", {"session_id": self._session_id})
        self._events.publish("setup_check_completed", self.setup_snapshot())
        self._publish_config_recovery_notice_if_needed()
        self._publish_onboarding_hint_if_needed()
        self._avatar.set_state("idle")

    def submit_user_text(self, text: str) -> None:
        message = text.strip()
        if not message:
            return

        self._interrupt_event.set()
        tts_generation = self._invalidate_tts()
        self._interrupt_event.clear()
        context = self._context()
        self._events.publish("turn_started", {"session_id": context.session_id})
        self._events.publish("user_message_recorded", {"content": message})
        memory_pack = self._memory.build_memory_context_pack(message)
        session_context = (
            "new_session_recent_memory"
            if self._turn_count == 0 and memory_pack.recent_episodes.strip()
            else ""
        )
        session_resume_hint = memory_pack.session_resume_hint() if session_context else ""
        assessment = assess_companion_turn(
            message,
            agent_enabled=_agent_mode_enabled(self._config),
            relationship_context=memory_pack.prompt_relationship_text(),
            preferences_context=memory_pack.preferences,
            instructions_context=memory_pack.instructions,
            episodes_context=memory_pack.prompt_episodes_text(),
            session_context=session_context,
        )
        self._events.publish("companion_turn_assessed", assessment.to_event_payload())
        if session_resume_hint:
            self._events.publish(
                "session_resume_hint_built",
                {
                    "hint": session_resume_hint,
                    "source": "recent_episodes",
                    "session_context": session_context,
                },
            )
        self._events.publish("emotion_changed", {"emotion": assessment.emotion})
        self._events.publish("turn_status", {"status": "thinking", "message": "正在思考"})
        assessment_motion = self._set_avatar_cue(assessment.avatar_cue)

        try:
            archived_memories = self._archive_pending_memories_if_requested(message)
            if archived_memories:
                assistant_message = _format_memory_batch_archive_reply(archived_memories)
                self._finish_memory_confirmation_reply(
                    context,
                    message,
                    assistant_message,
                    assessment,
                    task_state="memory_rejected",
                )
                self._queue_speech(assistant_message, tts_generation, _tts_style_for_assessment(assessment))
                return

            confirmed_memories = self._confirm_pending_memories_if_requested(message)
            if confirmed_memories:
                assistant_message = _format_memory_batch_confirmation_reply(confirmed_memories)
                self._finish_memory_confirmation_reply(
                    context,
                    message,
                    assistant_message,
                    assessment,
                    task_state="memory_confirmed",
                )
                self._queue_speech(assistant_message, tts_generation, _tts_style_for_assessment(assessment))
                return

            archived_memory = self._archive_pending_memory_if_requested(message)
            if archived_memory is not None:
                assistant_message = _format_memory_archive_reply(archived_memory)
                self._finish_memory_confirmation_reply(
                    context,
                    message,
                    assistant_message,
                    assessment,
                    task_state="memory_rejected",
                )
                self._queue_speech(assistant_message, tts_generation, _tts_style_for_assessment(assessment))
                return

            confirmed_memory = self._confirm_pending_memory_if_requested(message)
            if confirmed_memory is not None:
                assistant_message = _format_memory_confirmation_reply(confirmed_memory)
                self._finish_memory_confirmation_reply(
                    context,
                    message,
                    assistant_message,
                    assessment,
                    task_state="memory_confirmed",
                )
                self._queue_speech(assistant_message, tts_generation, _tts_style_for_assessment(assessment))
                return

            runtime_command = _runtime_command_from_message(message)
            if runtime_command is not None:
                if runtime_command.mode is not None or runtime_command.permission_mode is not None:
                    self.update_agent_settings(
                        mode=runtime_command.mode,
                        permission_mode=runtime_command.permission_mode,
                    )
                self._finish_direct_reply(context, message, runtime_command.reply, assessment)
                self._queue_speech(runtime_command.reply, tts_generation, _tts_style_for_assessment(assessment))
                return

            agent_decision = None
            if _agent_mode_enabled(self._config):
                if assessment.intent == "agent_request":
                    agent_decision = self._agent_decision(context, message, assessment)
                else:
                    self._publish_agent_chat_boundary_debug(assessment)
            if isinstance(agent_decision, AgentOperationRequest):
                assistant_message = self._run_agent_operation(context, message, agent_decision, assessment)
                self._queue_speech(assistant_message, tts_generation, _tts_style_for_assessment(assessment))
                return
            if isinstance(agent_decision, AgentDirectReply):
                self._finish_direct_reply(context, message, agent_decision.content, assessment)
                self._queue_speech(agent_decision.content, tts_generation, _tts_style_for_assessment(assessment))
                return

            assistant_raw = ""
            assistant_message = ""
            last_motion = ""
            self._events.publish("assistant_message_started", {})
            for chunk in self._turns.stream_turn(
                context,
                message,
                assessment=assessment,
                should_stop=self._interrupt_event.is_set,
                on_context_pack=lambda pack: self._publish_context_pack_debug(
                    pack,
                    assessment,
                    phase="chat",
                ),
            ):
                if self._interrupt_event.is_set():
                    break
                assistant_raw += chunk
                assistant_message = _strip_emotion_tags(assistant_raw)
                motion = _motion_hint_from_text(assistant_raw)
                if motion and motion != last_motion:
                    last_motion = motion
                    self._avatar.set_state(motion, loop=False)
                self._events.publish(
                    "assistant_message_delta",
                    {"content": assistant_message, "delta": chunk},
                )

            if self._interrupt_event.is_set():
                self._events.publish("assistant_message_interrupted", {"content": assistant_message})
                self._events.publish("turn_status", {"status": "idle", "message": "已中断"})
                return

            self._queue_speech(assistant_raw, tts_generation, _tts_style_for_assessment(assessment))
            memory_captures: list[MemoryCapture] = []
            if assistant_message:
                turn_id = self._turns.record_turn(context, message, assistant_message)
                memory_captures = self._memory.capture_companion_turn_memory(
                    user_message=message,
                    assistant_message=assistant_message,
                    assessment=assessment,
                    source=turn_id,
                )
            self._publish_assistant_finished(
                text=assistant_message,
                assessment=assessment,
                memory_updates=memory_captures,
                avatar_motion=last_motion or assessment_motion,
                task_state="chat_completed",
            )
            self._events.publish("turn_status", {"status": "idle", "message": "完成"})
        except Exception as exc:
            self._events.publish("runtime_error", {"message": str(exc)})
            self._events.publish("turn_status", {"status": "error", "message": str(exc)})
        finally:
            self._avatar.set_state("idle")
            self._turn_count += 1
            self._events.publish("turn_finished", {"session_id": context.session_id})

    def interrupt(self) -> None:
        self._interrupt_event.set()
        self._agent_runtime.cancel()
        self._invalidate_tts()
        self._events.publish("turn_status", {"status": "idle", "message": "已中断"})
        self._avatar.set_state("idle")

    def _context(self) -> CompanionContext:
        companion = self._config.companion
        return CompanionContext(
            user_id=companion.user_id,
            user_name=companion.user_name,
            character_id=companion.character_id,
            session_id=self._session_id,
        )

    @property
    def config(self) -> AppConfig:
        return self._config

    @property
    def session_id(self) -> str:
        return self._session_id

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
            "recent_turns": pack.recent_turns,
        }

    def recent_history(self, limit: int = 50) -> list[dict[str, object]]:
        return self._memory.list_recent_turns(limit)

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

    def _publish_onboarding_hint_if_needed(self) -> None:
        if self._onboarding_hint_emitted:
            return
        if self._turn_count > 0:
            return
        if self._memory.list_memory_items(include_pending=True, include_archived=True):
            return
        if self._memory.list_recent_turns(1):
            return
        self._onboarding_hint_emitted = True
        self._events.publish(
            "companion_onboarding_hint",
            {
                "session_id": self._session_id,
                "memory_store": "markdown",
                "memory_scope": "local",
                "agent_default": "chat",
                "agent_requires_authorized_folder": True,
            },
        )

    def _publish_config_recovery_notice_if_needed(self) -> None:
        if self._config_recovery_notice_emitted:
            return
        recovery = self._config.config_recovery
        if not recovery.recovered:
            return
        self._config_recovery_notice_emitted = True
        self._events.publish(
            "config_recovery_notice",
            {
                "session_id": self._session_id,
                "reason": recovery.reason,
                "source_path": recovery.source_path,
                "invalid_sections": list(recovery.invalid_sections),
            },
        )

    def reset_session_context(self) -> None:
        self._memory.reset_session_context()

    def create_memory_item(self, *, category: str, content: str) -> str:
        return self._memory.create_memory_item(
            category=category,
            content=content,
            source="control_window",
        )

    def archive_memory_item(self, memory_id: str) -> bool:
        return self._memory.archive_memory_item(memory_id)

    def confirm_memory_item(self, memory_id: str) -> bool:
        return self._memory.confirm_memory_item(memory_id)

    def confirm_pending_memory_items(self) -> list[dict[str, str]]:
        return self._memory.confirm_pending_memories()

    def archive_pending_memory_items(self) -> list[dict[str, str]]:
        return self._memory.archive_pending_memories()

    def update_memory_item_content(self, memory_id: str, content: str) -> bool:
        return self._memory.update_memory_item_content(memory_id, content)

    def rebuild_memory_index(self) -> int:
        return self._memory.rebuild_index()

    def capability_snapshot(self) -> dict[str, dict[str, object]]:
        status = self._providers.capability_status()
        status["agent"] = self._agent_runtime.capability_status()
        return status

    def setup_snapshot(self) -> dict[str, object]:
        agent = self._config.agent
        providers = self._config.providers
        workspace = _ensure_workspace_root(self._agent_runtime.workspace_root)
        return {
            "tools": {
                "node": _tool_available("node"),
                "git": _tool_available("git"),
                "claude": _tool_available("claude"),
                "codex": _tool_available("codex"),
            },
            "workspace_exists": bool(workspace.get("exists")),
            "workspace": workspace,
            "chat_api": {
                "platform": providers.llm_platform,
                "model": providers.llm_model,
                "base_url": providers.llm_base_url,
                "configured": bool(
                    providers.llm_model and (providers.llm_api_key or providers.llm_mode == "free_tier")
                ),
            },
            "task_api": {
                "engine": agent.engine,
                "platform": agent.cli_platform,
                "model": agent.cli_model,
                "base_url": agent.cli_base_url,
                "configured": bool(agent.engine == LOCAL_TOOLS_ENGINE or (agent.cli_model and agent.cli_base_url)),
            },
        }

    def available_agent_tools(self) -> list[str]:
        return self._agent_runtime.available_tools()

    def run_agent_task(self, *, goal: str, actions: list[AgentAction]) -> AgentTaskResult:
        return self._agent_runtime.run_actions(goal=goal.strip(), actions=actions)

    def answer_agent_permission(self, question_id: str, answer: str) -> bool:
        return self._agent_runtime.answer_permission(question_id, answer)

    def update_app_language(self, language: str) -> None:
        self._config = replace(self._config, app=replace(self._config.app, language=language))

    def clear_config_recovery_status(self) -> None:
        self._config = replace(
            self._config,
            config_recovery=ConfigRecoveryStatus(source_path=self._config.config_recovery.source_path),
        )
        self._config_recovery_notice_emitted = False

    def update_agent_settings(
        self,
        *,
        mode: str | None = None,
        workspace_root: str | Path | None = None,
        allow_shell: bool | None = None,
        engine: str | None = None,
        permission_mode: str | None = None,
        cli_command: str | None = None,
        cli_platform: str | None = None,
        cli_base_url: str | None = None,
        cli_api_key: str | None = None,
        cli_model: str | None = None,
        cli_heavy_model: str | None = None,
        cli_balanced_model: str | None = None,
        cli_light_model: str | None = None,
        cli_subagent_model: str | None = None,
        cli_effort_level: str | None = None,
    ) -> None:
        current = self._config.agent
        next_mode = _normalize_agent_mode(mode if mode is not None else current.mode)
        next_workspace_root = Path(workspace_root) if workspace_root is not None else current.workspace_root
        next_allow_shell = current.allow_shell if allow_shell is None else allow_shell
        next_agent = replace(
            current,
            mode=next_mode,
            workspace_root=next_workspace_root,
            allow_shell=next_allow_shell,
            engine=engine if engine is not None else current.engine,
            permission_mode=permission_mode if permission_mode is not None else current.permission_mode,
            cli_command=cli_command if cli_command is not None else current.cli_command,
            cli_platform=cli_platform if cli_platform is not None else current.cli_platform,
            cli_base_url=cli_base_url if cli_base_url is not None else current.cli_base_url,
            cli_api_key=cli_api_key if cli_api_key is not None else current.cli_api_key,
            cli_model=cli_model if cli_model is not None else current.cli_model,
            cli_heavy_model=cli_heavy_model if cli_heavy_model is not None else current.cli_heavy_model,
            cli_balanced_model=cli_balanced_model if cli_balanced_model is not None else current.cli_balanced_model,
            cli_light_model=cli_light_model if cli_light_model is not None else current.cli_light_model,
            cli_subagent_model=cli_subagent_model if cli_subagent_model is not None else current.cli_subagent_model,
            cli_effort_level=cli_effort_level if cli_effort_level is not None else current.cli_effort_level,
        )
        self._config = replace(self._config, agent=next_agent)
        self._agent_runtime = AgentRuntimeService(
            engine=next_agent.engine,
            events=self._events,
            memory=self._memory,
            workspace_root=next_agent.workspace_root,
            allow_shell=next_agent.allow_shell,
            command_timeout_seconds=next_agent.command_timeout_seconds,
            cli_command=next_agent.cli_command,
            cli_config=next_agent.cli_config(),
            permission_mode=next_agent.permission_mode,
        )
        self._iteration_agent_runtime = AgentRuntimeService(
            engine=LOCAL_TOOLS_ENGINE,
            events=self._events,
            memory=self._memory,
            workspace_root=next_agent.workspace_root,
            allow_shell=next_agent.allow_shell,
            command_timeout_seconds=next_agent.command_timeout_seconds,
        )
        self._project_iteration = ProjectIterationService(agent_runtime=self._iteration_agent_runtime)

    def _agent_decision(
        self,
        context: CompanionContext,
        message: str,
        assessment: CompanionTurnAssessment,
    ) -> AgentOperationRequest | AgentDirectReply | None:
        explicit_request = _agent_operation_from_message(message)
        if explicit_request is not None:
            self._publish_agent_decision_debug(
                explicit_request,
                source="explicit_command",
                raw_decision="",
            )
            return explicit_request
        pack = self._turns.build_context_pack(message, assessment=assessment)
        planner_pack = ContextPack(
            memory_context=pack.memory_context,
            recent_turns=pack.recent_turns,
            user_message=message,
            system_prompt=_agent_planner_prompt(
                tools=self.available_agent_tools(),
                workspace_root=str(self._agent_runtime.workspace_root),
                engine=self._agent_runtime.engine,
            ),
            profile_context=pack.profile_context,
            relationship_context=pack.relationship_context,
            preferences_context=pack.preferences_context,
            instructions_context=pack.instructions_context,
            episodes_context=pack.episodes_context,
            companion_state=pack.companion_state,
            capability_boundary=pack.capability_boundary,
        )
        self._publish_context_pack_debug(planner_pack, assessment, phase="agent_planner")
        raw_decision = self._providers.llm.generate_reply(context, planner_pack)
        decision = _parse_agent_planner_decision(raw_decision, engine=self._agent_runtime.engine)
        self._publish_agent_decision_debug(
            decision,
            source="agent_planner",
            raw_decision=raw_decision,
        )
        return decision

    def _confirm_pending_memory_if_requested(self, message: str) -> dict[str, str] | None:
        if not _looks_like_pending_memory_confirmation(message):
            return None
        return self._memory.confirm_latest_pending_memory(index=_pending_memory_selection_index(message))

    def _confirm_pending_memories_if_requested(self, message: str) -> list[dict[str, str]]:
        if not _looks_like_pending_memory_batch_confirmation(message):
            return []
        return self._memory.confirm_pending_memories()

    def _archive_pending_memory_if_requested(self, message: str) -> dict[str, str] | None:
        if not _looks_like_pending_memory_rejection(message):
            return None
        return self._memory.archive_latest_pending_memory(index=_pending_memory_selection_index(message))

    def _archive_pending_memories_if_requested(self, message: str) -> list[dict[str, str]]:
        if not _looks_like_pending_memory_batch_rejection(message):
            return []
        return self._memory.archive_pending_memories()

    def _finish_memory_confirmation_reply(
        self,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
        assessment: CompanionTurnAssessment,
        *,
        task_state: str,
    ) -> None:
        self._events.publish("assistant_message_started", {})
        self._events.publish(
            "assistant_message_delta",
            {"content": assistant_message, "delta": assistant_message},
        )
        self._turns.record_turn(context, user_message, assistant_message)
        self._publish_assistant_finished(
            text=assistant_message,
            assessment=assessment,
            memory_updates=[],
            avatar_motion=self._set_avatar_cue(assessment.avatar_cue),
            task_state=task_state,
        )
        self._events.publish("turn_status", {"status": "idle", "message": "完成"})

    def _finish_direct_reply(
        self,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
        assessment: CompanionTurnAssessment,
    ) -> None:
        self._events.publish("assistant_message_started", {})
        self._events.publish(
            "assistant_message_delta",
            {"content": assistant_message, "delta": assistant_message},
        )
        turn_id = self._turns.record_turn(context, user_message, assistant_message)
        memory_captures = self._memory.capture_companion_turn_memory(
            user_message=user_message,
            assistant_message=assistant_message,
            assessment=assessment,
            source=turn_id,
        )
        self._publish_assistant_finished(
            text=assistant_message,
            assessment=assessment,
            memory_updates=memory_captures,
            avatar_motion=self._set_avatar_cue(assessment.avatar_cue),
            task_state="direct_reply",
        )
        self._events.publish("turn_status", {"status": "idle", "message": "完成"})

    def _run_agent_operation(
        self,
        context: CompanionContext,
        user_message: str,
        request: AgentOperationRequest,
        assessment: CompanionTurnAssessment,
    ) -> str:
        self._events.publish("assistant_message_started", {})
        agent_context = _agent_cli_context_prompt(
            self._turns.build_context_pack(user_message, assessment=assessment),
            system_prompt=self._config.companion.system_prompt,
        )
        task_result = self._agent_runtime.run(
            AgentExecutionRequest(
                goal=request.goal,
                user_message=user_message,
                actions=request.actions,
                context_prompt=agent_context,
            )
        )
        assistant_message = _format_agent_task_reply(task_result)
        self._events.publish(
            "assistant_message_delta",
            {"content": assistant_message, "delta": assistant_message},
        )
        turn_id = self._turns.record_turn(context, user_message, assistant_message)
        memory_captures = self._memory.capture_companion_turn_memory(
            user_message=user_message,
            assistant_message=assistant_message,
            assessment=assessment,
            source=turn_id,
        )
        self._publish_assistant_finished(
            text=assistant_message,
            assessment=assessment,
            memory_updates=memory_captures,
            avatar_motion=self._set_avatar_cue(assessment.avatar_cue),
            task_state="agent_completed" if task_result.ok else "agent_failed",
        )
        self._events.publish("turn_status", {"status": "idle", "message": "完成"})
        return assistant_message

    def _publish_assistant_finished(
        self,
        *,
        text: str,
        assessment: CompanionTurnAssessment,
        memory_updates: list[MemoryCapture],
        avatar_motion: str,
        task_state: str,
    ) -> None:
        response = CompanionResponse(
            text=text,
            emotion=assessment.emotion,
            avatar_motion=avatar_motion,
            tts_style=_tts_style_for_assessment(assessment),
            memory_updates=[capture.memory_id for capture in memory_updates],
            memory_update_categories=[capture.category for capture in memory_updates],
            memory_update_details=[capture.to_dict() for capture in memory_updates],
            task_state=task_state,
            assessment=assessment.to_event_payload(),
        )
        self._events.publish("assistant_message_finished", response.to_event_payload())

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

    def transcribe_user_audio(self, audio_data) -> str:
        if not self._providers.stt.available:
            reason = self.stt_unavailable_reason() or "STT is disabled."
            raise RuntimeError(reason)
        provider = self._providers.stt.provider_id
        self._events.publish("stt_started", {"provider": provider})
        try:
            text = self._providers.stt.transcribe_audio(audio_data).strip()
            if _should_ignore_stt_text(text):
                self._events.publish("stt_finished", {"provider": provider, "text": ""})
                return ""
            self._events.publish("stt_finished", {"provider": provider, "text": text})
            return text
        except Exception as exc:
            self._events.publish("runtime_error", {"message": f"STT failed: {exc}"})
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
            "context_pack_built",
            _context_pack_debug_payload(pack, assessment=assessment, phase=phase),
        )

    def _publish_agent_decision_debug(
        self,
        decision: AgentOperationRequest | AgentDirectReply | None,
        *,
        source: str,
        raw_decision: str,
    ) -> None:
        self._events.publish(
            "agent_decision_made",
            _agent_decision_debug_payload(decision, source=source, raw_decision=raw_decision),
        )

    def _publish_agent_chat_boundary_debug(self, assessment: CompanionTurnAssessment) -> None:
        self._events.publish("agent_decision_made", _agent_chat_boundary_payload(assessment))

    def _queue_speech(self, text: str, generation: int, style: str) -> None:
        message = _clean_spoken_text(text)
        if not message or not self._providers.tts.available:
            return
        chunks = _speech_chunks(message)
        for index, chunk in enumerate(chunks, start=1):
            self._tts_queue.put((generation, chunk, style, index, len(chunks)))

    def _tts_worker(self) -> None:
        while True:
            item = self._tts_queue.get()
            try:
                if item is None:
                    return
                generation, text, style, chunk_index, chunk_count = item
                if generation != self._current_tts_generation():
                    continue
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
        if not self._providers.tts.available or generation != self._current_tts_generation():
            return

        speech_duration_ms = _estimate_speech_duration_ms(assistant_message)
        self._events.publish(
            "tts_started",
            {
                "provider": self._providers.tts.provider_id,
                "estimated_duration_ms": speech_duration_ms,
                "style": style,
                "chunk_index": chunk_index,
                "chunk_count": chunk_count,
            },
        )
        self._avatar.set_state("speaking", loop=False, duration_ms=speech_duration_ms)
        try:
            self._providers.tts.speak(assistant_message, style=style)
        except Exception as exc:
            self._events.publish("runtime_error", {"message": f"TTS failed: {exc}"})
        finally:
            self._events.publish("tts_finished", {"provider": self._providers.tts.provider_id})


def _clean_spoken_text(text: str) -> str:
    return _strip_emotion_tags(text).replace("&", "").strip()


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
        "memory_context": pack.memory_context,
        "recent_turns": pack.recent_turns,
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


def _agent_decision_debug_payload(
    decision: AgentOperationRequest | AgentDirectReply | None,
    *,
    source: str,
    raw_decision: str,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "source": source,
        "raw_preview": _debug_preview(raw_decision) if raw_decision.strip() else "",
        "parse_ok": decision is not None,
    }
    if isinstance(decision, AgentOperationRequest):
        payload.update(
            {
                "mode": "agent",
                "goal": decision.goal,
                "action_count": len(decision.actions),
                "tools": [action.tool for action in decision.actions],
            }
        )
        return payload
    if isinstance(decision, AgentDirectReply):
        payload.update(
            {
                "mode": "reply",
                "reply_preview": _debug_preview(decision.content),
                "action_count": 0,
                "tools": [],
            }
        )
        return payload
    payload.update(
        {
            "mode": "fallback_chat",
            "failure_type": "planner_parse_failed",
            "action_count": 0,
            "tools": [],
        }
    )
    return payload


def _agent_chat_boundary_payload(assessment: CompanionTurnAssessment) -> dict[str, object]:
    return {
        "source": "agent_boundary",
        "mode": "chat",
        "parse_ok": True,
        "action_count": 0,
        "tools": [],
        "intent": assessment.intent,
        "reason": "ordinary_chat_skipped_agent_planner",
    }


def _speech_chunks(text: str) -> list[str]:
    message = re.sub(r"[ \t]+", " ", text.strip())
    if not message:
        return []
    paragraphs = [
        paragraph.strip()
        for paragraph in re.split(r"\n\s*\n+", message)
        if paragraph.strip()
    ]
    if len(paragraphs) <= 1 and len(message) <= SPEECH_CHUNK_TARGET_CHARS:
        return [message]

    chunks: list[str] = []
    for paragraph in paragraphs or [message]:
        chunks.extend(_speech_chunks_for_paragraph(paragraph))
    return chunks or [message]


def _speech_chunks_for_paragraph(paragraph: str) -> list[str]:
    normalized = re.sub(r"\s*\n\s*", " ", paragraph.strip())
    if not normalized:
        return []
    if len(normalized) <= SPEECH_CHUNK_TARGET_CHARS:
        return [normalized]

    chunks: list[str] = []
    current = ""
    for sentence in _speech_sentences(normalized):
        if len(sentence) > SPEECH_CHUNK_HARD_LIMIT_CHARS:
            if current:
                chunks.append(current.strip())
                current = ""
            chunks.extend(_hard_wrap_speech(sentence))
            continue
        proposed = f"{current}{sentence}" if not current else f"{current} {sentence}"
        if current and len(proposed) > SPEECH_CHUNK_TARGET_CHARS:
            chunks.append(current.strip())
            current = sentence
        else:
            current = proposed
    if current:
        chunks.append(current.strip())
    return chunks


def _speech_sentences(text: str) -> list[str]:
    matches = re.findall(r"[^。！？!?；;]+[。！？!?；;]?", text)
    sentences = [match.strip() for match in matches if match.strip()]
    return sentences or [text.strip()]


def _hard_wrap_speech(text: str) -> list[str]:
    parts: list[str] = []
    remaining = text.strip()
    while len(remaining) > SPEECH_CHUNK_HARD_LIMIT_CHARS:
        split_at = _speech_hard_split_index(remaining)
        parts.append(remaining[:split_at].strip(" ，,、"))
        remaining = remaining[split_at:].strip(" ，,、")
    if remaining:
        parts.append(remaining)
    return parts


def _speech_hard_split_index(text: str) -> int:
    window = text[:SPEECH_CHUNK_HARD_LIMIT_CHARS]
    for marker in ("，", ",", "、", "：", ":"):
        index = window.rfind(marker)
        if index >= SPEECH_CHUNK_TARGET_CHARS // 2:
            return index + 1
    return SPEECH_CHUNK_TARGET_CHARS


def _tts_style_for_assessment(assessment: CompanionTurnAssessment) -> str:
    if assessment.response_style == "practical" and assessment.intimacy == "needs_space":
        return "clear"
    if assessment.emotion in {"low", "frustrated"} or assessment.intimacy == "needs_comfort":
        return "soft"
    if assessment.emotion == "happy":
        return "bright"
    if assessment.recent_user_state and assessment.response_style == "practical":
        return "soft"
    if assessment.response_style == "practical":
        return "clear"
    if assessment.response_style == "quiet":
        return "quiet"
    return "natural"


def _agent_mode_enabled(config: AppConfig) -> bool:
    return _normalize_agent_mode(config.agent.mode) == "agent"


def _runtime_command_from_message(message: str) -> RuntimeCommand | None:
    text = message.strip()
    lower = text.lower()
    if lower in {"/help", "/?"}:
        return RuntimeCommand(_runtime_command_help_text())
    if lower in {"/agent", "/mode agent", "/模式 agent", "/模式 agent模式"}:
        return RuntimeCommand("已切到 Agent 模式。明确的本地任务会进入授权文件夹内执行。", mode="agent")
    if lower in {"/chat", "/mode chat", "/模式 chat", "/模式 聊天"}:
        return RuntimeCommand("已切到普通聊天模式。后续只聊天，不会执行本地文件或命令任务。", mode="chat")
    if lower.startswith("/permission ") or lower.startswith("/权限 "):
        raw = text.split(maxsplit=1)[1].strip() if len(text.split(maxsplit=1)) == 2 else ""
        permission = _runtime_permission_alias(raw)
        if permission is None:
            return RuntimeCommand("权限模式不认识。可用：default、plan、edit、auto。")
        return RuntimeCommand(
            f"权限模式已切到 {_runtime_permission_label(permission)}。",
            permission_mode=permission,
        )
    return None


def _runtime_permission_alias(value: str) -> str | None:
    normalized = value.strip().lower().replace("-", "_")
    mapping = {
        "default": "default",
        "ask": "default",
        "确认": "default",
        "默认": "default",
        "plan": "plan",
        "readonly": "plan",
        "read_only": "plan",
        "只读": "plan",
        "计划": "plan",
        "edit": "accept_edits",
        "accept_edits": "accept_edits",
        "编辑": "accept_edits",
        "允许编辑": "accept_edits",
        "auto": "bypass",
        "bypass": "bypass",
        "全自动": "bypass",
        "自动": "bypass",
    }
    return mapping.get(normalized)


def _runtime_permission_label(permission_mode: str) -> str:
    return {
        "default": "默认确认",
        "plan": "只读计划",
        "accept_edits": "允许编辑",
        "bypass": "全自动",
    }.get(permission_mode, permission_mode)


def _runtime_command_help_text() -> str:
    return "\n".join(
        [
            "可用命令：",
            "/chat：切回普通聊天。",
            "/agent：切到 Agent 模式。",
            "/permission default|plan|edit|auto：切换任务权限模式。",
            "/read <path>、/write <path>: <content>、/list [path]、/delete <path>、/move <source> <target>、/run <command>：执行授权文件夹内任务。",
            "附件按钮会把文件复制到授权文件夹 uploads/ 下，再把相对路径放进输入框。",
        ]
    )


def _tool_available(name: str) -> dict[str, object]:
    resolved = shutil.which(name)
    return {"available": bool(resolved), "path": resolved or ""}


def _ensure_workspace_root(path: Path | str) -> dict[str, object]:
    root = Path(path).expanduser()
    existed = root.is_dir()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {
            "path": str(root),
            "exists": False,
            "created": False,
            "error": str(exc),
        }
    return {
        "path": str(root),
        "exists": root.is_dir(),
        "created": not existed and root.is_dir(),
        "error": "",
    }


def _normalize_agent_mode(value: str) -> str:
    return "agent" if str(value).strip().lower() == "agent" else "chat"


def _agent_planner_prompt(*, tools: list[str], workspace_root: str, engine: str) -> str:
    return f"""你是 Lumina Lite 的 Agent 模式路由器。你的任务不是闲聊，而是判断用户这句话应该直接回复，还是交给本地 Agent 工具执行。

只输出 JSON，不要输出 Markdown，不要解释。

当前 Agent 执行引擎：{engine}
可用工具：{", ".join(tools)}
授权文件夹：{workspace_root}

规则：
1. 默认选择直接回复。只有用户明确要求查看、创建、修改、删除、移动、整理文件，或运行本地命令时，才选择 agent。
2. 所有路径必须是相对授权文件夹的相对路径。不要输出绝对路径，不要输出包含 .. 的路径。
3. 如果用户只是提问、闲聊、解释概念、写普通文本建议，选择 reply。
4. 如果用户要改文件但没有给清楚路径或内容，选择 reply，并简短追问缺失信息。
5. 如果当前引擎是 local_tools，选择 agent 时 actions 只能使用可用工具。
6. 如果当前引擎是第三方 CLI，仍输出 agent 目标；actions 可以为空，由 CLI 自行规划执行。

JSON 结构只能是二选一：
{{"mode":"reply","reply":"直接给用户的中文回复"}}
{{"mode":"agent","goal":"简短目标","actions":[{{"tool":"write_text","arguments":{{"path":"notes/todo.txt","content":"内容"}}}}]}}

工具参数：
- list_dir: {{"path":"."}}
- read_text: {{"path":"相对路径"}}
- write_text: {{"path":"相对路径","content":"完整文件内容"}}
- delete_path: {{"path":"相对路径"}}
- move_path: {{"source":"旧相对路径","target":"新相对路径"}}
- run_command: {{"command":["命令","参数"],"cwd":"."}}
"""


def _agent_cli_context_prompt(pack: ContextPack, *, system_prompt: str) -> str:
    sections = [
        ("System prompt", system_prompt),
        ("Memory", pack.memory_context),
        ("Recent turns", pack.recent_turns),
        ("Profile", pack.profile_context),
        ("Relationship", pack.relationship_context),
        ("Preferences", pack.preferences_context),
        ("Instructions", pack.instructions_context),
        ("Recent episodes", pack.episodes_context),
        ("Capability boundary", pack.capability_boundary),
    ]
    lines: list[str] = []
    for title, value in sections:
        text = str(value or "").strip()
        if text:
            lines.extend([f"## {title}", text[:4000], ""])
    return "\n".join(lines).strip()


def _parse_agent_planner_decision(raw: str, *, engine: str = "local_tools") -> AgentOperationRequest | AgentDirectReply | None:
    data = _parse_json_object(raw)
    if not isinstance(data, dict):
        return None
    mode = str(data.get("mode") or "").strip().lower()
    if mode == "reply":
        reply = str(data.get("reply") or "").strip()
        return AgentDirectReply(reply) if reply else None
    if mode != "agent":
        return None

    raw_actions = data.get("actions")
    if raw_actions is None and engine != "local_tools":
        raw_actions = []
    if not isinstance(raw_actions, list):
        return None
    actions: list[AgentAction] = []
    for item in raw_actions:
        if not isinstance(item, dict):
            return None
        tool = str(item.get("tool") or "").strip()
        arguments = item.get("arguments") or {}
        if not tool or not isinstance(arguments, dict):
            return None
        actions.append(AgentAction(tool, arguments))
    goal = str(data.get("goal") or "Agent task").strip() or "Agent task"
    return AgentOperationRequest(goal=goal, actions=actions)


def _parse_json_object(raw: str) -> object | None:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None


def _agent_operation_from_message(message: str) -> AgentOperationRequest | None:
    text = message.strip()
    lower = text.lower()
    if lower.startswith("/write "):
        path, content = _split_path_content(text[len("/write ") :].strip())
        return AgentOperationRequest(
            goal=f"写入 {path}",
            actions=[AgentAction("write_text", {"path": path, "content": content})] if path else [],
        )
    if text.startswith("写入 "):
        path, content = _split_path_content(text[len("写入 ") :].strip())
        return AgentOperationRequest(
            goal=f"写入 {path}",
            actions=[AgentAction("write_text", {"path": path, "content": content})] if path else [],
        )
    if lower.startswith("/read "):
        path = text[len("/read ") :].strip()
        return AgentOperationRequest(
            goal=f"读取 {path}",
            actions=[AgentAction("read_text", {"path": path})] if path else [],
        )
    if text.startswith("读取 "):
        path = text[len("读取 ") :].strip()
        return AgentOperationRequest(
            goal=f"读取 {path}",
            actions=[AgentAction("read_text", {"path": path})] if path else [],
        )
    if lower == "/list" or lower.startswith("/list "):
        path = text[len("/list") :].strip() or "."
        return AgentOperationRequest(
            goal=f"列出 {path}",
            actions=[AgentAction("list_dir", {"path": path})],
        )
    if text == "列出" or text.startswith("列出 "):
        path = text[len("列出") :].strip() or "."
        return AgentOperationRequest(
            goal=f"列出 {path}",
            actions=[AgentAction("list_dir", {"path": path})],
        )
    if lower.startswith("/delete "):
        path = text[len("/delete ") :].strip()
        return AgentOperationRequest(
            goal=f"删除 {path}",
            actions=[AgentAction("delete_path", {"path": path})] if path else [],
        )
    if text.startswith("删除 "):
        path = text[len("删除 ") :].strip()
        return AgentOperationRequest(
            goal=f"删除 {path}",
            actions=[AgentAction("delete_path", {"path": path})] if path else [],
        )
    if lower.startswith("/move "):
        source, target = _split_two_paths(text[len("/move ") :].strip())
        return AgentOperationRequest(
            goal=f"移动 {source} 到 {target}",
            actions=[AgentAction("move_path", {"source": source, "target": target})]
            if source and target
            else [],
        )
    if text.startswith("移动 "):
        source, target = _split_two_paths(text[len("移动 ") :].strip())
        return AgentOperationRequest(
            goal=f"移动 {source} 到 {target}",
            actions=[AgentAction("move_path", {"source": source, "target": target})]
            if source and target
            else [],
        )
    if lower.startswith("/run "):
        command_text = text[len("/run ") :].strip()
        try:
            command = shlex.split(command_text)
        except ValueError:
            command = []
        return AgentOperationRequest(
            goal=f"运行命令 {command_text}",
            actions=[AgentAction("run_command", {"command": command})] if command else [],
        )
    if text.startswith("运行 "):
        command_text = text[len("运行 ") :].strip()
        try:
            command = shlex.split(command_text)
        except ValueError:
            command = []
        return AgentOperationRequest(
            goal=f"运行命令 {command_text}",
            actions=[AgentAction("run_command", {"command": command})] if command else [],
        )
    return None


def _split_path_content(value: str) -> tuple[str, str]:
    for separator in ("：", ":"):
        if separator in value:
            path, content = value.split(separator, 1)
            return path.strip(), content.lstrip()
    path, _, content = value.partition(" ")
    return path.strip(), content


def _split_two_paths(value: str) -> tuple[str, str]:
    if " 到 " in value:
        source, target = value.split(" 到 ", 1)
        return source.strip(), target.strip()
    if " -> " in value:
        source, target = value.split(" -> ", 1)
        return source.strip(), target.strip()
    parts = value.split()
    if len(parts) >= 2:
        return parts[0].strip(), parts[1].strip()
    return value.strip(), ""


def _format_agent_task_reply(result: AgentTaskResult) -> str:
    if result.ok:
        lines = [f"我已经处理好了：{result.goal}。"]
    else:
        lines = [f"我没能完成：{result.goal}。我把失败位置留在下面，方便你判断下一步。"]
    for index, item in enumerate(result.results, start=1):
        status = "完成" if item.ok else f"失败（{agent_failure_label(item.error_type)}）"
        lines.append(f"{index}. {item.tool}: {status}")
        detail = item.output if item.ok else item.error
        if detail:
            lines.append(_brief_agent_detail(detail))
    first_failure = next((item for item in result.results if not item.ok), None)
    if first_failure is not None:
        lines.append(f"下一步：{agent_failure_next_step(first_failure)}")
    return "\n".join(lines)


def _looks_like_pending_memory_confirmation(message: str) -> bool:
    text = message.strip()
    if not text:
        return False
    if _looks_like_pending_memory_batch_confirmation(text):
        return False
    return any(marker in text for marker in _PENDING_MEMORY_CONFIRMATION_MARKERS) or (
        "确认" in text and _pending_memory_selection_index(text) is not None
    )


def _looks_like_pending_memory_rejection(message: str) -> bool:
    text = message.strip()
    if not text:
        return False
    if _looks_like_pending_memory_batch_rejection(text):
        return False
    return any(marker in text for marker in _PENDING_MEMORY_REJECTION_MARKERS) or (
        any(marker in text for marker in ("撤销", "删除", "删掉"))
        and _pending_memory_selection_index(text) is not None
    )


def _looks_like_pending_memory_batch_confirmation(message: str) -> bool:
    text = message.strip()
    return any(marker in text for marker in _PENDING_MEMORY_BATCH_CONFIRMATION_MARKERS)


def _looks_like_pending_memory_batch_rejection(message: str) -> bool:
    text = message.strip()
    return any(marker in text for marker in _PENDING_MEMORY_BATCH_REJECTION_MARKERS)


def _pending_memory_selection_index(message: str) -> int | None:
    text = message.strip()
    for marker, index in _PENDING_MEMORY_ORDINAL_MARKERS:
        if marker in text:
            return index
    match = re.search(r"第\s*(\d{1,2})\s*条", text)
    if match:
        return int(match.group(1))
    match = re.search(r"(?:确认|撤销|删除|删掉|不要记|不用记)\s*(\d{1,2})\s*(?:条|个)?", text)
    if match:
        return int(match.group(1))
    return None


def _format_memory_confirmation_reply(item: dict[str, str]) -> str:
    category = str(item.get("category") or "记忆")
    content = _brief_agent_detail(str(item.get("content") or ""), limit=120)
    if content:
        return f"我已经确认这条{_memory_category_label(category)}，之后会按它来理解我们的关系。\n{content}"
    return f"我已经确认这条{_memory_category_label(category)}，之后会按它来理解我们的关系。"


def _format_memory_batch_confirmation_reply(items: list[dict[str, str]]) -> str:
    count = len(items)
    sample = _brief_agent_detail(str(items[0].get("content") or ""), limit=100) if items else ""
    if sample:
        return f"我已经确认 {count} 条待确认记忆，之后会按它们来理解我们的关系。\n例如：{sample}"
    return f"我已经确认 {count} 条待确认记忆，之后会按它们来理解我们的关系。"


def _format_memory_archive_reply(item: dict[str, str]) -> str:
    category = str(item.get("category") or "记忆")
    content = _brief_agent_detail(str(item.get("content") or ""), limit=120)
    if content:
        return f"我已经不采用这条待确认的{_memory_category_label(category)}，它不会进入后续上下文。\n{content}"
    return f"我已经不采用这条待确认的{_memory_category_label(category)}，它不会进入后续上下文。"


def _format_memory_batch_archive_reply(items: list[dict[str, str]]) -> str:
    count = len(items)
    sample = _brief_agent_detail(str(items[0].get("content") or ""), limit=100) if items else ""
    if sample:
        return f"我已经不采用这 {count} 条待确认记忆，它们不会进入后续上下文。\n例如：{sample}"
    return f"我已经不采用这 {count} 条待确认记忆，它们不会进入后续上下文。"


def _memory_category_label(category: str) -> str:
    return {
        "relationship": "关系记忆",
        "preference": "偏好记忆",
        "instruction": "长期指令",
        "profile": "用户画像",
        "episode": "事件记忆",
        "task": "任务记忆",
    }.get(category, "记忆")


_PENDING_MEMORY_CONFIRMATION_MARKERS = (
    "确认这条记忆",
    "确认这个记忆",
    "确认刚才的记忆",
    "确认刚才那条",
    "这条可以记",
    "这个可以记",
    "可以记住",
    "就按这个记",
    "确认这个关系方向",
    "这个方向可以记",
)

_PENDING_MEMORY_REJECTION_MARKERS = (
    "不用记这条",
    "不要记这条",
    "别记这条",
    "不用记刚才",
    "不要记刚才",
    "别记刚才",
    "删掉刚才那条",
    "删除刚才那条",
    "撤销刚才那条",
    "这条不要记",
    "这个不要记",
    "不用确认这条",
    "不要确认这条",
)

_PENDING_MEMORY_BATCH_CONFIRMATION_MARKERS = (
    "确认全部待确认",
    "确认所有待确认",
    "全部确认",
    "全都确认",
    "这些都可以记",
    "全部可以记住",
    "都可以记住",
)

_PENDING_MEMORY_BATCH_REJECTION_MARKERS = (
    "全部不用记",
    "全部不要记",
    "全都不用记",
    "全都不要记",
    "撤销全部待确认",
    "删除全部待确认",
    "这些都不要记",
    "这些不用记",
    "全部不要确认",
)

_PENDING_MEMORY_ORDINAL_MARKERS = (
    ("第一条", 1),
    ("第一个", 1),
    ("第 1 条", 1),
    ("第二条", 2),
    ("第二个", 2),
    ("第 2 条", 2),
    ("第三条", 3),
    ("第三个", 3),
    ("第 3 条", 3),
    ("第四条", 4),
    ("第四个", 4),
    ("第 4 条", 4),
    ("第五条", 5),
    ("第五个", 5),
    ("第 5 条", 5),
)


def _brief_agent_detail(detail: str, limit: int = 600) -> str:
    text = detail.strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n...(已截断)"


def _should_ignore_stt_text(text: str) -> bool:
    normalized = re.sub(r"[\s，。！？!?、,.…~～啊哈]+", "", text.strip().lower())
    if not normalized:
        return True
    filler_tokens = {
        "嗯",
        "嗯嗯",
        "呃",
        "呃呃",
        "额",
        "额额",
        "啊",
        "啊啊",
        "哦",
        "喔",
        "噢",
        "唔",
        "哼",
        "em",
        "emm",
        "um",
        "uh",
        "hmm",
    }
    hallucinated_silence = {
        "谢谢观看",
        "感谢观看",
        "字幕由ai生成",
        "字幕由aigenerated",
    }
    return normalized in filler_tokens or normalized in hallucinated_silence


def _strip_emotion_tags(text: str) -> str:
    cleaned = re.sub(r"<\|[A-Z_]+\|>", "", text, flags=re.IGNORECASE)
    tags = "|".join(sorted(EMOTION_TAGS))
    cleaned = re.sub(
        rf"\s*[\[\(（<]({tags})[\]\)）>]\s*",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    return re.sub(r"[ \t]+", " ", cleaned).strip()


def _motion_hint_from_text(text: str) -> str:
    normalized = re.sub(r"<\|([A-Z_]+)\|>", r"[\1]", text, flags=re.IGNORECASE).lower()
    for tags, motion in (
        (("joy", "happy", "love", "shy", "embarrassed"), "happy"),
        (("sad", "angry"), "sad"),
        (("sleepy",), "sleepy"),
        (("wave",), "wave"),
        (("listening",), "listening"),
        (("thinking", "serious", "confused", "neutral"), "thinking"),
        (("surprised", "surprise"), "happy"),
    ):
        if any(
            f"[{tag}]" in normalized
            or f"({tag})" in normalized
            or f"（{tag}）" in normalized
            or f"<{tag}>" in normalized
            for tag in tags
        ):
            return motion
    return ""


def _estimate_speech_duration_ms(text: str) -> int:
    message = text.strip()
    if not message:
        return 0

    cjk_chars = sum(1 for char in message if "\u4e00" <= char <= "\u9fff")
    latin_words = len(re.findall(r"[A-Za-z0-9]+(?:'[A-Za-z0-9]+)?", message))
    sentence_breaks = sum(1 for char in message if char in "。！？!?;；\n")
    soft_breaks = sum(1 for char in message if char in "，、,:：")

    seconds = 0.0
    seconds += cjk_chars / 4.6
    seconds += latin_words / 2.6
    seconds += min(5.0, sentence_breaks * 0.35 + soft_breaks * 0.12)
    if cjk_chars == 0 and latin_words == 0:
        seconds = len(message) / 8.0

    return max(900, min(90_000, round(seconds * 1000)))
