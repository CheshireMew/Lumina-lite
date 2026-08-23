from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any
from uuid import uuid4

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.companion.agent_backend_lumina import LuminaCliBackend
from lumina_lite.companion.agent_control import (
    append_agent_artifact_links,
    format_agent_companion_fallback,
)
from lumina_lite.companion.agent_models import AgentExecutionRequest
from lumina_lite.companion.agent_results import (
    AgentTaskResult,
    interrupted_task_result,
)
from lumina_lite.companion.agent_runtime import AgentRuntimeService
from lumina_lite.companion.agent_task_contract import (
    AgentTaskAdoptionContext,
    AgentTaskManagerPort,
    AgentTaskWork,
    build_task_plan,
    task_plan_revision,
    task_sources,
)
from lumina_lite.companion.agent_task_manager import AgentTaskManager
from lumina_lite.companion.agent_task_store import AgentTaskStore, same_workspace
from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.conversation_publisher import ConversationPublisher
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.companion.lumina_cli_protocol import task_brief_from_wire
from lumina_lite.companion.lumina_cli_task_manager import LuminaCliTaskManager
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
from lumina_lite.companion.speech_runtime import SpeechRuntime
from lumina_lite.companion.task_brief import TaskBrief
from lumina_lite.companion.task_page import AgentTaskPage
from lumina_lite.companion.turn_support import (
    TaskResultDisplaySummary,
    build_task_result_display_summary,
    message_event_context,
    motion_for_role_affect,
    new_message_id,
    publish_assistant_finished,
    role_history_metadata,
    task_result_history_metadata,
    task_result_role_facts,
)
from lumina_lite.observability import (
    current_observability_context,
    new_trace_id,
    new_turn_id,
    observability_scope,
)
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport

logger = logging.getLogger("lumina_lite.runtime.background_agent")


@dataclass(frozen=True, slots=True)
class BackgroundAgentRequest:
    task_id: str
    user_message: str
    task_brief: TaskBrief
    parent_trace_id: str
    origin_turn_id: str
    workspace_root: str


