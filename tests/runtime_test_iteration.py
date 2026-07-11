from __future__ import annotations

from tests.runtime_test_support import *  # noqa: F403


def test_runtime_uses_project_companion_goal_relationship_on_later_echo_turn(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        ai=AiSection(chat_connection_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    replies: list[str] = []
    assessments: list[dict[str, str]] = []

    def capture(event) -> None:
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            replies.append(str(event.payload.get("content") or ""))
        if event.type is EventType.COMPANION_TURN_ASSESSED:
            assessments.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text(
        "我们这个项目追求的方向不只是强大的功能，"
        "最终目标应该是构建一个有记忆、有温度的 AI 虚拟伴侣。"
    )
    runtime.submit_user_text("你还记得这个项目的方向吗？")

    assert "我记得我们的相处方式：" in replies[-1]
    assert "有记忆、有温度" in replies[-1]
    assert "虚拟伴侣" in replies[-1]
    assert "我会把这轮对话放回这个重点里：" in replies[-1]
    assert "用户正在把 Lumina Lite 建成有记忆、有温度的 AI 虚拟伴侣" in replies[-1]
    assert "我会按我们的相处契约：" in replies[-1]
    assert "功能服务于长期陪伴，不把用户当成工单" in replies[-1]
    assert "主动利用已记录记忆，但不要编造未记录事实" in replies[-1]

def test_runtime_runs_project_iteration_checks_and_records_result(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path / "data"),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path),
    )
    events = EventBus()
    seen: list[EventType] = []
    events.subscribe(lambda event: seen.append(event.type))
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    result = runtime.run_project_iteration_checks(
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
    assert [item.exit_code for item in result.results] == [0, 1]
    assert "iteration-ok" in result.results[0].output
    assert EventType.AGENT_TASK_FINISHED in seen
    assert "Run Lumina Lite automated iteration checks" in memory.build_context("Run")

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
    assert task["source_report_digest"] == report_digest(report)
    assert "npm run iterate" in task["verification_commands"]
    assert "Suggested Steps" in task_markdown.read_text(encoding="utf-8")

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

def test_project_iteration_checks_use_local_tools_when_user_agent_engine_is_cli(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path / "data"),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(
            mode="agent",
            engine="codex_cli",
            workspace_root=tmp_path,
            cli_executable=str(tmp_path / "codex.cmd"),
        ),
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
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    result = runtime.run_project_iteration_checks(
        checks=[
            IterationCheck(
                "local_python",
                AgentAction("run_command", {"command": ["python", "-c", "print('local-check')"]}),
            )
        ]
    )

    assert runtime.config.agent.engine == "codex_cli"
    assert runtime.available_agent_tools() == ["codex_cli"]
    assert result.ok is True
    assert result.results[0].tool == "run_command"
    assert "local-check" in result.results[0].output
    assert "999" not in result.results[0].output

def test_project_iteration_report_keeps_skipped_checks_after_failure(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path / "data"),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path),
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
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    result = runtime.run_project_iteration_checks(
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
    assert report["checks"][1]["error"] == "Skipped because an earlier iteration check failed."
    assert report["diagnosis"]["failed_checks"] == ["first_failure"]
    assert report["diagnosis"]["skipped_checks"] == ["should_be_skipped"]
    assert "### should_be_skipped" in markdown
    assert "- status: skipped" in markdown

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
        "source_report_digest": report_digest({}),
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
    assert written_active["source_task_digest"] == artifact_digest(next_task)
    assert written_active["dirty_paths"] == ["README.md"]
    assert "Read the artifact." in active_markdown.read_text(encoding="utf-8")

def test_iteration_artifact_chain_verifier_detects_tampering(tmp_path: Path) -> None:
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
        "lumina_lite/companion/turn_service.py",
        "lumina_lite/companion/agent_task_service.py",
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
                "lumina_lite/companion/project_iteration.py",
                "lumina_lite/config/models.py",
                "lumina_lite/desktop/control_window.py",
            ],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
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
                "lumina_lite/companion/project_iteration.py",
                "lumina_lite/config/models.py",
                "lumina_lite/desktop/control_window.py",
                "lumina_lite/memory/memory_service.py",
                "lumina_lite/providers/registry.py",
            ],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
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
    latest = tmp_path / "latest.json"
    next_task_path = tmp_path / "next_task.json"
    latest.write_text("{}", encoding="utf-8")
    next_task = {"source_report": str(latest), "source_report_digest": report_digest({})}
    next_task_path.write_text(json.dumps(next_task), encoding="utf-8")
    os.utime(latest, (1000, 1000))
    os.utime(next_task_path, (2000, 2000))

    fresh = inspect_next_task_freshness(next_task_path, next_task, base_dir=tmp_path)

    assert fresh["fresh"] is True
    assert fresh["issues"] == []

    os.utime(latest, (3000, 3000))
    stale = inspect_next_task_freshness(next_task_path, next_task, base_dir=tmp_path)

    assert stale["fresh"] is False
    assert "next_task_older_than_latest_report" in stale["issues"]
    assert "next_task_older_than_source_report" in stale["issues"]

