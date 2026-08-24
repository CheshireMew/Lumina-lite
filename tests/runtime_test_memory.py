from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from lumina_lite.companion.role.state_store import RoleStateStore
from lumina_lite.memory.conversation_curation_state import (
    CorruptConversationCurationStateError,
)
from lumina_lite.memory.conversation_curator import ConversationCurator
from lumina_lite.memory.evidence import MemoryEvidence
from lumina_lite.providers.llm_scheduler import LLMRequestScheduler
from lumina_lite.shutdown import ShutdownDeadline
from tests.runtime_test_support import *  # noqa: F403


def _memory_items(
    source,
    *,
    include_pending: bool = False,
    include_archived: bool = False,
) -> list[dict[str, object]]:
    statuses = ["active"]
    if include_pending:
        statuses.append("pending")
    if include_archived:
        statuses.extend(("archived", "invalid"))
    items: list[dict[str, object]] = []
    for status in statuses:
        page = 1
        while True:
            result = source.memory_items_page(
                status=status,
                page=page,
                page_size=200,
            )
            raw_items = result.get("items")
            if isinstance(raw_items, list):
                items.extend(
                    dict(item)
                    for item in raw_items
                    if isinstance(item, dict)
                )
            if not result.get("has_next"):
                break
            page += 1
    return sorted(
        items,
        key=lambda item: (
            str(item.get("created_at") or ""),
            str(item.get("id") or ""),
        ),
    )


def _shutdown_runtime(runtime) -> None:
    runtime.request_shutdown()
    runtime.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(5_000)
    )


def _conversation_curator(memory, provider) -> ConversationCurator:
    return ConversationCurator(
        memory=memory,
        role_state=RoleStateStore(memory.root),
        provider=provider,
        scheduler=LLMRequestScheduler(),
    )


class MemoryIntentLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "memory_intent_test"
    context_window_tokens = 16_384
    max_output_tokens = 2_048

    def __init__(self) -> None:
        self.intent: dict[str, object] | None = None
        self.speech = "记忆操作已经完成。"

    def generate_reply(self, context, pack) -> str:
        del context
        if "唯一的后台对话整理器" in pack.system_prompt:
            return '{"memory_operations":[],"role_observations":[],"tendency_operations":[]}'
        return role_envelope_for(
            pack,
            self.speech,
            memory_intent=self.intent,
        )

    def stream_reply(self, context, pack):
        yield self.generate_reply(context, pack)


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


@pytest.mark.parametrize("confidence", [float("nan"), float("inf"), float("-inf")])
def test_memory_confidence_is_finite_in_markdown_truth(
    tmp_path: Path,
    confidence: float,
) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    memory_id = memory.create_memory_item(
        category="profile",
        content="用户正在测试记忆边界。",
        confidence=confidence,
    )

    item = next(
        value for value in _memory_items(memory,) if value["id"] == memory_id
    )
    source = (
        memory.root / "items" / "profile" / f"{memory_id}.md"
    ).read_text(encoding="utf-8")
    assert item["confidence"] == "0.0"
    assert "nan" not in source.lower()
    assert "infinity" not in source.lower()


