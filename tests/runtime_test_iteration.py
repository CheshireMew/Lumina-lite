from __future__ import annotations

import subprocess

import pytest

from tests.runtime_test_support import *  # noqa: F403


def _initialize_iteration_repository(root: Path) -> dict[str, object]:
    from lumina_lite.tooling.repository_state import capture_repository_state

    (root / ".gitignore").write_text("*.json\n*.md\nreports/\nartifacts/\n", encoding="utf-8")
    (root / "repository-state.txt").write_text("initial\n", encoding="utf-8")
    commands = (
        ["git", "init", "--quiet"],
        ["git", "add", ".gitignore", "repository-state.txt"],
        [
            "git",
            "-c",
            "user.name=Lumina Tests",
            "-c",
            "user.email=tests@lumina.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "-m",
            "initial test state",
        ],
    )
    for command in commands:
        completed = subprocess.run(
            command,
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=10,
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr
    return capture_repository_state(root)


def _bind_iteration_report(
    report: dict[str, object],
    repository_state: dict[str, object],
) -> dict[str, object]:
    from lumina_lite.tooling.repository_state import ITERATION_SCHEMA_VERSION

    return {
        **report,
        "schema_version": ITERATION_SCHEMA_VERSION,
        "repository_state": repository_state,
    }


def test_iteration_artifact_loader_requires_a_bounded_json_object(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lumina_lite.tooling.iteration_controller as controller

    oversized = tmp_path / "oversized.json"
    oversized.write_bytes(b"x" * 65)
    array_root = tmp_path / "array.json"
    array_root.write_text("[]", encoding="utf-8")
    invalid_utf8 = tmp_path / "invalid.json"
    invalid_utf8.write_bytes(b"\xff")
    monkeypatch.setattr(controller, "ITERATION_ARTIFACT_MAX_BYTES", 64)

    with pytest.raises(ValueError, match="exceeds"):
        controller.load_next_task(oversized)
    with pytest.raises(ValueError, match="root must be an object"):
        controller.load_next_task(array_root)
    with pytest.raises(ValueError, match="valid UTF-8 JSON"):
        controller.load_next_task(invalid_utf8)


def test_runtime_uses_existing_curated_project_relationship_on_later_echo_turn(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )
    runtime.create_memory_item(
        category="relationship",
        content="共同目标：用户正在把 Lumina Lite 建成有记忆、有温度的 AI 虚拟伴侣。\n相处约定：功能服务于长期陪伴，不把用户当成工单；主动利用已记录记忆，但不要编造未记录事实。",
    )
    runtime.submit_user_text("你还记得这个项目的方向吗？")

    evidence = runtime._services.role_harness._evidence.evidence_for("你还记得这个项目的方向吗？")
    evidence_text = "\n".join(item.content for item in evidence)
    assert "有记忆、有温度" in evidence_text
    assert "虚拟伴侣" in evidence_text
    assert "功能服务于长期陪伴" in evidence_text

def test_project_iteration_service_runs_checks_outside_companion_runtime(tmp_path: Path) -> None:
    service = ProjectIterationService(workspace_root=tmp_path, command_timeout_seconds=30)
    result = service.run_checks(
        checks=[
            IterationCheck(
                "python_ok",
                AgentAction("run_command", {"command": ["python", "-c", "print('iteration-ok')"]}),
            ),
            IterationCheck(
                "expected_one",
                AgentAction(
                    "run_command",
                    {
                        "command": ["python", "-c", "import sys; sys.exit(1)"],
                        "success_exit_codes": [1],
                    },
                ),
            ),
        ]
    )

    assert result.ok is True
    assert all(item.ok for item in result.results)
    assert "iteration-ok" in result.results[0].output

    json_path, markdown_path = write_iteration_reports(result, output_dir=tmp_path / "reports")
    report = json.loads(json_path.read_text(encoding="utf-8"))

    assert report["ok"] is True
    assert [check["name"] for check in report["checks"]] == ["python_ok", "expected_one"]
    assert report["diagnosis"]["status"] == "ok"
    assert report["diagnosis"]["next_actions"] == ["Proceed to the next scoped implementation task."]
    assert "iteration-ok" in markdown_path.read_text(encoding="utf-8")

    task_json, task_markdown = write_next_task(report, output_dir=tmp_path / "reports")
    task = json.loads(task_json.read_text(encoding="utf-8"))

    assert task["title"] == "Continue the next scoped Lumina Lite iteration"
    assert task["source_report"] == str(tmp_path / "reports" / "latest.json")
    assert task["source_report_digest"] == json_digest(report)
    assert "npm run iterate" in task["verification_commands"]
    assert "Suggested Steps" in task_markdown.read_text(encoding="utf-8")

    _initialize_iteration_repository(tmp_path)
    artifacts = write_project_iteration_artifacts(result, output_dir=tmp_path / "artifacts", base_dir=tmp_path)

    assert artifacts["artifact_chain"]["ok"] is True
    assert artifacts["json_report"].name == "latest.json"
    assert artifacts["next_task_json"].name == "next_task.json"
    assert artifacts["active_task_json"].name == "active_task.json"
    assert artifacts["stabilization_report_json"].name == "stabilization_report.json"
    assert artifacts["artifact_chain_json"].name == "artifact_chain.json"
    assert artifacts["artifact_chain_markdown"].name == "artifact_chain.md"
    assert artifacts["iteration_status_json"].name == "iteration_status.json"
    assert artifacts["iteration_status_markdown"].name == "iteration_status.md"
    assert artifacts["iteration_status"]["ok"] is True
    assert artifacts["iteration_status"]["skipped_checks"] == []


def test_default_iteration_runtime_test_budget_covers_the_complete_suite() -> None:
    from lumina_lite.tooling.project_iteration import (
        RUNTIME_TEST_TIMEOUT_SECONDS,
        default_lite_checks,
    )

    runtime_check = next(
        check
        for check in default_lite_checks()
        if check.name == "runtime_tests"
    )

    assert runtime_check.action.arguments["timeout_seconds"] == (
        RUNTIME_TEST_TIMEOUT_SECONDS
    )
    assert RUNTIME_TEST_TIMEOUT_SECONDS >= 600


def test_project_iteration_checks_use_internal_verifier_not_selected_cli(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path / "data"),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(
            mode="agent",
            cli_id="lumina_cli",
            workspace_root=tmp_path,
            permission_mode="accept_edits",
        ),
    )
    service = ProjectIterationService(
        workspace_root=config.agent.workspace_root,
        command_timeout_seconds=config.agent.command_timeout_seconds,
    )
    result = service.run_checks(
        checks=[
            IterationCheck(
                "local_python",
                AgentAction("run_command", {"command": ["python", "-c", "print('local-check')"]}),
            )
        ]
    )

    assert config.agent.cli_id == "lumina_cli"
    assert result.ok is True
    assert result.results[0].tool == "run_command"
    assert "local-check" in result.results[0].output
    assert "999" not in result.results[0].output

def test_project_iteration_report_stops_after_failure(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path / "data"),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path, permission_mode="accept_edits"),
    )
    service = ProjectIterationService(
        workspace_root=config.agent.workspace_root,
        command_timeout_seconds=config.agent.command_timeout_seconds,
    )
    result = service.run_checks(
        checks=[
            IterationCheck(
                "first_failure",
                AgentAction("run_command", {"command": ["python", "-c", "import sys; sys.exit(3)"]}),
            ),
            IterationCheck(
                "should_be_skipped",
                AgentAction("run_command", {"command": ["python", "-c", "print('not-run')"]}),
            ),
        ]
    )
    json_path, markdown_path = write_iteration_reports(result, output_dir=tmp_path / "reports")
    report = json.loads(json_path.read_text(encoding="utf-8"))
    markdown = markdown_path.read_text(encoding="utf-8")

    assert result.ok is False
    assert [check["name"] for check in report["checks"]] == ["first_failure", "should_be_skipped"]
    assert report["checks"][0]["ok"] is False
    assert report["checks"][0]["skipped"] is False
    assert report["checks"][1]["ok"] is False
    assert report["checks"][1]["skipped"] is True
    assert "not-run" not in report["checks"][1]["output"]
    assert report["diagnosis"]["failed_checks"] == ["first_failure"]
    assert report["diagnosis"]["skipped_checks"] == ["should_be_skipped"]
    assert "### should_be_skipped" in markdown
    assert "Skipped because an earlier iteration check failed." in markdown

    _initialize_iteration_repository(tmp_path)
    artifacts = write_project_iteration_artifacts(result, output_dir=tmp_path / "artifacts", base_dir=tmp_path)
    status = artifacts["iteration_status"]

    assert status["ok"] is True
    assert status["failed_checks"] == ["first_failure"]
    assert status["skipped_checks"] == ["should_be_skipped"]
    assert status["check_statuses"][1]["skipped"] is True

