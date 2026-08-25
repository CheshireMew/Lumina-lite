from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from lumina_lite.companion.agent_control import (
    agent_mode_enabled,
    runtime_command_from_message,
)
from lumina_lite.companion.agent_task_store import same_workspace
from lumina_lite.companion.background_agent import BackgroundAgentCoordinator
from lumina_lite.companion.conversation_publisher import ConversationPublisher
from lumina_lite.companion.role import (
    TurnRoute,
)
from lumina_lite.companion.runtime_service_graph import RuntimeServiceGraph
from lumina_lite.companion.speech_pipeline import tts_style_for_affect
from lumina_lite.companion.speech_runtime import SpeechRuntime
from lumina_lite.config.models import AppConfig
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.events import EventBus, EventType, TurnStatusMessageCode
from lumina_lite.observability import current_observability_context


class ForegroundTurnCoordinator:
    """Routes one foreground user turn through chat, commands, or Agent tasks."""

    def __init__(
        self,
        *,
        events: EventBus,
        services: Callable[[], RuntimeServiceGraph],
        config: Callable[[], AppConfig],
        update_agent_settings: Callable[..., None],
        speech: SpeechRuntime,
        background_agent: BackgroundAgentCoordinator,
        conversation: ConversationPublisher,
        turn_cancelled: Callable[[int], bool],
    ) -> None:
        self._events = events
        self._services = services
        self._config = config
        self._update_agent_settings = update_agent_settings
        self._speech = speech
        self._background_agent = background_agent
        self._conversation = conversation
        self._turn_cancelled = turn_cancelled

    def run(
        self,
        message: str,
        cancellation_token: int,
        context: CompanionContext,
        *,
        submission_id: str = "",
    ) -> None:
        if self._publish_cancelled_if_needed(cancellation_token):
            return
        tts_generation = self._speech.invalidate_tts()
        observation = current_observability_context()
        self._events.publish(
            EventType.TURN_STARTED,
            {
                "session_id": context.session_id,
                "trace_id": observation.trace_id,
                "parent_trace_id": observation.parent_trace_id,
                "turn_id": context.turn_id,
                "submission_id": submission_id,
            },
        )
        self._events.publish(
            EventType.USER_MESSAGE_RECORDED,
            {"content": message, "turn_id": observation.turn_id},
        )
        if self._publish_cancelled_if_needed(cancellation_token):
            return

        config = self._config()
        runtime_command = runtime_command_from_message(
            message,
            cli_id=config.agent.cli_id,
        )
        if runtime_command is not None:
            if runtime_command.mode is not None or runtime_command.permission_mode is not None:
                self._update_agent_settings(
                    mode=runtime_command.mode,
                    permission_mode=runtime_command.permission_mode,
                )
            self._events.publish(
                EventType.SYSTEM_NOTIFICATION,
                {
                    "content": runtime_command.reply,
                    "turn_id": current_observability_context().turn_id,
                },
            )
            if not self._services().turns.complete(
                context,
                runtime_command.reply,
                role_metadata={"role_dialogue_act": "runtime_command"},
            ):
                raise RuntimeError(f"turn_not_pending:{context.turn_id}")
            self._events.publish(
                EventType.TURN_STATUS,
                {
                    "status": "idle",
                    "message_code": TurnStatusMessageCode.COMPLETED.value,
                },
            )
            return

        config = self._config()
        agent_enabled = agent_mode_enabled(config)
        runtime_facts: dict[str, object] = {
            "task_runtime": {
                "summary": self._background_agent.prompt_context(),
                "tasks": self._background_agent.active_snapshots(),
            },
            "agent_environment": {
                "enabled": agent_enabled,
                "workspace_root": str(config.agent.workspace_root),
                "cli_id": config.agent.cli_id,
                "permission_mode": config.agent.permission_mode,
                "shell_enabled": self._services().agent_runtime.shell_enabled,
            },
            "continuity_controls": {
                "current_local_time": datetime.now().astimezone().isoformat(),
                "commitments": self._services().continuity.commitments()[:30],
                "rules": {
                    "new_items_start_pending": True,
                    "confirmation_activates_reminders": True,
                },
            },
        }
        recent_task_results = _recent_task_results(
            self._services().memory.list_recent_turns(20),
            workspace_root=context.workspace_root,
        )
        if recent_task_results:
            runtime_facts["recent_task_results"] = recent_task_results
        envelope = self._services().role_harness.respond(
            context,
            user_message=message,
            agent_enabled=agent_enabled,
            runtime_facts=runtime_facts,
            fallback="我刚才没把这句话说清楚。",
            should_stop=lambda: self._turn_cancelled(cancellation_token),
            on_context_pack=lambda pack: self._conversation.publish_context_pack_debug(
                pack,
                phase="conversation_turn",
            ),
        )
        if agent_enabled:
            self._conversation.publish_turn_envelope_debug(envelope)
        self._conversation.activate_role_turn(envelope)
        if self._publish_cancelled_if_needed(cancellation_token):
            return
        if envelope.route is TurnRoute.TASK_CONTROL:
            self._background_agent.handle_task_control_turn(
                context,
                message,
                envelope,
                tts_generation=tts_generation,
            )
            return
        if envelope.should_execute and envelope.task is not None:
            self._background_agent.start_task(
                context,
                message,
                envelope.task,
                acknowledgement=envelope.speech,
                role_envelope=envelope,
                tts_generation=tts_generation,
            )
            return
        if self._turn_cancelled(cancellation_token):
            self._events.publish(
                EventType.ASSISTANT_MESSAGE_INTERRUPTED,
                {"content": "", "turn_id": current_observability_context().turn_id},
            )
            self._publish_cancelled_status()
            return
        published_speech = self._conversation.finish_direct_reply(
            context,
            envelope.speech,
            role_envelope=envelope,
        )
        self._speech.queue_speech(
            published_speech,
            tts_generation,
            tts_style_for_affect(envelope.affect),
        )

    def _publish_cancelled_if_needed(self, cancellation_token: int) -> bool:
        if not self._turn_cancelled(cancellation_token):
            return False
        self._publish_cancelled_status()
        return True

    def _publish_cancelled_status(self) -> None:
        self._events.publish(
            EventType.TURN_STATUS,
            {
                "status": "idle",
                "message_code": TurnStatusMessageCode.INTERRUPTED.value,
            },
        )


def _recent_task_results(
    turns: list[dict[str, object]],
    *,
    workspace_root: str,
    limit: int = 3,
) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    for turn in turns:
        if not same_workspace(
            str(turn.get("workspace_root") or ""),
            workspace_root,
        ):
            continue
        raw = turn.get("task_result")
        if not isinstance(raw, dict):
            continue
        results.append(
            {
                "turn_id": str(turn.get("id") or ""),
                "time": str(turn.get("time") or ""),
                **dict(raw),
            }
        )
    return results[-limit:]
