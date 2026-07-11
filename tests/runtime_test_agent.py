from __future__ import annotations

import sys

from tests.runtime_test_support import *  # noqa: F403


def _override_test_cli_process(runtime: AgentRuntimeService, command: list[str]) -> None:
    runtime._backend._command = lambda: list(command)  # type: ignore[method-assign]


def test_action_executor_cancels_running_process_tree(tmp_path: Path) -> None:
    executor = ActionExecutor(workspace_root=tmp_path, default_timeout_seconds=30)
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

def test_assessment_agent_request_preserves_user_emotion_and_agent_boundary_guidance() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn
    from lumina_lite.companion.speech_pipeline import tts_style_for_assessment

    assessment = assess_companion_turn(
        "我现在很焦虑，帮我运行项目检查。",
        agent_enabled=True,
    )
    prompt_section = assessment.to_prompt_section()

    assert assessment.intent == "agent_request"
    assert assessment.emotion == "low"
    assert assessment.intimacy == "needs_comfort"
    assert assessment.response_style == "practical"
    assert assessment.response_strategy is not None
    assert assessment.response_strategy.priority == "authorized_task_with_state"
    assert tts_style_for_assessment(assessment) == "soft"
    assert "- 回复优先级: authorized_task_with_state" in prompt_section
    assert "先用一句话接住用户状态" in prompt_section
    assert "授权边界" in prompt_section
    assert "清晰步骤和取舍" not in prompt_section

def test_assessment_local_task_stays_chat_when_agent_mode_is_disabled() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    assessment = assess_companion_turn("帮我运行项目检查。", agent_enabled=False)

    assert assessment.intent == "chat"
    assert assessment.emotion == "calm"
    assert assessment.memory_action == "append_raw"
    assert assessment.response_strategy is not None
    assert assessment.response_strategy.priority == "present_chat"
    assert "不要把普通聊天变成任务执行" in assessment.to_prompt_section()

def test_assessment_detects_workspace_creation_as_agent_request() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    assessment = assess_companion_turn("帮我在工作区里建一个今天计划文件。", agent_enabled=True)

    assert assessment.intent == "agent_request"
    assert assessment.emotion == "focused"
    assert assessment.response_style == "practical"

def test_control_window_formats_agent_task_plan_for_chat_panel() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import (
        agent_capability_status_text,
        agent_cli_permission_options,
        agent_step_status_text,
        agent_task_plan_text,
    )

    payload = {
        "goal": "创建计划文件",
        "step_count": 2,
        "steps": [
            {
                "index": 1,
                "tool": "list_dir",
                "risk": "low",
                "summary": "查看 . 的文件列表",
            },
            {
                "index": 2,
                "tool": "write_text",
                "risk": "medium",
                "summary": "写入 plans/today.txt（6 字）",
                "arguments": {"content": {"chars": 6}},
            },
        ],
    }

    text = agent_task_plan_text(payload, translator("zh-CN"))

    assert text == "我会这样做：创建计划文件\n1. 查看 . 的文件列表\n2. 写入 plans/today.txt（6 字） · medium"
    assert "先整理需求" not in text
    assert agent_step_status_text(payload["steps"][1], translator("zh-CN")) == "执行：写入 plans/today.txt（6 字）"

    assert agent_task_plan_text({"goal": "空任务", "steps": []}, translator("zh-CN")) == (
        "我会这样做：空任务\n还没有可执行步骤。"
    )
    assert agent_cli_permission_options(
        {
            "options": ["允许 (yes)", "拒绝 (no)"],
            "options_raw": [
                {"label": "允许 (yes)", "value": "yes"},
                {"label": "拒绝 (no)", "value": "no"},
            ],
        }
    ) == [("允许 (yes)", "yes"), ("拒绝 (no)", "no")]
    assert agent_cli_permission_options({}) == [("yes", "yes"), ("no", "no")]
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

def test_control_window_formats_agent_boundary_reason_for_chat_panel() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import agent_boundary_text

    text = agent_boundary_text(
        {
            "source": "agent_boundary",
            "mode": "chat",
            "intent": "chat",
            "reason": "ordinary_chat_skipped_agent_planner",
        },
        translator("zh-CN"),
    )

    assert "Agent 没有执行本地工具" in text
    assert "普通聊天处理" in text
    assert "明确本地任务" in text
    assert agent_boundary_text({"source": "agent_planner"}, translator("zh-CN")) == ""

def test_settings_dialog_agent_cli_default_executable_hint() -> None:
    from lumina_lite.companion.agent_runtime import _augment_codex_command
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.widgets.settings_dialog import (
        _agent_cli_default_executable,
        _agent_cli_executable_hint,
    )

    claude_default = default_agent_cli_argv("claude_code")
    codex_default = default_agent_cli_argv("codex_cli")
    assert claude_default[0] == "claude"
    assert {"--safe-mode", "--no-session-persistence", "--disable-slash-commands"} <= set(
        claude_default
    )
    assert codex_default[0] == "codex"
    assert codex_default[codex_default.index("--ask-for-approval") + 1] == "never"
    assert codex_default.index("--ask-for-approval") < codex_default.index("exec")
    assert {"--ignore-user-config", "--ephemeral", "--ignore-rules"} <= set(codex_default)
    assert default_agent_cli_argv("local_tools") == ()
    assert _agent_cli_default_executable("claude_code") == "claude"
    assert "codex" in _agent_cli_executable_hint("codex_cli", translator("zh-CN"))
    assert "后续启动参数由 Lumina 固定管理" in _agent_cli_executable_hint(
        "codex_cli", translator("zh-CN")
    )
    assert "不需要外部 CLI" in _agent_cli_executable_hint("local_tools", translator("zh-CN"))
    command = _augment_codex_command(
        ["codex", "exec", "-"],
        AgentCliConfig(base_url="https://agent.example/v1", model="gpt-task"),
    )
    assert command[-1] == "-"
    assert command[command.index("--model") + 1] == "gpt-task"
    assert 'model_provider="lumina_agent"' in command
    windows_command = _augment_codex_command(
        [r"D:\Tools\codex.cmd", "exec", "-"],
        AgentCliConfig(model="gpt-task"),
    )
    assert windows_command[-1] == "-"
    assert windows_command[windows_command.index("--model") + 1] == "gpt-task"
    command_with_other_config = _augment_codex_command(
        ["codex", "exec", "-c", "sandbox_mode=\"workspace-write\"", "-"],
        AgentCliConfig(base_url="https://agent.example/v1", model="gpt-task"),
    )
    assert "sandbox_mode=\"workspace-write\"" not in command_with_other_config
    assert command_with_other_config[command_with_other_config.index("--sandbox") + 1] == "read-only"
    assert 'model_provider="lumina_agent"' in command_with_other_config