def test_project_iteration_action_result_status_labels_skipped() -> None:
    skipped = ActionResult(
        tool="run_command",
        ok=False,
        error="Skipped because an earlier iteration check failed.",
    )
    failed = ActionResult(tool="run_command", ok=False, error="boom")
    ok = ActionResult(tool="run_command", ok=True)

    assert action_result_status(skipped) == "skipped"
    assert action_result_status(failed) == "failed"
    assert action_result_status(ok) == "ok"

def test_iteration_diagnosis_reports_dirty_paths_and_failed_tests() -> None:
    diagnosis = diagnose_iteration_result(
        {
            "checks": [
                {
                    "name": "worktree_status",
                    "ok": True,
                    "output": "M AGENTS.md\n M lumina_lite/companion/runtime.py\n?? scripts/new_check.py\n",
                },
                {
                    "name": "runtime_tests",
                    "ok": False,
                    "output": "FAILED tests/test_lumina_lite_runtime.py::test_example - AssertionError",
                },
            ]
        }
    )

    assert diagnosis["status"] == "failed"
    assert diagnosis["failed_checks"] == ["runtime_tests"]
    assert diagnosis["dirty_paths"] == ["AGENTS.md", "lumina_lite/companion/runtime.py", "scripts/new_check.py"]
    assert "Review current worktree changes" in diagnosis["next_actions"][0]
    assert any("test_example" in action for action in diagnosis["next_actions"])

