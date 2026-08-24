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

import lumina_lite.config_audit as config_audit
import lumina_lite.diagnostic_bundle as diagnostic_bundle
import lumina_lite.diagnostics as diagnostics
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
    "agent_task_projection_ready",
    "assistant_message_delta",
    "assistant_message_finished",
    "assistant_message_interrupted",
    "assistant_message_started",
    "avatar_motion_requested",
    "avatar_package_imported",
    "role_turn_decided",
    "config_changed",
    "config_recovery_notice",
    "continuity_changed",
    "continuity_delivery_due",
    "continuity_delivery_presented",
    "context_pack_built",
    "data_backup_created",
    "data_restore_completed",
    "memory_index_rebuilt",
    "memory_item_archived",
    "memory_item_confirmed",
    "memory_item_created",
    "memory_item_pending",
    "memory_item_updated",
    "memory_turn_recorded",
    "runtime_error",
    "runtime_ready",
    "setup_check_completed",
    "system_notification",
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
    "workspace_profiles_changed",
}


def test_event_type_is_the_complete_runtime_event_vocabulary() -> None:
    assert {event_type.value for event_type in EventType} == EXPECTED_EVENT_TYPES


def test_event_bus_owns_the_published_payload_snapshot() -> None:
    bus = EventBus()
    received: list[RuntimeEvent] = []
    bus.subscribe(received.append)
    payload = {"content": "original", "nested": {"items": ["kept"]}}

    published = bus.publish(EventType.SYSTEM_NOTIFICATION, payload)
    payload["content"] = "mutated later"
    payload["nested"]["items"].append("mutated later")

    assert published.payload == {
        "content": "original",
        "nested": {"items": ["kept"]},
    }
    assert received == [published]


def test_event_subscribers_cannot_mutate_another_subscriber_snapshot() -> None:
    bus = EventBus()
    received: list[RuntimeEvent] = []

    def mutate(event: RuntimeEvent) -> None:
        event.payload["nested"]["items"].append("subscriber mutation")

    bus.subscribe(mutate)
    bus.subscribe(received.append)

    published = bus.publish(
        EventType.SYSTEM_NOTIFICATION,
        {"nested": {"items": ["original"]}},
    )

    assert published.payload == {"nested": {"items": ["original"]}}
    assert received[0].payload == {"nested": {"items": ["original"]}}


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


def test_developer_json_redacts_credentials_embedded_in_free_text() -> None:
    text = developer_json(
        {
            "message": (
                "request failed: Authorization: Bearer embedded-secret "
                "api_key=sk-abcdefghijklmnop"
            )
        }
    )

    assert "embedded-secret" not in text
    assert "sk-abcdefghijklmnop" not in text
    assert "Bearer [redacted]" in text
    assert "api_key=[redacted]" in text


def test_git_revision_reads_worktree_and_packed_refs_with_bounded_files(
    tmp_path: Path,
) -> None:
    from lumina_lite.runtime_diagnostics import _git_revision

    repository = tmp_path / "repository"
    repository.mkdir()
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    git_dir = repository / "worktrees" / "worktree"
    git_dir.mkdir(parents=True)
    (worktree / ".git").write_text(
        f"gitdir: {git_dir.as_posix()}\n",
        encoding="utf-8",
    )
    (git_dir / "HEAD").write_text(
        "ref: refs/heads/main\n",
        encoding="utf-8",
    )
    revision = "a" * 40
    (git_dir / "packed-refs").write_text(
        f"{revision} refs/heads/main\n",
        encoding="utf-8",
    )

    assert _git_revision(worktree) == revision

    (git_dir / "HEAD").write_text("x" * 4_097, encoding="utf-8")
    assert _git_revision(worktree) == ""


