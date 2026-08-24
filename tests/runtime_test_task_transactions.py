from __future__ import annotations

import json
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.runtime_test_support import *  # noqa: F403


def _request_and_wait_for_manager_shutdown(
    manager,
    *,
    timeout_ms: int = 5_000,
):
    manager.request_shutdown()
    return manager.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(timeout_ms)  # noqa: F405
    )


def _task_record(
    task_id: str,
    *,
    workspace_root: Path,
    status: str,
    created_at: datetime | None = None,
) -> dict[str, object]:
    timestamp = (created_at or datetime.now(timezone.utc)).isoformat()
    terminal = status in {"completed", "failed", "cancelled", "interrupted"}
    started = status in {
        "running",
        "waiting_permission",
        "cancelling",
        "finalizing",
    }
    return {
        "schema_version": 2,
        "task_id": task_id,
        "goal": task_id,
        "workspace_root": str(workspace_root),
        "status": status,
        "phase_code": status,
        "timestamps": {
            "created_at": timestamp,
            "started_at": timestamp if started else "",
            "updated_at": timestamp,
            "finished_at": timestamp if terminal else "",
        },
    }


def test_task_plan_contract_distinguishes_queue_execution_and_revision() -> None:
    from lumina_lite.companion.agent_task_contract import (
        build_task_plan,
        plan_for_phase,
    )

    plan = build_task_plan(
        {"expected_outputs": ["observable.txt"]},
        cli_id="lumina_cli",
        permission_mode="accept_edits",
    )
    queued = plan_for_phase(plan, "queued")
    assert queued["status"] == "pending"
    assert [step["status"] for step in queued["steps"]] == [
        "completed",
        "pending",
        "pending",
    ]

    running = plan_for_phase(
        queued,
        "running",
        revision=2,
        revision_instruction="把结果改到 reports 目录",
    )
    assert running["revision"] == 2
    assert running["review"]["status"] == "revised"
    assert running["review"]["source"] == "user_revision"
    assert running["review"]["instruction"] == "把结果改到 reports 目录"
    assert running["review"]["updated_at"]
    assert [step["status"] for step in running["steps"]] == [
        "completed",
        "running",
        "pending",
    ]

    verified = plan_for_phase(running, "verified", execution_ok=True)
    assert verified["status"] == "completed"
    assert [step["status"] for step in verified["steps"]] == [
        "completed",
        "completed",
        "completed",
    ]