def test_iteration_diagnosis_does_not_broaden_scope_with_dirty_worktree() -> None:
    diagnosis = diagnose_iteration_result(
        {
            "checks": [
                {
                    "name": "worktree_status",
                    "ok": True,
                    "output": " M README.md\n",
                },
                {
                    "name": "runtime_tests",
                    "ok": True,
                    "exit_code": 0,
                },
            ]
        }
    )

    assert diagnosis["status"] == "ok"
    assert diagnosis["dirty_paths"] == ["README.md"]
    assert any("Stabilize the current worktree" in action for action in diagnosis["next_actions"])
    assert not any("Proceed to the next scoped" in action for action in diagnosis["next_actions"])

def test_next_task_for_failed_iteration_is_repair_oriented() -> None:
    report = {
        "ok": False,
        "checks": [
            {
                "name": "runtime_tests",
                "ok": False,
                "exit_code": 1,
                "output": "FAILED tests/test_lumina_lite_runtime.py::test_example - AssertionError",
                "error": "",
                "command": ["python", "-m", "pytest"],
            }
        ],
    }
    report["diagnosis"] = diagnose_iteration_result(report)

    task = build_next_task(report)

    assert task["title"] == "Fix failing Lumina Lite iteration checks"
    assert task["failed_checks"] == ["runtime_tests"]
    assert any("first failing pytest" in step for step in task["suggested_steps"])
    assert task["verification_commands"][-1] == "npm run iterate"

def test_next_task_derives_missing_diagnosis_from_report() -> None:
    task = build_next_task(
        {
            "ok": False,
            "checks": [
                {
                    "name": "runtime_tests",
                    "ok": False,
                    "exit_code": 1,
                    "output": "FAILED tests/test_lumina_lite_runtime.py::test_example - AssertionError",
                    "error": "",
                    "command": ["python", "-m", "pytest"],
                }
            ],
        }
    )

    assert task["title"] == "Fix failing Lumina Lite iteration checks"
    assert task["failed_checks"] == ["runtime_tests"]
    assert any("first failing pytest" in step for step in task["suggested_steps"])

def test_next_task_does_not_treat_skipped_checks_as_failures() -> None:
    report = {
        "ok": False,
        "checks": [
            {
                "name": "compile",
                "ok": False,
                "exit_code": 1,
                "output": "compile error",
                "error": "compile error",
                "command": ["python", "-m", "compileall"],
                "skipped": False,
            },
            {
                "name": "runtime_tests",
                "ok": False,
                "exit_code": None,
                "output": "",
                "error": "Skipped because an earlier iteration check failed.",
                "command": ["python", "-m", "pytest"],
                "skipped": True,
            },
        ],
    }
    report["diagnosis"] = diagnose_iteration_result(report)

    task = build_next_task(report)

    assert task["failed_checks"] == ["compile"]
    assert any(item.startswith("runtime_tests: skipped") for item in task["evidence"])
    assert any("syntax/import errors" in step for step in task["suggested_steps"])
    assert not any("first failing pytest" in step for step in task["suggested_steps"])

def test_next_task_for_dirty_worktree_is_stabilization_oriented() -> None:
    report = {
        "ok": True,
        "checks": [
            {
                "name": "worktree_status",
                "ok": True,
                "exit_code": 0,
                "output": " M README.md\n",
                "error": "",
                "command": ["git", "status", "--short"],
            },
            {
                "name": "runtime_tests",
                "ok": True,
                "exit_code": 0,
                "output": "",
                "error": "",
                "command": ["python", "-m", "pytest"],
            },
        ],
    }
    report["diagnosis"] = diagnose_iteration_result(report)

    task = build_next_task(report)

    assert task["title"] == "Stabilize current Lumina Lite worktree"
    assert task["dirty_paths"] == ["README.md"]
    assert any("active_task.md" in step for step in task["suggested_steps"])
    assert not any("npm run continue" in step for step in task["suggested_steps"])
    assert not any("Pick one scoped task" in step for step in task["suggested_steps"])