def test_runtime_event_logger_emits_developer_events_but_skips_frame_deltas(caplog) -> None:
    with caplog.at_level(logging.INFO, logger="lumina_lite.runtime_events"):
        log_runtime_event(RuntimeEvent(EventType.USER_MESSAGE_RECORDED, {"content": "你好"}))
        log_runtime_event(RuntimeEvent(EventType.AVATAR_MOTION_REQUESTED, {"motion": "idle"}))
        log_runtime_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_DELTA, {"content": "你"}))
        log_runtime_event(
            RuntimeEvent(
                EventType.AGENT_CLI_OUTPUT_DELTA,
                {"content": "high-volume raw stdout"},
            )
        )
        log_runtime_event(
            RuntimeEvent(
                EventType.AGENT_CLI_ERROR_DELTA,
                {"content": "high-volume raw stderr"},
            )
        )

    assert "RUNTIME EVENT user_message_recorded" in caplog.text
    assert "你好" in caplog.text
    assert "avatar_motion_requested" not in caplog.text
    assert "assistant_message_delta" not in caplog.text
    assert "agent_cli_output_delta" not in caplog.text
    assert "agent_cli_error_delta" not in caplog.text


def test_runtime_event_logger_skips_verbose_agent_protocol_at_info(caplog) -> None:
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

    assert "RUNTIME EVENT agent_cli_json" not in caplog.text
    assert "完整 Agent 结果" not in caplog.text
    assert "agent-secret" not in caplog.text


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


def test_file_logging_redacts_credentials_before_they_reach_disk(tmp_path: Path) -> None:
    namespace_logger = logging.getLogger("lumina_lite")
    path = configure_file_logging(tmp_path)
    file_handlers = [
        handler
        for handler in namespace_logger.handlers
        if getattr(handler, "_lumina_file_handler", False)
    ]
    try:
        logging.getLogger("lumina_lite.test").error(
            "provider detail: Authorization: Bearer secret-token "
            "fallback_authorization=Basic dXNlcjpwYXNz "
            "api_key=sk-abcdefghijklmnop"
        )
        for handler in file_handlers:
            handler.flush()
        content = path.read_text(encoding="utf-8")
        assert "secret-token" not in content
        assert "dXNlcjpwYXNz" not in content
        assert "sk-abcdefghijklmnop" not in content
        assert "Bearer [redacted]" in content
        assert "Basic [redacted]" in content
        assert "api_key=[redacted]" in content
        assert "[redacted]]" not in content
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


def test_config_audit_bounds_large_values_and_reports_the_durable_path(
    tmp_path: Path,
) -> None:
    before = {
        "companion": {"system_prompt": "a" * 20_000},
        "ai": {"profiles": [{"api_key": "old-secret"}]},
    }
    after = {
        "companion": {"system_prompt": "b" * 20_000},
        "ai": {"profiles": [{"api_key": "new-secret"}]},
    }

    result = diagnostics.append_config_audit(
        data_dir=tmp_path,
        config_path=tmp_path / "lumina-lite.toml",
        before=before,
        after=after,
        persisted=True,
    )

    audit_path = tmp_path / "audit" / "config_changes.jsonl"
    encoded = audit_path.read_bytes()
    persisted = json.loads(encoded.decode("utf-8"))
    prompt_change = next(
        change
        for change in persisted["changes"]
        if change["field"] == "companion.system_prompt"
    )
    assert prompt_change["before"]["truncated"] is True
    assert prompt_change["before"]["characters"] == 20_000
    assert len(prompt_change["before"]["preview"]) <= (
        config_audit.CONFIG_AUDIT_VALUE_MAX_CHARACTERS
    )
    assert b"old-secret" not in encoded
    assert b"new-secret" not in encoded
    assert len(encoded) <= config_audit.CONFIG_AUDIT_RECORD_MAX_BYTES
    assert result["audit_written"] is True
    assert result["audit_path"] == str(audit_path)