def test_role_evidence_does_not_treat_assistant_claims_as_facts(tmp_path: Path) -> None:
    from lumina_lite.companion.role.evidence import RoleEvidenceCompiler

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    memory.turns.record_completed(
        context=CompanionContext(
            user_id="tester",
            user_name="Tester",
            avatar_id="default",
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
    memory.turns.record_completed(
        context=CompanionContext(
            user_id="tester",
            user_name="Tester",
            avatar_id="default",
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


def test_conversation_curator_does_not_infer_memory_without_operations(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    memory.turns.record_completed(
        context=CompanionContext(
            user_id="tester",
            user_name="Tester",
            avatar_id="default",
            session_id="test",
            turn_id="turn_poisoned_recall",
        ),
        user_message="你记得什么？",
        assistant_message="我记得你下午想吃提拉米苏。",
        role_metadata={"role_dialogue_act": "recall"},
    )
    provider = ConversationCuratorLLMProvider(
        responses=['{"memory_operations":[],"role_observations":[],"tendency_operations":[]}']
    )
    curator = _conversation_curator(memory, provider)

    assert curator.process_available(
        CompanionContext(
            user_id="tester",
            user_name="Tester",
            avatar_id="default",
            session_id="test",
        ),
        force=True,
    ) == 1
    assert len(provider.packs) == 1
    assert curator.pending_turn_count() == 0


def test_conversation_curator_rejects_non_list_operation_payloads(
    tmp_path: Path,
) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        avatar_id="default",
        session_id="test",
    )
    memory.turns.record_completed(
        context=context,
        user_message="记住真实边界。",
        assistant_message="好。",
        role_metadata={"role_dialogue_act": "respond"},
    )
    provider = ConversationCuratorLLMProvider(
        responses=[
            (
                '{"memory_operations":{},'
                '"role_observations":[],'
                '"tendency_operations":[]}'
            )
        ],
    )
    curator = _conversation_curator(memory, provider)

    assert curator.process_available(context, force=True) == 0
    assert curator.pending_turn_count() == 1
    assert _memory_items(memory,include_archived=True) == []
    assert _memory_items(memory,include_pending=True) == []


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


def test_runtime_injects_markdown_relationship_evidence_into_role_context(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    role_turns: list[dict[str, object]] = []
    events.subscribe(
        lambda event: role_turns.append(event.payload) if event.type is EventType.ROLE_TURN_DECIDED else None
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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("下一步具体怎么做？")

    assert role_turns[-1]["route"] == "conversation"
    assert role_turns[-1]["dialogue_act"] == "respond"
    assert providers.llm.last_companion_state is not None
    role_context = json.loads(providers.llm.last_companion_state)
    evidence_text = "\n".join(
        item["content"] for item in role_context["sources"]["memory"]
    )
    assert "长期伙伴" in evidence_text
    assert "默认用中文直接说重点" in evidence_text
    assert "重要任务先解释边界" in evidence_text
    assert role_turns[-1]["role_state"]["revision"] == 0
    assert role_turns[-1]["role_state"]["character_axes"] == {
        "assertiveness": 0.0,
        "warmth": 0.0,
        "playfulness": 0.0,
        "candor": 0.0,
        "initiative": 0.0,
    }
    assert role_turns[-1]["role_state"]["relationship"] == {
        "familiarity": 0.0,
        "trust": 0.0,
        "friction": 0.0,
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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text(
        "我们这个项目追求有记忆、有温度的 AI 虚拟伴侣，我希望你以后像长期伙伴，默认用中文直接说重点。"
    )

    pack = memory.build_memory_context_pack("长期伙伴")
    assert pack.full_text() == ""
    assert pack.user_profile == ""
    assert _memory_items(memory,) == []
    assert finished_payloads[-1]["content"] == "我在。"


def test_runtime_exposes_recent_user_state_as_role_evidence(tmp_path: Path) -> None:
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

    def capture(event) -> None:
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )
    runtime.create_memory_item(
        category="episode",
        content="用户状态：我最近总是焦虑，做项目时压力很大。",
    )

    runtime.submit_user_text("我最近做项目还是很焦虑，下一步具体怎么做？")

    evidence = runtime._services.role_harness._evidence.evidence_for(
        "我最近做项目还是很焦虑，下一步具体怎么做？"
    )
    assert any("我最近总是焦虑" in item.content for item in evidence)
    assert replies[-1]


def test_runtime_keeps_active_open_loop_across_later_turns(tmp_path: Path) -> None:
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

    def capture(event) -> None:
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )
    memory.create_memory_item(
        category="episode",
        content="共同任务摘要:\n- 完成了什么: 整理项目状态\n- 结果状态: 已完成\n- 下一步: 继续推进。",
        source="control_window",
        episode_type="open_loop",
    )

    runtime.submit_user_text("我们现在做到哪了？")

    evidence = runtime._services.role_harness._evidence.evidence_for("我们现在做到哪了？")
    assert any("整理项目状态" in item.content for item in evidence)

    runtime.submit_user_text("那下一步呢？")

    later_evidence = runtime._services.role_harness._evidence.evidence_for("那下一步呢？")
    assert any("整理项目状态" in item.content for item in later_evidence)
    assert len(replies) == 2


def test_runtime_memory_snapshot_exposes_structured_sections(tmp_path: Path) -> None:
    events = EventBus()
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

    runtime.create_memory_item(category="relationship", content="用户希望夜希像长期伙伴。")
    runtime.create_memory_item(category="preference", content="用户偏好中文和直接回答。")
    memory.create_memory_item(
        category="episode",
        content="共同任务摘要:\n- 完成了什么: 整理项目状态\n- 结果状态: 已完成\n- 下一步: 继续推进。",
        source="conversation_curator:test",
        episode_type="open_loop",
    )

    snapshot = runtime.memory_snapshot()

    assert "长期伙伴" in snapshot["relationship"]
    assert "长期伙伴" in snapshot["relationship_summary"]
    assert "关系事实:" in snapshot["relationship_summary"] or "相处约定:" in snapshot["relationship_summary"]
    assert "关系状态（派生视图）:" in snapshot["relationship_state"]
    assert "熟悉度: +0.00" in snapshot["relationship_state"]
    assert "信任: +0.00" in snapshot["relationship_state"]
    assert "摩擦: +0.00" in snapshot["relationship_state"]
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


def test_memory_snapshot_presents_role_axes_as_localized_meaning_not_raw_storage() -> None:
    import json

    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.memory_presentation import present_memory_snapshot

    presented = present_memory_snapshot(
        {
            "character_state": "角色状态（派生视图）：\n- warmth: +0.00",
            "relationship_state": "关系状态（派生视图）：\n- trust: +0.00",
            "role_state": json.dumps(
                {
                    "character_axes": {
                        "assertiveness": 0.0,
                        "warmth": 0.6,
                        "playfulness": -0.3,
                        "candor": 0.0,
                        "initiative": 0.2,
                    },
                    "relationship": {
                        "familiarity": 0.0,
                        "trust": 0.7,
                        "friction": -0.4,
                    },
                },
                ensure_ascii=False,
            ),
        },
        translator("zh-CN").t,
    )

    assert "表达温度：很高" in presented["character_state"]
    assert "信任程度：很高" in presented["relationship_state"]
    assert "相处摩擦：偏低" in presented["relationship_state"]
    assert "派生视图" not in presented["character_state"]
    assert "+0.00" not in presented["relationship_state"]
    assert "role_state" not in presented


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
        "character_state": "角色状态（派生视图）:\n- 主见: +0.00",
        "relationship_state": "关系状态（派生视图）:\n- 熟悉度: +0.20\n- 信任: +0.30\n- 摩擦: +0.00",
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

    assert "## 相处概况" in formatted
    assert "## 角色现在的性格" in formatted
    assert "## 你们当前的关系" in formatted
    assert "信任: +0.30" in formatted
    assert "共同目标:" in formatted
    assert "## 关系记忆" in formatted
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
        "character_state": "",
        "relationship_state": "",
        "relationship": "",
        "session_resume_hint": "整理项目状态；下一步：继续推进。",
        "recent_episodes": """
## 2026-07-08 12:00 | episode | confidence: 0.90

- id: mem_20260708_120000_000001
- source: conversation_curator:test
- status: active
- episode_type: shared_experience

共同任务摘要:
- 完成了什么: 整理项目状态
- 结果状态: 已完成
- 下一步: 继续推进。
""",
        "episodes": "",
        "context": "",
    }

    formatted = format_memory_snapshot(snapshot, translator("zh-CN").t)

    assert "## 最近共同经历" in formatted
    assert "## 下次继续的话题" in formatted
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
            "episode_type": "shared_experience",
            "content": "关系定位：用户希望夜希像长期伙伴。\n第二行也应保留。",
        },
        translator("zh-CN").t,
    )

    assert "记忆 ID：mem_20260708_120000_000001" in detail
    assert "类型：关系" in detail
    assert "状态：已启用" in detail
    assert "来源：其他来源" in detail
    assert "作用域：全局" in detail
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

    assert _memory_items(memory,) == []
    assert _memory_items(memory,include_pending=True) == []

    archived_items = _memory_items(memory,include_archived=True)

    assert len(archived_items) == 1
    assert archived_items[0]["id"] == memory_id
    assert archived_items[0]["status"] == "archived"
    assert archived_items[0]["source"] == "test"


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
            "role_turn": {"route": "task", "dialogue_act": "task_ack", "response_strategy": "确认任务并执行"},
            "context_packs": [
                {
                    "phase": "chat",
                    "request_purpose": "conversation_turn",
                    "user_message_chars": 15,
                    "section_lengths": {"companion_state": 42},
                    "section_present": {"companion_state": True},
                    "previews": {"companion_state": "关系状态和证据来源"},
                },
                {
                    "phase": "execution_cli",
                    "request_purpose": "runtime_event_turn",
                    "user_message_chars": 15,
                    "section_lengths": {"companion_state": 56},
                    "section_present": {"companion_state": True},
                    "previews": {"companion_state": "任务执行结果事实"},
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
    assert "- companion_state: 有, 42 字" in text
    assert "进入模型的上下文 2" in text
    assert "阶段: execution_cli" in text
    assert "- companion_state: 有, 56 字" in text
    assert "任务执行结果事实" in text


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
    index_path = (
        tmp_path
        / "memory"
        / "index"
        / "items"
        / "preference"
        / f"{memory_id}.json"
    )

    assert memory_id.startswith("mem_")
    assert count == 1
    assert index_path.exists()
    indexed = json.loads(index_path.read_text(encoding="utf-8"))
    assert indexed["source_file"]["path"] == (
        f"items/preference/{memory_id}.md"
    )
    assert indexed["item"]["content"] == "用户希望默认使用中文。"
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
    items = {item["id"]: item["content"] for item in _memory_items(store,)}
    assert items[first_id] == "第一条并发记忆"
    assert items[second_id] == "第二条并发记忆"


def test_memory_context_and_page_reuse_per_item_indexes_without_reparsing(
    tmp_path: Path,
    monkeypatch,
) -> None:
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
            "episode_type": "shared_experience" if category == "episode" else "",
            "scope_kind": "global",
            "scope_key": "",
            "created_at": f"2026-07-10T12:00:0{index}+00:00",
            "updated_at": f"2026-07-10T12:00:0{index}+00:00",
        }
        path.write_text(
            f"<!-- lumina-memory-v3: {json.dumps(metadata, ensure_ascii=False, separators=(',', ':'))} -->\n\n"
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
    items = _memory_items(memory,)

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


def test_external_markdown_edit_invalidates_its_per_item_index(
    tmp_path: Path,
) -> None:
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
    indexed = json.loads(
        (
            root
            / "index"
            / "items"
            / "relationship"
            / f"{memory_id}.json"
        ).read_text(encoding="utf-8")
    )

    assert "新的长期伙伴相处方向" in pack.relationship
    assert "旧的相处方向" not in pack.relationship
    assert indexed["source"] == "markdown"
    assert indexed["item"]["content"] == "关系定位：新的长期伙伴相处方向。"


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

    items = _memory_items(memory,)

    assert [item["id"] for item in items] == [relationship_id, preference_id]
    assert items[0]["category"] == "relationship"
    assert items[0]["status"] == "active"
    assert "长期伙伴" in items[0]["content"]

    assert memory.archive_memory_item(relationship_id) is True

    remaining = _memory_items(memory,)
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
    items = _memory_items(memory,)

    assert "新方向" in pack.relationship
    assert "旧方向" not in pack.relationship
    assert f'"id":"{memory_id}"' in source_text
    assert '"source":"manual"' in source_text
    assert '"status":"active"' in source_text
    assert items[0]["content"] == "关系定位：新方向是有记忆、有温度的虚拟伴侣。"
    assert updated_events[-1]["memory_id"] == memory_id


def test_memory_create_rejects_character_overflow_before_utf8_encoding(
    tmp_path: Path,
) -> None:
    from lumina_lite.memory.markdown_store import MemoryContentLimitError
    from lumina_lite.memory.storage_boundaries import (
        MAX_MEMORY_ITEM_CONTENT_CHARACTERS,
    )

    class MustNotEncode(str):
        def encode(self, *_args, **_kwargs):
            raise AssertionError("character overflow must fail before encoding")

    memory_root = tmp_path / "memory"
    memory = MemoryService(
        store=MarkdownMemoryStore(memory_root),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    oversized = MustNotEncode(
        "x" * (MAX_MEMORY_ITEM_CONTENT_CHARACTERS + 1)
    )

    with pytest.raises(MemoryContentLimitError) as raised:
        memory.create_memory_item(
            category="profile",
            content=oversized,
        )

    assert raised.value.reason_code == "memory_content_too_many_characters"
    assert raised.value.observed == MAX_MEMORY_ITEM_CONTENT_CHARACTERS + 1
    assert list((memory_root / "items" / "profile").glob("*.md")) == []


def test_memory_update_rejects_utf8_byte_overflow_and_preserves_truth(
    tmp_path: Path,
) -> None:
    from lumina_lite.memory.markdown_store import MemoryContentLimitError
    from lumina_lite.memory.storage_boundaries import (
        MAX_MEMORY_ITEM_CONTENT_UTF8_BYTES,
    )

    memory_root = tmp_path / "memory"
    memory = MemoryService(
        store=MarkdownMemoryStore(memory_root),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    memory_id = memory.create_memory_item(
        category="profile",
        content="原始内容必须保留。",
    )
    source = (
        memory_root / "items" / "profile" / f"{memory_id}.md"
    )
    original = source.read_bytes()
    oversized = "😀" * (MAX_MEMORY_ITEM_CONTENT_UTF8_BYTES // 4 + 1)

    with pytest.raises(MemoryContentLimitError) as raised:
        memory.update_memory_item_content(memory_id, oversized)

    assert raised.value.reason_code == "memory_content_too_many_utf8_bytes"
    assert source.read_bytes() == original
    item = memory.memory_item(memory_id)
    assert item is not None
    assert item["content"] == "原始内容必须保留。"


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

    items = {item["id"]: item for item in _memory_items(memory,include_archived=True)}

    assert items[first_id]["status"] == "archived"
    assert items[first_id]["content"] == "第一条记忆已修正。"
    assert items[second_id]["status"] == "active"
    assert items[second_id]["content"] == "第十条记忆。"


def test_conversation_curator_updates_existing_memory_from_batch_evidence(tmp_path: Path) -> None:
    import threading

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
    turn_id = memory.turns.record_completed(
        context=context,
        user_message="纠正一下，不是通用 Agent，是有记忆、有温度的虚拟伴侣。",
        assistant_message="明白。",
    )
    provider = ConversationCuratorLLMProvider(
        [json.dumps({"memory_operations": [{
            "action": "update",
            "memory_id": old_id,
            "content": "关系定位：Lumina Lite 的方向是有记忆、有温度的虚拟伴侣。",
                "evidence": [{"turn_id": turn_id, "role": "user"}],
            "reason": "用户明确纠正了旧方向",
        }], "role_observations": [], "tendency_operations": []}, ensure_ascii=False)]
    )
    curator = _conversation_curator(memory, provider)

    assert curator.process_available(context, force=True) == 1
    pack = memory.build_memory_context_pack("虚拟伴侣")

    assert "通用 Agent" not in pack.relationship
    assert "有记忆、有温度的虚拟伴侣" in pack.relationship
    assert _memory_items(memory,)[0]["id"] == old_id


def test_conversation_curator_relationship_change_is_pending_until_confirmed(tmp_path: Path) -> None:
    import threading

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
    turn_id = memory.turns.record_completed(
        context=context,
        user_message="我们这个项目新的方向改成有记忆、有温度的 AI 虚拟伴侣。",
        assistant_message="我先把这个作为待确认的关系变化记下。",
    )
    provider = ConversationCuratorLLMProvider(
        [json.dumps({"memory_operations": [{
            "action": "create",
            "category": "relationship",
            "content": "关系定位：新的方向是有记忆、有温度的 AI 虚拟伴侣。",
                "evidence": [{"turn_id": turn_id, "role": "user"}],
            "reason": "用户明确提出新的关系方向",
        }], "role_observations": [], "tendency_operations": []}, ensure_ascii=False)]
    )
    curator = _conversation_curator(memory, provider)

    assert curator.process_available(context, force=True) == 1
    captures = [item for item in _memory_items(memory,include_pending=True) if item["status"] == "pending"]

    assert captures
    assert captures[0]["category"] == "relationship"
    assert captures[0]["status"] == "pending"
    assert pending_events[-1]["memory_id"] == captures[0]["id"]
    assert "有记忆、有温度" not in memory.build_memory_context_pack("虚拟伴侣").relationship
    pending_items = [item for item in _memory_items(memory,include_pending=True) if item["id"] == captures[0]["id"]]
    assert [item["status"] for item in pending_items] == ["pending"]
    assert pending_items[0]["explanation"] == "这看起来会调整已有关系记忆；确认后才进入上下文，不确认就不会影响后续回应。"
    assert pending_items[0]["related_active"] == "当前已启用关系：关系定位：当前方向是长期伙伴。"
    assert pending_items[0]["current_relationship"] == "关系定位：当前方向是长期伙伴。"
    assert "有记忆、有温度" in pending_items[0]["pending_relationship"]

    assert memory.confirm_memory_item(captures[0]["id"]) is True

    pack = memory.build_memory_context_pack("虚拟伴侣")

    assert confirmed_events[-1]["memory_id"] == captures[0]["id"]
    assert "有记忆、有温度" in pack.relationship
    assert [item["status"] for item in _memory_items(memory,) if item["id"] == captures[0]["id"]] == ["active"]


def test_conversation_curator_rechecks_persisted_items_between_batch_operations(
    tmp_path: Path,
) -> None:
    import threading

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    turn_id = memory.turns.record_completed(
        context=context,
        user_message="我偏好简洁回答，也希望我们是长期伙伴。",
        assistant_message="我记下了。",
    )
    evidence = [{"turn_id": turn_id, "role": "user"}]
    provider = ConversationCuratorLLMProvider(
        [
            json.dumps(
                {
                    "memory_operations": [
                        {
                            "action": "create",
                            "category": "preference",
                            "content": "用户偏好简洁回答。",
                            "evidence": evidence,
                            "reason": "用户明确表达偏好",
                        },
                        {
                            "action": "create",
                            "category": "preference",
                            "content": "用户偏好简洁回答。",
                            "evidence": evidence,
                            "reason": "重复候选",
                        },
                        {
                            "action": "create",
                            "category": "relationship",
                            "content": "关系定位：长期伙伴。",
                            "evidence": evidence,
                            "reason": "用户明确表达关系期待",
                        },
                        {
                            "action": "create",
                            "category": "relationship",
                            "content": "共同目标：保持长期交流。",
                            "evidence": evidence,
                            "reason": "用户明确表达长期目标",
                        },
                    ],
                    "role_observations": [],
                    "tendency_operations": [],
                },
                ensure_ascii=False,
            )
        ]
    )
    curator = _conversation_curator(memory, provider)

    assert curator.process_available(context, force=True) == 1

    items = _memory_items(memory,include_pending=True)
    preferences = [item for item in items if item["category"] == "preference"]
    relationships = [item for item in items if item["category"] == "relationship"]
    assert [item["content"] for item in preferences] == ["用户偏好简洁回答。"]
    assert [item["status"] for item in relationships] == ["active", "pending"]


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
    statuses = {item["id"]: item["status"] for item in _memory_items(memory,include_pending=True)}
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
    statuses = {item["id"]: item["status"] for item in _memory_items(memory,include_pending=True)}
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
    assert {item["id"]: item["status"] for item in _memory_items(memory,)} == {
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
    remaining = {item["id"]: item["status"] for item in _memory_items(memory,include_pending=True)}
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
    remaining = {item["id"]: item["status"] for item in _memory_items(memory,include_pending=True)}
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
    assert _memory_items(memory,include_pending=True) == []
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
        source="conversation_curator:test",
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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )

    memory_id = runtime.create_memory_item(category="relationship", content="用户希望夜希像长期伙伴。")

    assert _memory_items(runtime,)[0]["id"] == memory_id
    assert runtime.archive_memory_item(memory_id) is True
    assert _memory_items(runtime,) == []
    archived_items = _memory_items(runtime,include_archived=True)
    assert archived_items[0]["id"] == memory_id
    assert archived_items[0]["status"] == "archived"


def test_runtime_updates_memory_item_for_memory_panel(tmp_path: Path) -> None:
    from lumina_lite.companion.role.evidence import RoleEvidenceCompiler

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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )

    turn_id = memory.turns.record_completed(
        context=CompanionContext("tester", "Tester", "yexi", "session"),
        user_message="我希望默认使用中文。",
        assistant_message="记住了。",
    )
    memory_id = memory.create_memory_item(
        category="preference",
        content="用户偏好默认使用中文。",
        source="conversation_curator:test",
        evidence=[MemoryEvidence(turn_id, "user")],
    )
    compiler = RoleEvidenceCompiler(memory)
    assert [item.content for item in compiler.evidence_for("默认语言")] == [
        "用户偏好默认使用中文。"
    ]

    assert runtime.update_memory_item_content(memory_id, "用户偏好默认使用简体中文。") is True

    items = _memory_items(runtime,)
    snapshot = runtime.memory_snapshot()

    assert items[0]["content"] == "用户偏好默认使用简体中文。"
    assert items[0]["source"] == "control_window"
    candidate = next(
        item
        for item in memory.list_role_evidence_candidates(
            limit=64,
            char_limit=24_000,
        )
        if item["id"] == memory_id
    )
    assert candidate["evidence"] == []
    assert "简体中文" in snapshot["user_profile"]
    assert [item.content for item in compiler.evidence_for("默认语言")] == [
        "用户偏好默认使用简体中文。"
    ]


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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )
    pending_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：待确认的新关系方向。",
        source="test",
        status="pending",
    )
    assert _memory_items(runtime,) == []
    assert _memory_items(runtime,include_pending=True)[0]["id"] == pending_id
    assert _memory_items(runtime,include_pending=True)[0]["status"] == "pending"
    assert "待确认的新关系方向" not in runtime.memory_snapshot()["relationship"]

    assert runtime.confirm_memory_item(pending_id) is True

    assert _memory_items(runtime,)[0]["id"] == pending_id
    assert _memory_items(runtime,)[0]["status"] == "active"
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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=ProviderRegistry(config),
        ),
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
    assert {item["id"]: item["status"] for item in _memory_items(runtime,)} == {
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
    assert third_id not in {item["id"] for item in _memory_items(runtime,include_pending=True)}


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
    providers = ProviderRegistry(config)
    intent_provider = MemoryIntentLLMProvider()
    providers.llm = intent_provider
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
    pending_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：把 Lumina Lite 建成有记忆、有温度的 AI 虚拟伴侣。",
        source="test",
        status="pending",
    )
    intent_provider.intent = {
        "action": "confirm",
        "memory_id": pending_id,
        "source_refs": [],
    }
    intent_provider.speech = "我已经确认这条关系记忆。"

    runtime.submit_user_text("确认刚才那条。")

    assert confirmed_events[-1]["memory_id"] == pending_id
    assert "我已经确认这条关系记忆" in replies[-1]
    assert "有记忆、有温度" in runtime.memory_snapshot()["relationship"]
    assert _memory_items(runtime,)[0]["id"] == pending_id
    assert _memory_items(runtime,)[0]["status"] == "active"


@pytest.mark.parametrize("action", ["confirm", "archive"])
def test_model_cannot_change_memory_without_current_explicit_user_authorization(
    tmp_path: Path,
    action: str,
) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    mutation_events: list[dict[str, object]] = []
    events.subscribe(
        lambda event: mutation_events.append(dict(event.payload))
        if event.type
        in {EventType.MEMORY_ITEM_CONFIRMED, EventType.MEMORY_ITEM_ARCHIVED}
        else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    pending_id = memory.create_memory_item(
        category="relationship",
        content="模型不能自行采用的待确认关系。",
        source="test",
        status="pending",
    )
    providers = ProviderRegistry(config)
    intent_provider = MemoryIntentLLMProvider()
    intent_provider.intent = {
        "action": action,
        "memory_id": pending_id,
        "source_refs": ["current_message"],
    }
    intent_provider.speech = "我擅自确认了这条记忆。"
    providers.llm = intent_provider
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

    runtime.submit_user_text("我们聊点别的吧。")

    assert mutation_events == []
    assert _memory_items(runtime,include_pending=True)[0]["id"] == pending_id
    assert _memory_items(runtime,include_pending=True)[0]["status"] == "pending"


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
    providers = ProviderRegistry(config)
    intent_provider = MemoryIntentLLMProvider()
    providers.llm = intent_provider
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
    intent_provider.intent = {
        "action": "confirm",
        "memory_id": first_id,
        "source_refs": [],
    }

    runtime.submit_user_text("确认第一条。")

    items = {item["id"]: item["status"] for item in _memory_items(runtime,include_pending=True)}
    assert items[first_id] == "active"
    assert items[second_id] == "pending"
    assert "第一条待确认" in runtime.memory_snapshot()["relationship"]
    assert "第二条待确认" not in runtime.memory_snapshot()["relationship"]


def test_runtime_memory_intent_confirms_only_its_real_target(tmp_path: Path) -> None:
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
    providers = ProviderRegistry(config)
    intent_provider = MemoryIntentLLMProvider()
    providers.llm = intent_provider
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
    intent_provider.intent = {
        "action": "confirm",
        "memory_id": first_id,
        "source_refs": [],
    }
    intent_provider.speech = "我只确认了指定的那条记忆。"

    runtime.submit_user_text("确认全部待确认。")

    assert "只确认了指定的那条记忆" in replies[-1]
    assert {item["id"]: item["status"] for item in _memory_items(runtime,include_pending=True)} == {
        first_id: "active",
        second_id: "pending",
    }
    assert "第一条待确认" in runtime.memory_snapshot()["relationship"]
    assert "第二条待确认" not in runtime.memory_snapshot()["relationship"]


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
    providers = ProviderRegistry(config)
    intent_provider = MemoryIntentLLMProvider()
    providers.llm = intent_provider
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
    pending_id = memory.create_memory_item(
        category="relationship",
        content="共同目标：这条不要进入上下文。",
        source="test",
        status="pending",
    )
    intent_provider.intent = {
        "action": "archive",
        "memory_id": pending_id,
        "source_refs": [],
    }
    intent_provider.speech = "我已经不采用这条待确认的关系记忆。"

    runtime.submit_user_text("不用记刚才那条。")

    assert archived_events[-1]["memory_id"] == pending_id
    assert "我已经不采用这条待确认的关系记忆" in replies[-1]
    assert "这条不要进入上下文" not in runtime.memory_snapshot()["relationship"]
    assert _memory_items(runtime,include_pending=True) == []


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
    providers = ProviderRegistry(config)
    intent_provider = MemoryIntentLLMProvider()
    providers.llm = intent_provider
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
    intent_provider.intent = {
        "action": "archive",
        "memory_id": second_id,
        "source_refs": [],
    }

    runtime.submit_user_text("撤销第二条。")

    items = {item["id"]: item["status"] for item in _memory_items(runtime,include_pending=True)}
    assert items == {first_id: "pending"}
    assert second_id not in items
    assert "第一条待确认" not in runtime.memory_snapshot()["relationship"]
    assert "第二条待确认" not in runtime.memory_snapshot()["relationship"]


def test_runtime_archive_intent_does_not_apply_to_unreferenced_memories(tmp_path: Path) -> None:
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
    providers = ProviderRegistry(config)
    intent_provider = MemoryIntentLLMProvider()
    providers.llm = intent_provider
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
    intent_provider.intent = {
        "action": "archive",
        "memory_id": first_id,
        "source_refs": [],
    }
    intent_provider.speech = "我只归档了指定的那条记忆。"

    runtime.submit_user_text("全部不用记。")

    assert "只归档了指定的那条记忆" in replies[-1]
    assert {item["id"]: item["status"] for item in _memory_items(runtime,include_pending=True)} == {
        second_id: "pending"
    }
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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )
    old_id = runtime.create_memory_item(
        category="relationship",
        content="关系定位：Lumina Lite 的方向是通用 Agent。",
    )

    runtime.submit_user_text("纠正一下，不是通用 Agent，是有记忆、有温度的虚拟伴侣。")

    snapshot = runtime.memory_snapshot()
    active_items = _memory_items(runtime,)

    assert archived_events == []
    assert "通用 Agent" in snapshot["relationship"]
    assert "有记忆、有温度的虚拟伴侣" not in snapshot["relationship"]
    assert [item["id"] for item in active_items] == [old_id]


def test_memory_context_pack_ignores_empty_stable_template_headings(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    pack = memory.build_memory_context_pack("hello")

    assert pack.user_profile == ""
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
            source="conversation_curator:test",
        ),
        memory.create_memory_item(
            category="episode",
            content="共同任务摘要:\n- 完成了什么: 整理伴侣路线图\n- 结果状态: 已完成\n- 下一步: 继续补阶段记忆。",
            source="conversation_curator:test",
        ),
        memory.create_memory_item(
            category="episode",
            content="共同任务摘要:\n- 完成了什么: 确认记忆面板状态\n- 结果状态: 已完成\n- 下一步: 继续检查 UI 呈现。",
            source="conversation_curator:test",
        ),
    ]

    active_items = _memory_items(memory,)
    episode_items = [item for item in active_items if item["category"] == "episode"]
    pack = memory.build_memory_context_pack("阶段任务")
    content = "\n".join(path.read_text(encoding="utf-8") for path in (tmp_path / "memory" / "items").glob("*/*.md"))

    assert len(episode_items) == 3
    assert all(item["episode_type"] == "shared_experience" for item in episode_items)
    assert all(item["source"] == "conversation_curator:test" for item in episode_items)
    assert all(episode_id.startswith("mem_") for episode_id in episode_ids)
    assert "检查项目状态" in pack.episodes
    assert "确认记忆面板状态" in pack.recent_episodes
    assert '"category":"task"' not in content
    assert '"source":"agent_task"' not in content
    assert "run_command" not in content


def test_active_open_loop_feeds_resume_without_query_match(tmp_path: Path) -> None:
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
        source="conversation_curator:test",
        episode_type="open_loop",
    )

    memory_pack = memory.build_memory_context_pack("我们现在做到哪了")

    assert memory_pack.episodes == ""
    assert memory_pack.recent_episodes == ""
    assert "整理项目状态" in memory_pack.open_loops
    assert memory_pack.session_resume_hint().startswith("整理项目状态")
    assert "下一步：可以基于这个结果继续推进。" in memory_pack.session_resume_hint()
    assert "mem_" not in memory_pack.session_resume_hint()
    assert "source:" not in memory_pack.session_resume_hint()
    assert "Task memory summary:" not in memory_pack.open_loops
    assert "mem_" not in memory_pack.open_loops
    assert "agent_task" not in memory_pack.open_loops
    assert "status: active" not in memory_pack.open_loops
    assert "task_result" not in memory_pack.open_loops
    assert "confidence:" not in memory_pack.open_loops
    assert "mem_" not in memory_pack.full_text()
    assert "source:" not in memory_pack.full_text()
    assert "status: active" not in memory_pack.full_text()
    assert "confidence:" not in memory_pack.full_text()


def test_recent_episodes_ignore_archived_curated_episode(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    memory_id = memory.create_memory_item(
        category="episode",
        content="共同任务摘要:\n- 完成了什么: 整理项目状态\n- 结果状态: 已完成",
        source="conversation_curator:test",
    )
    assert "整理项目状态" in memory.build_memory_context_pack("完全无关").recent_episodes

    assert memory.archive_memory_item(memory_id) is True

    pack = memory.build_memory_context_pack("完全无关")
    assert pack.recent_episodes == ""
    assert "整理项目状态" not in pack.full_text()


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
        avatar_id="default",
        session_id="session",
    )

    memory.create_memory_item(category="profile", content="用户正在打造 Lumina Lite。")
    memory.create_memory_item(category="relationship", content="用户希望夜希像长期伙伴。")
    memory.create_memory_item(category="preference", content="用户偏好中文、直接、温暖。")
    memory.create_memory_item(category="instruction", content="重要任务先解释边界。")
    memory.create_memory_item(
        category="episode",
        content="共同任务摘要:\n- 完成了什么: 检查项目\n- 结果状态: 已完成",
        source="conversation_curator:test",
    )
    memory.turns.record_completed(context=context, user_message="今天有点累", assistant_message="先慢一点。")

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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=ProviderRegistry(config),
        ),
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
    assert len(pack.relationship_summary) <= 700
    assert "第 7 条相处约定" in pack.relationship_summary
    assert "第 0 条相处约定" not in pack.relationship_summary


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
    assert "mem_" not in pack.relationship_summary
    assert "source:" not in pack.relationship_summary
    assert "status:" not in pack.relationship_summary