def test_iteration_controller_builds_active_task_modes(tmp_path: Path) -> None:
    repair = build_active_task(
        {
            "objective": "Fix checks",
            "failed_checks": ["runtime_tests"],
            "dirty_paths": [],
            "evidence": ["runtime_tests: failed, exit=1"],
            "suggested_steps": ["Fix the first failing runtime test."],
            "verification_commands": ["npm run iterate"],
        }
    )
    dirty = build_active_task(
        {
            "objective": "Continue",
            "failed_checks": [],
            "dirty_paths": ["README.md"],
            "evidence": ["compile: ok, exit=0"],
            "suggested_steps": [],
            "verification_commands": ["npm run iterate"],
        }
    )
    clean = build_active_task(
        {
            "objective": "Continue",
            "failed_checks": [],
            "dirty_paths": [],
            "evidence": ["compile: ok, exit=0"],
            "suggested_steps": [],
            "verification_commands": ["npm run iterate"],
        }
    )

    assert repair["mode"] == "repair"
    assert dirty["mode"] == "stabilize_current_worktree"
    assert clean["mode"] == "next_scope"
    assert dirty["stabilization_items"] == [
        {
            "group": "docs",
            "status": "needs_review",
            "path_count": 1,
            "paths": ["README.md"],
            "focus": "Confirm documentation describes the implemented Lite Agent architecture and does not preserve obsolete futures.",
        }
    ]

    source_task = tmp_path / "custom_next_task.json"
    json_path, markdown_path = write_active_task(
        {
            "objective": "Continue",
            "failed_checks": [],
            "dirty_paths": ["README.md"],
            "evidence": ["compile: ok, exit=0"],
            "suggested_steps": [],
            "verification_commands": ["npm run iterate"],
        },
        output_dir=tmp_path,
        source_task=source_task,
    )
    written = json.loads(json_path.read_text(encoding="utf-8"))

    assert written["mode"] == "stabilize_current_worktree"
    assert written["source_task"] == str(source_task)
    assert "README.md" in markdown_path.read_text(encoding="utf-8")

def test_iteration_artifacts_round_trip_from_written_next_task(tmp_path: Path) -> None:
    next_task = {
        "title": "Stabilize",
        "objective": "Use the written artifact as the source of truth.",
        "source_report": str(tmp_path / "latest.json"),
        "source_report_digest": json_digest({}),
        "status": "ready",
        "failed_checks": [],
        "dirty_paths": ["README.md"],
        "evidence": ["compile: ok, exit=0"],
        "suggested_steps": ["Read the artifact."],
        "verification_commands": ["npm run iterate"],
    }

    next_task_json, _ = write_next_task_artifact(next_task, output_dir=tmp_path)
    loaded_next_task = load_next_task(next_task_json)
    active_task = build_active_task(loaded_next_task, source_task=next_task_json)
    active_json, active_markdown = write_active_task_artifact(active_task, output_dir=tmp_path)
    written_active = json.loads(active_json.read_text(encoding="utf-8"))

    assert loaded_next_task == next_task
    assert written_active["source_task"] == str(next_task_json)
    assert written_active["source_task_digest"] == json_digest(next_task)
    assert written_active["dirty_paths"] == ["README.md"]
    assert "Read the artifact." in active_markdown.read_text(encoding="utf-8")

def test_iteration_artifact_chain_verifier_detects_tampering(tmp_path: Path) -> None:
    repository_state = _initialize_iteration_repository(tmp_path)
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "compile",
                "ok": True,
                "exit_code": 0,
            },
            {
                "name": "runtime_tests",
                "ok": True,
                "exit_code": 0,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": ["README.md"],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    report = _bind_iteration_report(report, repository_state)
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    active_json, _ = write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)

    verified = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)

    assert verified["ok"] is True
    assert verified["issues"] == []

    tampered = json.loads(active_json.read_text(encoding="utf-8"))
    tampered["status"] = "tampered"
    active_json.write_text(json.dumps(tampered, ensure_ascii=False, indent=2), encoding="utf-8")
    broken = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)

    assert broken["ok"] is False
    assert "stabilization_active_task_digest_mismatch" in broken["issues"]

    chain_json, chain_markdown = write_artifact_chain_report(broken, output_dir=tmp_path)
    chain_report = json.loads(chain_json.read_text(encoding="utf-8"))

    assert chain_report["ok"] is False
    assert "stabilization_active_task_digest_mismatch" in chain_markdown.read_text(encoding="utf-8")

