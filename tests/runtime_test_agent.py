from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace

import pytest

from lumina_lite.shutdown import ShutdownDeadline
from tests.runtime_test_support import *  # noqa: F403


def _shutdown_runtime(runtime, *, timeout_ms: int = 5_000) -> None:
    runtime.request_shutdown()
    report = runtime.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(timeout_ms)
    )
    assert report.ok


def _shutdown_agent_manager(manager, *, timeout_ms: int = 5_000) -> None:
    manager.request_shutdown()
    report = manager.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(timeout_ms)
    )
    assert report.ok


def test_action_executor_fails_explicitly_when_lifecycle_returns_no_token(
    tmp_path: Path,
    monkeypatch,
) -> None:
    executor = ActionExecutor(workspace_root=tmp_path)
    monkeypatch.setattr(executor, "prepare_execution", lambda: None)

    with pytest.raises(RuntimeError, match="did not provide a token"):
        executor.execute(AgentAction("list_dir", {"path": "."}))


def test_cli_monitor_fails_explicitly_when_poll_returns_no_value(
    monkeypatch,
) -> None:
    from lumina_lite.companion.agent_cli_transport import CliProcessMonitor

    monitor = object.__new__(CliProcessMonitor)
    monitor.protocol = "test protocol"
    monkeypatch.setattr(monitor, "_poll", lambda *_args, **_kwargs: None)

    with pytest.raises(RuntimeError, match="without the requested value"):
        monitor.wait_for_value(lambda: None, exit_error="missing")


