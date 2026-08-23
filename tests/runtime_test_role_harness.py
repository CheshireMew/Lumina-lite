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
) -> str:
    normalized_claims = []
    for claim in claims or []:
        refs = claim.get("source_refs") if isinstance(claim, dict) else []
        first_ref = str(refs[0]) if isinstance(refs, list) and refs else ""
        kind = "runtime" if route == "runtime_event" else "memory" if first_ref.startswith("mem_") or first_ref == "missing_source" else "conversation"
        normalized_claims.append({**claim, "kind": kind})
    return json.dumps(
        {
            "route": route,
            "dialogue_act": dialogue_act,
            "user_need": "action" if route == "runtime_event" else "information",
            "response_mode": "answer",
            "speech": speech,
            "affect": "neutral",
            "grounding": {
                "claims": normalized_claims,
                "uncertain_points": uncertain_points or [],
            },
            "task": None,
            "task_control": None,
            "memory_intent": None,
        },
        ensure_ascii=False,
    )


def test_role_harness_one_call_enforces_sources_form_without_immediate_learning(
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
            avatar_id="yexi",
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
    assert before_task.character_axes.assertiveness == 0.0
    assert after_task == before_task
    assert provider.purposes == [
        "conversation_turn",
        "conversation_turn",
        "conversation_turn",
        "runtime_event_turn",
    ]


def test_runtime_retries_empty_deepseek_json_and_publishes_recovered_reply(
    tmp_path: Path,  # noqa: F405
    monkeypatch,
) -> None:
    from lumina_lite.companion.role.contracts import (
        STRUCTURED_TURN_RETRY_INSTRUCTION,
    )

    recovered_reply = "你说得对。看来数学书只是做题时忧郁，翻到答案页就想开了。"
    responses = [
        {
            "id": "first-empty",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "                                      ",
                        "reasoning_content": "承认对方说得对，再顺着这个笑话回应。",
                    },
                    "finish_reason": "stop",
                }
            ],
        },
        {
            "id": "second-valid",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": _envelope(recovered_reply),
                    },
                    "finish_reason": "stop",
                }
            ],
        },
    ]
    requests: list[dict[str, object]] = []

    class FakeResponse:
        def __init__(self, payload: dict[str, object]) -> None:
            self._body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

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
        requests.append(json.loads(request.data.decode("utf-8")))
        return FakeResponse(responses.pop(0))

    monkeypatch.setattr(
        "lumina_lite.providers.llm.openai_compatible.urlopen",
        fake_urlopen,
    )
    config = AppConfig(  # noqa: F405
        app=AppSection(data_dir=tmp_path),  # noqa: F405
        companion=CompanionSection(user_name="Tester"),  # noqa: F405
        memory=MemorySection(path=tmp_path / "memory"),  # noqa: F405
        providers=ProvidersSection(stt="none", tts="none"),  # noqa: F405
        agent=AgentSection(mode="chat", workspace_root=tmp_path),  # noqa: F405
    )
    events = EventBus()  # noqa: F405
    visible_replies: list[str] = []
    events.subscribe(
        lambda event: visible_replies.append(str(event.payload.get("content") or ""))
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED  # noqa: F405
        else None
    )
    memory = MemoryService(  # noqa: F405
        store=MarkdownMemoryStore(config.memory.path),  # noqa: F405
        event_bus=events,
        recent_turn_limit=20,
    )
    memory.turns.record_completed(
        context=CompanionContext(  # noqa: F405
            user_id="tester",
            user_name="Tester",
            avatar_id="yexi",
            session_id="deepseek-retry",
            turn_id="turn_joke",
        ),
        user_message="那你讲个笑话吧",
        assistant_message="为什么数学书总是很忧郁？因为它有太多问题。",
    )
    providers = ProviderRegistry(config)  # noqa: F405
    providers.llm = OpenAICompatibleLLMProvider(  # noqa: F405
        connection_id="deepseek-test",
        endpoint="https://api.deepseek.test/chat/completions",
        model="deepseek-v4-flash",
        api_key="test-key",
        streaming=False,
    )
    runtime = CompanionRuntime(  # noqa: F405
        config_service=ConfigService.in_memory(config),  # noqa: F405
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),  # noqa: F405
    )

    try:
        runtime.submit_user_text("可是数学书最后都是有标准答案的啊")
    finally:
        request_and_wait_for_runtime_shutdown(runtime)

    assert len(requests) == 2
    assert all(
        request["response_format"] == {"type": "json_object"}
        for request in requests
    )
    first_system = requests[0]["messages"][0]["content"]
    retry_system = requests[1]["messages"][0]["content"]
    assert "只返回一个 JSON 对象" in first_system
    assert '"output_examples":{"conversation":{"route":"conversation"' in first_system
    assert STRUCTURED_TURN_RETRY_INSTRUCTION in retry_system
    assert visible_replies == [recovered_reply]
    assert memory.list_recent_turns(1)[0]["assistant_message"] == recovered_reply


