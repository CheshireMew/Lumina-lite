from __future__ import annotations

import sys
from types import SimpleNamespace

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

def test_assessment_agent_request_preserves_runtime_emotion_without_role_wording() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn, assessment_for_agent_task
    from lumina_lite.companion.speech_pipeline import tts_style_for_assessment

    assessment = assessment_for_agent_task(
        assess_companion_turn("我现在很焦虑，帮我运行项目检查。")
    )
    state_payload = assessment.to_event_payload()

    assert assessment.intent == "agent_request"
    assert assessment.emotion == "low"
    assert assessment.intimacy == "needs_comfort"
    assert assessment.response_style == "practical"
    assert tts_style_for_assessment(assessment) == "soft"
    assert "response_strategy" not in state_payload

def test_assessment_no_longer_routes_local_tasks_by_keywords() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    assessment = assess_companion_turn("帮我运行项目检查。")

    assert assessment.intent == "chat"
    assert assessment.emotion == "calm"
    assert assessment.memory_action == "append_raw"
    assert "response_strategy" not in assessment.to_event_payload()

def test_workspace_creation_language_stays_out_of_local_assessment_routing() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    assessment = assess_companion_turn("帮我在工作区里建一个今天计划文件。")

    assert assessment.intent == "planning"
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

def test_turn_envelope_parser_returns_speech_task_and_control_in_one_object() -> None:
    from lumina_lite.companion.role.gate import parse_turn_envelope

    base = {
        "scene": "用户明确要求整理会议记录",
        "user_intent": "立即执行整理任务",
        "response_strategy": "自然承接并生成可执行任务说明",
        "speech": "好，我来整理。",
        "affect": "neutral",
        "stance": {},
        "relationship_observation": {},
        "grounding": {
            "claims": [
                {"text": "用户要求整理记录", "source_refs": ["current_message"]}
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
                },
                "task_control": None,
            },
            ensure_ascii=False,
        ),
        evidence_ids=frozenset(),
        runtime_ids=frozenset({"task_runtime"}),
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
                "speech": "我看看它现在做到哪了。",
                "grounding": {
                    "claims": [
                        {"text": "存在目标任务", "source_refs": ["task_runtime"]}
                    ],
                    "uncertain_points": [],
                },
                "task": None,
                "task_control": {"action": "status", "task_id": "task_123"},
            },
            ensure_ascii=False,
        ),
        evidence_ids=frozenset(),
        runtime_ids=frozenset({"task_runtime"}),
        conversation_ids=frozenset(),
        agent_enabled=True,
        display_name="夜希",
    )

    assert task_turn.should_execute is True
    assert task_turn.speech == "好，我来整理。"
    assert task_turn.task is not None
    assert task_turn.task.relevant_context[0].source == "turn_12"
    assert "标题沿用上周的格式" in task_turn.task.to_cli_text()
    assert control_turn.task_control is not None
    assert control_turn.task_control.action == "status"
    assert control_turn.task_control.task_id == "task_123"


def test_external_cli_prompt_uses_task_brief_without_companion_persona(tmp_path: Path) -> None:
    from lumina_lite.companion.agent_runtime import AgentExecutionRequest, _external_cli_prompt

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

def test_settings_dialog_agent_cli_default_executable_hint() -> None:
    from lumina_lite.companion.agent_runtime import _codex_app_server_command, _grok_acp_command
    from lumina_lite.config.cli_catalog import cli_definitions, get_cli_definition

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
    assert default_agent_cli_argv("lumina_agent")
    assert {item.cli_id for item in cli_definitions()} == {
        "lumina_agent",
        "claude_code",
        "codex_cli",
        "grok_build",
    }
    assert get_cli_definition("codex_cli").executable == "codex"
    assert get_cli_definition("lumina_agent").bundled is True
    for cli_id in ("lumina_agent", "claude_code", "codex_cli", "grok_build"):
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
    assert 'model_provider="lumina_agent"' in command
    assert 'model_providers.lumina_agent.wire_api="chat"' in command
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
    assert 'model_provider="lumina_agent"' in command_with_other_config