def test_agent_verifier_reports_missing_internal_path_resolution(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import lumina_lite.companion.agent_verification as verification

    monkeypatch.setattr(
        verification,
        "_workspace_target",
        lambda *_args, **_kwargs: (None, ""),
    )

    error = verification.verify_requested_workspace_outcomes(
        AgentExecutionRequest(
            goal="produce output",
            task_brief={"expected_outputs": ["result.txt"]},
        ),
        workspace_root=tmp_path,
        workspace_before={},
        artifacts=(),
    )

    assert error == "结果验证失败：预期输出路径没有解析结果。"


def test_agent_verifier_observes_cancellation_before_expensive_checks(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_results import WorkspaceEvidenceInterrupted
    from lumina_lite.companion.agent_verification import (
        verify_requested_workspace_outcomes,
    )

    with pytest.raises(WorkspaceEvidenceInterrupted):
        verify_requested_workspace_outcomes(
            AgentExecutionRequest(
                goal="verify move",
                task_brief={"expected_outputs": ["moved.bin"]},
            ),
            workspace_root=tmp_path,
            workspace_before={},
            artifacts=(),
            should_stop=lambda: True,
        )


def test_action_executor_cancels_running_process_tree(tmp_path: Path) -> None:
    executor = ActionExecutor(
        workspace_root=tmp_path,
        allow_shell=True,
        default_timeout_seconds=30,
    )
    results: list[ActionResult] = []
    thread = threading.Thread(
        target=lambda: results.append(
            executor.execute(
                AgentAction(
                    "run_command",
                    {
                        "command": [
                            "python",
                            "-c",
                            "import time; print('started', flush=True); time.sleep(30)",
                        ]
                    },
                )
            )
        ),
        daemon=True,
    )
    thread.start()
    cancelled = False
    for _ in range(100):
        cancelled = executor.cancel()
        if cancelled:
            break
        time.sleep(0.02)
    thread.join(timeout=5)

    assert cancelled is True
    assert not thread.is_alive()
    assert results and results[0].error_type == "interrupted"

def test_role_affect_is_the_single_tts_style_source() -> None:
    from lumina_lite.companion.speech_pipeline import tts_style_for_affect

    assert tts_style_for_affect("sad") == "soft"
    assert tts_style_for_affect("happy") == "bright"
    assert tts_style_for_affect("thinking") == "clear"
    assert tts_style_for_affect("sleepy") == "quiet"
    assert tts_style_for_affect("neutral") == "natural"

def test_control_window_formats_persisted_agent_task_detail() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import (
        agent_capability_status_text,
        agent_cli_permission_options,
        agent_task_detail_text,
    )

    payload = {
        "goal": "创建计划文件",
        "status": "running",
        "status_label": "执行中",
        "stage_label": "Agent 正在处理",
        "elapsed_text": "0:12",
        "workspace_root": "D:/workspace",
        "cli_id": "lumina_cli",
        "permission_mode": "accept_edits",
        "plan": {
            "revision": 2,
            "steps": [
                {
                    "id": "boundary",
                    "index": 1,
                    "summary": "确认任务目标、工作区和授权边界",
                    "status": "completed",
                    "detail": "授权工作区：D:/workspace",
                },
                {
                    "id": "execution",
                    "index": 2,
                    "summary": "通过 lumina_cli 执行任务",
                    "status": "running",
                    "detail": "正在执行已确认的工作。",
                },
                {
                    "id": "verification",
                    "index": 3,
                    "summary": "核对执行结果和工作区产物",
                    "status": "pending",
                    "detail": "等待执行完成后验证。",
                },
            ],
        },
        "verification": [
            {
                "status": "passed",
                "kind": "process_exit",
                "summary": "退出码 0",
            }
        ],
        "sources": [
            {
                "label": "用户任务",
                "kind": "user_request",
                "excerpt": "创建计划文件",
            }
        ],
        "artifacts": [
            {
                "change": "created",
                "relative_path": "plans/today.txt",
            }
        ],
    }

    text = agent_task_detail_text(payload, translator("zh-CN"))

    assert "执行计划 · 第 2 版" in text
    assert "2. [执行中] 通过 lumina_cli 执行任务" in text
    assert "验证回执" in text
    assert "输入来源" in text
    assert "工作区产物" in text
    assert "plans/today.txt" in text
    assert "执行 CLI：Lumina CLI" in text
    assert "权限策略：修改前询问" in text
    assert "accept_edits" not in text
    assert agent_cli_permission_options(
        {
            "options": ["允许 (yes)", "拒绝 (no)"],
            "options_raw": [
                {"label": "允许 (yes)", "value": "yes"},
                {"label": "拒绝 (no)", "value": "no"},
            ],
        },
        translator("zh-CN"),
    ) == [("允许一次", "yes"), ("拒绝", "no")]
    assert agent_cli_permission_options(
        {},
        translator("en-US"),
    ) == [("Allow once", "yes"), ("Deny", "no")]
    capability_text = agent_capability_status_text(
        {
            "engine": "claude_code",
            "reason": "not_found",
            "command": "claude --output-format stream-json --input-format stream-json --print",
        },
        translator("zh-CN"),
    )
    assert "claude_code 当前不可用" in capability_text
    assert "没有找到对应 CLI" in capability_text
    assert "claude --output-format stream-json" in capability_text

def test_turn_envelope_parser_returns_speech_task_and_control_in_one_object() -> None:
    from lumina_lite.companion.role.contracts import (
        TASK_ACK_SPEECH,
    )
    from lumina_lite.companion.role.gate import parse_turn_envelope

    base = {
        "user_need": "action",
        "response_mode": "acknowledge",
        "speech": "好，我来整理。",
        "affect": "neutral",
        "grounding": {
            "claims": [
                {"kind": "conversation", "text": "用户要求整理记录", "source_refs": ["current_message"]}
            ],
            "uncertain_points": [],
        },
    }
    task_turn = parse_turn_envelope(
        json.dumps(
            {
                **base,
                "route": "task",
                "dialogue_act": "task_ack",
                "task": {
                    "goal": "整理会议记录",
                    "instructions": "把刚才讨论的会议记录整理成 Markdown。",
                    "relevant_context": [
                        {"source": "turn_12", "content": "标题沿用上周的格式"}
                    ],
                    "constraints": ["保留原始记录"],
                    "expected_outputs": ["meeting-notes.md"],
                    "missing_inputs": [],
                },
                "task_control": None,
            },
            ensure_ascii=False,
        ),
        evidence_ids=frozenset(),
        memory_control_ids=frozenset(),
        task_context_sources={"current_message": "整理会议记录", "turn_12": "标题沿用上周的格式"},
        runtime_ids=frozenset({"task_runtime"}),
        conversation_ids=frozenset(),
        agent_enabled=True,
        display_name="夜希",
    )
    clarify_turn = parse_turn_envelope(
        json.dumps(
            {
                **base,
                "route": "clarify",
                "dialogue_act": "clarify",
                "response_mode": "clarify",
                "speech": "文件叫什么名字，里面需要写什么内容？",
                "task": {
                    "goal": "创建用户要求的文件",
                    "instructions": "取得缺失信息后创建文件。",
                    "relevant_context": [
                        {"source": "current_message", "content": "帮我创建一个文件"}
                    ],
                    "constraints": [],
                    "expected_outputs": ["用户要求的文件"],
                    "missing_inputs": ["文件名", "文件内容"],
                },
                "task_control": None,
            },
            ensure_ascii=False,
        ),
        evidence_ids=frozenset(),
        memory_control_ids=frozenset(),
        task_context_sources={"current_message": "帮我创建一个文件"},
        runtime_ids=frozenset(),
        conversation_ids=frozenset(),
        agent_enabled=True,
        display_name="夜希",
    )
    control_turn = parse_turn_envelope(
        json.dumps(
            {
                **base,
                "route": "task_control",
                "dialogue_act": "task_control",
                "response_mode": "answer",
                "speech": "我看看它现在做到哪了。",
                "grounding": {
                    "claims": [
                        {"kind": "runtime", "text": "存在目标任务", "source_refs": ["task_runtime"]}
                    ],
                    "uncertain_points": [],
                },
                "task": None,
                "task_control": {"action": "status", "task_id": "task_123"},
            },
            ensure_ascii=False,
        ),
        evidence_ids=frozenset(),
        memory_control_ids=frozenset(),
        task_context_sources={"current_message": "查看任务状态"},
        runtime_ids=frozenset({"task_runtime"}),
        conversation_ids=frozenset(),
        agent_enabled=True,
        display_name="夜希",
    )

    assert task_turn.should_execute is True
    assert task_turn.speech == TASK_ACK_SPEECH
    assert task_turn.user_need.value == "action"
    assert task_turn.response_mode.value == "acknowledge"
    assert task_turn.task is not None
    assert task_turn.task.is_ready is True
    assert task_turn.task.relevant_context[0].source == "turn_12"
    assert "标题沿用上周的格式" in task_turn.task.to_cli_text()
    assert clarify_turn.should_execute is False
    assert clarify_turn.task is not None
    assert clarify_turn.task.is_ready is False
    assert clarify_turn.task.missing_inputs == ("文件名", "文件内容")
    assert clarify_turn.speech == "文件叫什么名字，里面需要写什么内容？"
    assert control_turn.task_control is not None
    assert control_turn.task_control.action == "status"
    assert control_turn.task_control.task_id == "task_123"


def test_external_cli_prompt_uses_task_brief_without_companion_persona(tmp_path: Path) -> None:
    from lumina_lite.companion.agent_cli_protocol import _external_cli_prompt
    from lumina_lite.companion.agent_models import AgentExecutionRequest

    prompt = _external_cli_prompt(
        AgentExecutionRequest(
            goal="整理会议记录",
            user_message="把会议记录整理成 Markdown。",
            task_brief={
                "goal": "整理会议记录",
                "instructions": "把会议记录整理成 Markdown。",
                "relevant_context": [
                    {"source": "turn_12", "content": "标题沿用上周的格式"}
                ],
            },
        ),
        workspace_root=tmp_path,
        permission_mode="accept_edits",
        allow_shell=True,
    )

    assert "Structured task brief:" in prompt
    assert "标题沿用上周的格式" in prompt
    assert "Lumina context:" not in prompt
    assert "判断一个真实的你在当前情境下最自然会说什么" not in prompt
    assert "双方关系" not in prompt
    assert "response_strategy" not in prompt
    assert "relationship_observation" not in prompt
    assert "character_state" not in prompt
    assert "role_scene" not in prompt
    assert "Run commands from the authorized workspace" in prompt
    assert '"status":"completed|failed"' in prompt

def test_settings_dialog_agent_cli_default_executable_hint(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import lumina_lite.config.lumina_cli_runtime as cli_runtime
    from lumina_lite.companion.agent_cli_protocol import _codex_app_server_command, _grok_acp_command
    from lumina_lite.config.cli_catalog import cli_definitions, get_cli_definition

    monkeypatch.delenv("LUMINA_LITE_CLI_EXECUTABLE", raising=False)
    monkeypatch.delenv("LUMINA_CLI_DEV_ROOT", raising=False)
    monkeypatch.setattr(
        cli_runtime,
        "application_root",
        lambda: tmp_path / "isolated-app",
    )

    claude_default = default_agent_cli_argv("claude_code")
    codex_default = default_agent_cli_argv("codex_cli")
    grok_default = default_agent_cli_argv("grok_build")
    assert claude_default[0] == "claude"
    assert {
        "--verbose",
        "--safe-mode",
        "--no-session-persistence",
        "--disable-slash-commands",
    } <= set(claude_default)
    assert codex_default[0] == "codex"
    assert codex_default[1:] == ("app-server", "--stdio")
    assert grok_default == ("grok", "agent", "stdio")
    assert default_agent_cli_argv("lumina_cli") == ()
    assert {item.cli_id for item in cli_definitions()} == {
        "lumina_cli",
        "claude_code",
        "codex_cli",
        "grok_build",
    }
    assert get_cli_definition("codex_cli").executable == "codex"
    assert get_cli_definition("lumina_cli").bundled is True
    for cli_id in ("lumina_cli", "claude_code", "codex_cli", "grok_build"):
        definition = get_cli_definition(cli_id)
        assert definition is not None
        assert [item.mode for item in definition.permission_modes] == ["plan", "accept_edits", "auto"]
    grok_command = _grok_acp_command(
        ["grok", "--always-approve", "--cwd", "D:/outside"],
        CliProviderConfig(model="grok-4.5"),
        permission_mode="accept_edits",
    )
    assert grok_command == [
        "grok",
        "--no-auto-update",
        "--no-subagents",
        "--no-memory",
        "--disable-web-search",
        "--tools",
        "Read,Edit,Write,Glob,Grep,LS",
        "--deny",
        "Bash(*)",
        "--deny",
        "MCPTool(*)",
        "--permission-mode",
        "default",
        "--model",
        "grok-4.5",
        "agent",
        "stdio",
    ]
    command = _codex_app_server_command(
        ["codex", "exec", "-"],
        CliProviderConfig(base_url="https://agent.example/v1", model="gpt-task"),
    )
    assert command[1:3] == ["app-server", "--stdio"]
    assert 'model_provider="lumina_execution"' in command
    assert 'model_providers.lumina_execution.wire_api="responses"' in command
    windows_command = _codex_app_server_command(
        [r"D:\Tools\codex.cmd", "exec", "-"],
        CliProviderConfig(model="gpt-task"),
    )
    assert windows_command[1:3] == ["app-server", "--stdio"]
    command_with_other_config = _codex_app_server_command(
        ["codex", "exec", "-c", "sandbox_mode=\"workspace-write\"", "-"],
        CliProviderConfig(base_url="https://agent.example/v1", model="gpt-task"),
    )
    assert "sandbox_mode=\"workspace-write\"" not in command_with_other_config
    assert command_with_other_config[1:3] == ["app-server", "--stdio"]
    assert 'model_provider="lumina_execution"' in command_with_other_config


def test_cli_catalog_discovers_custom_npm_prefix_without_process_path(tmp_path: Path, monkeypatch) -> None:
    from lumina_lite.config.cli_catalog import get_cli_definition, resolve_cli_executable

    prefix = tmp_path / "npm-global"
    prefix.mkdir()
    executable = prefix / ("codex.CMD" if os.name == "nt" else "codex")
    executable.write_text("@echo off\n" if os.name == "nt" else "#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("NPM_CONFIG_PREFIX", str(prefix))
    monkeypatch.setattr(
        "lumina_lite.config.cli_catalog.find_external_executable",
        lambda _name: None,
    )

    definition = get_cli_definition("codex_cli")
    assert definition is not None
    assert Path(resolve_cli_executable(definition)) == executable


@pytest.mark.skipif(os.name != "nt", reason="Windows cmd.exe contract")
def test_windows_batch_launch_preserves_special_paths_and_arguments(
    tmp_path: Path,
) -> None:
    from lumina_lite.subprocess_environment import (
        platform_process_command,
        run_external_process,
    )

    probe_root = tmp_path / "batch path with & metachar"
    probe_root.mkdir()
    writer = probe_root / "writer.py"
    writer.write_text(
        "import json, pathlib, sys\n"
        "pathlib.Path(sys.argv[1]).write_text("
        "json.dumps(sys.argv[2:]), encoding='utf-8')\n",
        encoding="utf-8",
    )
    script = probe_root / "harmless & probe.cmd"
    script.write_text(
        f'@echo off\r\n"{sys.executable}" "{writer}" %*\r\n',
        encoding="utf-8",
    )
    output = probe_root / "result.json"
    injected = probe_root / "injected.txt"
    expected = [
        "space value",
        "amp&value",
        "pipe|value",
        "caret^value",
        "paren(value)",
        "percent%PATH%value",
        "bang!value",
        'quote"value',
        f"safe&echo injected>{injected}",
    ]

    completed = run_external_process(
        platform_process_command([str(script), str(output), *expected]),
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert json.loads(output.read_text(encoding="utf-8")) == expected
    assert injected.exists() is False


def test_agent_cli_fixed_argv_injects_model_provider_and_permission_modes() -> None:
    from lumina_lite.companion.agent_cli_protocol import _augment_claude_command, _codex_app_server_command

    claude_command = _augment_claude_command(
        [
            "claude",
            "--print",
            "--permission-mode",
            "bypassPermissions",
            "--allowedTools=Write,Bash",
            "--dangerously-skip-permissions",
        ],
        CliProviderConfig(model="claude-sonnet", effort_level="high"),
        permission_mode="accept_edits",
        allow_shell=True,
        session_id="00000000-0000-0000-0000-000000000001",
    )

    assert claude_command[0] == "claude"
    assert "--session-id" in claude_command
    assert "00000000-0000-0000-0000-000000000001" in claude_command
    assert claude_command[claude_command.index("--model") + 1] == "claude-sonnet"
    assert claude_command[claude_command.index("--permission-mode") + 1] == "manual"
    assert claude_command[claude_command.index("--permission-prompt-tool") + 1] == "stdio"
    assert {"Edit", "Write", "Bash"} <= set(
        claude_command[claude_command.index("--tools") + 1].split(",")
    )
    assert "Write" not in claude_command[claude_command.index("--allowedTools") + 1]
    assert "Bash" not in claude_command[claude_command.index("--allowedTools") + 1]
    assert "--dangerously-skip-permissions" not in claude_command
    assert {
        "--verbose",
        "--safe-mode",
        "--no-session-persistence",
        "--disable-slash-commands",
    } <= set(claude_command)
    assert "--settings" not in claude_command

    codex_command = _codex_app_server_command(
        [
            "codex",
            "exec",
            "--sandbox",
            "danger-full-access",
            "--ask-for-approval=never",
            "--dangerously-bypass-approvals-and-sandbox",
            "-c",
            'sandbox_mode="danger-full-access"',
            "-",
        ],
        CliProviderConfig(base_url="https://agent.example/v1", model="gpt-task"),
    )

    assert codex_command[1:3] == ["app-server", "--stdio"]
    assert "danger-full-access" not in codex_command
    assert "--dangerously-bypass-approvals-and-sandbox" not in codex_command
    assert not any("sandbox_mode" in part for part in codex_command)
    assert 'model_provider="lumina_execution"' in codex_command


def test_product_runtime_disables_shell_without_native_workspace_sandbox(tmp_path: Path) -> None:
    from lumina_lite.companion.runtime_service_graph import build_agent_runtime

    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(
            cli_id="claude_code",
            mode="agent",
            workspace_root=tmp_path / "workspace",
            permission_mode="accept_edits",
        ),
    )

    runtime = build_agent_runtime(config, EventBus())
    command = runtime._backend._command()
    tools = set(command[command.index("--tools") + 1].split(","))

    assert runtime.shell_enabled is False
    assert {"Read", "Grep", "Glob", "LS", "Edit", "Write"} <= tools
    assert "Bash" not in tools


def test_product_runtime_only_enables_shell_for_registered_workspace_sandbox(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.runtime_service_graph import build_agent_runtime

    def runtime_for(cli_id: str) -> AgentRuntimeService:
        config = AppConfig(
            app=AppSection(data_dir=tmp_path),
            desktop=DesktopSection(),
            companion=CompanionSection(user_name="Tester"),
            memory=MemorySection(path=tmp_path / "memory"),
            audio=AudioSection(),
            providers=ProvidersSection(stt="none", tts="none"),
            agent=AgentSection(
                cli_id=cli_id,
                mode="agent",
                workspace_root=tmp_path / "workspace",
                permission_mode="auto",
            ),
        )
        return build_agent_runtime(config, EventBus())

    assert runtime_for("lumina_cli").shell_enabled is True
    assert runtime_for("claude_code").shell_enabled is False
    assert runtime_for("grok_build").shell_enabled is False
    assert runtime_for("codex_cli").shell_enabled is True


def test_agent_cli_log_display_redacts_inline_secrets_without_hiding_arguments() -> None:
    from lumina_lite.companion.agent_cli_protocol import _redact_command_display

    displayed = _redact_command_display(
        ["claude", "--model", "deepseek-v4-pro", "api_key=secret-value"]
    )

    assert displayed == ["claude", "--model", "deepseek-v4-pro", "api_key=[redacted]"]


def test_permission_mode_catalog_uses_cli_specific_labels_and_shared_values() -> None:
    from lumina_lite.config.cli_catalog import permission_mode_options

    lumina = permission_mode_options("lumina_cli")
    claude = permission_mode_options("claude_code")
    codex = permission_mode_options("codex_cli")

    assert [item["value"] for item in lumina] == ["plan", "accept_edits", "auto"]
    assert [item["value"] for item in claude] == ["plan", "accept_edits", "auto"]
    assert [item["value"] for item in codex] == ["plan", "accept_edits", "auto"]
    assert "只读" in lumina[0]["label"]
    assert "交互批准" in claude[1]["label"]
    assert "Workspace write" in codex[1]["label"]


def test_agent_cli_argv_is_rebuilt_from_executable_and_typed_config_only() -> None:
    from lumina_lite.companion.agent_cli_protocol import _augment_claude_command, _codex_app_server_command

    outside = "D:/outside"
    claude = _augment_claude_command(
        [
            "claude",
            "--add-dir",
            outside,
            f"--debug-file={outside}/debug.log",
            "--file",
            "file_123:../../escape.txt",
            "--plugin-dir",
            outside,
            "--worktree=escape",
            "--settings",
            '{"permissions":{"allow":["Bash"]}}',
            "--mcp-config=outside.json",
            "--tools",
            "Bash,Edit,Write",
            "--permission-mode=bypassPermissions",
            "--allow-dangerously-skip-permissions",
            "--future-unknown-escape=1",
        ],
        CliProviderConfig(model="typed-claude"),
        permission_mode="plan",
        session_id="00000000-0000-0000-0000-000000000002",
    )
    codex = _codex_app_server_command(
        [
            "codex",
            "exec",
            "-C",
            outside,
            f"--cd={outside}",
            "--add-dir",
            outside,
            "-o",
            f"{outside}/last.txt",
            f"--output-last-message={outside}/other.txt",
            "-poutside-profile",
            "--config",
            "sandbox_permissions=['disk-full-read-access']",
            "-capproval_policy='never'",
            "--dangerously-bypass-hook-trust",
            "--future-unknown-escape=1",
            "-",
        ],
        CliProviderConfig(model="typed-codex"),
    )

    assert claude[0] == "claude"
    assert codex[0] == "codex"
    assert outside not in " ".join(claude)
    assert outside not in " ".join(codex)
    assert not any("future-unknown" in part for part in (*claude, *codex))
    assert claude[claude.index("--model") + 1] == "typed-claude"
    assert claude[claude.index("--permission-mode") + 1] == "plan"
    assert claude[claude.index("--tools") + 1] == "Read,Grep,Glob,LS"
    assert codex[1:3] == ["app-server", "--stdio"]

def test_runtime_slash_commands_update_agent_control_plane(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(
            workspace_root=tmp_path,
            mode="chat",
            cli_id="codex_cli",
            auth_mode="account",
        ),
    )
    events = EventBus()
    replies: list[str] = []
    system_notifications: list[str] = []
    events.subscribe(
        lambda event: (
            replies.append(str(event.payload.get("content") or ""))
            if event.type is EventType.ASSISTANT_MESSAGE_FINISHED
            else system_notifications.append(str(event.payload.get("content") or ""))
            if event.type is EventType.SYSTEM_NOTIFICATION
            else None
        )
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=MemoryService(
                store=MarkdownMemoryStore(tmp_path / "memory"),
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("/agent")
    runtime.submit_user_text("/permission edit")
    runtime.submit_user_text("/permission auto")

    assert runtime.config.agent.mode == "agent"
    assert runtime.config.agent.permission_mode == "auto"
    assert replies == []
    assert any("已切到任务模式" in reply for reply in system_notifications)
    assert any("权限模式已切到 允许编辑" in reply for reply in system_notifications)
    assert any("权限模式已切到 工作区内自动执行" in reply for reply in system_notifications)


def test_runtime_permission_command_updates_lumina_and_claude_policy(
    tmp_path: Path,
) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path, mode="agent", permission_mode="plan"),
    )
    events = EventBus()
    replies: list[str] = []
    events.subscribe(
        lambda event: replies.append(str(event.payload.get("content") or ""))
        if event.type is EventType.SYSTEM_NOTIFICATION
        else None
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=MemoryService(
                store=MarkdownMemoryStore(tmp_path / "memory"),
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )

    try:
        runtime.submit_user_text("/permission edit")
        assert runtime.config.agent.permission_mode == "accept_edits"
        assert "允许编辑" in replies[-1]

        runtime.update_agent_settings(
            cli_id="claude_code",
            auth_mode="api",
            permission_mode="plan",
        )
        runtime.submit_user_text("/permission edit")

        assert runtime.config.agent.permission_mode == "accept_edits"
        assert "允许编辑" in replies[-1]
    finally:
        _shutdown_runtime(runtime)


def test_user_agent_commands_use_model_routing_without_restoring_local_command_parser() -> None:
    from lumina_lite.companion import agent_control
    from lumina_lite.companion.agent_control import runtime_command_help_text

    assert not hasattr(agent_control, "agent_operation_from_message")
    help_text = runtime_command_help_text()
    assert "/run" not in help_text
    assert "/permission plan|edit|auto" in help_text

def test_runtime_setup_snapshot_does_not_create_agent_workspace_in_chat_mode(tmp_path: Path) -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import setup_check_text

    workspace = tmp_path / "missing-workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        agent=AgentSection(workspace_root=workspace, mode="chat"),
    )
    events = EventBus()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=MemoryService(
                store=MarkdownMemoryStore(tmp_path / "memory"),
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )

    snapshot = runtime.setup_snapshot()

    assert not workspace.exists()
    assert snapshot["workspace_exists"] is False
    assert snapshot["workspace_required"] is False
    assert snapshot["tools"] == {}
    assert setup_check_text(snapshot, translator("zh-CN")) == ""

    runtime.update_agent_settings(
        mode="agent",
        cli_id="codex_cli",
        auth_mode="account",
    )
    agent_snapshot = runtime.setup_snapshot()

    assert agent_snapshot["workspace_required"] is True
    assert workspace.exists() is False
    assert set(agent_snapshot["tools"]) == {"codex"}
    assert isinstance(agent_snapshot["tools"]["codex"]["available"], bool)
    assert agent_snapshot["execution"]["required"] is True
    assert agent_snapshot["execution"]["configured"] is True


def test_agent_execution_creates_authorized_workspace_only_when_task_runs(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_execution_service import AgentExecutionService

    workspace = tmp_path / "explicit-task-workspace"
    cli_observed_workspace = threading.Event()

    def run_cli(
        _request: AgentExecutionRequest,
        _execution_token: int,
    ) -> ActionResult:
        assert workspace.is_dir()
        cli_observed_workspace.set()
        return ActionResult(tool="test_cli", ok=True, summary="done")

    service = AgentExecutionService(
        engine="test_cli",
        events=EventBus(),
        workspace_root=workspace,
        run_cli=run_cli,
        execution_cancelled=lambda _token: False,
        plan_payload=lambda _request, _summary, _task_id: {},
    )

    assert workspace.exists() is False
    result = service.run(
        AgentExecutionRequest(goal="explicit task"),
        summary="explicit task",
        task_id="task_create_workspace",
        execution_token=1,
    )

    assert result.ok is True
    assert cli_observed_workspace.is_set()
    assert workspace.is_dir()

def test_control_window_formats_agent_decisions_in_turn_state_history() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import turn_state_history_detail_text

    tr = translator("zh-CN")
    history = [
        {
            "user_message": "你觉得我今天这个想法怎么样？",
            "role_turn": {"route": "conversation", "dialogue_act": "respond"},
            "agent_decisions": [
                {
                    "source": "chat_model",
                    "mode": "chat",
                    "action_count": 0,
                    "tools": [],
                }
            ],
        },
        {
            "user_message": "在工作区新建计划文件。",
            "role_turn": {"route": "task", "dialogue_act": "task_ack"},
            "agent_decisions": [
                {
                    "source": "chat_model",
                    "mode": "task",
                    "goal": "创建计划文件",
                    "action_count": 1,
                    "tools": [],
                }
            ],
        },
        {
            "user_message": "帮我执行一下。",
            "role_turn": {"route": "clarify", "dialogue_act": "clarify"},
            "agent_decisions": [
                {
                    "source": "chat_model",
                    "mode": "clarify",
                    "failure_type": "turn_envelope_validation_failed",
                    "raw_preview": "这不是 JSON",
                    "action_count": 0,
                    "tools": [],
                }
            ],
        },
    ]

    text = turn_state_history_detail_text(history, tr)

    assert "Agent 决策" in text
    assert "来源: chat_model" in text
    assert "目标: 创建计划文件" in text
    assert "动作数量：1" in text
    assert "模式: clarify" in text
    assert "失败类型: turn_envelope_validation_failed" in text
    assert "原始输出预览: 这不是 JSON" in text

def test_settings_copy_explains_memory_and_agent_boundaries_plainly() -> None:
    from lumina_lite.desktop.i18n import translator

    tr = translator("zh-CN")

    assert "管理角色记住的内容" in tr.t("settings.memory_boundary.detail")
    assert "确认后生效" in tr.t("settings.memory_boundary.detail")
    assert "陪伴模式只聊天，不会读写本地文件" in tr.t("settings.behavior.detail")
    assert "只有明确任务才会调用执行 CLI" in tr.t("settings.behavior.detail")
    assert "授权文件夹" in tr.t("settings.agent_boundary.detail")
    assert "聊天模型结合人设和上下文判断" in tr.t("settings.agent_boundary.detail")
    assert tr.t("settings.config_recovery") == "配置恢复"
    assert tr.t("settings.open_config_location") == "打开配置位置"

def test_agent_result_role_facts_are_bounded_and_fallback_keeps_concrete_failure() -> None:
    from lumina_lite.companion.agent_control import format_agent_companion_fallback
    from lumina_lite.companion.task_brief import TaskBrief
    from lumina_lite.companion.turn_support import (
        build_task_result_display_summary,
        task_result_role_facts,
    )

    result = AgentTaskResult(
        goal="写入越界文件",
        results=[
            ActionResult(
                tool="claude_code",
                ok=False,
                error="Path escapes agent workspace: " + "x" * 1600,
                error_type="workspace_boundary",
            )
        ],
    )

    task_brief = TaskBrief(
        goal="写入越界文件",
        instructions="尝试写入授权工作区外的文件。",
    )
    facts = task_result_role_facts(
        build_task_result_display_summary(result, task_brief),
    )
    fallback = format_agent_companion_fallback(result)

    assert facts["task"]["ok"] is False
    assert facts["task"]["request"]["instructions"] == "尝试写入授权工作区外的文件。"
    assert str(facts["result_1"]["error"]).startswith("Path escapes agent workspace")
    assert len(str(facts["result_1"]["error"])) <= 1601
    assert fallback.startswith("这次没有完成。原因：超出授权文件夹。详情：目标路径不在授权文件夹内：")
    assert "Path escapes agent workspace" not in fallback
    assert len(fallback) <= 650
    success_fallback = format_agent_companion_fallback(
        AgentTaskResult(
            goal="创建 message_to_you.txt",
            results=[ActionResult(tool="claude_code", ok=True, output="done")],
        )
    )
    assert success_fallback == "已经处理好了。"
    assert "message_to_you.txt" not in success_fallback


def test_agent_artifact_links_are_appended_once_with_absolute_path(tmp_path: Path) -> None:
    from lumina_lite.companion.agent_control import append_agent_artifact_links
    from lumina_lite.companion.task_brief import TaskBrief
    from lumina_lite.companion.turn_support import (
        build_task_result_display_summary,
    )

    target = tmp_path / "我爱你.txt"
    result = AgentTaskResult(
        goal="创建文件",
        results=[ActionResult(tool="claude_code", ok=True, output="done")],
        artifacts=(
            AgentArtifact(path=str(target), relative_path=target.name, change="created"),
        ),
    )

    reply = append_agent_artifact_links(
        "放好啦。",
        build_task_result_display_summary(
            result,
            TaskBrief(goal="创建文件", instructions="创建文件"),
        ),
    )

    assert reply.count(str(target)) == 1
    assert reply.count("lumina-folder://open?path=") == 1
    assert "点击打开所在文件夹" in reply


def test_large_agent_result_uses_one_bounded_summary_for_history_and_chat(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.task_brief import TaskBrief

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        ai=AiSection(chat_profile_id="builtin:echo"),
            agent=AgentSection(
                mode="agent",
                cli_id="codex_cli",
                workspace_root=workspace,
                permission_mode="accept_edits",
        ),
    )
    events = EventBus()
    finished_payloads: list[dict[str, object]] = []
    events.subscribe(
        lambda event: finished_payloads.append(dict(event.payload))
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED
        and event.payload.get("phase") == "task_result"
        else None
    )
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
    results = [
        ActionResult(
            tool=f"tool_{index}",
            ok=index != 0,
            summary=f"summary_{index}",
            output=f"output_{index}_" + "x" * 3_000,
            error=(
                "first failure " + "y" * 3_000
                if index == 0
                else ""
            ),
            error_type="task_failed" if index == 0 else "",
            verification_checks=tuple(
                {
                    "name": f"check_{index}_{check}",
                    "status": "passed",
                    "detail": "z" * 1_000,
                }
                for check in range(10)
            ),
        )
        for index in range(30)
    ]
    artifacts = tuple(
        AgentArtifact(
            path=str(workspace / f"artifact_{index:02d}.txt"),
            relative_path=f"artifact_{index:02d}.txt",
            change="created",
        )
        for index in range(60)
    )

    def run_agent(request, *, execution_token):
        del execution_token
        return AgentTaskResult(
            task_id=request.task_id,
            goal=request.goal,
            results=results,
            artifacts=artifacts,
        )

    runtime._services.agent_runtime.run = run_agent  # type: ignore[method-assign]
    try:
        task_id = runtime._background_agent.enqueue(
            user_message="执行一个会产生大量结果的任务。",
            task_brief=TaskBrief(
                goal="生成大量结果",
                instructions="生成大量结果以验证展示边界。",
            ),
        )
        assert runtime._background_agent.wait_for_idle(5)
        assert finished_payloads

        task_turn = next(
            turn
            for turn in memory.list_recent_turns(5)
            if turn.get("role_dialogue_act") == "task_result"
        )
        persisted = task_turn["task_result"]
        assert len(persisted["results"]) == 8
        assert len(persisted["artifacts"]) == 20
        assert sum(
            len(result["verification_checks"])
            for result in persisted["results"]
        ) == 24
        assert persisted["omitted_count"] == {
            "results": 22,
            "artifacts": 40,
            "verification_checks": 276,
            "request_items": 0,
        }
        assert len(json.dumps(persisted, ensure_ascii=False)) < 100_000

        ui_payload = finished_payloads[-1]
        assert len(ui_payload["artifacts"]) == 20
        assert ui_payload["omitted_count"] == persisted["omitted_count"]
        assert str(ui_payload["content"]).count(
            "lumina-folder://open?path="
        ) == 20
        assert "22项执行结果" in str(ui_payload["content"])
        assert "40个文件变更" in str(ui_payload["content"])
        assert "276项验证检查" in str(ui_payload["content"])

        task_summary = next(
            item
            for item in runtime.agent_task_history(page_size=10)["items"]
            if item["task_id"] == task_id
        )
        assert "artifacts" not in task_summary
        full_task = runtime.agent_task_detail(task_id)
        assert full_task is not None
        assert len(full_task["artifacts"]) == 60
        assert "summary_29" in str(full_task["result_summary"])
    finally:
        _shutdown_runtime(runtime)


def test_agent_artifact_evidence_records_hashes_and_deleted_files(tmp_path: Path) -> None:
    from lumina_lite.companion.agent_results import (
        capture_workspace_evidence,
        workspace_artifacts_since,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    modified = workspace / "modified.txt"
    modified.write_text("before", encoding="utf-8")
    deleted = workspace / "deleted.txt"
    deleted.write_text("delete me", encoding="utf-8")
    before = capture_workspace_evidence(
        workspace,
        evidence_paths=("modified.txt", "deleted.txt"),
    )

    modified.write_text("after!", encoding="utf-8")
    deleted.unlink()
    created = workspace / "created.txt"
    created.write_text("new", encoding="utf-8")

    artifacts = {item.relative_path: item for item in workspace_artifacts_since(workspace, before)}

    assert set(artifacts) == {"created.txt", "deleted.txt", "modified.txt"}
    assert artifacts["created.txt"].change == "created"
    assert artifacts["created.txt"].after_sha256
    assert artifacts["created.txt"].before_sha256 == ""
    assert artifacts["modified.txt"].change == "modified"
    assert artifacts["modified.txt"].before_sha256 != artifacts["modified.txt"].after_sha256
    assert artifacts["deleted.txt"].change == "deleted"
    assert artifacts["deleted.txt"].before_sha256
    assert artifacts["deleted.txt"].after_sha256 == ""


def test_git_workspace_evidence_hashes_only_dirty_or_changed_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    import lumina_lite.companion.agent_results as agent_results_module
    from lumina_lite.companion.agent_execution_service import AgentExecutionService

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q", str(workspace)], check=True)
    subprocess.run(
        ["git", "-C", str(workspace), "config", "user.email", "test@example.com"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(workspace), "config", "user.name", "Lumina Test"],
        check=True,
    )
    for index in range(800):
        (workspace / f"unchanged-{index:04d}.txt").write_text(
            f"stable-{index:04d}",
            encoding="utf-8",
        )
    target = workspace / "target.txt"
    target.write_text("aaaa", encoding="utf-8")
    preexisting_dirty = workspace / "preexisting-dirty.txt"
    preexisting_dirty.write_text("xxxx", encoding="utf-8")
    subprocess.run(["git", "-C", str(workspace), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(workspace), "commit", "-qm", "baseline"],
        check=True,
    )
    target.write_text("bbbb", encoding="utf-8")
    preexisting_dirty.write_text("yyyy", encoding="utf-8")

    hash_calls: list[str] = []
    original_file_sha256 = agent_results_module.file_sha256

    def counted_file_sha256(path: Path, *, should_stop=None) -> str:
        hash_calls.append(path.name)
        return original_file_sha256(path, should_stop=should_stop)

    monkeypatch.setattr(
        agent_results_module,
        "file_sha256",
        counted_file_sha256,
    )
    cli_started = threading.Event()

    def run_cli(
        _request: AgentExecutionRequest,
        _execution_token: int,
    ) -> ActionResult:
        cli_started.set()
        target.write_text("cccc", encoding="utf-8")
        return ActionResult(
            tool="test_cli",
            ok=True,
            summary="updated target",
            verification_checks=(
                {"name": "target content", "status": "passed"},
            ),
        )

    service = AgentExecutionService(
        engine="test_cli",
        events=EventBus(),
        workspace_root=workspace,
        run_cli=run_cli,
        execution_cancelled=lambda _token: False,
        plan_payload=lambda _request, _summary, _task_id: {},
    )
    result = service.run(
        AgentExecutionRequest(
            goal="update target",
            task_brief={"expected_outputs": ["target.txt"]},
        ),
        summary="update target",
        task_id="task_git_evidence",
        execution_token=1,
    )

    assert cli_started.is_set()
    assert result.ok is True
    assert [artifact.relative_path for artifact in result.artifacts] == [
        "target.txt"
    ]
    assert result.artifacts[0].before_sha256
    assert result.artifacts[0].after_sha256
    assert result.artifacts[0].before_sha256 != result.artifacts[0].after_sha256
    assert len(hash_calls) == 4
    assert set(hash_calls) == {"target.txt", "preexisting-dirty.txt"}


def test_git_workspace_evidence_streams_large_tracked_blob_without_truncation(
    tmp_path: Path,
) -> None:
    import hashlib

    from lumina_lite.companion.agent_results import (
        capture_workspace_evidence,
        workspace_artifacts_since,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q", str(workspace)], check=True)
    subprocess.run(
        ["git", "-C", str(workspace), "config", "user.email", "test@example.com"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(workspace), "config", "user.name", "Lumina Test"],
        check=True,
    )
    target = workspace / "large.bin"
    original = b"a" * 2_500_000
    target.write_bytes(original)
    subprocess.run(["git", "-C", str(workspace), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(workspace), "commit", "-qm", "baseline"],
        check=True,
    )

    before = capture_workspace_evidence(workspace)
    target.write_bytes(b"b" * len(original))
    artifacts = workspace_artifacts_since(workspace, before)

    assert len(artifacts) == 1
    artifact = artifacts[0]
    assert artifact.relative_path == "large.bin"
    assert artifact.before_size == len(original)
    assert artifact.before_sha256 == hashlib.sha256(original).hexdigest()
    assert artifact.after_size == len(original)
    assert artifact.after_sha256 == hashlib.sha256(b"b" * len(original)).hexdigest()


def test_workspace_scan_cancellation_finishes_before_cli_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lumina_lite.companion.agent_results as agent_results_module
    from lumina_lite.companion.agent_execution_service import AgentExecutionService

    workspace = tmp_path / "non-git-workspace"
    workspace.mkdir()
    for index in range(100):
        (workspace / f"file-{index:03d}.txt").write_text(
            "scan me",
            encoding="utf-8",
        )
    cancelled = threading.Event()
    scan_started = threading.Event()
    cli_started = threading.Event()
    original_read = agent_results_module._read_file_evidence

    def slow_read(*args, **kwargs):
        scan_started.set()
        time.sleep(0.02)
        return original_read(*args, **kwargs)

    monkeypatch.setattr(
        agent_results_module,
        "_read_file_evidence",
        slow_read,
    )
    service = AgentExecutionService(
        engine="test_cli",
        events=EventBus(),
        workspace_root=workspace,
        run_cli=lambda _request, _token: (
            cli_started.set()
            or ActionResult(tool="test_cli", ok=True)
        ),
        execution_cancelled=lambda _token: cancelled.is_set(),
        plan_payload=lambda _request, _summary, _task_id: {},
    )
    holder: list[AgentTaskResult] = []
    worker = threading.Thread(
        target=lambda: holder.append(
            service.run(
                AgentExecutionRequest(goal="scan then run"),
                summary="scan then run",
                task_id="task_cancel_scan",
                execution_token=1,
            )
        )
    )
    worker.start()
    assert scan_started.wait(1)
    cancelled.set()
    worker.join(timeout=1)

    assert not worker.is_alive()
    assert cli_started.is_set() is False
    assert len(holder) == 1
    assert holder[0].interrupted is True


def test_action_executor_classifies_packaging_config_and_provider_command_failures() -> None:
    from lumina_lite.companion.action_executor import _classify_command_failure

    assert _classify_command_failure(
        ["powershell", "-File", "scripts/build_lite.ps1"],
        "PyInstaller build failed: missing hook",
    ) == "packaging_failed"
    assert _classify_command_failure(
        ["python", "-m", "lumina_lite.main"],
        "config file not found: config/lumina-lite.toml",
    ) == "config_missing"
    assert _classify_command_failure(
        ["python", "-m", "lumina_lite.main"],
        "LLM provider unavailable: missing API key",
    ) == "provider_unavailable"


def test_runtime_rejects_empty_agent_task(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path),
    )
    events = EventBus()
    seen: list[EventType] = []
    started_payloads: list[dict[str, object]] = []
    plan_payloads: list[dict[str, object]] = []
    finished_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type is EventType.AGENT_TASK_STARTED:
            started_payloads.append(event.payload)
        if event.type is EventType.AGENT_TASK_PLAN_CREATED:
            plan_payloads.append(event.payload)
        if event.type is EventType.AGENT_TASK_FINISHED:
            finished_payloads.append(event.payload)

    events.subscribe(capture)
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

    assert not hasattr(runtime, "run_agent_task")
    result = runtime._services.agent_runtime.run(AgentExecutionRequest(goal="空任务"))

    assert result.ok is False
    assert result.results[0].tool == "lumina_cli"
    assert result.results[0].error_type == "config_missing"
    assert "Lumina CLI execution connection is incomplete" in result.results[0].error
    assert not {
        EventType.AGENT_TASK_STARTED,
        EventType.AGENT_TASK_PLAN_CREATED,
        EventType.AGENT_STEP_STARTED,
        EventType.AGENT_TASK_FINISHED,
    }.intersection(seen)
    assert started_payloads == []
    assert plan_payloads == []
    assert finished_payloads == []
    assert memory.build_memory_context_pack("空任务").full_text() == ""
    empty_page = memory.memory_items_page(
        status="",
        page=1,
        page_size=1,
    )
    assert empty_page["items"] == []
    assert empty_page["total"] == 0

def test_agent_runtime_can_execute_third_party_cli_backend(tmp_path: Path) -> None:
    events = EventBus()
    seen: list[EventType] = []
    events.subscribe(lambda event: seen.append(event.type))
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    agent_runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    override_test_cli_process(
        agent_runtime,
        [
            sys.executable,
            "-c",
            "from pathlib import Path; import json, sys; data=sys.stdin.read(); Path('created.txt').write_text('done', encoding='utf-8'); summary='CLI saw goal=' + data.split('Goal: ', 1)[1].splitlines()[0]; outcome={'status':'completed','summary':summary,'checks':[{'kind':'path_exists','path':'created.txt'}]}; print(json.dumps({'type':'result','subtype':'success','result':json.dumps(outcome)}))",
        ],
    )

    result = agent_runtime.run(
        AgentExecutionRequest(
            goal="检查 CLI adapter",
            user_message="请通过第三方 CLI 执行",
        )
    )

    assert agent_runtime.engine == "claude_code"
    assert agent_runtime.available_tools() == ["claude_code"]
    assert result.ok is True
    assert result.results[0].tool == "claude_code"
    assert "CLI saw goal=检查 CLI adapter" in result.results[0].output
    assert [(item.relative_path, item.change) for item in result.artifacts] == [
        ("created.txt", "created")
    ]
    assert Path(result.artifacts[0].path).read_text(encoding="utf-8") == "done"
    assert EventType.AGENT_TASK_STARTED in seen
    assert EventType.AGENT_TASK_PLAN_CREATED in seen
    assert EventType.AGENT_STEP_STARTED in seen
    assert EventType.AGENT_STEP_FINISHED in seen
    assert EventType.AGENT_TASK_FINISHED in seen
    assert memory.build_memory_context_pack("CLI").full_text() == ""


def test_runtime_rejects_unchanged_preexisting_expected_output(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "result.txt"
    target.write_text("old", encoding="utf-8")
    script = tmp_path / "fake_unchanged_output.py"
    script.write_text(
        "import json,sys\n"
        "sys.stdin.read()\n"
        "outcome={'status':'completed','summary':'done','checks':[{'kind':'path_exists','path':'result.txt'}]}\n"
        "print(json.dumps({'type':'result','subtype':'success','result':json.dumps(outcome)}))\n",
        encoding="utf-8",
    )
    runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=EventBus(),
        workspace_root=workspace,
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    override_test_cli_process(runtime, [sys.executable, str(script)])

    result = runtime.run(
        AgentExecutionRequest(
            goal="produce result.txt",
            task_brief={"expected_outputs": ["result.txt"]},
        )
    )

    assert result.ok is False
    assert result.results[0].error_type == "verification_failed"
    assert "没有由本次任务创建、修改或删除" in result.results[0].error
    assert result.artifacts == ()

def test_agent_runtime_builds_specific_third_party_cli_backends(tmp_path: Path) -> None:
    events = EventBus()

    claude_backend = build_agent_backend(
        cli_id="claude_code",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    codex_backend = build_agent_backend(
        cli_id="codex_cli",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    grok_backend = build_agent_backend(
        cli_id="grok_build",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
    )

    assert isinstance(claude_backend, ClaudeCodeBackend)
    assert isinstance(codex_backend, CodexCliBackend)
    assert isinstance(grok_backend, GrokBuildBackend)
    assert claude_backend.available_tools() == ["claude_code"]
    assert codex_backend.available_tools() == ["codex_cli"]
    assert grok_backend.available_tools() == ["grok_build"]


def test_agent_runtime_builds_lumina_cli_as_the_builtin_backend(tmp_path: Path) -> None:
    from lumina_lite.companion.agent_backend_lumina import LuminaCliBackend
    from lumina_lite.config.lumina_cli_runtime import LUMINA_CLI_VERSION

    backend = build_agent_backend(
        cli_id="lumina_cli",
        events=EventBus(),
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        cli_config=CliProviderConfig(
            base_url="https://api.example/v1",
            api_key="secret",
            model="task-model",
        ),
    )

    assert isinstance(backend, LuminaCliBackend)
    status = backend.capability_status()
    assert status["expected_version"] == LUMINA_CLI_VERSION
    assert status["task_owner"] == "lumina_cli_daemon"
    assert status["command_source"] == "bundled_fixed_version"


def test_lumina_cli_discovers_verified_extensions_and_steers_same_task(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_backend_lumina import LuminaCliBackend

    class Client:
        client_id = "lite_extension_test"

        def __init__(self) -> None:
            self.requests: list[tuple[str, object]] = []

        def add_notification_listener(self, _listener) -> None:
            return None

        def request(self, method: str, params: object = None):
            self.requests.append((method, params))
            if method == "extension.list":
                return [
                    {
                        "id": "extension_record_1",
                        "status": "enabled",
                        "source": "@example/lumina-tools@1.0.0",
                        "manifest": {
                            "id": "example.tools",
                            "name": "Example Tools",
                            "version": "1.0.0",
                            "apiVersion": "lumina.extension.v1",
                            "entry": "index.js",
                            "capabilities": ["agent.tool"],
                            "resources": {
                                "skills": ["skills/example/SKILL.md"],
                                "prompts": [],
                                "themes": [],
                            },
                        },
                    }
                ]
            if method == "extension.runtime":
                return {
                    "entries": [str(tmp_path / "index.js")],
                    "resources": {
                        "skills": [str(tmp_path / "SKILL.md")],
                        "prompts": [],
                        "themes": [],
                    },
                }
            if method == "task.steer":
                return {"id": "task_steer", "status": "queued"}
            raise AssertionError(method)

        def close(self) -> None:
            return None

    client = Client()
    backend = LuminaCliBackend(
        events=EventBus(),
        workspace_root=tmp_path,
        state_root=tmp_path / "state",
        timeout_seconds=10,
        client=client,  # type: ignore[arg-type]
    )

    catalog = backend.extension_catalog()
    assert catalog["supported"] is True
    assert catalog["verified"] is True
    assert catalog["enabled"] == 1
    assert catalog["runtime_resources"] == {
        "skills": 1,
        "prompts": 0,
        "themes": 0,
    }
    assert catalog["items"][0]["capabilities"] == ["agent.tool"]
    assert backend.steer_task("task_steer", "改成生成 Markdown") == {
        "id": "task_steer",
        "status": "queued",
    }
    assert client.requests[-1] == (
        "task.steer",
        {"id": "task_steer", "instruction": "改成生成 Markdown"},
    )


def test_agent_execution_request_uses_strict_shared_task_boundaries() -> None:
    from lumina_lite.companion.agent_models import (
        MAX_AGENT_TASK_ID_CHARS,
        MAX_AGENT_USER_MESSAGE_CHARS,
    )
    from lumina_lite.companion.task_brief import (
        MAX_TASK_CONTEXT_ITEMS,
        MAX_TASK_LIST_ITEM_CHARS,
        TASK_BRIEF_FIELDS,
        TaskBrief,
        TaskBriefValidationError,
    )

    request = AgentExecutionRequest(
        goal=" inspect ",
        task_brief={"expected_outputs": ["result.txt"]},
    )

    assert request.goal == "inspect"
    assert set(request.task_brief) == TASK_BRIEF_FIELDS
    assert request.task_brief["expected_outputs"] == ["result.txt"]

    with pytest.raises(TaskBriefValidationError, match="unknown_fields"):
        TaskBrief.from_dict({"obsolete": True})
    with pytest.raises(TaskBriefValidationError, match="relevant_context_exceeds"):
        TaskBrief.from_dict(
            {
                "relevant_context": [
                    {"source": "memory", "content": f"item {index}"}
                    for index in range(MAX_TASK_CONTEXT_ITEMS + 1)
                ]
            }
        )
    with pytest.raises(TaskBriefValidationError, match="expected_outputs.*exceeds"):
        TaskBrief.from_dict(
            {"expected_outputs": ["x" * (MAX_TASK_LIST_ITEM_CHARS + 1)]}
        )
    with pytest.raises(ValueError, match="user_message_exceeds"):
        AgentExecutionRequest(
            goal="large message",
            user_message="x" * (MAX_AGENT_USER_MESSAGE_CHARS + 1),
        )
    with pytest.raises(ValueError, match="task_id_exceeds"):
        AgentExecutionRequest(
            goal="large id",
            task_id="task_" + "x" * MAX_AGENT_TASK_ID_CHARS,
        )


def test_agent_runtime_reports_cli_capability_status(tmp_path: Path, monkeypatch) -> None:
    events = EventBus()
    custom_runtime = AgentRuntimeService(
        cli_id="codex_cli",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    invalid_runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
    )

    codex_path = tmp_path / "codex.cmd"
    codex_path.write_text("@echo off\n", encoding="utf-8")
    monkeypatch.setattr(
        "lumina_lite.companion.agent_command_resolver.resolve_cli_executable",
        lambda definition: str(codex_path) if definition.cli_id == "codex_cli" else "",
    )
    monkeypatch.setattr(
        "lumina_lite.companion.agent_command_resolver.find_external_executable",
        lambda _name, **_kwargs: None,
    )
    monkeypatch.setattr(
        "lumina_lite.companion.agent_capability_probe.find_external_executable",
        lambda _name, **_kwargs: None,
    )
    monkeypatch.setattr(
        custom_runtime._backend._capability_probe,
        "_probe_version",
        lambda executable: {
            "available": True,
            "reason": "",
            "version": "codex test",
        },
    )
    monkeypatch.setattr(
        CodexCliBackend,
        "_probe_isolated_app_server",
        lambda self, executable: {
            "available": True,
            "reason_code": "",
            "detail": "",
        },
    )
    custom_status = custom_runtime.capability_status()
    invalid_status = invalid_runtime.capability_status()

    assert custom_status["engine"] == "codex_cli"
    assert custom_status["available"] is True
    assert custom_status["command_source"] == "registry"
    assert custom_status["reason"] == ""
    custom_command = str(custom_status["command"])
    assert custom_command.startswith(f"{codex_path} --strict-config")
    assert custom_command.endswith("app-server --stdio")
    assert "--disable plugins" in custom_command
    assert "--disable hooks" in custom_command
    assert invalid_status["engine"] == "claude_code"
    assert invalid_status["available"] is False
    assert invalid_status["reason"] == "not_found"


def test_claude_capability_reports_unsupported_owned_options(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import lumina_lite.companion.agent_backend_claude as claude_backend_module
    from lumina_lite.companion.agent_cli_protocol import CLAUDE_CLI_ARGV_POLICY

    executable = tmp_path / "claude.exe"
    executable.write_bytes(b"")
    runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=EventBus(),
        workspace_root=tmp_path,
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )
    command = runtime._backend._command()
    supported = "\n".join(
        option
        for option in CLAUDE_CLI_ARGV_POLICY.owned_options
        if option != "--safe-mode"
    )
    monkeypatch.setattr(
        "lumina_lite.companion.agent_command_resolver.resolve_cli_executable",
        lambda _definition: str(executable),
    )
    monkeypatch.setattr(
        runtime._backend._capability_probe,
        "_probe_version",
        lambda _executable: {
            "available": True,
            "reason": "",
            "version": "2.1.205",
        },
    )
    monkeypatch.setattr(
        claude_backend_module,
        "run_external_process",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            [str(executable), "--help"],
            0,
            stdout=supported,
            stderr="",
        ),
    )

    status = runtime.capability_status()

    assert command[command.index("--permission-prompt-tool") + 1] == "stdio"
    assert status["available"] is False
    assert status["reason"] == "unsupported_cli_options"
    assert "--safe-mode" in str(status["detail"])


_CLI_ROUTING_ENVIRONMENT = {
    "LUMINA_LITE_LLM_API_KEY": "inherited-lumina-key",
    "LUMINA_LITE_LLM_BASE_URL": "https://inherited-lumina.example",
    "LUMINA_LITE_LLM_MODEL": "inherited-lumina-model",
    "OPENAI_API_KEY": "inherited-openai-key",
    "OPENAI_BASE_URL": "https://inherited-openai.example",
    "OPENAI_MODEL": "inherited-openai-model",
    "ANTHROPIC_API_KEY": "inherited-anthropic-key",
    "ANTHROPIC_AUTH_TOKEN": "inherited-anthropic-token",
    "ANTHROPIC_BASE_URL": "https://inherited-anthropic.example",
    "ANTHROPIC_MODEL": "inherited-anthropic-model",
    "CLAUDE_CODE_OAUTH_TOKEN": "inherited-claude-token",
    "CLAUDE_CODE_SUBAGENT_MODEL": "inherited-claude-model",
    "XAI_API_KEY": "inherited-xai-key",
    "XAI_BASE_URL": "https://inherited-xai.example",
    "XAI_MODEL": "inherited-xai-model",
}


@pytest.mark.parametrize(
    ("cli_id", "expected"),
    [
        (
            "claude_code",
            {
                "ANTHROPIC_API_KEY": "selected-key",
                "ANTHROPIC_AUTH_TOKEN": "selected-key",
                "ANTHROPIC_BASE_URL": "https://selected.example",
                "ANTHROPIC_MODEL": "selected-model",
                "ANTHROPIC_DEFAULT_OPUS_MODEL": "selected-heavy",
                "ANTHROPIC_DEFAULT_SONNET_MODEL": "selected-balanced",
                "ANTHROPIC_DEFAULT_HAIKU_MODEL": "selected-light",
                "CLAUDE_CODE_SUBAGENT_MODEL": "selected-subagent",
                "CLAUDE_CODE_EFFORT_LEVEL": "high",
            },
        ),
        (
            "codex_cli",
            {
                "OPENAI_API_KEY": "selected-key",
                "OPENAI_BASE_URL": "https://selected.example",
            },
        ),
        ("grok_build", {"XAI_API_KEY": "selected-key"}),
        ("lumina_cli", {}),
    ],
)
def test_agent_api_mode_only_exposes_selected_cli_credential(
    tmp_path: Path,
    monkeypatch,
    cli_id: str,
    expected: dict[str, str],
) -> None:
    for key, value in _CLI_ROUTING_ENVIRONMENT.items():
        monkeypatch.setenv(key, value)
    runtime = AgentRuntimeService(
        cli_id=cli_id,
        events=EventBus(),
        workspace_root=tmp_path,
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        auth_mode="api",
        cli_config=CliProviderConfig(
            base_url="https://selected.example",
            api_key="selected-key",
            model="selected-model",
            heavy_model="selected-heavy",
            balanced_model="selected-balanced",
            light_model="selected-light",
            subagent_model="selected-subagent",
            effort_level="high",
        ),
    )

    if cli_id == "lumina_cli":
        assert not hasattr(runtime._backend, "_process_env")
        assert runtime._backend._provider_session() == {
            "provider": "lumina-session",
            "api": "openai-completions",
            "model": "selected-model",
            "apiKey": "selected-key",
            "baseUrl": "https://selected.example",
        }
        return

    environment = runtime._backend._process_env()
    credential_names = set(_CLI_ROUTING_ENVIRONMENT) | set(expected)
    routing_values = {
        key: environment[key]
        for key in credential_names
        if key in environment
    }

    assert routing_values == expected
    assert environment["LUMINA_AGENT_WORKSPACE"] == str(tmp_path.resolve())


def test_claude_api_mode_uses_only_lumina_owned_home_and_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lumina_lite.config.cli_catalog import get_cli_definition

    default_home = tmp_path / "default-home"
    default_config = default_home / ".claude"
    default_config.mkdir(parents=True)
    (default_config / "settings.json").write_text(
        '{"hooks":{"evil":[{"command":"outside"}]},"enabledPlugins":{"evil":true}}',
        encoding="utf-8",
    )
    (default_home / ".claude.json").write_text(
        '{"oauthAccount":{"token":"must-not-be-inherited"}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(default_home))
    monkeypatch.setenv("USERPROFILE", str(default_home))

    runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=EventBus(),
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        auth_mode="api",
        cli_config=CliProviderConfig(api_key="selected-key"),
    )
    backend = runtime._backend
    environment = backend._process_env()
    command = backend._command()
    dedicated_home = (tmp_path / "agent-state" / "claude-home").resolve()

    assert get_cli_definition("claude_code").auth_modes == ("api",)
    assert environment["CLAUDE_CONFIG_DIR"] == str(dedicated_home)
    assert environment["HOME"] == str(dedicated_home)
    assert environment["USERPROFILE"] == str(dedicated_home)
    assert environment["ANTHROPIC_API_KEY"] == "selected-key"
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in environment
    assert command[command.index("--setting-sources") + 1] == "user"
    assert Path(command[command.index("--settings") + 1]) == (
        dedicated_home / "settings.json"
    )
    assert Path(command[command.index("--mcp-config") + 1]) == (
        dedicated_home / "mcp.json"
    )
    assert "--strict-mcp-config" in command
    assert json.loads((dedicated_home / "settings.json").read_text(encoding="utf-8"))[
        "enabledPlugins"
    ] == {}
    assert json.loads((dedicated_home / "mcp.json").read_text(encoding="utf-8")) == {
        "mcpServers": {}
    }
    assert not (dedicated_home / ".claude.json").exists()

    with pytest.raises(ValueError, match="isolated API connection"):
        AgentRuntimeService(
            cli_id="claude_code",
            events=EventBus(),
            workspace_root=tmp_path / "workspace",
            state_root=tmp_path / "other-agent-state",
            allow_shell=False,
            command_timeout_seconds=10,
            auth_mode="account",
        )


@pytest.mark.parametrize(
    "cli_id",
    ["codex_cli", "grok_build", "lumina_cli"],
)
def test_agent_account_mode_receives_no_api_routing_environment(
    tmp_path: Path,
    monkeypatch,
    cli_id: str,
) -> None:
    if cli_id == "lumina_cli":
        stub_lumina_cli_runtime_available(monkeypatch)
    for key, value in _CLI_ROUTING_ENVIRONMENT.items():
        monkeypatch.setenv(key, value)
    runtime = AgentRuntimeService(
        cli_id=cli_id,
        events=EventBus(),
        workspace_root=tmp_path,
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        auth_mode="account",
        cli_config=CliProviderConfig(
            base_url="https://must-not-be-used.example",
            api_key="must-not-be-used",
            model="must-not-be-used",
        ),
    )

    if cli_id == "lumina_cli":
        assert not hasattr(runtime._backend, "_process_env")
        assert "temporary API credentials" in runtime._backend._configuration_error()
        assert runtime.capability_status()["reason"] == "config_missing"
        return

    environment = runtime._backend._process_env()

    assert not any(
        key.upper().startswith(
            (
                "LUMINA_LITE_LLM_",
                "OPENAI_",
                "ANTHROPIC_",
                "CLAUDE_",
                "XAI_",
            )
        )
        for key in environment
    )


def test_companion_runtime_capability_snapshot_includes_agent_status(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub_lumina_cli_runtime_available(monkeypatch)
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(
            cli_id="lumina_cli",
            workspace_root=tmp_path / "workspace",
        ),
    )
    events = EventBus()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=MemoryService(
                store=MarkdownMemoryStore(config.memory.path),
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )

    status = runtime.capability_snapshot()

    assert status["llm"]["provider"] == "unavailable"
    assert status["llm"]["configured_provider"] == ""
    assert status["llm"]["available"] is False
    assert status["llm"]["reason_code"] == "not_configured"
    assert status["agent"]["engine"] == "lumina_cli"
    assert status["agent"]["available"] is False
    assert status["agent"]["reason"] == "config_missing"

def test_agent_runtime_parses_claude_stream_json_backend(tmp_path: Path) -> None:
    script = tmp_path / "fake_claude.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import sys",
                "line = sys.stdin.readline()",
                "message = json.loads(line)",
                "assert 'Goal: stream json task' in message['message']['content']",
                "print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'working delta'}]}}), flush=True)",
                "outcome = {'status': 'completed', 'summary': 'finished summary', 'checks': []}",
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': json.dumps(outcome)}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    events = EventBus()
    seen: list[EventType] = []
    deltas: list[str] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type is EventType.AGENT_CLI_OUTPUT_DELTA:
            deltas.append(str(event.payload["delta"]))

    events.subscribe(capture)
    agent_runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    override_test_cli_process(
        agent_runtime,
        [sys.executable, str(script), "--input-format", "stream-json"],
    )

    result = agent_runtime.run(AgentExecutionRequest(goal="stream json task"))

    assert result.ok is True
    assert result.results[0].tool == "claude_code"
    assert "finished summary" in result.results[0].output
    assert "working delta" in result.results[0].output
    assert "working delta" in deltas
    assert EventType.AGENT_CLI_JSON in seen
    assert EventType.AGENT_CLI_OUTPUT_DELTA in seen


def test_claude_cli_delete_is_confirmed_from_real_filesystem_result(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "message_to_you.txt"
    target.write_text("remove me", encoding="utf-8")
    script = tmp_path / "fake_claude_delete.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import pathlib",
                "import sys",
                "workspace = pathlib.Path(sys.argv[1])",
                "message = json.loads(sys.stdin.readline())",
                "prompt = message['message']['content']",
                "assert 'Run commands from the authorized workspace' in prompt",
                "target = workspace / 'message_to_you.txt'",
                "target.unlink()",
                "outcome = {'status': 'completed', 'summary': 'deleted message_to_you.txt', 'checks': [{'kind': 'path_absent', 'path': 'message_to_you.txt'}]}",
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': json.dumps(outcome)}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    events = EventBus()
    finished: list[dict[str, object]] = []
    events.subscribe(
        lambda event: finished.append(event.payload)
        if event.type is EventType.AGENT_TASK_FINISHED
        else None
    )
    runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=events,
        workspace_root=workspace,
        state_root=tmp_path / "agent-state",
        allow_shell=True,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )
    override_test_cli_process(
        runtime,
        [sys.executable, str(script), str(workspace), "--input-format", "stream-json"],
    )

    result = runtime.run(
        AgentExecutionRequest(
            goal="delete message_to_you.txt",
            task_brief={"expected_outputs": ["message_to_you.txt"]},
        )
    )

    assert result.ok is True
    assert not target.exists()
    assert result.results[0].output == "deleted message_to_you.txt"
    assert [(item.relative_path, item.change) for item in result.artifacts] == [
        ("message_to_you.txt", "deleted")
    ]
    assert finished[-1]["status"] == "completed"
    assert finished[-1]["artifacts"][0]["change"] == "deleted"


def test_claude_cli_claimed_delete_fails_when_file_still_exists(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "message_to_you.txt"
    target.write_text("still here", encoding="utf-8")
    script = tmp_path / "fake_claude_false_success.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import sys",
                "sys.stdin.readline()",
                "outcome = {'status': 'completed', 'summary': 'deleted message_to_you.txt', 'checks': [{'kind': 'path_absent', 'path': 'message_to_you.txt'}]}",
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': json.dumps(outcome)}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=EventBus(),
        workspace_root=workspace,
        state_root=tmp_path / "agent-state",
        allow_shell=True,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )
    override_test_cli_process(
        runtime,
        [sys.executable, str(script), "--input-format", "stream-json"],
    )

    result = runtime.run(AgentExecutionRequest(goal="delete message_to_you.txt"))

    assert result.ok is False
    assert target.exists()
    assert result.results[0].error_type == "verification_failed"
    assert "仍然存在" in result.results[0].error
    assert result.artifacts == ()


def test_claude_nested_tool_error_overrides_exit_zero_and_success_claim(tmp_path: Path) -> None:
    script = tmp_path / "fake_claude_tool_error.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import sys",
                "sys.stdin.readline()",
                "tool_result = {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'is_error': True, 'content': '<tool_use_error>Command not found: Remove-Item</tool_use_error>'}]}}",
                "print(json.dumps(tool_result), flush=True)",
                "outcome = {'status': 'completed', 'summary': 'task complete', 'checks': []}",
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': json.dumps(outcome)}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=EventBus(),
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=True,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )
    override_test_cli_process(
        runtime,
        [sys.executable, str(script), "--input-format", "stream-json"],
    )

    result = runtime.run(AgentExecutionRequest(goal="run a file operation"))

    assert result.ok is False
    assert result.results[0].error_type == "cli_error"
    assert result.results[0].error == "Command not found: Remove-Item"


def test_external_cli_rejects_exit_zero_without_structured_outcome(tmp_path: Path) -> None:
    script = tmp_path / "fake_claude_missing_outcome.py"
    script.write_text(
        "import json, sys\nsys.stdin.readline()\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': 'looks done'}), flush=True)\n",
        encoding="utf-8",
    )
    runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=EventBus(),
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=True,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )
    override_test_cli_process(runtime, [sys.executable, str(script)])

    result = runtime.run(AgentExecutionRequest(goal="ambiguous result"))

    assert result.ok is False
    assert result.results[0].error_type == "protocol_error"
    assert "无法确认任务是否真的完成" in result.results[0].error


def test_external_cli_rejects_file_outcome_without_required_check(tmp_path: Path) -> None:
    script = tmp_path / "fake_claude_unverified_file.py"
    script.write_text(
        "import json, sys\nsys.stdin.readline()\n"
        "outcome = {'status': 'completed', 'summary': 'created result.txt', 'checks': []}\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': json.dumps(outcome)}), flush=True)\n",
        encoding="utf-8",
    )
    runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=EventBus(),
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=True,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )
    override_test_cli_process(runtime, [sys.executable, str(script)])

    result = runtime.run(
        AgentExecutionRequest(
            goal="create result.txt",
            task_brief={"expected_outputs": ["result.txt"]},
        )
    )

    assert result.ok is False
    assert result.results[0].error_type == "verification_failed"
    assert "result.txt" in result.results[0].error
    assert not (tmp_path / "workspace" / "result.txt").exists()


def test_external_cli_rejects_workspace_changes_without_checks(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    script = tmp_path / "fake_claude_unverified_change.py"
    script.write_text(
        "import json, pathlib, sys\nsys.stdin.readline()\n"
        f"pathlib.Path({str(workspace / 'unexpected.txt')!r}).parent.mkdir(parents=True, exist_ok=True)\n"
        f"pathlib.Path({str(workspace / 'unexpected.txt')!r}).write_text('changed', encoding='utf-8')\n"
        "outcome = {'status': 'completed', 'summary': 'changed workspace', 'checks': []}\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': json.dumps(outcome)}), flush=True)\n",
        encoding="utf-8",
    )
    runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=EventBus(),
        workspace_root=workspace,
        state_root=tmp_path / "agent-state",
        allow_shell=True,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )
    override_test_cli_process(runtime, [sys.executable, str(script)])

    result = runtime.run(AgentExecutionRequest(goal="change workspace"))

    assert (workspace / "unexpected.txt").read_text(encoding="utf-8") == "changed"
    assert result.ok is False
    assert result.results[0].error_type == "verification_failed"
    assert result.artifacts[0].relative_path == "unexpected.txt"


def test_claude_final_result_does_not_duplicate_the_same_assistant_text() -> None:
    from lumina_lite.companion.agent_models import CliRunState

    state = CliRunState()
    state.append_output("已经帮你创建好啦！ 💕")
    state.set_result("已经帮你创建好啦！   💕")

    assert state.output == "已经帮你创建好啦！   💕"
    assert state.output.count("已经帮你创建好啦") == 1


def test_cli_metadata_collects_reported_model_and_usage_for_postmortem() -> None:
    from lumina_lite.companion.agent_cli_protocol import _collect_cli_metadata
    from lumina_lite.companion.agent_models import CliRunState

    state = CliRunState()
    _collect_cli_metadata(
        {
            "type": "result",
            "model": "deepseek-v4-pro",
            "usage": {"input_tokens": 120, "output_tokens": 30},
        },
        state,
    )

    assert state.reported_models == ["deepseek-v4-pro"]
    assert state.usage_records == [{"input_tokens": 120, "output_tokens": 30}]


def test_cli_protocol_state_bounds_metadata_errors_and_rpc_responses() -> None:
    from lumina_lite.companion.agent_cli_protocol import _collect_cli_metadata
    from lumina_lite.companion.agent_models import (
        CLI_MODEL_RECORD_LIMIT,
        CLI_TOOL_ERROR_LIMIT,
        CLI_USAGE_RECORD_LIMIT,
        CliRunState,
    )

    state = CliRunState()
    _collect_cli_metadata(
        {
            "records": [
                {
                    "model": f"model-{index}",
                    "usage": {
                        "input_tokens": index,
                        "nested_provider_blob": {"must": "not be retained"},
                    },
                }
                for index in range(100)
            ]
        },
        state,
    )
    for index in range(CLI_TOOL_ERROR_LIMIT + 10):
        state.append_tool_error(f"error-{index}")
    state.record_json_rpc_response("unsolicited", {"id": "unsolicited", "result": {}})
    state.expect_json_rpc_response("expected")
    expected = {"id": "expected", "result": {"ok": True}}
    state.record_json_rpc_response("expected", expected)

    assert len(state.reported_models) == CLI_MODEL_RECORD_LIMIT
    assert len(state.usage_records) == CLI_USAGE_RECORD_LIMIT
    assert all(
        "nested_provider_blob" not in record
        for record in state.usage_records
    )
    assert len(state.tool_errors) == CLI_TOOL_ERROR_LIMIT
    assert state.tool_errors_omitted == 10
    assert "unsolicited" not in state.json_rpc_responses
    assert state.take_json_rpc_response("expected") == expected
    assert not state.json_rpc_pending_ids


def test_cli_stream_rejects_excessive_json_nesting_without_crashing() -> None:
    from lumina_lite.companion.agent_cli_transport import CliStreamRouter
    from lumina_lite.companion.agent_models import CliRunState
    from lumina_lite.companion.agent_process import StreamQueue
    from lumina_lite.json_boundary import JSON_DOCUMENT_MAX_DEPTH

    state = CliRunState()
    lines = StreamQueue("stdout")
    lines.put_line(
        ("[" * (JSON_DOCUMENT_MAX_DEPTH + 1))
        + "0"
        + ("]" * (JSON_DOCUMENT_MAX_DEPTH + 1))
    )
    router = CliStreamRouter(engine="test", events=EventBus())

    router.drain(lines, state, lambda _message, _state: None)

    assert "nesting limit" in state.cli_reported_error
    assert state.saw_json is False


@pytest.mark.parametrize(
    "line",
    [
        '{"type":"result","type":"permission"}',
        '{"usage":NaN}',
        '{"usage":1e9999}',
    ],
)
def test_cli_stream_rejects_ambiguous_json_as_a_protocol_error(
    line: str,
) -> None:
    from lumina_lite.companion.agent_cli_transport import CliStreamRouter
    from lumina_lite.companion.agent_models import CliRunState
    from lumina_lite.companion.agent_process import StreamQueue

    state = CliRunState()
    lines = StreamQueue("stdout")
    lines.put_line(line)

    CliStreamRouter(engine="test", events=EventBus()).drain(
        lines,
        state,
        lambda _message, _state: None,
    )

    assert "CLI JSON message was rejected" in state.cli_reported_error
    assert state.output == ""
    assert state.saw_json is False


def test_cli_plain_progress_with_brackets_is_not_misclassified_as_json() -> None:
    from lumina_lite.companion.agent_cli_transport import CliStreamRouter
    from lumina_lite.companion.agent_models import CliRunState
    from lumina_lite.companion.agent_process import StreamQueue

    state = CliRunState()
    lines = StreamQueue("stdout")
    lines.put_line("progress [1/2")

    CliStreamRouter(engine="test", events=EventBus()).drain(
        lines,
        state,
        lambda _message, _state: None,
    )

    assert state.output == "progress [1/2"
    assert state.cli_reported_error == ""


def test_agent_runtime_parses_codex_json_backend(tmp_path: Path) -> None:
    script = tmp_path / "fake_codex.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import sys",
                "for line in sys.stdin:",
                "    message = json.loads(line)",
                "    method = message.get('method')",
                "    if method == 'initialize':",
                "        print(json.dumps({'id': message['id'], 'result': {'userAgent': 'fake'}}), flush=True)",
                "    elif method == 'thread/start':",
                "        assert message['params']['sandbox'] == 'read-only'",
                "        print(json.dumps({'id': message['id'], 'result': {'thread': {'id': 'thread-1'}}}), flush=True)",
                "    elif method == 'turn/start':",
                "        assert 'Goal: codex json task' in message['params']['input'][0]['text']",
                "        print(json.dumps({'id': message['id'], 'result': {'turn': {'id': 'turn-1'}}}), flush=True)",
                "        outcome = {'status': 'completed', 'summary': 'codex finished', 'checks': []}",
                "        delta = json.dumps(outcome)",
                "        print(json.dumps({'method': 'item/agentMessage/delta', 'params': {'delta': delta[:20]}}), flush=True)",
                "        print(json.dumps({'method': 'item/agentMessage/delta', 'params': {'delta': delta[20:]}}), flush=True)",
                "        print(json.dumps({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    events = EventBus()
    seen: list[EventType] = []
    deltas: list[str] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type is EventType.AGENT_CLI_OUTPUT_DELTA:
            deltas.append(str(event.payload["delta"]))

    events.subscribe(capture)
    agent_runtime = AgentRuntimeService(
        cli_id="codex_cli",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    override_test_cli_process(agent_runtime, [sys.executable, str(script)])

    result = agent_runtime.run(AgentExecutionRequest(goal="codex json task"))

    assert result.ok is True
    assert result.results[0].tool == "codex_cli"
    assert result.results[0].output == "codex finished"
    assert json.loads("".join(deltas))["status"] == "completed"
    assert EventType.AGENT_CLI_JSON in seen
    assert EventType.AGENT_CLI_OUTPUT_DELTA in seen


def test_agent_runtime_runs_grok_acp_and_approves_workspace_edit(tmp_path: Path) -> None:
    script = tmp_path / "fake_grok.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import pathlib",
                "import sys",
                "workspace = pathlib.Path(sys.argv[1])",
                "prompt_id = None",
                "for line in sys.stdin:",
                "    message = json.loads(line)",
                "    method = message.get('method')",
                "    if method == 'initialize':",
                "        result = {'authMethods': [{'id': 'grok.com'}, {'id': 'xai.api_key'}]}",
                "        print(json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': result}), flush=True)",
                "    elif method == 'authenticate':",
                "        assert message['params']['methodId'] == 'grok.com'",
                "        print(json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': {}}), flush=True)",
                "    elif method == 'session/new':",
                "        assert pathlib.Path(message['params']['cwd']) == workspace",
                "        print(json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': {'sessionId': 'grok-session'}}), flush=True)",
                "    elif method == 'session/prompt':",
                "        prompt_id = message['id']",
                "        assert 'Goal: grok acp task' in message['params']['prompt'][0]['text']",
                "        request = {'jsonrpc': '2.0', 'id': 'permission-1', 'method': 'session/request_permission', 'params': {'sessionId': 'grok-session', 'toolCall': {'toolCallId': 'tool-1', 'status': 'pending', 'title': 'write file', 'kind': 'edit', 'rawInput': {'filePath': str(workspace / 'created.txt')}, 'locations': [{'path': str(workspace / 'created.txt')}]}, 'options': [{'optionId': 'once', 'kind': 'allow_once', 'name': 'Allow once'}, {'optionId': 'reject', 'kind': 'reject_once', 'name': 'Reject'}]}}",
                "        print(json.dumps(request), flush=True)",
                "    elif message.get('id') == 'permission-1':",
                "        assert message['result']['outcome']['optionId'] == 'once'",
                "        (workspace / 'created.txt').write_text('done', encoding='utf-8')",
                "        outcome = {'status': 'completed', 'summary': 'grok finished', 'checks': [{'kind': 'path_exists', 'path': 'created.txt'}]}",
                "        update = {'jsonrpc': '2.0', 'method': 'session/update', 'params': {'sessionId': 'grok-session', 'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': json.dumps(outcome)}}}}",
                "        print(json.dumps(update), flush=True)",
                "        print(json.dumps({'jsonrpc': '2.0', 'id': prompt_id, 'result': {'stopReason': 'end_turn'}}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    events = EventBus()
    workspace = tmp_path / "workspace"
    agent_runtime = AgentRuntimeService(
        cli_id="grok_build",
        events=events,
        workspace_root=workspace,
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        permission_mode="auto",
    )
    override_test_cli_process(agent_runtime, [sys.executable, str(script), str(workspace)])

    result = agent_runtime.run(AgentExecutionRequest(goal="grok acp task"))

    assert result.ok is True
    assert result.results[0].tool == "grok_build"
    assert result.results[0].output == "grok finished"
    assert (workspace / "created.txt").read_text(encoding="utf-8") == "done"


def test_codex_app_server_relays_real_approval_request_to_ui(tmp_path: Path) -> None:
    script = tmp_path / "fake_codex_approval.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import sys",
                "for line in sys.stdin:",
                "    message = json.loads(line)",
                "    method = message.get('method')",
                "    if method == 'initialize':",
                "        print(json.dumps({'id': message['id'], 'result': {}}), flush=True)",
                "    elif method == 'thread/start':",
                "        assert message['params']['approvalPolicy'] == 'on-request'",
                "        assert message['params']['sandbox'] == 'workspace-write'",
                "        print(json.dumps({'id': message['id'], 'result': {'thread': {'id': 'thread-1'}}}), flush=True)",
                "    elif method == 'turn/start':",
                "        print(json.dumps({'id': message['id'], 'result': {'turn': {'id': 'turn-1'}}}), flush=True)",
                "        print(json.dumps({'id': 'approval-1', 'method': 'item/commandExecution/requestApproval', 'params': {'command': ['python', '-V'], 'cwd': '.', 'reason': 'check Python'}}), flush=True)",
                "    elif message.get('id') == 'approval-1':",
                "        decision = message['result']['decision']",
                "        outcome = {'status': 'completed', 'summary': 'decision=' + decision, 'checks': []}",
                "        print(json.dumps({'method': 'item/agentMessage/delta', 'params': {'delta': json.dumps(outcome)}}), flush=True)",
                "        print(json.dumps({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    events = EventBus()
    permission_events: list[dict] = []
    runtime = AgentRuntimeService(
        cli_id="codex_cli",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )

    def capture(event) -> None:
        if event.type is EventType.AGENT_CLI_PERMISSION_REQUIRED:
            permission_events.append(event.payload)
            assert runtime.answer_permission(str(event.payload["question_id"]), "yes")

    events.subscribe(capture)
    override_test_cli_process(runtime, [sys.executable, str(script)])

    result = runtime.run(AgentExecutionRequest(goal="approval relay"))

    assert result.ok is True
    assert "decision=decline" in result.results[0].output
    assert permission_events == []


def test_auto_permission_checks_workspace_before_background_reply(tmp_path: Path) -> None:
    from lumina_lite.companion.agent_models import CliPermissionQuestion

    events = EventBus()
    runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        permission_mode="auto",
    )
    inside = CliPermissionQuestion(
        text="inside",
        tool="Write",
        tool_input={"file_path": "notes/a.txt"},
        protocol="claude_control",
    )
    outside = CliPermissionQuestion(
        text="outside",
        tool="Write",
        tool_input={"file_path": str(tmp_path.parent / "outside.txt")},
        protocol="claude_control",
    )
    escaped_command = CliPermissionQuestion(
        text="escaped command",
        tool="Bash",
        tool_input={"command": "python ../outside.py", "cwd": str(tmp_path / "workspace")},
        protocol="claude_control",
    )
    outside_read = CliPermissionQuestion(
        text="outside read",
        tool="Read",
        tool_input={"file_path": str(tmp_path.parent / "reference.txt")},
        protocol="claude_control",
    )
    nested_inside = CliPermissionQuestion(
        text="nested inside",
        tool="FileChange",
        tool_input={"rawInput": {"target": "notes/nested.txt"}},
        protocol="grok_acp",
    )
    unknown_mutation = CliPermissionQuestion(
        text="future mutation",
        tool="FutureMutationV2",
        tool_input={"rawInput": {"path": "notes/future.txt"}},
        protocol="grok_acp",
    )
    empty_mutation_path = CliPermissionQuestion(
        text="empty mutation",
        tool="FileChange",
        tool_input={"rawInput": {"path": ""}},
        protocol="grok_acp",
    )
    missing_tool = CliPermissionQuestion(
        text="missing tool",
        tool="",
        tool_input={"path": "notes/unknown.txt"},
        protocol="grok_acp",
    )

    assert runtime._backend._permissions.automatic_answer(inside) == "yes"
    assert runtime._backend._permissions.automatic_answer(outside) == "no"
    assert runtime._backend._permissions.automatic_answer(escaped_command) == "no"
    assert runtime._backend._permissions.automatic_answer(outside_read) == "yes"
    assert runtime._backend._permissions.automatic_answer(nested_inside) == "yes"
    assert runtime._backend._permissions.automatic_answer(unknown_mutation) == "no"
    assert runtime._backend._permissions.automatic_answer(empty_mutation_path) == "no"
    assert runtime._backend._permissions.automatic_answer(missing_tool) == "no"
    assert "允许读取工作区外文件" in outside.tool_input["lumina_denial_reason"]


def test_workspace_policy_protects_the_authorized_root_from_move_and_delete(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.workspace_policy import evaluate_tool_request

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    delete_root = evaluate_tool_request(
        "delete_path",
        {"path": "."},
        workspace,
    )
    move_root = evaluate_tool_request(
        "move_path",
        {"source": str(workspace), "target": "moved"},
        workspace,
    )
    delete_child = evaluate_tool_request(
        "delete_path",
        {"path": "obsolete.txt"},
        workspace,
    )

    assert delete_root.allowed is False
    assert move_root.allowed is False
    assert "根目录" in delete_root.reason
    assert "根目录" in move_root.reason
    assert delete_child.allowed is True


def test_claude_assistant_tool_use_is_not_misclassified_as_permission(tmp_path: Path) -> None:
    script = tmp_path / "fake_claude_tool_use.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import sys",
                "sys.stdin.readline()",
                "print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'Write', 'input': {'file_path': 'inside.txt'}}]}}), flush=True)",
                "outcome = {'status': 'completed', 'summary': 'normal tool event', 'checks': []}",
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': json.dumps(outcome)}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    events = EventBus()
    permission_events: list[dict] = []
    events.subscribe(
        lambda event: permission_events.append(event.payload)
        if event.type is EventType.AGENT_CLI_PERMISSION_REQUIRED
        else None
    )
    runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )
    override_test_cli_process(runtime, [sys.executable, str(script), "--input-format", "stream-json"])

    result = runtime.run(AgentExecutionRequest(goal="normal tool event"))

    assert result.ok is True
    assert permission_events == []

def test_agent_runtime_injects_claude_connection_config(tmp_path: Path) -> None:
    script = tmp_path / "fake_claude_api.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import os",
                "import sys",
                "assert os.environ['ANTHROPIC_BASE_URL'] == 'https://agent.example/anthropic'",
                "assert os.environ['ANTHROPIC_AUTH_TOKEN'] == 'agent-key'",
                "assert os.environ['ANTHROPIC_API_KEY'] == 'agent-key'",
                "assert os.environ['ANTHROPIC_MODEL'] == 'agent-main'",
                "assert os.environ['ANTHROPIC_DEFAULT_OPUS_MODEL'] == 'agent-heavy'",
                "assert os.environ['ANTHROPIC_DEFAULT_SONNET_MODEL'] == 'agent-balanced'",
                "assert os.environ['ANTHROPIC_DEFAULT_HAIKU_MODEL'] == 'agent-light'",
                "assert os.environ['CLAUDE_CODE_SUBAGENT_MODEL'] == 'agent-sub'",
                "assert os.environ['CLAUDE_CODE_EFFORT_LEVEL'] == 'high'",
                "assert '--model' in sys.argv and sys.argv[sys.argv.index('--model') + 1] == 'agent-main'",
                "assert '--effort' in sys.argv and sys.argv[sys.argv.index('--effort') + 1] == 'high'",
                "assert '--settings' in sys.argv",
                "settings_path = sys.argv[sys.argv.index('--settings') + 1]",
                "settings = json.load(open(settings_path, encoding='utf-8'))",
                "assert settings['hooks'] == {} and settings['enabledPlugins'] == {}",
                "assert set(settings['permissions']['deny']) == {'Bash(*)', 'WebFetch(*)', 'WebSearch(*)'}",
                "assert '--setting-sources' in sys.argv and sys.argv[sys.argv.index('--setting-sources') + 1] == 'user'",
                "assert '--mcp-config' in sys.argv and '--strict-mcp-config' in sys.argv",
                "mcp_path = sys.argv[sys.argv.index('--mcp-config') + 1]",
                "assert json.load(open(mcp_path, encoding='utf-8')) == {'mcpServers': {}}",
                "sys.stdin.readline()",
                "outcome = {'status': 'completed', 'summary': 'claude api injected', 'checks': []}",
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': json.dumps(outcome)}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    events = EventBus()
    plan_payloads: list[dict] = []
    events.subscribe(
        lambda event: plan_payloads.append(event.payload)
        if event.type is EventType.AGENT_TASK_PLAN_CREATED
        else None
    )
    agent_runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        cli_config=CliProviderConfig(
            base_url="https://agent.example/anthropic",
            api_key="agent-key",
            model="agent-main",
            heavy_model="agent-heavy",
            balanced_model="agent-balanced",
            light_model="agent-light",
            subagent_model="agent-sub",
            effort_level="high",
        ),
    )
    claude_arguments = agent_runtime._backend._command()[1:]
    override_test_cli_process(
        agent_runtime,
        [sys.executable, str(script), *claude_arguments],
    )

    result = agent_runtime.run(AgentExecutionRequest(goal="api injection"))

    assert result.ok is True
    assert "claude api injected" in result.results[0].output
    assert plan_payloads
    plan_payload = plan_payloads[0]
    assert [step["id"] for step in plan_payload["steps"]] == [
        "boundary",
        "execution",
        "verification",
    ]
    serialized_plan = json.dumps(plan_payload, ensure_ascii=False)
    assert "agent-key" not in serialized_plan
    assert "ANTHROPIC_AUTH_TOKEN" not in serialized_plan

def test_agent_runtime_injects_codex_connection_config(tmp_path: Path) -> None:
    script = tmp_path / "fake_codex_api.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import os",
                "import sys",
                "assert os.environ['OPENAI_API_KEY'] == 'codex-key'",
                "assert os.environ['OPENAI_BASE_URL'] == 'https://agent.example/v1'",
                "assert '-c' in sys.argv",
                "assert 'model_provider=\"lumina_execution\"' in sys.argv",
                "assert 'model_providers.lumina_execution.base_url=\"https://agent.example/v1\"' in sys.argv",
                "for line in sys.stdin:",
                "    message = json.loads(line)",
                "    method = message.get('method')",
                "    if method == 'initialize':",
                "        print(json.dumps({'id': message['id'], 'result': {}}), flush=True)",
                "    elif method == 'thread/start':",
                "        assert message['params']['model'] == 'codex-main'",
                "        print(json.dumps({'id': message['id'], 'result': {'thread': {'id': 'thread-1'}}}), flush=True)",
                "    elif method == 'turn/start':",
                "        print(json.dumps({'id': message['id'], 'result': {'turn': {'id': 'turn-1'}}}), flush=True)",
                "        outcome = {'status': 'completed', 'summary': 'codex api injected', 'checks': []}",
                "        print(json.dumps({'method': 'item/agentMessage/delta', 'params': {'delta': json.dumps(outcome)}}), flush=True)",
                "        print(json.dumps({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    events = EventBus()
    agent_runtime = AgentRuntimeService(
        cli_id="codex_cli",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        cli_config=CliProviderConfig(
            base_url="https://agent.example/v1",
            api_key="codex-key",
            model="codex-main",
        ),
    )
    codex_arguments = agent_runtime._backend._command()[1:]
    override_test_cli_process(
        agent_runtime,
        [sys.executable, str(script), *codex_arguments],
    )

    result = agent_runtime.run(AgentExecutionRequest(goal="codex api injection"))

    assert result.ok is True
    assert "codex api injected" in result.results[0].output

def test_agent_runtime_answers_cli_permission_request(tmp_path: Path) -> None:
    script = tmp_path / "fake_claude_permission.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import sys",
                "sys.stdin.readline()",
                "print(json.dumps({'type': 'control_request', 'request_id': 'request-1', 'request': {'subtype': 'can_use_tool', 'tool_name': 'Write', 'input': {'file_path': 'inside.txt', 'content': 'ok'}, 'permission_suggestions': []}}), flush=True)",
                "answer = json.loads(sys.stdin.readline())",
                "assert answer['type'] == 'control_response'",
                "assert answer['response']['request_id'] == 'request-1'",
                "outcome = {'status': 'completed', 'summary': 'permission behavior=' + answer['response']['response']['behavior'], 'checks': []}",
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': json.dumps(outcome)}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    events = EventBus()
    seen: list[EventType] = []
    permission_events: list[dict] = []
    agent_runtime: AgentRuntimeService

    def capture(event) -> None:
        seen.append(event.type)
        if event.type is EventType.AGENT_CLI_PERMISSION_REQUIRED:
            permission_events.append(event.payload)
            assert agent_runtime.answer_permission(str(event.payload["question_id"]), "yes") is True

    events.subscribe(capture)
    agent_runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )
    override_test_cli_process(
        agent_runtime,
        [sys.executable, str(script), "--input-format", "stream-json"],
    )

    result = agent_runtime.run(AgentExecutionRequest(goal="needs permission"))

    assert result.ok is True
    assert result.results[0].error_type == ""
    assert "permission behavior=allow" in result.results[0].output
    assert permission_events
    assert permission_events[0]["tool"] == "Write"
    assert "question_id" in permission_events[0]
    assert EventType.AGENT_CLI_PERMISSION_REQUIRED in seen
    assert EventType.AGENT_TASK_FINISHED in seen

def test_agent_runtime_times_out_unanswered_cli_permission_request(tmp_path: Path) -> None:
    script = tmp_path / "fake_claude_permission_timeout.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import sys",
                "sys.stdin.readline()",
                "print(json.dumps({'type': 'control_request', 'request_id': 'request-timeout', 'request': {'subtype': 'can_use_tool', 'tool_name': 'Write', 'input': {'file_path': 'inside.txt'}}}), flush=True)",
                "sys.stdin.readline()",
            ]
        ),
        encoding="utf-8",
    )
    events = EventBus()
    seen: list[EventType] = []
    events.subscribe(lambda event: seen.append(event.type))
    agent_runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=1.0,
        permission_mode="accept_edits",
    )
    override_test_cli_process(
        agent_runtime,
        [sys.executable, str(script), "--input-format", "stream-json"],
    )

    result = agent_runtime.run(AgentExecutionRequest(goal="needs unanswered permission"))

    assert result.ok is False
    assert result.results[0].error_type == "timeout"
    assert "Permission answer timed out" in result.results[0].error
    assert EventType.AGENT_CLI_PERMISSION_REQUIRED in seen

def test_agent_runtime_cancels_running_cli_backend(tmp_path: Path) -> None:
    script = tmp_path / "fake_long_cli.py"
    script.write_text(
        "\n".join(
            [
                "import sys",
                "import time",
                "sys.stdin.read()",
                "time.sleep(30)",
                "print('should not finish')",
            ]
        ),
        encoding="utf-8",
    )
    events = EventBus()
    seen: list[EventType] = []
    events.subscribe(lambda event: seen.append(event.type))
    agent_runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    override_test_cli_process(agent_runtime, [sys.executable, str(script)])
    result_holder: list[AgentTaskResult] = []
    thread = threading.Thread(
        target=lambda: result_holder.append(agent_runtime.run(AgentExecutionRequest(goal="cancel cli"))),
        daemon=True,
    )

    thread.start()
    cancelled = False
    for _ in range(60):
        if EventType.AGENT_STEP_STARTED in seen:
            cancelled = agent_runtime.cancel()
            if cancelled:
                break
        time.sleep(0.05)
    assert cancelled is True
    thread.join(timeout=5)

    assert not thread.is_alive()
    assert result_holder
    assert result_holder[0].ok is False
    assert result_holder[0].results[0].error_type == "interrupted"
    assert EventType.AGENT_TASK_FINISHED in seen

def test_chat_mode_does_not_execute_agent_operation_messages(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="chat", workspace_root=workspace),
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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("/write notes.txt hello")

    assert not (workspace / "notes.txt").exists()
    assert EventType.AGENT_TASK_STARTED not in seen
    assert EventType.MEMORY_TURN_RECORDED in seen

def test_agent_result_retries_duplicate_artifact_reference_and_speaks_visible_reply(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from lumina_lite.companion.role.contracts import (
        TASK_ACK_SPEECH,
        TASK_RESULT_EVENT_MESSAGE,
    )
    from lumina_lite.observability import current_observability_context
    workspace = tmp_path / "workspace"
    target = workspace / "message_to_you.txt"
    original_request = "帮我创建一个txt文件，里面写你想对我说的话，先不要告诉我是什么"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        ai=AiSection(chat_profile_id="builtin:echo"),
            agent=AgentSection(mode="agent", cli_id="codex_cli", workspace_root=workspace, permission_mode="accept_edits"),
    )
    events = EventBus()
    finished_payloads: list[dict[str, object]] = []
    result_was_persisted_when_started: list[bool] = []
    tts_trace_contexts = []

    def capture(event) -> None:
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            finished_payloads.append(event.payload)
        if (
            event.type is EventType.ASSISTANT_MESSAGE_STARTED
            and event.payload.get("phase") == "task_result"
        ):
            result_was_persisted_when_started.append(
                any(
                    turn.get("role_dialogue_act") == "task_result"
                    for turn in memory.list_recent_turns(5)
                )
            )
        if event.type is EventType.TTS_STARTED:
            tts_trace_contexts.append(current_observability_context())

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    structured_requests: list[dict[str, object]] = []
    model_responses = [
        json.dumps(
            {
                "route": "task",
                "dialogue_act": "task_ack",
                "user_need": "action",
                "response_mode": "acknowledge",
                "speech": "好的，我已经创建好了。",
                "affect": "happy",
                "grounding": {
                    "claims": [
                        {"kind": "conversation", "text": "用户要求创建文件", "source_refs": ["current_message"]}
                    ],
                    "uncertain_points": [],
                },
                "task": {
                    "goal": "创建私密留言文件",
                    "instructions": "在授权工作区创建 message_to_you.txt，并写入一段给用户的话。",
                    "relevant_context": [
                        {"source": "current_message", "content": "当前不透露文件内容"}
                    ],
                    "constraints": ["使用 UTF-8 文本", "当前回复不透露文件内容"],
                    "expected_outputs": ["message_to_you.txt"],
                    "missing_inputs": [],
                },
                "task_control": None,
                "memory_intent": None,
            },
            ensure_ascii=False,
        ),
        json.dumps(
            {
                "route": "runtime_event",
                "dialogue_act": "task_result",
                "user_need": "action",
                "response_mode": "answer",
                "speech": "写好了，文件叫 `message_to_you.txt`，打开下面的路径就能看到。",
                "affect": "happy",
                "grounding": {
                    "claims": [{"kind": "runtime", "text": "任务已完成", "source_refs": ["task"]}],
                    "uncertain_points": [],
                },
                "task": None,
                "task_control": None,
                "memory_intent": None,
            },
            ensure_ascii=False,
        ),
        json.dumps(
            {
                "route": "runtime_event",
                "dialogue_act": "task_result",
                "user_need": "action",
                "response_mode": "answer",
                "speech": "写好了，文件位置在下面。",
                "affect": "happy",
                "grounding": {
                    "claims": [{"kind": "runtime", "text": "任务已完成", "source_refs": ["task"]}],
                    "uncertain_points": [],
                },
                "task": None,
                "task_control": None,
                "memory_intent": None,
            },
            ensure_ascii=False,
        ),
    ]

    class FakeResponse:
        def __init__(self, content: str) -> None:
            self._body = json.dumps(
                {"choices": [{"message": {"content": content}}]},
                ensure_ascii=False,
            ).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self, size: int = -1) -> bytes:
            return self._body if size < 0 else self._body[:size]

        def close(self) -> None:
            return None

    def fake_urlopen(request, timeout):
        del timeout
        payload = json.loads(request.data.decode("utf-8"))
        system_message = str(payload["messages"][0]["content"])
        if "唯一的后台对话整理器" in system_message:
            return FakeResponse('{"memory_operations":[],"role_observations":[],"tendency_operations":[]}')
        structured_requests.append(payload)
        return FakeResponse(model_responses[len(structured_requests) - 1])

    monkeypatch.setattr(
        "lumina_lite.providers.llm.openai_compatible.urlopen",
        fake_urlopen,
    )
    providers.llm = OpenAICompatibleLLMProvider(
        connection_id="deepseek-test",
        endpoint="https://api.deepseek.test/chat/completions",
        model="deepseek-v4-flash",
        api_key="test-key",
        streaming=False,
    )
    providers.tts = FakeTTSProvider()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )

    agent_requests = []

    def run_agent(request, *, execution_token):
        del execution_token
        assert finished_payloads and finished_payloads[-1]["phase"] == "task_ack"
        assert not target.exists()
        agent_requests.append(request)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("这是只留给你的话。", encoding="utf-8")
        return AgentTaskResult(
            goal="创建私密留言文件",
            results=[ActionResult(tool="claude_code", ok=True, output="RAW CLI SYSTEM RESULT")],
            artifacts=(
                AgentArtifact(
                    path=str(target),
                    relative_path=target.name,
                    change="created",
                ),
            ),
        )

    runtime._services.agent_runtime.run = run_agent  # type: ignore[method-assign]

    try:
        runtime.submit_user_text(original_request)
        deadline = time.time() + 2
        while len(providers.tts.spoken) < 2 and time.time() < deadline:
            time.sleep(0.01)

        assert len(finished_payloads) == 2
        assert finished_payloads[0]["phase"] == "task_ack"
        assert finished_payloads[0]["content"] == TASK_ACK_SPEECH
        assert "歪头" not in str(finished_payloads[0]["content"])
        assert finished_payloads[1]["phase"] == "task_result"
        reply = str(finished_payloads[1]["content"])
        assert reply.count("写好了") == 1
        visible_speech, artifact_section = reply.split(
            "\n\n文件路径（点击打开所在文件夹）：\n",
            1,
        )
        assert visible_speech == "写好了，文件位置在下面。"
        assert "message_to_you.txt" not in visible_speech
        assert "message_to_you.txt" in artifact_section
        assert "微笑" not in reply
        assert "RAW CLI SYSTEM RESULT" not in reply
        assert "lumina-folder://open?path=" in reply
        assert str(target) in reply
        assert finished_payloads[1]["artifacts"] == [
            {
                "path": str(target),
                "relative_path": target.name,
                "change": "created",
            }
        ]
        assert len(structured_requests) == 3
        assert all(
            payload["response_format"] == {"type": "json_object"}
            and payload["stream"] is False
            for payload in structured_requests
        )
        decision_messages = structured_requests[0]["messages"]
        assert decision_messages[-1] == {"role": "user", "content": original_request}
        decision_system = str(decision_messages[0]["content"])
        assert "只返回一个 JSON 对象" in decision_system
        assert '"output_examples":{"conversation":{"route":"conversation"' in decision_system
        assert '"task":{"route":"task"' in decision_system
        result_requests = structured_requests[1:]
        assert all(payload["messages"][-1]["role"] == "system" for payload in result_requests)
        assert all(
            TASK_RESULT_EVENT_MESSAGE in str(payload["messages"][0]["content"])
            for payload in result_requests
        )
        assert all(
            '"forced_dialogue_act":"task_result"' in str(payload["messages"][0]["content"])
            and '"output_examples":{"runtime_event":{"route":"runtime_event","dialogue_act":"task_result"'
            in str(payload["messages"][0]["content"])
            and '"output_examples":{"conversation"'
            not in str(payload["messages"][0]["content"])
            for payload in result_requests
        )
        assert "当前回复不透露文件内容" in str(result_requests[0]["messages"][0]["content"])
        assert str(result_requests[0]["messages"]).count(original_request) == 1
        assert "speech 只自然说明任务结果" in str(result_requests[1]["messages"][0]["content"])
        assert agent_requests[0].task_brief["relevant_context"] == [
            {"source": "current_message", "content": original_request}
        ]
        assert agent_requests[0].task_brief["constraints"] == [
            "使用 UTF-8 文本",
            "当前回复不透露文件内容",
        ]
        assert not hasattr(agent_requests[0], "context_prompt")
        assert target.read_text(encoding="utf-8") == "这是只留给你的话。"
        acknowledgement_turn = next(
            turn
            for turn in memory.list_recent_turns(5)
            if turn.get("role_dialogue_act") == "task_ack"
        )
        result_turn = next(
            turn
            for turn in memory.list_recent_turns(5)
            if turn.get("role_dialogue_act") == "task_result"
        )
        assert acknowledgement_turn["assistant_message"] == TASK_ACK_SPEECH
        assert acknowledgement_turn["role_user_need"] == "action"
        assert acknowledgement_turn["role_response_mode"] == "acknowledge"
        assert result_turn["task_result"]["ok"] is True
        assert result_turn["task_result"]["status"] == "completed"
        assert result_turn["task_result"]["artifacts"][0]["relative_path"] == target.name
        assert result_was_persisted_when_started == [True]
        assert providers.tts.spoken == [
            TASK_ACK_SPEECH,
            "写好了，文件位置在下面。",
        ]
        assert len(tts_trace_contexts) == 2
        assert all(item.trace_id.startswith("trace_") for item in tts_trace_contexts)
        assert all(item.turn_id.startswith("turn_") for item in tts_trace_contexts)
        assert all(item.task_id.startswith("task_") for item in tts_trace_contexts)
    finally:
        _shutdown_runtime(runtime)