def test_real_agent_result_persists_plan_sources_verification_and_artifacts(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_models import AgentExecutionRequest
    from lumina_lite.companion.agent_runtime import AgentRuntimeService
    from lumina_lite.companion.agent_task_contract import (
        build_task_plan,
        task_sources,
    )
    from lumina_lite.companion.agent_task_manager import (
        AgentTaskManager,
        AgentTaskWork,
    )
    from lumina_lite.companion.agent_task_store import AgentTaskStore
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import agent_task_detail_text

    workspace = tmp_path / "workspace"
    task_id = "task_observable_contract"
    brief = {
        "goal": "创建可观察结果",
        "instructions": "在授权工作区创建 observable.txt。",
        "relevant_context": [
            {"source": "current_message", "content": "创建 observable.txt"}
        ],
        "constraints": [],
        "expected_outputs": ["observable.txt"],
        "missing_inputs": [],
    }
    events = EventBus()  # noqa: F405
    runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=events,
        workspace_root=workspace,
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    override_test_cli_process(  # noqa: F405
        runtime,
        [
            sys.executable,
            "-c",
            (
                "from pathlib import Path; import json, sys; "
                "sys.stdin.read(); "
                "Path('observable.txt').write_text('visible', encoding='utf-8'); "
                "outcome={'status':'completed','summary':'observable result',"
                "'checks':[{'kind':'path_exists','status':'verified',"
                "'summary':'observable.txt exists','path':'observable.txt'}]}; "
                "print(json.dumps({'type':'result','subtype':'success',"
                "'result':json.dumps(outcome)}))"
            ),
        ],
    )
    store_root = tmp_path / "tasks"
    manager = AgentTaskManager(
        events=events,
        cancel_active_execution=runtime.cancel,
        store=AgentTaskStore(store_root),
    )
    plan = build_task_plan(
        brief,
        cli_id=runtime.engine,
        permission_mode=runtime.permission_mode,
    )
    manager.submit(
        AgentTaskWork(
            task_id=task_id,
            goal=str(brief["goal"]),
            runner=lambda: runtime.run(
                AgentExecutionRequest(
                    task_id=task_id,
                    goal=str(brief["goal"]),
                    task_brief=brief,
                )
            ),
            on_finished=lambda _result: None,
            task_brief=brief,
            workspace_root=str(workspace),
            cli_id=runtime.engine,
            permission_mode=runtime.permission_mode,
            plan=plan,
            sources=tuple(task_sources(brief)),
        )
    )

    assert manager.wait_for_idle(timeout=10)
    detail = AgentTaskStore(store_root).get(task_id)
    assert detail is not None
    assert detail["status"] == "completed"
    assert [step["status"] for step in detail["plan"]["steps"]] == [
        "completed",
        "completed",
        "completed",
    ]
    assert detail["sources"][0]["reference"] == "current_message"
    assert detail["verification"][0]["status"] == "verified"
    assert detail["artifacts"][0]["relative_path"] == "observable.txt"
    rendered = agent_task_detail_text(detail, translator("zh-CN"))
    assert "执行计划 · 第 1 版" in rendered
    assert "验证回执" in rendered
    assert "observable.txt" in rendered
    assert workspace.joinpath("observable.txt").read_text(encoding="utf-8") == "visible"
    report = _request_and_wait_for_manager_shutdown(manager)
    assert report.ok


def test_task_record_truth_survives_audit_append_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    root = tmp_path / "tasks"
    store = AgentTaskStore(root)

    def fail_audit(_event: dict[str, object]) -> None:
        raise OSError("audit volume unavailable")

    monkeypatch.setattr(store, "_append_event", fail_audit)
    saved = store.save(
        _task_record(
            "task_audit_failure",
            workspace_root=tmp_path,
            status="completed",
        )
    )

    assert saved["status"] == "completed"
    assert AgentTaskStore(root).get("task_audit_failure") == saved
    warnings = store.storage_diagnostics()["audit_warnings"]
    assert isinstance(warnings, list)
    assert warnings and str(warnings[-1]).startswith("task_audit_append_failed:")


def test_task_history_paginates_only_persisted_terminal_records(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_task_manager import AgentTaskManager
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    store = AgentTaskStore(tmp_path / "tasks")
    started_at = datetime(2026, 7, 1, tzinfo=timezone.utc)
    records = (
        ("task_completed", "completed", 0),
        ("task_running", "running", 1),
        ("task_failed", "failed", 2),
        ("task_queued", "queued", 3),
        ("task_interrupted", "interrupted", 4),
    )
    for task_id, status, offset in records:
        store.save(
            _task_record(
                task_id,
                workspace_root=tmp_path,
                status=status,
                created_at=started_at + timedelta(seconds=offset),
            )
        )
    manager = AgentTaskManager(
        events=EventBus(),
        cancel_active_execution=lambda: True,
        store=store,
    )

    try:
        first_page = manager.task_history(
            workspace_root=str(tmp_path),
            page=1,
            page_size=2,
        )
        second_page = manager.task_history(
            workspace_root=str(tmp_path),
            page=2,
            page_size=2,
        )

        assert [item["task_id"] for item in first_page["items"]] == [
            "task_interrupted",
            "task_failed",
        ]
        assert [item["task_id"] for item in second_page["items"]] == [
            "task_completed",
        ]
        assert all(
            item["status"] in {"completed", "failed", "cancelled", "interrupted"}
            for item in first_page["items"] + second_page["items"]
        )
        assert first_page["total"] == 3
        assert first_page["has_previous"] is False
        assert first_page["has_next"] is True
        assert second_page["has_previous"] is True
        assert second_page["has_next"] is False
    finally:
        _request_and_wait_for_manager_shutdown(manager)


def test_task_heartbeat_updates_truth_without_growing_lifecycle_audit(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    store = AgentTaskStore(tmp_path / "tasks")
    record = _task_record(
        "task_heartbeat",
        workspace_root=tmp_path,
        status="running",
    )
    record["detail"] = "executing"
    store.save(record)
    for index in range(20):
        record["detail"] = f"heartbeat {index}"
        raw_timestamps = record["timestamps"]
        assert isinstance(raw_timestamps, dict)
        record["timestamps"] = {
            **raw_timestamps,
            "updated_at": (
                datetime.now(timezone.utc) + timedelta(seconds=index)
            ).isoformat(),
        }
        store.save(record)

    lines = store.audit_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    persisted = store.get("task_heartbeat")
    assert persisted is not None
    assert persisted["detail"] == "heartbeat 19"


def test_corrupt_task_record_is_preserved_reported_and_never_overwritten(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_task_store import (
        AgentTaskRecordError,
        AgentTaskStore,
    )

    records = tmp_path / "tasks" / "records"
    records.mkdir(parents=True)
    path = records / "task_corrupt.json"
    corrupt_record = _task_record(
        "task_corrupt",
        workspace_root=tmp_path,
        status="completed",
    )
    corrupt_record["cancel_requested"] = "yes"
    original = (
        json.dumps(corrupt_record, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    path.write_bytes(original)

    store = AgentTaskStore(tmp_path / "tasks")

    assert store.get("task_corrupt") is None
    diagnostics = store.storage_diagnostics()
    assert diagnostics["corrupt_records"] == [
        {
            "file": "task_corrupt.json",
            "reason": "cancel_requested_must_be_boolean",
        }
    ]
    with pytest.raises(
        AgentTaskRecordError,
        match="corrupt_task_record_must_be_repaired",
    ):
        store.save(
            _task_record(
                "task_corrupt",
                workspace_root=tmp_path,
                status="failed",
            )
        )
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "ambiguous_fragment",
    [
        '"status": "completed", "status": "failed"',
        '"status": "completed", "execution_ok": NaN',
    ],
)
def test_task_store_preserves_and_isolates_ambiguous_json_records(
    tmp_path: Path,
    ambiguous_fragment: str,
) -> None:
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    records = tmp_path / "tasks" / "records"
    records.mkdir(parents=True)
    path = records / "task_ambiguous.json"
    record = _task_record(
        "task_ambiguous",
        workspace_root=tmp_path,
        status="completed",
    )
    document = json.dumps(record, ensure_ascii=False).replace(
        '"status": "completed"',
        ambiguous_fragment,
        1,
    )
    original = (document + "\n").encode("utf-8")
    path.write_bytes(original)

    store = AgentTaskStore(tmp_path / "tasks")

    assert store.get("task_ambiguous") is None
    assert store.storage_diagnostics()["corrupt_records"] == [
        {
            "file": "task_ambiguous.json",
            "reason": "record_is_not_valid_utf8_json",
        }
    ]
    assert path.read_bytes() == original


def test_mismatched_task_filename_blocks_both_claimed_identities(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_task_store import (
        AgentTaskRecordError,
        AgentTaskStore,
    )

    records = tmp_path / "tasks" / "records"
    records.mkdir(parents=True)
    path = records / "task_filename_identity.json"
    record = _task_record(
        "task_embedded_identity",
        workspace_root=tmp_path,
        status="completed",
    )
    original = json.dumps(record, ensure_ascii=False).encode("utf-8")
    path.write_bytes(original)
    store = AgentTaskStore(tmp_path / "tasks")

    for task_id in ("task_filename_identity", "task_embedded_identity"):
        candidate = _task_record(
            task_id,
            workspace_root=tmp_path,
            status="failed",
        )
        with pytest.raises(
            AgentTaskRecordError,
            match="corrupt_task_record_must_be_repaired",
        ):
            store.save(candidate)
    assert path.read_bytes() == original


def test_latest_resume_record_is_not_limited_to_first_two_hundred_tasks(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    workspace = tmp_path / "workspace"
    store = AgentTaskStore(tmp_path / "tasks")
    now = datetime.now(timezone.utc)
    interrupted_id = "task_old_interrupted"
    store.save(
        _task_record(
            interrupted_id,
            workspace_root=workspace,
            status="interrupted",
            created_at=now - timedelta(days=2),
        )
    )
    for index in range(205):
        store.save(
            _task_record(
                f"task_completed_{index:03d}",
                workspace_root=workspace,
                status="completed",
                created_at=now - timedelta(minutes=index),
            )
        )

    resumed = store.latest_resume_record(workspace_root=workspace)

    assert resumed is not None
    assert resumed["task_id"] == interrupted_id


@pytest.mark.parametrize(
    ("execution_ok", "expected_status"),
    ((True, "completed"), (False, "failed"), (None, "failed")),
)
def test_restart_recovers_post_execution_finalization_through_the_publication_commit(
    tmp_path: Path,
    execution_ok: bool | None,
    expected_status: str,
) -> None:
    from lumina_lite.companion.agent_task_manager import AgentTaskManager
    from lumina_lite.companion.agent_task_store import AgentTaskStore
    from lumina_lite.contracts.events import EventBus

    workspace = tmp_path / "workspace"
    root = tmp_path / "tasks"
    record = _task_record(
        f"task_finalizing_{expected_status}_{execution_ok}",
        workspace_root=workspace,
        status="finalizing",
    )
    record["execution_ok"] = execution_ok
    AgentTaskStore(root).save(record)

    recovered_store = AgentTaskStore(root)
    recovered = recovered_store.get(str(record["task_id"]))

    assert recovered is not None
    assert recovered["status"] == "finalizing"
    assert recovered_store.latest_resume_record(
        workspace_root=workspace
    ) is None
    committed: list[str] = []
    manager = AgentTaskManager(
        events=EventBus(),
        cancel_active_execution=lambda: True,
        store=recovered_store,
    )
    assert manager.commit_finalization(
        str(record["task_id"]),
        lambda: committed.append("published"),
    )
    terminal = recovered_store.get(str(record["task_id"]))
    assert terminal is not None
    assert terminal["status"] == expected_status
    assert terminal["presentation_committed"] is True
    assert committed == ["published"]
    manager.request_shutdown()
    assert manager.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(2_000)
    ).ok


def test_prepared_local_result_remains_recoverable_when_publication_crashes(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.action_executor import ActionResult
    from lumina_lite.companion.agent_results import AgentTaskResult
    from lumina_lite.companion.agent_task_manager import (
        AgentTaskManager,
        AgentTaskWork,
    )
    from lumina_lite.companion.agent_task_store import AgentTaskStore
    from lumina_lite.contracts.events import EventBus

    root = tmp_path / "tasks"
    prepared: list[str] = []
    manager = AgentTaskManager(
        events=EventBus(),
        cancel_active_execution=lambda: True,
        store=AgentTaskStore(root),
    )
    manager.submit(
        AgentTaskWork(
            task_id="task_prepared_publication_crash",
            goal="完成后发布结果",
            runner=lambda: AgentTaskResult(
                goal="完成后发布结果",
                results=[ActionResult(tool="test", ok=True, output="done")],
            ),
            prepare_result=lambda _result: prepared.append("staged") or object(),
            on_finished=lambda _result: (_ for _ in ()).throw(
                RuntimeError("injected_publication_crash")
            ),
            workspace_root=str(tmp_path),
        )
    )

    assert manager.wait_for_idle(timeout=2)
    recoverable = AgentTaskStore(root).get("task_prepared_publication_crash")
    assert prepared == ["staged"]
    assert recoverable is not None
    assert recoverable["status"] == "finalizing"
    assert recoverable["presentation_committed"] is False
    _request_and_wait_for_manager_shutdown(manager)

    recovered_store = AgentTaskStore(root)
    recovered_manager = AgentTaskManager(
        events=EventBus(),
        cancel_active_execution=lambda: True,
        store=recovered_store,
    )
    published: list[str] = []
    assert recovered_manager.commit_finalization(
        "task_prepared_publication_crash",
        lambda: published.append("published"),
    )
    terminal = recovered_store.get("task_prepared_publication_crash")
    assert published == ["published"]
    assert terminal is not None
    assert terminal["status"] == "completed"
    assert terminal["presentation_committed"] is True
    _request_and_wait_for_manager_shutdown(recovered_manager)


def test_task_runner_never_starts_when_running_state_cannot_be_saved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lumina_lite.companion.agent_results import AgentTaskResult
    from lumina_lite.companion.agent_task_manager import (
        AgentTaskManager,
        AgentTaskWork,
    )
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    events = EventBus()  # noqa: F405
    runtime_errors: list[dict[str, object]] = []
    events.subscribe(
        lambda event: runtime_errors.append(dict(event.payload))
        if event.type is EventType.RUNTIME_ERROR  # noqa: F405
        else None
    )
    store = AgentTaskStore(tmp_path / "tasks")
    original_save = store.save

    def fail_running(record: dict[str, object]) -> dict[str, object]:
        if record.get("status") == "running":
            raise OSError("task volume unavailable")
        return original_save(record)

    monkeypatch.setattr(store, "save", fail_running)
    ran = threading.Event()
    manager = AgentTaskManager(
        events=events,
        cancel_active_execution=lambda: True,
        store=store,
    )
    manager.submit(
        AgentTaskWork(
            task_id="task_no_untracked_effect",
            goal="must not run",
            runner=lambda: (
                ran.set()
                or AgentTaskResult(goal="must not run", results=[])
            ),
            on_finished=lambda _result: None,
            workspace_root=str(tmp_path),
        )
    )

    assert manager.wait_for_idle(timeout=2)
    snapshot = manager.snapshot(
        "task_no_untracked_effect",
        workspace_root=str(tmp_path),
    )
    assert not ran.is_set()
    assert snapshot is not None
    assert snapshot["status"] == "failed"
    assert "实际操作没有启动" in str(snapshot["error"])
    assert runtime_errors[-1]["kind"] == "agent_task_persistence"
    _request_and_wait_for_manager_shutdown(manager)


def test_queued_status_is_observable_before_fast_task_can_start(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.action_executor import ActionResult
    from lumina_lite.companion.agent_results import AgentTaskResult
    from lumina_lite.companion.agent_task_manager import (
        AgentTaskManager,
        AgentTaskWork,
    )
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    events = EventBus()  # noqa: F405
    statuses: list[str] = []
    events.subscribe(
        lambda event: statuses.append(str(event.payload.get("status") or ""))
        if event.type is EventType.AGENT_TASK_STATUS_CHANGED  # noqa: F405
        else None
    )
    manager = AgentTaskManager(
        events=events,
        cancel_active_execution=lambda: True,
        store=AgentTaskStore(tmp_path / "tasks"),
    )

    def finish(_result: AgentTaskResult) -> None:
        assert manager.commit_finalization(
            "task_fast_status_order",
            lambda: None,
        )

    manager.submit(
        AgentTaskWork(
            task_id="task_fast_status_order",
            goal="finish immediately",
            runner=lambda: AgentTaskResult(
                goal="finish immediately",
                results=[ActionResult(tool="test", ok=True)],
            ),
            on_finished=finish,
            workspace_root=str(tmp_path),
        )
    )

    assert manager.wait_for_idle(timeout=2)
    assert statuses[0] == "queued"
    assert statuses.index("queued") < statuses.index("running")
    assert statuses[-1] == "completed"
    _request_and_wait_for_manager_shutdown(manager)


def test_cancel_persistence_failure_stops_active_process_exactly_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lumina_lite.companion.action_executor import ActionResult
    from lumina_lite.companion.agent_results import AgentTaskResult
    from lumina_lite.companion.agent_task_manager import (
        AgentTaskManager,
        AgentTaskWork,
    )
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    store = AgentTaskStore(tmp_path / "tasks")
    original_save = store.save

    def fail_cancelling(record: dict[str, object]) -> dict[str, object]:
        if record.get("status") == "cancelling":
            raise OSError("task volume unavailable")
        return original_save(record)

    monkeypatch.setattr(store, "save", fail_cancelling)
    started = threading.Event()
    release = threading.Event()
    cancel_calls: list[str] = []

    def cancel_process() -> bool:
        cancel_calls.append("cancel")
        release.set()
        return True

    def run() -> AgentTaskResult:
        started.set()
        assert release.wait(timeout=2)
        return AgentTaskResult(
            goal="cancel once",
            results=[
                ActionResult(
                    tool="test",
                    ok=False,
                    error="cancelled",
                    error_type="interrupted",
                )
            ],
        )

    manager = AgentTaskManager(
        events=EventBus(),  # noqa: F405
        cancel_active_execution=cancel_process,
        store=store,
    )
    manager.submit(
        AgentTaskWork(
            task_id="task_cancel_once",
            goal="cancel once",
            runner=run,
            on_finished=lambda _result: None,
            workspace_root=str(tmp_path),
        )
    )
    assert started.wait(timeout=2)

    assert manager.cancel(
        "task_cancel_once",
        workspace_root=str(tmp_path),
    )
    assert manager.wait_for_idle(timeout=2)
    assert cancel_calls == ["cancel"]
    _request_and_wait_for_manager_shutdown(manager)


def test_worker_start_failure_closes_reservation_without_queuing_effect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lumina_lite.companion.agent_results import AgentTaskResult
    from lumina_lite.companion.agent_task_manager import (
        AgentTaskManager,
        AgentTaskWork,
    )
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    manager = AgentTaskManager(
        events=EventBus(),  # noqa: F405
        cancel_active_execution=lambda: True,
        store=AgentTaskStore(tmp_path / "tasks"),
    )
    monkeypatch.setattr(
        manager,
        "_ensure_worker_locked",
        lambda: (_ for _ in ()).throw(RuntimeError("thread start failed")),
    )
    ran = threading.Event()

    with pytest.raises(RuntimeError, match="thread start failed"):
        manager.submit(
            AgentTaskWork(
                task_id="task_worker_start_failure",
                goal="must not run",
                runner=lambda: (
                    ran.set()
                    or AgentTaskResult(goal="must not run", results=[])
                ),
                on_finished=lambda _result: None,
                workspace_root=str(tmp_path),
            )
        )

    snapshot = manager.snapshot(
        "task_worker_start_failure",
        workspace_root=str(tmp_path),
    )
    assert not ran.is_set()
    assert snapshot is not None
    assert snapshot["status"] == "cancelled"
    assert manager.active_snapshots(workspace_root=str(tmp_path)) == []
    _request_and_wait_for_manager_shutdown(manager)


def test_shutdown_cancels_reserved_task_before_it_can_be_activated(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_results import AgentTaskResult
    from lumina_lite.companion.agent_task_manager import (
        AgentTaskManager,
        AgentTaskWork,
    )
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    workspace = tmp_path / "workspace"
    ran = threading.Event()
    manager = AgentTaskManager(
        events=EventBus(),  # noqa: F405
        cancel_active_execution=lambda: True,
        store=AgentTaskStore(tmp_path / "tasks"),
    )
    manager.reserve(
        AgentTaskWork(
            task_id="task_shutdown_reserved",
            goal="must not activate",
            runner=lambda: (
                ran.set()
                or AgentTaskResult(goal="must not activate", results=[])
            ),
            on_finished=lambda _result: None,
            workspace_root=str(workspace),
        )
    )

    report = _request_and_wait_for_manager_shutdown(manager, timeout_ms=1_000)
    with pytest.raises(RuntimeError, match="shut down"):
        manager.activate("task_shutdown_reserved")
    snapshot = manager.snapshot(
        "task_shutdown_reserved",
        workspace_root=str(workspace),
    )

    assert report.ok
    assert not ran.is_set()
    assert snapshot is not None
    assert snapshot["status"] == "cancelled"


def test_persisted_task_id_can_never_be_reused_for_a_new_execution(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_results import AgentTaskResult
    from lumina_lite.companion.agent_task_manager import (
        AgentTaskManager,
        AgentTaskWork,
    )
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    store = AgentTaskStore(tmp_path / "tasks")
    store.save(
        _task_record(
            "task_existing_truth",
            workspace_root=tmp_path,
            status="completed",
        )
    )
    manager = AgentTaskManager(
        events=EventBus(),  # noqa: F405
        cancel_active_execution=lambda: True,
        store=store,
    )
    ran = threading.Event()

    with pytest.raises(ValueError, match="Duplicate Agent task id"):
        manager.submit(
            AgentTaskWork(
                task_id="task_existing_truth",
                goal="must not replace history",
                runner=lambda: (
                    ran.set()
                    or AgentTaskResult(
                        goal="must not replace history",
                        results=[],
                    )
                ),
                on_finished=lambda _result: None,
                workspace_root=str(tmp_path),
            )
        )

    assert not ran.is_set()
    persisted = store.get("task_existing_truth")
    assert persisted is not None
    assert persisted["status"] == "completed"
    _request_and_wait_for_manager_shutdown(manager)


def test_result_commit_does_not_hold_manager_lock_during_persistence(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.action_executor import ActionResult
    from lumina_lite.companion.agent_results import AgentTaskResult
    from lumina_lite.companion.agent_task_manager import (
        AgentTaskManager,
        AgentTaskWork,
    )
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    workspace = tmp_path / "workspace"
    manager = AgentTaskManager(
        events=EventBus(),  # noqa: F405
        cancel_active_execution=lambda: True,
        store=AgentTaskStore(tmp_path / "tasks"),
    )
    lock_probe_completed = threading.Event()

    def commit() -> None:
        probe = threading.Thread(
            target=lambda: (
                manager.snapshot(
                    "task_lock_free_commit",
                    workspace_root=str(workspace),
                ),
                lock_probe_completed.set(),
            ),
        )
        probe.start()
        assert lock_probe_completed.wait(timeout=1)
        probe.join(timeout=1)

    def finish(_result: AgentTaskResult) -> None:
        assert manager.commit_finalization("task_lock_free_commit", commit)

    manager.submit(
        AgentTaskWork(
            task_id="task_lock_free_commit",
            goal="commit without manager lock",
            runner=lambda: AgentTaskResult(
                goal="commit without manager lock",
                results=[ActionResult(tool="test", ok=True)],
            ),
            on_finished=finish,
            workspace_root=str(workspace),
        )
    )

    assert manager.wait_for_idle(timeout=2)
    snapshot = manager.snapshot(
        "task_lock_free_commit",
        workspace_root=str(workspace),
    )
    assert lock_probe_completed.is_set()
    assert snapshot is not None
    assert snapshot["status"] == "completed"
    assert snapshot["presentation_error"] == ""
    _request_and_wait_for_manager_shutdown(manager)


def test_shutdown_waits_for_claimed_result_commit_without_cancelling_it(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.action_executor import ActionResult
    from lumina_lite.companion.agent_results import AgentTaskResult
    from lumina_lite.companion.agent_task_manager import (
        AgentTaskManager,
        AgentTaskWork,
    )
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    workspace = tmp_path / "workspace"
    commit_started = threading.Event()
    release_commit = threading.Event()
    published: list[str] = []
    cancel_calls: list[str] = []
    manager = AgentTaskManager(
        events=EventBus(),  # noqa: F405
        cancel_active_execution=lambda: (
            cancel_calls.append("cancel") or True
        ),
        store=AgentTaskStore(tmp_path / "tasks"),
    )

    def finish(_result: AgentTaskResult) -> None:
        def commit() -> None:
            commit_started.set()
            assert release_commit.wait(timeout=3)
            published.append("result")

        assert manager.commit_finalization(
            "task_shutdown_during_commit",
            commit,
        )

    manager.submit(
        AgentTaskWork(
            task_id="task_shutdown_during_commit",
            goal="finish result",
            runner=lambda: AgentTaskResult(
                goal="finish result",
                results=[ActionResult(tool="test", ok=True)],
            ),
            on_finished=finish,
            workspace_root=str(workspace),
        )
    )
    assert commit_started.wait(timeout=2)

    first_report = _request_and_wait_for_manager_shutdown(manager, timeout_ms=10)
    assert not first_report.ok
    assert cancel_calls == []
    release_commit.set()
    assert manager.wait_for_idle(timeout=2)
    second_report = _request_and_wait_for_manager_shutdown(manager, timeout_ms=1_000)
    snapshot = manager.snapshot(
        "task_shutdown_during_commit",
        workspace_root=str(workspace),
    )

    assert second_report.ok
    assert published == ["result"]
    assert cancel_calls == []
    assert snapshot is not None
    assert snapshot["status"] == "completed"


def test_failed_acknowledgement_persistence_never_queues_agent_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = AppConfig(  # noqa: F405
        app=AppSection(data_dir=tmp_path),  # noqa: F405
        companion=CompanionSection(user_name="Tester"),  # noqa: F405
        memory=MemorySection(path=tmp_path / "memory"),  # noqa: F405
        providers=ProvidersSection(stt="none", tts="none"),  # noqa: F405
        agent=AgentSection(  # noqa: F405
            mode="agent",
            cli_id="codex_cli",
            workspace_root=tmp_path / "workspace",
        ),
    )
    events = EventBus()  # noqa: F405
    acknowledgements: list[str] = []
    events.subscribe(
        lambda event: acknowledgements.append(str(event.payload.get("content") or ""))
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED  # noqa: F405
        and event.payload.get("phase") == "task_ack"
        else None
    )
    providers = ProviderRegistry(config)  # noqa: F405
    providers.llm = TurnEnvelopeLLMProvider(  # noqa: F405
        {
            "route": "task",
            "task": {
                "goal": "write a file",
                "instructions": "Write result.txt.",
                "relevant_context": [],
                "constraints": [],
                "expected_outputs": ["result.txt"],
                "missing_inputs": [],
            },
        },
        chat_reply="我接下了。",
    )
    memory = MemoryService(  # noqa: F405
        store=MarkdownMemoryStore(config.memory.path),  # noqa: F405
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(  # noqa: F405
        config_service=ConfigService.in_memory(config),  # noqa: F405
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(  # noqa: F405
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),  # noqa: F405
    )
    ran = threading.Event()
    runtime._services.agent_runtime.run = lambda *_args, **_kwargs: (  # type: ignore[method-assign]
        ran.set()
        or pytest.fail("Agent execution must not start")
    )
    monkeypatch.setattr(
        runtime._services.turns,
        "complete",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            OSError("history volume unavailable")
        ),
    )

    try:
        runtime.submit_user_text("请写文件")
        assert runtime.wait_for_agent_tasks(timeout=1)
        assert not ran.is_set()
        assert acknowledgements == []
        history = runtime.agent_task_history()
        assert len(history["items"]) == 1
        assert history["items"][0]["status"] == "cancelled"
        assert any(
            turn.get("status") == "failed"
            for turn in memory.list_recent_turns(5)
        )
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_failed_queue_persistence_after_acknowledgement_never_executes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = AppConfig(  # noqa: F405
        app=AppSection(data_dir=tmp_path),  # noqa: F405
        companion=CompanionSection(user_name="Tester"),  # noqa: F405
        memory=MemorySection(path=tmp_path / "memory"),  # noqa: F405
        providers=ProvidersSection(stt="none", tts="none"),  # noqa: F405
        agent=AgentSection(  # noqa: F405
            mode="agent",
            cli_id="codex_cli",
            workspace_root=tmp_path / "workspace",
        ),
    )
    events = EventBus()  # noqa: F405
    acknowledgements: list[str] = []
    failures: list[dict[str, object]] = []

    def capture(event) -> None:
        if (
            event.type is EventType.ASSISTANT_MESSAGE_FINISHED  # noqa: F405
            and event.payload.get("phase") == "task_ack"
        ):
            acknowledgements.append(str(event.payload.get("content") or ""))
        if event.type is EventType.TURN_FAILED:  # noqa: F405
            failures.append(dict(event.payload))

    events.subscribe(capture)
    providers = ProviderRegistry(config)  # noqa: F405
    providers.llm = TurnEnvelopeLLMProvider(  # noqa: F405
        {
            "route": "task",
            "task": {
                "goal": "write a file",
                "instructions": "Write result.txt.",
                "relevant_context": [],
                "constraints": [],
                "expected_outputs": ["result.txt"],
                "missing_inputs": [],
            },
        },
        chat_reply="我接下了。",
    )
    runtime = CompanionRuntime(  # noqa: F405
        config_service=ConfigService.in_memory(config),  # noqa: F405
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(  # noqa: F405
            config=config,
            events=events,
            memory=MemoryService(  # noqa: F405
                store=MarkdownMemoryStore(config.memory.path),  # noqa: F405
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),  # noqa: F405
    )
    ran = threading.Event()
    runtime._services.agent_runtime.run = lambda *_args, **_kwargs: (  # type: ignore[method-assign]
        ran.set()
        or pytest.fail("Agent execution must not start")
    )
    store = runtime._background_agent._tasks._store
    original_save = store.save

    def fail_queue(record: dict[str, object]) -> dict[str, object]:
        if record.get("status") == "queued":
            raise OSError("task volume unavailable")
        return original_save(record)

    monkeypatch.setattr(store, "save", fail_queue)

    try:
        runtime.submit_user_text("请写文件")
        assert runtime.wait_for_agent_tasks(timeout=1)
        assert len(acknowledgements) == 1
        assert acknowledgements[0]
        assert not ran.is_set()
        history = runtime.agent_task_history()
        assert len(history["items"]) == 1
        assert history["items"][0]["status"] == "cancelled"
        assert failures
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_strict_task_record_rejects_coercive_status_and_list_types(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_task_store import (
        AgentTaskRecordError,
        AgentTaskStore,
    )

    store = AgentTaskStore(tmp_path / "tasks")
    record = _task_record(
        "task_invalid_types",
        workspace_root=tmp_path,
        status="completed",
    )
    record["status"] = 1
    record["permission_options"] = ["yes", 0]

    with pytest.raises(AgentTaskRecordError, match="status_must_be_string"):
        store.save(record)
    assert not (store.records_dir / "task_invalid_types.json").exists()


def test_strict_task_record_rejects_unknown_root_and_nested_fields(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_task_store import (
        AgentTaskRecordError,
        AgentTaskStore,
    )

    store = AgentTaskStore(tmp_path / "tasks")
    record = _task_record(
        "task_unknown_schema",
        workspace_root=tmp_path,
        status="completed",
    )
    record["file_changes"] = []
    with pytest.raises(AgentTaskRecordError, match="unknown_fields:file_changes"):
        store.save(record)

    record.pop("file_changes")
    record["timestamps"] = {
        **record["timestamps"],  # type: ignore[dict-item]
        "legacy_time": "2026-07-01T00:00:00+00:00",
    }
    with pytest.raises(
        AgentTaskRecordError,
        match="timestamps_has_unknown_fields",
    ):
        store.save(record)
    assert not (store.records_dir / "task_unknown_schema.json").exists()
    record["timestamps"].pop("legacy_time")  # type: ignore[union-attr]

    record["status"] = "interrupted"
    record["permission_options"] = []
    record["task_brief"] = {
        "goal": {"unexpected": "object"},
        "instructions": "Do the task.",
    }
    with pytest.raises(
        AgentTaskRecordError,
        match="goal_must_be_string",
    ):
        store.save(record)
    assert not (store.records_dir / "task_invalid_types.json").exists()


@pytest.mark.parametrize(
    ("timestamps", "message"),
    [
        (
            {
                "created_at": "2026-07-01T00:00:00",
                "updated_at": "2026-07-01T00:00:00+00:00",
                "finished_at": "2026-07-01T00:00:00+00:00",
            },
            "timestamp_requires_timezone:created_at",
        ),
        (
            {
                "created_at": "2026-07-01T00:00:01+00:00",
                "updated_at": "2026-07-01T00:00:00+00:00",
                "finished_at": "2026-07-01T00:00:00+00:00",
            },
            "updated_at_precedes_created_at",
        ),
        (
            {
                "created_at": "2026-07-01T00:00:00+00:00",
                "updated_at": "2026-07-01T00:00:00+00:00",
            },
            "finished_at_required_for_status:completed",
        ),
    ],
)
def test_task_record_rejects_ambiguous_or_inconsistent_timestamps(
    tmp_path: Path,
    timestamps: dict[str, str],
    message: str,
) -> None:
    from lumina_lite.companion.agent_task_store import (
        AgentTaskRecordError,
        AgentTaskStore,
    )

    store = AgentTaskStore(tmp_path / "tasks")
    record = _task_record(
        "task_invalid_timestamp",
        workspace_root=tmp_path,
        status="completed",
    )
    record["timestamps"] = timestamps

    with pytest.raises(AgentTaskRecordError, match=message):
        store.save(record)
    assert not (store.records_dir / "task_invalid_timestamp.json").exists()


def test_task_record_normalizes_aware_offsets_before_sorting_and_persistence(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    store = AgentTaskStore(tmp_path / "tasks")
    record = _task_record(
        "task_offset_timestamp",
        workspace_root=tmp_path,
        status="completed",
    )
    record["timestamps"] = {
        "created_at": "2026-07-01T08:00:00+08:00",
        "updated_at": "2026-07-01T08:00:01+08:00",
        "finished_at": "2026-07-01T08:00:01+08:00",
    }

    saved = store.save(record)

    assert saved["timestamps"] == {
        "created_at": "2026-07-01T00:00:00+00:00",
        "started_at": "",
        "updated_at": "2026-07-01T00:00:01+00:00",
        "finished_at": "2026-07-01T00:00:01+00:00",
    }
    assert AgentTaskStore(store.root).get("task_offset_timestamp") == saved


def test_terminal_task_releases_live_callbacks_and_reads_back_from_store(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_task_manager import (
        AgentTaskManager,
        AgentTaskWork,
    )
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    store = AgentTaskStore(tmp_path / "tasks")
    manager = AgentTaskManager(
        events=EventBus(),  # noqa: F405
        cancel_active_execution=lambda: False,
        store=store,
    )
    callback_results: list[AgentTaskResult] = []  # noqa: F405
    task_id = "task_release_terminal"
    manager.submit(
        AgentTaskWork(
            task_id=task_id,
            goal="finish and release",
            runner=lambda: AgentTaskResult(  # noqa: F405
                goal="finish and release",
                results=[ActionResult(tool="test", ok=True)],  # noqa: F405
            ),
            on_finished=callback_results.append,
            workspace_root=str(tmp_path),
        )
    )

    assert manager.wait_for_idle(timeout=2)
    assert callback_results and callback_results[0].ok is True
    assert task_id not in manager._tasks

    snapshot = manager.snapshot(task_id, workspace_root=str(tmp_path))
    history = manager.task_history(workspace_root=str(tmp_path))

    assert snapshot is not None
    assert snapshot["status"] == "completed"
    assert [item["task_id"] for item in history["items"]] == [task_id]
    assert _request_and_wait_for_manager_shutdown(manager).ok


def test_terminal_task_startup_uses_metadata_and_bounds_detail_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lumina_lite.companion.agent_task_store import (
        MAX_TERMINAL_TASK_CACHE_RECORDS,
        AgentTaskStore,
    )

    root = tmp_path / "tasks"
    writer = AgentTaskStore(root)
    record_count = MAX_TERMINAL_TASK_CACHE_RECORDS + 12
    for index in range(record_count):
        record = _task_record(
            f"task_terminal_{index:04d}",
            workspace_root=tmp_path,
            status="completed",
            created_at=datetime(2026, 7, 1, tzinfo=timezone.utc)
            + timedelta(seconds=index),
        )
        record["artifacts"] = [
            {
                "path": str(tmp_path / f"result-{index}.txt"),
                "relative_path": f"result-{index}.txt",
                "change": "created",
            }
        ]
        writer.save(record)

    original_read = AgentTaskStore._read_path
    read_paths: list[Path] = []

    def observe_read(
        self: AgentTaskStore,
        path: Path,
    ) -> dict[str, object]:
        read_paths.append(path)
        return original_read(self, path)

    monkeypatch.setattr(AgentTaskStore, "_read_path", observe_read)
    reopened = AgentTaskStore(root)

    assert read_paths == []
    page = reopened.records_page(
        page=1,
        page_size=3,
        workspace_root=tmp_path,
        statuses={"completed"},
    )
    assert page["total"] == record_count
    assert len(page["items"]) == 3
    assert all("artifacts" not in item for item in page["items"])
    assert read_paths == []

    for index in range(record_count):
        detail = reopened.get(f"task_terminal_{index:04d}")
        assert detail is not None
        assert len(detail["artifacts"]) == 1
    assert len(read_paths) == record_count
    assert len(reopened._terminal_cache) == MAX_TERMINAL_TASK_CACHE_RECORDS


def test_oversized_task_record_is_isolated_without_blocking_other_tasks(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_task_store import (
        MAX_AGENT_TASK_RECORD_BYTES,
        AgentTaskStore,
    )

    root = tmp_path / "tasks"
    records_dir = root / "records"
    records_dir.mkdir(parents=True)
    oversized = records_dir / "task_oversized.json"
    oversized.write_bytes(b"{" + b"x" * MAX_AGENT_TASK_RECORD_BYTES + b"}")
    original = oversized.read_bytes()

    store = AgentTaskStore(root)
    saved = store.save(
        _task_record(
            "task_healthy",
            workspace_root=tmp_path,
            status="completed",
        )
    )
    page = store.records_page(
        workspace_root=tmp_path,
        statuses={"completed"},
    )

    assert [item["task_id"] for item in page["items"]] == ["task_healthy"]
    assert store.get("task_healthy") == saved
    assert store.get("task_oversized") is None
    assert store.storage_diagnostics()["corrupt_records"] == [
        {
            "file": "task_oversized.json",
            "reason": "record_exceeds_storage_boundary",
        }
    ]
    assert oversized.read_bytes() == original


def test_task_lifecycle_audit_rotates_without_capping_task_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lumina_lite.companion.agent_task_store as task_store_module

    monkeypatch.setattr(
        task_store_module,
        "MAX_AGENT_TASK_AUDIT_BYTES",
        640,
    )
    store = task_store_module.AgentTaskStore(tmp_path / "tasks")
    for index in range(24):
        store.save(
            _task_record(
                f"task_audit_rotate_{index:03d}",
                workspace_root=tmp_path,
                status="completed",
            )
        )

    archives = sorted((store.root / "archive").glob("task-events.*.jsonl"))
    page = store.records_page(
        workspace_root=tmp_path,
        statuses={"completed"},
        page_size=50,
    )

    assert archives
    assert store.audit_path.is_file()
    assert all(path.stat().st_size <= 640 for path in archives)
    assert store.audit_path.stat().st_size <= 640
    assert page["total"] == 24


def test_restart_recovers_every_active_record_without_history_pagination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    root = tmp_path / "tasks"
    writer = AgentTaskStore(root)
    for index in range(65):
        writer.save(
            _task_record(
                f"task_abandoned_{index:03d}",
                workspace_root=tmp_path,
                status="running",
            )
        )

    monkeypatch.setattr(
        AgentTaskStore,
        "records_page",
        lambda *_args, **_kwargs: pytest.fail(
            "startup recovery must not use a paginated history view"
        ),
    )
    recovered = AgentTaskStore(root)

    assert recovered._active_records == {}
    for index in range(65):
        record = recovered.get(f"task_abandoned_{index:03d}")
        assert record is not None
        assert record["status"] == "interrupted"


def test_pending_queue_rejects_before_persistence_and_releases_capacity(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_task_manager import (
        MAX_PENDING_AGENT_TASKS,
        AgentTaskManager,
        AgentTaskQueueFullError,
        AgentTaskWork,
    )
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    events = EventBus()  # noqa: F405
    status_events: list[dict[str, object]] = []
    events.subscribe(
        lambda event: status_events.append(dict(event.payload))
        if event.type is EventType.AGENT_TASK_STATUS_CHANGED  # noqa: F405
        else None
    )
    store = AgentTaskStore(tmp_path / "tasks")
    manager = AgentTaskManager(
        events=events,
        cancel_active_execution=lambda: False,
        store=store,
    )

    def work(task_id: str) -> AgentTaskWork:
        return AgentTaskWork(
            task_id=task_id,
            goal=task_id,
            runner=lambda: pytest.fail("reserved task must not run"),
            on_finished=lambda _result: None,
            workspace_root=str(tmp_path),
        )

    try:
        for index in range(MAX_PENDING_AGENT_TASKS):
            manager.reserve(work(f"task_pending_{index:03d}"))

        with pytest.raises(
            AgentTaskQueueFullError,
            match="队列已满",
        ):
            manager.reserve(work("task_pending_rejected"))
        assert store.get("task_pending_rejected") is None
        assert status_events == []

        assert manager.cancel(
            "task_pending_000",
            workspace_root=str(tmp_path),
        )
        accepted = manager.reserve(work("task_pending_after_cancel"))
        assert accepted["status"] == "reserved"
        assert store.get("task_pending_after_cancel") is not None
    finally:
        assert _request_and_wait_for_manager_shutdown(manager).ok


def test_concurrent_reservations_cannot_exceed_pending_queue_capacity(
    tmp_path: Path,
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from lumina_lite.companion.agent_task_manager import (
        MAX_PENDING_AGENT_TASKS,
        AgentTaskManager,
        AgentTaskQueueFullError,
        AgentTaskWork,
    )
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    store = AgentTaskStore(tmp_path / "tasks")
    manager = AgentTaskManager(
        events=EventBus(),  # noqa: F405
        cancel_active_execution=lambda: False,
        store=store,
    )
    participant_count = MAX_PENDING_AGENT_TASKS + 8
    barrier = threading.Barrier(participant_count)

    def reserve(index: int) -> str:
        barrier.wait(timeout=10)
        try:
            manager.reserve(
                AgentTaskWork(
                    task_id=f"task_concurrent_{index:03d}",
                    goal=f"concurrent {index}",
                    runner=lambda: pytest.fail("reserved task must not run"),
                    on_finished=lambda _result: None,
                    workspace_root=str(tmp_path),
                )
            )
        except AgentTaskQueueFullError:
            return "full"
        return "accepted"

    try:
        with ThreadPoolExecutor(max_workers=participant_count) as executor:
            outcomes = list(executor.map(reserve, range(participant_count)))
        page = store.records_page(
            workspace_root=tmp_path,
            statuses={"reserved"},
            page_size=MAX_PENDING_AGENT_TASKS,
        )

        assert outcomes.count("accepted") == MAX_PENDING_AGENT_TASKS
        assert outcomes.count("full") == 8
        assert page["total"] == MAX_PENDING_AGENT_TASKS
    finally:
        assert _request_and_wait_for_manager_shutdown(manager).ok
def test_lumina_task_projection_is_cached_and_returns_complete_page_contract(
    tmp_path: Path,
) -> None:
    from typing import Any, cast

    from lumina_lite.companion.agent_backend_lumina import LuminaCliBackend
    from lumina_lite.companion.events import EventBus
    from lumina_lite.companion.lumina_cli_task_manager import LuminaCliTaskManager
    from lumina_lite.shutdown import ShutdownDeadline

    class Client:
        client_id = "lite-test-client"

        def add_notification_listener(self, listener):
            self.listener = listener
            return lambda: None

    class Backend:
        engine = "lumina_cli"
        permission_mode = "plan"

        def __init__(self) -> None:
            self.client = Client()
            self.all_tasks_calls = 0
            self.closed = False

        def all_tasks(self):
            self.all_tasks_calls += 1
            return [
                {
                    "id": f"task-{index}",
                    "status": "completed",
                    "createdAt": f"2026-08-13T00:00:{index:02d}+00:00",
                    "updatedAt": f"2026-08-13T00:01:{index:02d}+00:00",
                    "spec": {
                        "kind": "agent",
                        "source": "lite",
                        "clientId": self.client.client_id,
                        "workspaceRoots": [str(tmp_path)],
                        "taskBrief": {
                            "goal": f"goal-{index}",
                            "instructions": f"instruction-{index}",
                            "relevantContext": [],
                            "constraints": [],
                            "expectedOutputs": [],
                            "missingInputs": [],
                        },
                    },
                    "result": {"ok": True, "summary": "done"},
                }
                for index in range(7)
            ]

        def resume_waiting_tasks(self, records=None):
            assert records is not None
            return []

        def close(self):
            self.closed = True

    backend = Backend()
    manager = LuminaCliTaskManager(
        events=EventBus(),
        backend=cast(LuminaCliBackend, cast(Any, backend)),
    )
    manager.activate_projection(lambda _context, _records: None)
    assert manager.wait_for_idle(2)

    first = manager.task_history(workspace_root=str(tmp_path), page=1, page_size=3)
    last = manager.task_history(workspace_root=str(tmp_path), page=3, page_size=3)
    assert first["total"] == 7
    assert first["has_previous"] is False
    assert first["has_next"] is True
    assert len(first["items"]) == 3
    assert last["has_previous"] is True
    assert last["has_next"] is False
    assert len(last["items"]) == 1
    assert backend.all_tasks_calls == 1

    manager.request_shutdown()
    assert manager.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(2_000)
    ).ok
    assert backend.closed
