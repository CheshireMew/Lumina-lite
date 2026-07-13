from __future__ import annotations

from datetime import datetime, timezone

from lumina_lite.memory.evidence import MemoryEvidence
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


def test_role_evidence_does_not_treat_assistant_claims_as_facts(tmp_path: Path) -> None:
    from lumina_lite.companion.role.evidence import RoleEvidenceCompiler

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    memory.record_turn(
        context=CompanionContext(
            user_id="tester",
            user_name="Tester",
            character_id="default",
            session_id="test",
            turn_id="turn_recall_1",
        ),
        user_message="你还记得之前的对话吗？",
        assistant_message="当然记得，你下午想吃提拉米苏。",
    )

    compiler = RoleEvidenceCompiler(memory)

    assert compiler.evidence_for("你记得什么？") == ()
    assert any("提拉米苏" in message.content for message in compiler.conversation())


def test_role_context_keeps_conversation_and_grounded_memories_in_separate_channels(tmp_path: Path) -> None:
    from lumina_lite.companion.role.evidence import RoleEvidenceCompiler

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    memory.create_memory_item(
        category="preference",
        content="用户偏好中文直接交流。",
        source="control_window",
    )
    memory.record_turn(
        context=CompanionContext(
            user_id="tester",
            user_name="Tester",
            character_id="default",
            session_id="test",
            turn_id="turn_fact_1",
        ),
        user_message="我正在做 Lumina Lite 的记忆系统。",
        assistant_message="你在工作群里改过一版方案。",
    )

    compiler = RoleEvidenceCompiler(memory)
    evidence = compiler.evidence_for("你都记得什么？")
    conversation = compiler.conversation()

    assert [item.content for item in evidence] == ["用户偏好中文直接交流。"]
    assert any(message.content == "我正在做 Lumina Lite 的记忆系统。" for message in conversation)
    assert all("工作群" not in item.content for item in evidence)