def test_cli_catalog_discovers_custom_npm_prefix_without_process_path(tmp_path: Path, monkeypatch) -> None:
    from lumina_lite.config.cli_catalog import get_cli_definition, resolve_cli_executable

    prefix = tmp_path / "npm-global"
    prefix.mkdir()
    executable = prefix / ("codex.CMD" if os.name == "nt" else "codex")
    executable.write_text("@echo off\n" if os.name == "nt" else "#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("NPM_CONFIG_PREFIX", str(prefix))
    monkeypatch.setattr("lumina_lite.config.cli_catalog.shutil.which", lambda _name: None)

    definition = get_cli_definition("codex_cli")
    assert definition is not None
    assert Path(resolve_cli_executable(definition)) == executable


def test_cli_account_diagnostics_check_real_login_state(monkeypatch) -> None:
    from lumina_lite.config.cli_catalog import cli_auth_snapshot

    monkeypatch.setattr(
        "lumina_lite.config.cli_catalog.resolve_cli_executable",
        lambda definition: f"{definition.executable}.exe",
    )

    def fake_run(command, **_kwargs):
        if "claude.exe" in command[0]:
            return SimpleNamespace(returncode=0, stdout='{"loggedIn": false, "authMethod": "none"}', stderr="")
        if "grok.exe" in command[0]:
            return SimpleNamespace(returncode=0, stdout="You are not authenticated.", stderr="")
        return SimpleNamespace(returncode=0, stdout="Logged in using ChatGPT", stderr="")

    monkeypatch.setattr("lumina_lite.config.cli_catalog.subprocess.run", fake_run)

    assert cli_auth_snapshot("claude_code")["authenticated"] is False
    assert cli_auth_snapshot("codex_cli")["authenticated"] is True
    assert cli_auth_snapshot("grok_build")["authenticated"] is False

def test_agent_cli_fixed_argv_injects_model_provider_and_permission_modes() -> None:
    from lumina_lite.companion.agent_runtime import _augment_claude_command, _codex_app_server_command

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
    assert 'model_provider="lumina_agent"' in codex_command


def test_agent_cli_log_display_redacts_inline_secrets_without_hiding_arguments() -> None:
    from lumina_lite.companion.agent_runtime import _redact_command_display

    displayed = _redact_command_display(
        ["claude", "--model", "deepseek-v4-pro", "api_key=secret-value"]
    )

    assert displayed == ["claude", "--model", "deepseek-v4-pro", "api_key=[redacted]"]


def test_permission_mode_catalog_uses_cli_specific_labels_and_shared_values() -> None:
    from lumina_lite.config.cli_catalog import permission_mode_options

    lumina = permission_mode_options("lumina_agent")
    claude = permission_mode_options("claude_code")
    codex = permission_mode_options("codex_cli")

    assert [item["value"] for item in lumina] == ["plan", "accept_edits", "auto"]
    assert [item["value"] for item in claude] == ["plan", "accept_edits", "auto"]
    assert [item["value"] for item in codex] == ["plan", "accept_edits", "auto"]
    assert "只读" in lumina[0]["label"]
    assert "交互批准" in claude[1]["label"]
    assert "Workspace write" in codex[1]["label"]


def test_agent_cli_argv_is_rebuilt_from_executable_and_typed_config_only() -> None:
    from lumina_lite.companion.agent_runtime import _augment_claude_command, _codex_app_server_command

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
    assert runtime.config.agent.permission_mode == "auto"
    assert any("已切到任务模式" in reply for reply in replies)
    assert any("权限模式已切到 允许编辑" in reply for reply in replies)
    assert any("权限模式已切到 工作区内自动执行" in reply for reply in replies)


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
        assert runtime.config.agent.permission_mode == "accept_edits"
        assert "允许编辑" in replies[-1]

        runtime.update_agent_settings(
            cli_id="claude_code",
            auth_mode="account",
            permission_mode="plan",
        )
        runtime.submit_user_text("/permission edit")

        assert runtime.config.agent.permission_mode == "accept_edits"
        assert "允许编辑" in replies[-1]
    finally:
        runtime.shutdown()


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
        memory=MemoryService(
            store=MarkdownMemoryStore(tmp_path / "memory"),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=ProviderRegistry(config),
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
    assert set(agent_snapshot["tools"]) == {"codex"}
    assert isinstance(agent_snapshot["tools"]["codex"]["available"], bool)
    assert agent_snapshot["execution"]["required"] is True
    assert agent_snapshot["execution"]["configured"] is True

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
                    "source": "chat_model",
                    "mode": "chat",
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
            "assessment": {"intent": "agent_request"},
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

def test_agent_result_role_facts_are_bounded_and_fallback_hides_raw_cli_output() -> None:
    from lumina_lite.companion.agent_control import format_agent_companion_fallback
    from lumina_lite.companion.runtime import _task_result_role_facts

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

    facts = _task_result_role_facts(result)
    fallback = format_agent_companion_fallback(result)

    assert facts["task"]["ok"] is False
    assert str(facts["result_1"]["error"]).startswith("Path escapes agent workspace")
    assert len(str(facts["result_1"]["error"])) <= 1601
    assert fallback.startswith("这次没能完成，卡在超出授权文件夹。")
    assert "Path escapes agent workspace" not in fallback


def test_agent_artifact_links_are_appended_once_with_absolute_path(tmp_path: Path) -> None:
    from lumina_lite.companion.agent_control import append_agent_artifact_links

    target = tmp_path / "我爱你.txt"
    result = AgentTaskResult(
        goal="创建文件",
        results=[ActionResult(tool="claude_code", ok=True, output="done")],
        artifacts=(
            AgentArtifact(path=str(target), relative_path=target.name, change="created"),
        ),
    )

    reply = append_agent_artifact_links("放好啦。", result)

    assert reply.count(str(target)) == 1
    assert reply.count("lumina-folder://open?path=") == 1
    assert "点击打开所在文件夹" in reply


def test_agent_artifact_evidence_records_hashes_and_deleted_files(tmp_path: Path) -> None:
    from lumina_lite.companion.agent_results import (
        WorkspaceFileEvidence,
        snapshot_workspace_files,
        workspace_artifacts_since,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    modified = workspace / "modified.txt"
    modified.write_text("before", encoding="utf-8")
    before = snapshot_workspace_files(workspace)
    before["deleted.txt"] = WorkspaceFileEvidence(
        mtime_ns=1,
        size=9,
        sha256="deleted-before-hash",
    )

    modified.write_text("after", encoding="utf-8")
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

def test_runtime_runs_agent_task_through_single_runtime_boundary(tmp_path: Path) -> None:
    from lumina_lite.observability import current_observability_context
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
    trace_contexts = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type is EventType.AGENT_TASK_STARTED:
            started_payloads.append(event.payload)
            trace_contexts.append(current_observability_context())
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

    assert not hasattr(runtime, "run_agent_task")
    result = runtime._agent_runtime.run(
        AgentExecutionRequest(
            goal="检查本地文件",
            actions=[AgentAction("read_text", {"path": "notes.txt"})],
        )
    )

    assert result.ok is True
    assert "agent-ready" in result.results[0].output
    assert runtime._agent_runtime.available_tools() == ["lumina_agent"]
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
    assert result.task_id == started_payloads[-1]["task_id"]
    assert trace_contexts[-1].trace_id.startswith("trace_agent_")
    assert trace_contexts[-1].task_id == started_payloads[-1]["task_id"]
    assert finished_payloads[-1]["status"] == "completed"
    assert finished_payloads[-1]["completed_steps"] == 1
    assert finished_payloads[-1]["failed_steps"] == 0
    assert plan_payloads[-1]["goal"] == "检查本地文件"
    assert plan_payloads[-1]["step_count"] == 1
    assert plan_payloads[-1]["steps"][0]["tool"] == "lumina_agent"
    assert plan_payloads[-1]["steps"][0]["risk"] == "medium"
    assert plan_payloads[-1]["steps"][0]["known"] is True
    assert plan_payloads[-1]["steps"][0]["summary"] == "通过 lumina_agent 执行 Agent 任务"
    assert "workspace_root" in plan_payloads[-1]["steps"][0]["arguments"]
    assert started_steps[-1]["summary"] == "通过 lumina_agent 执行 Agent 任务"
    assert finished_steps[-1]["summary"] == "通过 lumina_agent 执行 Agent 任务"
    assert memory.build_context("检查") == ""
    assert memory.list_memory_items() == []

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

    assert not hasattr(runtime, "run_agent_task")
    result = runtime._agent_runtime.run(AgentExecutionRequest(goal="空任务", actions=[]))

    assert result.ok is False
    assert result.results[0].tool == "lumina_agent"
    assert result.results[0].error_type == "config_missing"
    assert "execution API configuration is incomplete" in result.results[0].error
    assert EventType.AGENT_TASK_STARTED in seen
    assert EventType.AGENT_TASK_PLAN_CREATED in seen
    assert EventType.AGENT_STEP_STARTED in seen
    assert EventType.AGENT_TASK_FINISHED in seen
    assert started_payloads[-1]["task_id"]
    assert started_payloads[-1]["status"] == "running"
    assert plan_payloads[-1]["goal"] == "空任务"
    assert plan_payloads[-1]["step_count"] == 1
    assert plan_payloads[-1]["steps"][0]["tool"] == "lumina_agent"
    assert finished_payloads[-1]["task_id"] == started_payloads[-1]["task_id"]
    assert finished_payloads[-1]["status"] == "failed"
    assert finished_payloads[-1]["completed_steps"] == 0
    assert finished_payloads[-1]["failed_steps"] == 1
    assert memory.build_context("空任务") == ""
    assert memory.list_memory_items() == []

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
            "from pathlib import Path; import sys; data=sys.stdin.read(); Path('created.txt').write_text('done', encoding='utf-8'); print('CLI saw goal=' + data.split('Goal: ', 1)[1].splitlines()[0])",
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
    assert [(item.relative_path, item.change) for item in result.artifacts] == [
        ("created.txt", "created")
    ]
    assert Path(result.artifacts[0].path).read_text(encoding="utf-8") == "done"
    assert EventType.AGENT_TASK_STARTED in seen
    assert EventType.AGENT_TASK_PLAN_CREATED in seen
    assert EventType.AGENT_STEP_STARTED in seen
    assert EventType.AGENT_STEP_FINISHED in seen
    assert EventType.AGENT_TASK_FINISHED in seen
    assert memory.build_context("CLI") == ""

def test_agent_runtime_builds_specific_third_party_cli_backends(tmp_path: Path) -> None:
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )

    claude_backend = build_agent_backend(
        cli_id="claude_code",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    codex_backend = build_agent_backend(
        cli_id="codex_cli",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    grok_backend = build_agent_backend(
        cli_id="grok_build",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
    )

    assert isinstance(claude_backend, ClaudeCodeBackend)
    assert isinstance(codex_backend, CodexCliBackend)
    assert isinstance(grok_backend, GrokBuildBackend)
    assert claude_backend.available_tools() == ["claude_code"]
    assert codex_backend.available_tools() == ["codex_cli"]
    assert grok_backend.available_tools() == ["grok_build"]


def test_lumina_agent_cli_runs_natural_task_with_execution_api_tools(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from lumina_lite import agent_cli

    responses = iter(
        [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "write_text",
                            "arguments": '{"path":"notes/result.txt","content":"done"}',
                        },
                    }
                ],
            },
            {"role": "assistant", "content": "已经写好了。"},
        ]
    )
    monkeypatch.setattr(agent_cli, "_chat_completion", lambda *args, **kwargs: next(responses))

    summary = agent_cli._run_task(
        {
            "prompt": "创建结果文件",
            "workspace": str(tmp_path),
            "permission_mode": "accept_edits",
            "provider": {
                "base_url": "https://api.example/v1",
                "api_key": "secret",
                "model": "task-model",
            },
        }
    )

    assert summary == "已经写好了。"
    assert (tmp_path / "notes" / "result.txt").read_text(encoding="utf-8") == "done"

def test_agent_runtime_reports_cli_capability_status(tmp_path: Path, monkeypatch) -> None:
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    custom_runtime = AgentRuntimeService(
        cli_id="codex_cli",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
    )
    invalid_runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
    )

    codex_path = tmp_path / "codex.cmd"
    codex_path.write_text("@echo off\n", encoding="utf-8")
    monkeypatch.setattr(
        "lumina_lite.companion.agent_runtime.resolve_cli_executable",
        lambda definition: str(codex_path) if definition.cli_id == "codex_cli" else "",
    )
    monkeypatch.setattr("lumina_lite.companion.agent_runtime.shutil.which", lambda _name: None)
    monkeypatch.setattr(
        CodexCliBackend,
        "_probe_command",
        lambda self, executable: {"available": True, "reason": "", "version": "codex test"},
    )
    custom_status = custom_runtime.capability_status()
    invalid_status = invalid_runtime.capability_status()

    assert custom_status["engine"] == "codex_cli"
    assert custom_status["available"] is True
    assert custom_status["command_source"] == "registry"
    assert custom_status["reason"] == ""
    assert str(custom_status["command"]).startswith(f"{codex_path} app-server --stdio")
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
            cli_id="lumina_agent",
            workspace_root=tmp_path / "workspace",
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
    assert status["agent"]["engine"] == "lumina_agent"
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
        cli_id="claude_code",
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