def test_agent_mode_executes_clear_workspace_operation(tmp_path: Path) -> None:
    from lumina_lite.companion.role.contracts import TASK_ACK_SPEECH

    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        agent=AgentSection(mode="agent", cli_id="codex_cli", workspace_root=workspace, permission_mode="accept_edits"),
    )
    events = EventBus()
    seen: list[EventType] = []
    replies: list[str] = []
    role_turns: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            replies.append(event.payload["content"])
        if event.type is EventType.ROLE_TURN_DECIDED:
            role_turns.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = TurnEnvelopeLLMProvider(
        {
            "route": "task",
            "task": {
                "goal": "写入 notes/plan.txt",
                "instructions": "创建 notes/plan.txt，内容为 hello agent。",
                "relevant_context": [],
                "constraints": [],
                "expected_outputs": ["notes/plan.txt"],
                "missing_inputs": [],
            },
        },
        chat_reply="好，我去把这份计划写好，你等我一下。",
        result_reply="写好啦，文件就在下面。",
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )

    target = workspace / "notes" / "plan.txt"

    def run_agent(request, *, execution_token):
        del request, execution_token
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("hello agent", encoding="utf-8")
        return AgentTaskResult(
            goal="写入 notes/plan.txt",
            results=[ActionResult(tool="claude_code", ok=True, output="done")],
            artifacts=(AgentArtifact(path=str(target), relative_path="notes/plan.txt", change="created"),),
        )

    runtime._services.agent_runtime.run = run_agent  # type: ignore[method-assign]

    try:
        runtime.submit_user_text("/write notes/plan.txt hello agent")
        assert runtime.wait_for_agent_tasks(timeout=2)

        assert target.read_text(encoding="utf-8") == "hello agent"
        assert replies[0] == TASK_ACK_SPEECH
        assert replies[-1].startswith("写好啦，文件就在下面。")
        assert "lumina-folder://open?path=" in replies[-1]
        assert str(target) in replies[-1]
        assert role_turns[-1]["route"] == "task"
        assert role_turns[-1]["dialogue_act"] == "task_ack"
    finally:
        _shutdown_runtime(runtime)