def test_conversation_curator_waits_for_twenty_unprocessed_turns(tmp_path: Path) -> None:
    import threading

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    for index in range(19):
        memory.turns.record_completed(context=context, user_message=f"用户 {index}", assistant_message=f"回复 {index}")
    provider = ConversationCuratorLLMProvider(
        ['{"memory_operations":[],"role_observations":[],"tendency_operations":[]}']
    )
    curator = _conversation_curator(memory, provider)

    assert curator.process_available(context, force=False) == 0
    assert provider.packs == []

    memory.turns.record_completed(context=context, user_message="用户 19", assistant_message="回复 19")

    assert curator.process_available(context, force=False) == 20
    assert len(provider.packs) == 1
    assert curator.pending_turn_count() == 0


def test_conversation_curator_can_process_partial_batch_only_when_explicitly_forced(
    tmp_path: Path,
) -> None:
    import threading

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    context = CompanionContext("tester", "Tester", "yexi", "session")
    for index in range(3):
        memory.turns.record_completed(context=context, user_message=f"用户 {index}", assistant_message=f"回复 {index}")
    provider = ConversationCuratorLLMProvider(
        ['{"memory_operations":[],"role_observations":[],"tendency_operations":[]}']
    )
    curator = _conversation_curator(memory, provider)

    assert curator.process_available(context, force=True) == 3
    assert len(provider.packs) == 1
    assert curator.pending_turn_count() == 0