def test_claude_final_result_does_not_duplicate_the_same_assistant_text() -> None:
    from lumina_lite.companion.agent_runtime import CliRunState

    state = CliRunState()
    state.append_output("已经帮你创建好啦！ 💕")
    state.set_result("已经帮你创建好啦！   💕")

    assert state.output == "已经帮你创建好啦！   💕"
    assert state.output.count("已经帮你创建好啦") == 1


def test_cli_metadata_collects_reported_model_and_usage_for_postmortem() -> None:
    from lumina_lite.companion.agent_runtime import CliRunState, _collect_cli_metadata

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
                "        print(json.dumps({'method': 'item/agentMessage/delta', 'params': {'delta': 'codex working'}}), flush=True)",
                "        print(json.dumps({'method': 'item/agentMessage/delta', 'params': {'delta': ' codex finished'}}), flush=True)",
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
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    agent_runtime = AgentRuntimeService(
        cli_id="codex_cli",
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
    assert deltas == ["codex working", " codex finished"]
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
                "        result = {'authMethods': [{'id': 'cached_token'}, {'id': 'xai.api_key'}]}",
                "        print(json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': result}), flush=True)",
                "    elif method == 'authenticate':",
                "        assert message['params']['methodId'] == 'cached_token'",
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
                "        update = {'jsonrpc': '2.0', 'method': 'session/update', 'params': {'sessionId': 'grok-session', 'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'grok finished'}}}}",
                "        print(json.dumps(update), flush=True)",
                "        print(json.dumps({'jsonrpc': '2.0', 'id': prompt_id, 'result': {'stopReason': 'end_turn'}}), flush=True)",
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
    workspace = tmp_path / "workspace"
    agent_runtime = AgentRuntimeService(
        cli_id="grok_build",
        events=events,
        memory=memory,
        workspace_root=workspace,
        allow_shell=False,
        command_timeout_seconds=10,
        permission_mode="auto",
    )
    _override_test_cli_process(agent_runtime, [sys.executable, str(script), str(workspace)])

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
                "        print(json.dumps({'method': 'item/agentMessage/delta', 'params': {'delta': 'decision=' + decision}}), flush=True)",
                "        print(json.dumps({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}}), flush=True)",
            ]
        ),
        encoding="utf-8",
    )
    events = EventBus()
    permission_events: list[dict] = []
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = AgentRuntimeService(
        cli_id="codex_cli",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )

    def capture(event) -> None:
        if event.type is EventType.AGENT_CLI_PERMISSION_REQUIRED:
            permission_events.append(event.payload)
            assert runtime.answer_permission(str(event.payload["question_id"]), "yes")

    events.subscribe(capture)
    _override_test_cli_process(runtime, [sys.executable, str(script)])

    result = runtime.run(AgentExecutionRequest(goal="approval relay"))

    assert result.ok is True
    assert "decision=decline" in result.results[0].output
    assert permission_events == []