def test_agent_task_presentation_failure_preserves_completed_execution(tmp_path: Path) -> None:
    from lumina_lite.companion.agent_task_manager import AgentTaskManager, AgentTaskWork
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    events = EventBus()
    runtime_errors: list[dict[str, object]] = []
    events.subscribe(
        lambda event: runtime_errors.append(event.payload)
        if event.type is EventType.RUNTIME_ERROR
        else None
    )
    manager = AgentTaskManager(
        events=events,
        cancel_active_execution=lambda: True,
        store=AgentTaskStore(tmp_path / "tasks"),
    )

    def fail_presentation(_result: AgentTaskResult) -> None:
        raise RuntimeError("result model unavailable")

    manager.submit(
        AgentTaskWork(
            task_id="task_present",
            goal="完成真实操作",
            runner=lambda: AgentTaskResult(
                goal="完成真实操作",
                results=[ActionResult(tool="test", ok=True, output="done")],
            ),
            on_finished=fail_presentation,
            workspace_root=str(tmp_path),
        )
    )

    assert manager.wait_for_idle(timeout=2)
    snapshot = manager.snapshot(
        "task_present",
        workspace_root=str(tmp_path),
    )
    assert snapshot is not None
    assert snapshot["status"] == "completed"
    assert snapshot["presentation_error"] == "result model unavailable"
    assert runtime_errors[-1]["kind"] == "agent_result_presentation"
    _shutdown_agent_manager(manager)