def test_iteration_status_reads_current_handoff_without_rerunning_checks(tmp_path: Path) -> None:
    repository_state = _initialize_iteration_repository(tmp_path)
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "compile",
                "ok": True,
                "exit_code": 0,
            },
            {
                "name": "runtime_tests",
                "ok": True,
                "exit_code": 0,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": ["README.md"],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    report = _bind_iteration_report(report, repository_state)
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)
    status_json, status_markdown = write_iteration_status_report(status, output_dir=tmp_path)
    written_status = json.loads(status_json.read_text(encoding="utf-8"))

    assert status["ok"] is True
    assert status["mode"] == "stabilize_current_worktree"
    assert status["dirty_path_count"] == 1
    assert status["worktree_groups"]["docs"] == 1
    assert status["latest_created_at"] == "2026-07-06T00:00:00+00:00"
    assert status["last_iteration_ok"] is True
    assert status["check_statuses"] == [
        {"name": "compile", "ok": True, "skipped": False, "exit_code": 0},
        {"name": "runtime_tests", "ok": True, "skipped": False, "exit_code": 0},
    ]
    assert status["stabilization_item_count"] == 1
    assert status["can_start_next_scope"] is False
    assert status["next_scope_blockers"] == [
        "stabilization_incomplete",
        "next_stabilization_item_pending",
    ]
    assert status["recommended_next_step"]["kind"] == "review_stabilization_item"
    assert status["recommended_next_step"]["command"] == ["git", "diff", "--", "README.md"]
    assert status["next_scope_candidates"] == []
    assert status["next_stabilization_item"]["group"] == "docs"
    assert status["next_stabilization_item"]["path_count"] == 1
    assert status["next_stabilization_item"]["paths"] == ["README.md"]
    assert status["next_stabilization_item"]["review_command"] == ["git", "diff", "--", "README.md"]
    assert "stabilization_report.md" in status["next_action"]
    assert written_status["ok"] is True
    assert written_status["can_start_next_scope"] is False
    assert written_status["recommended_next_step"]["kind"] == "review_stabilization_item"
    status_markdown_text = status_markdown.read_text(encoding="utf-8")
    assert "Iteration Status" in status_markdown_text
    assert "can_start_next_scope: false" in status_markdown_text
    assert "stabilization_incomplete" in status_markdown_text
    assert "## Recommended Next Step" in status_markdown_text
    assert "kind: review_stabilization_item" in status_markdown_text
    assert "## Next Scope Candidates" in status_markdown_text
    assert "Next Scope Candidates\n\n- none" in status_markdown_text
    assert "## Check Statuses" in status_markdown_text
    assert "## Next Stabilization Item" in status_markdown_text
    assert "group: docs" in status_markdown_text
    assert "review_command: `git diff -- README.md`" in status_markdown_text
    assert "- `README.md`" in status_markdown_text
    assert "runtime_tests: ok=true, skipped=false, exit_code=0" in status_markdown_text

    (tmp_path / "artifact_chain.json").unlink()
    missing_chain_status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert missing_chain_status["ok"] is False
    assert "missing_artifact_chain_report" in missing_chain_status["issues"]
    assert missing_chain_status["can_start_next_scope"] is False
    assert "iteration_status_not_ok" in missing_chain_status["next_scope_blockers"]
    assert missing_chain_status["recommended_next_step"]["kind"] == "refresh_iteration"
    assert missing_chain_status["recommended_next_step"]["command"] == ["npm", "run", "iterate"]

def test_iteration_status_marks_clean_next_scope_ready(tmp_path: Path) -> None:
    repository_state = _initialize_iteration_repository(tmp_path)
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "compile",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            }
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [],
            "next_actions": ["Proceed to the next scoped Lumina Lite iteration."],
        },
    }
    report = _bind_iteration_report(report, repository_state)
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)
    status_json, status_markdown = write_iteration_status_report(status, output_dir=tmp_path)
    written_status = json.loads(status_json.read_text(encoding="utf-8"))
    markdown = status_markdown.read_text(encoding="utf-8")

    assert status["mode"] == "next_scope"
    assert status["can_start_next_scope"] is True
    assert status["next_scope_blockers"] == []
    assert status["recommended_next_step"] == {
        "kind": "start_next_scope",
        "command": [],
        "reason": "All required checks and stabilization items are verified.",
    }
    assert [candidate["id"] for candidate in status["next_scope_candidates"]] == [
        "agent_turn_execution",
        "iteration_task_selection",
        "desktop_agent_progress",
    ]
    assert status["next_scope_candidates"][0]["primary_paths"] == [
        "lumina_lite/companion/runtime.py",
        "lumina_lite/companion/role/harness.py",
        "lumina_lite/companion/agent_results.py",
        "tests/test_lumina_lite_runtime.py",
    ]
    assert written_status["can_start_next_scope"] is True
    assert written_status["recommended_next_step"]["kind"] == "start_next_scope"
    assert written_status["next_scope_candidates"][0]["id"] == "agent_turn_execution"
    assert "can_start_next_scope: true" in markdown
    assert "blockers: none" in markdown
    assert "kind: start_next_scope" in markdown
    assert "## Next Scope Candidates" in markdown
    assert "### agent_turn_execution" in markdown

def test_iteration_status_advances_past_verified_deleted_legacy_item(tmp_path: Path) -> None:
    deleted_legacy_path = "lumina_lite/providers/" + "vis" + "ion/none.py"
    repository_state = _initialize_iteration_repository(tmp_path)
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "no_old_multimodal_runtime",
                "ok": True,
                "exit_code": 1,
            }
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [deleted_legacy_path, "lumina_lite/companion/action_executor.py"],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    report = _bind_iteration_report(report, repository_state)
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert status["stabilization_item_count"] == 2
    assert status["verified_stabilization_item_count"] == 1
    assert status["next_stabilization_item"]["group"] == "companion_agent"
    assert status["next_stabilization_item"]["paths"] == ["lumina_lite/companion/action_executor.py"]
    assert status["next_stabilization_item"]["review_command"] == [
        "git",
        "diff",
        "--",
        "lumina_lite/companion/action_executor.py",
    ]