def test_memory_service_no_longer_contains_keyword_recall_interception(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    assert not hasattr(memory, "memory_recall_reply")


def test_memory_curator_skips_recall_verification_turns_entirely(tmp_path: Path) -> None:
    from lumina_lite.memory.curator import MemoryCurator

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    memory.record_turn(
        context=CompanionContext(
            user_id="tester",
            user_name="Tester",
            character_id="default",
            session_id="test",
            turn_id="turn_poisoned_recall",
        ),
        user_message="你记得什么？",
        assistant_message="我记得你下午想吃提拉米苏。",
        role_metadata={"role_dialogue_act": "recall"},
    )
    provider = MemoryCuratorLLMProvider(responses=[])
    curator = MemoryCurator(memory=memory, provider=provider, llm_lock=threading.RLock())

    assert curator.process_available(
        CompanionContext(
            user_id="tester",
            user_name="Tester",
            character_id="default",
            session_id="test",
        ),
        force=True,
    ) == 1
    assert provider.packs == []
    assert curator.pending_turn_count() == 0
    assert memory.list_memory_items(include_pending=True) == []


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


def test_assessment_relationship_metadata_does_not_emit_role_instructions() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    assessment = assess_companion_turn(
        "我现在很焦虑，别安慰我，直接告诉我下一步怎么做。",
        relationship_context="关系定位：用户希望夜希像长期伙伴，Lumina Lite 的目标是有记忆、有温度的 AI 虚拟伴侣。",
        user_profile_context="互动偏好：\n- 用户偏好：默认用中文直接说重点。",
    )

    assert assessment.intimacy == "needs_space"
    assert assessment.relationship_role == "long_term_companion"
    assert "response_strategy" not in assessment.to_event_payload()


def test_assessment_derives_relationship_state_from_memory_context() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    assessment = assess_companion_turn(
        "下一步怎么做？",
        relationship_context="关系定位：用户希望夜希像长期伙伴，Lumina Lite 的目标是有记忆、有温度的 AI 虚拟伴侣。",
        user_profile_context="互动偏好：\n- 用户偏好：默认用中文直接说重点。\n\n长期约定：\n- 长期互动指令：重要任务先解释边界。",
    )

    assert assessment.intent == "planning"
    assert assessment.relationship_role == "long_term_companion"
    assert assessment.relationship_stage == "established"
    assert "有记忆、有温度的 AI 虚拟伴侣" in assessment.relationship_focus
    assert "默认中文、直接说重点" in assessment.relationship_contract
    assert "重要任务先解释边界" in assessment.relationship_contract
    assert "功能服务于长期陪伴" in assessment.relationship_contract
    assert "不要编造未记录事实" in assessment.relationship_contract
    assert assessment.to_event_payload()["relationship_role"] == "long_term_companion"


def test_assessment_turns_interaction_feedback_memory_into_contract() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    assessment = assess_companion_turn(
        "下一步具体怎么做？",
        relationship_context=("相处反馈：你刚才太像工单了\n相处反馈：没有接住我的状态\n相处反馈：有点冷"),
    )

    assert assessment.relationship_role == "companion"
    assert assessment.relationship_stage == "established"
    assert "避免工单口吻，先确认用户状态再推进" in assessment.relationship_contract
    assert "先接住用户状态，再给建议或步骤" in assessment.relationship_contract
    assert "语气保持温和，不要显得冷" in assessment.relationship_contract
    assert "response_strategy" not in assessment.to_event_payload()


def test_assessment_marks_new_session_resume_without_claiming_presence() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    assessment = assess_companion_turn(
        "我们现在做到哪了？",
        episodes_context="共同任务摘要:\n- 完成了什么: 整理项目状态\n- 下一步: 继续修正记忆体验。",
        session_context="new_session_recent_memory",
    )

    assert assessment.session_context == "new_session_recent_memory"
    assert assessment.to_event_payload()["session_context"] == "new_session_recent_memory"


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
    role_context = json.loads(providers.llm.last_companion_state)
    evidence_text = "\n".join(
        item["content"] for item in role_context["sources"]["memory"]
    )
    assert "长期伙伴" in evidence_text
    assert "默认用中文直接说重点" in evidence_text
    assert "重要任务先解释边界" in evidence_text
    assert providers.llm.last_relationship_context == ""
    assert finished_payloads[-1]["assessment"]["role_state"]["revision"] == 1
    assert finished_payloads[-1]["relationship_state"] == {
        "role": "long_term_companion",
        "stage": "established",
        "focus": assessments[-1]["relationship_focus"],
        "contract": assessments[-1]["relationship_contract"],
    }


def test_runtime_does_not_curate_memory_after_single_completed_turn(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    finished_payloads: list[dict[str, object]] = []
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
    assert pack.full_text() == ""
    assert pack.user_profile == ""
    assert memory.list_memory_items() == []
    assert finished_payloads[-1]["content"] == "我在。"
    assert finished_payloads[-1]["text"] == "我在。"
    assert finished_payloads[-1]["emotion"] == "calm"
    assert finished_payloads[-1]["avatar_motion"] == "idle"
    assert finished_payloads[-1]["tts_style"] == "natural"
    assert finished_payloads[-1]["task_state"] == "chat_completed"
    assert finished_payloads[-1]["memory_updates"] == []
    assert finished_payloads[-1]["memory_update_categories"] == []
    assert finished_payloads[-1]["memory_update_details"] == []


def test_runtime_uses_recent_user_state_memory_on_later_echo_turn(tmp_path: Path) -> None:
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
    runtime.create_memory_item(
        category="episode",
        content="用户状态：我最近总是焦虑，做项目时压力很大。",
    )

    runtime.submit_user_text("下一步具体怎么做？")

    assert "我最近总是焦虑" in assessments[-1]["recent_user_state"]
    assert finished_payloads[-1]["tts_style"] == "soft"
    evidence = runtime._role_harness._evidence.evidence_for("下一步具体怎么做？")
    assert any("我最近总是焦虑" in item.content for item in evidence)


def test_runtime_echo_uses_recent_episodes_on_later_turn_without_query_match(tmp_path: Path) -> None:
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
    memory.create_memory_item(
        category="episode",
        content="共同任务摘要:\n- 完成了什么: 整理项目状态\n- 结果状态: 已完成\n- 下一步: 继续推进。",
        source="control_window",
    )

    runtime.submit_user_text("我们现在做到哪了？")

    assert assessments[-1]["session_context"] == "new_session_recent_memory"
    assert resume_hints[-1]["source"] == "recent_episodes"
    assert resume_hints[-1]["session_context"] == "new_session_recent_memory"
    assert "整理项目状态" in str(resume_hints[-1]["hint"])
    assert "mem_" not in str(resume_hints[-1]["hint"])
    assert "source:" not in str(resume_hints[-1]["hint"])
    evidence = runtime._role_harness._evidence.evidence_for("我们现在做到哪了？")
    assert any("整理项目状态" in item.content for item in evidence)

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
    memory.create_memory_item(
        category="episode",
        content="共同任务摘要:\n- 完成了什么: 整理项目状态\n- 结果状态: 已完成\n- 下一步: 继续推进。",
        source="llm_curator:test",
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
    assert "中文和直接回答" in snapshot["user_profile"]
    assert "长期伙伴" in snapshot["context"]
    assert "中文和直接回答" in snapshot["context"]
    assert "用户事实" not in snapshot["user_profile"]


def test_memory_dialog_hides_markdown_metadata_in_readable_sections() -> None:
    from lumina_lite.desktop.memory_presentation import readable_memory_text

    raw = """
## 2026-07-08 12:00 | relationship | confidence: 0.82

- id: mem_20260708_120000_000001
- source: turn_20260708_120000_000001
- status: active

关系定位：最终目标应该是构建一个有记忆、有温度的 AI 虚拟伴侣
"""

    readable = readable_memory_text(raw)

    assert readable == "关系定位：最终目标应该是构建一个有记忆、有温度的 AI 虚拟伴侣"
    assert "mem_" not in readable
    assert "source:" not in readable
    assert "confidence:" not in readable


def test_memory_item_preview_collapses_multiline_content_and_limits_length() -> None:
    from lumina_lite.desktop.memory_presentation import memory_item_preview

    assert memory_item_preview("Goal: check\n\nStatus: ok\n1. command: ok") == (
        "Goal: check Status: ok 1. command: ok"
    )
    assert memory_item_preview("a" * 140, limit=12) == "a" * 11 + "…"


def test_memory_dialog_formats_relationship_summary_separately() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.memory_presentation import format_memory_snapshot

    snapshot = {
        "context": "",
        "user_profile": "",
        "character_profile": "",
        "relationship_card": "关系角色：长期伙伴\n关系阶段：已建立\n共同重点：把 Lumina Lite 建成有记忆、有温度的 AI 虚拟伴侣。",
        "relationship_summary": "共同目标:\n- 把 Lumina Lite 建成有记忆、有温度的 AI 虚拟伴侣。",
        "relationship": """
## 2026-07-08 12:00 | relationship | confidence: 0.82

- id: mem_20260708_120000_000001
- source: turn_20260708_120000_000001
- status: active

共同目标：把 Lumina Lite 建成有记忆、有温度的 AI 虚拟伴侣。
""",
        "recent_episodes": "",
        "episodes": "",
    }

    formatted = format_memory_snapshot(snapshot, translator("zh-CN").t)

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
    from lumina_lite.desktop.memory_presentation import format_memory_item_label

    tr = translator("zh-CN").t

    first = format_memory_item_label(
        {
            "category": "relationship",
            "status": "pending",
            "content": "共同目标：第一条待确认。",
        },
        pending_index=1,
        tr=tr,
    )
    second = format_memory_item_label(
        {
            "category": "relationship",
            "status": "pending",
            "content": "共同目标：第二条待确认。",
        },
        pending_index=2,
        tr=tr,
    )
    active = format_memory_item_label(
        {
            "category": "relationship",
            "status": "active",
            "content": "关系定位：已确认。",
        },
        tr=tr,
    )

    assert first == "relationship · 待确认 1 | 共同目标：第一条待确认。"
    assert second == "relationship · 待确认 2 | 共同目标：第二条待确认。"
    archived = format_memory_item_label(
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
    from lumina_lite.desktop.memory_presentation import format_memory_item_detail

    detail = format_memory_item_detail(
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
    from lumina_lite.desktop.memory_presentation import format_memory_snapshot

    snapshot = {
        "user_profile": "",
        "character_profile": "",
        "relationship": "",
        "session_resume_hint": "整理项目状态；下一步：继续推进。",
        "recent_episodes": """
## 2026-07-08 12:00 | episode | confidence: 0.90

- id: mem_20260708_120000_000001
- source: llm_curator:test
- status: active
- episode_type: common_experience

共同任务摘要:
- 完成了什么: 整理项目状态
- 结果状态: 已完成
- 下一步: 继续推进。
""",
        "episodes": "",
        "context": "",
    }

    formatted = format_memory_snapshot(snapshot, translator("zh-CN").t)

    assert "## 最近事件" in formatted
    assert "## 本次接续线索" in formatted
    assert "整理项目状态；下一步：继续推进。" in formatted
    assert "共同任务摘要:" in formatted
    assert "整理项目状态" in formatted
    assert "mem_20260708" not in formatted
    assert "source:" not in formatted
    assert "episode_type:" not in formatted
    assert "confidence:" not in formatted


def test_memory_dialog_formats_selected_memory_item_details() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.memory_presentation import format_memory_item_detail

    detail = format_memory_item_detail(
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
    from lumina_lite.desktop.memory_presentation import filter_memory_items

    items = [
        {"id": "mem_1", "category": "relationship", "status": "active"},
        {"id": "mem_2", "category": "preference", "status": "pending"},
        {"id": "mem_3", "category": "relationship", "status": "archived"},
        {"id": "mem_4", "category": "episode", "status": "active"},
    ]

    assert filter_memory_items(items, category="") == items
    assert [item["id"] for item in filter_memory_items(items, category="relationship")] == ["mem_1", "mem_3"]
    assert [item["id"] for item in filter_memory_items(items, category="episode")] == ["mem_4"]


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
                    "phase": "execution_cli",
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
                    "source": "chat_model",
                    "mode": "task",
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
    assert "阶段: execution_cli" in text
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

    assert "第 1 条 Markdown 记忆" in pack.user_profile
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

    assert "默认使用中文" in pack.user_profile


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


def test_llm_curator_updates_existing_memory_from_batch_evidence(tmp_path: Path) -> None:
    import threading

    from lumina_lite.memory.curator import MemoryCurator

    events = EventBus()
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
    context = CompanionContext("tester", "Tester", "yexi", "session")
    turn_id = memory.record_turn(
        context=context,
        user_message="纠正一下，不是通用 Agent，是有记忆、有温度的虚拟伴侣。",
        assistant_message="明白。",
    )
    provider = MemoryCuratorLLMProvider(
        [json.dumps({"operations": [{
            "action": "update",
            "memory_id": old_id,
            "content": "关系定位：Lumina Lite 的方向是有记忆、有温度的虚拟伴侣。",
                "evidence": [{"turn_id": turn_id, "role": "user"}],
            "reason": "用户明确纠正了旧方向",
        }]}, ensure_ascii=False)]
    )
    curator = MemoryCurator(memory=memory, provider=provider, llm_lock=threading.RLock())

    assert curator.process_available(context, force=True) == 1
    pack = memory.build_memory_context_pack("虚拟伴侣")

    assert "通用 Agent" not in pack.relationship
    assert "有记忆、有温度的虚拟伴侣" in pack.relationship
    assert memory.list_memory_items()[0]["id"] == old_id


def test_llm_curator_relationship_change_is_pending_until_confirmed(tmp_path: Path) -> None:
    import threading

    from lumina_lite.memory.curator import MemoryCurator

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
    context = CompanionContext("tester", "Tester", "yexi", "session")
    turn_id = memory.record_turn(
        context=context,
        user_message="我们这个项目新的方向改成有记忆、有温度的 AI 虚拟伴侣。",
        assistant_message="我先把这个作为待确认的关系变化记下。",
    )
    provider = MemoryCuratorLLMProvider(
        [json.dumps({"operations": [{
            "action": "create",
            "category": "relationship",
            "content": "关系定位：新的方向是有记忆、有温度的 AI 虚拟伴侣。",
                "evidence": [{"turn_id": turn_id, "role": "user"}],
            "reason": "用户明确提出新的关系方向",
        }]}, ensure_ascii=False)]
    )
    curator = MemoryCurator(memory=memory, provider=provider, llm_lock=threading.RLock())

    assert curator.process_available(context, force=True) == 1
    captures = [item for item in memory.list_memory_items(include_pending=True) if item["status"] == "pending"]

    assert captures
    assert captures[0]["category"] == "relationship"
    assert captures[0]["status"] == "pending"
    assert pending_events[-1]["memory_id"] == captures[0]["id"]
    assert "有记忆、有温度" not in memory.build_memory_context_pack("虚拟伴侣").relationship
    pending_items = [item for item in memory.list_memory_items(include_pending=True) if item["id"] == captures[0]["id"]]
    assert [item["status"] for item in pending_items] == ["pending"]
    assert pending_items[0]["explanation"] == "这看起来会调整已有关系记忆；确认后才进入上下文，不确认就不会影响后续回应。"
    assert pending_items[0]["related_active"] == "当前已启用关系：关系定位：当前方向是长期伙伴。"
    assert pending_items[0]["current_relationship"] == "关系定位：当前方向是长期伙伴。"
    assert "有记忆、有温度" in pending_items[0]["pending_relationship"]

    assert memory.confirm_memory_item(captures[0]["id"]) is True

    pack = memory.build_memory_context_pack("虚拟伴侣")

    assert confirmed_events[-1]["memory_id"] == captures[0]["id"]
    assert "有记忆、有温度" in pack.relationship
    assert [item["status"] for item in memory.list_memory_items() if item["id"] == captures[0]["id"]] == ["active"]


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

    memory_id = memory.create_memory_item(
        category="episode",
        content="共同任务摘要:\n- 完成了什么: 检查项目\n- 结果状态: 已完成",
        source="llm_curator:test",
    )

    assert "结果状态: 已完成" in memory.build_memory_context_pack("检查项目").episodes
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
    confirmed_events: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            finished_payloads.append(event.payload)
            replies.append(str(event.payload.get("content") or ""))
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
    archived_events: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            finished_payloads.append(event.payload)
            replies.append(str(event.payload.get("content") or ""))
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


def test_runtime_correction_turn_waits_for_batch_curation(tmp_path: Path) -> None:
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

    assert archived_events == []
    assert "通用 Agent" in snapshot["relationship"]
    assert "有记忆、有温度的虚拟伴侣" not in snapshot["relationship"]
    assert [item["id"] for item in active_items] == [old_id]
    assert finished_payloads[-1]["memory_update_categories"] == []


def test_memory_context_pack_ignores_empty_stable_template_headings(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    pack = memory.build_memory_context_pack("hello")

    assert pack.user_profile == ""
    assert pack.character_profile == ""
    assert pack.relationship == ""
    assert pack.full_text() == ""


def test_memory_records_curated_events_as_individual_episodes(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    episode_ids = [
        memory.create_memory_item(
            category="episode",
            content="共同任务摘要:\n- 完成了什么: 检查项目状态\n- 结果状态: 已完成\n- 下一步: 继续整理文档。",
            source="llm_curator:test",
        ),
        memory.create_memory_item(
            category="episode",
            content="共同任务摘要:\n- 完成了什么: 整理伴侣路线图\n- 结果状态: 已完成\n- 下一步: 继续补阶段记忆。",
            source="llm_curator:test",
        ),
        memory.create_memory_item(
            category="episode",
            content="共同任务摘要:\n- 完成了什么: 确认记忆面板状态\n- 结果状态: 已完成\n- 下一步: 继续检查 UI 呈现。",
            source="llm_curator:test",
        ),
    ]

    active_items = memory.list_memory_items()
    episode_items = [item for item in active_items if item["category"] == "episode"]
    pack = memory.build_memory_context_pack("阶段任务")
    content = "\n".join(path.read_text(encoding="utf-8") for path in (tmp_path / "memory" / "items").glob("*/*.md"))

    assert len(episode_items) == 3
    assert all(item["episode_type"] == "common_experience" for item in episode_items)
    assert all(item["source"] == "llm_curator:test" for item in episode_items)
    assert all(episode_id.startswith("mem_") for episode_id in episode_ids)
    assert "检查项目状态" in pack.episodes
    assert "确认记忆面板状态" in pack.recent_episodes
    assert '"category":"task"' not in content
    assert '"source":"agent_task"' not in content
    assert "run_command" not in content


def test_recent_episodes_feed_later_context_without_query_match(tmp_path: Path) -> None:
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
        category="episode",
        content="共同任务摘要:\n- 完成了什么: 整理项目状态\n- 结果状态: 已完成\n- 下一步: 可以基于这个结果继续推进。",
        source="llm_curator:test",
    )

    memory_pack = memory.build_memory_context_pack("我们现在做到哪了")

    assert memory_pack.episodes == ""
    assert "整理项目状态" in memory_pack.recent_episodes
    assert memory_pack.session_resume_hint().startswith("整理项目状态")
    assert "下一步：可以基于这个结果继续推进。" in memory_pack.session_resume_hint()
    assert "mem_" not in memory_pack.session_resume_hint()
    assert "source:" not in memory_pack.session_resume_hint()
    assert "Task memory summary:" not in memory_pack.recent_episodes
    assert "mem_" not in memory_pack.recent_episodes
    assert "agent_task" not in memory_pack.recent_episodes
    assert "status: active" not in memory_pack.recent_episodes
    assert "task_result" not in memory_pack.recent_episodes
    assert "confidence:" not in memory_pack.recent_episodes
    assert "mem_" not in memory_pack.prompt_full_text()
    assert "source:" not in memory_pack.prompt_full_text()
    assert "status: active" not in memory_pack.prompt_full_text()
    assert "confidence:" not in memory_pack.prompt_full_text()


def test_recent_episodes_ignore_archived_curated_episode(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    memory_id = memory.create_memory_item(
        category="episode",
        content="共同任务摘要:\n- 完成了什么: 整理项目状态\n- 结果状态: 已完成",
        source="llm_curator:test",
    )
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
    memory.create_memory_item(
        category="episode",
        content="共同任务摘要:\n- 完成了什么: 检查项目\n- 结果状态: 已完成",
        source="llm_curator:test",
    )
    memory.record_turn(context=context, user_message="今天有点累", assistant_message="先慢一点。")

    pack = memory.build_memory_context_pack("检查项目")

    assert "用户正在打造 Lumina Lite。" in pack.user_profile
    assert "长期伙伴" in pack.relationship
    assert "中文、直接、温暖" in pack.user_profile
    assert "先解释边界" in pack.user_profile
    assert "结果状态: 已完成" in pack.episodes
    assert "今天有点累" in memory.list_recent_turns(1)[0]["user_message"]
    assert "长期伙伴" in pack.full_text()


def test_relationship_context_uses_card_and_summary_without_losing_full_snapshot(tmp_path: Path) -> None:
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
    assert len(pack.relationship_summary) <= 700
    assert "关系角色：长期伙伴" in pack.prompt_relationship_text()
    assert "关系细节:" in pack.prompt_relationship_text()
    assert "第 0 条相处约定" not in pack.prompt_relationship_text()


def test_relationship_prompt_text_groups_long_term_relationship_state(tmp_path: Path) -> None:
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
    assert "关系角色：长期伙伴" in pack.prompt_relationship_text()
    assert "共同重点：" in pack.prompt_relationship_text()
    assert "相处约定：" in pack.prompt_relationship_text()
    assert "关系细节:" in pack.prompt_relationship_text()


def test_memory_curator_waits_for_twenty_unprocessed_turns(tmp_path: Path) -> None:
    import threading

    from lumina_lite.memory.curator import MemoryCurator

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    for index in range(19):
        memory.record_turn(context=context, user_message=f"用户 {index}", assistant_message=f"回复 {index}")
    provider = MemoryCuratorLLMProvider(['{"operations":[]}'])
    curator = MemoryCurator(memory=memory, provider=provider, llm_lock=threading.RLock())

    assert curator.process_available(context, force=False) == 0
    assert provider.packs == []

    memory.record_turn(context=context, user_message="用户 19", assistant_message="回复 19")

    assert curator.process_available(context, force=False) == 20
    assert len(provider.packs) == 1
    assert curator.pending_turn_count() == 0


def test_memory_curator_startup_force_processes_partial_batch(tmp_path: Path) -> None:
    import threading

    from lumina_lite.memory.curator import MemoryCurator

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    context = CompanionContext("tester", "Tester", "yexi", "session")
    for index in range(3):
        memory.record_turn(context=context, user_message=f"用户 {index}", assistant_message=f"回复 {index}")
    provider = MemoryCuratorLLMProvider(['{"operations":[]}'])
    curator = MemoryCurator(memory=memory, provider=provider, llm_lock=threading.RLock())

    assert curator.process_available(context, force=True) == 3
    assert len(provider.packs) == 1
    assert curator.pending_turn_count() == 0


def test_runtime_start_immediately_processes_any_pending_memory_batch(tmp_path: Path) -> None:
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
    context = CompanionContext("tester", "Tester", "yexi", "old-session")
    for index in range(3):
        memory.record_turn(context=context, user_message=f"用户 {index}", assistant_message=f"回复 {index}")
    providers = ProviderRegistry(config)
    provider = MemoryBatchRuntimeLLMProvider()
    providers.llm = provider
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    try:
        runtime.start()
        deadline = time.time() + 3
        while runtime._memory_curator.pending_turn_count() and time.time() < deadline:
            time.sleep(0.01)

        assert runtime._memory_curator.pending_turn_count() == 0
        assert len(provider.curator_packs) == 1
    finally:
        runtime.shutdown()


def test_runtime_triggers_memory_curation_when_twentieth_turn_finishes(tmp_path: Path) -> None:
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
    context = CompanionContext("tester", "Tester", "yexi", "old-session")
    for index in range(19):
        memory.record_turn(context=context, user_message=f"用户 {index}", assistant_message=f"回复 {index}")
    providers = ProviderRegistry(config)
    provider = MemoryBatchRuntimeLLMProvider()
    providers.llm = provider
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    try:
        runtime.submit_user_text("第 20 轮")
        deadline = time.time() + 3
        while runtime._memory_curator.pending_turn_count() and time.time() < deadline:
            time.sleep(0.01)

        assert runtime._memory_curator.pending_turn_count() == 0
        assert len(provider.curator_packs) == 1
    finally:
        runtime.shutdown()


def test_memory_curator_failure_does_not_advance_cursor(tmp_path: Path) -> None:
    import threading

    from lumina_lite.memory.curator import MemoryCurator

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    for index in range(2):
        memory.record_turn(context=context, user_message=f"用户 {index}", assistant_message=f"回复 {index}")
    curator = MemoryCurator(
        memory=memory,
        provider=MemoryCuratorLLMProvider(["not json"]),
        llm_lock=threading.RLock(),
    )

    assert curator.process_available(context, force=True) == 0
    assert curator.pending_turn_count() == 2
    assert not (tmp_path / "memory" / "curation" / "state.json").exists()


def test_memory_curator_creates_only_llm_planned_memory(tmp_path: Path) -> None:
    import threading

    from lumina_lite.memory.curator import MemoryCurator

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    turn_id = memory.record_turn(
        context=context,
        user_message="你刚才太像工单了，没有接住我的状态。",
        assistant_message="收到，我会先接住你，再推进。",
    )
    response = json.dumps({"operations": [{
        "action": "create",
        "category": "preference",
        "content": "用户希望回应先承接情绪，不要像工单。",
        "evidence": [{"turn_id": turn_id, "role": "user"}],
        "reason": "用户给出了明确且可能长期有效的互动反馈",
    }]}, ensure_ascii=False)
    curator = MemoryCurator(
        memory=memory,
        provider=MemoryCuratorLLMProvider([response]),
        llm_lock=threading.RLock(),
    )

    assert curator.process_available(context, force=True) == 1
    assert curator._provider.packs[0].request_purpose == "memory_curator"
    assert "character" not in curator._provider.packs[0].system_prompt
    assert "不要像工单" in memory.build_memory_context_pack("工单").user_profile
    audit = memory.memory_audit()
    assert audit[-1]["operation"] == "create"
    assert audit[-1]["trace_id"].startswith("trace_batch_")
    assert audit[-1]["evidence"] == [{"turn_id": turn_id, "role": "user"}]


def test_memory_curator_rejects_assistant_evidence_for_user_fact(tmp_path: Path) -> None:
    import threading

    from lumina_lite.memory.curator import MemoryCurator

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    turn_id = memory.record_turn(
        context=context,
        user_message="今天随便聊聊。",
        assistant_message="你一定很喜欢古典音乐。",
    )
    response = json.dumps({"operations": [{
        "action": "create",
        "category": "profile",
        "content": "用户喜欢古典音乐。",
        "evidence": [{"turn_id": turn_id, "role": "assistant"}],
        "reason": "角色作出了推测",
    }]}, ensure_ascii=False)
    curator = MemoryCurator(
        memory=memory,
        provider=MemoryCuratorLLMProvider([response]),
        llm_lock=threading.RLock(),
    )

    assert curator.process_available(context, force=True) == 0
    assert memory.list_memory_items() == []


def test_memory_curator_cannot_write_character_state(tmp_path: Path) -> None:
    import threading

    from lumina_lite.memory.curator import MemoryCurator

    root = tmp_path / "memory"
    memory = MemoryService(
        store=MarkdownMemoryStore(root),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    first_turn = memory.record_turn(
        context=context,
        user_message="别只安慰我，也可以直接指出问题。",
        assistant_message="好，那我温柔一点说实话：你现在是在回避最难的那一步。",
    )
    second_turn = memory.record_turn(
        context=context,
        user_message="这次这种温柔但不绕开的说法就很好。",
        assistant_message="那我以后也不拿安慰挡住真正的问题。",
    )
    evidence = [
        {"turn_id": turn_id, "role": "assistant"}
        for turn_id in (first_turn, second_turn)
    ]
    response = json.dumps({"operations": [{
        "action": "create",
        "category": "character",
        "content": "面对困难时会保持温柔，但不会用安慰回避真实问题。",
        "evidence": evidence,
        "reason": "角色自己跨两个回合反复表现出同一倾向",
    }]}, ensure_ascii=False)
    curator = MemoryCurator(
        memory=memory,
        provider=MemoryCuratorLLMProvider([response]),
        llm_lock=threading.RLock(),
    )

    assert curator.process_available(context, force=True) == 0
    assert memory.list_memory_items() == []


def test_character_trait_is_rejected_when_only_one_turn_supports_it(tmp_path: Path) -> None:
    import threading

    from lumina_lite.memory.curator import MemoryCurator

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    turn_id = memory.record_turn(
        context=context,
        user_message="刚才挺可爱的。",
        assistant_message="那我就当你是在夸我。",
    )
    response = json.dumps({"operations": [{
        "action": "create",
        "category": "character",
        "content": "性格可爱。",
        "evidence": [{"turn_id": turn_id, "role": "assistant"}],
        "reason": "单次互动",
    }]}, ensure_ascii=False)
    curator = MemoryCurator(
        memory=memory,
        provider=MemoryCuratorLLMProvider([response]),
        llm_lock=threading.RLock(),
    )

    assert curator.process_available(context, force=True) == 0
    assert memory.list_memory_items() == []


def test_user_feedback_cannot_automatically_archive_a_character_trait(tmp_path: Path) -> None:
    import threading

    from lumina_lite.memory.curator import MemoryCurator

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    character_id = memory.create_memory_item(
        category="character",
        content="遇到问题时总会先开玩笑。",
        source="manual",
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    turn_id = memory.record_turn(
        context=context,
        user_message="我不喜欢你每次遇到严肃问题都先开玩笑，以后别这样了。",
        assistant_message="好，严肃的事我会认真接住。",
    )
    response = json.dumps({"operations": [{
        "action": "archive",
        "memory_id": character_id,
        "evidence": [{"turn_id": turn_id, "role": "user"}],
        "reason": "用户反馈不能直接决定角色特质",
    }]}, ensure_ascii=False)
    curator = MemoryCurator(
        memory=memory,
        provider=MemoryCuratorLLMProvider([response]),
        llm_lock=threading.RLock(),
    )

    assert curator.process_available(context, force=True) == 0
    assert "先开玩笑" in memory.build_memory_context_pack("").character_profile


def test_memory_curator_cannot_archive_legacy_character_items(tmp_path: Path) -> None:
    import threading

    from lumina_lite.memory.curator import MemoryCurator

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    character_id = memory.create_memory_item(
        category="character",
        content="遇到严肃问题时习惯先开玩笑。",
        source="manual",
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    first_turn = memory.record_turn(
        context=context,
        user_message="这件事让我很难受。",
        assistant_message="我先认真听你说，不拿玩笑岔开。",
    )
    second_turn = memory.record_turn(
        context=context,
        user_message="我还是不知道该怎么办。",
        assistant_message="那我们认真把问题拆开，我不会用玩笑糊弄过去。",
    )
    response = json.dumps({"operations": [{
        "action": "archive",
        "memory_id": character_id,
        "evidence": [
            {"turn_id": first_turn, "role": "assistant"},
            {"turn_id": second_turn, "role": "assistant"},
        ],
        "reason": "角色在两个回合持续表现出相反行为",
    }]}, ensure_ascii=False)
    curator = MemoryCurator(
        memory=memory,
        provider=MemoryCuratorLLMProvider([response]),
        llm_lock=threading.RLock(),
    )

    assert curator.process_available(context, force=True) == 0
    assert "先开玩笑" in memory.build_memory_context_pack("").character_profile


def test_memory_operations_keep_immutable_evidence_ledger(tmp_path: Path) -> None:
    from lumina_lite.observability import observability_scope

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    with observability_scope(
        trace_id="trace-memory",
        session_id="session-memory",
        turn_id="turn-evidence",
        operation="memory_curator",
    ):
        memory_id = memory.create_memory_item(
            category="preference",
            content="用户偏好直接回答。",
            source="llm_curator:batch-test",
            evidence=[MemoryEvidence("turn-evidence", "user")],
            reason="用户明确表达长期偏好",
            batch_id="batch-test",
        )
        assert memory.update_memory_item_content(
            memory_id,
            "用户偏好中文直接回答。",
            source="llm_curator:batch-test",
            evidence=[MemoryEvidence("turn-evidence", "user")],
            reason="补充语言偏好",
            batch_id="batch-test",
        )
        assert memory.archive_memory_item(
            memory_id,
            source="llm_curator:batch-test",
            evidence=[MemoryEvidence("turn-evidence", "user")],
            reason="用户撤回偏好",
            batch_id="batch-test",
        )

    ledger = memory.memory_audit()
    assert [entry["operation"] for entry in ledger] == ["create", "update", "archive"]
    assert all(entry["trace_id"] == "trace-memory" for entry in ledger)
    assert ledger[0]["evidence"] == [{"turn_id": "turn-evidence", "role": "user"}]
    assert ledger[0]["reason"] == "用户明确表达长期偏好"
    assert ledger[1]["before"]["content"] == "用户偏好直接回答。"
    assert ledger[1]["after"]["content"] == "用户偏好中文直接回答。"
    assert ledger[2]["after"]["status"] == "archived"
    audit_path = tmp_path / "memory" / "audit" / "memory_operations.jsonl"
    assert len(audit_path.read_text(encoding="utf-8").splitlines()) == 3


def test_conversation_history_paginates_without_resetting_truth(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=2,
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
    recent = memory.list_recent_turns(2)
    earlier = memory.list_recent_turns(2, before=str(recent[0]["time"]))

    assert [turn["user_message"] for turn in recent] == ["two", "three"]
    assert [turn["user_message"] for turn in earlier] == ["one"]
    assert len(memory.list_recent_turns(10)) == 3


def test_clear_conversation_history_preserves_long_term_memory(tmp_path: Path) -> None:
    store = MarkdownMemoryStore(tmp_path / "memory")
    memory = MemoryService(store=store, event_bus=EventBus(), recent_turn_limit=20)
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        character_id="default",
        session_id="session",
    )
    memory.create_memory_item(category="preference", content="喜欢安静的回答", source="test")
    memory.record_turn(context=context, user_message="one", assistant_message="一")
    memory.record_turn(context=context, user_message="two", assistant_message="二")

    cleared = memory.clear_history()

    assert cleared == 2
    assert memory.list_recent_turns(20) == []
    assert memory.history_dates() == []
    assert memory.search_history_turns("one") == []
    assert "喜欢安静的回答" in memory.build_memory_context_pack("").user_profile
    assert list(store.history_dir.glob("*.jsonl"))
    assert all(path.read_text(encoding="utf-8") == "" for path in store.history_dir.glob("*.jsonl"))


def test_conversation_history_groups_and_loads_turns_by_local_diary_date(tmp_path: Path) -> None:
    store = MarkdownMemoryStore(tmp_path / "memory")
    memory = MemoryService(store=store, event_bus=EventBus(), recent_turn_limit=20)
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        character_id="default",
        session_id="session",
    )
    local_timezone = datetime.now().astimezone().tzinfo
    assert local_timezone is not None
    store.append_history_turn(
        context=context,
        user_message="第一天",
        assistant_message="记得。",
        created_at=datetime(2026, 7, 1, 23, 30, tzinfo=local_timezone),
    )
    store.append_history_turn(
        context=context,
        user_message="第二天",
        assistant_message="新的一天。",
        created_at=datetime(2026, 7, 2, 0, 30, tzinfo=local_timezone),
    )

    assert memory.history_dates() == ["2026-07-02", "2026-07-01"]
    assert [turn["user_message"] for turn in memory.history_for_date("2026-07-01")] == ["第一天"]
    assert [turn["user_message"] for turn in memory.history_for_date("2026-07-02")] == ["第二天"]
    assert memory.history_for_date("not-a-date") == []


def test_conversation_history_uses_monotonic_turn_timestamps(tmp_path: Path, monkeypatch) -> None:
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

    history = memory.list_recent_turns(10)

    assert [turn["user_message"] for turn in history] == ["one", "two", "three"]
    assert [turn["time"] for turn in history] == sorted(turn["time"] for turn in history)


def test_context_assembler_enforces_token_budget_and_keeps_traceable_continuity(tmp_path: Path) -> None:
    from lumina_lite.companion.context_assembler import assemble_context_pack

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        character_id="default",
        session_id="session",
    )
    for index in range(10):
        memory.record_turn(
            context=context,
            user_message=f"第 {index} 轮用户消息 " + ("琥珀计划 " if index == 0 else "") + "很长的内容" * 60,
            assistant_message=f"第 {index} 轮回复 " + "持续讨论" * 60,
        )

    history = memory.list_recent_turns(20)
    relevant_history = memory.search_history_turns("琥珀计划", limit=2)
    pack = assemble_context_pack(
        memory=memory.build_memory_context_pack("继续"),
        history=history,
        relevant_history=relevant_history,
        user_message="继续我们刚才的讨论",
        system_prompt="你是夜希。",
        context_window_tokens=2_048,
        max_output_tokens=512,
    )

    assert pack.input_token_budget == 1_536
    assert pack.input_token_estimate <= pack.input_token_budget
    assert pack.conversation_messages
    assert pack.conversation_messages[-1].content.startswith("第 9 轮回复")
    assert relevant_history[0]["user_message"].startswith("第 0 轮用户消息")
    assert "turn_" in pack.continuity_context
    assert "@ 20" in pack.continuity_context

    oversized = assemble_context_pack(
        memory=memory.build_memory_context_pack(""),
        history=[],
        user_message="超长输入" * 2_000,
        system_prompt="角色设定" * 1_000,
        context_window_tokens=2_048,
        max_output_tokens=512,
    )
    assert oversized.input_token_estimate <= oversized.input_token_budget
    assert "按 token 预算截断" in oversized.user_message
    assert "按 token 预算截断" in oversized.system_prompt


def test_openai_compatible_non_role_request_does_not_inject_role_memory(monkeypatch) -> None:
    from lumina_lite.companion.context_pack import ContextMessage, ContextPack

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
            user_message="继续",
            request_purpose="memory_curator",
            system_prompt="整理给定的记忆候选。",
            user_profile_context="用户事实：\n- 用户正在打造 Lumina Lite。\n\n互动偏好：\n- 用户偏好中文、直接、温暖。\n\n长期约定：\n- 重要任务先解释边界。",
            character_profile_context="相处中逐渐形成的角色特质：\n- 遇到困难时会保持温柔但不回避问题。",
            relationship_context="用户希望夜希像长期伙伴。",
            episodes_context="检查项目 Status: ok",
            companion_state="intent: emotional_support",
            capability_boundary="默认作为普通陪伴聊天回应，不要声称已经执行本地操作。",
            continuity_context="此前在讨论同一个项目。",
            conversation_messages=(ContextMessage("user", "hi"), ContextMessage("assistant", "hello")),
        ),
    )

    payload = json.loads(captured["body"])
    assert reply == "structured reply"
    assert payload["messages"] == [
        {"role": "system", "content": "整理给定的记忆候选。"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "继续"},
    ]
    serialized = json.dumps(payload["messages"], ensure_ascii=False)
    assert "用户正在打造 Lumina Lite" not in serialized
    assert "角色成长画像" not in serialized
    assert "默认作为普通陪伴聊天回应" not in serialized