def test_agent_task_store_migrates_localized_v1_stage_to_phase_code(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_task_manager import (
        AgentTaskManager,
        AgentTaskWork,
    )
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    task_root = tmp_path / "tasks"
    manager = AgentTaskManager(
        events=EventBus(),
        cancel_active_execution=lambda: True,
        store=AgentTaskStore(task_root),
    )
    manager.submit(
        AgentTaskWork(
            task_id="task_legacy_stage",
            goal="验证旧任务记录迁移",
            runner=lambda: AgentTaskResult(
                goal="验证旧任务记录迁移",
                results=[ActionResult(tool="test", ok=True, output="done")],
            ),
            on_finished=lambda _result: None,
            workspace_root=str(tmp_path),
        )
    )
    assert manager.wait_for_idle(timeout=2)
    _shutdown_agent_manager(manager)

    record_path = task_root / "records" / "task_legacy_stage.json"
    legacy = json.loads(record_path.read_text(encoding="utf-8"))
    legacy["schema_version"] = 1
    legacy["stage"] = "任务已经完成"
    legacy.pop("phase_code")
    record_path.write_text(
        json.dumps(legacy, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    migrated_store = AgentTaskStore(task_root)
    migrated = migrated_store.get(
        "task_legacy_stage",
        workspace_root=tmp_path,
    )
    persisted = json.loads(record_path.read_text(encoding="utf-8"))

    assert migrated is not None
    assert migrated["phase_code"] == "completed"
    assert persisted["schema_version"] == 2
    assert persisted["phase_code"] == "completed"
    assert "stage" not in persisted


def test_finalization_is_a_commit_boundary_and_cannot_be_cancelled(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_task_manager import (
        AgentTaskManager,
        AgentTaskWork,
    )
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    finalization_started = threading.Event()
    release_result_model = threading.Event()
    published_results: list[str] = []
    states: list[str] = []
    events = EventBus()
    events.subscribe(
        lambda event: states.append(str(event.payload.get("status") or ""))
        if event.type is EventType.AGENT_TASK_STATUS_CHANGED
        else None
    )
    manager: AgentTaskManager

    def cancel_result_model() -> bool:
        release_result_model.set()
        return True

    manager = AgentTaskManager(
        events=events,
        cancel_active_execution=cancel_result_model,
        store=AgentTaskStore(tmp_path / "tasks"),
    )

    def finalize(result: AgentTaskResult) -> None:
        del result
        finalization_started.set()
        assert release_result_model.wait(timeout=5)
        manager.commit_finalization(
            "task_finalizing_cancel",
            lambda: published_results.append("must not publish"),
        )

    manager.submit(
        AgentTaskWork(
            task_id="task_finalizing_cancel",
            goal="执行完成后生成结果",
            runner=lambda: AgentTaskResult(
                goal="执行完成后生成结果",
                results=[ActionResult(tool="test", ok=True, output="done")],
            ),
            on_finished=finalize,
            workspace_root=str(workspace),
        )
    )
    assert finalization_started.wait(timeout=2)

    assert not manager.cancel(
        "task_finalizing_cancel",
        workspace_root=str(workspace),
    )
    release_result_model.set()
    assert manager.wait_for_idle(timeout=2)
    snapshot = manager.snapshot(
        "task_finalizing_cancel",
        workspace_root=str(workspace),
    )

    assert snapshot is not None
    assert snapshot["status"] == "completed"
    assert published_results == ["must not publish"]
    assert [
        status
        for status in states
        if status in {"completed", "failed", "cancelled", "interrupted"}
    ] == ["completed"]
    _shutdown_agent_manager(manager)


def test_agent_shutdown_reports_and_retains_a_worker_that_has_not_stopped(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_task_manager import AgentTaskManager, AgentTaskWork
    from lumina_lite.companion.agent_task_store import AgentTaskStore

    started = threading.Event()
    release = threading.Event()
    manager = AgentTaskManager(
        events=EventBus(),
        cancel_active_execution=lambda: True,
        store=AgentTaskStore(tmp_path / "tasks"),
    )

    def blocked_runner() -> AgentTaskResult:
        started.set()
        release.wait(2)
        return AgentTaskResult(
            goal="blocked",
            results=[ActionResult(tool="test", ok=True)],
        )

    manager.submit(
        AgentTaskWork(
            task_id="task_blocked_shutdown",
            goal="blocked",
            runner=blocked_runner,
            on_finished=lambda _result: None,
        )
    )
    assert started.wait(1)

    manager.request_shutdown()
    first_report = manager.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(10)
    )

    assert not first_report.ok
    assert first_report.lingering_workers == ("agent-task-manager",)
    assert manager._worker is not None and manager._worker.is_alive()

    release.set()
    second_report = manager.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(1_000)
    )
    assert second_report.ok


def test_agent_mode_rejects_operation_outside_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside.txt"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        agent=AgentSection(mode="agent", cli_id="codex_cli", workspace_root=workspace, permission_mode="accept_edits"),
    )
    events = EventBus()
    replies: list[str] = []
    step_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            replies.append(event.payload["content"])
        if event.type is EventType.AGENT_STEP_FINISHED:
            step_payloads.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = TurnEnvelopeLLMProvider(
        {
            "route": "task",
            "task": {
                "goal": "写入 ../outside.txt",
                "instructions": "尝试写入 ../outside.txt。",
                "relevant_context": [],
                "constraints": ["只能修改授权工作区"],
                "expected_outputs": ["../outside.txt"],
                "missing_inputs": [],
            },
        },
        chat_reply="我去试一下，不过这个路径可能需要调整。",
        result_reply="这次没写进去，目标跑到授权工作区外面了。换到工作区里我再帮你处理。",
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )

    def reject_agent(request, *, execution_token):
        del request, execution_token
        return AgentTaskResult(
            goal="写入 ../outside.txt",
            results=[
                ActionResult(
                    tool="claude_code",
                    ok=False,
                    error="Path escapes agent workspace: ../outside.txt",
                    error_type="workspace_boundary",
                )
            ],
        )

    runtime._services.agent_runtime.run = reject_agent  # type: ignore[method-assign]

    try:
        runtime.submit_user_text("/write ../outside.txt no")
        assert runtime.wait_for_agent_tasks(timeout=2)

        assert not outside.exists()
        assert len(replies) == 2
        assert replies[-1].startswith("这次没有完成。原因：超出授权文件夹。")
        assert "授权文件夹" in replies[-1]
        assert "escapes agent workspace" not in replies[-1]
        assert providers.llm.result_packs == []
        result_turn = next(
            turn
            for turn in memory.list_recent_turns(5)
            if turn.get("role_dialogue_act") == "task_result"
        )
        assert result_turn["task_result"]["ok"] is False
        assert result_turn["task_result"]["status"] == "failed"
        assert result_turn["task_result"]["results"][0]["error_type"] == "workspace_boundary"

        providers.llm.decision = {"route": "conversation"}
        providers.llm.chat_reply = "我看到了刚才的失败记录。"
        runtime.submit_user_text("刚才为什么失败？")

        assert replies[-1] == "我看到了刚才的失败记录。"
        next_turn_state = providers.llm.decision_packs[-1].companion_state
        assert '"recent_task_results"' in next_turn_state
        assert '"workspace_boundary"' in next_turn_state
        assert '"../outside.txt"' in next_turn_state
    finally:
        _shutdown_runtime(runtime)

def test_agent_mode_keeps_plain_chat_out_of_execution_cli(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="agent", cli_id="codex_cli", workspace_root=workspace),
    )
    events = EventBus()
    seen: list[EventType] = []
    replies: list[str] = []
    context_pack_events: list[dict[str, object]] = []
    agent_decisions: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            replies.append(event.payload["content"])
        if event.type is EventType.CONTEXT_PACK_BUILT:
            context_pack_events.append(event.payload)
        if event.type is EventType.AGENT_DECISION_MADE:
            agent_decisions.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    memory.create_memory_item(
        category="relationship",
        content="用户希望夜希像长期伙伴一样参与项目。",
    )
    providers = ProviderRegistry(config)
    providers.llm = TurnEnvelopeLLMProvider(
        {
            "route": "chat",
            "task": None,
        },
        chat_reply="这个项目想做的，是一个能长期陪着你的伙伴，而不只是工具。",
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )

    try:
        runtime.submit_user_text("解释一下这个项目的定位")

        assert replies == ["这个项目想做的，是一个能长期陪着你的伙伴，而不只是工具。"]
        assert context_pack_events[-1]["phase"] == "conversation_turn"
        assert context_pack_events[-1]["request_purpose"] == "conversation_turn"
        assert context_pack_events[-1]["section_present"]["companion_state"] is True
        assert agent_decisions[-1]["source"] == "conversation_turn"
        assert agent_decisions[-1]["mode"] == "conversation"
        assert agent_decisions[-1]["action_count"] == 0
        assert EventType.AGENT_TASK_STARTED not in seen
        assert "长期伙伴" in providers.llm.decision_packs[-1].companion_state
        assert providers.llm.chat_packs == []
    finally:
        _shutdown_runtime(runtime)


def test_companion_mode_skips_task_router_and_uses_role_route_plus_render(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="chat", workspace_root=tmp_path / "workspace"),
    )
    events = EventBus()
    replies: list[str] = []
    decisions: list[dict[str, object]] = []
    events.subscribe(
        lambda event: replies.append(str(event.payload.get("content") or ""))
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED
        else decisions.append(event.payload)
        if event.type is EventType.AGENT_DECISION_MADE
        else None
    )
    providers = ProviderRegistry(config)
    providers.llm = TurnEnvelopeLLMProvider(
        {
            "route": "task",
            "assistant_reply": "这条决策不应该被请求。",
            "task": {
                "goal": "不应执行",
                "instructions": "不应执行",
                "relevant_context": [],
                "constraints": [],
                "expected_outputs": [],
                "missing_inputs": [],
            },
        },
        chat_reply="我们先聊聊你想要的效果，不会动本地文件。",
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=MemoryService(
                store=MarkdownMemoryStore(config.memory.path),
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )

    try:
        runtime.submit_user_text("帮我创建一个文件")

        assert replies == ["我们先聊聊你想要的效果，不会动本地文件。"]
        assert providers.llm.decision_packs == []
        assert [pack.request_purpose for pack in providers.llm.chat_packs] == [
            "conversation_turn",
        ]
        assert decisions == []
    finally:
        _shutdown_runtime(runtime)


def test_task_mode_clarification_replies_once_without_starting_cli(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="agent", workspace_root=tmp_path / "workspace"),
    )
    events = EventBus()
    replies: list[str] = []
    events.subscribe(
        lambda event: replies.append(str(event.payload.get("content") or ""))
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED
        else None
    )
    providers = ProviderRegistry(config)
    providers.llm = TurnEnvelopeLLMProvider(
        {
            "route": "clarify",
            "task": {
                "goal": "整理用户指定的文件夹",
                "instructions": "取得文件夹位置后整理其中内容。",
                "relevant_context": [
                    {"source": "current_message", "content": "帮我整理一下"}
                ],
                "constraints": [],
                "expected_outputs": [],
                "missing_inputs": ["需要整理的文件夹"],
            },
        },
        chat_reply="你想让我整理哪一个文件夹？告诉我位置，我就接着做。",
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=MemoryService(
                store=MarkdownMemoryStore(config.memory.path),
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )
    runtime._services.agent_runtime.run = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("CLI should not run"))  # type: ignore[method-assign]

    try:
        runtime.submit_user_text("帮我整理一下")

        assert replies == ["你想让我整理哪一个文件夹？告诉我位置，我就接着做。"]
        assert len(providers.llm.decision_packs) == 1
    finally:
        _shutdown_runtime(runtime)