def test_iteration_status_advances_past_verified_companion_and_config_items(tmp_path: Path) -> None:
    deleted_legacy_path = "lumina_lite/providers/" + "vis" + "ion/none.py"
    repository_state = _initialize_iteration_repository(tmp_path)
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "compile",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
            {
                "name": "runtime_tests",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
            {
                "name": "no_old_multimodal_runtime",
                "ok": True,
                "skipped": False,
                "exit_code": 1,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [
                deleted_legacy_path,
                "lumina_lite/tooling/project_iteration.py",
                "lumina_lite/config/models.py",
                "lumina_lite/desktop/control_window.py",
            ],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    report = _bind_iteration_report(report, repository_state)
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert status["stabilization_item_count"] == 4
    assert status["verified_stabilization_item_count"] == 3
    assert status["next_stabilization_item"]["group"] == "desktop_ui"
    assert status["next_stabilization_item"]["paths"] == ["lumina_lite/desktop/control_window.py"]

def test_iteration_status_advances_past_verified_desktop_ui_and_memory_items(tmp_path: Path) -> None:
    repository_state = _initialize_iteration_repository(tmp_path)
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "compile",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
            {
                "name": "runtime_tests",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
            {
                "name": "desktop_smoke",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [
                "lumina_lite/tooling/project_iteration.py",
                "lumina_lite/config/models.py",
                "lumina_lite/desktop/control_window.py",
                "lumina_lite/memory/memory_service.py",
                "lumina_lite/providers/registry.py",
            ],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    report = _bind_iteration_report(report, repository_state)
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert status["stabilization_item_count"] == 5
    assert status["verified_stabilization_item_count"] == 4
    assert status["next_stabilization_item"]["group"] == "providers"
    assert status["next_stabilization_item"]["paths"] == ["lumina_lite/providers/registry.py"]

def test_iteration_status_advances_past_verified_provider_and_tests_items(tmp_path: Path) -> None:
    repository_state = _initialize_iteration_repository(tmp_path)
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "runtime_tests",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
            {
                "name": "no_old_multimodal_runtime",
                "ok": True,
                "skipped": False,
                "exit_code": 1,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [
                "lumina_lite/providers/registry.py",
                "tests/test_lumina_lite_runtime.py",
                "scripts/run_lite_iteration_checks.py",
            ],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    report = _bind_iteration_report(report, repository_state)
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert status["stabilization_item_count"] == 3
    assert status["verified_stabilization_item_count"] == 2
    assert status["next_stabilization_item"]["group"] == "scripts"
    assert status["next_stabilization_item"]["paths"] == ["scripts/run_lite_iteration_checks.py"]

def test_iteration_status_advances_past_verified_tests_item(tmp_path: Path) -> None:
    repository_state = _initialize_iteration_repository(tmp_path)
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "runtime_tests",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [
                "tests/test_lumina_lite_runtime.py",
                "scripts/run_lite_iteration_checks.py",
            ],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    report = _bind_iteration_report(report, repository_state)
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert status["stabilization_item_count"] == 2
    assert status["verified_stabilization_item_count"] == 1
    assert status["next_stabilization_item"]["group"] == "scripts"
    assert status["next_stabilization_item"]["paths"] == ["scripts/run_lite_iteration_checks.py"]

def test_iteration_status_advances_past_verified_scripts_and_project_meta_items(tmp_path: Path) -> None:
    repository_state = _initialize_iteration_repository(tmp_path)
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "runtime_tests",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
            {
                "name": "desktop_smoke",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
            {
                "name": "no_old_multimodal_runtime",
                "ok": True,
                "skipped": False,
                "exit_code": 1,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [
                "scripts/run_lite_iteration_checks.py",
                "package.json",
                "README.md",
            ],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    report = _bind_iteration_report(report, repository_state)
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert status["stabilization_item_count"] == 3
    assert status["verified_stabilization_item_count"] == 2
    assert status["next_stabilization_item"]["group"] == "docs"
    assert status["next_stabilization_item"]["paths"] == ["README.md"]

def test_iteration_status_verifies_docs_with_documentation_boundary_check(tmp_path: Path) -> None:
    repository_state = _initialize_iteration_repository(tmp_path)
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "documentation_boundaries",
                "ok": True,
                "skipped": False,
                "exit_code": 1,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": ["README.md"],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    report = _bind_iteration_report(report, repository_state)
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)
    status_json, status_markdown = write_iteration_status_report(status, output_dir=tmp_path)
    written_status = json.loads(status_json.read_text(encoding="utf-8"))
    markdown = status_markdown.read_text(encoding="utf-8")

    assert status["stabilization_item_count"] == 1
    assert status["verified_stabilization_item_count"] == 1
    assert status["evaluated_stabilization_items"][0]["group"] == "docs"
    assert status["evaluated_stabilization_items"][0]["status"] == "verified"
    assert "documentation_boundaries passed" in status["evaluated_stabilization_items"][0]["evidence"]
    assert status["stabilization_complete"] is True
    assert status["status"] == "verified"
    assert status["can_start_next_scope"] is True
    assert status["next_scope_blockers"] == []
    assert status["recommended_next_step"]["kind"] == "start_next_scope"
    assert status["recommended_next_step"]["command"] == []
    assert status["next_scope_candidates"][0]["id"] == "agent_turn_execution"
    assert status["next_stabilization_item"] == {}
    assert "All stabilization items are verified" in status["next_action"]
    assert written_status["stabilization_complete"] is True
    assert written_status["evaluated_stabilization_items"][0]["status"] == "verified"
    assert written_status["can_start_next_scope"] is True
    assert "stabilization_complete: true" in markdown
    assert "can_start_next_scope: true" in markdown
    assert "## Evaluated Stabilization Items" in markdown
    assert "documentation_boundaries passed" in markdown

def test_iteration_status_verifies_packaging_with_package_build_check(tmp_path: Path) -> None:
    repository_state = _initialize_iteration_repository(tmp_path)
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "package_build",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [
                "lumina_lite/packaging/lumina_lite.spec",
                "lumina_lite/packaging/hooks/hook-webrtcvad.py",
            ],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    report = _bind_iteration_report(report, repository_state)
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert status["worktree_groups"]["packaging"] == 2
    assert status["stabilization_item_count"] == 1
    assert status["verified_stabilization_item_count"] == 1
    assert status["evaluated_stabilization_items"][0]["group"] == "packaging"
    assert status["evaluated_stabilization_items"][0]["status"] == "verified"
    assert "package_build passed" in status["evaluated_stabilization_items"][0]["evidence"]
    assert status["stabilization_complete"] is True
    assert status["status"] == "verified"
    assert status["can_start_next_scope"] is True
    assert status["next_scope_blockers"] == []
    assert status["recommended_next_step"]["kind"] == "start_next_scope"
    assert len(status["next_scope_candidates"]) == 3
    assert status["next_stabilization_item"] == {}

def test_iteration_controller_detects_stale_next_task(tmp_path: Path) -> None:
    repository_state = _initialize_iteration_repository(tmp_path)
    latest = tmp_path / "latest.json"
    next_task_path = tmp_path / "next_task.json"
    report = _bind_iteration_report(
        {"created_at": "2026-07-31T00:00:00+00:00", "ok": True, "checks": []},
        repository_state,
    )
    latest.write_text(json.dumps(report), encoding="utf-8")
    next_task = build_next_task(report, source_report=latest)
    next_task_path.write_text(json.dumps(next_task), encoding="utf-8")

    fresh = inspect_next_task_freshness(next_task_path, next_task, base_dir=tmp_path)

    assert fresh["fresh"] is True
    assert fresh["issues"] == []

    (tmp_path / "repository-state.txt").write_text("changed after report\n", encoding="utf-8")
    stale = inspect_next_task_freshness(next_task_path, next_task, base_dir=tmp_path)

    assert stale["fresh"] is False
    assert "repository_state_changed" in stale["issues"]

def test_iteration_controller_detects_next_task_from_different_latest_report(tmp_path: Path) -> None:
    repository_state = _initialize_iteration_repository(tmp_path)
    latest = tmp_path / "latest.json"
    old_report = tmp_path / "old_latest.json"
    next_task_path = tmp_path / "next_task.json"
    current = _bind_iteration_report({"ok": True, "checks": []}, repository_state)
    old = _bind_iteration_report({"ok": False, "checks": []}, repository_state)
    latest.write_text(json.dumps(current), encoding="utf-8")
    old_report.write_text(json.dumps(old), encoding="utf-8")
    next_task = build_next_task(old, source_report=old_report)
    next_task_path.write_text(json.dumps(next_task), encoding="utf-8")

    freshness = inspect_next_task_freshness(next_task_path, next_task, latest_report=latest, base_dir=tmp_path)

    assert freshness["fresh"] is False
    assert "source_report_differs_from_latest" in freshness["issues"]

def test_iteration_controller_detects_source_report_digest_mismatch(tmp_path: Path) -> None:
    repository_state = _initialize_iteration_repository(tmp_path)
    latest = tmp_path / "latest.json"
    next_task_path = tmp_path / "next_task.json"
    report = _bind_iteration_report({"ok": True, "checks": []}, repository_state)
    latest.write_text(json.dumps(report), encoding="utf-8")
    next_task = build_next_task(report, source_report=latest)
    next_task["source_report_digest"] = json_digest({"ok": False})
    next_task_path.write_text(json.dumps(next_task), encoding="utf-8")

    freshness = inspect_next_task_freshness(next_task_path, next_task, latest_report=latest, base_dir=tmp_path)

    assert freshness["fresh"] is False
    assert "source_report_digest_mismatch" in freshness["issues"]


def test_iteration_controller_rejects_legacy_artifacts_without_repository_state(
    tmp_path: Path,
) -> None:
    _initialize_iteration_repository(tmp_path)
    latest = tmp_path / "latest.json"
    next_task_path = tmp_path / "next_task.json"
    latest.write_text("{}", encoding="utf-8")
    next_task = {
        "source_report": str(latest),
        "source_report_digest": json_digest({}),
    }
    next_task_path.write_text(json.dumps(next_task), encoding="utf-8")

    freshness = inspect_next_task_freshness(
        next_task_path,
        next_task,
        latest_report=latest,
        base_dir=tmp_path,
    )

    assert freshness["fresh"] is False
    assert "next_task_schema_version_mismatch" in freshness["issues"]
    assert "next_task_repository_state_missing" in freshness["issues"]

def test_iteration_controller_groups_dirty_paths_and_writes_stabilization_report(tmp_path: Path) -> None:
    deleted_legacy_path = "lumina_lite/providers/" + "vis" + "ion/none.py"
    dirty_paths = [
        "README.md",
        "config/lumina-lite.example.toml",
        "lumina_lite/companion/action_executor.py",
        "lumina_lite/desktop/control_window.py",
        "lumina_lite/memory/memory_service.py",
        "lumina_lite/providers/types.py",
        deleted_legacy_path,
        "tests/test_lumina_lite_runtime.py",
        "scripts/run_lite_iteration_checks.py",
        "lumina_lite/packaging/lumina_lite.spec",
        "package.json",
        "notes/local.txt",
    ]

    groups = group_dirty_paths(dirty_paths)
    active_task = build_active_task(
        {
            "objective": "Continue",
            "failed_checks": [],
            "dirty_paths": dirty_paths,
            "evidence": ["compile: ok, exit=0"],
            "suggested_steps": [],
            "verification_commands": ["npm run iterate"],
        }
    )
    json_path, markdown_path = write_stabilization_report(active_task, output_dir=tmp_path)
    report = json.loads(json_path.read_text(encoding="utf-8"))
    markdown = markdown_path.read_text(encoding="utf-8")

    assert groups["docs"] == ["README.md"]
    assert groups["deleted_legacy"] == [deleted_legacy_path]
    assert groups["packaging"] == ["lumina_lite/packaging/lumina_lite.spec"]
    assert groups["other"] == ["notes/local.txt"]
    assert report["dirty_path_count"] == len(dirty_paths)
    assert report["active_task_digest"] == json_digest(active_task)
    assert report["source_task_digest"] == active_task["source_task_digest"]
    assert report["worktree_groups"]["companion_agent"] == ["lumina_lite/companion/action_executor.py"]
    item_groups = [item["group"] for item in report["stabilization_items"]]
    assert item_groups[:3] == ["deleted_legacy", "companion_agent", "config"]
    assert "packaging" in item_groups
    assert item_groups[-2:] == ["docs", "other"]
    companion_item = next(
        item for item in report["stabilization_items"] if item["group"] == "companion_agent"
    )
    assert companion_item["status"] == "needs_review"
    assert companion_item["path_count"] == 1
    assert "iteration automation" in companion_item["focus"]
    packaging_item = next(item for item in report["stabilization_items"] if item["group"] == "packaging")
    assert packaging_item["paths"] == ["lumina_lite/packaging/lumina_lite.spec"]
    assert "PyInstaller" in packaging_item["focus"]
    assert any("deleted legacy provider files" in item for item in report["stabilization_plan"])
    assert any("package build succeeds" in item for item in report["stabilization_plan"])
    assert "## Stabilization Plan" in markdown
    assert "## Stabilization Items" in markdown
    assert "source_task_digest" in markdown
    assert "### companion_agent" in markdown

def test_memory_service_does_not_extract_keywords_without_conversation_curator(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    message = (
        "我是独立开发者。我们这个项目追求的方向不只是强大的功能，"
        "最终目标应该是构建一个有记忆、有温度的 AI 虚拟伴侣。"
    )

    context = CompanionContext("tester", "Tester", "yexi", "session")
    memory.turns.record_completed(
        context=context,
        user_message=message,
        assistant_message="我会把这个产品方向放在前面。",
    )

    memory_page = memory.memory_items_page(
        status="",
        page=1,
        page_size=1,
    )
    assert memory_page["items"] == []
    assert memory_page["total"] == 0
    assert memory.build_memory_context_pack("虚拟伴侣").full_text() == ""

def test_package_scripts_route_to_lite_iteration_commands() -> None:
    package = json.loads(Path("package.json").read_text(encoding="utf-8"))
    scripts = package["scripts"]

    assert scripts["iterate"] == "powershell -ExecutionPolicy Bypass -File scripts/run_lite_iteration_checks.ps1"
    assert scripts["continue"] == "powershell -ExecutionPolicy Bypass -File scripts/continue_lite_iteration.ps1"
    assert scripts["status"] == "powershell -ExecutionPolicy Bypass -File scripts/iteration_status.ps1"
    assert scripts["test"] == "powershell -ExecutionPolicy Bypass -File scripts/test_lite.ps1"
    assert scripts["lint"] == "powershell -ExecutionPolicy Bypass -File scripts/lint_lite.ps1"