def test_auto_permission_checks_workspace_before_background_reply(tmp_path: Path) -> None:
    from lumina_lite.companion.agent_runtime import CliPermissionQuestion

    events = EventBus()
    runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=events,
        memory=MemoryService(
            store=MarkdownMemoryStore(tmp_path / "memory"),
            event_bus=events,
            recent_turn_limit=20,
        ),
        workspace_root=tmp_path / "workspace",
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

    assert runtime._backend._automatic_permission_answer(inside) == "yes"
    assert runtime._backend._automatic_permission_answer(outside) == "no"
    assert runtime._backend._automatic_permission_answer(escaped_command) == "no"
    assert runtime._backend._automatic_permission_answer(outside_read) == "yes"
    assert "允许读取工作区外文件" in outside.tool_input["lumina_denial_reason"]


def test_claude_assistant_tool_use_is_not_misclassified_as_permission(tmp_path: Path) -> None:
    script = tmp_path / "fake_claude_tool_use.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import sys",
                "sys.stdin.readline()",
                "print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'Write', 'input': {'file_path': 'inside.txt'}}]}}), flush=True)",
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': 'normal tool event'}), flush=True)",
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
        memory=MemoryService(
            store=MarkdownMemoryStore(tmp_path / "memory"),
            event_bus=events,
            recent_turn_limit=20,
        ),
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )
    _override_test_cli_process(runtime, [sys.executable, str(script), "--input-format", "stream-json"])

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
                "assert '--settings' not in sys.argv",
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
        cli_id="claude_code",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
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
    assert "--settings" not in displayed_command
    assert "--model agent-main" in displayed_command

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
                "assert 'model_provider=\"lumina_agent\"' in sys.argv",
                "assert 'model_providers.lumina_agent.base_url=\"https://agent.example/v1\"' in sys.argv",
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
                "        print(json.dumps({'method': 'item/agentMessage/delta', 'params': {'delta': 'codex api injected'}}), flush=True)",
                "        print(json.dumps({'method': 'turn/completed', 'params': {'turn': {'status': 'completed'}}}), flush=True)",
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
        cli_id="codex_cli",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
        cli_config=CliProviderConfig(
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
                "print(json.dumps({'type': 'control_request', 'request_id': 'request-1', 'request': {'subtype': 'can_use_tool', 'tool_name': 'Write', 'input': {'file_path': 'inside.txt', 'content': 'ok'}, 'permission_suggestions': []}}), flush=True)",
                "answer = json.loads(sys.stdin.readline())",
                "assert answer['type'] == 'control_response'",
                "assert answer['response']['request_id'] == 'request-1'",
                "print(json.dumps({'type': 'result', 'subtype': 'success', 'result': 'permission behavior=' + answer['response']['response']['behavior']}), flush=True)",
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
        cli_id="claude_code",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )
    _override_test_cli_process(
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
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    agent_runtime = AgentRuntimeService(
        cli_id="claude_code",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=0.2,
        permission_mode="accept_edits",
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
        cli_id="claude_code",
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
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("/write notes.txt hello")

    assert not (workspace / "notes.txt").exists()
    assert EventType.AGENT_TASK_STARTED not in seen
    assert EventType.MEMORY_TURN_RECORDED in seen

def test_agent_result_is_rephrased_once_by_chat_model_and_only_that_reply_is_spoken(
    tmp_path: Path,
) -> None:
    from lumina_lite.observability import current_observability_context
    workspace = tmp_path / "workspace"
    target = workspace / "我爱你.txt"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        agent=AgentSection(mode="agent", workspace_root=workspace, permission_mode="accept_edits"),
    )
    events = EventBus()
    finished_payloads: list[dict[str, object]] = []
    tts_trace_contexts = []

    def capture(event) -> None:
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            finished_payloads.append(event.payload)
        if event.type is EventType.TTS_STARTED:
            tts_trace_contexts.append(current_observability_context())

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)

    class NaturalResultProvider:
        provider_id = "natural_agent_result"
        context_window_tokens = 16_384
        max_output_tokens = 2_048

        def __init__(self) -> None:
            self.decision_packs = []
            self.result_packs = []

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

        def generate_reply(self, context, pack) -> str:
            del context
            if "长期记忆整理器" in pack.system_prompt:
                return '{"operations":[]}'
            if pack.request_purpose == "conversation_turn":
                self.decision_packs.append(pack)
                return role_envelope_for(
                    pack,
                    "我来写。",
                    route="task",
                    dialogue_act="task_ack",
                    task={
                        "goal": "创建我爱你.txt",
                        "instructions": "在授权工作区创建我爱你.txt，内容为我爱你。",
                        "relevant_context": [
                            {"source": "current_message", "content": "文件内容是我爱你"}
                        ],
                        "constraints": ["使用 UTF-8 文本"],
                        "expected_outputs": ["我爱你.txt"],
                    },
                )
            if pack.request_purpose == "runtime_event_turn":
                self.result_packs.append(pack)
                return role_envelope_for(
                    pack,
                    "写好了，打开下面的路径就能看到。",
                    affect="happy",
                )
            raise AssertionError(pack.request_purpose)

        def stream_reply(self, context, pack):
            yield self.generate_reply(context, pack)

    result_provider = NaturalResultProvider()
    providers.llm = result_provider
    providers.tts = FakeTTSProvider()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    agent_requests = []

    def run_agent(request, *, execution_token):
        del execution_token
        assert finished_payloads and finished_payloads[-1]["message_phase"] == "task_ack"
        agent_requests.append(request)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("我爱你", encoding="utf-8")
        return AgentTaskResult(
            goal="创建我爱你.txt",
            results=[ActionResult(tool="claude_code", ok=True, output="RAW CLI SYSTEM RESULT")],
            artifacts=(
                AgentArtifact(
                    path=str(target),
                    relative_path=target.name,
                    change="created",
                ),
            ),
        )

    runtime._agent_runtime.run = run_agent  # type: ignore[method-assign]

    try:
        runtime.submit_user_text('/write 我爱你.txt 我爱你')
        deadline = time.time() + 2
        while len(providers.tts.spoken) < 2 and time.time() < deadline:
            time.sleep(0.01)

        assert len(finished_payloads) == 2
        assert finished_payloads[0]["message_phase"] == "task_ack"
        assert finished_payloads[0]["content"] == "我来写。"
        assert "歪头" not in str(finished_payloads[0]["content"])
        assert finished_payloads[1]["message_phase"] == "task_result"
        reply = str(finished_payloads[1]["content"])
        assert reply.count("写好了") == 1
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
        assert len(result_provider.decision_packs) == 1
        assert result_provider.decision_packs[0].request_purpose == "conversation_turn"
        assert "response_strategy" in result_provider.decision_packs[0].system_prompt
        assert "用户可见回复协议" not in result_provider.decision_packs[0].system_prompt
        assert len(result_provider.result_packs) == 1
        assert result_provider.result_packs[0].request_purpose == "runtime_event_turn"
        assert "RAW CLI SYSTEM RESULT" in result_provider.result_packs[0].companion_state
        assert "先说结果" not in result_provider.result_packs[0].system_prompt
        assert agent_requests[0].task_brief["relevant_context"] == [
            {"source": "current_message", "content": "文件内容是我爱你"}
        ]
        assert not hasattr(agent_requests[0], "context_prompt")
        assert providers.tts.spoken == [
            "我来写。",
            "写好了，打开下面的路径就能看到。",
        ]
        assert len(tts_trace_contexts) == 2
        assert all(item.trace_id.startswith("trace_") for item in tts_trace_contexts)
        assert all(item.turn_id.startswith("turn_") for item in tts_trace_contexts)
        assert all(item.task_id.startswith("task_") for item in tts_trace_contexts)
    finally:
        runtime.shutdown()