def test_config_audit_rotates_without_deleting_the_previous_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        config_audit,
        "CONFIG_AUDIT_FILE_MAX_BYTES",
        2_048,
    )
    audit_path = tmp_path / "audit" / "config_changes.jsonl"
    audit_path.parent.mkdir(parents=True)
    original = b'{"operation":"previous"}\n' + b" " * 1_800
    audit_path.write_bytes(original)

    diagnostics.append_config_audit(
        data_dir=tmp_path,
        config_path=tmp_path / "lumina-lite.toml",
        before={"app": {"language": "zh-CN"}},
        after={"app": {"language": "en-US"}},
        persisted=False,
    )

    archives = list((audit_path.parent / "archive").glob("*.jsonl"))
    assert len(archives) == 1
    assert archives[0].read_bytes() == original
    active_lines = audit_path.read_text(encoding="utf-8").splitlines()
    assert len(active_lines) == 1
    assert json.loads(active_lines[0])["changes"][0]["field"] == "app.language"
    assert audit_path.stat().st_size <= (
        config_audit.CONFIG_AUDIT_FILE_MAX_BYTES
    )


def test_config_audit_explicitly_marks_omitted_change_details() -> None:
    before = {f"field_{index:03d}": "before" for index in range(300)}
    after = {f"field_{index:03d}": "after" for index in range(300)}

    changes = config_change_audit(before, after)

    assert len(changes) == config_audit.CONFIG_AUDIT_MAX_CHANGES + 1
    assert changes[-1] == {
        "field": "<omitted>",
        "omitted_change_count": 300 - config_audit.CONFIG_AUDIT_MAX_CHANGES,
    }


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
    (memory_root / "role").mkdir(parents=True)
    (memory_root / "role" / "state.md").write_text(
        "<!-- role replay evidence -->\n",
        encoding="utf-8",
    )
    (data_dir / "tasks" / "records").mkdir(parents=True)
    (data_dir / "tasks" / "records" / "task_test.json").write_text(
        '{"task_id":"task_test","status":"completed"}\n',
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
        assert "memory/role/state.md" in names
        assert "tasks/records/task_test.json" in names
        assert "正常日志" in log_text
        assert "secret-token" not in log_text
        assert "sk-abcdefghijklmnop" not in log_text


def test_diagnostic_bundle_bounds_files_and_reports_every_truncation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lumina_lite.config.models import AppConfig, AppSection, MemorySection

    monkeypatch.setattr(diagnostic_bundle, "DIAGNOSTIC_FILE_MAX_BYTES", 128)
    monkeypatch.setattr(diagnostic_bundle, "DIAGNOSTIC_FILE_MAX_COUNT", 2)
    monkeypatch.setattr(diagnostic_bundle, "DIAGNOSTIC_TOTAL_MAX_BYTES", 16_384)
    monkeypatch.setattr(
        diagnostic_bundle,
        "DIAGNOSTIC_OMISSIONS_RESERVE_BYTES",
        8_192,
    )
    data_dir = tmp_path / "data"
    memory_root = data_dir / "memory"
    logs = data_dir / "logs"
    logs.mkdir(parents=True)
    (logs / "lumina-lite.log").write_text(
        "Authorization: Bearer must-not-escape-" + ("x" * 512),
        encoding="utf-8",
    )
    items = memory_root / "items"
    items.mkdir(parents=True)
    for index in range(4):
        (items / f"{index}.md").write_text(f"item {index}\n", encoding="utf-8")
    config = AppConfig(
        app=AppSection(data_dir=data_dir),
        memory=MemorySection(path=memory_root),
    )

    bundle = create_diagnostic_bundle(
        data_dir=data_dir,
        config=config,
        config_path=tmp_path / "lumina-lite.toml",
        memory_root=memory_root,
    )

    with ZipFile(bundle) as archive:
        omissions = json.loads(archive.read("omissions.json"))
        all_content = b"".join(archive.read(name) for name in archive.namelist())
        source_names = [
            name
            for name in archive.namelist()
            if name.startswith("memory/")
        ]
        assert len(source_names) == 2
        assert sum(item.file_size for item in archive.infolist()) <= 16_384
        assert b"must-not-escape" not in all_content
        reasons = {item["reason"] for item in omissions["omissions"]}
        assert "bundle_file_count_limit" in reasons
        assert "oversized_line" in reasons


def test_diagnostic_bundle_never_follows_linked_memory_files(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.models import AppConfig, AppSection, MemorySection

    data_dir = tmp_path / "data"
    memory_root = data_dir / "memory"
    history = memory_root / "history"
    history.mkdir(parents=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside = outside_dir / "outside-secret.jsonl"
    outside.write_text("Authorization: Bearer outside-secret", encoding="utf-8")
    linked = history / "linked.jsonl"
    linked_archive_name = "memory/history/linked.jsonl"
    try:
        linked.symlink_to(outside)
    except OSError as exc:
        linked_dir = history / "linked-directory"
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(linked_dir), str(outside_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            pytest.skip(f"links are unavailable: {exc}; {completed.stderr}")
        linked_archive_name = "memory/history/linked-directory/outside-secret.jsonl"
    config = AppConfig(
        app=AppSection(data_dir=data_dir),
        memory=MemorySection(path=memory_root),
    )

    bundle = create_diagnostic_bundle(
        data_dir=data_dir,
        config=config,
        config_path=tmp_path / "lumina-lite.toml",
        memory_root=memory_root,
    )

    with ZipFile(bundle) as archive:
        omissions = json.loads(archive.read("omissions.json"))
        assert linked_archive_name not in archive.namelist()
        assert not any(b"outside-secret" in archive.read(name) for name in archive.namelist())
        assert any(item["reason"] == "linked_path" for item in omissions["omissions"])


def test_diagnostic_bundle_excludes_user_cleared_history_archives(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.models import AppConfig, AppSection, MemorySection

    data_dir = tmp_path / "data"
    memory_root = data_dir / "memory"
    history = memory_root / "history"
    history.mkdir(parents=True)
    (history / "2026-07-28.000001.current.jsonl").write_text(
        '{"id":"turn_current","user_message":"current-visible"}\n',
        encoding="utf-8",
    )
    cleared = history / "archive" / "cleared-test"
    cleared.mkdir(parents=True)
    (cleared / "2026-07-27.000001.cleared.jsonl").write_text(
        '{"id":"turn_cleared","user_message":"must-stay-archived"}\n',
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
    )

    with ZipFile(bundle) as archive:
        names = archive.namelist()
        omissions = json.loads(archive.read("omissions.json"))
        content = b"".join(archive.read(name) for name in names)

    assert "memory/history/2026-07-28.000001.current.jsonl" in names
    assert not any("/archive/" in name for name in names)
    assert b"current-visible" in content
    assert b"must-stay-archived" not in content
    assert any(
        item["reason"] == "user_archived_content"
        for item in omissions["omissions"]
    )


def test_failed_diagnostic_export_never_leaves_a_publishable_partial_bundle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lumina_lite.config.models import AppConfig, AppSection, MemorySection

    data_dir = tmp_path / "data"
    memory_root = data_dir / "memory"
    config = AppConfig(
        app=AppSection(data_dir=data_dir),
        memory=MemorySection(path=memory_root),
    )
    original_writestr = ZipFile.writestr
    writes = 0

    def fail_during_export(self, *args, **kwargs):
        nonlocal writes
        writes += 1
        if writes == 2:
            raise OSError("injected diagnostic write failure")
        return original_writestr(self, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "writestr", fail_during_export)

    with pytest.raises(OSError, match="injected diagnostic write failure"):
        create_diagnostic_bundle(
            data_dir=data_dir,
            config=config,
            config_path=tmp_path / "lumina-lite.toml",
            memory_root=memory_root,
        )

    output_dir = data_dir / "diagnostics"
    assert list(output_dir.glob("lumina-diagnostic-*.zip")) == []
    assert list(output_dir.glob(".*.partial")) == []
    assert len(list((output_dir / "failed").glob("*.partial.zip"))) == 1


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