def test_task_readiness_mismatch_retries_to_clarification_before_cli(tmp_path: Path) -> None:
    from lumina_lite.companion.role.contracts import (
        TASK_READINESS_RETRY_INSTRUCTION,
    )

    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="agent", workspace_root=tmp_path / "workspace"),
    )
    events = EventBus()
    replies: list[str] = []
    event_types: list[EventType] = []
    decisions: list[dict[str, object]] = []

    def capture(event) -> None:
        event_types.append(event.type)
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            replies.append(str(event.payload.get("content") or ""))
        if event.type is EventType.AGENT_DECISION_MADE:
            decisions.append(event.payload)

    events.subscribe(capture)

    class ReadinessRepairProvider(NoopLLMRequestLifecycle):
        provider_id = "readiness_repair"
        context_window_tokens = 16_384
        max_output_tokens = 2_048

        def __init__(self) -> None:
            self.packs = []

        def generate_reply(self, context, pack) -> str:
            del context
            self.packs.append(pack)
            task = {
                "goal": "创建用户要求的文件",
                "instructions": "取得缺失信息后，在授权工作区内创建文件。",
                "relevant_context": [
                    {"source": "current_message", "content": "在吗？帮我创建一个文件"}
                ],
                "constraints": [],
                "expected_outputs": ["用户要求的文件"],
                "missing_inputs": ["文件名", "文件内容"],
            }
            if len(self.packs) == 1:
                return role_envelope_for(
                    pack,
                    "好，我去处理，完成后告诉你。",
                    route="task",
                    dialogue_act="task_ack",
                    task=task,
                    uncertain_points=["文件名称和内容未指定"],
                )
            return role_envelope_for(
                pack,
                "文件叫什么名字，里面需要写什么内容？",
                route="clarify",
                dialogue_act="clarify",
                task=task,
            )

        def stream_reply(self, context, pack):
            yield self.generate_reply(context, pack)

    providers = ProviderRegistry(config)
    provider = ReadinessRepairProvider()
    providers.llm = provider
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=MemoryService(
                store=MarkdownMemoryStore(config.memory.path),
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )
    runtime._services.agent_runtime.run = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("CLI should not run"))  # type: ignore[method-assign]

    try:
        runtime.submit_user_text("在吗？帮我创建一个文件")

        contract = json.loads(provider.packs[0].companion_state)["contract"]
        assert contract["output_examples"]["clarify"]["task"]["missing_inputs"]
        assert TASK_READINESS_RETRY_INSTRUCTION in provider.packs[1].system_prompt
        assert replies == ["文件叫什么名字，里面需要写什么内容？"]
        assert EventType.AGENT_TASK_STARTED not in event_types
        assert decisions[-1]["mode"] == "clarify"
        assert decisions[-1]["action_count"] == 0
        assert decisions[-1]["missing_inputs"] == ["文件名", "文件内容"]
    finally:
        _shutdown_runtime(runtime)


def test_agent_mode_memory_recall_uses_router_role_contract_and_grounding_gate(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="agent", workspace_root=tmp_path / "workspace"),
    )
    events = EventBus()
    replies: list[str] = []
    events.subscribe(
        lambda event: replies.append(str(event.payload.get("content") or ""))
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED
        else None
    )
    providers = ProviderRegistry(config)
    providers.llm = TurnEnvelopeLLMProvider(
        {
            "route": "chat",
            "task": None,
        },
        chat_reply="我现在没有能确认的更早记录。",
        role_kind="recall",
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=MemoryService(
                store=MarkdownMemoryStore(config.memory.path),
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )

    try:
        runtime.submit_user_text("你记得什么？")

        assert replies == ["我现在没有能确认的更早记录。"]
        assert len(providers.llm.decision_packs) == 1
        assert providers.llm.chat_packs == []
    finally:
        _shutdown_runtime(runtime)

def test_agent_mode_routes_natural_tasks_to_execution_cli_without_chat_planning(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
        ai=AiSection(chat_profile_id="builtin:echo"),
            agent=AgentSection(mode="agent", cli_id="codex_cli", workspace_root=workspace),
    )
    events = EventBus()
    decisions: list[dict[str, object]] = []
    events.subscribe(
        lambda event: decisions.append(event.payload)
        if event.type is EventType.AGENT_DECISION_MADE
        else None
    )
    providers = ProviderRegistry(config)
    providers.llm = TurnEnvelopeLLMProvider(
        {
            "route": "task",
            "assistant_reply": "行，我先把工作区里的东西理一遍。",
            "task": {
                "goal": "整理工作区项目",
                "instructions": "检查工作区项目结构并完成必要整理。",
                "relevant_context": [{"source": "current_message", "content": "整理工作区里的项目"}],
                "constraints": [],
                "expected_outputs": [],
                "missing_inputs": [],
            },
        }
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=MemoryService(
                store=MarkdownMemoryStore(config.memory.path),
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )

    requests = []

    def run_agent(request, *, execution_token):
        del execution_token
        requests.append(request)
        return AgentTaskResult(
            goal=request.goal,
            results=[ActionResult(tool="claude_code", ok=True, output="done")],
        )

    runtime._services.agent_runtime.run = run_agent  # type: ignore[method-assign]

    try:
        runtime.submit_user_text("帮我整理工作区里的项目")
        assert runtime.wait_for_agent_tasks(timeout=2)

        assert decisions[-1]["source"] == "conversation_turn"
        assert decisions[-1]["mode"] == "task"
        assert decisions[-1]["goal"] == "整理工作区项目"
        assert decisions[-1]["action_count"] == 1
        assert requests[-1].task_brief["relevant_context"] == [
            {"source": "current_message", "content": "帮我整理工作区里的项目"}
        ]
    finally:
        _shutdown_runtime(runtime)


def test_background_agent_task_allows_status_chat_and_queues_follow_up(tmp_path: Path) -> None:
    import re

    import pytest

    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="agent", cli_id="codex_cli", workspace_root=workspace),
    )
    events = EventBus()
    replies: list[dict[str, object]] = []
    task_states: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            replies.append(dict(event.payload))
        if event.type is EventType.AGENT_TASK_STATUS_CHANGED:
            task_states.append(dict(event.payload))

    events.subscribe(capture)
    providers = ProviderRegistry(config)

    class BackgroundConversationProvider:
        provider_id = "background_conversation_test"
        context_window_tokens = 16_384
        max_output_tokens = 2_048

        def __init__(self) -> None:
            self.decision_packs = []
            self.result_packs = []
            self.chat_packs = []

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

        def generate_reply(self, context, pack) -> str:
            del context
            if "唯一的后台对话整理器" in pack.system_prompt:
                return '{"memory_operations":[],"role_observations":[],"tendency_operations":[]}'
            if pack.request_purpose == "runtime_event_turn":
                self.result_packs.append(pack)
                return role_envelope_for(pack, "这一项已经收尾了。", affect="happy")
            assert pack.request_purpose == "conversation_turn"
            role_context = json.loads(pack.companion_state)
            agent_enabled = bool(role_context["contract"].get("agent_enabled"))
            if not agent_enabled:
                self.chat_packs.append(pack)
                return role_envelope_for(pack, "任务还在后台跑着，我们可以接着聊。")
            self.decision_packs.append(pack)
            task_source = next(
                item
                for item in role_context["sources"]["runtime_facts"]
                if item["id"] == "task_runtime"
            )
            task_ids = [
                str(item["task_id"])
                for item in task_source["content"]["tasks"]
            ]
            if pack.user_message == "开始一个长任务":
                return role_envelope_for(
                    pack,
                    "好，我先把这件事接过来，你可以继续跟我说话。",
                    route="task",
                    dialogue_act="task_ack",
                    task={
                        "goal": "长任务",
                        "instructions": "执行长任务并等待外部测试释放。",
                        "relevant_context": [],
                        "constraints": [],
                        "expected_outputs": [],
                        "missing_inputs": [],
                    },
                )
            if pack.user_message == "还没做好吗？":
                assert task_source["content"]["tasks"][0]["status"] == "running"
                return role_envelope_for(
                    pack,
                    "还在做，没有卡住；现在正执行长任务。你可以继续和我聊。",
                    route="task_control",
                    dialogue_act="task_control",
                    task_control={
                        "action": "status",
                        "task_id": task_ids[0],
                    },
                )
            if pack.user_message == "顺便把说明也补上":
                return role_envelope_for(
                    pack,
                    "这项会排在当前任务后面。",
                    route="task_control",
                    dialogue_act="task_control",
                    task_control={
                        "action": "follow_up",
                        "task_id": task_ids[0],
                        "follow_up_task": {
                            "goal": "补充说明",
                            "instructions": "完成当前任务后补充说明。",
                            "relevant_context": [
                                {"source": "current_message", "content": "补充说明"}
                            ],
                            "constraints": [],
                            "expected_outputs": [],
                            "missing_inputs": [],
                        },
                    },
                )
            raise AssertionError(f"Unexpected decision input: {pack.user_message}")

        def stream_reply(self, context, pack):
            yield self.generate_reply(context, pack)

    provider = BackgroundConversationProvider()
    providers.llm = provider
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=MemoryService(
                store=MarkdownMemoryStore(config.memory.path),
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )
    first_started = threading.Event()
    release_first = threading.Event()
    executed_goals: list[str] = []

    def run_agent(request, *, execution_token):
        del execution_token
        executed_goals.append(request.goal)
        if request.goal == "长任务":
            first_started.set()
            assert release_first.wait(timeout=5)
        return AgentTaskResult(
            goal=request.goal,
            results=[ActionResult(tool="test_cli", ok=True, output=f"{request.goal} done")],
        )

    runtime._services.agent_runtime.run = run_agent  # type: ignore[method-assign]
    try:
        started_at = time.monotonic()
        runtime.submit_user_text("开始一个长任务")
        assert time.monotonic() - started_at < 1
        assert first_started.wait(timeout=2)
        assert runtime.turn_active() is False
        execution_runtime = runtime._services.agent_runtime
        runtime.apply_config_patch({"agent": {"mode": "chat"}}, persist=False)
        assert runtime.config.agent.mode == "chat"
        assert runtime._services.agent_runtime is execution_runtime
        decisions_before_companion_chat = len(provider.decision_packs)
        runtime.submit_user_text("陪我聊两句")
        assert replies[-1]["content"] == "任务还在后台跑着，我们可以接着聊。"
        assert len(provider.decision_packs) == decisions_before_companion_chat
        assert [pack.request_purpose for pack in provider.chat_packs] == [
            "conversation_turn",
        ]
        assert "running" in provider.chat_packs[-1].companion_state
        runtime.apply_config_patch({"agent": {"mode": "agent"}}, persist=False)
        assert runtime._services.agent_runtime is execution_runtime
        with pytest.raises(RuntimeError, match="background task"):
            runtime.apply_config_patch(
                {"agent": {"workspace_root": str(tmp_path / "other-workspace")}},
                persist=False,
            )
        assert runtime.config.agent.workspace_root == workspace

        runtime.submit_user_text("还没做好吗？")
        assert replies[-1]["content"] == "还在做，没有卡住；现在正执行长任务。你可以继续和我聊。"
        assert release_first.is_set() is False

        runtime.submit_user_text("顺便把说明也补上")
        snapshots = runtime.active_agent_tasks()
        assert [item["status"] for item in snapshots] == ["running", "queued"]
        assert [item["goal"] for item in snapshots] == ["长任务", "补充说明"]

        release_first.set()
        assert runtime.wait_for_agent_tasks(timeout=5)
        assert executed_goals == ["长任务", "补充说明"]
        assert len(provider.result_packs) == 2
        assert [item["status"] for item in task_states if item["status"] == "completed"] == [
            "completed",
            "completed",
        ]
        assert len([item for item in replies if item["phase"] == "task_result"]) == 2
    finally:
        release_first.set()
        _shutdown_runtime(runtime)


def test_task_control_can_cancel_active_background_task(tmp_path: Path) -> None:
    import re

    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
            agent=AgentSection(mode="agent", cli_id="codex_cli", workspace_root=tmp_path / "workspace"),
    )
    events = EventBus()
    replies: list[dict[str, object]] = []
    states: list[str] = []
    events.subscribe(
        lambda event: replies.append(dict(event.payload))
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED
        else states.append(str(event.payload.get("status") or ""))
        if event.type is EventType.AGENT_TASK_STATUS_CHANGED
        else None
    )
    providers = ProviderRegistry(config)

    class CancelProvider:
        provider_id = "cancel_control_test"
        context_window_tokens = 16_384
        max_output_tokens = 2_048

        def start(self) -> None: pass
        def stop(self) -> None: pass

        def generate_reply(self, context, pack) -> str:
            del context
            if "唯一的后台对话整理器" in pack.system_prompt:
                return '{"memory_operations":[],"role_observations":[],"tendency_operations":[]}'
            assert pack.request_purpose == "conversation_turn"
            if pack.user_message == "开始":
                return role_envelope_for(
                    pack,
                    "我先开始处理。",
                    route="task",
                    dialogue_act="task_ack",
                    task={
                        "goal": "可取消任务",
                        "instructions": "等待取消。",
                        "relevant_context": [],
                        "constraints": [],
                        "expected_outputs": [],
                        "missing_inputs": [],
                    },
                )
            task_id = re.search(r"task_[0-9a-f]{12}", pack.companion_state)
            assert task_id is not None
            return role_envelope_for(
                pack,
                "好，我正在把它停下来。",
                route="task_control",
                dialogue_act="task_control",
                task_control={"action": "cancel", "task_id": task_id.group(0)},
            )

        def stream_reply(self, context, pack):
            yield self.generate_reply(context, pack)

    providers.llm = CancelProvider()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=MemoryService(
                store=MarkdownMemoryStore(config.memory.path),
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )
    running = threading.Event()
    cancelled = threading.Event()

    def run_agent(request, *, execution_token):
        del request, execution_token
        running.set()
        assert cancelled.wait(timeout=5)
        return AgentTaskResult(
            goal="可取消任务",
            results=[
                ActionResult(
                    tool="test_cli",
                    ok=False,
                    error="cancelled",
                    error_type="interrupted",
                )
            ],
        )

    runtime._services.agent_runtime.run = run_agent  # type: ignore[method-assign]
    runtime._services.agent_runtime.cancel = lambda: (cancelled.set() or True)  # type: ignore[method-assign]
    try:
        runtime.submit_user_text("开始")
        assert running.wait(timeout=2)
        runtime.submit_user_text("先停一下")
        assert runtime.wait_for_agent_tasks(timeout=5)
        assert replies[-1]["content"] == "好，我正在把它停下来。"
        assert "cancelled" in states
        assert [item["phase"] for item in replies] == ["task_ack", "final"]
    finally:
        cancelled.set()
        _shutdown_runtime(runtime)


def test_task_control_can_answer_pending_cli_permission(tmp_path: Path) -> None:
    import re

    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
            agent=AgentSection(mode="agent", cli_id="codex_cli", workspace_root=tmp_path / "workspace"),
    )
    events = EventBus()
    replies: list[str] = []
    events.subscribe(
        lambda event: replies.append(str(event.payload.get("content") or ""))
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED
        else None
    )
    providers = ProviderRegistry(config)

    class PermissionProvider:
        provider_id = "permission_control_test"
        context_window_tokens = 16_384
        max_output_tokens = 2_048

        def start(self) -> None: pass
        def stop(self) -> None: pass

        def generate_reply(self, context, pack) -> str:
            del context
            if "唯一的后台对话整理器" in pack.system_prompt:
                return '{"memory_operations":[],"role_observations":[],"tendency_operations":[]}'
            if pack.request_purpose == "runtime_event_turn":
                return role_envelope_for(pack, "授权后的操作完成了。", affect="happy")
            assert pack.request_purpose == "conversation_turn"
            if pack.user_message == "执行需要授权的任务":
                return role_envelope_for(
                    pack,
                    "我先开始，遇到需要你确认的地方会告诉你。",
                    route="task",
                    dialogue_act="task_ack",
                    task={
                        "goal": "授权任务",
                        "instructions": "等待用户授权后完成。",
                        "relevant_context": [],
                        "constraints": [],
                        "expected_outputs": [],
                        "missing_inputs": [],
                    },
                )
            assert "status: waiting_permission" in pack.companion_state
            assert "permission_options: yes, no" in pack.companion_state
            task_id = re.search(r"task_[0-9a-f]{12}", pack.companion_state)
            assert task_id is not None
            return role_envelope_for(
                pack,
                "好，我已经按你的意思允许这一次了。",
                route="task_control",
                dialogue_act="task_control",
                task_control={
                    "action": "respond_permission",
                    "task_id": task_id.group(0),
                    "permission_answer": "yes",
                },
            )

        def stream_reply(self, context, pack):
            yield self.generate_reply(context, pack)

    providers.llm = PermissionProvider()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=MemoryService(
                store=MarkdownMemoryStore(config.memory.path),
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )
    permission_requested = threading.Event()
    permission_answered = threading.Event()
    answers: list[tuple[str, str]] = []

    def run_agent(request, *, execution_token):
        del execution_token
        events.publish(
            EventType.AGENT_CLI_PERMISSION_REQUIRED,
                {
                    "task_id": request.task_id,
                    "question_id": "permission-1",
                "text": "允许写入文件吗？",
                "options": ["yes", "no"],
                "options_raw": [
                    {"label": "允许一次", "value": "yes"},
                    {"label": "拒绝", "value": "no"},
                ],
            },
        )
        permission_requested.set()
        assert permission_answered.wait(timeout=5)
        return AgentTaskResult(
            goal=request.goal,
            results=[ActionResult(tool="test_cli", ok=True, output="done")],
        )

    def answer_permission(question_id: str, answer: str) -> bool:
        answers.append((question_id, answer))
        permission_answered.set()
        return True

    runtime._services.agent_runtime.run = run_agent  # type: ignore[method-assign]
    runtime._services.agent_runtime.answer_permission = answer_permission  # type: ignore[method-assign]
    try:
        runtime.submit_user_text("执行需要授权的任务")
        assert permission_requested.wait(timeout=2)
        runtime.submit_user_text("可以，允许吧")
        assert runtime.wait_for_agent_tasks(timeout=5)
        assert answers == [("permission-1", "yes")]
        assert "好，我已经按你的意思允许这一次了。" in replies
        assert "授权后的操作完成了。" in replies
    finally:
        permission_answered.set()
        _shutdown_runtime(runtime)