def test_agent_mode_executes_clear_workspace_operation(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        agent=AgentSection(mode="agent", workspace_root=workspace, permission_mode="accept_edits"),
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
            },
        },
        chat_reply="好，我去把这份计划写好，你等我一下。",
        result_reply="写好啦，文件就在下面。",
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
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

    runtime._agent_runtime.run = run_agent  # type: ignore[method-assign]

    try:
        runtime.submit_user_text("/write notes/plan.txt hello agent")
        assert runtime.wait_for_agent_tasks(timeout=2)

        assert target.read_text(encoding="utf-8") == "hello agent"
        assert replies[0] == "好，我去把这份计划写好，你等我一下。"
        assert replies[-1].startswith("写好啦，文件就在下面。")
        assert "lumina-folder://open?path=" in replies[-1]
        assert str(target) in replies[-1]
        assert assessments[-1]["intent"] == "agent_request"
        assert assessments[-1]["response_style"] == "practical"
    finally:
        runtime.shutdown()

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
        agent=AgentSection(mode="agent", workspace_root=workspace, permission_mode="accept_edits"),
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
            },
        },
        chat_reply="我去试一下，不过这个路径可能需要调整。",
        result_reply="这次没写进去，目标跑到授权工作区外面了。换到工作区里我再帮你处理。",
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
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

    runtime._agent_runtime.run = reject_agent  # type: ignore[method-assign]

    try:
        runtime.submit_user_text("/write ../outside.txt no")
        assert runtime.wait_for_agent_tasks(timeout=2)

        assert not outside.exists()
        assert len(replies) == 2
        assert replies[-1].startswith("这次没写进去")
        assert "授权工作区" in replies[-1]
        assert "escapes agent workspace" not in replies[-1]
    finally:
        runtime.shutdown()