class BackgroundAgentCoordinator:
    """Owns background Agent task execution and task-result conversation turns."""

    def __init__(
        self,
        *,
        events: EventBus,
        services: Callable[[], RuntimeServiceGraph],
        speech: SpeechRuntime,
        avatar: AvatarDirector,
        session_id: str,
        shutdown_event: threading.Event,
        context_factory: Callable[[], CompanionContext],
        schedule_conversation_curation: Callable[[], None],
        conversation: ConversationPublisher,
        task_store: AgentTaskStore,
    ) -> None:
        self._events = events
        self._services = services
        self._speech = speech
        self._avatar = avatar
        self._session_id = session_id
        self._shutdown_event = shutdown_event
        self._context_factory = context_factory
        self._schedule_conversation_curation = schedule_conversation_curation
        self._conversation = conversation
        self._task_store = task_store
        self._task_manager_lock = threading.RLock()
        self._tasks: AgentTaskManagerPort
        self._tasks = self.prepare_task_manager(services().agent_runtime)
        self.activate_task_manager(self._tasks)

    def prepare_task_manager(
        self,
        agent_runtime: AgentRuntimeService,
    ) -> AgentTaskManagerPort:
        if agent_runtime.owns_task_truth:
            backend = agent_runtime.backend
            if not isinstance(backend, LuminaCliBackend):
                raise TypeError(
                    "Agent backend claims task ownership without a Lumina CLI client."
                )
            return LuminaCliTaskManager(
                events=self._events,
                backend=backend,
            )
        return AgentTaskManager(
            events=self._events,
            cancel_active_execution=self._cancel_active_execution,
            store=self._task_store,
        )

    def activate_task_manager(
        self,
        manager: AgentTaskManagerPort,
    ) -> None:
        manager.activate_projection(
            lambda context, records: self._adopt_projected_tasks(
                context,
                manager,
                records,
            )
        )

    def replace_task_manager(
        self,
        manager: AgentTaskManagerPort,
    ) -> AgentTaskManagerPort:
        with self._task_manager_lock:
            previous = self._tasks
            self._tasks = manager
        try:
            self.activate_task_manager(manager)
        except Exception:
            with self._task_manager_lock:
                if self._tasks is manager:
                    self._tasks = previous
            raise
        return previous

    def dispose_task_manager(
        self,
        manager: AgentTaskManagerPort,
    ) -> None:
        manager.request_shutdown()

    def can_reconfigure(self) -> bool:
        with self._task_manager_lock:
            manager = self._tasks
        return manager.can_reconfigure()

    def request_shutdown(self) -> None:
        with self._task_manager_lock:
            manager = self._tasks
        manager.request_shutdown()

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        return self._tasks.wait_for_shutdown(deadline)

    def active_snapshots(self) -> list[dict[str, object]]:
        return self._tasks.active_snapshots(workspace_root=self._workspace_root())

    def task_history(
        self,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> AgentTaskPage:
        return self._tasks.task_history(
            workspace_root=self._workspace_root(),
            page=page,
            page_size=page_size,
        )

    def task_detail(self, task_id: str) -> dict[str, object] | None:
        return self._tasks.task_detail(
            task_id,
            workspace_root=self._workspace_root(),
        )

    def storage_diagnostics(self) -> dict[str, object]:
        return self._tasks.storage_diagnostics()

    def publish_storage_notice(self) -> None:
        diagnostics = self.storage_diagnostics()
        raw_records = diagnostics.get("corrupt_records")
        records = raw_records if isinstance(raw_records, list) else []
        if not records:
            return
        files = [
            str(item.get("file") or "")
            for item in records
            if isinstance(item, dict) and str(item.get("file") or "")
        ]
        self._events.publish(
            EventType.RUNTIME_ERROR,
            {
                "kind": "agent_task_storage_corrupt",
                "message": (
                    "有部分后台任务记录已损坏。原文件已保留，应用不会覆盖；"
                    "修复前这些记录不会出现在任务历史中。"
                ),
                "files": files,
                "count": len(records),
            },
        )

    def retry(self, task_id: str) -> str:
        snapshot = self._tasks.snapshot(
            task_id,
            workspace_root=self._workspace_root(),
        )
        if snapshot is None or str(snapshot.get("status") or "") != "interrupted":
            return ""
        task_brief = TaskBrief.from_dict(snapshot.get("task_brief"))
        if not task_brief.is_ready:
            return ""
        return self.enqueue(
            user_message="",
            task_brief=task_brief,
            retry_of=task_id,
        )

    def cancel(self, task_id: str) -> bool:
        return self._tasks.cancel(
            task_id,
            workspace_root=self._workspace_root(),
        )

    def revise(self, task_id: str, instruction: str) -> bool:
        return self._tasks.revise(
            task_id,
            instruction=instruction,
            workspace_root=self._workspace_root(),
        )

    def wait_for_idle(self, timeout: float | None = None) -> bool:
        return self._tasks.wait_for_idle(timeout)

    def prompt_context(self) -> str:
        return self._tasks.prompt_context(workspace_root=self._workspace_root())

    def session_resume_hint(self) -> str:
        return self._tasks.session_resume_hint(
            workspace_root=self._workspace_root()
        )

    def permission_answered(self, task_id: str = "") -> None:
        self._tasks.permission_answered(
            task_id,
            workspace_root=self._workspace_root(),
        )

    def answer_permission(self, question_id: str, answer: str) -> bool:
        accepted = self._services().agent_runtime.answer_permission(question_id, answer)
        if accepted:
            self._tasks.permission_answered(workspace_root=self._workspace_root())
        return accepted

    def _workspace_root(self) -> str:
        return str(self._services().agent_runtime.workspace_root)

    def _cancel_active_execution(self) -> bool:
        services = self._services()
        agent_cancelled = services.agent_runtime.cancel()
        services.providers.llm.stop()
        return agent_cancelled

    def start_task(
        self,
        context: CompanionContext,
        user_message: str,
        task_brief: TaskBrief,
        *,
        acknowledgement: str,
        role_envelope: ConversationTurnEnvelope,
        tts_generation: int,
        task_id: str = "",
    ) -> str:
        if not task_brief.is_ready:
            raise ValueError("Agent task is not ready for execution.")
        resolved_task_id = task_id or f"task_{uuid4().hex[:12]}"
        request, work = self._prepare_task(
            user_message=user_message,
            task_brief=task_brief,
            task_id=resolved_task_id,
        )
        self._tasks.reserve(work)
        with observability_scope(task_id=resolved_task_id):
            try:
                if not self._services().turns.complete(
                    context,
                    acknowledgement,
                    role_metadata=role_history_metadata(role_envelope),
                ):
                    raise RuntimeError(f"turn_not_pending:{context.turn_id}")
                self._publish_task_acknowledgement(
                    acknowledgement,
                    task_id=resolved_task_id,
                )
                self._tasks.activate(request.task_id)
            except Exception as exc:
                self._tasks.abort_reservation(
                    request.task_id,
                    detail=str(exc).strip() or type(exc).__name__,
                )
                raise
            self._schedule_conversation_curation()
            self._speech.queue_speech(
                acknowledgement,
                tts_generation,
                tts_style_for_affect(role_envelope.affect),
            )
        self._events.publish(
            EventType.TURN_STATUS,
            {"status": "idle", "message": "任务已接收"},
        )
        return resolved_task_id

    def handle_task_control_turn(
        self,
        context: CompanionContext,
        user_message: str,
        envelope: ConversationTurnEnvelope,
        *,
        tts_generation: int,
    ) -> None:
        control = envelope.task_control
        if control is None:
            return
        task_id = control.task_id
        snapshot = self._tasks.snapshot(
            task_id,
            workspace_root=self._workspace_root(),
        )
        reply = envelope.speech
        if control.action == "cancel":
            if not self._tasks.cancel(
                task_id,
                workspace_root=self._workspace_root(),
            ):
                reply = "那个任务已经结束了。"
        elif control.action == "respond_permission":
            question_id = str((snapshot or {}).get("permission_question_id") or "")
            raw_options = (snapshot or {}).get("permission_options")
            options = {
                str(value) for value in raw_options
            } if isinstance(raw_options, list) else set()
            accepted = not (
                not question_id
                or control.permission_answer not in options
                or not self.answer_permission(question_id, control.permission_answer)
            )
            if not accepted:
                reply = "这个授权问题已经失效了。"
        elif control.action == "revise":
            if not self.revise(task_id, control.revision_instruction):
                reply = "这个任务现在不能修订；只有 Lumina CLI 中排队或运行的任务可以原地修订。"
        elif control.action == "follow_up":
            follow_up = control.follow_up_task
            if follow_up is not None and snapshot is not None:
                self.start_task(
                    context,
                    user_message,
                    follow_up,
                    acknowledgement=reply,
                    role_envelope=envelope,
                    tts_generation=tts_generation,
                )
                return
            reply = "我没找到你说的那个任务。"
        self._conversation.finish_direct_reply(
            context,
            reply,
            role_envelope=envelope,
        )
        self._speech.queue_speech(
            reply,
            tts_generation,
            tts_style_for_affect(envelope.affect),
        )

    def enqueue(
        self,
        *,
        user_message: str,
        task_brief: TaskBrief,
        task_id: str = "",
        retry_of: str = "",
    ) -> str:
        if not task_brief.is_ready:
            raise ValueError("Agent task is not ready for execution.")
        request, work = self._prepare_task(
            user_message=user_message,
            task_brief=task_brief,
            task_id=task_id or f"task_{uuid4().hex[:12]}",
            retry_of=retry_of,
        )
        self._tasks.submit(work)
        return request.task_id

    def _prepare_task(
        self,
        *,
        user_message: str,
        task_brief: TaskBrief,
        task_id: str,
        retry_of: str = "",
    ) -> tuple[BackgroundAgentRequest, AgentTaskWork]:
        observation = current_observability_context()
        agent_runtime = self._services().agent_runtime
        workspace_root = str(agent_runtime.workspace_root)
        request = BackgroundAgentRequest(
            task_id=task_id,
            user_message=user_message,
            task_brief=task_brief,
            parent_trace_id=observation.trace_id,
            origin_turn_id=observation.turn_id,
            workspace_root=workspace_root,
        )
        work = AgentTaskWork(
            task_id=request.task_id,
            goal=task_brief.goal,
            runner=lambda: self._execute(request),
            on_finished=lambda result: self._finish(request, result),
            retry_of=retry_of,
            origin_turn_id=request.origin_turn_id,
            task_brief=task_brief.to_dict(),
            workspace_root=workspace_root,
            cli_id=agent_runtime.engine,
            permission_mode=agent_runtime.permission_mode,
            plan=build_task_plan(
                task_brief.to_dict(),
                cli_id=agent_runtime.engine,
                permission_mode=agent_runtime.permission_mode,
            ),
            sources=tuple(task_sources(task_brief.to_dict())),
        )
        return request, work

    def _adopt_projected_tasks(
        self,
        context: AgentTaskAdoptionContext,
        tasks: AgentTaskManagerPort,
        records: list[dict[str, Any]],
    ) -> None:
        client_id = context.client_id
        for record in records:
            task_id = str(record.get("id") or "")
            spec = record.get("spec")
            if not task_id or not isinstance(spec, dict):
                continue
            if (
                spec.get("kind") != "agent"
                or spec.get("source") != "lite"
                or spec.get("clientId") != client_id
            ):
                continue
            acknowledged = record.get("acknowledgedBy")
            if isinstance(acknowledged, list) and client_id in acknowledged:
                continue
            metadata = _object_dict(spec.get("metadata"))
            task_brief = TaskBrief.from_dict(
                task_brief_from_wire(spec.get("taskBrief"))
            )
            if not task_brief.is_ready:
                continue
            roots = spec.get("workspaceRoots")
            workspace_root = (
                str(roots[0])
                if isinstance(roots, list) and roots
                else self._workspace_root()
            )
            request = BackgroundAgentRequest(
                task_id=task_id,
                user_message=task_brief.instructions,
                task_brief=task_brief,
                parent_trace_id=str(metadata.get("parentTraceId") or ""),
                origin_turn_id=str(metadata.get("originTurnId") or ""),
                workspace_root=workspace_root,
            )
            task_brief_payload = task_brief.to_dict()
            plan_revision, _ = task_plan_revision(task_brief_payload)
            work = AgentTaskWork(
                task_id=task_id,
                goal=task_brief.goal,
                runner=partial(
                    self._execute_existing,
                    request,
                    context.run_existing,
                ),
                on_finished=partial(
                    self._finish,
                    request,
                ),
                retry_of=str(metadata.get("retryOf") or ""),
                origin_turn_id=request.origin_turn_id,
                task_brief=task_brief_payload,
                workspace_root=workspace_root,
                cli_id=context.engine,
                permission_mode=context.permission_mode,
                plan=build_task_plan(
                    task_brief_payload,
                    cli_id=context.engine,
                    permission_mode=context.permission_mode,
                    revision=plan_revision,
                    review_source=(
                        "user_revision"
                        if plan_revision > 1
                        else "explicit_task_request"
                    ),
                ),
                sources=tuple(task_sources(task_brief_payload)),
            )
            tasks.adopt(work)

    def _publish_task_acknowledgement(
        self, acknowledgement: str, *, task_id: str = ""
    ) -> None:
        message_id = new_message_id()
        message_context = message_event_context(
            message_id=message_id,
            phase="task_ack",
            task_id=task_id,
        )
        self._events.publish(EventType.ASSISTANT_MESSAGE_STARTED, message_context)
        self._events.publish(
            EventType.ASSISTANT_MESSAGE_DELTA,
            {**message_context, "content": acknowledgement},
        )
        publish_assistant_finished(
            self._events,
            text=acknowledgement,
            phase="task_ack",
            task_id=task_id,
            message_id=message_id,
        )

    def _execute(self, request: BackgroundAgentRequest) -> AgentTaskResult:
        with observability_scope(
            trace_id=new_trace_id("trace_agent_task"),
            parent_trace_id=request.parent_trace_id,
            session_id=self._session_id,
            turn_id=request.origin_turn_id,
            task_id=request.task_id,
            operation="agent_task_execution",
        ):
            if self._tasks.is_cancel_requested(request.task_id):
                return interrupted_task_result(request.task_brief.goal)
            agent_runtime = self._services().agent_runtime
            if not same_workspace(
                agent_runtime.workspace_root,
                request.workspace_root,
            ):
                return interrupted_task_result(
                    request.task_brief.goal,
                    summary="授权工作区已经切换；旧工作区任务未执行。",
                )
            execution_token = agent_runtime.prepare_execution()
            if self._tasks.is_cancel_requested(request.task_id):
                agent_runtime.cancel()
                return interrupted_task_result(request.task_brief.goal)
            return agent_runtime.run(
                AgentExecutionRequest(
                    goal=request.task_brief.goal,
                    task_id=request.task_id,
                    user_message=request.user_message,
                    task_brief=request.task_brief.to_dict(),
                    origin_turn_id=request.origin_turn_id,
                    parent_trace_id=request.parent_trace_id,
                ),
                execution_token=execution_token,
            )

    def _execute_existing(
        self,
        request: BackgroundAgentRequest,
        run_existing: Callable[[AgentExecutionRequest], AgentTaskResult],
    ) -> AgentTaskResult:
        with observability_scope(
            trace_id=new_trace_id("trace_agent_resume"),
            parent_trace_id=request.parent_trace_id,
            session_id=self._session_id,
            turn_id=request.origin_turn_id,
            task_id=request.task_id,
            operation="agent_task_resume",
        ):
            return run_existing(
                AgentExecutionRequest(
                    goal=request.task_brief.goal,
                    task_id=request.task_id,
                    user_message=request.user_message,
                    task_brief=request.task_brief.to_dict(),
                    origin_turn_id=request.origin_turn_id,
                    parent_trace_id=request.parent_trace_id,
                )
            )

    def _finish(
        self,
        request: BackgroundAgentRequest,
        task_result: AgentTaskResult,
    ) -> None:
        def should_stop() -> bool:
            return self._shutdown_event.is_set() or self._tasks.is_cancel_requested(
                request.task_id
            )

        if task_result.interrupted or should_stop():
            return
        with observability_scope(
            trace_id=new_trace_id("trace_agent_result"),
            parent_trace_id=request.parent_trace_id,
            session_id=self._session_id,
            turn_id=new_turn_id(),
            task_id=request.task_id,
            operation="agent_task_result",
        ):
            if not same_workspace(self._workspace_root(), request.workspace_root):
                return
            context = self._context_factory()
            result_summary = build_task_result_display_summary(
                task_result,
                request.task_brief,
            )
            assistant_message, role_envelope = self._companion_reply(
                context,
                task_result,
                result_summary,
                should_stop=should_stop,
            )
            if should_stop() or not same_workspace(
                context.workspace_root,
                request.workspace_root,
            ):
                return
            display_message = append_agent_artifact_links(
                assistant_message,
                result_summary,
            )

            def commit_result() -> None:
                message_id = new_message_id()
                message_context = message_event_context(
                    message_id=message_id,
                    phase="task_result",
                    task_id=request.task_id,
                )
                turns = self._services().turns
                turns.begin(context, "")
                try:
                    if not turns.complete(
                        context,
                        display_message,
                        role_metadata={
                            **role_history_metadata(role_envelope),
                            **task_result_history_metadata(
                                result_summary,
                            ),
                        },
                    ):
                        raise RuntimeError(
                            f"turn_not_pending:{context.turn_id}"
                        )
                except Exception as exc:
                    turns.fail(
                        context,
                        kind="agent_result_persistence",
                        detail=str(exc).strip() or type(exc).__name__,
                        exception_type=type(exc).__name__,
                    )
                    raise
                self._schedule_conversation_curation()
                self._events.publish(
                    EventType.ASSISTANT_MESSAGE_STARTED,
                    message_context,
                )
                self._events.publish(
                    EventType.ASSISTANT_MESSAGE_DELTA,
                    {**message_context, "content": display_message},
                )
                publish_assistant_finished(
                    self._events,
                    text=display_message,
                    task_result_summary=result_summary,
                    phase="task_result",
                    task_id=request.task_id,
                    message_id=message_id,
                )
                self._speech.queue_speech(
                    assistant_message,
                    self._speech.current_tts_generation(),
                    tts_style_for_affect(role_envelope.affect),
                )

            self._tasks.commit_finalization(request.task_id, commit_result)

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
            runtime_facts = task_result_role_facts(result_summary)
            return fallback, ConversationTurnEnvelope(
                route=TurnRoute.RUNTIME_EVENT,
                dialogue_act=DialogueAct.TASK_RESULT,
                user_need=UserNeed.ACTION,
                response_mode=ResponseMode.ANSWER,
                speech=fallback,
                affect="serious",
                grounding=TurnGrounding(
                    claims=(
                        GroundedClaim(
                            kind=GroundingKind.RUNTIME,
                            text="任务执行失败或被中断",
                            source_refs=("task",),
                        ),
                    ),
                ),
                runtime_refs=tuple(runtime_facts),
            )
        try:
            envelope = self._services().role_harness.respond(
                context,
                user_message=TASK_RESULT_EVENT_MESSAGE,
                runtime_facts=task_result_role_facts(result_summary),
                forced_act=DialogueAct.TASK_RESULT,
                fallback=fallback,
                should_stop=should_stop,
                on_context_pack=lambda pack: self._conversation.publish_context_pack_debug(
                    pack, phase="runtime_event_turn"
                ),
            )
        except Exception as exc:
            logger.error(
                "AGENT RESULT PRESENTATION FAILED; using deterministic result | exception_type=%s",
                type(exc).__name__,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            runtime_facts = task_result_role_facts(result_summary)
            envelope = ConversationTurnEnvelope(
                route=TurnRoute.RUNTIME_EVENT,
                dialogue_act=DialogueAct.TASK_RESULT,
                user_need=UserNeed.ACTION,
                response_mode=ResponseMode.ANSWER,
                speech=fallback,
                grounding=TurnGrounding(
                    claims=(
                        GroundedClaim(
                            kind=GroundingKind.RUNTIME,
                            text="任务执行结果已生成",
                            source_refs=("task",),
                        ),
                    ),
                ),
                runtime_refs=tuple(runtime_facts),
                validation_error=str(exc),
            )
        message = envelope.speech
        motion = motion_for_role_affect(envelope.affect)
        if motion:
            self._avatar.set_state(motion, loop=False)
        return message, envelope


def _object_dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}
