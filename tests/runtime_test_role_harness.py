from __future__ import annotations

import json

from tests.runtime_test_support import *  # noqa: F403


class _ReplayTurnProvider(NoopLLMRequestLifecycle):  # noqa: F405
    provider_id = "turn_replay"

    def __init__(self, responses: list[tuple[str, str]]) -> None:
        self._responses = list(responses)
        self.purposes: list[str] = []

    def generate_reply(self, context, pack) -> str:
        del context
        purpose = str(pack.request_purpose)
        self.purposes.append(purpose)
        expected, response = self._responses.pop(0)
        assert purpose == expected
        return response

    def stream_reply(self, context, pack):
        yield self.generate_reply(context, pack)


def _envelope(
    speech: str,
    *,
    route: str = "conversation",
    dialogue_act: str = "respond",
    claims: list[dict[str, object]] | None = None,
    uncertain_points: list[str] | None = None,
    stance: dict[str, float] | None = None,
    relationship: dict[str, float] | None = None,
) -> str:
    return json.dumps(
        {
            "route": route,
            "dialogue_act": dialogue_act,
            "scene": "用户正在延续当前对话",
            "user_intent": "获得对当前问题的真实回应",
            "response_strategy": "依据可用来源直接回应",
            "speech": speech,
            "affect": "neutral",
            "stance": stance or {},
            "relationship_observation": relationship or {},
            "grounding": {
                "claims": claims or [],
                "uncertain_points": uncertain_points or [],
            },
            "task": None,
            "task_control": None,
        },
        ensure_ascii=False,
    )


def test_role_harness_one_call_enforces_sources_form_and_learning_scope(
    tmp_path: Path,  # noqa: F405
) -> None:
    from lumina_lite.companion.role import DialogueAct
    from lumina_lite.companion.role.harness import RoleHarness

    config = AppConfig(  # noqa: F405
        app=AppSection(data_dir=tmp_path),  # noqa: F405
        companion=CompanionSection(user_name="Tester"),  # noqa: F405
        memory=MemorySection(path=tmp_path / "memory"),  # noqa: F405
        providers=ProvidersSection(stt="none", tts="none"),  # noqa: F405
        agent=AgentSection(workspace_root=tmp_path),  # noqa: F405
    )
    memory = MemoryService(  # noqa: F405
        store=MarkdownMemoryStore(config.memory.path),  # noqa: F405
        event_bus=EventBus(),  # noqa: F405
        recent_turn_limit=20,
    )
    evidence_id = memory.create_memory_item(
        category="profile",
        content="用户正在开发 Lumina Lite。",
        source="control_window",
    )
    provider = _ReplayTurnProvider(
        [
            (
                "conversation_turn",
                _envelope(
                    "我记得你正在开发 Lumina Lite。",
                    dialogue_act="recall",
                    claims=[
                        {
                            "text": "用户正在开发 Lumina Lite",
                            "source_refs": [evidence_id],
                        }
                    ],
                    stance={"assertiveness": 0.5},
                    relationship={"trust": 0.5},
                ),
            ),
            (
                "conversation_turn",
                _envelope(
                    "我记得你昨晚吃了不存在的蛋糕。",
                    dialogue_act="recall",
                    claims=[
                        {
                            "text": "用户昨晚吃了蛋糕",
                            "source_refs": ["missing_source"],
                        }
                    ],
                ),
            ),
            (
                "conversation_turn",
                _envelope("（歪头看你）这件事可以聊。"),
            ),
            (
                "runtime_event_turn",
                _envelope(
                    "文件已经创建好了。",
                    route="runtime_event",
                    dialogue_act="task_result",
                    claims=[
                        {"text": "文件已经创建", "source_refs": ["task"]}
                    ],
                    stance={"assertiveness": 1.0},
                    relationship={"trust": 1.0},
                ),
            ),
        ]
    )
    providers = ProviderRegistry(config)  # noqa: F405
    providers.llm = provider
    harness = RoleHarness(memory=memory, providers=providers, display_name="夜希")

    def context(turn_id: str) -> CompanionContext:  # noqa: F405
        return CompanionContext(  # noqa: F405
            user_id="tester",
            user_name="Tester",
            character_id="yexi",
            session_id="role-replay",
            turn_id=turn_id,
        )

    grounded = harness.respond(
        context("turn_1"),
        user_message="你记得我在做什么吗？",
        fallback="没有能确认的记录。",
    )
    invented = harness.respond(
        context("turn_2"),
        user_message="你还记得昨晚吗？",
        fallback="没有能确认的记录。",
    )
    staged = harness.respond(
        context("turn_3"),
        user_message="聊聊这件事。",
        fallback="我重新说。",
    )
    before_task = harness.state_store.read()
    result = harness.respond(
        context("turn_4"),
        user_message="文件建好了吗？",
        runtime_facts={"task": {"ok": True}},
        forced_act=DialogueAct.TASK_RESULT,
        fallback="任务结果暂时无法确认。",
    )
    after_task = harness.state_store.read()

    assert grounded.speech == "我记得你正在开发 Lumina Lite。"
    assert invented.speech == "没有能确认的记录。"
    assert staged.speech == "我重新说。"
    assert result.speech == "文件已经创建好了。"
    assert before_task.character.assertiveness == 0.03
    assert after_task.character == before_task.character
    assert after_task.relationship.trust > before_task.relationship.trust
    assert provider.purposes == [
        "conversation_turn",
        "conversation_turn",
        "conversation_turn",
        "runtime_event_turn",
    ]


def test_runtime_history_keeps_one_call_turn_analysis_and_provenance(
    tmp_path: Path,  # noqa: F405
) -> None:
    config = AppConfig(  # noqa: F405
        app=AppSection(data_dir=tmp_path),  # noqa: F405
        companion=CompanionSection(user_name="Tester"),  # noqa: F405
        memory=MemorySection(path=tmp_path / "memory"),  # noqa: F405
        providers=ProvidersSection(stt="none", tts="none"),  # noqa: F405
        agent=AgentSection(mode="chat", workspace_root=tmp_path),  # noqa: F405
    )
    events = EventBus()  # noqa: F405
    memory = MemoryService(  # noqa: F405
        store=MarkdownMemoryStore(config.memory.path),  # noqa: F405
        event_bus=events,
        recent_turn_limit=20,
    )
    memory_id = memory.create_memory_item(
        category="profile",
        content="用户正在开发 Lumina Lite。",
        source="control_window",
    )
    provider = _ReplayTurnProvider(
        [
            (
                "conversation_turn",
                _envelope(
                    "我记得你正在开发 Lumina Lite。",
                    dialogue_act="recall",
                    claims=[
                        {
                            "text": "用户正在开发 Lumina Lite",
                            "source_refs": [memory_id],
                        }
                    ],
                ),
            )
        ]
    )
    providers = ProviderRegistry(config)  # noqa: F405
    providers.llm = provider
    runtime = CompanionRuntime(  # noqa: F405
        config_service=ConfigService.in_memory(config),  # noqa: F405
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),  # noqa: F405
    )

    try:
        runtime.submit_user_text("你记得我在做什么吗？")
        turn = memory.list_recent_turns(1)[0]

        assert provider.purposes == ["conversation_turn"]
        assert turn["role_turn_route"] == "conversation"
        assert turn["role_dialogue_act"] == "recall"
        assert turn["role_scene"] == "用户正在延续当前对话"
        assert turn["role_response_strategy"] == "依据可用来源直接回应"
        assert turn["role_evidence_refs"] == [memory_id]
        assert turn["role_runtime_refs"] == []
    finally:
        runtime.shutdown()