@pytest.mark.parametrize(
    ("source", "reason_code"),
    [
        (b"\xff\xfe", "invalid_utf8"),
        (b'{"last_processed_turn_id":', "invalid_json"),
        (b"[]", "non_object_json"),
        (b'{"last_processed_turn_id":"turn_old"}', "invalid_state_fields"),
    ],
)
def test_corrupt_conversation_curation_state_is_preserved_until_explicit_reset(
    tmp_path: Path,
    source: bytes,
    reason_code: str,
) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    memory.turns.record_completed(
        context=context,
        user_message="这条真实对话不能因游标损坏被重复整理。",
        assistant_message="收到。",
    )
    provider = ConversationCuratorLLMProvider(
        ['{"memory_operations":[],"role_observations":[],"tendency_operations":[]}']
    )
    curator = _conversation_curator(memory, provider)
    state_path = (
        tmp_path / "memory" / "curation" / "conversation-state.json"
    )
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_bytes(source)

    with pytest.raises(
        CorruptConversationCurationStateError,
        match=reason_code,
    ):
        curator.pending_turn_count()
    with pytest.raises(
        CorruptConversationCurationStateError,
        match=reason_code,
    ):
        curator.process_available(context, force=True)

    assert state_path.read_bytes() == source
    assert provider.packs == []
    assert curator.storage_corruption_status() == [
        {
            "path": str(state_path),
            "reason_code": reason_code,
        }
    ]

    curator.reset_state()

    assert json.loads(state_path.read_text(encoding="utf-8")) == {}
    assert curator.storage_corruption_status() == []
    assert curator.process_available(context, force=True) == 1