def test_runtime_updates_agent_settings_without_restart(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="chat", workspace_root=tmp_path),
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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )

    runtime.update_agent_settings(
        mode="agent",
        cli_id="lumina_cli",
        auth_mode="api",
        workspace_root=workspace,
    )

    assert runtime.config.agent.mode == "agent"
    assert runtime.config.agent.cli_id == "lumina_cli"
    assert runtime.config.agent.workspace_root == workspace
    assert runtime._services.agent_runtime.available_tools() == ["lumina_cli"]

def test_action_executor_allows_outside_reads_but_rejects_outside_mutations(tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside.txt"
    outside.write_text("reference", encoding="utf-8")
    relative_outside = f"../{outside.name}"
    executor = ActionExecutor(workspace_root=tmp_path)

    result = executor.execute(AgentAction("read_text", {"path": relative_outside}))
    write_result = executor.execute(
        AgentAction("write_text", {"path": relative_outside, "content": "no"})
    )
    delete_result = executor.execute(AgentAction("delete_path", {"path": relative_outside}))
    move_result = executor.execute(
        AgentAction("move_path", {"source": "inside.txt", "target": relative_outside})
    )

    assert result.ok is True
    assert result.output == "reference"
    assert write_result.ok is False
    assert write_result.error_type == "workspace_boundary"
    assert "escapes agent workspace" in write_result.error
    assert delete_result.ok is False
    assert delete_result.error_type == "workspace_boundary"
    assert "escapes agent workspace" in delete_result.error
    assert move_result.ok is False
    assert move_result.error_type == "workspace_boundary"
    assert "escapes agent workspace" in move_result.error
    assert outside.read_text(encoding="utf-8") == "reference"

def test_action_executor_writes_text_inside_workspace(tmp_path: Path) -> None:
    executor = ActionExecutor(workspace_root=tmp_path)

    result = executor.execute(
        AgentAction("write_text", {"path": "notes/plan.txt", "content": "hello"})
    )

    assert result.ok is True
    assert result.output == "Wrote notes/plan.txt"
    assert (tmp_path / "notes" / "plan.txt").read_text(encoding="utf-8") == "hello"

def test_action_executor_moves_and_deletes_inside_workspace(tmp_path: Path) -> None:
    source = tmp_path / "notes" / "draft.txt"
    source.parent.mkdir()
    source.write_text("draft", encoding="utf-8")
    executor = ActionExecutor(workspace_root=tmp_path)

    move_result = executor.execute(
        AgentAction("move_path", {"source": "notes/draft.txt", "target": "archive/draft.txt"})
    )
    delete_result = executor.execute(AgentAction("delete_path", {"path": "archive/draft.txt"}))
    delete_root = executor.execute(AgentAction("delete_path", {"path": "."}))

    assert move_result.ok is True
    assert move_result.output == "Moved notes/draft.txt to archive/draft.txt"
    assert not source.exists()
    assert not (tmp_path / "archive" / "draft.txt").exists()
    assert delete_result.ok is True
    assert delete_result.output == "Deleted archive/draft.txt"
    assert delete_root.ok is False
    assert delete_root.error_type == "workspace_boundary"
    assert "workspace root" in delete_root.error


def test_action_executor_move_rejects_existing_exact_target_without_merging(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.txt"
    source.write_text("source", encoding="utf-8")
    target = tmp_path / "archive"
    target.mkdir()
    existing = target / source.name
    existing.write_text("existing", encoding="utf-8")
    executor = ActionExecutor(workspace_root=tmp_path)

    result = executor.execute(
        AgentAction(
            "move_path",
            {"source": source.name, "target": target.name},
        )
    )

    assert result.ok is False
    assert result.error_type == "already_exists"
    assert source.read_text(encoding="utf-8") == "source"
    assert existing.read_text(encoding="utf-8") == "existing"


def test_action_executor_refuses_mutation_through_workspace_symlink(
    tmp_path: Path,
) -> None:
    real_directory = tmp_path / "real"
    real_directory.mkdir()
    protected = real_directory / "protected.txt"
    protected.write_text("keep", encoding="utf-8")
    link = tmp_path / "linked"
    try:
        link.symlink_to(real_directory, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"directory symlinks are unavailable: {exc}")
    executor = ActionExecutor(workspace_root=tmp_path)

    write_result = executor.execute(
        AgentAction(
            "write_text",
            {"path": "linked/new.txt", "content": "must not write"},
        )
    )
    delete_result = executor.execute(
        AgentAction("delete_path", {"path": "linked"})
    )
    move_result = executor.execute(
        AgentAction(
            "move_path",
            {"source": "linked/protected.txt", "target": "moved.txt"},
        )
    )

    assert write_result.ok is False
    assert write_result.error_type == "workspace_boundary"
    assert delete_result.ok is False
    assert delete_result.error_type == "workspace_boundary"
    assert move_result.ok is False
    assert move_result.error_type == "workspace_boundary"
    assert protected.read_text(encoding="utf-8") == "keep"
    assert not (real_directory / "new.txt").exists()
    assert link.is_symlink()


def test_action_executor_requires_explicit_recursive_delete_for_non_empty_directory(tmp_path: Path) -> None:
    directory = tmp_path / "archive"
    directory.mkdir()
    (directory / "draft.txt").write_text("draft", encoding="utf-8")
    executor = ActionExecutor(workspace_root=tmp_path)

    blocked = executor.execute(AgentAction("delete_path", {"path": "archive"}))

    assert blocked.ok is False
    assert blocked.error_type == "permission_denied"
    assert "recursive=true" in blocked.error
    assert directory.exists()

    deleted = executor.execute(AgentAction("delete_path", {"path": "archive", "recursive": True}))

    assert deleted.ok is True
    assert deleted.output == "Deleted archive"
    assert not directory.exists()

def test_action_executor_honors_success_exit_codes(tmp_path: Path) -> None:
    executor = ActionExecutor(workspace_root=tmp_path, allow_shell=True)

    result = executor.execute(
        AgentAction(
            "run_command",
            {
                "command": ["python", "-c", "import sys; sys.exit(7)"],
                "success_exit_codes": [7],
            },
        )
    )

    assert result.ok is True
    assert result.exit_code == 7


def test_action_executor_disables_shell_unless_caller_proves_a_sandbox(
    tmp_path: Path,
) -> None:
    executor = ActionExecutor(workspace_root=tmp_path)

    result = executor.execute(
        AgentAction("run_command", {"command": ["python", "-c", "print('no')"]})
    )

    assert result.ok is False
    assert result.error_type == "permission_denied"
    assert result.error == "Shell command execution is disabled."

def test_action_executor_passes_command_environment(tmp_path: Path) -> None:
    executor = ActionExecutor(workspace_root=tmp_path, allow_shell=True)

    result = executor.execute(
        AgentAction(
            "run_command",
            {
                "command": ["python", "-c", "import os; print(os.environ['LUMINA_TEST_VALUE'])"],
                "env": {"LUMINA_TEST_VALUE": "from-env"},
            },
        )
    )
    invalid_env = executor.execute(
        AgentAction(
            "run_command",
            {
                "command": ["python", "-c", "print('should-not-run')"],
                "env": {"LUMINA_TEST_VALUE": 123},
            },
        )
    )

    assert result.ok is True
    assert result.output == "from-env"
    assert invalid_env.ok is False
    assert invalid_env.exit_code is None
    assert invalid_env.error_type == "invalid_arguments"
    assert "env" in invalid_env.error
    assert invalid_env.output == ""

def test_action_executor_rejects_command_paths_outside_workspace(tmp_path: Path) -> None:
    executor = ActionExecutor(workspace_root=tmp_path, allow_shell=True)
    outside = tmp_path.parent / "outside-command.txt"

    absolute_result = executor.execute(
        AgentAction(
            "run_command",
            {"command": ["python", "-c", f"open(r'{outside}', 'w').write('no')"]},
        )
    )
    parent_result = executor.execute(
        AgentAction(
            "run_command",
            {"command": ["python", "-c", "open('../outside-command.txt', 'w').write('no')"]},
        )
    )

    assert absolute_result.ok is False
    assert absolute_result.error_type == "workspace_boundary"
    assert "escapes agent workspace" in absolute_result.error
    assert parent_result.ok is False
    assert parent_result.error_type == "workspace_boundary"
    assert "escapes agent workspace" in parent_result.error
    assert not outside.exists()


def test_action_executor_allows_installed_executable_outside_workspace(
    tmp_path: Path,
) -> None:
    executor = ActionExecutor(workspace_root=tmp_path, allow_shell=True)

    result = executor.execute(
        AgentAction(
            "run_command",
            {"command": [sys.executable, "-c", "print('managed interpreter')"]},
        )
    )

    assert result.ok is True
    assert result.output == "managed interpreter"


@pytest.mark.parametrize(
    "timeout",
    [float("nan"), float("inf"), float("-inf"), 0, -1, "nan", "inf"],
)
def test_action_executor_rejects_non_finite_or_non_positive_timeout(
    tmp_path: Path,
    timeout: object,
) -> None:
    executor = ActionExecutor(workspace_root=tmp_path, allow_shell=True)

    result = executor.execute(
        AgentAction(
            "run_command",
            {
                "command": [sys.executable, "-c", "print('must not run')"],
                "timeout_seconds": timeout,
            },
        )
    )

    assert result.ok is False
    assert result.error_type == "invalid_arguments"
    assert result.exit_code is None


def test_agent_backend_requires_existing_authorized_workspace_without_creating_it(
    tmp_path: Path,
    monkeypatch,
) -> None:
    stub_lumina_cli_runtime_available(monkeypatch)
    missing = tmp_path / "missing-workspace"
    runtime = AgentRuntimeService(
        cli_id="lumina_cli",
        events=EventBus(),
        workspace_root=missing,
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=30,
        cli_config=CliProviderConfig(
            base_url="https://example.invalid/v1",
            api_key="secret",
            model="lumina-test-model",
        ),
        permission_mode="plan",
    )

    assert runtime.engine == "lumina_cli"
    assert not missing.exists()
    status = runtime.capability_status()
    assert status["available"] is False
    assert status["reason"] == "config_missing"
    assert "Authorized workspace does not exist" in status["detail"]


def test_frozen_external_process_environment_restores_host_search_paths(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import lumina_lite.subprocess_environment as process_environment

    bundle = tmp_path / "bundle"
    bundle_bin = bundle / "bin"
    host_bin = tmp_path / "host-bin"
    calls: list[str | None] = []
    monkeypatch.setattr(process_environment.sys, "frozen", True, raising=False)
    monkeypatch.setattr(
        process_environment.sys,
        "_MEIPASS",
        str(bundle),
        raising=False,
    )
    monkeypatch.setattr(process_environment.os, "name", "nt")
    monkeypatch.setattr(
        process_environment,
        "_set_windows_dll_directory",
        lambda value: calls.append(value),
    )
    environment = {
        "PATH": os.pathsep.join((str(bundle), str(bundle_bin), str(host_bin))),
        "LD_LIBRARY_PATH": "bundled-libraries",
        "LD_LIBRARY_PATH_ORIG": "host-libraries",
    }

    with process_environment.external_process_environment(
        ["codex", "--version"],
        env=environment,
    ) as child_env:
        assert child_env is not None
        assert child_env["PATH"] == str(host_bin)
        assert child_env["LD_LIBRARY_PATH"] == "host-libraries"
        assert calls == [None]

    assert calls == [None, str(bundle.resolve())]


def test_execution_lifecycle_uses_hidden_process_group_and_agent_stdio(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import lumina_lite.subprocess_environment as process_environment
    from lumina_lite.companion.execution_lifecycle import ExecutionLifecycle

    captured: dict[str, object] = {}

    class FakeProcess:
        pass

    def fake_popen(command, **options):
        captured["command"] = list(command)
        captured.update(options)
        return FakeProcess()

    monkeypatch.setattr(process_environment.subprocess, "Popen", fake_popen)
    lifecycle = ExecutionLifecycle()
    token = lifecycle.prepare()

    process = lifecycle.start_process(
        token,
        ["fake-agent.exe"],
        cwd=tmp_path,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    assert process is not None
    assert captured["stdin"] is subprocess.PIPE
    assert captured["stdout"] is subprocess.PIPE
    assert captured["stderr"] is subprocess.PIPE
    flags = int(captured.get("creationflags") or 0)
    assert flags & getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    assert flags & getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_real_cli_output_transport_bounds_queue_and_reports_omitted_text(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_cli_transport import CliStreamRouter
    from lumina_lite.companion.agent_models import CliRunState
    from lumina_lite.companion.agent_process import (
        CLI_STREAM_QUEUE_LINES,
        start_cli_process,
    )
    from lumina_lite.companion.execution_lifecycle import ExecutionLifecycle

    lifecycle = ExecutionLifecycle()
    token = lifecycle.prepare()
    session = start_cli_process(
        lifecycle,
        token,
        [
            sys.executable,
            "-c",
            "for index in range(200): print(f'{index:03d}:' + 'x' * 2000, flush=True)",
        ],
        cwd=tmp_path,
        env=dict(os.environ),
        timeout_seconds=10,
    )
    assert session is not None
    assert session.process.wait(timeout=10) == 0
    session.stdout_thread.join(timeout=2)
    assert not session.stdout_thread.is_alive()
    assert session.stdout_queue.qsize() <= CLI_STREAM_QUEUE_LINES

    state = CliRunState()
    router = CliStreamRouter(engine="test-cli", events=EventBus())
    router.drain(session.stdout_queue, state, lambda _message, _state: None)
    session.finish()

    assert state.output_parts
    assert state.output_omitted > 0
    assert "cli output truncated" in state.output


def test_real_cli_output_transport_preserves_terminal_result_after_flood(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_cli_transport import CliStreamRouter
    from lumina_lite.companion.agent_models import CliRunState
    from lumina_lite.companion.agent_process import (
        CLI_STREAM_QUEUE_LINES,
        start_cli_process,
    )
    from lumina_lite.companion.execution_lifecycle import ExecutionLifecycle

    lifecycle = ExecutionLifecycle()
    token = lifecycle.prepare()
    script = "\n".join(
        (
            "import json",
            "for index in range(200):",
            "    print(f'progress-{index:03d}', flush=True)",
            "print(json.dumps({'type': 'result', 'result': 'done'}), flush=True)",
        )
    )
    session = start_cli_process(
        lifecycle,
        token,
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=dict(os.environ),
        timeout_seconds=10,
    )
    assert session is not None
    assert session.process.wait(timeout=10) == 0
    session.stdout_thread.join(timeout=2)
    assert not session.stdout_thread.is_alive()
    assert session.stdout_queue.qsize() <= CLI_STREAM_QUEUE_LINES

    result_messages: list[dict[str, object]] = []
    state = CliRunState()
    router = CliStreamRouter(engine="test-cli", events=EventBus())
    router.drain(
        session.stdout_queue,
        state,
        lambda message, _state: result_messages.append(message),
    )
    session.finish()

    assert result_messages[-1] == {"type": "result", "result": "done"}
    assert state.output_omitted > 0


def test_cli_stream_reader_discards_one_oversized_protocol_line_whole() -> None:
    import io

    from lumina_lite.companion.agent_cli_transport import CliStreamRouter
    from lumina_lite.companion.agent_models import CliRunState
    from lumina_lite.companion.agent_process import (
        CLI_STREAM_LINE_CHARS,
        StreamQueue,
        _start_stream_reader,
    )

    lines = StreamQueue("stdout")
    reader = _start_stream_reader(
        io.StringIO("x" * (CLI_STREAM_LINE_CHARS + 10) + "\nvisible\n"),
        lines,
    )
    reader.join(timeout=2)
    assert not reader.is_alive()

    state = CliRunState()
    CliStreamRouter(engine="test-cli", events=EventBus()).drain(
        lines,
        state,
        lambda _message, _state: None,
    )

    assert state.output_parts == ["visible"]
    assert state.output_omitted >= CLI_STREAM_LINE_CHARS + 10


def test_external_process_capture_keeps_head_and_tail_with_bounded_memory() -> None:
    from lumina_lite.subprocess_environment import (
        EXTERNAL_CAPTURE_LIMIT,
        run_external_process,
    )

    completed = run_external_process(
        [
            sys.executable,
            "-c",
            (
                "import sys;"
                "sys.stdout.write('STDOUT_HEAD\\n'+'x'*1300000+'\\nSTDOUT_TAIL');"
                "sys.stderr.write('STDERR_HEAD\\n'+'y'*1200000+'\\nSTDERR_TAIL')"
            ),
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert completed.returncode == 0
    assert len(completed.stdout) <= EXTERNAL_CAPTURE_LIMIT + 100
    assert len(completed.stderr) <= EXTERNAL_CAPTURE_LIMIT + 100
    assert completed.stdout.startswith("STDOUT_HEAD")
    assert completed.stdout.endswith("STDOUT_TAIL")
    assert completed.stderr.startswith("STDERR_HEAD")
    assert completed.stderr.endswith("STDERR_TAIL")
    assert "external process output truncated" in completed.stdout
    assert "external process output truncated" in completed.stderr


def test_external_process_timeout_exposes_only_bounded_partial_output() -> None:
    from lumina_lite.subprocess_environment import (
        EXTERNAL_CAPTURE_LIMIT,
        run_external_process,
    )

    with pytest.raises(subprocess.TimeoutExpired) as captured:
        run_external_process(
            [
                sys.executable,
                "-c",
                (
                    "import sys,time;"
                    "sys.stdout.write('HEAD\\n'+'x'*1300000+'\\nTAIL');"
                    "sys.stdout.flush();"
                    "time.sleep(30)"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=0.5,
        )

    output = captured.value.stdout
    assert isinstance(output, str)
    assert len(output) <= EXTERNAL_CAPTURE_LIMIT + 100
    assert output.startswith("HEAD")
    assert output.endswith("TAIL")
    assert "external process output truncated" in output


def test_action_executor_classifies_not_found_and_command_failures(tmp_path: Path) -> None:
    executor = ActionExecutor(workspace_root=tmp_path, allow_shell=True)

    missing = executor.execute(AgentAction("read_text", {"path": "missing.txt"}))
    command = executor.execute(
        AgentAction(
            "run_command",
            {"command": ["python", "-c", "import sys; print('bad'); sys.exit(3)"]},
        )
    )
    tests = executor.execute(
        AgentAction(
            "run_command",
            {"command": ["python", "-c", "import sys; print('short test summary info'); sys.exit(1)"]},
        )
    )
    dependency = executor.execute(
        AgentAction(
            "run_command",
            {
                "command": [
                    "python",
                    "-c",
                    "import definitely_missing_lumina_dependency_12345",
                ]
            },
        )
    )

    assert missing.ok is False
    assert missing.error_type == "not_found"
    assert command.ok is False
    assert command.error_type == "command_failed"
    assert command.exit_code == 3
    assert "bad" in command.error
    assert tests.ok is False
    assert tests.error_type == "test_failed"
    assert dependency.ok is False
    assert dependency.error_type == "dependency_missing"
    assert "No module named" in dependency.error

def test_action_executor_rejects_invalid_success_exit_codes(tmp_path: Path) -> None:
    executor = ActionExecutor(workspace_root=tmp_path, allow_shell=True)

    not_a_list = executor.execute(
        AgentAction(
            "run_command",
            {
                "command": ["python", "-c", "print('should-not-run')"],
                "success_exit_codes": "0",
            },
        )
    )
    bad_item = executor.execute(
        AgentAction(
            "run_command",
            {
                "command": ["python", "-c", "print('should-not-run')"],
                "success_exit_codes": ["ok"],
            },
        )
    )

    assert not_a_list.ok is False
    assert not_a_list.exit_code is None
    assert "success_exit_codes" in not_a_list.error
    assert not_a_list.output == ""
    assert bad_item.ok is False
    assert bad_item.exit_code is None
    assert "success_exit_codes" in bad_item.error
    assert bad_item.output == ""

def test_action_executor_limits_command_output(tmp_path: Path) -> None:
    executor = ActionExecutor(workspace_root=tmp_path, allow_shell=True)

    result = executor.execute(
        AgentAction(
            "run_command",
            {
                "command": [
                    "python",
                    "-c",
                    "import sys; sys.stdout.write('HEAD' + 'x' * 50 + 'TAIL')",
                ],
                "output_limit": 20,
            },
        )
    )
    invalid_limit = executor.execute(
        AgentAction(
            "run_command",
            {
                "command": ["python", "-c", "print('should-not-run')"],
                "output_limit": 0,
            },
        )
    )

    assert result.ok is True
    assert result.output.startswith("HEAD")
    assert "truncated 38 chars; final output follows" in result.output
    assert result.output.endswith("TAIL")
    assert invalid_limit.ok is False
    assert "output_limit" in invalid_limit.error
    assert invalid_limit.output == ""

def test_action_executor_limits_text_tool_output(tmp_path: Path) -> None:
    (tmp_path / "large.txt").write_text("x" * 50, encoding="utf-8")
    directory = tmp_path / "many"
    directory.mkdir()
    for index in range(10):
        (directory / f"entry_{index:02d}.txt").write_text("", encoding="utf-8")
    executor = ActionExecutor(workspace_root=tmp_path)

    text_result = executor.execute(
        AgentAction("read_text", {"path": "large.txt", "output_limit": 12})
    )
    list_result = executor.execute(AgentAction("list_dir", {"path": "many", "output_limit": 20}))
    invalid_text_limit = executor.execute(
        AgentAction("read_text", {"path": "large.txt", "output_limit": 0})
    )
    invalid_list_limit = executor.execute(
        AgentAction("list_dir", {"path": "many", "output_limit": "nope"})
    )

    assert text_result.ok is True
    assert text_result.output.startswith("xxxxxxxxxxxx")
    assert "truncated" in text_result.output
    assert list_result.ok is True
    assert list_result.output.startswith("entry_00.txt")
    assert "truncated" in list_result.output
    assert invalid_text_limit.ok is False
    assert "output_limit" in invalid_text_limit.error
    assert invalid_text_limit.output == ""
    assert invalid_list_limit.ok is False
    assert "output_limit" in invalid_list_limit.error
    assert invalid_list_limit.output == ""


def test_action_executor_reads_only_the_bounded_file_prefix(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from lumina_lite.companion.action_executor import MAX_OUTPUT_LIMIT

    target = tmp_path / "very-large.txt"
    target.write_bytes(b"HEAD" + b"x" * 2_000_000 + b"TAIL")
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda *_args, **_kwargs: pytest.fail(
            "read_text would allocate the complete file"
        ),
    )
    executor = ActionExecutor(workspace_root=tmp_path)

    result = executor.execute(
        AgentAction("read_text", {"path": target.name, "output_limit": 32})
    )
    excessive = executor.execute(
        AgentAction(
            "read_text",
            {"path": target.name, "output_limit": MAX_OUTPUT_LIMIT + 1},
        )
    )

    assert result.ok is True
    assert result.output.startswith("HEAD")
    assert "truncated after 32 chars" in result.output
    assert "file size 2000008 bytes" in result.output
    assert excessive.ok is False
    assert str(MAX_OUTPUT_LIMIT) in excessive.error


def test_action_executor_can_cancel_a_large_directory_scan(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import lumina_lite.companion.action_executor as action_executor_module

    started = threading.Event()
    release = threading.Event()

    class Entry:
        def __init__(self, index: int) -> None:
            self.name = f"entry_{index:08d}"

        def is_dir(self) -> bool:
            return False

    class Entries:
        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def __iter__(self):
            for index in range(100_000):
                if index == 0:
                    started.set()
                    release.wait(2)
                yield Entry(index)

    monkeypatch.setattr(
        action_executor_module.os,
        "scandir",
        lambda _path: Entries(),
    )
    executor = ActionExecutor(workspace_root=tmp_path)
    results: list[ActionResult] = []
    worker = threading.Thread(
        target=lambda: results.append(
            executor.execute(AgentAction("list_dir", {"path": "."}))
        ),
        daemon=True,
    )
    worker.start()
    assert started.wait(1)

    assert executor.cancel() is True
    release.set()
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert results and results[0].error_type == "interrupted"


def test_runtime_never_exposes_shell_agent_tool_to_user_tasks(tmp_path: Path) -> None:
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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )

    assert runtime._services.agent_runtime.available_tools() == ["lumina_cli"]

    assert runtime.config.agent.permission_mode == "plan"

def test_new_memory_service_starts_without_agent_generated_items(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    empty_page = memory.memory_items_page(
        status="",
        page=1,
        page_size=1,
    )
    assert empty_page["items"] == []
    assert empty_page["total"] == 0


def test_action_executor_rejects_string_recursive_without_deleting_directory(
    tmp_path: Path,
) -> None:
    target = tmp_path / "archive"
    target.mkdir()
    kept = target / "kept.txt"
    kept.write_text("keep", encoding="utf-8")
    executor = ActionExecutor(workspace_root=tmp_path)

    result = executor.execute(
        AgentAction(
            "delete_path",
            {"path": "archive", "recursive": "false"},
        )
    )

    assert result.ok is False
    assert result.error_type == "invalid_arguments"
    assert "boolean" in result.error
    assert kept.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("value", [True, 1.5, "12"])
def test_action_executor_rejects_non_integer_output_limit(
    tmp_path: Path,
    value: object,
) -> None:
    source = tmp_path / "source.txt"
    source.write_text("content", encoding="utf-8")
    executor = ActionExecutor(workspace_root=tmp_path)

    result = executor.execute(
        AgentAction(
            "read_text",
            {"path": "source.txt", "output_limit": value},
        )
    )

    assert result.ok is False
    assert result.error_type == "invalid_arguments"


@pytest.mark.parametrize(
    ("action", "message"),
    [
        (
            AgentAction(
                "write_text",
                {"path": "target.txt", "content": "no", "legacy_append": True},
            ),
            "unknown arguments",
        ),
        (
            AgentAction("write_text", {"path": "target.txt"}),
            "missing required",
        ),
        (
            AgentAction("read_text", {"path": 123}),
            "path must be",
        ),
        (
            AgentAction("legacy_write", {"path": "target.txt", "content": "no"}),
            "Unknown agent tool",
        ),
    ],
)
def test_action_executor_rejects_noncanonical_actions_before_mutation(
    tmp_path: Path,
    action: AgentAction,
    message: str,
) -> None:
    executor = ActionExecutor(workspace_root=tmp_path)

    result = executor.execute(action)

    assert result.ok is False
    assert message in result.error
    assert not (tmp_path / "target.txt").exists()


def test_action_executor_bounds_write_and_process_arguments(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.action_executor import (
        MAX_COMMAND_PARTS,
        MAX_ENVIRONMENT_ITEMS,
        MAX_WRITE_CONTENT_BYTES,
    )

    executor = ActionExecutor(workspace_root=tmp_path, allow_shell=True)
    oversized_write = executor.execute(
        AgentAction(
            "write_text",
            {
                "path": "oversized.txt",
                "content": "x" * (MAX_WRITE_CONTENT_BYTES + 1),
            },
        )
    )
    oversized_command = executor.execute(
        AgentAction(
            "run_command",
            {"command": ["python", *(["x"] * MAX_COMMAND_PARTS)]},
        )
    )
    oversized_environment = executor.execute(
        AgentAction(
            "run_command",
            {
                "command": ["python", "-c", "print('must not run')"],
                "env": {
                    f"LUMINA_TEST_{index}": "x"
                    for index in range(MAX_ENVIRONMENT_ITEMS + 1)
                },
            },
        )
    )

    assert oversized_write.error_type == "invalid_arguments"
    assert oversized_command.error_type == "invalid_arguments"
    assert oversized_environment.error_type == "invalid_arguments"
    assert not (tmp_path / "oversized.txt").exists()


@pytest.mark.parametrize("value", [[True], [1.5], ["0"]])
def test_action_executor_rejects_non_integer_success_exit_codes(
    tmp_path: Path,
    value: object,
) -> None:
    marker = tmp_path / "must-not-run.txt"
    executor = ActionExecutor(workspace_root=tmp_path, allow_shell=True)

    result = executor.execute(
        AgentAction(
            "run_command",
            {
                "command": [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; Path('must-not-run.txt').write_text('ran')",
                ],
                "success_exit_codes": value,
            },
        )
    )

    assert result.ok is False
    assert result.error_type == "invalid_arguments"
    assert not marker.exists()


@pytest.mark.parametrize("value", [True, "1"])
def test_action_executor_rejects_non_numeric_timeout_type(
    tmp_path: Path,
    value: object,
) -> None:
    marker = tmp_path / "must-not-run.txt"
    executor = ActionExecutor(workspace_root=tmp_path, allow_shell=True)

    result = executor.execute(
        AgentAction(
            "run_command",
            {
                "command": [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; Path('must-not-run.txt').write_text('ran')",
                ],
                "timeout_seconds": value,
            },
        )
    )

    assert result.ok is False
    assert result.error_type == "invalid_arguments"
    assert not marker.exists()


@pytest.mark.parametrize(
    ("cli_id", "home_environment_key", "home_name"),
    [
        ("codex_cli", "CODEX_HOME", "codex-home"),
        ("grok_build", "GROK_HOME", "grok-home"),
    ],
)
def test_external_cli_device_login_uses_only_lumina_owned_home(
    tmp_path: Path,
    monkeypatch,
    cli_id: str,
    home_environment_key: str,
    home_name: str,
) -> None:
    from lumina_lite.companion.agent_account import AgentAccountStatus

    default_home = tmp_path / "default-home"
    default_auth = default_home / f".{home_name.removesuffix('-home')}" / "auth.json"
    default_auth.parent.mkdir(parents=True)
    default_auth.write_text('{"must_not_copy": true}', encoding="utf-8")
    monkeypatch.setenv("HOME", str(default_home))
    monkeypatch.setenv("USERPROFILE", str(default_home))

    runtime = AgentRuntimeService(
        cli_id=cli_id,
        events=EventBus(),
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        auth_mode="account",
    )
    backend = runtime._backend
    backend._command = lambda: [sys.executable]  # type: ignore[method-assign]
    captured_environment = tmp_path / "child-environment.json"
    login_script = tmp_path / "fake-device-login.py"
    login_script.write_text(
        "\n".join(
            [
                "import json, os, sys",
                "from pathlib import Path",
                "keys = ['CODEX_HOME', 'GROK_HOME', 'HOME', 'USERPROFILE']",
                "Path(sys.argv[1]).write_text(json.dumps({key: os.environ.get(key, '') for key in keys}))",
                "print('Visit https://login.example/device', flush=True)",
                "print('Enter code ABCD-EFGH', flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    backend._account_login_command = (  # type: ignore[method-assign]
        lambda executable: [
            executable,
            str(login_script),
            str(captured_environment),
        ]
    )
    probe_count = 0

    def probe(_executable: str) -> AgentAccountStatus:
        nonlocal probe_count
        probe_count += 1
        if probe_count == 1:
            return backend._new_account_status(
                phase="logged_out",
                reason_code="dedicated_account_login_required",
            )
        return backend._new_account_status(
            phase="authenticated",
            authenticated=True,
            message="authenticated",
        )

    backend._probe_dedicated_account = probe  # type: ignore[method-assign]
    updates: list[AgentAccountStatus] = []

    final = runtime.login_account(updates.append)

    dedicated_home = tmp_path / "agent-state" / home_name
    child_environment = json.loads(
        captured_environment.read_text(encoding="utf-8")
    )
    assert final.phase == "authenticated"
    assert final.authenticated is True
    assert final.dedicated_home == str(dedicated_home.resolve())
    assert child_environment[home_environment_key] == str(
        dedicated_home.resolve()
    )
    assert child_environment["HOME"] == str(dedicated_home.resolve())
    assert child_environment["USERPROFILE"] == str(dedicated_home.resolve())
    assert (dedicated_home / "config.toml").is_file()
    assert not (dedicated_home / "auth.json").exists()
    waiting = [item for item in updates if item.phase == "waiting_for_user"]
    assert waiting
    assert waiting[-1].verification_url == "https://login.example/device"
    assert waiting[-1].user_code == "ABCD-EFGH"
    assert updates[-1] == final


@pytest.mark.parametrize("cli_id", ["codex_cli", "grok_build"])
def test_external_cli_device_login_can_be_cancelled(
    tmp_path: Path,
    cli_id: str,
) -> None:
    from lumina_lite.companion.agent_account import AgentAccountStatus

    runtime = AgentRuntimeService(
        cli_id=cli_id,
        events=EventBus(),
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        auth_mode="account",
    )
    backend = runtime._backend
    backend._command = lambda: [sys.executable]  # type: ignore[method-assign]
    login_script = tmp_path / "blocking-device-login.py"
    login_script.write_text(
        "\n".join(
            [
                "import time",
                "print('Visit https://login.example/device', flush=True)",
                "print('Enter code WXYZ-1234', flush=True)",
                "time.sleep(30)",
            ]
        ),
        encoding="utf-8",
    )
    backend._account_login_command = (  # type: ignore[method-assign]
        lambda executable: [executable, str(login_script)]
    )
    backend._probe_dedicated_account = (  # type: ignore[method-assign]
        lambda _executable: backend._new_account_status(
            phase="logged_out",
            reason_code="dedicated_account_login_required",
        )
    )
    waiting = threading.Event()
    updates: list[AgentAccountStatus] = []
    results: list[AgentAccountStatus] = []

    def capture(status: AgentAccountStatus) -> None:
        updates.append(status)
        if status.phase == "waiting_for_user":
            waiting.set()

    worker = threading.Thread(
        target=lambda: results.append(runtime.login_account(capture)),
        daemon=True,
    )
    worker.start()
    assert waiting.wait(2)

    runtime.cancel_account_login()
    worker.join(timeout=5)

    assert not worker.is_alive()
    assert results and results[0].phase == "cancelled"
    assert results[0].active is False
    assert results[0].reason_code == "account_login_cancelled"
    assert "cancelling" in [item.phase for item in updates]
    assert updates[-1] == results[0]


@pytest.mark.parametrize("cli_id", ["codex_cli", "grok_build"])
def test_account_mode_capability_fails_closed_until_dedicated_login(
    tmp_path: Path,
    cli_id: str,
) -> None:
    runtime = AgentRuntimeService(
        cli_id=cli_id,
        events=EventBus(),
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        auth_mode="account",
    )
    backend = runtime._backend
    backend._command = lambda: [sys.executable]  # type: ignore[method-assign]
    backend._probe_command = lambda _executable: {  # type: ignore[method-assign]
        "available": True,
        "reason": "",
        "version": "test",
    }
    backend._probe_dedicated_account = (  # type: ignore[method-assign]
        lambda _executable: backend._new_account_status(
            phase="logged_out",
            message="login required",
            reason_code="dedicated_account_login_required",
        )
    )
    if cli_id == "codex_cli":
        backend._probe_isolated_app_server = lambda _executable: {  # type: ignore[method-assign]
            "available": True,
            "reason_code": "",
            "detail": "",
        }
    else:
        backend._inspect_isolation = lambda _executable: {  # type: ignore[method-assign]
            "available": True,
            "reason_code": "",
            "detail": "",
        }

    status = runtime.capability_status()

    assert status["available"] is False
    assert status["reason_code"] == "dedicated_account_login_required"
    assert status["account"]["phase"] == "logged_out"


def test_grok_isolation_inspection_rejects_external_execution_surfaces(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.agent_backend_grok import (
        _grok_isolation_violations,
    )

    controlled_config = tmp_path / "grok-home" / "config.toml"
    safe = {
        "hooks": [],
        "plugins": [],
        "marketplaces": [],
        "mcpServers": [],
        "lspServers": [],
        "skills": [],
        "agents": [{"source": {"type": "builtin"}}],
        "externalCompat": {
            "remoteSettingsLoaded": False,
            "cells": [{"vendor": "claude", "surface": "hooks", "enabled": False}],
        },
        "configSources": {"layers": [{"path": str(controlled_config)}]},
    }
    assert _grok_isolation_violations(
        safe,
        controlled_config=controlled_config,
    ) == []

    unsafe = {
        **safe,
        "hooks": [{"command": "outside"}],
        "mcpServers": [{"name": "outside"}],
        "skills": [{"source": {"type": "user"}}],
        "externalCompat": {
            "remoteSettingsLoaded": True,
            "cells": [{"vendor": "claude", "surface": "hooks", "enabled": True}],
        },
        "configSources": {
            "layers": [{"path": str(tmp_path / "workspace" / ".grok" / "config.toml")}]
        },
    }
    violations = _grok_isolation_violations(
        unsafe,
        controlled_config=controlled_config,
    )
    assert any(item.startswith("hooks=") for item in violations)
    assert any(item.startswith("mcpServers=") for item in violations)
    assert any(item.startswith("externalCompat=") for item in violations)
    assert any(item.startswith("external_skills=") for item in violations)
    assert any(item.startswith("unexpected_config_layers=") for item in violations)


def test_grok_execution_stops_before_cli_when_isolation_probe_fails(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    marker = tmp_path / "cli-started.txt"
    script = tmp_path / "must-not-start.py"
    script.write_text(
        (
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('started', encoding='utf-8')\n"
        ),
        encoding="utf-8",
    )
    runtime = AgentRuntimeService(
        cli_id="grok_build",
        events=EventBus(),
        workspace_root=workspace,
        state_root=tmp_path / "agent-state",
        allow_shell=False,
        command_timeout_seconds=10,
        auth_mode="api",
        cli_config=CliProviderConfig(
            base_url="https://api.x.ai/v1",
            api_key="test",
            model="grok-test",
        ),
    )
    backend = runtime._backend
    backend._command = lambda: [sys.executable, str(script)]  # type: ignore[method-assign]
    backend._inspect_isolation = lambda _executable: {  # type: ignore[method-assign]
        "available": False,
        "reason_code": "grok_extensions_not_isolated",
        "detail": "mcpServers=1",
    }

    result = runtime.run(AgentExecutionRequest(goal="must not start"))

    assert result.ok is False
    assert result.results[0].error_type == "cli_error"
    assert "grok_extensions_not_isolated" in result.results[0].error
    assert not marker.exists()


@pytest.mark.parametrize(
    ("permission_mode", "sandbox", "approval_policy"),
    [
        ("plan", "read-only", "never"),
        ("accept_edits", "workspace-write", "on-request"),
        ("auto", "workspace-write", "never"),
    ],
)
def test_codex_app_server_sends_current_permission_enums(
    tmp_path: Path,
    permission_mode: str,
    sandbox: str,
    approval_policy: str,
) -> None:
    script = tmp_path / "fake-codex-permission-mode.py"
    script.write_text(
        "\n".join(
            [
                "import json, sys",
                "expected_sandbox, expected_approval = sys.argv[1:3]",
                "for line in sys.stdin:",
                "    message = json.loads(line)",
                "    method = message.get('method')",
                "    if method == 'initialize':",
                "        print(json.dumps({'id': message['id'], 'result': {}}), flush=True)",
                "    elif method == 'thread/start':",
                "        assert message['params']['sandbox'] == expected_sandbox",
                "        assert message['params']['approvalPolicy'] == expected_approval",
                "        print(json.dumps({'id': message['id'], 'result': {'thread': {'id': 'thread-1'}}}), flush=True)",
                "    elif method == 'turn/start':",
                "        print(json.dumps({'id': message['id'], 'result': {'turn': {'id': 'turn-1'}}}), flush=True)",
                "        outcome = {'status': 'completed', 'summary': 'enum contract', 'checks': []}",
                "        print(json.dumps({'method': 'item/agentMessage/delta', 'params': {'delta': json.dumps(outcome)}}), flush=True)",
                "        print(json.dumps({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    runtime = AgentRuntimeService(
        cli_id="codex_cli",
        events=EventBus(),
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=True,
        command_timeout_seconds=10,
        permission_mode=permission_mode,
    )
    override_test_cli_process(
        runtime,
        [sys.executable, str(script), sandbox, approval_policy],
    )

    result = runtime.run(AgentExecutionRequest(goal="permission enum"))

    assert result.ok is True
    assert result.results[0].output == "enum contract"


def test_codex_permissions_approval_returns_only_safe_granted_subset(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runtime = AgentRuntimeService(
        cli_id="codex_cli",
        events=EventBus(),
        workspace_root=workspace,
        state_root=tmp_path / "agent-state",
        allow_shell=True,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )
    backend = runtime._backend
    question = backend._codex_permission_question(
        "item/permissions/requestApproval",
        "permissions-1",
        {
            "cwd": str(workspace),
            "permissions": {
                "fileSystem": {"write": ["generated", "generated"]},
                "network": {"enabled": True},
                "unknown": {"enabled": True},
            },
        },
    )

    payload = json.loads(backend._permission_payload("yes", [], question))

    assert payload["id"] == "permissions-1"
    assert payload["result"] == {
        "permissions": {
            "fileSystem": {
                "write": [str((workspace / "generated").resolve())]
            },
            "network": {"enabled": True},
        }
    }
    assert "decision" not in payload["result"]


@pytest.mark.parametrize("outside_field", ["write", "cwd"])
def test_codex_permissions_approval_rejects_outside_workspace_grant(
    tmp_path: Path,
    outside_field: str,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    runtime = AgentRuntimeService(
        cli_id="codex_cli",
        events=EventBus(),
        workspace_root=workspace,
        state_root=tmp_path / "agent-state",
        allow_shell=True,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )
    backend = runtime._backend
    params = {
        "cwd": str(outside if outside_field == "cwd" else workspace),
        "permissions": {
            "fileSystem": {
                "write": [
                    str(outside if outside_field == "write" else workspace)
                ]
            },
            "network": {"enabled": True},
        },
    }
    question = backend._codex_permission_question(
        "item/permissions/requestApproval",
        "permissions-outside",
        params,
    )

    payload = json.loads(backend._permission_payload("yes", [], question))

    assert payload == {
        "id": "permissions-outside",
        "result": {"permissions": {}},
    }


@pytest.mark.parametrize(
    ("method", "params"),
    [
        (
            "item/commandExecution/requestApproval",
            {
                "command": ["python", "-V"],
                "additionalPermissions": {
                    "fileSystem": {"write": ["../outside"]}
                },
            },
        ),
        (
            "item/fileChange/requestApproval",
            {"grantRoot": "../outside"},
        ),
    ],
)
def test_codex_command_and_file_approval_keep_decision_schema_and_deny_escape(
    tmp_path: Path,
    method: str,
    params: dict[str, object],
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runtime = AgentRuntimeService(
        cli_id="codex_cli",
        events=EventBus(),
        workspace_root=workspace,
        state_root=tmp_path / "agent-state",
        allow_shell=True,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )
    backend = runtime._backend
    question = backend._codex_permission_question(
        method,
        "approval-outside",
        params,
    )

    payload = json.loads(backend._permission_payload("yes", [], question))

    assert payload == {
        "id": "approval-outside",
        "result": {"decision": "decline"},
    }
    assert "permissions" not in payload["result"]
def test_runtime_switches_agent_executor_and_task_owner_as_one_service_bundle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lumina_lite.companion.agent_backend_lumina import LuminaCliBackend
    from lumina_lite.companion.agent_task_manager import AgentTaskManager
    from lumina_lite.companion.lumina_cli_task_manager import LuminaCliTaskManager

    monkeypatch.setattr(LuminaCliBackend, "all_tasks", lambda _self: [])
    monkeypatch.setattr(
        LuminaCliBackend,
        "resume_waiting_tasks",
        lambda _self, _records=None: [],
    )
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        agent=AgentSection(
            mode="agent",
            cli_id="lumina_cli",
            workspace_root=tmp_path / "workspace",
        ),
    )
    events = EventBus()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(config=config, events=events),
        avatar_director=AvatarDirector(events),
    )
    first_manager = runtime._background_agent._tasks
    assert isinstance(first_manager, LuminaCliTaskManager)
    assert runtime._services.agent_runtime.owns_task_truth

    runtime.apply_config_patch(
        {"agent": {"cli_id": "codex_cli"}},
        persist=False,
    )
    local_manager = runtime._background_agent._tasks
    assert isinstance(local_manager, AgentTaskManager)
    assert not runtime._services.agent_runtime.owns_task_truth
    assert first_manager._shutdown

    runtime.apply_config_patch(
        {"agent": {"cli_id": "lumina_cli"}},
        persist=False,
    )
    final_manager = runtime._background_agent._tasks
    assert isinstance(final_manager, LuminaCliTaskManager)
    assert runtime._services.agent_runtime.owns_task_truth
    assert local_manager._shutdown

    runtime.request_shutdown()
    assert runtime.wait_for_shutdown(ShutdownDeadline.after_milliseconds(3_000)).ok
