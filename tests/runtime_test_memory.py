from __future__ import annotations

from datetime import datetime, timezone

from tests.runtime_test_support import *  # noqa: F403


def test_memory_item_content_preserves_markdown_headings_and_supports_cjk_search(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    content = "版本计划\n\n## 下一阶段\n\n完成中文检索和原子记忆存储。"

    memory.create_memory_item(category="episode", content=content, source="test")
    pack = memory.build_memory_context_pack("版本计划")

    assert content in pack.episodes
    assert "## 下一阶段" in pack.episodes


def test_memory_context_pack_enforces_section_budgets(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    memory.create_memory_item(category="relationship", content="关系" * 3_000, source="test")
    for index in range(3):
        memory.create_memory_item(
            category="episode",
            content=f"预算测试 {index} " + "内容" * 3_000,
            source="test",
        )

    pack = memory.build_memory_context_pack("预算测试")

    assert len(pack.relationship) <= 4_000
    assert len(pack.episodes) <= 6_000
    assert len(pack.recent_episodes) <= 4_000
    assert "上下文已按预算截断" in pack.relationship


def test_assessment_relationship_contract_keeps_direct_progress_warm() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    assessment = assess_companion_turn(
        "我现在很焦虑，别安慰我，直接告诉我下一步怎么做。",
        agent_enabled=False,
        relationship_context="关系定位：用户希望夜希像长期伙伴，Lumina Lite 的目标是有记忆、有温度的 AI 虚拟伴侣。",
        preferences_context="用户偏好：默认用中文直接说重点。",
    )
    prompt_section = assessment.to_prompt_section()

    assert assessment.intimacy == "needs_space"
    assert assessment.relationship_role == "long_term_companion"
    assert assessment.response_strategy is not None
    assert "优先给结论和下一步" in assessment.response_strategy.depth
    assert "不要编造未记录事实" in assessment.response_strategy.avoid
    assert "尊重用户想直接推进" in prompt_section
    assert "优先给结论和下一步" in prompt_section
    assert "陪伴式共同行动" in prompt_section
    assert "可以少安慰，但不要变冷" in prompt_section
    assert "只引用已记录记忆，不补造背景" in prompt_section


def test_assessment_derives_relationship_state_from_memory_context() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    assessment = assess_companion_turn(
        "下一步怎么做？",
        agent_enabled=False,
        relationship_context="关系定位：用户希望夜希像长期伙伴，Lumina Lite 的目标是有记忆、有温度的 AI 虚拟伴侣。",
        preferences_context="用户偏好：默认用中文直接说重点。",
        instructions_context="长期互动指令：重要任务先解释边界。",
    )
    prompt_section = assessment.to_prompt_section()

    assert assessment.intent == "planning"
    assert assessment.relationship_role == "long_term_companion"
    assert assessment.relationship_stage == "established"
    assert "有记忆、有温度的 AI 虚拟伴侣" in assessment.relationship_focus
    assert "默认中文、直接说重点" in assessment.relationship_contract
    assert "重要任务先解释边界" in assessment.relationship_contract
    assert "功能服务于长期陪伴" in assessment.relationship_contract
    assert "不要编造未记录事实" in assessment.relationship_contract
    assert "- 关系角色: long_term_companion" in prompt_section
    assert "- 相处契约:" in prompt_section


def test_assessment_turns_interaction_feedback_memory_into_contract() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    assessment = assess_companion_turn(
        "下一步具体怎么做？",
        agent_enabled=False,
        relationship_context=("相处反馈：你刚才太像工单了\n相处反馈：没有接住我的状态\n相处反馈：有点冷"),
    )
    prompt_section = assessment.to_prompt_section()

    assert assessment.relationship_role == "companion"
    assert assessment.relationship_stage == "established"
    assert "避免工单口吻，先确认用户状态再推进" in assessment.relationship_contract
    assert "先接住用户状态，再给建议或步骤" in assessment.relationship_contract
    assert "语气保持温和，不要显得冷" in assessment.relationship_contract
    assert "先确认用户状态，再把任务拆成共同推进的下一步" in prompt_section
    assert "先回应用户状态，不要直接跳到方案" in prompt_section
    assert "保持温和，不要显得冷" in prompt_section


def test_assessment_marks_new_session_resume_without_claiming_presence() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    assessment = assess_companion_turn(
        "我们现在做到哪了？",
        agent_enabled=False,
        episodes_context="共同任务摘要:\n- 完成了什么: 整理项目状态\n- 下一步: 继续修正记忆体验。",
        session_context="new_session_recent_memory",
    )
    prompt_section = assessment.to_prompt_section()

    assert assessment.session_context == "new_session_recent_memory"
    assert "- 会话接续: new_session_recent_memory" in prompt_section
    assert "这是本次启动后的首轮接续" in prompt_section
    assert "不要说自己一直在场" in prompt_section


def test_runtime_injects_relationship_state_from_markdown_memory(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    assessments: list[dict[str, str]] = []
    finished_payloads: list[dict[str, object]] = []
    events.subscribe(
        lambda event: assessments.append(event.payload) if event.type is EventType.COMPANION_TURN_ASSESSED else None
    )
    events.subscribe(
        lambda event: finished_payloads.append(event.payload) if event.type is EventType.ASSISTANT_MESSAGE_FINISHED else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    memory.create_memory_item(
        category="relationship",
        content="关系定位：用户希望夜希像长期伙伴，Lumina Lite 的目标是有记忆、有温度的 AI 虚拟伴侣。",
    )
    memory.create_memory_item(category="preference", content="用户偏好：默认用中文直接说重点。")
    memory.create_memory_item(category="instruction", content="长期互动指令：重要任务先解释边界。")
    providers = ProviderRegistry(config)
    providers.llm = CompanionStateCaptureLLMProvider()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("下一步具体怎么做？")

    assert assessments[-1]["relationship_role"] == "long_term_companion"
    assert assessments[-1]["relationship_stage"] == "established"
    assert "有记忆、有温度的 AI 虚拟伴侣" in assessments[-1]["relationship_focus"]
    assert "默认中文、直接说重点" in assessments[-1]["relationship_contract"]
    assert "重要任务先解释边界" in assessments[-1]["relationship_contract"]
    assert providers.llm.last_companion_state is not None
    assert providers.llm.last_relationship_context is not None
    assert "关系角色：长期伙伴" in providers.llm.last_relationship_context
    assert "关系细节:" in providers.llm.last_relationship_context
    assert "- 关系角色: long_term_companion" in providers.llm.last_companion_state
    assert "- 关系重点:" in providers.llm.last_companion_state
    assert "- 相处契约:" in providers.llm.last_companion_state
    assert "功能服务于长期陪伴，不把用户当成工单" in providers.llm.last_companion_state
    assert finished_payloads[-1]["assessment"] == assessments[-1]
    assert finished_payloads[-1]["relationship_state"] == {
        "role": "long_term_companion",
        "stage": "established",
        "focus": assessments[-1]["relationship_focus"],
        "contract": assessments[-1]["relationship_contract"],
    }


def test_runtime_captures_companion_memory_after_completed_turn(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    captured_memory: list[dict[str, object]] = []
    finished_payloads: list[dict[str, object]] = []
    events.subscribe(
        lambda event: captured_memory.append(event.payload) if event.type is EventType.COMPANION_MEMORY_CAPTURED else None
    )
    events.subscribe(
        lambda event: finished_payloads.append(event.payload) if event.type is EventType.ASSISTANT_MESSAGE_FINISHED else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = CompanionStateCaptureLLMProvider()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text(
        "我们这个项目追求有记忆、有温度的 AI 虚拟伴侣，我希望你以后像长期伙伴，默认用中文直接说重点。"
    )

    pack = memory.build_memory_context_pack("长期伙伴")
    assert captured_memory
    assert "我们这个项目追求" not in pack.profile
    assert "我们这个项目追求" in pack.relationship
    assert "长期伙伴" in pack.relationship
    assert "用中文直接说重点" in pack.preferences
    assert pack.instructions == ""
    stored_items = memory.list_memory_items()
    assert all(item["source"].startswith("turn_") for item in stored_items)
    assert all(item["source"] != "companion_turn" for item in stored_items)
    assert finished_payloads[-1]["content"] == "我在。"
    assert finished_payloads[-1]["text"] == "我在。"
    assert finished_payloads[-1]["emotion"] == "calm"
    assert finished_payloads[-1]["avatar_motion"] == "idle"
    assert finished_payloads[-1]["tts_style"] == "natural"
    assert finished_payloads[-1]["task_state"] == "chat_completed"
    assert len(finished_payloads[-1]["memory_updates"]) == 3
    assert str(captured_memory[-1]["source"]).startswith("turn_")
    assert captured_memory[-1]["memory_ids"] == finished_payloads[-1]["memory_updates"]
    assert captured_memory[-1]["categories"] == ["relationship", "relationship", "preference"]
    assert finished_payloads[-1]["memory_update_categories"] == [
        "relationship",
        "relationship",
        "preference",
    ]
    assert finished_payloads[-1]["memory_update_details"] == captured_memory[-1]["memory_updates"]
    detail_contents = [
        str(item.get("content") or "")
        for item in finished_payloads[-1]["memory_update_details"]
        if isinstance(item, dict)
    ]
    assert any("我们这个项目追求" in content for content in detail_contents)
    assert any("长期伙伴" in content for content in detail_contents)
    assert any("用中文直接说重点" in content for content in detail_contents)


def test_runtime_uses_recent_user_state_memory_on_later_echo_turn(tmp_path: Path) -> None:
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
    finished_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            finished_payloads.append(event.payload)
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

    runtime.submit_user_text("我最近总是焦虑，做项目时压力很大。")
    runtime.submit_user_text("下一步具体怎么做？")

    assert "我最近总是焦虑" in assessments[-1]["recent_user_state"]
    assert finished_payloads[-1]["tts_style"] == "soft"
    assert "我记得你最近的状态：我最近总是焦虑" in replies[-1]
    assert "我记得最近的重要进展：用户状态：我最近总是焦虑" in replies[-1]


def test_runtime_echo_uses_recent_episodes_on_later_turn_without_query_match(tmp_path: Path) -> None:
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
    resume_hints: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            replies.append(str(event.payload.get("content") or ""))
        if event.type is EventType.COMPANION_TURN_ASSESSED:
            assessments.append(event.payload)
        if event.type is EventType.SESSION_RESUME_HINT_BUILT:
            resume_hints.append(event.payload)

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
    memory.record_task_result(
        goal="整理项目状态",
        result="Task memory summary:\n- Goal: 整理项目状态\n- Status: ok",
    )

    runtime.submit_user_text("我们现在做到哪了？")

    assert assessments[-1]["session_context"] == "new_session_recent_memory"
    assert resume_hints[-1]["source"] == "recent_episodes"
    assert resume_hints[-1]["session_context"] == "new_session_recent_memory"
    assert "整理项目状态" in str(resume_hints[-1]["hint"])
    assert "mem_" not in str(resume_hints[-1]["hint"])
    assert "source:" not in str(resume_hints[-1]["hint"])
    assert "我会把最近记录当作接续线索，但不会假装一直在场。" in replies[-1]
    assert "我记得最近的重要进展：" in replies[-1]
    assert "整理项目状态" in replies[-1]
    assert "Task memory summary" in replies[-1]

    runtime.submit_user_text("那下一步呢？")

    assert assessments[-1]["session_context"] == ""
    assert len(resume_hints) == 1


def test_runtime_memory_snapshot_exposes_structured_sections(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=EventBus(),
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(EventBus()),
    )

    runtime.create_memory_item(category="relationship", content="用户希望夜希像长期伙伴。")
    runtime.create_memory_item(category="preference", content="用户偏好中文和直接回答。")
    memory.record_task_result(
        goal="整理项目状态",
        result=_summarize_task_result(
            AgentTaskResult(
                goal="整理项目状态",
                results=[ActionResult(tool="read_text", ok=True, output="Status: ok")],
            )
        ),
    )

    snapshot = runtime.memory_snapshot()

    assert "长期伙伴" in snapshot["relationship"]
    assert "长期伙伴" in snapshot["relationship_summary"]
    assert "关系事实:" in snapshot["relationship_summary"] or "相处约定:" in snapshot["relationship_summary"]
    assert "关系角色：长期伙伴" in snapshot["relationship_card"]
    assert "关系阶段：已建立" in snapshot["relationship_card"]
    assert "共同重点：" in snapshot["relationship_card"]
    assert "相处约定：" in snapshot["relationship_card"]
    assert "整理项目状态" in snapshot["session_resume_hint"]
    assert "mem_" not in snapshot["session_resume_hint"]
    assert "中文和直接回答" in snapshot["preferences"]
    assert "长期伙伴" in snapshot["context"]
    assert "中文和直接回答" in snapshot["context"]
    assert snapshot["profile"] == ""


def test_memory_dialog_hides_markdown_metadata_in_readable_sections() -> None:
    from lumina_lite.desktop.widgets.memory_dialog import _readable_memory_text

    raw = """
## 2026-07-08 12:00 | relationship | confidence: 0.82

- id: mem_20260708_120000_000001
- source: turn_20260708_120000_000001
- status: active

关系定位：最终目标应该是构建一个有记忆、有温度的 AI 虚拟伴侣
"""

    readable = _readable_memory_text(raw)

    assert readable == "关系定位：最终目标应该是构建一个有记忆、有温度的 AI 虚拟伴侣"
    assert "mem_" not in readable
    assert "source:" not in readable
    assert "confidence:" not in readable


def test_memory_dialog_formats_relationship_summary_separately() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.widgets.memory_dialog import _format_memory_snapshot

    snapshot = {
        "context": "",
        "profile": "",
        "relationship_card": "关系角色：长期伙伴\n关系阶段：已建立\n共同重点：把 Lumina Lite 建成有记忆、有温度的 AI 虚拟伴侣。",
        "relationship_summary": "共同目标:\n- 把 Lumina Lite 建成有记忆、有温度的 AI 虚拟伴侣。",
        "relationship": """
## 2026-07-08 12:00 | relationship | confidence: 0.82

- id: mem_20260708_120000_000001
- source: turn_20260708_120000_000001
- status: active

共同目标：把 Lumina Lite 建成有记忆、有温度的 AI 虚拟伴侣。
""",
        "preferences": "",
        "instructions": "",
        "recent_episodes": "",
        "episodes": "",
    }

    formatted = _format_memory_snapshot(snapshot, translator("zh-CN").t)

    assert "## 关系状态摘要" in formatted
    assert "## 关系状态卡片" in formatted
    assert "关系角色：长期伙伴" in formatted
    assert "共同目标:" in formatted
    assert "## 关系状态" in formatted
    assert "共同目标：把 Lumina Lite 建成有记忆、有温度的 AI 虚拟伴侣。" in formatted
    assert "mem_" not in formatted
    assert "source:" not in formatted
    assert "confidence:" not in formatted


def test_memory_dialog_labels_pending_items_with_confirmation_index() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.widgets.memory_dialog import _format_memory_item_label

    tr = translator("zh-CN").t

    first = _format_memory_item_label(
        {
            "category": "relationship",
            "status": "pending",
            "content": "共同目标：第一条待确认。",
        },
        pending_index=1,
        tr=tr,
    )
    second = _format_memory_item_label(
        {
            "category": "relationship",
            "status": "pending",
            "content": "共同目标：第二条待确认。",
        },
        pending_index=2,
        tr=tr,
    )
    active = _format_memory_item_label(
        {
            "category": "relationship",
            "status": "active",
            "content": "关系定位：已确认。",
        },
        tr=tr,
    )

    assert first == "relationship · 待确认 1 | 共同目标：第一条待确认。"
    assert second == "relationship · 待确认 2 | 共同目标：第二条待确认。"
    archived = _format_memory_item_label(
        {
            "category": "relationship",
            "status": "archived",
            "content": "关系定位：已停用。",
        },
        tr=tr,
    )

    assert active == "relationship · 已启用 | 关系定位：已确认。"
    assert archived == "relationship · 已停用 | 关系定位：已停用。"


def test_memory_dialog_shows_pending_relationship_explanation_in_detail() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.widgets.memory_dialog import _format_memory_item_detail

    detail = _format_memory_item_detail(
        {
            "id": "mem_1",
            "category": "relationship",
            "status": "pending",
            "source": "turn_change",
            "explanation": "这看起来会调整已有关系记忆；确认后才进入上下文，不确认就不会影响后续回应。",
            "current_relationship": "关系定位：当前方向是长期伙伴。",
            "pending_relationship": "关系定位：新的方向是有记忆、有温度的 AI 虚拟伴侣。",
            "related_active": "当前已启用关系：关系定位：当前方向是长期伙伴。",
            "content": "关系定位：新的方向是有记忆、有温度的 AI 虚拟伴侣。",
        },
        translator("zh-CN").t,
    )

    assert "为什么需要确认" in detail
    assert "这看起来会调整已有关系记忆" in detail
    assert "关系候选对比" in detail
    assert "当前已启用" in detail
    assert "待确认候选" in detail
    assert "相关已启用记忆" in detail
    assert "当前方向是长期伙伴" in detail
    assert "新的方向是有记忆、有温度" in detail


def test_memory_dialog_formats_recent_episodes_as_separate_snapshot_section() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.widgets.memory_dialog import _format_memory_snapshot

    snapshot = {
        "profile": "",
        "relationship": "",
        "preferences": "",
        "instructions": "",
        "session_resume_hint": "整理项目状态；下一步：继续推进。",
        "recent_episodes": """
## 2026-07-08 12:00 | task | confidence: 1.00

- id: mem_20260708_120000_000001
- source: agent_task
- status: active
- episode_type: task_result

Task memory summary:
- Goal: 整理项目状态
- Status: ok
""",
        "episodes": "",
        "context": "",
    }

    formatted = _format_memory_snapshot(snapshot, translator("zh-CN").t)

    assert "## 最近重要事件" in formatted
    assert "## 本次接续线索" in formatted
    assert "整理项目状态；下一步：继续推进。" in formatted
    assert "Task memory summary:" in formatted
    assert "整理项目状态" in formatted
    assert "mem_20260708" not in formatted
    assert "source:" not in formatted
    assert "episode_type:" not in formatted
    assert "confidence:" not in formatted


def test_memory_dialog_formats_selected_memory_item_details() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.widgets.memory_dialog import _format_memory_item_detail

    detail = _format_memory_item_detail(
        {
            "id": "mem_20260708_120000_000001",
            "category": "relationship",
            "status": "active",
            "source": "turn_20260708_120000_000001",
            "episode_type": "common_experience",
            "content": "关系定位：用户希望夜希像长期伙伴。\n第二行也应保留。",
        },
        translator("zh-CN").t,
    )

    assert "记忆 ID：mem_20260708_120000_000001" in detail
    assert "类型：relationship" in detail
    assert "状态：active" in detail
    assert "来源：turn_20260708_120000_000001" in detail
    assert "事件类型：共同经历" in detail
    assert "内容：" in detail
    assert "第二行也应保留。" in detail


def test_memory_dialog_filters_memory_items_by_category() -> None:
    from lumina_lite.desktop.widgets.memory_dialog import _filter_memory_items

    items = [
        {"id": "mem_1", "category": "relationship", "status": "active"},
        {"id": "mem_2", "category": "preference", "status": "pending"},
        {"id": "mem_3", "category": "relationship", "status": "archived"},
        {"id": "mem_4", "category": "task", "status": "active"},
    ]

    assert _filter_memory_items(items, category="") == items
    assert [item["id"] for item in _filter_memory_items(items, category="relationship")] == ["mem_1", "mem_3"]
    assert [item["id"] for item in _filter_memory_items(items, category="task")] == ["mem_4"]
    assert _filter_memory_items(items, category="episode") == []


def test_memory_items_can_include_archived_when_explicitly_requested(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    memory_id = memory.create_memory_item(
        category="relationship",
        content="关系定位：这条已经停用。",
        source="test",
    )
    assert memory.archive_memory_item(memory_id) is True

    assert memory.list_memory_items() == []
    assert memory.list_memory_items(include_pending=True) == []

    archived_items = memory.list_memory_items(include_archived=True)

    assert len(archived_items) == 1
    assert archived_items[0]["id"] == memory_id
    assert archived_items[0]["status"] == "archived"
    assert archived_items[0]["source"] == "test"


def test_control_window_summarizes_captured_memory_status() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import memory_capture_status_text

    text = memory_capture_status_text(
        {
            "categories": ["relationship", "relationship", "preference"],
            "memory_ids": ["mem_1", "mem_2", "mem_3"],
        },
        translator("zh-CN"),
    )

    assert text == "已记住：关系、偏好"

    pending_text = memory_capture_status_text(
        {
            "categories": ["relationship"],
            "memory_ids": ["mem_1"],
            "memory_updates": [
                {
                    "memory_id": "mem_1",
                    "category": "relationship",
                    "status": "pending",
                }
            ],
        },
        translator("zh-CN"),
    )

    assert pending_text == "待确认记忆：关系"


def test_control_window_summarizes_memory_update_and_archive_status() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import memory_item_status_text

    tr = translator("zh-CN")

    updated = memory_item_status_text(
        {"memory_id": "mem_20260708_120000_abcdef12"},
        tr,
        "updated",
    )
    archived = memory_item_status_text(
        {"memory_id": "mem_20260708_120000_abcdef12"},
        tr,
        "archived",
    )
    pending = memory_item_status_text(
        {"memory_id": "mem_20260708_120000_abcdef12"},
        tr,
        "pending",
    )
    confirmed = memory_item_status_text(
        {"memory_id": "mem_20260708_120000_abcdef12"},
        tr,
        "confirmed",
    )

    assert updated == "已修正记忆：abcdef12"
    assert archived == "已停用记忆：abcdef12"
    assert pending == "待确认记忆：abcdef12"
    assert confirmed == "已确认记忆：abcdef12"


def test_control_window_formats_all_context_pack_phases_in_turn_state_history() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import turn_state_history_detail_text

    tr = translator("zh-CN")
    history = [
        {
            "user_message": "帮我在工作区里新建计划文件。",
            "assessment": {"intent": "agent_request", "response_strategy": {"priority": "authorized_task"}},
            "context_packs": [
                {
                    "phase": "chat",
                    "intent": "agent_request",
                    "emotion": "focused",
                    "user_message_chars": 15,
                    "section_lengths": {"relationship_context": 42},
                    "section_present": {"relationship_context": True},
                    "previews": {"relationship_context": "关系角色：长期伙伴"},
                },
                {
                    "phase": "agent_planner",
                    "intent": "agent_request",
                    "emotion": "focused",
                    "user_message_chars": 15,
                    "section_lengths": {"capability_boundary": 56},
                    "section_present": {"capability_boundary": True},
                    "previews": {"capability_boundary": "默认作为普通陪伴聊天回应"},
                },
            ],
            "agent_decisions": [
                {
                    "source": "agent_planner",
                    "mode": "agent",
                    "goal": "创建计划文件",
                    "action_count": 1,
                    "tools": ["write_text"],
                }
            ],
        }
    ]

    text = turn_state_history_detail_text(history, tr)

    assert "进入模型的上下文 1" in text
    assert "阶段: chat" in text
    assert "- relationship_context: 有, 42 字" in text
    assert "进入模型的上下文 2" in text
    assert "阶段: agent_planner" in text
    assert "- capability_boundary: 有, 56 字" in text
    assert "默认作为普通陪伴聊天回应" in text


def test_markdown_memory_item_and_index_are_rebuildable(tmp_path: Path) -> None:
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )

    memory_id = memory.create_memory_item(
        category="preference",
        content="用户希望默认使用中文。",
        source="test",
        confidence=0.9,
    )
    count = memory.rebuild_index()
    index_path = tmp_path / "memory" / "index" / "memory_index.json"

    assert memory_id.startswith("mem_")
    assert count == 1
    assert index_path.exists()
    assert f"items/preference/{memory_id}.md" in index_path.read_text(encoding="utf-8")
    item_path = tmp_path / "memory" / "items" / "preference" / f"{memory_id}.md"
    assert "用户希望默认使用中文。" in item_path.read_text(encoding="utf-8")


def test_markdown_memory_store_never_overwrites_same_timestamp_item(tmp_path: Path) -> None:
    store = MarkdownMemoryStore(tmp_path / "memory")
    store.ensure_initialized()
    created_at = datetime(2026, 7, 11, 1, 30, 0, 123456, tzinfo=timezone.utc)

    first_id = store.append_memory_item(
        category="preference",
        content="第一条并发记忆",
        source="test",
        created_at=created_at,
    )
    second_id = store.append_memory_item(
        category="preference",
        content="第二条并发记忆",
        source="test",
        created_at=created_at,
    )

    assert first_id != second_id
    items = {item["id"]: item["content"] for item in store.list_memory_items()}
    assert items[first_id] == "第一条并发记忆"
    assert items[second_id] == "第二条并发记忆"


def test_memory_context_and_lists_reuse_one_markdown_snapshot(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "memory"
    items_dir = root / "items"
    source_paths: list[Path] = []
    for index, category in enumerate(("profile", "relationship", "episode"), start=1):
        memory_id = f"mem_20260710_12000{index}_000000"
        path = items_dir / category / f"{memory_id}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        metadata = {
            "id": memory_id,
            "category": category,
            "status": "active",
            "source": "test",
            "confidence": 1.0,
            "episode_type": "common_experience" if category == "episode" else "",
            "created_at": f"2026-07-10T12:00:0{index}+00:00",
        }
        path.write_text(
            f"<!-- lumina-memory: {json.dumps(metadata, ensure_ascii=False, separators=(',', ':'))} -->\n\n"
            f"第 {index} 条 Markdown 记忆。\n",
            encoding="utf-8",
        )
        source_paths.append(path)

    store = MarkdownMemoryStore(root)
    read_paths: list[Path] = []
    original_read = store._read_memory_file

    def counted_read(path: Path):
        read_paths.append(path)
        return original_read(path)

    monkeypatch.setattr(store, "_read_memory_file", counted_read)
    memory = MemoryService(store=store, event_bus=EventBus(), recent_turn_limit=20)

    pack = memory.build_memory_context_pack("Markdown")
    items = memory.list_memory_items()

    assert "第 1 条 Markdown 记忆" in pack.profile
    assert "第 2 条 Markdown 记忆" in pack.relationship
    assert "第 3 条 Markdown 记忆" in pack.episodes
    assert len(items) == 3
    assert sorted(read_paths) == sorted(source_paths)


def test_fresh_memory_store_reads_current_persistent_index_without_reparsing_markdown(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "memory"
    first_memory = MemoryService(
        store=MarkdownMemoryStore(root),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    first_memory.create_memory_item(
        category="preference",
        content="用户偏好：默认使用中文。",
        source="test",
    )

    second_store = MarkdownMemoryStore(root)

    def unexpected_source_parse(path: Path):
        raise AssertionError(f"current index should satisfy the cold read: {path}")

    monkeypatch.setattr(second_store, "_read_memory_file", unexpected_source_parse)
    second_memory = MemoryService(store=second_store, event_bus=EventBus(), recent_turn_limit=20)

    pack = second_memory.build_memory_context_pack("中文")

    assert "默认使用中文" in pack.preferences


def test_external_markdown_edit_invalidates_snapshot_and_derived_index(tmp_path: Path) -> None:
    root = tmp_path / "memory"
    memory = MemoryService(
        store=MarkdownMemoryStore(root),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    memory_id = memory.create_memory_item(
        category="relationship",
        content="关系定位：旧的相处方向。",
        source="test",
    )
    assert "旧的相处方向" in memory.build_memory_context_pack("方向").relationship

    source_path = root / "items" / "relationship" / f"{memory_id}.md"
    source_text = source_path.read_text(encoding="utf-8")
    source_path.write_text(
        source_text.replace("关系定位：旧的相处方向。", "关系定位：新的长期伙伴相处方向。"),
        encoding="utf-8",
    )

    pack = memory.build_memory_context_pack("长期伙伴")
    indexed = json.loads((root / "index" / "memory_index.json").read_text(encoding="utf-8"))

    assert "新的长期伙伴相处方向" in pack.relationship
    assert "旧的相处方向" not in pack.relationship
    assert indexed["source"] == "markdown"
    assert indexed["items"][0]["content"] == "关系定位：新的长期伙伴相处方向。"


def test_memory_archive_removes_stable_item_from_context_without_deleting_source(tmp_path: Path) -> None:
    events = EventBus()
    archived_events: list[dict[str, object]] = []
    events.subscribe(
        lambda event: archived_events.append(event.payload) if event.type is EventType.MEMORY_ITEM_ARCHIVED else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )

    memory_id = memory.create_memory_item(
        category="relationship",
        content="关系定位：用户希望夜希像长期伙伴。",
        source="test",
        confidence=0.9,
    )

    assert "长期伙伴" in memory.build_memory_context_pack("长期伙伴").relationship
    assert memory.archive_memory_item(memory_id) is True

    pack = memory.build_memory_context_pack("长期伙伴")
    source_path = tmp_path / "memory" / "items" / "relationship" / f"{memory_id}.md"
    source_text = source_path.read_text(encoding="utf-8")

    assert pack.relationship == ""
    assert "长期伙伴" not in pack.full_text()
    assert f'"id":"{memory_id}"' in source_text
    assert '"status":"archived"' in source_text
    assert archived_events[-1]["memory_id"] == memory_id


def test_memory_item_list_exposes_active_items_for_correction(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    relationship_id = memory.create_memory_item(
        category="relationship",
        content="关系定位：用户希望夜希像长期伙伴。",
        source="test",
    )
    preference_id = memory.create_memory_item(
        category="preference",
        content="用户偏好：默认用中文。",
        source="test",
    )

    items = memory.list_memory_items()

    assert [item["id"] for item in items] == [relationship_id, preference_id]
    assert items[0]["category"] == "relationship"
    assert items[0]["status"] == "active"
    assert "长期伙伴" in items[0]["content"]

    assert memory.archive_memory_item(relationship_id) is True

    remaining = memory.list_memory_items()
    assert [item["id"] for item in remaining] == [preference_id]


def test_memory_update_replaces_item_content_without_losing_metadata(tmp_path: Path) -> None:
    events = EventBus()
    updated_events: list[dict[str, object]] = []
    events.subscribe(
        lambda event: updated_events.append(event.payload) if event.type is EventType.MEMORY_ITEM_UPDATED else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    memory_id = memory.create_memory_item(
        category="relationship",
        content="关系定位：旧方向是通用 Agent。",
        source="test_source",
    )

    assert memory.update_memory_item_content(memory_id, "关系定位：新方向是有记忆、有温度的虚拟伴侣。") is True

    pack = memory.build_memory_context_pack("虚拟伴侣")
    source_path = tmp_path / "memory" / "items" / "relationship" / f"{memory_id}.md"
    source_text = source_path.read_text(encoding="utf-8")
    items = memory.list_memory_items()

    assert "新方向" in pack.relationship
    assert "旧方向" not in pack.relationship
    assert f'"id":"{memory_id}"' in source_text
    assert '"source":"test_source"' in source_text
    assert '"status":"active"' in source_text
    assert items[0]["content"] == "关系定位：新方向是有记忆、有温度的虚拟伴侣。"
    assert updated_events[-1]["memory_id"] == memory_id


def test_markdown_memory_store_updates_exact_memory_id_only(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    first_id = memory.create_memory_item(category="profile", content="第一条记忆。", source="test")
    second_id = memory.create_memory_item(category="profile", content="第十条记忆。", source="test")

    assert memory.archive_memory_item(first_id) is True
    assert memory.update_memory_item_content(first_id, "第一条记忆已修正。") is True

    items = {item["id"]: item for item in memory.list_memory_items(include_archived=True)}

    assert items[first_id]["status"] == "archived"
    assert items[first_id]["content"] == "第一条记忆已修正。"
    assert items[second_id]["status"] == "active"
    assert items[second_id]["content"] == "第十条记忆。"


def test_companion_memory_correction_archives_old_item_and_records_replacement(tmp_path: Path) -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    events = EventBus()
    archived_events: list[dict[str, object]] = []
    captured_events: list[dict[str, object]] = []
    events.subscribe(
        lambda event: archived_events.append(event.payload) if event.type is EventType.MEMORY_ITEM_ARCHIVED else None
    )
    events.subscribe(
        lambda event: captured_events.append(event.payload) if event.type is EventType.COMPANION_MEMORY_CAPTURED else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    old_id = memory.create_memory_item(
        category="relationship",
        content="关系定位：Lumina Lite 的方向是通用 Agent。",
        source="manual",
    )
    user_message = "纠正一下，不是通用 Agent，是有记忆、有温度的虚拟伴侣。"
    assessment = assess_companion_turn(user_message, agent_enabled=False)

    captures = memory.capture_companion_turn_memory(
        user_message=user_message,
        assistant_message="我会按新的方向记。",
        assessment=assessment,
        source="turn_correction",
    )
    pack = memory.build_memory_context_pack("虚拟伴侣")
    active_items = memory.list_memory_items()
    relationship_source = (tmp_path / "memory" / "items" / "relationship" / f"{old_id}.md").read_text(encoding="utf-8")

    assert archived_events[-1]["memory_id"] == old_id
    assert captures[0].category == "relationship"
    assert captures[0].source == "turn_correction"
    assert "有记忆、有温度的虚拟伴侣" in captures[0].content
    assert active_items == [
        {
            "id": captures[0].memory_id,
            "category": "relationship",
            "status": "active",
            "source": "turn_correction",
            "content": "关系定位：Lumina Lite 的方向是有记忆、有温度的虚拟伴侣。",
        }
    ]
    assert "通用 Agent" not in pack.relationship
    assert "有记忆、有温度的虚拟伴侣" in pack.relationship
    assert f'"id":"{old_id}"' in relationship_source
    assert '"status":"archived"' in relationship_source
    assert captured_events[-1]["memory_ids"] == [captures[0].memory_id]


def test_relationship_change_memory_is_pending_until_confirmed(tmp_path: Path) -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    events = EventBus()
    pending_events: list[dict[str, object]] = []
    confirmed_events: list[dict[str, object]] = []
    events.subscribe(
        lambda event: pending_events.append(event.payload) if event.type is EventType.MEMORY_ITEM_PENDING else None
    )
    events.subscribe(
        lambda event: confirmed_events.append(event.payload) if event.type is EventType.MEMORY_ITEM_CONFIRMED else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    memory.create_memory_item(
        category="relationship",
        content="关系定位：当前方向是长期伙伴。",
        source="manual",
    )
    user_message = "我们这个项目新的方向改成有记忆、有温度的 AI 虚拟伴侣。"
    assessment = assess_companion_turn(user_message, agent_enabled=False)

    captures = memory.capture_companion_turn_memory(
        user_message=user_message,
        assistant_message="我先把这个作为待确认的关系变化记下。",
        assessment=assessment,
        source="turn_change",
    )
    duplicate_captures = memory.capture_companion_turn_memory(
        user_message=user_message,
        assistant_message="我先把这个作为待确认的关系变化记下。",
        assessment=assessment,
        source="turn_change_again",
    )

    assert captures
    assert duplicate_captures == []
    assert captures[0].category == "relationship"
    assert captures[0].status == "pending"
    assert captures[0].explanation == "这看起来会调整已有关系记忆；确认后才进入上下文，不确认就不会影响后续回应。"
    assert pending_events[-1]["memory_id"] == captures[0].memory_id
    assert "有记忆、有温度" not in memory.build_memory_context_pack("虚拟伴侣").relationship
    pending_items = [
        item for item in memory.list_memory_items(include_pending=True) if item["id"] == captures[0].memory_id
    ]
    assert [item["status"] for item in pending_items] == ["pending"]
    assert pending_items[0]["explanation"] == captures[0].explanation
    assert pending_items[0]["related_active"] == "当前已启用关系：关系定位：当前方向是长期伙伴。"
    assert pending_items[0]["current_relationship"] == "关系定位：当前方向是长期伙伴。"
    assert "有记忆、有温度" in pending_items[0]["pending_relationship"]

    assert memory.confirm_memory_item(captures[0].memory_id) is True

    pack = memory.build_memory_context_pack("虚拟伴侣")

    assert confirmed_events[-1]["memory_id"] == captures[0].memory_id
    assert "有记忆、有温度" in pack.relationship
    assert [item["status"] for item in memory.list_memory_items() if item["id"] == captures[0].memory_id] == ["active"]


def test_memory_service_confirms_latest_pending_memory(tmp_path: Path) -> None:
    events = EventBus()
    confirmed_events: list[dict[str, object]] = []
    events.subscribe(
        lambda event: confirmed_events.append(event.payload) if event.type is EventType.MEMORY_ITEM_CONFIRMED else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    first_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第一条待确认。",
        source="test",
        status="pending",
    )
    second_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第二条待确认。",
        source="test",
        status="pending",
    )

    confirmed = memory.confirm_latest_pending_memory(category="relationship")

    assert confirmed is not None
    assert confirmed["id"] == second_id
    assert confirmed["status"] == "active"
    assert confirmed_events[-1]["memory_id"] == second_id
    statuses = {item["id"]: item["status"] for item in memory.list_memory_items(include_pending=True)}
    assert statuses[first_id] == "pending"
    assert statuses[second_id] == "active"


def test_memory_service_confirms_pending_memory_by_index(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    first_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第一条待确认。",
        source="test",
        status="pending",
    )
    second_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第二条待确认。",
        source="test",
        status="pending",
    )

    confirmed = memory.confirm_latest_pending_memory(category="relationship", index=1)

    assert confirmed is not None
    assert confirmed["id"] == first_id
    statuses = {item["id"]: item["status"] for item in memory.list_memory_items(include_pending=True)}
    assert statuses[first_id] == "active"
    assert statuses[second_id] == "pending"
    assert memory.confirm_latest_pending_memory(category="relationship", index=99) is None


def test_memory_service_confirms_all_pending_memories(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    first_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第一条待确认。",
        source="test",
        status="pending",
    )
    second_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第二条待确认。",
        source="test",
        status="pending",
    )

    confirmed = memory.confirm_pending_memories(category="relationship")

    assert [item["id"] for item in confirmed] == [first_id, second_id]
    assert {item["id"]: item["status"] for item in memory.list_memory_items()} == {
        first_id: "active",
        second_id: "active",
    }


def test_memory_service_archives_latest_pending_memory(tmp_path: Path) -> None:
    events = EventBus()
    archived_events: list[dict[str, object]] = []
    events.subscribe(
        lambda event: archived_events.append(event.payload) if event.type is EventType.MEMORY_ITEM_ARCHIVED else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    first_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第一条待确认。",
        source="test",
        status="pending",
    )
    second_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第二条待确认。",
        source="test",
        status="pending",
    )

    assert first_id != second_id

    archived = memory.archive_latest_pending_memory(category="relationship")

    assert archived is not None
    assert archived["id"] == second_id
    assert archived["status"] == "archived"
    assert archived_events[-1]["memory_id"] == second_id
    remaining = {item["id"]: item["status"] for item in memory.list_memory_items(include_pending=True)}
    assert remaining == {first_id: "pending"}
    assert "第二条待确认" not in memory.build_memory_context_pack("第二条").relationship


def test_memory_service_archives_pending_memory_by_index(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    first_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第一条待确认。",
        source="test",
        status="pending",
    )
    second_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第二条待确认。",
        source="test",
        status="pending",
    )

    archived = memory.archive_latest_pending_memory(category="relationship", index=1)

    assert archived is not None
    assert archived["id"] == first_id
    remaining = {item["id"]: item["status"] for item in memory.list_memory_items(include_pending=True)}
    assert remaining == {second_id: "pending"}
    assert memory.archive_latest_pending_memory(category="relationship", index=99) is None


def test_memory_service_archives_all_pending_memories(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    first_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第一条待确认。",
        source="test",
        status="pending",
    )
    second_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第二条待确认。",
        source="test",
        status="pending",
    )

    archived = memory.archive_pending_memories(category="relationship")

    assert [item["id"] for item in archived] == [first_id, second_id]
    assert memory.list_memory_items(include_pending=True) == []
    assert "第一条待确认" not in memory.build_memory_context_pack("第一条").relationship
    assert "第二条待确认" not in memory.build_memory_context_pack("第二条").relationship


def test_memory_archive_filters_episode_search_results(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    memory_id = memory.record_task_result(goal="检查项目", result="Status: ok")

    assert "Status: ok" in memory.build_memory_context_pack("检查项目").episodes
    assert memory.archive_memory_item(memory_id) is True
    assert memory.build_memory_context_pack("检查项目").episodes == ""


def test_runtime_exposes_active_memory_items_for_memory_panel(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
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
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    memory_id = runtime.create_memory_item(category="relationship", content="用户希望夜希像长期伙伴。")

    assert runtime.memory_items()[0]["id"] == memory_id
    assert runtime.archive_memory_item(memory_id) is True
    assert runtime.memory_items() == []
    archived_items = runtime.memory_items(include_archived=True)
    assert archived_items[0]["id"] == memory_id
    assert archived_items[0]["status"] == "archived"


def test_runtime_updates_memory_item_for_memory_panel(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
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
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    memory_id = runtime.create_memory_item(category="relationship", content="关系定位：旧方向。")

    assert runtime.update_memory_item_content(memory_id, "关系定位：新方向是虚拟伴侣。") is True

    items = runtime.memory_items()
    snapshot = runtime.memory_snapshot()

    assert items[0]["content"] == "关系定位：新方向是虚拟伴侣。"
    assert "新方向" in snapshot["relationship"]
    assert "旧方向" not in snapshot["relationship"]


def test_runtime_exposes_pending_memory_for_confirmation_panel(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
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
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )
    pending_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：待确认的新关系方向。",
        source="test",
        status="pending",
    )

    assert runtime.memory_items() == []
    assert runtime.memory_items(include_pending=True)[0]["id"] == pending_id
    assert runtime.memory_items(include_pending=True)[0]["status"] == "pending"
    assert "待确认的新关系方向" not in runtime.memory_snapshot()["relationship"]

    assert runtime.confirm_memory_item(pending_id) is True

    assert runtime.memory_items()[0]["id"] == pending_id
    assert runtime.memory_items()[0]["status"] == "active"
    assert "待确认的新关系方向" in runtime.memory_snapshot()["relationship"]


def test_runtime_confirms_and_archives_all_pending_memory_items(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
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
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )
    first_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第一条待确认。",
        source="test",
        status="pending",
    )
    second_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第二条待确认。",
        source="test",
        status="pending",
    )

    confirmed = runtime.confirm_pending_memory_items()

    assert [item["id"] for item in confirmed] == [first_id, second_id]
    assert {item["id"]: item["status"] for item in runtime.memory_items()} == {
        first_id: "active",
        second_id: "active",
    }

    third_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第三条待确认。",
        source="test",
        status="pending",
    )

    archived = runtime.archive_pending_memory_items()

    assert [item["id"] for item in archived] == [third_id]
    assert third_id not in {item["id"] for item in runtime.memory_items(include_pending=True)}


def test_runtime_confirms_pending_memory_from_chat_message(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    replies: list[str] = []
    finished_payloads: list[dict[str, object]] = []
    captured_memory: list[dict[str, object]] = []
    confirmed_events: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            finished_payloads.append(event.payload)
            replies.append(str(event.payload.get("content") or ""))
        if event.type is EventType.COMPANION_MEMORY_CAPTURED:
            captured_memory.append(event.payload)
        if event.type is EventType.MEMORY_ITEM_CONFIRMED:
            confirmed_events.append(event.payload)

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
    pending_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：把 Lumina Lite 建成有记忆、有温度的 AI 虚拟伴侣。",
        source="test",
        status="pending",
    )

    runtime.submit_user_text("确认刚才那条。")

    assert confirmed_events[-1]["memory_id"] == pending_id
    assert finished_payloads[-1]["task_state"] == "memory_confirmed"
    assert finished_payloads[-1]["memory_updates"] == []
    assert captured_memory == []
    assert "我已经确认这条关系记忆" in replies[-1]
    assert "有记忆、有温度" in runtime.memory_snapshot()["relationship"]
    assert runtime.memory_items()[0]["id"] == pending_id
    assert runtime.memory_items()[0]["status"] == "active"


def test_runtime_confirms_selected_pending_memory_from_chat_message(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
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
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )
    first_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第一条待确认。",
        source="test",
        status="pending",
    )
    second_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第二条待确认。",
        source="test",
        status="pending",
    )

    runtime.submit_user_text("确认第一条。")

    items = {item["id"]: item["status"] for item in runtime.memory_items(include_pending=True)}
    assert items[first_id] == "active"
    assert items[second_id] == "pending"
    assert "第一条待确认" in runtime.memory_snapshot()["relationship"]
    assert "第二条待确认" not in runtime.memory_snapshot()["relationship"]


def test_runtime_confirms_all_pending_memory_from_chat_message(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    replies: list[str] = []
    finished_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            finished_payloads.append(event.payload)
            replies.append(str(event.payload.get("content") or ""))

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
    first_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第一条待确认。",
        source="test",
        status="pending",
    )
    second_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第二条待确认。",
        source="test",
        status="pending",
    )

    runtime.submit_user_text("确认全部待确认。")

    assert finished_payloads[-1]["task_state"] == "memory_confirmed"
    assert "我已经确认 2 条待确认记忆" in replies[-1]
    assert {item["id"]: item["status"] for item in runtime.memory_items()} == {
        first_id: "active",
        second_id: "active",
    }
    assert "第一条待确认" in runtime.memory_snapshot()["relationship"]
    assert "第二条待确认" in runtime.memory_snapshot()["relationship"]


def test_runtime_rejects_pending_memory_from_chat_message(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    replies: list[str] = []
    finished_payloads: list[dict[str, object]] = []
    captured_memory: list[dict[str, object]] = []
    archived_events: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            finished_payloads.append(event.payload)
            replies.append(str(event.payload.get("content") or ""))
        if event.type is EventType.COMPANION_MEMORY_CAPTURED:
            captured_memory.append(event.payload)
        if event.type is EventType.MEMORY_ITEM_ARCHIVED:
            archived_events.append(event.payload)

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
    pending_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：这条不要进入上下文。",
        source="test",
        status="pending",
    )

    runtime.submit_user_text("不用记刚才那条。")

    assert archived_events[-1]["memory_id"] == pending_id
    assert finished_payloads[-1]["task_state"] == "memory_rejected"
    assert finished_payloads[-1]["memory_updates"] == []
    assert captured_memory == []
    assert "我已经不采用这条待确认的关系记忆" in replies[-1]
    assert "这条不要进入上下文" not in runtime.memory_snapshot()["relationship"]
    assert runtime.memory_items(include_pending=True) == []


def test_runtime_rejects_selected_pending_memory_from_chat_message(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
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
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )
    first_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第一条待确认。",
        source="test",
        status="pending",
    )
    second_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：第二条待确认。",
        source="test",
        status="pending",
    )

    runtime.submit_user_text("撤销第二条。")

    items = {item["id"]: item["status"] for item in runtime.memory_items(include_pending=True)}
    assert items == {first_id: "pending"}
    assert second_id not in items
    assert "第一条待确认" not in runtime.memory_snapshot()["relationship"]
    assert "第二条待确认" not in runtime.memory_snapshot()["relationship"]


def test_runtime_rejects_all_pending_memory_from_chat_message(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    replies: list[str] = []
    finished_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            finished_payloads.append(event.payload)
            replies.append(str(event.payload.get("content") or ""))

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
    memory.create_memory_item(
        category="relationship",
        content="共同目标：第一条待确认。",
        source="test",
        status="pending",
    )
    memory.create_memory_item(
        category="relationship",
        content="共同目标：第二条待确认。",
        source="test",
        status="pending",
    )

    runtime.submit_user_text("全部不用记。")

    assert finished_payloads[-1]["task_state"] == "memory_rejected"
    assert "我已经不采用这 2 条待确认记忆" in replies[-1]
    assert runtime.memory_items(include_pending=True) == []
    assert "第一条待确认" not in runtime.memory_snapshot()["relationship"]
    assert "第二条待确认" not in runtime.memory_snapshot()["relationship"]


def test_runtime_correction_turn_archives_conflicting_relationship_memory(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    archived_events: list[dict[str, object]] = []
    finished_payloads: list[dict[str, object]] = []
    events.subscribe(
        lambda event: archived_events.append(event.payload) if event.type is EventType.MEMORY_ITEM_ARCHIVED else None
    )
    events.subscribe(
        lambda event: finished_payloads.append(event.payload) if event.type is EventType.ASSISTANT_MESSAGE_FINISHED else None
    )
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
    old_id = runtime.create_memory_item(
        category="relationship",
        content="关系定位：Lumina Lite 的方向是通用 Agent。",
    )

    runtime.submit_user_text("纠正一下，不是通用 Agent，是有记忆、有温度的虚拟伴侣。")

    snapshot = runtime.memory_snapshot()
    active_items = runtime.memory_items()

    assert archived_events[-1]["memory_id"] == old_id
    assert "通用 Agent" not in snapshot["relationship"]
    assert "有记忆、有温度的虚拟伴侣" in snapshot["relationship"]
    assert [item["content"] for item in active_items] == ["关系定位：Lumina Lite 的方向是有记忆、有温度的虚拟伴侣。"]
    assert finished_payloads[-1]["memory_update_categories"] == ["relationship"]
    assert finished_payloads[-1]["memory_update_details"][0]["content"] == active_items[0]["content"]


def test_memory_context_pack_ignores_empty_stable_template_headings(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    pack = memory.build_memory_context_pack("hello")

    assert pack.profile == ""
    assert pack.relationship == ""
    assert pack.preferences == ""
    assert pack.instructions == ""
    assert pack.full_text() == ""


def test_memory_rolls_task_results_into_phase_episode(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    task_ids = [
        memory.record_task_result(
            goal="检查项目状态",
            result="共同任务摘要:\n- 结果状态: 已完成\n- 下一步: 继续整理文档。",
        ),
        memory.record_task_result(
            goal="整理伴侣路线图",
            result="共同任务摘要:\n- 结果状态: 已完成\n- 下一步: 继续补阶段记忆。",
        ),
        memory.record_task_result(
            goal="确认记忆面板状态",
            result="共同任务摘要:\n- 结果状态: 已完成\n- 下一步: 继续检查 UI 呈现。",
        ),
    ]

    active_items = memory.list_memory_items()
    task_items = [item for item in active_items if item["category"] == "task"]
    phase_items = [item for item in active_items if item["source"] == "task_phase_summary"]
    pack = memory.build_memory_context_pack("阶段任务")
    content = "\n".join(path.read_text(encoding="utf-8") for path in (tmp_path / "memory" / "items").glob("*/*.md"))

    assert task_items == []
    assert len(phase_items) == 1
    assert phase_items[0]["episode_type"] == "phase_milestone"
    assert "阶段任务摘要：" in phase_items[0]["content"]
    assert "检查项目状态" in phase_items[0]["content"]
    assert "整理伴侣路线图" in phase_items[0]["content"]
    assert "确认记忆面板状态" in phase_items[0]["content"]
    assert "继续整理文档" in phase_items[0]["content"]
    assert all(task_id in phase_items[0]["content"] for task_id in task_ids)
    assert "阶段任务摘要：" in pack.episodes
    assert "检查项目状态" in pack.episodes
    assert "确认记忆面板状态" in pack.recent_episodes
    assert content.count('"status":"archived"') == 3
    assert '"source":"task_phase_summary"' in content
    assert '"episode_type":"phase_milestone"' in content


def test_recent_episodes_feed_later_context_without_query_match(tmp_path: Path) -> None:
    from lumina_lite.companion.turn_service import TurnService

    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    memory.record_task_result(
        goal="整理项目状态",
        result=_summarize_task_result(
            AgentTaskResult(
                goal="整理项目状态",
                results=[ActionResult(tool="read_text", ok=True, output="Status: ok")],
            )
        ),
    )

    memory_pack = memory.build_memory_context_pack("我们现在做到哪了")
    context_pack = TurnService(memory, ProviderRegistry(config)).build_context_pack("我们现在做到哪了")

    assert memory_pack.episodes == ""
    assert "整理项目状态" in memory_pack.recent_episodes
    assert memory_pack.session_resume_hint().startswith("整理项目状态")
    assert "下一步：可以基于这个结果继续推进。" in memory_pack.session_resume_hint()
    assert "mem_" not in memory_pack.session_resume_hint()
    assert "source:" not in memory_pack.session_resume_hint()
    assert "Task memory summary:" in memory_pack.recent_episodes
    assert "mem_" not in memory_pack.recent_episodes
    assert "agent_task" not in memory_pack.recent_episodes
    assert "status: active" not in memory_pack.recent_episodes
    assert "task_result" not in memory_pack.recent_episodes
    assert "confidence:" not in memory_pack.recent_episodes
    assert "共同任务摘要:" in context_pack.episodes_context
    assert "- 完成了什么: 整理项目状态" in context_pack.episodes_context
    assert "- 下一步: 可以基于这个结果继续推进。" in context_pack.episodes_context
    assert "整理项目状态" in context_pack.episodes_context
    assert "整理项目状态" in context_pack.memory_context
    assert "Task memory summary:" in context_pack.episodes_context
    assert "- Goal: 整理项目状态" in context_pack.episodes_context
    assert "- Status: ok" in context_pack.episodes_context
    assert "mem_" not in context_pack.episodes_context
    assert "source:" not in context_pack.episodes_context
    assert "status: active" not in context_pack.episodes_context
    assert "episode_type:" not in context_pack.episodes_context
    assert "confidence:" not in context_pack.episodes_context
    assert "mem_" not in context_pack.memory_context
    assert "source:" not in context_pack.memory_context
    assert "status: active" not in context_pack.memory_context
    assert "episode_type:" not in context_pack.memory_context
    assert "confidence:" not in context_pack.memory_context
    assert "mem_" not in memory_pack.prompt_full_text()
    assert "source:" not in memory_pack.prompt_full_text()
    assert "status: active" not in memory_pack.prompt_full_text()
    assert "confidence:" not in memory_pack.prompt_full_text()


def test_recent_episodes_ignore_archived_task_memory(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    memory_id = memory.record_task_result(goal="整理项目状态", result="Status: ok")
    assert "整理项目状态" in memory.build_memory_context_pack("完全无关").recent_episodes

    assert memory.archive_memory_item(memory_id) is True

    pack = memory.build_memory_context_pack("完全无关")
    assert pack.recent_episodes == ""
    assert "整理项目状态" not in pack.prompt_full_text()


def test_memory_context_pack_keeps_companion_memory_sections_separate(tmp_path: Path) -> None:
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        character_id="default",
        session_id="session",
    )

    memory.create_memory_item(category="profile", content="用户正在打造 Lumina Lite。")
    memory.create_memory_item(category="relationship", content="用户希望夜希像长期伙伴。")
    memory.create_memory_item(category="preference", content="用户偏好中文、直接、温暖。")
    memory.create_memory_item(category="instruction", content="重要任务先解释边界。")
    memory.record_task_result(goal="检查项目", result="Status: ok")
    memory.record_turn(context=context, user_message="今天有点累", assistant_message="先慢一点。")

    pack = memory.build_memory_context_pack("检查项目")

    assert "用户正在打造 Lumina Lite。" in pack.profile
    assert "长期伙伴" in pack.relationship
    assert "中文、直接、温暖" in pack.preferences
    assert "先解释边界" in pack.instructions
    assert "Status: ok" in pack.episodes
    assert "今天有点累" in pack.recent_turns
    assert "长期伙伴" in pack.full_text()


def test_relationship_context_uses_card_and_summary_without_losing_full_snapshot(tmp_path: Path) -> None:
    from lumina_lite.companion.turn_service import TurnService

    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    for index in range(8):
        memory.create_memory_item(
            category="relationship",
            content=f"关系定位：第 {index} 条相处约定，夜希需要记得用户在做虚拟伴侣项目。",
            source="test",
        )

    pack = memory.build_memory_context_pack("虚拟伴侣")
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )
    context_pack = TurnService(memory, ProviderRegistry(config)).build_context_pack("我们现在做什么？")
    snapshot = runtime.memory_snapshot()

    assert "第 0 条相处约定" in snapshot["relationship"]
    assert "mem_" not in snapshot["relationship"]
    assert "第 0 条相处约定" in pack.relationship
    assert "第 0 条相处约定" not in pack.relationship_summary
    assert "第 7 条相处约定" in pack.relationship_summary
    assert "mem_" not in pack.relationship_summary
    assert "source:" not in pack.relationship_summary
    assert "status:" not in pack.relationship_summary
    assert "confidence:" not in pack.relationship_summary
    assert "关系角色：" in pack.relationship_card
    assert "关系角色：长期伙伴" in context_pack.relationship_context
    assert "关系细节:" in context_pack.relationship_context
    assert len(pack.relationship_summary) <= 700
    assert context_pack.relationship_context == pack.prompt_relationship_text()
    assert "第 0 条相处约定" not in context_pack.memory_context
    assert "第 0 条相处约定" not in context_pack.relationship_context


def test_relationship_prompt_text_groups_long_term_relationship_state(tmp_path: Path) -> None:
    from lumina_lite.companion.turn_service import TurnService

    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    memory.create_memory_item(
        category="relationship",
        content="关系事实：用户和夜希已经确定 Lumina Lite 采用本地桌面应用路线。",
        source="test",
    )
    memory.create_memory_item(
        category="relationship",
        content="用户偏好：默认用中文，直接但保持温和。",
        source="test",
    )
    memory.create_memory_item(
        category="relationship",
        content="相处约定：先接住用户状态，再给下一步。",
        source="test",
    )
    memory.create_memory_item(
        category="relationship",
        content="共同目标：把 Lumina Lite 建成有记忆、有温度的 AI 虚拟伴侣。",
        source="test",
    )

    pack = memory.build_memory_context_pack("我们现在的关系状态是什么？")
    context_pack = TurnService(memory, ProviderRegistry(config)).build_context_pack("我们现在的关系状态是什么？")

    assert "关系事实:" in pack.relationship_summary
    assert "- 关系事实：用户和夜希已经确定 Lumina Lite 采用本地桌面应用路线。" in pack.relationship_summary
    assert "用户偏好:" in pack.relationship_summary
    assert "- 用户偏好：默认用中文，直接但保持温和。" in pack.relationship_summary
    assert "相处约定:" in pack.relationship_summary
    assert "- 相处约定：先接住用户状态，再给下一步。" in pack.relationship_summary
    assert "共同目标:" in pack.relationship_summary
    assert "- 共同目标：把 Lumina Lite 建成有记忆、有温度的 AI 虚拟伴侣。" in pack.relationship_summary
    assert "关系角色：长期伙伴" in pack.relationship_card
    assert "共同重点：" in pack.relationship_card
    assert "相处约定：" in pack.relationship_card
    assert "mem_" not in pack.relationship_summary
    assert "source:" not in pack.relationship_summary
    assert "status:" not in pack.relationship_summary
    assert "关系角色：长期伙伴" in context_pack.relationship_context
    assert "共同重点：" in context_pack.relationship_context
    assert "相处约定：" in context_pack.relationship_context
    assert "关系细节:" in context_pack.relationship_context
    assert context_pack.relationship_context == pack.prompt_relationship_text()


def test_memory_captures_stable_companion_candidates_once(tmp_path: Path) -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )
    message = "我们这个项目追求有记忆、有温度的 AI 虚拟伴侣，我希望你以后像长期伙伴，默认用中文直接说重点。"
    assessment = assess_companion_turn(message, agent_enabled=False)

    first_ids = memory.capture_companion_turn_memory(
        user_message=message,
        assistant_message="我会按这个方向记住。",
        assessment=assessment,
    )
    second_ids = memory.capture_companion_turn_memory(
        user_message=message,
        assistant_message="我会按这个方向记住。",
        assessment=assessment,
    )
    pack = memory.build_memory_context_pack("长期伙伴")

    assert len(first_ids) == 3
    assert second_ids == []
    assert first_ids[0].memory_id.startswith("mem_")
    assert [item.category for item in first_ids] == ["relationship", "relationship", "preference"]
    assert first_ids[0].source == "companion_turn"
    assert "我们这个项目追求" in first_ids[0].content
    assert "长期伙伴" in first_ids[1].content
    assert pack.profile == ""
    assert "关系定位：" in pack.relationship
    assert "我们这个项目追求" in pack.relationship
    assert "长期伙伴" in pack.relationship
    assert "用户偏好：" in pack.preferences
    assert pack.instructions == ""


def test_memory_only_captures_explicit_long_term_instructions(tmp_path: Path) -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    casual_message = "我今天不要聊工作，只想休息。"
    memory.capture_companion_turn_memory(
        user_message=casual_message,
        assistant_message="好，先休息。",
        assessment=assess_companion_turn(casual_message, agent_enabled=False),
    )
    assert memory.build_memory_context_pack("休息").instructions == ""

    explicit_message = "以后请先安静听我说完，再给建议。"
    memory.capture_companion_turn_memory(
        user_message=explicit_message,
        assistant_message="我会记住这个相处方式。",
        assessment=assess_companion_turn(explicit_message, agent_enabled=False),
    )
    assert "先安静听我说完" in memory.build_memory_context_pack("建议").instructions


def test_memory_captures_persistent_user_state_as_episode_even_with_instruction(tmp_path: Path) -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    message = "我最近总是焦虑，做项目时压力很大。以后请先安静听我说完，再给建议。"

    captures = memory.capture_companion_turn_memory(
        user_message=message,
        assistant_message="我先听你说完，再一起收口下一步。",
        assessment=assess_companion_turn(message, agent_enabled=False),
    )
    pack = memory.build_memory_context_pack("焦虑")

    assert [item.category for item in captures] == ["instruction", "episode"]
    episode_items = [item for item in memory.list_memory_items() if item.get("category") == "episode"]
    assert episode_items[0]["episode_type"] == "common_experience"
    assert "先安静听我说完" in pack.instructions
    assert "用户状态：我最近总是焦虑" in pack.episodes
    assert "当时回应：我先听你说完" in pack.episodes
    assert "episode_type:" not in pack.prompt_episodes_text()


def test_memory_captures_interaction_feedback_as_relationship(tmp_path: Path) -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    message = "你刚才太像工单了，没有接住我的状态。"

    captures = memory.capture_companion_turn_memory(
        user_message=message,
        assistant_message="收到，我会先接住你，再推进。",
        assessment=assess_companion_turn(message, agent_enabled=False),
    )
    pack = memory.build_memory_context_pack("工单")

    assert [item.category for item in captures] == ["relationship", "relationship"]
    assert "相处反馈：你刚才太像工单了" in pack.relationship
    assert "相处反馈：没有接住我的状态" in pack.relationship
    assert pack.episodes == ""


def test_memory_reset_overflow_strategy_clears_prompt_context(tmp_path: Path) -> None:
    events = EventBus()
    seen: list[EventType] = []
    events.subscribe(lambda event: seen.append(event.type))
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=2,
        overflow_strategy="reset",
    )
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        character_id="default",
        session_id="session",
    )

    memory.record_turn(context=context, user_message="one", assistant_message="一")
    assert "one" in memory.get_recent_turns_text()

    memory.record_turn(context=context, user_message="two", assistant_message="二")
    assert memory.get_recent_turns_text() == ""
    assert EventType.MEMORY_CONTEXT_RESET in seen

    memory.record_turn(context=context, user_message="three", assistant_message="三")
    recent = memory.get_recent_turns_text()

    assert "three" in recent
    assert "one" not in recent
    assert "two" not in recent
    assert len(memory.list_recent_turns(10)) == 3


def test_memory_reset_overflow_uses_monotonic_turn_timestamps(tmp_path: Path, monkeypatch) -> None:
    from datetime import datetime, timezone

    import lumina_lite.memory.memory_service as memory_service_module

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 7, 6, 3, 0, 0, tzinfo=timezone.utc)

    monkeypatch.setattr(memory_service_module, "datetime", FrozenDatetime)
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=2,
        overflow_strategy="reset",
    )
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        character_id="default",
        session_id="session",
    )

    memory.record_turn(context=context, user_message="one", assistant_message="一")
    memory.record_turn(context=context, user_message="two", assistant_message="二")
    memory.record_turn(context=context, user_message="three", assistant_message="三")

    recent = memory.get_recent_turns_text()

    assert "three" in recent
    assert "one" not in recent
    assert "two" not in recent