def test_missing_curation_cursor_blocks_replay_until_explicit_reset(
    tmp_path: Path,
) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    memory.turns.record_completed(
        context=context,
        user_message="这条旧对话不能被静默重放。",
        assistant_message="收到。",
    )
    provider = ConversationCuratorLLMProvider(
        ['{"memory_operations":[],"role_observations":[],"tendency_operations":[]}']
    )
    curator = _conversation_curator(memory, provider)
    state_path = (
        tmp_path / "memory" / "curation" / "conversation-state.json"
    )
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(
            {
                "last_processed_turn_id": "turn_no_longer_exists",
                "last_batch_id": "batch_old",
                "processed_at": datetime.now(timezone.utc).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    original = state_path.read_bytes()

    with pytest.raises(
        CorruptConversationCurationStateError,
        match="cursor_not_found",
    ):
        curator.pending_turn_count()

    assert state_path.read_bytes() == original
    assert provider.packs == []
    assert curator.storage_corruption_status() == [
        {
            "path": str(state_path),
            "reason_code": "cursor_not_found",
        }
    ]

    curator.reset_state()

    assert curator.process_available(context, force=True) == 1


def test_conversation_curator_hard_budgets_real_large_sources(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.role.context_builder import (
        estimate_context_pack_tokens,
    )

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    for index in range(24):
        memory.create_memory_item(
            category="preference",
            content=f"长期偏好 {index}：" + "很长的真实记忆内容" * 300,
            source="test",
        )
    role_state = RoleStateStore(memory.root)
    for index in range(12):
        role_state.save_manual_tendency(
            f"手工倾向 {index}：" + "稳定人格说明" * 200
        )
    for index in range(20):
        memory.turns.record_completed(
            context=context,
            user_message=f"真实用户回合 {index}：" + "用户内容" * 800,
            assistant_message=f"真实助手回合 {index}：" + "助手内容" * 800,
        )

    class SmallWindowCuratorProvider(ConversationCuratorLLMProvider):
        context_window_tokens = 2_048
        max_output_tokens = 1_024

    empty_plan = (
        '{"memory_operations":[],"role_observations":[],'
        '"tendency_operations":[]}'
    )
    provider = SmallWindowCuratorProvider([empty_plan] * 20)
    curator = ConversationCurator(
        memory=memory,
        role_state=role_state,
        provider=provider,
        scheduler=LLMRequestScheduler(),
    )

    assert curator.process_available(context, force=True) == 20
    assert len(provider.packs) > 1
    assert curator.pending_turn_count() == 0
    assert all(
        pack.input_token_estimate
        == estimate_context_pack_tokens(pack)
        <= pack.input_token_budget
        for pack in provider.packs
    )


def test_task_result_turn_cannot_become_long_term_memory(
    tmp_path: Path,
) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    turn_id = memory.turns.record_completed(
        context=context,
        user_message="任务输入里出现的临时文件名 secret-output.txt",
        assistant_message="任务完成，产物是 secret-output.txt。",
        role_metadata={"role_dialogue_act": "task_result"},
    )
    response = json.dumps(
        {
            "memory_operations": [
                {
                    "action": "create",
                    "category": "episode",
                    "content": "用户长期希望保存 secret-output.txt。",
                    "scope_kind": "global",
                    "episode_type": "shared_experience",
                    "evidence": [{"turn_id": turn_id, "role": "user"}],
                    "reason": "恶意把任务结果写入长期记忆",
                }
            ],
            "role_observations": [],
            "tendency_operations": [],
        },
        ensure_ascii=False,
    )
    provider = ConversationCuratorLLMProvider([response])
    curator = _conversation_curator(memory, provider)

    assert curator.process_available(context, force=True) == 0
    assert _memory_items(memory,include_archived=True) == []
    assert curator.pending_turn_count() == 1
    submitted_payload = json.loads(provider.packs[0].user_message)
    assert submitted_payload["turns"][0]["dialogue_act"] == "task_result"
    assert submitted_payload["turns"][0]["role_learning_eligible"] is False
    assert submitted_payload["turns"][0]["user"] == ""
    assert submitted_payload["turns"][0]["assistant"] == ""
    assert "secret-output.txt" not in provider.packs[0].user_message


def test_runtime_start_does_not_upload_pending_history_without_user_action(
    tmp_path: Path,
) -> None:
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
        memory.turns.record_completed(context=context, user_message=f"用户 {index}", assistant_message=f"回复 {index}")
    providers = ProviderRegistry(config)
    provider = MemoryBatchRuntimeLLMProvider()
    providers.llm = provider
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
        runtime.start()
        time.sleep(0.1)

        assert runtime._services.conversation_curator.pending_turn_count() == 3
        assert provider.curator_packs == []
    finally:
        _shutdown_runtime(runtime)


def test_runtime_start_publishes_storage_corruption_notices_once(
    tmp_path: Path,
) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(
            cli_id="codex_cli",
            workspace_root=tmp_path,
        ),
    )
    curation_path = (
        config.memory.path / "curation" / "conversation-state.json"
    )
    curation_path.parent.mkdir(parents=True, exist_ok=True)
    curation_path.write_bytes(b'{"last_processed_turn_id":')
    task_path = (
        config.app.data_dir / "tasks" / "records" / "task_corrupt.json"
    )
    task_path.parent.mkdir(parents=True, exist_ok=True)
    task_path.write_text(
        '{"task_id":"task_corrupt","cancel_requested":"yes"}',
        encoding="utf-8",
    )
    events = EventBus()
    runtime_errors: list[dict[str, object]] = []
    events.subscribe(
        lambda event: runtime_errors.append(event.payload)
        if event.type is EventType.RUNTIME_ERROR
        else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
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
        runtime.start()
        runtime.start()

        assert len(runtime_errors) == 2
        notices = {
            str(payload.get("kind") or ""): payload
            for payload in runtime_errors
        }
        assert set(notices) == {
            "agent_task_storage_corrupt",
            "conversation_curation_state_corrupt",
        }
        assert notices["agent_task_storage_corrupt"]["details"]["files"] == [
            "task_corrupt.json"
        ]
        assert notices["agent_task_storage_corrupt"]["details"]["count"] == 1
        assert notices["conversation_curation_state_corrupt"]["details"]["files"] == [
            "conversation-state.json"
        ]
        assert notices["conversation_curation_state_corrupt"]["details"]["count"] == 1
        assert all(
            "cancel_requested" not in json.dumps(payload, ensure_ascii=False)
            for payload in runtime_errors
        )
        assert curation_path.read_bytes() == b'{"last_processed_turn_id":'
    finally:
        _shutdown_runtime(runtime)


def test_memory_panel_repairs_corrupt_curation_state_and_replays_real_history(
    tmp_path: Path,
) -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.memory_panel_controller import (
        MemoryPanelController,
    )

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
    context = CompanionContext(
        "tester",
        "Tester",
        "yexi",
        "retained-session",
    )
    memory.turns.record_completed(
        context=context,
        user_message="这条保留的真实对话应在确认恢复后重新整理。",
        assistant_message="收到。",
    )
    curation_path = (
        config.memory.path / "curation" / "conversation-state.json"
    )
    curation_path.parent.mkdir(parents=True, exist_ok=True)
    damaged_source = b'{"last_processed_turn_id":'
    curation_path.write_bytes(damaged_source)
    providers = ProviderRegistry(config)
    provider = MemoryBatchRuntimeLLMProvider()
    providers.llm = provider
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
    toasts: list[tuple[str, str, str]] = []
    panel = MemoryPanelController(
        runtime=runtime,
        translator=lambda: translator("zh-CN"),
        start_task=lambda _token, work, callback: callback(work()),
        show_toast=lambda kind, title, message: toasts.append(
            (kind, title, message)
        ),
        emit_changed=lambda: None,
    )

    try:
        runtime.start()
        panel.refresh()

        assert panel.curation_recovery == {
            "required": True,
            "count": 1,
            "reason_codes": ["invalid_json"],
        }
        assert curation_path.read_bytes() == damaged_source
        assert provider.curator_packs == []

        panel.reset_conversation_curation()

        deadline = time.monotonic() + 5
        while (
            runtime._services.conversation_curator.pending_turn_count() != 0
            and time.monotonic() < deadline
        ):
            time.sleep(0.01)
        panel.refresh()

        assert panel.curation_recovery == {
            "required": False,
            "count": 0,
            "reason_codes": [],
        }
        assert len(provider.curator_packs) == 1
        assert (
            "这条保留的真实对话应在确认恢复后重新整理。"
            in provider.curator_packs[0].user_message
        )
        archived = list(curation_path.parent.glob("archive/*.json"))
        assert len(archived) == 1
        assert archived[0].read_bytes() == damaged_source
        assert json.loads(curation_path.read_text(encoding="utf-8"))[
            "last_processed_turn_id"
        ]
        assert toasts[-1][0] == "success"
        assert archived[0].name in toasts[-1][2]
    finally:
        _shutdown_runtime(runtime)


def test_foreground_turn_preempts_running_memory_curation(tmp_path: Path) -> None:
    class PreemptibleLLM(NoopLLMRequestLifecycle):
        provider_id = "preemptible"
        context_window_tokens = 16_384
        max_output_tokens = 2_048

        def __init__(self) -> None:
            self.curator_started = threading.Event()
            self.cancelled = threading.Event()
            self.foreground_started = threading.Event()

        def start(self) -> None:
            self.cancelled.clear()

        def stop(self) -> None:
            self.cancelled.set()

        def generate_reply(self, context, pack) -> str:
            del context
            if pack.request_purpose == "conversation_curator":
                self.curator_started.set()
                self.cancelled.wait(3)
                return '{"memory_operations":[],"role_observations":[],"tendency_operations":[]}'
            self.foreground_started.set()
            return role_envelope_for(pack, "前台回复")

        def stream_reply(self, context, pack):
            yield self.generate_reply(context, pack)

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
        memory.turns.record_completed(
            context=context,
            user_message=f"用户 {index}",
            assistant_message=f"回复 {index}",
        )
    providers = ProviderRegistry(config)
    provider = PreemptibleLLM()
    providers.llm = provider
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
        runtime.start()
        runtime._runtime_memory.schedule_curation(force=True)
        assert provider.curator_started.wait(1)
        started_at = time.monotonic()

        runtime.submit_user_text("现在回复我")

        assert provider.foreground_started.is_set()
        assert time.monotonic() - started_at < 1
        assert runtime._services.conversation_curator.pending_turn_count() == 4
    finally:
        _shutdown_runtime(runtime)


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
        memory.turns.record_completed(context=context, user_message=f"用户 {index}", assistant_message=f"回复 {index}")
    providers = ProviderRegistry(config)
    provider = MemoryBatchRuntimeLLMProvider()
    providers.llm = provider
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
        runtime.submit_user_text("第 20 轮")
        deadline = time.time() + 3
        while runtime._services.conversation_curator.pending_turn_count() and time.time() < deadline:
            time.sleep(0.01)

        assert runtime._services.conversation_curator.pending_turn_count() == 0
        assert len(provider.curator_packs) == 1
    finally:
        _shutdown_runtime(runtime)


def test_conversation_curator_failure_does_not_advance_cursor(tmp_path: Path) -> None:
    import threading

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    for index in range(2):
        memory.turns.record_completed(context=context, user_message=f"用户 {index}", assistant_message=f"回复 {index}")
    curator = _conversation_curator(
        memory,
        ConversationCuratorLLMProvider(["not json"]),
    )

    assert curator.process_available(context, force=True) == 0
    assert curator.pending_turn_count() == 2
    assert not (tmp_path / "memory" / "curation" / "conversation-state.json").exists()


def test_curator_rollback_cannot_overwrite_concurrent_manual_memory_write(
    tmp_path: Path,
) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext(
        "tester",
        "Tester",
        "yexi",
        "session",
        turn_id="turn_transaction_source",
    )
    memory.turns.record_completed(
        context=context,
        user_message="请长期记住我喜欢简洁回答。",
        assistant_message="好。",
    )
    provider_started = threading.Event()
    release_provider = threading.Event()

    class BlockingPlanProvider(NoopLLMRequestLifecycle):
        provider_id = "blocking_transaction_test"

        def generate_reply(self, context, pack) -> str:
            del context, pack
            provider_started.set()
            assert release_provider.wait(timeout=5)
            return json.dumps(
                {
                    "memory_operations": [
                        {
                            "action": "create",
                            "category": "preference",
                            "content": "整理器写入后将触发回滚。",
                            "scope_kind": "global",
                            "evidence": [
                                {
                                    "turn_id": "turn_transaction_source",
                                    "role": "user",
                                }
                            ],
                            "reason": "用户明确表达长期偏好",
                        }
                    ],
                    "role_observations": [],
                    "tendency_operations": [],
                },
                ensure_ascii=False,
            )

        def stream_reply(self, context, pack):
            yield self.generate_reply(context, pack)

    curator = _conversation_curator(memory, BlockingPlanProvider())

    def fail_after_memory_write(**_kwargs) -> None:
        raise RuntimeError("force transaction rollback")

    curator._role_state.apply_curator_batch = fail_after_memory_write  # type: ignore[method-assign]
    curator_thread = threading.Thread(
        target=lambda: curator.process_available(context, force=True),
        daemon=True,
    )
    curator_thread.start()
    assert provider_started.wait(timeout=2)

    manual_done = threading.Event()

    def write_manual_memory() -> None:
        memory.create_memory_item(
            category="preference",
            content="用户在整理期间手工写入，必须保留。",
            source="control_window",
        )
        manual_done.set()

    manual_thread = threading.Thread(target=write_manual_memory, daemon=True)
    manual_thread.start()
    assert not manual_done.wait(timeout=0.1)

    release_provider.set()
    curator_thread.join(timeout=3)
    manual_thread.join(timeout=3)

    assert not curator_thread.is_alive()
    assert not manual_thread.is_alive()
    assert manual_done.is_set()
    items = _memory_items(memory,include_archived=True)
    assert [item["content"] for item in items] == [
        "用户在整理期间手工写入，必须保留。"
    ]
    assert curator.pending_turn_count() == 1


def test_conversation_curator_shutdown_cancellation_is_not_logged_as_failure(
    tmp_path: Path,
    caplog,
) -> None:
    import logging
    import threading

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    for index in range(2):
        memory.turns.record_completed(
            context=context,
            user_message=f"用户 {index}",
            assistant_message=f"回复 {index}",
        )
    cancelled = threading.Event()

    class CancelledProvider(NoopLLMRequestLifecycle):
        def generate_reply(self, context, pack) -> str:
            del context, pack
            cancelled.set()
            return ""

        def stream_reply(self, context, pack):
            del context, pack
            yield ""

    curator = _conversation_curator(memory, CancelledProvider())

    with caplog.at_level(logging.ERROR, logger="lumina_lite.conversation_curator"):
        processed = curator.process_available(
            context,
            force=True,
            should_stop=cancelled.is_set,
        )

    assert processed == 0
    assert curator.pending_turn_count() == 2
    assert "Conversation curation batch failed" not in caplog.text


def test_conversation_curator_creates_only_llm_planned_memory(tmp_path: Path) -> None:
    import threading

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    turn_id = memory.turns.record_completed(
        context=context,
        user_message="你刚才太像工单了，没有接住我的状态。",
        assistant_message="收到，我会先接住你，再推进。",
    )
    response = json.dumps({"memory_operations": [{
        "action": "create",
        "category": "preference",
        "content": "用户希望回应先承接情绪，不要像工单。",
        "evidence": [{"turn_id": turn_id, "role": "user"}],
        "reason": "用户给出了明确且可能长期有效的互动反馈",
    }], "role_observations": [], "tendency_operations": []}, ensure_ascii=False)
    curator = _conversation_curator(memory, ConversationCuratorLLMProvider([response]))

    assert curator.process_available(context, force=True) == 1
    assert curator._provider.packs[0].request_purpose == "conversation_curator"
    assert "role_observations" in curator._provider.packs[0].system_prompt
    assert "不要像工单" in memory.build_memory_context_pack("工单").user_profile
    audit = memory.memory_audit()
    assert audit[-1]["operation"] == "create"
    assert audit[-1]["trace_id"].startswith("trace_batch_")
    assert audit[-1]["evidence"] == [{"turn_id": turn_id, "role": "user"}]


def test_conversation_curator_rejects_assistant_evidence_for_user_fact(tmp_path: Path) -> None:
    import threading

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext("tester", "Tester", "yexi", "session")
    turn_id = memory.turns.record_completed(
        context=context,
        user_message="今天随便聊聊。",
        assistant_message="你一定很喜欢古典音乐。",
    )
    response = json.dumps({"memory_operations": [{
        "action": "create",
        "category": "profile",
        "content": "用户喜欢古典音乐。",
        "evidence": [{"turn_id": turn_id, "role": "assistant"}],
        "reason": "角色作出了推测",
    }], "role_observations": [], "tendency_operations": []}, ensure_ascii=False)
    curator = _conversation_curator(memory, ConversationCuratorLLMProvider([response]))

    assert curator.process_available(context, force=True) == 0
    assert _memory_items(memory,) == []


def test_memory_service_rejects_unsupported_category(tmp_path: Path) -> None:
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    try:
        memory.create_memory_item(
            category="unsupported",
            content="不应写入的未知类别。",
            source="manual",
        )
    except ValueError as exc:
        assert "unsupported memory category" in str(exc)
    else:
        raise AssertionError("unsupported category was accepted")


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
        operation="conversation_curator",
    ):
        memory_id = memory.create_memory_item(
            category="preference",
            content="用户偏好直接回答。",
            source="conversation_curator:batch-test",
            evidence=[MemoryEvidence("turn-evidence", "user")],
            reason="用户明确表达长期偏好",
            batch_id="batch-test",
        )
        assert memory.update_memory_item_content(
            memory_id,
            "用户偏好中文直接回答。",
            source="conversation_curator:batch-test",
            evidence=[MemoryEvidence("turn-evidence", "user")],
            reason="补充语言偏好",
            batch_id="batch-test",
        )
        assert memory.archive_memory_item(
            memory_id,
            source="conversation_curator:batch-test",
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
        avatar_id="default",
        session_id="session",
    )

    memory.turns.record_completed(context=context, user_message="one", assistant_message="一")
    memory.turns.record_completed(context=context, user_message="two", assistant_message="二")
    memory.turns.record_completed(context=context, user_message="three", assistant_message="三")
    recent = memory.list_recent_turns(2)
    earlier = memory.list_recent_turns(2, before=str(recent[0]["time"]))

    assert [turn["user_message"] for turn in recent] == ["two", "three"]
    assert [turn["user_message"] for turn in earlier] == ["one"]
    assert len(memory.list_recent_turns(10)) == 3


def test_current_turn_terminal_update_reuses_its_validated_direct_location(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lumina_lite.memory.conversation_history_store as history_module

    history_root = tmp_path / "memory" / "history"
    history_root.mkdir(parents=True)
    for index in range(300):
        archived_turn = {
            "id": f"turn_archived_{index}",
            "time": "2020-01-01T00:00:00+00:00",
            "user_message": f"old {index}",
            "assistant_message": "done",
            "status": "completed",
        }
        (history_root / f"archive-{index:03d}.jsonl").write_text(
            json.dumps(archived_turn) + "\n",
            encoding="utf-8",
        )
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        avatar_id="default",
        session_id="session",
        turn_id="turn_current_direct_location",
    )
    memory.turns.begin(context=context, user_message="current")
    current_paths = list(
        history_root.glob(
            f"{datetime.now().astimezone().strftime('%Y-%m-%d')}.*.jsonl"
        )
    )
    assert len(current_paths) == 1
    current_path = current_paths[0]
    original_read = history_module._read_history_file
    read_paths: list[Path] = []

    def counted_read(path: Path):
        read_paths.append(path)
        return original_read(path)

    monkeypatch.setattr(history_module, "_read_history_file", counted_read)

    assert memory.turns.complete(
        context.turn_id,
        assistant_message="completed once",
    )
    assert read_paths == []
    persisted = json.loads(current_path.read_text(encoding="utf-8"))
    assert persisted["assistant_message"] == "completed once"
    assert persisted["status"] == "completed"


def test_clear_conversation_history_preserves_long_term_memory(tmp_path: Path) -> None:
    store = MarkdownMemoryStore(tmp_path / "memory")
    memory = MemoryService(store=store, event_bus=EventBus(), recent_turn_limit=20)
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        avatar_id="default",
        session_id="session",
    )
    memory.create_memory_item(category="preference", content="喜欢安静的回答", source="test")
    memory.turns.record_completed(context=context, user_message="one", assistant_message="一")
    memory.turns.record_completed(context=context, user_message="two", assistant_message="二")

    cleared = memory.clear_history()

    assert cleared == 2
    assert memory.list_recent_turns(20) == []
    assert memory.history_dates() == []
    assert memory.search_history_turns("one") == []
    assert "喜欢安静的回答" in memory.build_memory_context_pack("").user_profile
    assert list(store.history.root.glob("*.jsonl")) == []
    archived = list(
        (store.history.root / "archive").glob(
            "cleared-*/*.jsonl"
        )
    )
    assert len(archived) == 2
    assert all(path.read_bytes() for path in archived)


def test_corrupt_memory_audit_is_visible_without_blocking_markdown_truth(
    tmp_path: Path,
) -> None:
    memory_root = tmp_path / "memory"
    audit_path = memory_root / "audit" / "memory_operations.jsonl"
    audit_path.parent.mkdir(parents=True)
    valid_record = {
        "operation_id": "memory_op_existing",
        "operation": "create",
        "memory_id": "memory_existing",
    }
    audit_path.write_bytes(
        json.dumps(valid_record).encode("utf-8")
        + b"\n"
        + b"\xff\n"
        + b'{"operation_id":'
    )
    original_audit = audit_path.read_bytes()
    memory = MemoryService(
        store=MarkdownMemoryStore(memory_root),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    memory_id = memory.create_memory_item(
        category="preference",
        content="即使诊断审计损坏，Markdown 记忆真源仍可提交。",
        source="test",
    )

    assert memory_id
    assert any(
        item["id"] == memory_id
        for item in _memory_items(memory,)
    )
    assert memory.memory_audit() == [valid_record]
    assert memory.storage_corruption_status() == {
        "memory_items": [],
        "history": [],
        "audit": [
            {
                "path": str(audit_path),
                "reason_code": "invalid_utf8",
                "line": 2,
            },
            {
                "path": str(audit_path),
                "reason_code": "truncated_json",
                "line": 3,
            },
        ],
    }
    assert audit_path.read_bytes() == original_audit


def test_memory_audit_append_cache_is_constant_time_and_revalidates_external_edits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lumina_lite.memory.memory_audit_store as audit_module

    store = audit_module.MemoryAuditStore(tmp_path / "memory")
    bounded_reads = 0
    original_read = audit_module.read_bounded_bytes

    def counted_read(path: Path, *, max_bytes: int) -> bytes:
        nonlocal bounded_reads
        bounded_reads += 1
        return original_read(path, max_bytes=max_bytes)

    monkeypatch.setattr(audit_module, "read_bounded_bytes", counted_read)
    for index in range(100):
        store.append({"operation_id": f"op_{index}", "operation": "test"})

    assert store.count_records() == 100
    assert bounded_reads == 1

    store.path.write_bytes(b'{"operation_id":')
    assert store.corruption_status() == [
        {
            "path": str(store.path),
            "reason_code": "truncated_json",
            "line": 1,
        }
    ]
    assert bounded_reads == 2


def test_memory_audit_rotation_rolls_back_to_original_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lumina_lite.memory.memory_audit_store as audit_module
    from lumina_lite.storage_transaction import storage_transaction

    monkeypatch.setattr(
        audit_module,
        "MAX_MEMORY_AUDIT_FILE_BYTES",
        220,
    )
    store = audit_module.MemoryAuditStore(tmp_path / "memory")
    store.append({"operation_id": "before", "detail": "a" * 80})
    original = store.path.read_bytes()

    with pytest.raises(RuntimeError, match="force audit rollback"):
        with storage_transaction():
            store.append(
                {"operation_id": "rotating", "detail": "b" * 120}
            )
            raise RuntimeError("force audit rollback")

    assert store.path.read_bytes() == original
    assert store.list_records() == [
        {"operation_id": "before", "detail": "a" * 80}
    ]
    assert list(store.path.parent.glob("archive/*.jsonl")) == []


def test_oversized_memory_records_are_isolated_without_blocking_new_records(
    tmp_path: Path,
) -> None:
    from lumina_lite.memory.storage_boundaries import (
        MAX_HISTORY_FILE_BYTES,
        MAX_MEMORY_AUDIT_FILE_BYTES,
        MAX_MEMORY_ITEM_FILE_BYTES,
    )

    memory_root = tmp_path / "memory"
    item_path = (
        memory_root
        / "items"
        / "profile"
        / "mem_oversized_external.md"
    )
    history_path = (
        memory_root
        / "history"
        / "2026-07-28.000001.0123456789abcdef.jsonl"
    )
    audit_path = memory_root / "audit" / "memory_operations.jsonl"
    for path, size in (
        (item_path, MAX_MEMORY_ITEM_FILE_BYTES + 1),
        (history_path, MAX_HISTORY_FILE_BYTES + 1),
        (audit_path, MAX_MEMORY_AUDIT_FILE_BYTES + 1),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as handle:
            handle.write(b"original")
            handle.truncate(size)
    original_sizes = {
        path: path.stat().st_size
        for path in (item_path, history_path, audit_path)
    }
    store = MarkdownMemoryStore(memory_root)
    memory = MemoryService(
        store=store,
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    assert _memory_items(memory,include_archived=True) == []
    assert memory.list_recent_turns(20) == []
    assert memory.memory_audit() == []
    status = memory.storage_corruption_status()
    assert status["memory_items"] == [
        {
            "path": str(item_path),
            "reason_code": "source_too_large",
            "observed_bytes": MAX_MEMORY_ITEM_FILE_BYTES + 1,
            "limit_bytes": MAX_MEMORY_ITEM_FILE_BYTES,
        }
    ]
    assert status["history"] == [
        {
            "path": str(history_path),
            "reason_code": "source_too_large",
            "line": 0,
            "observed_bytes": MAX_HISTORY_FILE_BYTES + 1,
            "limit_bytes": MAX_HISTORY_FILE_BYTES,
        }
    ]
    assert status["audit"] == [
        {
            "path": str(audit_path),
            "reason_code": "source_too_large",
            "line": 0,
            "observed_bytes": MAX_MEMORY_AUDIT_FILE_BYTES + 1,
            "limit_bytes": MAX_MEMORY_AUDIT_FILE_BYTES,
        }
    ]

    memory_id = memory.create_memory_item(
        category="profile",
        content="单条损坏不会阻断以后新增的独立记忆。",
    )
    turn_id = memory.turns.begin(
        context=CompanionContext(
            "tester",
            "Tester",
            "yexi",
            "session",
            turn_id="turn_after_oversized_history",
        ),
        user_message="新的回合仍可追加。",
    )
    assert turn_id == "turn_after_oversized_history"
    assert memory.turns.complete(turn_id, "新的回合也可完成。")
    store.audit.append({"operation": "after-rotation"})

    created_item = memory.memory_item(memory_id)
    assert created_item is not None
    assert created_item["content"] == (
        "单条损坏不会阻断以后新增的独立记忆。"
    )
    assert memory.update_memory_item_content(
        "mem_oversized_external",
        "不能覆盖损坏单条。",
    ) is False
    assert item_path.stat().st_size == original_sizes[item_path]
    assert history_path.stat().st_size == original_sizes[history_path]
    archived_audits = list(
        (memory_root / "audit" / "archive").glob("*.jsonl")
    )
    assert len(archived_audits) == 1
    assert archived_audits[0].stat().st_size == original_sizes[audit_path]
    assert audit_path.stat().st_size < MAX_MEMORY_AUDIT_FILE_BYTES


def test_large_memory_and_history_collections_remain_pageable_and_writable(
    tmp_path: Path,
) -> None:
    memory_root = tmp_path / "memory"
    item_dir = memory_root / "items" / "profile"
    item_dir.mkdir(parents=True)
    item_count = 1_005
    for index in range(item_count):
        memory_id = f"mem_growth_{index:04d}"
        timestamp = (
            datetime(2026, 1, 1, tzinfo=timezone.utc)
            + timedelta(seconds=index)
        ).isoformat()
        metadata = {
            "id": memory_id,
            "category": "profile",
            "status": "active",
            "source": "growth-test",
            "confidence": 1.0,
            "scope_kind": "global",
            "scope_key": "",
            "episode_type": "",
            "evidence": [],
            "created_at": timestamp,
            "updated_at": timestamp,
        }
        (item_dir / f"{memory_id}.md").write_text(
            "<!-- lumina-memory-v3: "
            + json.dumps(
                metadata,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            + " -->\n\n"
            + f"长期记忆 {index}\n",
            encoding="utf-8",
        )

    history_dir = memory_root / "history"
    history_dir.mkdir(parents=True)
    history_count = 250
    for index in range(1, history_count + 1):
        turn = {
            "id": f"turn_growth_{index:04d}",
            "time": (
                datetime(2026, 1, 1, tzinfo=timezone.utc)
                + timedelta(seconds=index)
            ).isoformat(),
            "user_message": f"历史 {index}",
            "assistant_message": "已记录",
            "status": "completed",
        }
        (
            history_dir
            / f"2026-01-01.{index:06d}.{index:016x}.jsonl"
        ).write_text(
            json.dumps(turn, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    store = MarkdownMemoryStore(memory_root)
    store.ensure_initialized()
    page = store.memory_items_page(
        status="active",
        page=21,
        page_size=50,
    )
    assert page["total"] == item_count
    assert len(page["items"]) == 5
    assert page["has_previous"] is True
    assert page["has_next"] is False
    assert store.corruption_status() == []
    new_memory_id = store.append_memory_item(
        category="profile",
        content="集合增长后仍可写入新记忆。",
        created_at=datetime.now(timezone.utc),
    )
    assert store.find_memory_item(new_memory_id) is not None

    assert len(store.history.list_turns(20)) == 20
    new_turn_id = store.history.append_turn(
        context=CompanionContext(
            "tester",
            "Tester",
            "yexi",
            "session",
            turn_id="turn_growth_new",
        ),
        user_message="集合增长后仍可写入新回合。",
        assistant_message="可以。",
        created_at=datetime.now(timezone.utc),
    )
    assert new_turn_id == "turn_growth_new"
    assert store.history.list_turns(1)[0]["id"] == new_turn_id


def test_reload_recomputes_future_memory_timestamp_from_current_markdown(
    tmp_path: Path,
) -> None:
    memory_root = tmp_path / "memory"
    memory = MemoryService(
        store=MarkdownMemoryStore(memory_root),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    first_id = memory.create_memory_item(
        category="profile",
        content="外部编辑前的记忆。",
    )
    source = memory_root / "items" / "profile" / f"{first_id}.md"
    first_line, separator, body = source.read_text(
        encoding="utf-8"
    ).partition("\n")
    assert separator
    metadata = json.loads(
        first_line.removeprefix("<!-- lumina-memory-v3: ").removesuffix(
            " -->"
        )
    )
    future = datetime.now(timezone.utc) + timedelta(days=30)
    metadata["created_at"] = future.isoformat()
    metadata["updated_at"] = future.isoformat()
    source.write_text(
        "<!-- lumina-memory-v3: "
        + json.dumps(metadata, ensure_ascii=False, separators=(",", ":"))
        + " -->\n"
        + body,
        encoding="utf-8",
    )

    memory.reload_from_disk()
    next_id = memory.create_memory_item(
        category="profile",
        content="重载后新建的记忆。",
    )
    created = memory.memory_item(next_id)

    assert created is not None
    assert datetime.fromisoformat(str(created["created_at"])) > future


def test_first_create_scans_thousands_of_timestamps_without_caching_content(
    tmp_path: Path,
) -> None:
    memory_root = tmp_path / "memory"
    item_dir = memory_root / "items" / "profile"
    item_dir.mkdir(parents=True)
    latest_existing = datetime(2030, 1, 1, tzinfo=timezone.utc)
    for index in range(1_001):
        memory_id = f"mem_timestamp_scan_{index:04d}"
        created_at = (
            latest_existing + timedelta(microseconds=index)
        ).isoformat()
        metadata = {
            "id": memory_id,
            "category": "profile",
            "status": "active",
            "source": "growth-test",
            "confidence": 1.0,
            "scope_kind": "global",
            "scope_key": "",
            "episode_type": "",
            "evidence": [],
            "created_at": created_at,
            "updated_at": created_at,
        }
        (item_dir / f"{memory_id}.md").write_text(
            "<!-- lumina-memory-v3: "
            + json.dumps(metadata, ensure_ascii=False, separators=(",", ":"))
            + " -->\n\n"
            + ("content-" + str(index)) * 100
            + "\n",
            encoding="utf-8",
        )

    store = MarkdownMemoryStore(memory_root)
    memory = MemoryService(
        store=store,
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    new_id = memory.create_memory_item(
        category="profile",
        content="时间基线扫描完成后创建。",
    )
    created = memory.memory_item(new_id)

    assert created is not None
    assert datetime.fromisoformat(str(created["created_at"])) > (
        latest_existing + timedelta(microseconds=1_000)
    )
    assert len(store._entry_cache) <= 1


def test_oversized_disposable_memory_index_is_rebuilt_from_markdown_truth(
    tmp_path: Path,
) -> None:
    from lumina_lite.memory.storage_boundaries import (
        MAX_MEMORY_INDEX_ENTRY_FILE_BYTES,
    )

    memory_root = tmp_path / "memory"
    memory = MemoryService(
        store=MarkdownMemoryStore(memory_root),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    memory_id = memory.create_memory_item(
        category="preference",
        content="派生索引损坏时仍以 Markdown 为准。",
    )
    index_path = (
        memory_root
        / "index"
        / "items"
        / "preference"
        / f"{memory_id}.json"
    )
    with index_path.open("wb") as handle:
        handle.write(b"not-a-valid-index")
        handle.truncate(MAX_MEMORY_INDEX_ENTRY_FILE_BYTES + 1)

    reloaded = MemoryService(
        store=MarkdownMemoryStore(memory_root),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    assert [
        item["content"]
        for item in _memory_items(reloaded,include_archived=True)
    ] == ["派生索引损坏时仍以 Markdown 为准。"]
    assert index_path.stat().st_size < MAX_MEMORY_INDEX_ENTRY_FILE_BYTES
    assert json.loads(index_path.read_text(encoding="utf-8"))["source"] == (
        "markdown"
    )


def test_curation_state_reset_archives_damage_and_lazy_transaction_rolls_back(
    tmp_path: Path,
) -> None:
    from lumina_lite.memory.conversation_curation_state import (
        ConversationCurationStateStore,
    )
    from lumina_lite.memory.storage_boundaries import (
        MAX_CONVERSATION_CURATION_STATE_FILE_BYTES,
    )
    from lumina_lite.storage_transaction import storage_transaction

    state = ConversationCurationStateStore(tmp_path / "memory")
    state.path.parent.mkdir(parents=True)
    with state.path.open("wb") as handle:
        handle.write(b'{"last_processed_turn_id":"original"}')
        handle.truncate(
            MAX_CONVERSATION_CURATION_STATE_FILE_BYTES + 1
        )
    original_size = state.path.stat().st_size

    with pytest.raises(CorruptConversationCurationStateError):
        state.read()
    assert state.corruption_status() == [
        {
            "path": str(state.path),
            "reason_code": "source_too_large",
            "observed_bytes": original_size,
            "limit_bytes": (
                MAX_CONVERSATION_CURATION_STATE_FILE_BYTES
            ),
        }
    ]
    state.reset()
    assert state.read() == {}
    assert state.corruption_status() == []
    archived = list(state.path.parent.glob("archive/*.json"))
    assert len(archived) == 1
    assert archived[0].stat().st_size == original_size

    before = {
        "last_processed_turn_id": "turn_before",
        "last_batch_id": "batch_before",
        "processed_at": "2026-07-28T00:00:00+00:00",
    }
    after = {
        "last_processed_turn_id": "turn_after",
        "last_batch_id": "batch_after",
        "processed_at": "2026-07-28T00:01:00+00:00",
    }
    state.write(before)
    untouched = tmp_path / "untouched.txt"
    untouched.write_text("outside journal", encoding="utf-8")
    with pytest.raises(RuntimeError, match="force rollback"):
        with storage_transaction():
            state.write(after, expected_state=before)
            raise RuntimeError("force rollback")

    assert state.read() == before
    assert untouched.read_text(encoding="utf-8") == "outside journal"


def test_conversation_history_groups_and_loads_turns_by_local_diary_date(tmp_path: Path) -> None:
    store = MarkdownMemoryStore(tmp_path / "memory")
    memory = MemoryService(store=store, event_bus=EventBus(), recent_turn_limit=20)
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        avatar_id="default",
        session_id="session",
    )
    local_timezone = datetime.now().astimezone().tzinfo
    assert local_timezone is not None
    store.history.append_turn(
        context=context,
        user_message="第一天",
        assistant_message="记得。",
        created_at=datetime(2026, 7, 1, 23, 30, tzinfo=local_timezone),
    )
    store.history.append_turn(
        context=context,
        user_message="第二天",
        assistant_message="新的一天。",
        created_at=datetime(2026, 7, 2, 0, 30, tzinfo=local_timezone),
    )

    assert memory.history_dates() == ["2026-07-02", "2026-07-01"]
    first_page = memory.history_for_date(
        "2026-07-01",
        limit=30,
    )
    assert [
        turn["user_message"]
        for turn in first_page["items"]
    ] == ["第一天"]
    second_page = memory.history_for_date(
        "2026-07-02",
        limit=30,
    )
    assert [
        turn["user_message"]
        for turn in second_page["items"]
    ] == ["第二天"]
    assert memory.history_for_date(
        "not-a-date",
        limit=30,
    ) == {
        "items": [],
        "next_before": "",
        "has_more": False,
    }


def test_conversation_history_uses_monotonic_turn_timestamps(tmp_path: Path, monkeypatch) -> None:
    from datetime import datetime, timezone

    import lumina_lite.memory.turn_service as turn_service_module

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 7, 6, 3, 0, 0, tzinfo=timezone.utc)

    monkeypatch.setattr(turn_service_module, "datetime", FrozenDatetime)
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=2,
    )
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        avatar_id="default",
        session_id="session",
    )

    memory.turns.record_completed(context=context, user_message="one", assistant_message="一")
    memory.turns.record_completed(context=context, user_message="two", assistant_message="二")
    memory.turns.record_completed(context=context, user_message="three", assistant_message="三")

    history = memory.list_recent_turns(10)

    assert [turn["user_message"] for turn in history] == ["one", "two", "three"]
    assert [turn["time"] for turn in history] == sorted(turn["time"] for turn in history)


def test_role_context_builder_enforces_token_budget_and_keeps_traceable_turns(tmp_path: Path) -> None:
    from lumina_lite.companion.role.context_builder import build_role_context_pack
    from lumina_lite.companion.role.evidence import RoleEvidenceCompiler

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        avatar_id="default",
        session_id="session",
    )
    for index in range(10):
        memory.turns.record_completed(
            context=context,
            user_message=f"第 {index} 轮用户消息 " + ("琥珀计划 " if index == 0 else "") + "很长的内容" * 60,
            assistant_message=f"第 {index} 轮回复 " + "持续讨论" * 60,
        )

    conversation = RoleEvidenceCompiler(memory).conversation()
    role_context = {
        "identity": {"name": "夜希"},
        "sources": {
            "recent_turns": [
                {"id": f"{message.turn_id}:{message.role}", "role": message.role}
                for message in conversation
            ],
            "memory": [],
            "runtime_facts": [],
        },
        "contract": {"agent_enabled": False},
    }
    pack = build_role_context_pack(
        user_message="继续我们刚才的讨论",
        request_purpose="conversation_turn",
        system_prompt="你是夜希。",
        role_context=role_context,
        conversation=conversation,
        context_window_tokens=2_048,
        max_output_tokens=512,
    )

    assert pack.input_token_budget == 1_536
    assert pack.input_token_estimate <= pack.input_token_budget
    assert pack.conversation_messages
    assert "[source_id=turn_" in pack.conversation_messages[-1].content
    assert "第 9 轮回复" in pack.conversation_messages[-1].content
    retained_state = json.loads(pack.companion_state)
    retained_source_ids = {
        item["id"] for item in retained_state["sources"]["recent_turns"]
    }
    assert retained_source_ids
    assert all(
        any(source_id in message.content for message in pack.conversation_messages)
        for source_id in retained_source_ids
    )

    oversized = build_role_context_pack(
        user_message="超长输入" * 2_000,
        request_purpose="conversation_turn",
        system_prompt="角色设定" * 1_000,
        role_context={
            "identity": {"name": "夜希", "user_authored_notes": "身份说明" * 2_000},
            "sources": {"recent_turns": [], "memory": [], "runtime_facts": []},
            "contract": {"agent_enabled": False},
        },
        conversation=(),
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

        def read(self, size: int = -1) -> bytes:
            body = b'{"choices":[{"message":{"content":"structured reply"}}]}'
            return body if size < 0 else body[:size]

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
            avatar_id="default",
            session_id="test",
        ),
        ContextPack(
            user_message="继续",
            request_purpose="conversation_curator",
            system_prompt="整理给定的记忆候选。",
            companion_state="intent: emotional_support",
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
