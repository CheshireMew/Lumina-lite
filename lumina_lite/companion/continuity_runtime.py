from __future__ import annotations

import hashlib
import logging
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.companion.continuity import (
    ContinuityDelivery,
    iso_utc,
    parse_datetime,
    utc_now,
)
from lumina_lite.companion.role.contracts import (
    CHECK_IN_EVENT_MESSAGE,
    REMINDER_EVENT_MESSAGE,
    WEEKLY_REVIEW_EVENT_MESSAGE,
)
from lumina_lite.companion.role.models import DialogueAct
from lumina_lite.companion.runtime_service_graph import RuntimeServiceGraph
from lumina_lite.companion.speech_pipeline import tts_style_for_affect
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.events import EventBus, EventType
from lumina_lite.observability import new_trace_id, observability_scope
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport

logger = logging.getLogger("lumina_lite.runtime.continuity")

CONTINUITY_POLL_SECONDS = 30.0
MAX_WEEKLY_TURNS = 60
MAX_WEEKLY_TEXT_CHARACTERS = 800


class ContinuityRuntimeController:
    """Durably turns due continuity records into one RoleHarness event turn."""

    def __init__(
        self,
        *,
        services: Callable[[], RuntimeServiceGraph],
        events: EventBus,
        avatar: AvatarDirector,
        context_factory: Callable[[], CompanionContext],
        queue_speech: Callable[[str, str], object],
        turn_active: Callable[[], bool],
        shutdown_event: threading.Event,
        session_id: str,
        poll_seconds: float = CONTINUITY_POLL_SECONDS,
    ) -> None:
        self._services = services
        self._events = events
        self._avatar = avatar
        self._context_factory = context_factory
        self._queue_speech = queue_speech
        self._turn_active = turn_active
        self._shutdown_event = shutdown_event
        self._session_id = session_id
        self._poll_seconds = max(1.0, float(poll_seconds))
        self._processing_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._unsubscribe = events.subscribe(self._observe_event)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run,
            name="lumina-continuity",
            daemon=True,
        )
        self._thread.start()

    def run_once(self, *, now: datetime | None = None) -> int:
        if self._stop_event.is_set() or self._shutdown_event.is_set() or self._turn_active():
            return 0
        if not self._processing_lock.acquire(blocking=False):
            return 0
        try:
            moment = now or utc_now()
            services = self._services()
            state = services.continuity.store.read()
            if not state.settings.proactive_enabled:
                return 0
            weekly_facts = self._weekly_facts(services, moment)
            services.continuity.collect_due_deliveries(
                now=moment,
                weekly_facts=weekly_facts,
            )
            delivered = 0
            for item in services.continuity.pending_deliveries():
                if self._shutdown_event.is_set() or self._turn_active():
                    break
                self._process_delivery(services, item)
                delivered += 1
            return delivered
        finally:
            self._processing_lock.release()

    def request_shutdown(self) -> None:
        self._stop_event.set()
        self._unsubscribe()

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        thread = self._thread
        if thread is None:
            return ShutdownReport()
        thread.join(max(0, deadline.remaining_milliseconds()) / 1000)
        return ShutdownReport(("continuity-runtime",)) if thread.is_alive() else ShutdownReport()

    def _run(self) -> None:
        while not self._stop_event.is_set() and not self._shutdown_event.is_set():
            try:
                self.run_once()
            except Exception:
                logger.exception("CONTINUITY POLL FAILED")
            self._stop_event.wait(self._poll_seconds)

    def _observe_event(self, event: object) -> None:
        if getattr(event, "type", None) is not EventType.USER_MESSAGE_RECORDED:
            return
        try:
            self._services().continuity.record_interaction()
        except Exception:
            logger.exception("CONTINUITY INTERACTION WRITE FAILED")

    def _process_delivery(
        self,
        services: RuntimeServiceGraph,
        item: ContinuityDelivery,
    ) -> None:
        trace_id = new_trace_id()
        turn_id = _delivery_turn_id(item.delivery_id)
        with observability_scope(
            trace_id=trace_id,
            session_id=self._session_id,
            turn_id=turn_id,
            operation="continuity_event",
        ):
            context = replace(
                self._context_factory(),
                turn_id=turn_id,
                trace_id=trace_id,
            )
            current = item
            if current.status == "staged":
                fallback = _fallback_speech(current)
                envelope = services.role_harness.respond(
                    context,
                    user_message=_event_message(current.kind),
                    runtime_facts={
                        f"continuity_{current.delivery_id}": {
                            "kind": current.kind,
                            "source_id": current.source_id,
                            **current.facts,
                        }
                    },
                    forced_act=_dialogue_act(current.kind),
                    fallback=fallback,
                    should_stop=self._shutdown_event.is_set,
                )
                current = services.continuity.enrich_delivery(
                    current.delivery_id,
                    speech=envelope.speech,
                    affect=envelope.affect,
                )
                if current.kind == "weekly_review":
                    services.continuity.create_review_from_delivery(
                        current.delivery_id,
                        content=current.speech,
                        source_turn_ids=_weekly_source_ids(current.facts),
                    )
            if current.status == "enriched":
                envelope_metadata = {
                    "role_turn_route": "runtime_event",
                    "role_dialogue_act": _dialogue_act(current.kind).value,
                    "role_affect": current.affect,
                    "continuity": {
                        "delivery_id": current.delivery_id,
                        "kind": current.kind,
                        "source_id": current.source_id,
                    },
                }
                persisted_turn_id, _persisted, _created = services.turns.record_completed_idempotent(
                    context,
                    user_message="",
                    assistant_message=current.speech,
                    role_metadata=envelope_metadata,
                    delivery_id=f"continuity:{current.delivery_id}",
                )
                current = services.continuity.advance_delivery(
                    current.delivery_id,
                    "history_committed",
                    history_turn_id=persisted_turn_id,
                )
            if current.status != "history_committed":
                return
            current = services.continuity.advance_delivery(
                current.delivery_id,
                "presented",
            )
            message_id = _delivery_message_id(current.delivery_id)
            event_context = {
                "message_id": message_id,
                "turn_id": current.history_turn_id or turn_id,
                "phase": "continuity_event",
                "continuity_delivery_id": current.delivery_id,
                "continuity_kind": current.kind,
            }
            self._events.publish(EventType.ASSISTANT_MESSAGE_STARTED, event_context)
            self._events.publish(
                EventType.ASSISTANT_MESSAGE_DELTA,
                {**event_context, "content": current.speech},
            )
            self._events.publish(
                EventType.ASSISTANT_MESSAGE_FINISHED,
                {**event_context, "content": current.speech, "artifacts": []},
            )
            settings = services.continuity.store.read().settings
            self._events.publish(
                EventType.CONTINUITY_DELIVERY_PRESENTED,
                {
                    "delivery_id": current.delivery_id,
                    "kind": current.kind,
                    "source_id": current.source_id,
                    "speech": current.speech,
                    "desktop_notifications": settings.desktop_notifications,
                },
            )
            self._avatar.set_affect(current.affect, loop=False)
            if settings.proactive_tts:
                self._queue_speech(
                    current.speech,
                    tts_style_for_affect(current.affect),
                )

    def _weekly_facts(
        self,
        services: RuntimeServiceGraph,
        now: datetime,
    ) -> dict[str, object]:
        cutoff = now - timedelta(days=7)
        selected: list[dict[str, object]] = []
        for turn in services.memory.list_recent_turns(MAX_WEEKLY_TURNS * 2):
            when = parse_datetime(str(turn.get("time") or ""), field_name="turn_time")
            if when is None or when < cutoff or str(turn.get("status") or "") != "completed":
                continue
            selected.append(
                {
                    "id": str(turn.get("id") or ""),
                    "time": str(turn.get("time") or ""),
                    "user": _bounded(str(turn.get("user_message") or "")),
                    "assistant": _bounded(str(turn.get("assistant_message") or "")),
                }
            )
        selected = selected[-MAX_WEEKLY_TURNS:]
        open_commitments = [
            {
                "id": item.get("commitment_id"),
                "title": item.get("title"),
                "due_at": item.get("due_at"),
            }
            for item in services.continuity.commitments()
            if item.get("status") == "active"
        ][:30]
        return {
            "period_end": iso_utc(now),
            "period_start": iso_utc(cutoff),
            "turns": selected,
            "open_commitments": open_commitments,
        }