def test_agent_mode_keeps_plain_chat_out_of_execution_cli(tmp_path: Path) -> None:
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
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    try:
        runtime.submit_user_text("解释一下这个项目的定位")

        assert replies == ["这个项目想做的，是一个能长期陪着你的伙伴，而不只是工具。"]
        assert context_pack_events[-1]["phase"] == "conversation_turn"
        assert context_pack_events[-1]["intent"] == "chat"
        assert context_pack_events[-1]["section_present"]["companion_state"] is True
        assert agent_decisions[-1]["source"] == "conversation_turn"
        assert agent_decisions[-1]["mode"] == "conversation"
        assert agent_decisions[-1]["action_count"] == 0
        assert EventType.AGENT_TASK_STARTED not in seen
        assert providers.llm.decision_packs[-1].relationship_context == ""
        assert "长期伙伴" in providers.llm.decision_packs[-1].companion_state
        assert providers.llm.chat_packs == []
    finally:
        runtime.shutdown()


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
            },
        },
        chat_reply="我们先聊聊你想要的效果，不会动本地文件。",
    )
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

    try:
        runtime.submit_user_text("帮我创建一个文件")

        assert replies == ["我们先聊聊你想要的效果，不会动本地文件。"]
        assert providers.llm.decision_packs == []
        assert [pack.request_purpose for pack in providers.llm.chat_packs] == [
            "conversation_turn",
        ]
        assert decisions == []
    finally:
        runtime.shutdown()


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
            "clarification_need": "需要知道要整理的文件夹。",
            "task": None,
        },
        chat_reply="你想让我整理哪一个文件夹？告诉我位置，我就接着做。",
    )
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
    runtime._agent_runtime.run = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("CLI should not run"))  # type: ignore[method-assign]

    try:
        runtime.submit_user_text("帮我整理一下")

        assert replies == ["你想让我整理哪一个文件夹？告诉我位置，我就接着做。"]
        assert len(providers.llm.decision_packs) == 1
    finally:
        runtime.shutdown()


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
        memory=MemoryService(
            store=MarkdownMemoryStore(config.memory.path),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    try:
        runtime.submit_user_text("你记得什么？")

        assert replies == ["我现在没有能确认的更早记录。"]
        assert len(providers.llm.decision_packs) == 1
        assert providers.llm.chat_packs == []
    finally:
        runtime.shutdown()

def test_agent_mode_routes_natural_tasks_to_execution_cli_without_chat_planning(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        agent=AgentSection(mode="agent", workspace_root=workspace),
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
            },
        }
    )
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

    requests = []

    def run_agent(request, *, execution_token):
        del execution_token
        requests.append(request)
        return AgentTaskResult(
            goal=request.goal,
            results=[ActionResult(tool="claude_code", ok=True, output="done")],
        )

    runtime._agent_runtime.run = run_agent  # type: ignore[method-assign]

    try:
        runtime.submit_user_text("帮我整理工作区里的项目")
        assert runtime.wait_for_agent_tasks(timeout=2)

        assert decisions[-1]["source"] == "conversation_turn"
        assert decisions[-1]["mode"] == "task"
        assert decisions[-1]["goal"] == "整理工作区项目"
        assert decisions[-1]["action_count"] == 1
        assert requests[-1].task_brief["relevant_context"] == [
            {"source": "current_message", "content": "整理工作区里的项目"}
        ]
    finally:
        runtime.shutdown()