def test_role_harness_large_real_sources_and_retry_stay_within_budget(
    tmp_path: Path,  # noqa: F405
) -> None:
    from lumina_lite.companion.role.context_builder import (
        estimate_context_pack_tokens,
    )
    from lumina_lite.companion.role.contracts import (
        STRUCTURED_TURN_RETRY_INSTRUCTION,
    )
    from lumina_lite.companion.role.harness import RoleHarness
    from lumina_lite.companion.role.state_store import RoleStateStore

    config = AppConfig(  # noqa: F405
        app=AppSection(data_dir=tmp_path),  # noqa: F405
        companion=CompanionSection(user_name="Tester"),  # noqa: F405
        memory=MemorySection(path=tmp_path / "memory"),  # noqa: F405
        providers=ProvidersSection(stt="none", tts="none"),  # noqa: F405
        agent=AgentSection(mode="chat", workspace_root=tmp_path),  # noqa: F405
    )
    memory = MemoryService(  # noqa: F405
        store=MarkdownMemoryStore(config.memory.path),  # noqa: F405
        event_bus=EventBus(),  # noqa: F405
        recent_turn_limit=20,
    )
    for index in range(24):
        memory.create_memory_item(
            category="preference",
            content=f"预算测试偏好 {index}：" + "长期内容" * 400,
            source="test",
        )
    role_state = RoleStateStore(memory.root)
    for index in range(12):
        role_state.save_manual_tendency(
            f"预算测试倾向 {index}：" + "人格内容" * 300
        )

    class BudgetRetryProvider(NoopLLMRequestLifecycle):  # noqa: F405
        provider_id = "budget_retry"
        context_window_tokens = 2_048
        max_output_tokens = 512

        def __init__(self) -> None:
            self.packs = []

        def generate_reply(self, context, pack) -> str:
            del context
            self.packs.append(pack)
            if len(self.packs) == 1:
                return "not-json"
            return role_envelope_for(pack, "预算内重试成功。")  # noqa: F405

        def stream_reply(self, context, pack):
            yield self.generate_reply(context, pack)

    providers = ProviderRegistry(config)  # noqa: F405
    provider = BudgetRetryProvider()
    providers.llm = provider
    harness = RoleHarness(
        memory=memory,
        providers=providers,
        display_name="夜希",
        user_name="Tester",
        workspace_root=tmp_path,
        identity_notes="身份说明" * 1_000,
        state_store=role_state,
    )
    runtime_facts = {
        f"runtime_{index}": {
            "status": "completed",
            "detail": "运行时结果" * 500,
        }
        for index in range(80)
    }

    envelope = harness.respond(
        CompanionContext(  # noqa: F405
            user_id="tester",
            user_name="Tester",
            avatar_id="yexi",
            session_id="budget-retry",
            turn_id="turn-budget-retry",
            workspace_root=str(tmp_path),
        ),
        user_message="请在保留当前问题和输出合同的前提下回答。" + "当前问题" * 500,
        runtime_facts=runtime_facts,
        fallback="失败。",
    )

    assert envelope.speech == "预算内重试成功。"
    assert len(provider.packs) == 2
    assert all(
        pack.input_token_estimate
        == estimate_context_pack_tokens(pack)
        <= pack.input_token_budget
        for pack in provider.packs
    )
    assert STRUCTURED_TURN_RETRY_INSTRUCTION in provider.packs[1].system_prompt
    packed_state = json.loads(provider.packs[0].companion_state)
    assert packed_state["sources"]["current_message"]["id"] == "current_message"
    assert "contract" in packed_state
    assert provider.packs[0].user_message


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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),  # noqa: F405
    )

    try:
        runtime.submit_user_text("你记得我在做什么吗？")
        turn = memory.list_recent_turns(1)[0]

        assert provider.purposes == ["conversation_turn"]
        assert turn["role_turn_route"] == "conversation"
        assert turn["role_dialogue_act"] == "recall"
        assert turn["role_user_need"] == "information"
        assert turn["role_response_mode"] == "answer"
        assert turn["role_evidence_refs"] == [memory_id]
        assert turn["role_runtime_refs"] == []
    finally:
        request_and_wait_for_runtime_shutdown(runtime)