def _event_message(kind: str) -> str:
    if kind == "reminder":
        return REMINDER_EVENT_MESSAGE
    if kind == "weekly_review":
        return WEEKLY_REVIEW_EVENT_MESSAGE
    return CHECK_IN_EVENT_MESSAGE


def _dialogue_act(kind: str) -> DialogueAct:
    if kind == "reminder":
        return DialogueAct.REMINDER
    if kind == "weekly_review":
        return DialogueAct.WEEKLY_REVIEW
    return DialogueAct.CHECK_IN


def _fallback_speech(delivery: ContinuityDelivery) -> str:
    if delivery.kind == "reminder":
        title = str(delivery.facts.get("title") or "之前记下的事情").strip()
        return f"提醒你：{title}。"
    if delivery.kind == "weekly_review":
        turns = delivery.facts.get("turns")
        turn_count = len(turns) if isinstance(turns, list) else 0
        commitments = delivery.facts.get("open_commitments")
        open_count = len(commitments) if isinstance(commitments, list) else 0
        return f"这周留下了 {turn_count} 段对话，还有 {open_count} 件事可以继续。我把回顾整理好了。"
    if delivery.kind == "morning_check_in":
        return "早上好。今天想先从哪件事开始？"
    if delivery.kind == "evening_check_in":
        return "晚上好。今天过得怎么样，有没有什么想和我聊聊？"
    if delivery.kind == "welcome_back":
        return "你回来啦。最近过得怎么样？"
    return "有一阵子没聊了。你最近还好吗？"


def _weekly_source_ids(facts: dict[str, object]) -> tuple[str, ...]:
    turns = facts.get("turns")
    if not isinstance(turns, list):
        return ()
    return tuple(
        str(item.get("id") or "")
        for item in turns
        if isinstance(item, dict) and str(item.get("id") or "")
    )


def _delivery_turn_id(delivery_id: str) -> str:
    digest = hashlib.sha256(delivery_id.encode("utf-8")).hexdigest()[:24]
    return f"turn_continuity_{digest}"


def _delivery_message_id(delivery_id: str) -> str:
    digest = hashlib.sha256(delivery_id.encode("utf-8")).hexdigest()[:20]
    return f"message_continuity_{digest}"


def _bounded(value: str) -> str:
    text = value.strip()
    return text if len(text) <= MAX_WEEKLY_TEXT_CHARACTERS else text[:MAX_WEEKLY_TEXT_CHARACTERS].rstrip() + "…"