def test_agent_cli_fixed_argv_injects_model_provider_and_permission_modes() -> None:
    from lumina_lite.companion.agent_runtime import _augment_claude_command, _augment_codex_command

    claude_command = _augment_claude_command(
        [
            "claude",
            "--print",
            "--permission-mode",
            "bypassPermissions",
            "--allowedTools=Write,Bash",
            "--dangerously-skip-permissions",
        ],
        AgentCliConfig(model="claude-sonnet", effort_level="high"),
        {"ANTHROPIC_API_KEY": "secret"},
        permission_mode="accept_edits",
        session_id="00000000-0000-0000-0000-000000000001",
    )

    assert claude_command[0] == "claude"
    assert "--session-id" in claude_command
    assert "00000000-0000-0000-0000-000000000001" in claude_command
    assert claude_command[claude_command.index("--model") + 1] == "claude-sonnet"
    assert claude_command[claude_command.index("--permission-mode") + 1] == "plan"
    assert "Write" not in claude_command[claude_command.index("--allowedTools") + 1]
    assert "Bash" not in claude_command[claude_command.index("--allowedTools") + 1]
    assert "--dangerously-skip-permissions" not in claude_command
    assert {"--safe-mode", "--no-session-persistence", "--disable-slash-commands"} <= set(
        claude_command
    )
    assert "ANTHROPIC_API_KEY" in claude_command[claude_command.index("--settings") + 1]

    codex_command = _augment_codex_command(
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
        AgentCliConfig(base_url="https://agent.example/v1", model="gpt-task"),
        permission_mode="plan",
    )

    assert codex_command[-1] == "-"
    assert codex_command[codex_command.index("--model") + 1] == "gpt-task"
    assert codex_command[codex_command.index("--sandbox") + 1] == "read-only"
    assert codex_command[codex_command.index("--ask-for-approval") + 1] == "never"
    assert codex_command.index("--ask-for-approval") < codex_command.index("exec")
    assert codex_command.count("--sandbox") == 1
    assert "danger-full-access" not in codex_command
    assert "--dangerously-bypass-approvals-and-sandbox" not in codex_command
    assert not any("sandbox_mode" in part for part in codex_command)
    assert 'model_provider="lumina_agent"' in codex_command


def test_agent_cli_argv_is_rebuilt_from_executable_and_typed_config_only() -> None:
    from lumina_lite.companion.agent_runtime import _augment_claude_command, _augment_codex_command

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
        AgentCliConfig(model="typed-claude"),
        {},
        permission_mode="plan",
        session_id="00000000-0000-0000-0000-000000000002",
    )
    codex = _augment_codex_command(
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
        AgentCliConfig(model="typed-codex"),
        permission_mode="accept_edits",
    )

    assert claude[0] == "claude"
    assert codex[0] == "codex"
    assert outside not in " ".join(claude)
    assert outside not in " ".join(codex)
    assert not any("future-unknown" in part for part in (*claude, *codex))
    assert claude[claude.index("--model") + 1] == "typed-claude"
    assert claude[claude.index("--permission-mode") + 1] == "plan"
    assert claude[claude.index("--tools") + 1] == "Read,Grep,Glob,LS"
    assert codex[codex.index("--model") + 1] == "typed-codex"
    assert codex[codex.index("--sandbox") + 1] == "workspace-write"
    assert codex[codex.index("--ask-for-approval") + 1] == "on-request"
    assert codex.index("--ask-for-approval") < codex.index("exec")
    assert "--ignore-user-config" in codex

