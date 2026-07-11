from __future__ import annotations

import logging
import threading
from typing import cast

import pytest

from lumina_lite.companion.events import EventBus, EventType, RuntimeEvent

EXPECTED_EVENT_TYPES = {
    "agent_cli_error_delta",
    "agent_cli_json",
    "agent_cli_output_delta",
    "agent_cli_permission_required",
    "agent_decision_made",
    "agent_step_finished",
    "agent_step_started",
    "agent_task_finished",
    "agent_task_plan_created",
    "agent_task_started",
    "assistant_message_delta",
    "assistant_message_finished",
    "assistant_message_interrupted",
    "assistant_message_started",
    "avatar_motion_requested",
    "companion_memory_captured",
    "companion_turn_assessed",
    "config_changed",
    "config_recovery_notice",
    "context_pack_built",
    "emotion_changed",
    "memory_context_reset",
    "memory_index_rebuilt",
    "memory_item_archived",
    "memory_item_confirmed",
    "memory_item_created",
    "memory_item_pending",
    "memory_item_updated",
    "memory_task_phase_summary_created",
    "memory_turn_recorded",
    "runtime_error",
    "runtime_ready",
    "session_resume_hint_built",
    "setup_check_completed",
    "stt_finished",
    "stt_started",
    "tts_finished",
    "tts_started",
    "turn_finished",
    "turn_rejected",
    "turn_started",
    "turn_status",
    "user_message_recorded",
}


def test_event_type_is_the_complete_runtime_event_vocabulary() -> None:
    assert {event_type.value for event_type in EventType} == EXPECTED_EVENT_TYPES


def test_event_bus_rejects_untyped_event_names() -> None:
    bus = EventBus()
    untyped_name = "runtime_" + "ready"

    with pytest.raises(TypeError, match="EventType"):
        bus.publish(cast(EventType, untyped_name))
    with pytest.raises(TypeError, match="EventType"):
        RuntimeEvent(type=cast(EventType, untyped_name))


def test_publish_uses_a_stable_snapshot_during_concurrent_subscription_changes() -> None:
    bus = EventBus()
    callback_started = threading.Event()
    release_callback = threading.Event()
    delivered: list[str] = []

    def slow_handler(_event: RuntimeEvent) -> None:
        delivered.append("slow")
        callback_started.set()
        assert release_callback.wait(timeout=2)

    def original_handler(_event: RuntimeEvent) -> None:
        delivered.append("original")

    def late_handler(_event: RuntimeEvent) -> None:
        delivered.append("late")

    bus.subscribe(slow_handler)
    unsubscribe_original = bus.subscribe(original_handler)
    publisher = threading.Thread(target=lambda: bus.publish(EventType.RUNTIME_READY))
    publisher.start()
    assert callback_started.wait(timeout=2)

    unsubscribe_original()
    bus.subscribe(late_handler)
    release_callback.set()
    publisher.join(timeout=2)

    assert not publisher.is_alive()
    assert delivered == ["slow", "original"]

    delivered.clear()
    bus.publish(EventType.RUNTIME_READY)
    assert delivered == ["slow", "late"]


def test_subscriber_failure_is_logged_without_starving_later_subscribers(caplog: pytest.LogCaptureFixture) -> None:
    bus = EventBus()
    delivered: list[RuntimeEvent] = []

    def broken_handler(_event: RuntimeEvent) -> None:
        raise RuntimeError("subscriber boom")

    bus.subscribe(broken_handler)
    bus.subscribe(delivered.append)

    with caplog.at_level(logging.ERROR, logger="lumina_lite.companion.events"):
        published = bus.publish(EventType.RUNTIME_READY, {"session_id": "session-test"})

    assert delivered == [published]
    assert published.type is EventType.RUNTIME_READY
    assert "Runtime event subscriber failed for runtime_ready" in caplog.text
    assert "subscriber boom" in caplog.text
