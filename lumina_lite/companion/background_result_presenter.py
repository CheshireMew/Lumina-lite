from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from typing import Protocol

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.companion.agent_control import (
    append_agent_artifact_links,
    format_agent_companion_fallback,
)
from lumina_lite.companion.agent_results import AgentTaskResult
from lumina_lite.companion.agent_task_contract import task_plan_revision
from lumina_lite.companion.role import (
    ConversationTurnEnvelope,
    DialogueAct,
    ResponseMode,
    TurnRoute,
    UserNeed,
)
from lumina_lite.companion.role.contracts import TASK_RESULT_EVENT_MESSAGE
from lumina_lite.companion.role.models import (
    GroundedClaim,
    GroundingKind,
    TurnGrounding,
)
from lumina_lite.companion.runtime_service_graph import RuntimeServiceGraph
from lumina_lite.companion.speech_pipeline import tts_style_for_affect
from lumina_lite.companion.task_brief import TaskBrief
from lumina_lite.companion.task_result_publication import (
    TaskResultPublication,
    TaskResultPublicationService,
    result_delivery_id,
    result_turn_id,
)
from lumina_lite.companion.turn_support import (
    TaskResultDisplaySummary,
    build_task_result_display_summary,
    motion_for_role_affect,
    role_history_metadata,
    task_result_role_facts,
)
from lumina_lite.contracts.context import CompanionContext

logger = logging.getLogger("lumina_lite.runtime.background_result_presenter")


class BackgroundTaskRequest(Protocol):
    task_id: str
    task_brief: TaskBrief
    workspace_root: str


class BackgroundTaskResultPresenter:
    """Owns deterministic staging and conversational task-result projection."""

    def __init__(
        self,
        *,
        services: Callable[[], RuntimeServiceGraph],
        avatar: AvatarDirector,
        context_factory: Callable[[], CompanionContext],
        conversation: object,
        publications: TaskResultPublicationService,
    ) -> None:
        self._services = services
        self._avatar = avatar
        self._context_factory = context_factory
        self._conversation = conversation
        self.publications = publications

    def stage(
        self,
        request: BackgroundTaskRequest,
        task_result: AgentTaskResult,
    ) -> TaskResultPublication:
        result_summary = build_task_result_display_summary(
            task_result,
            request.task_brief,
        )
        fallback = format_agent_companion_fallback(task_result)
        fallback_envelope = self._fallback_envelope(
            fallback,
            result_summary,
            failed=not task_result.ok,
        )
        revision, _instruction = task_plan_revision(request.task_brief.to_dict())
        delivery_id = result_delivery_id(request.task_id, revision)
        context = replace(
            self._context_factory(),
            turn_id=result_turn_id(delivery_id),
            workspace_root=request.workspace_root,
        )
        display_message = append_agent_artifact_links(fallback, result_summary)
        return self.publications.store.stage(
            TaskResultPublication(
                delivery_id=delivery_id,
                task_id=request.task_id,
                revision=revision,
                context=context,
                assistant_message=display_message,
                speech_message=fallback,
                tts_style=tts_style_for_affect(fallback_envelope.affect),
                role_metadata=role_history_metadata(fallback_envelope),
                task_result_summary=result_summary.to_dict(),
            )
        )

    def enrich(
        self,
        staged: TaskResultPublication,
        request: BackgroundTaskRequest,
        task_result: AgentTaskResult,
        *,
        should_stop: Callable[[], bool],
    ) -> TaskResultPublication:
        result_summary = build_task_result_display_summary(
            task_result,
            request.task_brief,
        )
        assistant_message, envelope = self._companion_reply(
            staged.context,
            task_result,
            result_summary,
            should_stop=should_stop,
        )
        return self.publications.store.enrich(
            staged.delivery_id,
            assistant_message=append_agent_artifact_links(
                assistant_message,
                result_summary,
            ),
            speech_message=assistant_message,
            tts_style=tts_style_for_affect(envelope.affect),
            role_metadata=role_history_metadata(envelope),
        )

    @staticmethod
    def _fallback_envelope(
        message: str,
        result_summary: TaskResultDisplaySummary,
        *,
        failed: bool,
        validation_error: str = "",
    ) -> ConversationTurnEnvelope:
        return ConversationTurnEnvelope(
            route=TurnRoute.RUNTIME_EVENT,
            dialogue_act=DialogueAct.TASK_RESULT,
            user_need=UserNeed.ACTION,
            response_mode=ResponseMode.ANSWER,
            speech=message,
            affect="serious" if failed else "neutral",
            grounding=TurnGrounding(
                claims=(
                    GroundedClaim(
                        kind=GroundingKind.RUNTIME,
                        text=(
                            "任务执行失败或被中断"
                            if failed
                            else "任务执行结果已生成"
                        ),
                        source_refs=("task",),
                    ),
                ),
            ),
            runtime_refs=tuple(task_result_role_facts(result_summary)),
            validation_error=validation_error,
        )

    def _companion_reply(
        self,
        context: CompanionContext,
        task_result: AgentTaskResult,
        result_summary: TaskResultDisplaySummary,
        *,
        should_stop: Callable[[], bool],
    ) -> tuple[str, ConversationTurnEnvelope]:
        fallback = format_agent_companion_fallback(task_result)
        if not task_result.ok:
            envelope = self._fallback_envelope(
                fallback,
                result_summary,
                failed=True,
            )
            return fallback, envelope
        try:
            envelope = self._services().role_harness.respond(
                context,
                user_message=TASK_RESULT_EVENT_MESSAGE,
                runtime_facts=task_result_role_facts(result_summary),
                forced_act=DialogueAct.TASK_RESULT,
                fallback=fallback,
                should_stop=should_stop,
                on_context_pack=lambda pack: self._conversation.publish_context_pack_debug(
                    pack,
                    phase="runtime_event_turn",
                ),
            )
        except Exception as exc:
            logger.error(
                "AGENT RESULT PRESENTATION FAILED; using deterministic result "
                "| exception_type=%s",
                type(exc).__name__,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            envelope = self._fallback_envelope(
                fallback,
                result_summary,
                failed=False,
                validation_error=str(exc),
            )
        motion = motion_for_role_affect(envelope.affect)
        if motion:
            self._avatar.set_state(motion, loop=False)
        return envelope.speech, envelope