def test_runtime_slash_commands_update_agent_control_plane(tmp_path: Path) -> None:
    missing_codex = tmp_path / "missing-bin" / "codex.cmd"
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
            engine="codex_cli",
            cli_executable=str(missing_codex),
        ),
    )
    events = EventBus()
    replies: list[str] = []
    events.subscribe(
        lambda event: replies.append(str(event.payload.get("content") or ""))
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED
        else None
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=MemoryService(
            store=MarkdownMemoryStore(tmp_path / "memory"),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("/agent")
    runtime.submit_user_text("/permission edit")
    runtime.submit_user_text("/permission auto")

    assert runtime.config.agent.mode == "agent"
    assert runtime.config.agent.permission_mode == "accept_edits"
    assert any("已切到 Agent 模式" in reply for reply in replies)
    assert any("权限模式已切到 允许编辑" in reply for reply in replies)
    assert any("权限模式不认识。可用：plan、edit。" in reply for reply in replies)


def test_runtime_permission_command_does_not_change_local_or_claude_policy(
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
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED
        else None
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=MemoryService(
            store=MarkdownMemoryStore(tmp_path / "memory"),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    try:
        runtime.submit_user_text("/permission edit")
        assert runtime.config.agent.permission_mode == "plan"
        assert "权限由授权文件夹边界固定" in replies[-1]

        missing_claude = tmp_path / "missing-bin" / "claude.cmd"
        runtime.update_agent_settings(
            engine="claude_code",
            permission_mode="plan",
            cli_executable=str(missing_claude),
        )
        runtime.submit_user_text("/permission edit")

        assert runtime.config.agent.permission_mode == "plan"
        assert "Claude Code 固定使用只读计划模式" in replies[-1]
    finally:
        runtime.shutdown()


def test_user_agent_commands_do_not_expose_shell_execution() -> None:
    from lumina_lite.companion.agent_control import (
        agent_operation_from_message,
        runtime_command_help_text,
    )
    from lumina_lite.companion.assessment import assess_companion_turn

    assert agent_operation_from_message("/run python -V") is None
    assert agent_operation_from_message("运行 python -V") is None
    help_text = runtime_command_help_text()
    assert "/run" not in help_text
    assert "/permission plan|edit" in help_text
    assert assess_companion_turn("/run python -V", agent_enabled=True).intent == "chat"

def test_runtime_setup_snapshot_creates_default_agent_workspace(tmp_path: Path) -> None:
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
        agent=AgentSection(workspace_root=workspace, mode="chat"),
    )
    events = EventBus()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=MemoryService(
            store=MarkdownMemoryStore(tmp_path / "memory"),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    snapshot = runtime.setup_snapshot()

    assert workspace.is_dir()
    assert snapshot["workspace_exists"] is True
    assert snapshot["workspace_required"] is False
    assert snapshot["tools"] == {}
    assert setup_check_text(snapshot, translator("zh-CN")) == ""

    missing_codex = tmp_path / "missing-bin" / "codex.cmd"
    runtime.update_agent_settings(
        mode="agent",
        engine="codex_cli",
        cli_executable=str(missing_codex),
    )
    agent_snapshot = runtime.setup_snapshot()

    assert agent_snapshot["workspace_required"] is True
    assert set(agent_snapshot["tools"]) == {str(missing_codex)}
    assert agent_snapshot["tools"][str(missing_codex)]["available"] is False
    assert agent_snapshot["agent_connection"]["required"] is True
    assert agent_snapshot["agent_connection"]["configured"] is False

def test_control_window_formats_agent_decisions_in_turn_state_history() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import turn_state_history_detail_text

    tr = translator("zh-CN")
    history = [
        {
            "user_message": "你觉得我今天这个想法怎么样？",
            "assessment": {"intent": "chat", "response_strategy": {"priority": "present_chat"}},
            "agent_decisions": [
                {
                    "source": "agent_boundary",
                    "mode": "chat",
                    "reason": "ordinary_chat_skipped_agent_planner",
                    "action_count": 0,
                    "tools": [],
                }
            ],
        },
        {
            "user_message": "在工作区新建计划文件。",
            "assessment": {"intent": "agent_request", "response_strategy": {"priority": "authorized_task"}},
            "agent_decisions": [
                {
                    "source": "agent_planner",
                    "mode": "agent",
                    "goal": "创建计划文件",
                    "action_count": 1,
                    "tools": ["write_text"],
                }
            ],
        },
        {
            "user_message": "帮我执行一下。",
            "assessment": {"intent": "agent_request"},
            "agent_decisions": [
                {
                    "source": "agent_planner",
                    "mode": "fallback_chat",
                    "failure_type": "planner_parse_failed",
                    "raw_preview": "这不是 JSON",
                    "action_count": 0,
                    "tools": [],
                }
            ],
        },
    ]

    text = turn_state_history_detail_text(history, tr)

    assert "Agent 决策" in text
    assert "来源: agent_boundary" in text
    assert "原因: ordinary_chat_skipped_agent_planner" in text
    assert "目标: 创建计划文件" in text
    assert "工具: write_text" in text
    assert "动作数量：1" in text
    assert "模式: fallback_chat" in text
    assert "失败类型: planner_parse_failed" in text
    assert "原始输出预览: 这不是 JSON" in text

def test_settings_copy_explains_memory_and_agent_boundaries_plainly() -> None:
    from lumina_lite.desktop.i18n import translator

    tr = translator("zh-CN")

    assert "管理角色记住的内容" in tr.t("settings.memory_boundary.detail")
    assert "确认后生效" in tr.t("settings.memory_boundary.detail")
    assert "聊天模式只陪你聊，不会读写本地文件" in tr.t("settings.behavior.detail")
    assert "普通闲聊仍然按聊天处理" in tr.t("settings.behavior.detail")
    assert "授权文件夹" in tr.t("settings.agent_boundary.detail")
    assert "执行前会显示计划" in tr.t("settings.agent_boundary.detail")
    assert tr.t("settings.config_recovery") == "配置恢复"
    assert tr.t("settings.open_config_location") == "打开配置位置"

def test_agent_task_reply_uses_companion_voice_and_limits_details() -> None:
    long_output = "x" * 720
    reply = format_agent_task_reply(
        AgentTaskResult(
            goal="检查本地文件",
            results=[ActionResult(tool="read_text", ok=True, output=long_output)],
        )
    )

    assert reply.startswith("我已经处理好了：检查本地文件。")
    assert "1. read_text: 完成" in reply
    assert "...(已截断)" in reply
    assert len(reply) < len(long_output) + 80

def test_agent_task_reply_labels_failure_type() -> None:
    reply = format_agent_task_reply(
        AgentTaskResult(
            goal="写入越界文件",
            results=[
                ActionResult(
                    tool="write_text",
                    ok=False,
                    error="Path escapes agent workspace: ../outside.txt",
                    error_type="workspace_boundary",
                )
            ],
        )
    )

    assert reply.startswith("我没能完成：写入越界文件。")
    assert "1. write_text: 失败（超出授权文件夹）" in reply
    assert "Path escapes agent workspace" in reply
    assert "下一步：先把目标限制在授权文件夹内" in reply

def test_agent_task_reply_labels_test_and_dependency_failures() -> None:
    reply = format_agent_task_reply(
        AgentTaskResult(
            goal="运行检查",
            results=[
                ActionResult(
                    tool="run_command",
                    ok=False,
                    error="FAILED tests/test_example.py::test_case",
                    exit_code=1,
                    error_type="test_failed",
                ),
                ActionResult(
                    tool="run_command",
                    ok=False,
                    error="ModuleNotFoundError: No module named 'missing_pkg'",
                    exit_code=1,
                    error_type="dependency_missing",
                ),
            ],
        )
    )

    assert "1. run_command: 失败（测试失败）" in reply
    assert "2. run_command: 失败（依赖缺失）" in reply

def test_agent_task_reply_labels_packaging_config_and_provider_failures() -> None:
    reply = format_agent_task_reply(
        AgentTaskResult(
            goal="打包并检查配置",
            results=[
                ActionResult(
                    tool="run_command",
                    ok=False,
                    error="PyInstaller build failed: missing hook",
                    exit_code=1,
                    error_type="packaging_failed",
                ),
                ActionResult(
                    tool="run_command",
                    ok=False,
                    error="config file not found: config/lumina-lite.toml",
                    exit_code=1,
                    error_type="config_missing",
                ),
                ActionResult(
                    tool="run_command",
                    ok=False,
                    error="LLM provider unavailable: missing API key",
                    exit_code=1,
                    error_type="provider_unavailable",
                ),
            ],
        )
    )

    assert "1. run_command: 失败（打包失败）" in reply
    assert "2. run_command: 失败（配置缺失）" in reply
    assert "3. run_command: 失败（Provider 不可用）" in reply

def test_agent_task_memory_summary_is_structured_and_limits_details() -> None:
    long_output = "ok-line\n" + ("x" * 900)
    summary = _summarize_task_result(
        AgentTaskResult(
            goal="整理项目状态",
            results=[
                ActionResult(tool="read_text", ok=True, output=long_output),
                ActionResult(
                    tool="run_command",
                    ok=False,
                    error="pytest failed at test_example",
                    exit_code=1,
                    error_type="command_failed",
                ),
            ],
        )
    )

    assert summary.startswith("共同任务摘要:")
    assert "- 完成了什么: 整理项目状态" in summary
    assert "- 结果状态: 未完成" in summary
    assert "- 关键步骤: read_text 完成；run_command 失败" in summary
    assert "- 遇到什么: run_command 失败（命令执行失败）" in summary
    assert "- 下一步: 先查看命令输出中的具体失败点，修正后再重新运行。" in summary
    assert "Task memory summary:" in summary
    assert "- Goal: 整理项目状态" in summary
    assert "- Status: failed" in summary
    assert "1. read_text: ok" in summary
    assert "2. run_command: failed" in summary
    assert "exit_code: 1" in summary
    assert "failure_type: command_failed" in summary
    assert "pytest failed at test_example" in summary
    assert "Next: 先查看命令输出中的具体失败点，修正后再重新运行。" in summary
    assert "...[task detail truncated" in summary
    assert len(summary) < 900

def test_agent_task_memory_summary_guides_test_and_dependency_failures() -> None:
    test_summary = _summarize_task_result(
        AgentTaskResult(
            goal="跑测试",
            results=[
                ActionResult(
                    tool="run_command",
                    ok=False,
                    error="FAILED tests/test_example.py::test_case",
                    exit_code=1,
                    error_type="test_failed",
                    summary="运行命令 pytest",
                )
            ],
        )
    )
    dependency_summary = _summarize_task_result(
        AgentTaskResult(
            goal="启动工具",
            results=[
                ActionResult(
                    tool="run_command",
                    ok=False,
                    error="ModuleNotFoundError: No module named 'missing_pkg'",
                    exit_code=1,
                    error_type="dependency_missing",
                    summary="运行命令 python -m missing_pkg",
                )
            ],
        )
    )

    assert "- 遇到什么: run_command 失败（测试失败）" in test_summary
    assert "- 下一步: 先看失败测试和断言位置，修正行为后再重新跑测试。" in test_summary
    assert "failure_type: test_failed" in test_summary
    assert "- 遇到什么: run_command 失败（依赖缺失）" in dependency_summary
    assert "- 下一步: 先安装或配置缺失依赖，再重新执行这个步骤。" in dependency_summary
    assert "failure_type: dependency_missing" in dependency_summary

def test_agent_task_memory_summary_guides_packaging_config_and_provider_failures() -> None:
    cases = [
        (
            "打包应用",
            "PyInstaller build failed: missing hook",
            "packaging_failed",
            "打包失败",
            "先查看打包输出里的缺失资源、hook 或 spec 配置，再重新打包。",
        ),
        (
            "加载配置",
            "config file not found: config/lumina-lite.toml",
            "config_missing",
            "配置缺失",
            "先补齐或修复缺失配置，再重新执行这个步骤。",
        ),
        (
            "调用模型",
            "LLM provider unavailable: missing API key",
            "provider_unavailable",
            "Provider 不可用",
            "先确认 provider 是否启用、凭据是否配置，再重新执行。",
        ),
    ]

    for goal, error, error_type, label, next_step in cases:
        summary = _summarize_task_result(
            AgentTaskResult(
                goal=goal,
                results=[
                    ActionResult(
                        tool="run_command",
                        ok=False,
                        error=error,
                        exit_code=1,
                        error_type=error_type,
                        summary=f"运行命令 {goal}",
                    )
                ],
            )
        )

        assert f"- 遇到什么: run_command 失败（{label}）" in summary
        assert f"- 下一步: {next_step}" in summary
        assert f"failure_type: {error_type}" in summary

def test_agent_task_reply_and_memory_summary_guide_cli_failures() -> None:
    reply = format_agent_task_reply(
        AgentTaskResult(
            goal="运行 Claude Code",
            results=[
                ActionResult(
                    tool="claude_code",
                    ok=False,
                    error="claude: command not found",
                    error_type="dependency_missing",
                )
            ],
        )
    )
    summary = _summarize_task_result(
        AgentTaskResult(
            goal="运行 Codex",
            results=[
                ActionResult(
                    tool="codex_cli",
                    ok=False,
                    error="not logged in",
                    error_type="config_missing",
                )
            ],
        )
    )
    permission_summary = _summarize_task_result(
        AgentTaskResult(
            goal="等待权限",
            results=[
                ActionResult(
                    tool="claude_code",
                    ok=False,
                    error="CLI requires permission: Write",
                    error_type="permission_required",
                )
            ],
        )
    )
    interrupted_summary = _summarize_task_result(
        AgentTaskResult(
            goal="中断 Codex",
            results=[
                ActionResult(
                    tool="codex_cli",
                    ok=False,
                    error="codex_cli was interrupted.",
                    error_type="interrupted",
                )
            ],
        )
    )

    assert "1. claude_code: 失败（依赖缺失）" in reply
    assert "下一步：先安装或修复 Claude Code CLI，并确认它能从当前环境启动。" in reply
    assert "- 遇到什么: codex_cli 失败（配置缺失）" in summary
    assert "- 下一步: 先完成 Codex 的登录、API Key 或配置，再重新执行这个 Agent 任务。" in summary
    assert "Next: 先完成 Codex 的登录、API Key 或配置，再重新执行这个 Agent 任务。" in summary
    assert "- 下一步: 先在 Lumina 的 Agent 权限提示里确认或拒绝这一步，确认后任务会继续写回 CLI。" in permission_summary
    assert "- 下一步: 任务已中断，后台 CLI 进程已停止；需要时可以重新发起。" in interrupted_summary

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

def test_agent_task_memory_summary_records_completed_task_as_shared_episode() -> None:
    summary = _summarize_task_result(
        AgentTaskResult(
            goal="检查本地文件",
            results=[
                ActionResult(tool="read_text", ok=True, output="agent-ready"),
                ActionResult(tool="run_command", ok=True, output="tests passed"),
            ],
        )
    )

    assert summary.startswith("共同任务摘要:")
    assert "- 完成了什么: 检查本地文件" in summary
    assert "- 结果状态: 已完成" in summary
    assert "- 关键步骤: read_text 完成；run_command 完成" in summary
    assert "- 遇到什么: 没有阻塞" in summary
    assert "- 下一步: 可以基于这个结果继续推进。" in summary
    assert "Task memory summary:" in summary
    assert "- Status: ok" in summary

def test_runtime_runs_agent_task_through_single_runtime_boundary(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("agent-ready", encoding="utf-8")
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
    started_steps: list[dict[str, object]] = []
    finished_steps: list[dict[str, object]] = []
    finished_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type is EventType.AGENT_TASK_STARTED:
            started_payloads.append(event.payload)
        if event.type is EventType.AGENT_TASK_PLAN_CREATED:
            plan_payloads.append(event.payload)
        if event.type is EventType.AGENT_STEP_STARTED:
            started_steps.append(event.payload)
        if event.type is EventType.AGENT_STEP_FINISHED:
            finished_steps.append(event.payload)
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
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    result = runtime.run_agent_task(
        goal="检查本地文件",
        actions=[AgentAction("read_text", {"path": "notes.txt"})],
    )

    assert result.ok is True
    assert result.results[0].output == "agent-ready"
    assert runtime.available_agent_tools() == [
        "delete_path",
        "list_dir",
        "move_path",
        "read_text",
        "write_text",
    ]
    assert EventType.AGENT_TASK_STARTED in seen
    assert EventType.AGENT_TASK_PLAN_CREATED in seen
    assert EventType.AGENT_STEP_STARTED in seen
    assert EventType.AGENT_STEP_FINISHED in seen
    assert EventType.AGENT_TASK_FINISHED in seen
    assert started_payloads[-1]["task_id"]
    assert started_payloads[-1]["status"] == "running"
    assert plan_payloads[-1]["task_id"] == started_payloads[-1]["task_id"]
    assert started_steps[-1]["task_id"] == started_payloads[-1]["task_id"]
    assert finished_steps[-1]["task_id"] == started_payloads[-1]["task_id"]
    assert finished_payloads[-1]["task_id"] == started_payloads[-1]["task_id"]
    assert finished_payloads[-1]["status"] == "completed"
    assert finished_payloads[-1]["completed_steps"] == 1
    assert finished_payloads[-1]["failed_steps"] == 0
    assert plan_payloads[-1]["goal"] == "检查本地文件"
    assert plan_payloads[-1]["step_count"] == 1
    assert plan_payloads[-1]["steps"][0]["tool"] == "read_text"
    assert plan_payloads[-1]["steps"][0]["risk"] == "low"
    assert plan_payloads[-1]["steps"][0]["known"] is True
    assert plan_payloads[-1]["steps"][0]["summary"] == "读取 notes.txt"
    assert plan_payloads[-1]["steps"][0]["arguments"] == {"path": "notes.txt"}
    assert started_steps[-1]["summary"] == "读取 notes.txt"
    assert finished_steps[-1]["summary"] == "读取 notes.txt"
    task_context = memory.build_context("检查")
    assert "共同任务摘要:" in task_context
    assert "- 完成了什么: 检查本地文件" in task_context
    assert "- 结果状态: 已完成" in task_context
    assert "- 关键步骤: 读取 notes.txt 完成" in task_context
    assert "- 下一步: 可以基于这个结果继续推进。" in task_context
    assert "Task memory summary:" in task_context
    assert "- Goal: 检查本地文件" in task_context
    assert "- Status: ok" in task_context
    assert "agent-ready" in task_context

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
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    result = runtime.run_agent_task(goal="空任务", actions=[])

    assert result.ok is False
    assert result.results[0].tool == "agent_task"
    assert result.results[0].error_type == "invalid_arguments"
    assert "at least one action" in result.results[0].error
    assert EventType.AGENT_TASK_STARTED in seen
    assert EventType.AGENT_TASK_PLAN_CREATED in seen
    assert EventType.AGENT_STEP_STARTED not in seen
    assert EventType.AGENT_TASK_FINISHED in seen
    assert started_payloads[-1]["task_id"]
    assert started_payloads[-1]["status"] == "running"
    assert plan_payloads[-1] == {
        "task_id": started_payloads[-1]["task_id"],
        "goal": "空任务",
        "step_count": 0,
        "steps": [],
    }
    assert finished_payloads[-1]["task_id"] == started_payloads[-1]["task_id"]
    assert finished_payloads[-1]["status"] == "failed"
    assert finished_payloads[-1]["completed_steps"] == 0
    assert finished_payloads[-1]["failed_steps"] == 1
    empty_context = memory.build_context("空任务")
    assert "共同任务摘要:" in empty_context
    assert "- 结果状态: 未完成" in empty_context
    assert "- 遇到什么: agent_task 失败（参数不完整）" in empty_context
    assert "- 下一步: 先补齐 agent_task 需要的参数，再继续推进。" in empty_context
    assert "- Status: failed" in empty_context
    assert "failure_type: invalid_arguments" in empty_context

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
        engine="claude_code",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    _override_test_cli_process(
        agent_runtime,
        [
            sys.executable,
            "-c",
            "import sys; data=sys.stdin.read(); print('CLI saw goal=' + data.split('Goal: ', 1)[1].splitlines()[0])",
        ],
    )

    result = agent_runtime.run(
        AgentExecutionRequest(
            goal="检查 CLI adapter",
            user_message="请通过第三方 CLI 执行",
            actions=[AgentAction("write_text", {"path": "notes.txt", "content": "hello"})],
        )
    )

    assert agent_runtime.engine == "claude_code"
    assert agent_runtime.available_tools() == ["claude_code"]
    assert result.ok is True
    assert result.results[0].tool == "claude_code"
    assert "CLI saw goal=检查 CLI adapter" in result.results[0].output
    assert EventType.AGENT_TASK_STARTED in seen
    assert EventType.AGENT_TASK_PLAN_CREATED in seen
    assert EventType.AGENT_STEP_STARTED in seen
    assert EventType.AGENT_STEP_FINISHED in seen
    assert EventType.AGENT_TASK_FINISHED in seen
    assert "检查 CLI adapter" in memory.build_context("CLI")

def test_agent_runtime_builds_specific_third_party_cli_backends(tmp_path: Path) -> None:
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )

    claude_backend = build_agent_backend(
        engine="claude_code",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    codex_backend = build_agent_backend(
        engine="codex_cli",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
    )

    assert isinstance(claude_backend, ClaudeCodeBackend)
    assert isinstance(codex_backend, CodexCliBackend)
    assert claude_backend.available_tools() == ["claude_code"]
    assert codex_backend.available_tools() == ["codex_cli"]

def test_agent_runtime_reports_cli_capability_status(tmp_path: Path, monkeypatch) -> None:
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    custom_runtime = AgentRuntimeService(
        engine="codex_cli",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
        cli_executable="codex",
    )
    invalid_runtime = AgentRuntimeService(
        engine="claude_code",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
        cli_executable=str(tmp_path / "missing-bin" / "claude.cmd"),
    )

    monkeypatch.setattr(
        "lumina_lite.companion.agent_runtime.shutil.which",
        lambda executable: "D:/Tools/codex.cmd" if executable == "codex" else None,
    )
    custom_status = custom_runtime.capability_status()
    invalid_status = invalid_runtime.capability_status()

    assert custom_status["engine"] == "codex_cli"
    assert custom_status["available"] is True
    assert custom_status["command_source"] == "custom_executable"
    assert custom_status["reason"] == "custom_executable_not_probed"
    assert str(custom_status["command"]).startswith("codex --ask-for-approval never exec")
    assert "--ignore-user-config" in str(custom_status["command"])
    assert invalid_status["engine"] == "claude_code"
    assert invalid_status["available"] is False
    assert invalid_status["reason"] == "not_found"

def test_companion_runtime_capability_snapshot_includes_agent_status(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(
            engine="claude_code",
            workspace_root=tmp_path / "workspace",
            cli_executable=str(tmp_path / "missing-bin" / "claude.cmd"),
        ),
    )
    events = EventBus()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=MemoryService(
            store=MarkdownMemoryStore(config.memory.path),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    status = runtime.capability_snapshot()

    assert status["llm"]["provider"] == "builtin:pollinations"
    assert status["agent"]["engine"] == "claude_code"
    assert status["agent"]["available"] is False
    assert status["agent"]["reason"] == "not_found"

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
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': 'finished summary'}), flush=True)",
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
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    agent_runtime = AgentRuntimeService(
        engine="claude_code",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    _override_test_cli_process(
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

def test_agent_runtime_parses_codex_json_backend(tmp_path: Path) -> None:
    script = tmp_path / "fake_codex.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import sys",
                "prompt = sys.stdin.read()",
                "assert 'Goal: codex json task' in prompt",
                "print(json.dumps({'type': 'agent_message', 'message': 'codex working'}), flush=True)",
                "print(json.dumps({'type': 'task_complete', 'summary': 'codex finished'}), flush=True)",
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
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    agent_runtime = AgentRuntimeService(
        engine="codex_cli",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    _override_test_cli_process(agent_runtime, [sys.executable, str(script)])

    result = agent_runtime.run(AgentExecutionRequest(goal="codex json task"))

    assert result.ok is True
    assert result.results[0].tool == "codex_cli"
    assert "codex working" in result.results[0].output
    assert "codex finished" in result.results[0].output
    assert deltas == ["codex working"]
    assert EventType.AGENT_CLI_JSON in seen
    assert EventType.AGENT_CLI_OUTPUT_DELTA in seen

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
                "settings = json.loads(sys.argv[sys.argv.index('--settings') + 1])",
                "assert settings['env']['ANTHROPIC_BASE_URL'] == 'https://agent.example/anthropic'",
                "sys.stdin.readline()",
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': 'claude api injected'}), flush=True)",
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
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    agent_runtime = AgentRuntimeService(
        engine="claude_code",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
        cli_config=AgentCliConfig(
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
    _override_test_cli_process(
        agent_runtime,
        [sys.executable, str(script), *claude_arguments],
    )

    result = agent_runtime.run(AgentExecutionRequest(goal="api injection"))

    assert result.ok is True
    assert "claude api injected" in result.results[0].output
    assert plan_payloads
    displayed_command = str(plan_payloads[0]["steps"][0]["arguments"]["command"])
    assert "agent-key" not in displayed_command
    assert "[redacted]" in displayed_command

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
                "assert '--model' in sys.argv and sys.argv[sys.argv.index('--model') + 1] == 'codex-main'",
                "assert '-c' in sys.argv",
                "assert 'model_provider=\"lumina_agent\"' in sys.argv",
                "assert 'model_providers.lumina_agent.base_url=\"https://agent.example/v1\"' in sys.argv",
                "sys.stdin.read()",
                "print(json.dumps({'type': 'task_complete', 'summary': 'codex api injected'}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    agent_runtime = AgentRuntimeService(
        engine="codex_cli",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
        cli_config=AgentCliConfig(
            base_url="https://agent.example/v1",
            api_key="codex-key",
            model="codex-main",
        ),
    )
    codex_arguments = agent_runtime._backend._command()[1:]
    _override_test_cli_process(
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
                "print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'Write'}]}}), flush=True)",
                "answer = json.loads(sys.stdin.readline())",
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': 'permission answer=' + answer['message']['content']}), flush=True)",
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
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    agent_runtime = AgentRuntimeService(
        engine="claude_code",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    _override_test_cli_process(
        agent_runtime,
        [sys.executable, str(script), "--input-format", "stream-json"],
    )

    result = agent_runtime.run(AgentExecutionRequest(goal="needs permission"))

    assert result.ok is True
    assert result.results[0].error_type == ""
    assert "permission answer=yes" in result.results[0].output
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
                "print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'Write'}]}}), flush=True)",
                "sys.stdin.readline()",
            ]
        ),
        encoding="utf-8",
    )
    events = EventBus()
    seen: list[EventType] = []
    events.subscribe(lambda event: seen.append(event.type))
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    agent_runtime = AgentRuntimeService(
        engine="claude_code",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=0.2,
    )
    _override_test_cli_process(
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
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    agent_runtime = AgentRuntimeService(
        engine="codex_cli",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    _override_test_cli_process(agent_runtime, [sys.executable, str(script)])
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
        ai=AiSection(chat_connection_id="builtin:echo"),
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
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("/write notes.txt hello")

    assert not (workspace / "notes.txt").exists()
    assert EventType.AGENT_TASK_STARTED not in seen
    assert EventType.MEMORY_TURN_RECORDED in seen

def test_agent_mode_executes_clear_workspace_operation(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="agent", workspace_root=workspace),
    )
    events = EventBus()
    seen: list[EventType] = []
    replies: list[str] = []
    assessments: list[dict[str, str]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            replies.append(event.payload["content"])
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

    runtime.submit_user_text("/write notes/plan.txt hello agent")

    assert (workspace / "notes" / "plan.txt").read_text(encoding="utf-8") == "hello agent"
    assert EventType.AGENT_TASK_STARTED in seen
    assert EventType.AGENT_STEP_FINISHED in seen
    assert replies[-1].startswith("我已经处理好了：写入 notes/plan.txt。")
    assert assessments[-1]["intent"] == "agent_request"
    assert assessments[-1]["response_style"] == "practical"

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
        agent=AgentSection(mode="agent", workspace_root=workspace),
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
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("/write ../outside.txt no")

    assert not outside.exists()
    assert replies[-1].startswith("我没能完成：写入 ../outside.txt。")
    assert "失败（超出授权文件夹）" in replies[-1]
    assert "escapes agent workspace" in replies[-1]
    assert step_payloads[-1]["error_type"] == "workspace_boundary"

def test_agent_mode_keeps_plain_chat_out_of_agent_planner(tmp_path: Path) -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import agent_boundary_text

    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="agent", workspace_root=workspace),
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
    providers.llm = AgentPlannerLLMProvider('{"mode":"agent","goal":"不该执行","actions":[]}')
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("解释一下这个项目的定位")

    assert replies == ["normal chat should not run"]
    assert "context_pack_built" not in replies[-1]
    assert context_pack_events[-1]["phase"] == "chat"
    assert context_pack_events[-1]["intent"] == "chat"
    assert context_pack_events[-1]["section_present"]["relationship_context"] is True
    assert "长期伙伴" in context_pack_events[-1]["previews"]["relationship_context"]
    assert agent_decisions[-1]["source"] == "agent_boundary"
    assert agent_decisions[-1]["mode"] == "chat"
    assert agent_decisions[-1]["parse_ok"] is True
    assert agent_decisions[-1]["action_count"] == 0
    assert agent_decisions[-1]["reason"] == "ordinary_chat_skipped_agent_planner"
    assert agent_decisions[-1]["intent"] == "chat"
    assert "普通聊天处理" in agent_boundary_text(agent_decisions[-1], translator("zh-CN"))
    assert EventType.AGENT_TASK_STARTED not in seen
    assert providers.llm.planner_prompt_seen is False
    assert "长期伙伴" in providers.llm.last_relationship_context
    assert "- 意图: chat" in providers.llm.last_companion_state
    assert "- 关系角色: long_term_companion" in providers.llm.last_companion_state
    assert "功能服务于长期陪伴，不把用户当成工单" in providers.llm.last_companion_state
    assert "默认作为普通陪伴聊天回应" in providers.llm.last_capability_boundary

def test_agent_mode_uses_llm_planner_for_workspace_actions(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="agent", workspace_root=workspace),
    )
    events = EventBus()
    seen: list[EventType] = []
    finished_payloads: list[dict[str, object]] = []
    agent_decisions: list[dict[str, object]] = []
    plan_payloads: list[dict[str, object]] = []
    started_steps: list[dict[str, object]] = []
    finished_steps: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            finished_payloads.append(event.payload)
        if event.type is EventType.AGENT_DECISION_MADE:
            agent_decisions.append(event.payload)
        if event.type is EventType.AGENT_TASK_PLAN_CREATED:
            plan_payloads.append(event.payload)
        if event.type is EventType.AGENT_STEP_STARTED:
            started_steps.append(event.payload)
        if event.type is EventType.AGENT_STEP_FINISHED:
            finished_steps.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = AgentPlannerLLMProvider(
        """
        {"mode":"agent","goal":"创建计划文件","actions":[{"tool":"write_text","arguments":{"path":"plans/today.txt","content":"先整理需求。"}}]}
        """
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("帮我在工作区里建一个今天计划文件")

    assert (workspace / "plans" / "today.txt").read_text(encoding="utf-8") == "先整理需求。"
    assert EventType.AGENT_TASK_STARTED in seen
    assert plan_payloads[-1]["goal"] == "创建计划文件"
    assert plan_payloads[-1]["steps"][0]["tool"] == "write_text"
    assert plan_payloads[-1]["steps"][0]["risk"] == "medium"
    assert plan_payloads[-1]["steps"][0]["summary"] == "写入 plans/today.txt（6 字）"
    assert plan_payloads[-1]["steps"][0]["arguments"] == {
        "content": {"chars": 6},
        "path": "plans/today.txt",
    }
    assert started_steps[-1]["summary"] == "写入 plans/today.txt（6 字）"
    assert finished_steps[-1]["summary"] == "写入 plans/today.txt（6 字）"
    assert "先整理需求" not in str(plan_payloads[-1])
    assert "先整理需求" not in str(started_steps[-1])
    assert "先整理需求" not in str(finished_steps[-1])
    assert providers.llm.planner_prompt_seen is True
    assert agent_decisions[-1]["source"] == "agent_planner"
    assert agent_decisions[-1]["mode"] == "agent"
    assert agent_decisions[-1]["parse_ok"] is True
    assert agent_decisions[-1]["goal"] == "创建计划文件"
    assert agent_decisions[-1]["action_count"] == 1
    assert agent_decisions[-1]["tools"] == ["write_text"]
    assert "- 意图: agent_request" in providers.llm.last_companion_state
    assert "授权边界" in providers.llm.last_companion_state
    assert "默认作为普通陪伴聊天回应" in providers.llm.last_capability_boundary
    assert finished_payloads[-1]["task_state"] == "agent_completed"
    assert finished_payloads[-1]["avatar_motion"] == "thinking"
    assert finished_payloads[-1]["tts_style"] == "clear"

def test_agent_mode_third_party_cli_planner_can_omit_actions(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    script = tmp_path / "fake_codex_runtime.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import sys",
                "prompt = sys.stdin.read()",
                "assert 'Goal: codex runtime task' in prompt",
                "assert 'User message:' in prompt",
                "assert '帮我整理工作区里的 README' in prompt",
                "print(json.dumps({'type': 'task_complete', 'summary': 'codex runtime finished'}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(
            mode="agent",
            engine="codex_cli",
            workspace_root=workspace,
        ),
    )
    events = EventBus()
    seen: list[EventType] = []
    finished_payloads: list[dict[str, object]] = []
    agent_decisions: list[dict[str, object]] = []
    plan_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            finished_payloads.append(event.payload)
        if event.type is EventType.AGENT_DECISION_MADE:
            agent_decisions.append(event.payload)
        if event.type is EventType.AGENT_TASK_PLAN_CREATED:
            plan_payloads.append(event.payload)

    events.subscribe(capture)
    providers = ProviderRegistry(config)
    providers.llm = AgentPlannerLLMProvider('{"mode":"agent","goal":"codex runtime task"}')
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=MemoryService(
            store=MarkdownMemoryStore(config.memory.path),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=providers,
        avatar_director=AvatarDirector(events),
    )
    _override_test_cli_process(runtime._agent_runtime, [sys.executable, str(script)])

    runtime.submit_user_text("帮我整理工作区里的 README")

    assert EventType.AGENT_TASK_STARTED in seen
    assert agent_decisions[-1]["mode"] == "agent"
    assert agent_decisions[-1]["parse_ok"] is True
    assert agent_decisions[-1]["goal"] == "codex runtime task"
    assert agent_decisions[-1]["action_count"] == 0
    assert plan_payloads[-1]["steps"][0]["tool"] == "codex_cli"
    assert "codex runtime finished" in finished_payloads[-1]["content"]
    assert finished_payloads[-1]["task_state"] == "agent_completed"

def test_agent_mode_local_tools_still_require_planner_actions(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="agent", engine="local_tools", workspace_root=workspace),
    )
    events = EventBus()
    seen: list[EventType] = []
    agent_decisions: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type is EventType.AGENT_DECISION_MADE:
            agent_decisions.append(event.payload)

    events.subscribe(capture)
    providers = ProviderRegistry(config)
    providers.llm = AgentPlannerLLMProvider('{"mode":"agent","goal":"missing actions"}')
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=MemoryService(
            store=MarkdownMemoryStore(config.memory.path),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("帮我在工作区里建一个文件")

    assert EventType.AGENT_TASK_STARTED not in seen
    assert agent_decisions[-1]["mode"] == "fallback_chat"
    assert agent_decisions[-1]["parse_ok"] is False
    assert agent_decisions[-1]["failure_type"] == "planner_parse_failed"

def test_agent_mode_emits_fallback_decision_when_planner_output_is_invalid(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="agent", workspace_root=workspace),
    )
    events = EventBus()
    seen: list[EventType] = []
    replies: list[str] = []
    agent_decisions: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            replies.append(event.payload["content"])
        if event.type is EventType.AGENT_DECISION_MADE:
            agent_decisions.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = AgentPlannerLLMProvider("这不是 JSON")
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("帮我在工作区里新建 notes.txt")

    assert EventType.AGENT_TASK_STARTED not in seen
    assert replies == ["normal chat should not run"]
    assert agent_decisions[-1]["source"] == "agent_planner"
    assert agent_decisions[-1]["mode"] == "fallback_chat"
    assert agent_decisions[-1]["parse_ok"] is False
    assert agent_decisions[-1]["failure_type"] == "planner_parse_failed"
    assert agent_decisions[-1]["action_count"] == 0
    assert agent_decisions[-1]["tools"] == []
    assert agent_decisions[-1]["raw_preview"] == "这不是 JSON"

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
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.update_agent_settings(
        mode="agent",
        engine="local_tools",
        workspace_root=workspace,
        cli_executable="",
    )
    runtime.submit_user_text("/write live.txt now")

    assert runtime.config.agent.mode == "agent"
    assert runtime.config.agent.engine == "local_tools"
    assert runtime.config.agent.workspace_root == workspace
    assert runtime.config.agent.cli_executable == ""
    assert runtime.available_agent_tools() == [
        "delete_path",
        "list_dir",
        "move_path",
        "read_text",
        "write_text",
    ]
    assert (workspace / "live.txt").read_text(encoding="utf-8") == "now"
    assert EventType.AGENT_TASK_STARTED in seen

def test_action_executor_rejects_paths_outside_workspace(tmp_path: Path) -> None:
    executor = ActionExecutor(workspace_root=tmp_path)

    result = executor.execute(AgentAction("read_text", {"path": "../outside.txt"}))
    write_result = executor.execute(
        AgentAction("write_text", {"path": "../outside.txt", "content": "no"})
    )
    delete_result = executor.execute(AgentAction("delete_path", {"path": "../outside.txt"}))
    move_result = executor.execute(
        AgentAction("move_path", {"source": "inside.txt", "target": "../outside.txt"})
    )

    assert result.ok is False
    assert result.error_type == "workspace_boundary"
    assert "escapes agent workspace" in result.error
    assert write_result.ok is False
    assert write_result.error_type == "workspace_boundary"
    assert "escapes agent workspace" in write_result.error
    assert delete_result.ok is False
    assert delete_result.error_type == "workspace_boundary"
    assert "escapes agent workspace" in delete_result.error
    assert move_result.ok is False
    assert move_result.error_type == "workspace_boundary"
    assert "escapes agent workspace" in move_result.error
    assert not (tmp_path.parent / "outside.txt").exists()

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
    executor = ActionExecutor(workspace_root=tmp_path)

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

def test_action_executor_passes_command_environment(tmp_path: Path) -> None:
    executor = ActionExecutor(workspace_root=tmp_path)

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
    executor = ActionExecutor(workspace_root=tmp_path)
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

def test_action_executor_classifies_not_found_and_command_failures(tmp_path: Path) -> None:
    executor = ActionExecutor(workspace_root=tmp_path)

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
    executor = ActionExecutor(workspace_root=tmp_path)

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
    executor = ActionExecutor(workspace_root=tmp_path)

    result = executor.execute(
        AgentAction(
            "run_command",
            {
                "command": ["python", "-c", "print('x' * 50)"],
                "output_limit": 12,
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
    assert result.output.startswith("xxxxxxxxxxxx")
    assert "truncated" in result.output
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
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    assert runtime.available_agent_tools() == [
        "delete_path",
        "list_dir",
        "move_path",
        "read_text",
        "write_text",
    ]

    result = runtime.run_agent_task(
        goal="should not run shell",
        actions=[AgentAction("run_command", {"command": ["python", "-c", "print('no')"]})],
    )

    assert result.ok is False
    assert "Unknown agent tool" in result.results[0].error

def test_memory_records_agent_task_results_as_markdown_episodes(tmp_path: Path) -> None:
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )

    memory_id = memory.record_task_result(goal="检查项目", result="Status: ok\n1. compile: ok")
    episode_files = list((tmp_path / "memory" / "items" / "task").glob("*.md"))

    assert memory_id.startswith("mem_")
    assert episode_files
    content = "\n".join(path.read_text(encoding="utf-8") for path in episode_files)
    assert '"category":"task"' in content
    assert '"source":"agent_task"' in content
    assert '"episode_type":"task_result"' in content
    assert memory.list_memory_items()[0]["episode_type"] == "task_result"
    assert "检查项目" in content
    assert "Status: ok" in memory.build_context("检查项目")