def test_background_agent_task_allows_status_chat_and_queues_follow_up(tmp_path: Path) -> None:
    import re

    import pytest

    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="agent", workspace_root=workspace),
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
            if "长期记忆整理器" in pack.system_prompt:
                return '{"operations":[]}'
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
        memory=MemoryService(
            store=MarkdownMemoryStore(config.memory.path),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=providers,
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

    runtime._agent_runtime.run = run_agent  # type: ignore[method-assign]
    try:
        started_at = time.monotonic()
        runtime.submit_user_text("开始一个长任务")
        assert time.monotonic() - started_at < 1
        assert first_started.wait(timeout=2)
        assert runtime.turn_active() is False
        execution_runtime = runtime._agent_runtime
        runtime.apply_config_patch({"agent": {"mode": "chat"}}, persist=False)
        assert runtime.config.agent.mode == "chat"
        assert runtime._agent_runtime is execution_runtime
        decisions_before_companion_chat = len(provider.decision_packs)
        runtime.submit_user_text("陪我聊两句")
        assert replies[-1]["content"] == "任务还在后台跑着，我们可以接着聊。"
        assert len(provider.decision_packs) == decisions_before_companion_chat
        assert [pack.request_purpose for pack in provider.chat_packs] == [
            "conversation_turn",
        ]
        assert "running" in provider.chat_packs[-1].companion_state
        runtime.apply_config_patch({"agent": {"mode": "agent"}}, persist=False)
        assert runtime._agent_runtime is execution_runtime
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
        assert len([item for item in replies if item["message_phase"] == "task_result"]) == 2
    finally:
        release_first.set()
        runtime.shutdown()


def test_task_control_can_cancel_active_background_task(tmp_path: Path) -> None:
    import re

    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="agent", workspace_root=tmp_path / "workspace"),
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
            if "长期记忆整理器" in pack.system_prompt:
                return '{"operations":[]}'
            assert pack.request_purpose == "conversation_turn"
            if pack.user_message == "开始":
                return role_envelope_for(
                    pack,
                    "我先开始处理。",
                    route="task",
                    dialogue_act="task_ack",
                    task={"goal": "可取消任务", "instructions": "等待取消。"},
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
        memory=MemoryService(
            store=MarkdownMemoryStore(config.memory.path),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=providers,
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

    runtime._agent_runtime.run = run_agent  # type: ignore[method-assign]
    runtime._agent_runtime.cancel = lambda: (cancelled.set() or True)  # type: ignore[method-assign]
    try:
        runtime.submit_user_text("开始")
        assert running.wait(timeout=2)
        runtime.submit_user_text("先停一下")
        assert runtime.wait_for_agent_tasks(timeout=5)
        assert replies[-1]["content"] == "好，我正在把它停下来。"
        assert "cancelled" in states
        assert [item["message_phase"] for item in replies] == ["task_ack", "final"]
    finally:
        cancelled.set()
        runtime.shutdown()


def test_task_control_can_answer_pending_cli_permission(tmp_path: Path) -> None:
    import re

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

    class PermissionProvider:
        provider_id = "permission_control_test"
        context_window_tokens = 16_384
        max_output_tokens = 2_048

        def start(self) -> None: pass
        def stop(self) -> None: pass

        def generate_reply(self, context, pack) -> str:
            del context
            if "长期记忆整理器" in pack.system_prompt:
                return '{"operations":[]}'
            if pack.request_purpose == "runtime_event_turn":
                return role_envelope_for(pack, "授权后的操作完成了。", affect="happy")
            assert pack.request_purpose == "conversation_turn"
            if pack.user_message == "执行需要授权的任务":
                return role_envelope_for(
                    pack,
                    "我先开始，遇到需要你确认的地方会告诉你。",
                    route="task",
                    dialogue_act="task_ack",
                    task={"goal": "授权任务", "instructions": "等待用户授权后完成。"},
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
        memory=MemoryService(
            store=MarkdownMemoryStore(config.memory.path),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=providers,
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

    runtime._agent_runtime.run = run_agent  # type: ignore[method-assign]
    runtime._agent_runtime.answer_permission = answer_permission  # type: ignore[method-assign]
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
        runtime.shutdown()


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
        cli_id="lumina_agent",
        auth_mode="api",
        workspace_root=workspace,
    )

    assert runtime.config.agent.mode == "agent"
    assert runtime.config.agent.cli_id == "lumina_agent"
    assert runtime.config.agent.workspace_root == workspace
    assert runtime._agent_runtime.available_tools() == ["lumina_agent"]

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

    assert runtime._agent_runtime.available_tools() == ["lumina_agent"]

    assert runtime.config.agent.permission_mode == "plan"

def test_new_memory_service_starts_without_agent_generated_items(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    assert memory.list_memory_items() == []