def test_iteration_controller_detects_next_task_from_different_latest_report(tmp_path: Path) -> None:
    latest = tmp_path / "latest.json"
    old_report = tmp_path / "old_latest.json"
    next_task_path = tmp_path / "next_task.json"
    latest.write_text("{}", encoding="utf-8")
    old_report.write_text("{}", encoding="utf-8")
    next_task = {"source_report": str(old_report), "source_report_digest": report_digest({})}
    next_task_path.write_text(json.dumps(next_task), encoding="utf-8")
    os.utime(latest, (1000, 1000))
    os.utime(old_report, (1000, 1000))
    os.utime(next_task_path, (2000, 2000))

    freshness = inspect_next_task_freshness(next_task_path, next_task, latest_report=latest, base_dir=tmp_path)

    assert freshness["fresh"] is False
    assert "source_report_differs_from_latest" in freshness["issues"]

def test_iteration_controller_detects_source_report_digest_mismatch(tmp_path: Path) -> None:
    latest = tmp_path / "latest.json"
    next_task_path = tmp_path / "next_task.json"
    latest.write_text(json.dumps({"ok": True}), encoding="utf-8")
    next_task = {"source_report": str(latest), "source_report_digest": report_digest({"ok": False})}
    next_task_path.write_text(json.dumps(next_task), encoding="utf-8")
    os.utime(latest, (1000, 1000))
    os.utime(next_task_path, (2000, 2000))

    freshness = inspect_next_task_freshness(next_task_path, next_task, latest_report=latest, base_dir=tmp_path)

    assert freshness["fresh"] is False
    assert "source_report_digest_mismatch" in freshness["issues"]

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
    assert report["active_task_digest"] == artifact_digest(active_task)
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

def test_memory_captures_project_companion_goal_as_relationship(tmp_path: Path) -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    message = (
        "我是独立开发者。我们这个项目追求的方向不只是强大的功能，"
        "最终目标应该是构建一个有记忆、有温度的 AI 虚拟伴侣。"
    )

    captures = memory.capture_companion_turn_memory(
        user_message=message,
        assistant_message="我会把这个产品方向放在前面。",
        assessment=assess_companion_turn(message, agent_enabled=False),
    )
    pack = memory.build_memory_context_pack("虚拟伴侣")

    assert [item.category for item in captures] == ["profile", "relationship"]
    assert "独立开发者" in captures[0].content
    assert "有记忆、有温度" in captures[1].content
    assert "独立开发者" in pack.profile
    assert "有记忆、有温度" in pack.relationship
    assert "虚拟伴侣" in pack.relationship

def test_package_scripts_route_to_lite_iteration_commands() -> None:
    package = json.loads(Path("package.json").read_text(encoding="utf-8"))
    scripts = package["scripts"]

    assert scripts["iterate"] == "powershell -ExecutionPolicy Bypass -File scripts/run_lite_iteration_checks.ps1"
    assert scripts["continue"] == "powershell -ExecutionPolicy Bypass -File scripts/continue_lite_iteration.ps1"
    assert scripts["status"] == "powershell -ExecutionPolicy Bypass -File scripts/iteration_status.ps1"
    assert scripts["test"] == "python -m pytest tests/test_lumina_lite_runtime.py -q"
    assert scripts["lint"] == "powershell -ExecutionPolicy Bypass -File scripts/lint_lite.ps1"