def test_openai_compatible_provider_injects_structured_companion_memory(monkeypatch) -> None:
    from lumina_lite.companion.context_pack import ContextPack

    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return b'{"choices":[{"message":{"content":"structured reply"}}]}'

    def fake_urlopen(request, timeout):
        captured["body"] = request.data.decode("utf-8")
        return FakeResponse()

    monkeypatch.setattr("lumina_lite.providers.llm.openai_compatible.urlopen", fake_urlopen)
    provider = OpenAICompatibleLLMProvider(
        connection_id="test-openai",
        endpoint="https://example.test/v1/chat/completions",
        model="openai",
        api_key="sk_test",
    )

    provider.start()
    reply = provider.generate_reply(
        CompanionContext(
            user_id="tester",
            user_name="Tester",
            character_id="default",
            session_id="test",
        ),
        ContextPack(
            memory_context="flat fallback should not be used",
            recent_turns="User: hi",
            user_message="继续",
            profile_context="用户正在打造 Lumina Lite。",
            relationship_context="用户希望夜希像长期伙伴。",
            preferences_context="用户偏好中文、直接、温暖。",
            instructions_context="重要任务先解释边界。",
            episodes_context="检查项目 Status: ok",
            companion_state="intent: emotional_support",
            capability_boundary="默认作为普通陪伴聊天回应，不要声称已经执行本地操作。",
        ),
    )

    payload = json.loads(captured["body"])
    system_message = payload["messages"][0]["content"]

    assert reply == "structured reply"
    assert "## 用户画像\n用户正在打造 Lumina Lite。" in system_message
    assert "## 关系状态\n用户希望夜希像长期伙伴。" in system_message
    assert "## 用户偏好\n用户偏好中文、直接、温暖。" in system_message
    assert "## 长期指令\n重要任务先解释边界。" in system_message
    assert "## 相关事件\n检查项目 Status: ok" in system_message
    assert "flat fallback should not be used" not in system_message
    assert "最近对话：\nUser: hi" in system_message
    assert "当前伴侣判断：\nintent: emotional_support" in system_message
    assert "能力边界：\n默认作为普通陪伴聊天回应" in system_message
