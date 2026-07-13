from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import cast
from zipfile import ZipFile

import pytest

from lumina_lite.companion.events import EventBus, EventType, RuntimeEvent
from lumina_lite.diagnostics import (
    config_change_audit,
    configure_file_logging,
    create_diagnostic_bundle,
    developer_json,
    log_runtime_event,
)
from lumina_lite.observability import observability_scope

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
    "agent_task_status_changed",
    "assistant_message_delta",
    "assistant_message_finished",
    "assistant_message_interrupted",
    "assistant_message_started",
    "avatar_motion_requested",
    "companion_turn_assessed",
    "config_changed",
    "config_recovery_notice",
    "context_pack_built",
    "emotion_changed",
    "memory_index_rebuilt",
    "memory_item_archived",
    "memory_item_confirmed",
    "memory_item_created",
    "memory_item_pending",
    "memory_item_updated",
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
    "turn_failed",
    "turn_rejected",
    "turn_started",
    "turn_status",
    "user_message_recorded",
}


def test_event_type_is_the_complete_runtime_event_vocabulary() -> None:
    assert {event_type.value for event_type in EventType} == EXPECTED_EVENT_TYPES


def test_developer_json_redacts_nested_credentials_but_keeps_messages() -> None:
    text = developer_json(
        {
            "api_key": "sk-secret",
            "headers": {"Authorization": "Bearer secret", "Accept": "application/json"},
            "messages": [{"role": "user", "content": "完整消息"}],
            "nested": {"password": "hidden", "session_token": "hidden-too"},
        }
    )

    assert "sk-secret" not in text
    assert "Bearer secret" not in text
    assert "hidden-too" not in text
    assert text.count("<redacted>") == 4
    assert "完整消息" in text
    assert "application/json" in text


def test_runtime_event_logger_emits_developer_events_but_skips_frame_deltas(caplog) -> None:
    with caplog.at_level(logging.INFO, logger="lumina_lite.runtime_events"):
        log_runtime_event(RuntimeEvent(EventType.USER_MESSAGE_RECORDED, {"content": "你好"}))
        log_runtime_event(RuntimeEvent(EventType.AVATAR_MOTION_REQUESTED, {"motion": "idle"}))
        log_runtime_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_DELTA, {"content": "你"}))

    assert "RUNTIME EVENT user_message_recorded" in caplog.text
    assert "你好" in caplog.text
    assert "avatar_motion_requested" not in caplog.text
    assert "assistant_message_delta" not in caplog.text


def test_runtime_event_logger_keeps_complete_agent_protocol_and_redacts_credentials(caplog) -> None:
    with caplog.at_level(logging.INFO, logger="lumina_lite.runtime_events"):
        log_runtime_event(
            RuntimeEvent(
                EventType.AGENT_CLI_JSON,
                {
                    "engine": "claude_code",
                    "message": {
                        "type": "result",
                        "result": "完整 Agent 结果",
                        "api_key": "agent-secret",
                    },
                },
            )
        )

    assert "RUNTIME EVENT agent_cli_json" in caplog.text
    assert "完整 Agent 结果" in caplog.text
    assert "agent-secret" not in caplog.text
    assert "<redacted>" in caplog.text


def test_file_logging_writes_utf8_log_and_uses_rotating_handler(tmp_path: Path) -> None:
    namespace_logger = logging.getLogger("lumina_lite")
    path = configure_file_logging(tmp_path)
    with observability_scope(
        trace_id="trace-test",
        session_id="session-test",
        turn_id="turn-test",
        task_id="task-test",
        operation="test_operation",
    ):
        logging.getLogger("lumina_lite.test").warning("完整日志落盘")
    file_handlers = [
        handler
        for handler in namespace_logger.handlers
        if getattr(handler, "_lumina_file_handler", False)
    ]
    try:
        for handler in file_handlers:
            handler.flush()
        assert path == tmp_path.resolve() / "logs" / "lumina-lite.log"
        content = path.read_text(encoding="utf-8")
        assert "完整日志落盘" in content
        assert "trace=trace-test" in content
        assert "turn=turn-test" in content
        assert "task=task-test" in content
        assert "op=test_operation" in content
        assert file_handlers[0].maxBytes == 25 * 1024 * 1024
        assert file_handlers[0].backupCount == 12
    finally:
        for handler in file_handlers:
            namespace_logger.removeHandler(handler)
            handler.close()


def test_config_change_audit_is_field_level_and_redacts_api_keys() -> None:
    changes = config_change_audit(
        {"agent": {"timeout": 30}, "profiles": [{"api_key": "old-secret"}]},
        {"agent": {"timeout": 60}, "profiles": [{"api_key": "new-secret"}]},
    )

    payload = json.dumps(changes, ensure_ascii=False)
    assert "agent.timeout" in payload
    assert "30" in payload and "60" in payload
    assert "old-secret" not in payload
    assert "new-secret" not in payload
    assert payload.count("<redacted>") == 2


def test_diagnostic_bundle_contains_replay_evidence_and_redacts_free_text_secrets(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.models import AppConfig, AppSection, MemorySection

    data_dir = tmp_path / "data"
    memory_root = data_dir / "memory"
    (data_dir / "logs").mkdir(parents=True)
    (memory_root / "history").mkdir(parents=True)
    (data_dir / "logs" / "lumina-lite.log").write_text(
        "Authorization: Bearer secret-token\napi_key=sk-abcdefghijklmnop\n正常日志",
        encoding="utf-8",
    )
    (memory_root / "history" / "2026-07-12.jsonl").write_text(
        '{"user_message":"复盘内容"}\n',
        encoding="utf-8",
    )
    config = AppConfig(
        app=AppSection(data_dir=data_dir),
        memory=MemorySection(path=memory_root),
    )

    bundle = create_diagnostic_bundle(
        data_dir=data_dir,
        config=config,
        config_path=tmp_path / "lumina-lite.toml",
        memory_root=memory_root,
        runtime_snapshot={"session_id": "session-test"},
    )

    with ZipFile(bundle) as archive:
        names = set(archive.namelist())
        log_text = archive.read("logs/lumina-lite.log").decode("utf-8")
        assert {"manifest.json", "environment.json", "config/config.json", "runtime/snapshot.json"} <= names
        assert "memory/history/2026-07-12.jsonl" in names
        assert "正常日志" in log_text
        assert "secret-token" not in log_text
        assert "sk-abcdefghijklmnop" not in log_text


def test_global_thread_exception_is_persisted_with_traceback(tmp_path: Path) -> None:
    project_root = Path(__file__).resolve().parents[1]
    script = "\n".join(
        [
            "import logging, threading",
            "from lumina_lite.diagnostics import configure_console_logging, configure_file_logging, install_global_exception_logging",
            f"data_dir = {str(tmp_path)!r}",
            "configure_console_logging()",
            "configure_file_logging(data_dir)",
            "install_global_exception_logging(data_dir)",
            "def fail(): raise RuntimeError('thread-crash-evidence')",
            "thread = threading.Thread(target=fail, name='traceback-test')",
            "thread.start()",
            "thread.join()",
            "for handler in logging.getLogger('lumina_lite').handlers: handler.flush()",
        ]
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(project_root)

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=project_root,
        env=env,
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )

    assert result.returncode == 0
    log_text = (tmp_path / "logs" / "lumina-lite.log").read_text(encoding="utf-8")
    assert "UNCAUGHT THREAD EXCEPTION" in log_text
    assert "thread-crash-evidence" in log_text
    assert "Traceback" in log_text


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
