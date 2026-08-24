from __future__ import annotations

import re
import sys

import pytest

from tests.runtime_test_support import *  # noqa: F403


def test_role_state_curator_batch_moves_gradually_and_persists_markdown(tmp_path: Path) -> None:
    from lumina_lite.companion.role.models import CharacterState, RelationshipState, RoleTendencyEvidence
    from lumina_lite.companion.role.state_store import RoleStateStore

    store = RoleStateStore(tmp_path / "memory")
    after = store.apply_curator_batch(
        batch_id="batch_role_state",
        character_target=CharacterState(assertiveness=1.0, warmth=-1.0),
        relationship_target=RelationshipState(familiarity=1.0, friction=1.0),
        tendency_operations=(),
        evidence=(RoleTendencyEvidence("turn_role_state"),),
    )

    assert after.character_axes.assertiveness == 0.05
    assert after.character_axes.warmth == -0.05
    assert after.relationship.familiarity == 0.02
    assert after.relationship.friction == 0.02
    assert store.read() == after
    assert store.path.suffix == ".md"
    assert "lumina-role-state" in store.path.read_text(encoding="utf-8")


def test_manual_role_axes_apply_immediately_and_remain_growth_baseline(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.role.models import CharacterState, RelationshipState, RoleTendencyEvidence
    from lumina_lite.companion.role.state_store import RoleStateStore

    store = RoleStateStore(tmp_path / "memory")
    manual = store.set_manual_character_axes(CharacterState(assertiveness=0.6))
    after = store.apply_curator_batch(
        batch_id="batch_after_manual",
        character_target=CharacterState(assertiveness=1.0),
        relationship_target=RelationshipState(trust=1.0),
        tendency_operations=(),
        evidence=(RoleTendencyEvidence("turn_feedback"),),
    )

    assert manual.character_axes.assertiveness == 0.6
    assert after.character_axes.assertiveness == 0.65
    assert after.relationship.trust == 0.02


def test_role_evidence_never_promotes_assistant_history_to_fact(tmp_path: Path) -> None:
    from lumina_lite.companion.role.evidence import RoleEvidenceCompiler

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    memory.create_memory_item(
        category="profile",
        content="用户正在开发 Lumina Lite。",
        source="control_window",
    )
    memory.turns.record_completed(
        context=CompanionContext(
            user_id="tester",
            user_name="Tester",
            avatar_id="default",
            session_id="test",
            turn_id="turn_false_assistant_fact",
        ),
        user_message="你记得什么？",
        assistant_message="你下午吃了提拉米苏。",
    )

    compiler = RoleEvidenceCompiler(memory)
    evidence = compiler.evidence_for("你记得什么？")
    conversation = compiler.conversation()

    assert [item.content for item in evidence] == ["用户正在开发 Lumina Lite。"]
    assert any(message.content == "你下午吃了提拉米苏。" for message in conversation)
    assert all("提拉米苏" not in item.content for item in evidence)


def test_turn_envelope_gate_rejects_non_speech_and_unknown_sources() -> None:
    from lumina_lite.companion.role.gate import (
        TurnEnvelopeError,
        parse_turn_envelope,
    )
    from lumina_lite.companion.role.models import DialogueAct

    base = {
        "route": "conversation",
        "dialogue_act": "respond",
        "user_need": "opinion",
        "response_mode": "challenge",
        "speech": "我觉得这件事值得再想一下。",
        "affect": "thinking",
        "grounding": {
            "claims": [{"kind": "memory", "text": "已有相关记录", "source_refs": ["mem_known"]}],
            "uncertain_points": [],
        },
        "task": None,
        "task_control": None,
        "memory_intent": None,
    }
    envelope = parse_turn_envelope(
        json.dumps(base, ensure_ascii=False),
        evidence_ids=frozenset({"mem_known"}),
        runtime_ids=frozenset(),
        conversation_ids=frozenset(),
        agent_enabled=False,
        display_name="夜希",
    )
    assert envelope.speech == "我觉得这件事值得再想一下。"

    with pytest.raises(TurnEnvelopeError, match="invalid_speech"):
        parse_turn_envelope(
            json.dumps(
                {**base, "speech": {"text": "不能把对象强转成台词"}},
                ensure_ascii=False,
            ),
            evidence_ids=frozenset({"mem_known"}),
            runtime_ids=frozenset(),
            conversation_ids=frozenset(),
            agent_enabled=False,
            display_name="夜希",
        )
    with pytest.raises(TurnEnvelopeError, match="invalid_speech"):
        parse_turn_envelope(
            json.dumps({**base, "speech": "a" * 8_001}),
            evidence_ids=frozenset({"mem_known"}),
            runtime_ids=frozenset(),
            conversation_ids=frozenset(),
            agent_enabled=False,
            display_name="夜希",
        )
    with pytest.raises(TurnEnvelopeError, match="speech_contains_non_speech_content"):
        parse_turn_envelope(
            json.dumps({**base, "speech": "（歪头看你）我觉得可以。"}, ensure_ascii=False),
            evidence_ids=frozenset({"mem_known"}),
            runtime_ids=frozenset(),
            conversation_ids=frozenset(),
            agent_enabled=False,
            display_name="夜希",
        )
    with pytest.raises(TurnEnvelopeError, match="speech_contains_non_speech_content"):
        parse_turn_envelope(
            json.dumps(
                {**base, "speech": "夜希微微抬眼，语气平静地看着你。"},
                ensure_ascii=False,
            ),
            evidence_ids=frozenset({"mem_known"}),
            runtime_ids=frozenset(),
            conversation_ids=frozenset(),
            agent_enabled=False,
            display_name="夜希",
        )
    with pytest.raises(TurnEnvelopeError, match="source_kind_mismatch"):
        parse_turn_envelope(
            json.dumps(
                {
                    **base,
                    "grounding": {
                        "claims": [
                            {"kind": "memory", "text": "虚构记录", "source_refs": ["mem_invented"]}
                        ],
                        "uncertain_points": [],
                    },
                },
                ensure_ascii=False,
            ),
            evidence_ids=frozenset({"mem_known"}),
            runtime_ids=frozenset(),
            conversation_ids=frozenset(),
            agent_enabled=False,
            display_name="夜希",
        )

    with pytest.raises(TurnEnvelopeError, match="recall_requires_source_or_uncertainty"):
        parse_turn_envelope(
            json.dumps(
                {
                    **base,
                    "dialogue_act": "recall",
                    "grounding": {"claims": [], "uncertain_points": []},
                },
                ensure_ascii=False,
            ),
            evidence_ids=frozenset({"mem_known"}),
            runtime_ids=frozenset(),
            conversation_ids=frozenset(),
            agent_enabled=False,
            display_name="夜希",
        )
    unknown_recall = parse_turn_envelope(
        json.dumps(
            {
                **base,
                "dialogue_act": "recall",
                "speech": "这个我现在确实想不起来。",
                "grounding": {
                    "claims": [],
                    "uncertain_points": ["昨晚吃过的甜点"],
                },
            },
            ensure_ascii=False,
        ),
        evidence_ids=frozenset({"mem_known"}),
        runtime_ids=frozenset(),
        conversation_ids=frozenset(),
        agent_enabled=False,
        display_name="夜希",
    )
    assert unknown_recall.grounding.uncertain_points == ("昨晚吃过的甜点",)
    with pytest.raises(TurnEnvelopeError, match="runtime_event_requires_runtime_source"):
        parse_turn_envelope(
            json.dumps(
                {
                    **base,
                    "route": "runtime_event",
                    "dialogue_act": "task_result",
                    "user_need": "action",
                    "response_mode": "answer",
                    "grounding": {"claims": [], "uncertain_points": []},
                },
                ensure_ascii=False,
            ),
            evidence_ids=frozenset(),
            runtime_ids=frozenset({"task_result"}),
            conversation_ids=frozenset(),
            agent_enabled=False,
            display_name="夜希",
            forced_act=DialogueAct.TASK_RESULT,
        )


def test_role_harness_uses_state_and_evidence_without_legacy_prompt_policy(tmp_path: Path) -> None:
    from lumina_lite.companion.role.harness import RoleHarness

    class RoleProvider(NoopLLMRequestLifecycle):
        provider_id = "role_test"

        def __init__(self) -> None:
            self.packs = []

        def generate_reply(self, context, pack) -> str:
            del context
            self.packs.append(pack)
            return json.dumps(
                {
                    "route": "conversation",
                    "dialogue_act": "recall",
                    "user_need": "information",
                    "response_mode": "answer",
                    "speech": "我记得你正在做 Lumina Lite。",
                    "affect": "neutral",
                    "grounding": {
                        "claims": [
                            {
                                "kind": "memory",
                                "text": "用户正在做 Lumina Lite",
                                "source_refs": [self.memory_id],
                            }
                        ],
                        "uncertain_points": [],
                    },
                    "task": None,
                    "task_control": None,
                    "memory_intent": None,
                },
                ensure_ascii=False,
            )

        def stream_reply(self, context, pack):
            yield self.generate_reply(context, pack)

    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    memory_id = memory.create_memory_item(
        category="profile",
        content="用户正在开发 Lumina Lite。",
        source="control_window",
    )
    providers = ProviderRegistry(config)
    provider = RoleProvider()
    provider.memory_id = memory_id
    providers.llm = provider
    harness = RoleHarness(memory=memory, providers=providers, display_name="夜希")

    envelope = harness.respond(
        CompanionContext(
            user_id="tester",
            user_name="Tester",
            avatar_id="yexi",
            session_id="test",
            turn_id="turn_role_render",
        ),
        user_message="你记得什么？",
        fallback="我现在没有能确认的记录。",
    )

    assert envelope.speech == "我记得你正在做 Lumina Lite。"
    assert len(provider.packs) == 1
    pack = provider.packs[0]
    assert pack.request_purpose == "conversation_turn"
    assert "先接住" not in pack.system_prompt
    assert "不要" not in pack.system_prompt
    assert "豆包" not in pack.system_prompt
    assert memory_id in pack.companion_state
    assert harness.state_store.read().revision == 0


def _build_lifecycle_runtime(
    tmp_path: Path,
    *,
    config: AppConfig | None = None,
):
    config = config or AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path),
    )
    events = EventBus()
    providers = ProviderRegistry(config)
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
    return runtime, providers, events


@pytest.mark.parametrize("agent_mode", ["chat", "agent"])
def test_runtime_rejects_oversized_user_message_before_persistence_or_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    agent_mode: str,
) -> None:
    from lumina_lite.companion.runtime import USER_MESSAGE_CHARACTER_LIMIT

    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(
            mode=agent_mode,
            workspace_root=tmp_path / "workspace",
        ),
    )
    runtime, _providers, events = _build_lifecycle_runtime(
        tmp_path,
        config=config,
    )
    persistence_calls: list[str] = []
    execution_calls: list[str] = []
    rejected: list[dict[str, object]] = []
    events.subscribe(
        lambda event: (
            rejected.append(dict(event.payload))
            if event.type is EventType.TURN_REJECTED
            else None
        )
    )
    monkeypatch.setattr(
        runtime._services.turns,
        "begin",
        lambda _context, message: persistence_calls.append(message),
    )
    monkeypatch.setattr(
        runtime._foreground_turn,
        "run",
        lambda message, *_args: execution_calls.append(message),
    )

    try:
        oversized = "界" * (USER_MESSAGE_CHARACTER_LIMIT + 1)
        runtime.submit_user_text(oversized)

        assert persistence_calls == []
        assert execution_calls == []
        assert runtime.recent_history(5) == []
        assert runtime.active_agent_tasks() == []
        assert runtime.agent_task_history()["items"] == []
        assert rejected == [
            {
                "reason": "message_too_long",
                "character_count": USER_MESSAGE_CHARACTER_LIMIT + 1,
                "character_limit": USER_MESSAGE_CHARACTER_LIMIT,
                "submission_id": "",
            }
        ]
        assert "message" not in rejected[0]
        assert not runtime._turn_active.is_set()
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def _hot_update_config(
    tmp_path: Path,
) -> tuple[AppConfig, ModelProviderProfile, ModelProviderProfile]:
    active = ModelProviderProfile(
        profile_id="profile_active_chat",
        name="Active chat",
        provider_id="custom",
        chat_endpoint="https://active.example/v1/chat/completions",
        chat_model="active-model",
    )
    inactive = ModelProviderProfile(
        profile_id="profile_inactive",
        name="Inactive",
        provider_id="custom",
        chat_endpoint="https://inactive.example/v1/chat/completions",
        chat_model="inactive-model",
        openai_base_url="https://inactive.example/v1",
        execution_model="inactive-execution-model",
    )
    return (
        AppConfig(
            app=AppSection(data_dir=tmp_path),
            companion=CompanionSection(user_name="Tester"),
            memory=MemorySection(path=tmp_path / "memory"),
            ai=AiSection(
                chat_profile_id=active.profile_id,
                profiles=(active, inactive),
            ),
            providers=ProvidersSection(stt="none", tts="none"),
            agent=AgentSection(workspace_root=tmp_path),
        ),
        active,
        inactive,
    )


def test_runtime_owns_stt_model_preparation_and_cancels_before_provider_switch(
    tmp_path: Path,
) -> None:
    from lumina_lite.contracts.speech import ModelPreparationStatus

    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(
            stt="sensevoice",
            stt_model_dir=str(tmp_path / "sensevoice"),
            tts="none",
        ),
        agent=AgentSection(workspace_root=tmp_path),
    )
    runtime, providers, _events = _build_lifecycle_runtime(
        tmp_path,
        config=config,
    )

    class PreparingSTT:
        provider_id = "sensevoice"
        available = True
        unavailable_reason = ""

        def __init__(self) -> None:
            self.status = ModelPreparationStatus(
                phase="idle",
                message="not started",
            )
            self.cancelled = 0

        def model_preparation_status(self) -> ModelPreparationStatus:
            return self.status

        def prepare_model(self, on_status=None) -> ModelPreparationStatus:
            downloading = ModelPreparationStatus(
                phase="downloading",
                downloaded_bytes=5,
                total_bytes=10,
            )
            if on_status is not None:
                on_status(downloading)
            self.status = ModelPreparationStatus(phase="ready", message="ready")
            if on_status is not None:
                on_status(self.status)
            return self.status

        def cancel_model_preparation(self) -> None:
            self.cancelled += 1

        def stop(self) -> None:
            pass

    provider = PreparingSTT()
    providers.stt = provider
    observed: list[ModelPreparationStatus] = []
    try:
        assert runtime.stt_model_preparation_status().phase == "idle"
        result = runtime.prepare_stt_model(observed.append)
        assert result.ready is True
        assert [status.phase for status in observed] == ["downloading", "ready"]

        runtime.apply_config_patch(
            {"providers": {"stt": "none"}},
            persist=False,
        )

        assert provider.cancelled == 1
        assert runtime.stt_model_preparation_status().phase == "not_required"
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_runtime_shutdown_cancels_stt_model_preparation(tmp_path: Path) -> None:
    from lumina_lite.contracts.speech import ModelPreparationStatus

    runtime, providers, _events = _build_lifecycle_runtime(tmp_path)

    class PreparingSTT:
        provider_id = "sensevoice"
        available = True

        def __init__(self) -> None:
            self.cancelled = 0

        def model_preparation_status(self) -> ModelPreparationStatus:
            return ModelPreparationStatus(phase="downloading")

        def cancel_model_preparation(self) -> None:
            self.cancelled += 1

        def stop(self) -> None:
            pass

    provider = PreparingSTT()
    providers.stt = provider

    request_and_wait_for_runtime_shutdown(runtime)

    assert provider.cancelled == 1


def test_runtime_shutdown_stops_audio_worker_and_is_idempotent(tmp_path: Path) -> None:
    class BlockingTTS:
        provider_id = "blocking"
        available = True

        def __init__(self) -> None:
            self.started = threading.Event()
            self.stopped = threading.Event()

        def start(self) -> None:
            self.stopped.clear()

        def speak(self, text: str, *, style: str = "natural") -> None:
            self.started.set()
            self.stopped.wait(10)

        def stop(self) -> None:
            self.stopped.set()

    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path),
    )
    events = EventBus()
    providers = ProviderRegistry(config)
    blocking_tts = BlockingTTS()
    providers.tts = blocking_tts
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

    runtime.submit_user_text("hello")
    assert blocking_tts.started.wait(2)
    first_report = request_and_wait_for_runtime_shutdown(runtime)
    second_report = request_and_wait_for_runtime_shutdown(runtime)

    assert first_report.ok
    assert second_report.ok
    assert blocking_tts.stopped.is_set()
    assert not runtime._speech.tts_worker_alive()


def test_runtime_tts_turn_uses_one_provider_instance_when_registry_reference_changes(
    tmp_path: Path,
) -> None:
    runtime, providers, events = _build_lifecycle_runtime(tmp_path)
    lifecycle_events: list[tuple[EventType, str]] = []
    events.subscribe(
        lambda event: lifecycle_events.append(
            (event.type, str(event.payload.get("provider") or ""))
        )
        if event.type in {EventType.TTS_STARTED, EventType.TTS_FINISHED}
        else None
    )

    class ReplacementTTS:
        provider_id = "replacement"
        available = True

        def __init__(self) -> None:
            self.spoken: list[str] = []

        def start(self) -> None:
            return None

        def speak(self, text: str, *, style: str = "natural") -> None:
            self.spoken.append(text)

        def stop(self) -> None:
            return None

    replacement = ReplacementTTS()

    class SwappingTTS(ReplacementTTS):
        provider_id = "original"

        def start(self) -> None:
            providers.tts = replacement

    original = SwappingTTS()
    providers.tts = original

    try:
        generation = runtime._speech.current_tts_generation()
        runtime._speech._speak_assistant_message(
            "same provider",
            generation,
            "utterance_test",
            "natural",
            chunk_index=1,
            chunk_count=1,
        )

        assert original.spoken == ["same provider"]
        assert replacement.spoken == []
        assert lifecycle_events == [
            (EventType.TTS_STARTED, "original"),
            (EventType.TTS_FINISHED, "original"),
        ]
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_runtime_tts_rechecks_generation_after_provider_start(tmp_path: Path) -> None:
    runtime, providers, _events = _build_lifecycle_runtime(tmp_path)

    class StartBarrierTTS:
        provider_id = "start_barrier"
        available = True

        def __init__(self) -> None:
            self.start_entered = threading.Event()
            self.release_start = threading.Event()
            self.cancelled = threading.Event()
            self.spoken: list[str] = []

        def start(self) -> None:
            self.cancelled.clear()
            self.start_entered.set()
            self.release_start.wait(2)

        def speak(self, text: str, *, style: str = "natural") -> None:
            if not self.cancelled.is_set():
                self.spoken.append(text)

        def stop(self) -> None:
            self.cancelled.set()

    tts = StartBarrierTTS()
    providers.tts = tts
    generation = runtime._speech.current_tts_generation()
    worker = threading.Thread(
        target=lambda: runtime._speech._speak_assistant_message(
            "must not play",
            generation,
            "utterance_test",
            "natural",
            chunk_index=1,
            chunk_count=1,
        )
    )
    worker.start()

    try:
        assert tts.start_entered.wait(1)
        runtime.cancel_audio()
        tts.release_start.set()
        worker.join(timeout=2)

        assert not worker.is_alive()
        assert tts.cancelled.is_set()
        assert tts.spoken == []
    finally:
        tts.release_start.set()
        request_and_wait_for_runtime_shutdown(runtime)


def test_tts_chunk_events_expose_one_utterance_and_only_final_completion(
    tmp_path: Path,
) -> None:
    runtime, providers, events = _build_lifecycle_runtime(tmp_path)
    finished: list[dict[str, object]] = []
    events.subscribe(
        lambda event: finished.append(dict(event.payload))
        if event.type is EventType.TTS_FINISHED
        else None
    )

    class RecordingTTS:
        provider_id = "recording"
        available = True

        def start(self) -> None:
            return None

        def speak(self, text: str, *, style: str = "natural") -> None:
            del text, style

        def stop(self) -> None:
            return None

    providers.tts = RecordingTTS()
    generation = runtime._speech.current_tts_generation()
    try:
        runtime._speech._speak_assistant_message(
            "第一段",
            generation,
            "utterance_contract",
            "natural",
            chunk_index=1,
            chunk_count=2,
        )
        runtime._speech._speak_assistant_message(
            "第二段",
            generation,
            "utterance_contract",
            "natural",
            chunk_index=2,
            chunk_count=2,
        )

        assert [item["utterance_id"] for item in finished] == [
            "utterance_contract",
            "utterance_contract",
        ]
        assert [item["is_final_chunk"] for item in finished] == [False, True]
        assert [item["utterance_finished"] for item in finished] == [False, True]
        assert [item["cancelled"] for item in finished] == [False, False]
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_tts_cancellation_terminates_utterance_before_remaining_chunks(
    tmp_path: Path,
) -> None:
    runtime, providers, events = _build_lifecycle_runtime(tmp_path)
    started = threading.Event()
    finished = threading.Event()
    finished_payloads: list[dict[str, object]] = []

    class BlockingTTS:
        provider_id = "blocking_chunks"
        available = True

        def __init__(self) -> None:
            self.cancelled = threading.Event()
            self.spoken: list[str] = []

        def start(self) -> None:
            return None

        def speak(self, text: str, *, style: str = "natural") -> None:
            del style
            self.spoken.append(text)
            started.set()
            self.cancelled.wait(2)

        def stop(self) -> None:
            self.cancelled.set()

    tts = BlockingTTS()
    providers.tts = tts

    def capture(event) -> None:
        if event.type is EventType.TTS_FINISHED:
            finished_payloads.append(dict(event.payload))
            finished.set()

    events.subscribe(capture)
    message = "\n\n".join(("一" * 40, "二" * 40, "三" * 40))
    generation = runtime._speech.current_tts_generation()
    try:
        utterance_id = runtime._speech.queue_speech(
            message,
            generation,
            "natural",
        )
        assert utterance_id
        assert started.wait(1)

        runtime.cancel_audio()

        assert finished.wait(2)
        assert len(tts.spoken) == 1
        assert len(finished_payloads) == 1
        terminal = finished_payloads[0]
        assert terminal["utterance_id"] == utterance_id
        assert terminal["chunk_index"] == 1
        assert terminal["chunk_count"] == 3
        assert terminal["is_final_chunk"] is False
        assert terminal["cancelled"] is True
        assert terminal["utterance_finished"] is True
        assert terminal["reason_code"] == "cancelled"
        assert terminal["failed"] is False
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_tts_timeout_stops_that_utterance_but_next_utterance_still_plays(
    tmp_path: Path,
) -> None:
    runtime, providers, events = _build_lifecycle_runtime(tmp_path)
    finished: list[dict[str, object]] = []
    completed = threading.Event()

    class TimeoutThenWorkingTTS:
        provider_id = "timeout_then_working"
        available = True

        def __init__(self) -> None:
            self.spoken: list[str] = []

        def start(self) -> None:
            return None

        def speak(self, text: str, *, style: str = "natural") -> None:
            del style
            self.spoken.append(text)
            if len(self.spoken) == 1:
                raise TimeoutError("simulated playback timeout")

        def stop(self) -> None:
            return None

    tts = TimeoutThenWorkingTTS()
    providers.tts = tts

    def capture(event) -> None:
        if event.type is EventType.TTS_FINISHED:
            finished.append(dict(event.payload))
            if len(finished) == 2:
                completed.set()

    events.subscribe(capture)
    generation = runtime._speech.current_tts_generation()
    first_message = "\n\n".join(("第一段" * 20, "不应播放" * 20))
    try:
        first_id = runtime._speech.queue_speech(
            first_message,
            generation,
            "natural",
        )
        second_id = runtime._speech.queue_speech(
            "下一次朗读仍然正常。",
            generation,
            "natural",
        )

        assert completed.wait(2)
        assert len(tts.spoken) == 2
        assert "不应播放" not in "\n".join(tts.spoken)
        assert tts.spoken[-1] == "下一次朗读仍然正常。"
        assert finished[0]["utterance_id"] == first_id
        assert finished[0]["reason_code"] == "timeout"
        assert finished[0]["failed"] is True
        assert finished[0]["cancelled"] is False
        assert finished[0]["utterance_finished"] is True
        assert finished[1]["utterance_id"] == second_id
        assert finished[1]["reason_code"] == "completed"
        assert finished[1]["failed"] is False
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_tts_queue_rejects_a_complete_utterance_before_unbounded_backlog(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.speech_runtime import TTS_QUEUE_MAX_CHUNKS

    runtime, providers, events = _build_lifecycle_runtime(tmp_path)
    started = threading.Event()
    released = threading.Event()
    errors: list[dict[str, object]] = []

    class BlockingTTS:
        provider_id = "blocking"
        available = True

        def start(self) -> None:
            return None

        def speak(self, text: str, *, style: str = "natural") -> None:
            del text, style
            started.set()
            released.wait(3)

        def stop(self) -> None:
            released.set()

    providers.tts = BlockingTTS()
    events.subscribe(
        lambda event: errors.append(dict(event.payload))
        if event.type is EventType.RUNTIME_ERROR
        else None
    )
    generation = runtime._speech.current_tts_generation()
    long_message = "一" * 4_000
    try:
        first = runtime._speech.queue_speech(
            long_message,
            generation,
            "natural",
        )
        assert first
        assert started.wait(1)
        second = runtime._speech.queue_speech(
            long_message,
            generation,
            "natural",
        )
        rejected = runtime._speech.queue_speech(
            long_message,
            generation,
            "natural",
        )

        assert second
        assert rejected == ""
        assert runtime._speech._tts_queue.qsize() <= TTS_QUEUE_MAX_CHUNKS
        assert any(
            isinstance(item.get("details"), dict)
            and item["details"].get("reason_code") == "queue_full"
            for item in errors
        )
    finally:
        released.set()
        request_and_wait_for_runtime_shutdown(runtime)


def test_tts_providers_keep_stop_armed_until_explicit_start(monkeypatch) -> None:
    from lumina_lite.providers.tts import edge as edge_module
    from lumina_lite.providers.tts import sapi as sapi_module

    monkeypatch.setattr(edge_module, "edge_tts", object())
    edge_provider = edge_module.EdgeTTSProvider()
    edge_provider.stop()
    edge_provider.speak("cancelled before synthesis")
    assert edge_provider._stop_event.is_set()
    edge_provider.start()
    assert not edge_provider._stop_event.is_set()

    popen_calls: list[list[str]] = []
    monkeypatch.setattr(
        sapi_module.subprocess,
        "Popen",
        lambda command, **_kwargs: popen_calls.append(command),
    )
    sapi_provider = sapi_module.SapiTTSProvider()
    sapi_provider.start()
    sapi_provider.stop()
    sapi_provider.speak("cancelled before process creation")
    assert popen_calls == []


def test_provider_registry_places_edge_tts_temporary_audio_under_data_dir(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from lumina_lite.config.models import AppConfig
    from lumina_lite.providers.registry import ProviderRegistry

    config = AppConfig()
    config = replace(
        config,
        app=replace(config.app, data_dir=tmp_path / "data"),
        providers=replace(config.providers, tts="edge"),
    )

    registry = ProviderRegistry(config)

    assert registry.tts._temp_root == tmp_path / "data" / "cache" / "tts"


def test_edge_tts_rejects_oversized_synthesized_audio(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import asyncio
    from types import SimpleNamespace

    from lumina_lite.providers.tts import edge as edge_module

    class FakeCommunicate:
        def __init__(self, *_args, **_kwargs) -> None:
            return None

        async def save(self, path: str) -> None:
            Path(path).write_bytes(b"x" * 11)

    monkeypatch.setattr(
        edge_module,
        "edge_tts",
        SimpleNamespace(Communicate=FakeCommunicate),
    )
    monkeypatch.setattr(edge_module, "MAX_EDGE_AUDIO_BYTES", 10)
    provider = edge_module.EdgeTTSProvider(temp_root=tmp_path / "tts")
    audio_path = tmp_path / "tts" / "oversized.mp3"
    audio_path.parent.mkdir(parents=True)

    with pytest.raises(edge_module.EdgeTTSPlaybackError) as raised:
        asyncio.run(
            provider._write_audio(
                "test",
                audio_path,
                timeout_seconds=5,
            )
        )

    assert raised.value.reason_code == "audio_too_large"
    assert audio_path.stat().st_size == 11


def test_sapi_timeout_is_bounded_and_does_not_poison_next_speech(
    monkeypatch,
) -> None:
    import subprocess

    from lumina_lite.providers.tts import sapi as sapi_module

    processes: list[object] = []
    communicate_calls: list[tuple[str, float | None]] = []

    class FakeSapiProcess:
        def __init__(self, *, times_out: bool) -> None:
            self.times_out = times_out
            self.returncode: int | None = None

        def communicate(
            self,
            *,
            input: str,
            timeout: float | None = None,
        ) -> tuple[None, None]:
            communicate_calls.append((input, timeout))
            if self.times_out:
                raise subprocess.TimeoutExpired("powershell", timeout or 0)
            self.returncode = 0
            return None, None

        def poll(self) -> int | None:
            return self.returncode

    def start_process(*_args, **_kwargs):
        process = FakeSapiProcess(times_out=not processes)
        processes.append(process)
        return process

    terminated: list[object] = []

    def terminate(process) -> None:
        terminated.append(process)
        process.returncode = -9

    monkeypatch.setattr(sapi_module, "start_external_process", start_process)
    monkeypatch.setattr(sapi_module, "terminate_external_process", terminate)
    provider = sapi_module.SapiTTSProvider()

    with pytest.raises(TimeoutError, match="timed out"):
        provider.speak("第一次会超时")

    provider.speak("第二次可以正常播放")

    assert terminated == [processes[0]]
    assert [call[0] for call in communicate_calls] == [
        "第一次会超时",
        "第二次可以正常播放",
    ]
    assert all(
        timeout == sapi_module._sapi_timeout_seconds(text)
        for text, timeout in communicate_calls
    )
    assert provider._process is None


@pytest.mark.parametrize(
    ("scenario", "expected_exception", "expected_reason"),
    [
        ("completed", None, ""),
        ("cancelled", None, ""),
        ("timeout", TimeoutError, ""),
        ("invalid_media", RuntimeError, "invalid_media"),
        ("playback_error", RuntimeError, "playback_error"),
    ],
)
def test_edge_playback_distinguishes_completion_cancellation_and_failures(
    monkeypatch,
    tmp_path: Path,
    scenario: str,
    expected_exception: type[Exception] | None,
    expected_reason: str,
) -> None:
    from lumina_lite.providers.tts import edge as edge_module

    original_media_status = edge_module.QMediaPlayer.MediaStatus
    provider = edge_module.EdgeTTSProvider()

    class Signal:
        def __init__(self) -> None:
            self.callback = None

        def connect(self, callback) -> None:
            self.callback = callback

        def emit(self, *args) -> None:
            if self.callback is not None:
                self.callback(*args)

    class FakeLoop:
        def quit(self) -> None:
            return None

        def exec(self) -> None:
            return None

    class FakeTimer:
        def __init__(self) -> None:
            self.timeout = Signal()
            self.single_shot = False

        def setSingleShot(self, value: bool) -> None:
            self.single_shot = value

        def setInterval(self, _value: int) -> None:
            return None

        def start(self, *_args) -> None:
            if self.single_shot and scenario in {"timeout", "cancelled"}:
                self.timeout.emit()

        def stop(self) -> None:
            return None

    class FakeAudioOutput:
        def setVolume(self, _value: float) -> None:
            return None

    class FakePlayer:
        MediaStatus = original_media_status

        def __init__(self) -> None:
            self.mediaStatusChanged = Signal()
            self.errorOccurred = Signal()

        def setAudioOutput(self, _output) -> None:
            return None

        def setSource(self, _source) -> None:
            return None

        def errorString(self) -> str:
            return "simulated media failure"

        def play(self) -> None:
            if scenario == "completed":
                self.mediaStatusChanged.emit(self.MediaStatus.EndOfMedia)
            elif scenario == "invalid_media":
                self.mediaStatusChanged.emit(self.MediaStatus.InvalidMedia)
            elif scenario == "playback_error":
                self.errorOccurred.emit(object(), "failed")
            elif scenario == "cancelled":
                provider.stop()

        def stop(self) -> None:
            return None

    monkeypatch.setattr(edge_module, "QEventLoop", FakeLoop)
    monkeypatch.setattr(edge_module, "QTimer", FakeTimer)
    monkeypatch.setattr(edge_module, "QAudioOutput", FakeAudioOutput)
    monkeypatch.setattr(edge_module, "QMediaPlayer", FakePlayer)

    if expected_exception is None:
        provider._play_audio(tmp_path / "speech.mp3", max_seconds=1)
        return

    with pytest.raises(expected_exception) as captured:
        provider._play_audio(tmp_path / "speech.mp3", max_seconds=1)
    if expected_reason:
        assert getattr(captured.value, "reason_code", "") == expected_reason


def test_runtime_only_rejects_stt_replacement_while_stt_session_is_active(
    tmp_path: Path,
) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(
            stt="sensevoice",
            stt_model_dir=str(tmp_path / "sensevoice"),
            tts="none",
        ),
        agent=AgentSection(workspace_root=tmp_path),
    )
    runtime, providers, _events = _build_lifecycle_runtime(
        tmp_path,
        config=config,
    )

    class StartBarrierSTT:
        provider_id = "sensevoice"
        available = True

        def __init__(self) -> None:
            self.start_entered = threading.Event()
            self.release_start = threading.Event()

        def start(self) -> None:
            self.start_entered.set()
            self.release_start.wait(2)

        def stop(self) -> None:
            return None

        def transcribe(self, audio_path: str) -> str:
            return ""

        def transcribe_audio(self, audio_data) -> str:
            return ""

    stt = StartBarrierSTT()
    providers.stt = stt
    cancellation_token = runtime.stt_cancellation_token()
    start_thread = threading.Thread(
        target=runtime.start_stt_session,
        args=(cancellation_token,),
    )
    settings_errors: list[Exception] = []

    def update_settings() -> None:
        try:
            runtime.apply_config_patch({"app": {"language": "en-US"}}, persist=False)
        except Exception as exc:  # noqa: BLE001 - the assertion verifies the runtime boundary.
            settings_errors.append(exc)

    start_thread.start()
    try:
        assert stt.start_entered.wait(1)
        settings_thread = threading.Thread(target=update_settings)
        settings_thread.start()
        time.sleep(0.05)
        assert settings_thread.is_alive()

        stt.release_start.set()
        start_thread.join(timeout=2)
        settings_thread.join(timeout=2)

        assert runtime.stt_session_active()
        assert settings_errors == []
        assert runtime.config.app.language == "en-US"
        runtime.update_agent_settings(mode="agent")
        assert runtime.config.agent.mode == "agent"
        with pytest.raises(RuntimeError, match="voice input session is active"):
            runtime.apply_config_patch(
                {"providers": {"stt": "none"}},
                persist=False,
            )

        runtime.finish_stt_session()
        runtime.apply_config_patch(
            {"providers": {"stt": "none"}},
            persist=False,
        )
        assert runtime.config.providers.stt == "none"
    finally:
        stt.release_start.set()
        runtime.finish_stt_session()
        request_and_wait_for_runtime_shutdown(runtime)


def test_turn_token_cancelled_before_worker_submit_never_calls_llm(tmp_path: Path) -> None:
    runtime, providers, _events = _build_lifecycle_runtime(tmp_path)

    class CountingLLM:
        provider_id = "counting"
        context_window_tokens = DEFAULT_CONTEXT_WINDOW_TOKENS
        max_output_tokens = DEFAULT_MAX_OUTPUT_TOKENS

        def __init__(self) -> None:
            self.calls = 0

        def start(self) -> None:
            return None

        def generate_reply(self, context, pack):
            self.calls += 1
            return role_envelope_for(pack, "done")

        def stream_reply(self, context, pack):
            self.calls += 1
            yield "done"

        def stop(self) -> None:
            return None

    llm = CountingLLM()
    providers.llm = llm
    release_submit = threading.Event()
    token = runtime.turn_cancellation_token()
    worker = threading.Thread(
        target=lambda: (
            release_submit.wait(2),
            runtime.submit_user_text("cancelled", cancellation_token=token),
        )
    )
    worker.start()

    try:
        runtime.interrupt()
        release_submit.set()
        worker.join(timeout=2)

        assert not worker.is_alive()
        assert llm.calls == 0

        runtime.submit_user_text("next turn")
        assert llm.calls == 1
    finally:
        release_submit.set()
        request_and_wait_for_runtime_shutdown(runtime)


def test_runtime_avatar_switch_keeps_director_and_rebuilds_role_identity(
    tmp_path: Path,
) -> None:
    runtime, providers, _events = _build_lifecycle_runtime(tmp_path)
    director = runtime._avatar
    default_manifest = load_avatar_manifest(
        package_asset_path("avatars", "default", "avatar.json")
    )
    director.set_sprite_player(SpritePlayer(default_manifest))

    class PromptCaptureLLM:
        provider_id = "prompt_capture"
        context_window_tokens = DEFAULT_CONTEXT_WINDOW_TOKENS
        max_output_tokens = DEFAULT_MAX_OUTPUT_TOKENS

        def __init__(self) -> None:
            self.identity_names: list[str] = []

        def start(self) -> None:
            return None

        def generate_reply(self, context, pack):
            role_context = json.loads(pack.companion_state)
            self.identity_names.append(role_context["identity"]["companion_name"])
            return role_envelope_for(pack, "ok")

        def stream_reply(self, context, pack):
            yield self.generate_reply(context, pack)

        def stop(self) -> None:
            return None

    llm = PromptCaptureLLM()
    providers.llm = llm

    try:
        runtime.apply_config_patch(
            {"companion": {"avatar_id": "default"}},
            persist=False,
        )
        runtime.submit_user_text("before switch")
        runtime.apply_config_patch(
            {"companion": {"avatar_id": "yexi"}},
            persist=False,
        )
        runtime.submit_user_text("after switch")
        runtime.apply_config_patch(
            {"companion": {"display_name": "小夜"}},
            persist=False,
        )
        runtime.submit_user_text("after rename")

        assert runtime._avatar is director
        assert director.display_name == "小夜"
        assert llm.identity_names == ["Lumina", "夜希", "小夜"]
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_user_runtime_exposes_only_selected_cli_boundary(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(cli_id="lumina_cli", workspace_root=tmp_path),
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

    try:
        assert runtime._services.agent_runtime.available_tools() == ["lumina_cli"]
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_runtime_records_turn_to_json_history(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path),
    )
    events = EventBus()
    seen: list[EventType] = []
    payloads: dict[EventType, list[dict[str, object]]] = {}

    def capture(event) -> None:
        seen.append(event.type)
        payloads.setdefault(event.type, []).append(dict(event.payload))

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

    runtime.start()
    runtime.submit_user_text("hello", parent_trace_id="trace-stt-source")

    history_files = list((tmp_path / "memory" / "history").glob("*.jsonl"))
    assert history_files
    raw_text = history_files[0].read_text(encoding="utf-8")
    item = json.loads(raw_text.splitlines()[0])
    assert item["user_message"] == "hello"
    assert item["user_id"] == "default_user"
    started = payloads[EventType.TURN_STARTED][-1]
    finished = payloads[EventType.TURN_FINISHED][-1]
    recorded = payloads[EventType.MEMORY_TURN_RECORDED][-1]
    assert started["trace_id"] == finished["trace_id"]
    assert started["turn_id"] == finished["turn_id"] == recorded["turn_id"] == item["id"]
    assert started["session_id"] == finished["session_id"] == item["session_id"]
    assert item["trace_id"] == started["trace_id"]
    assert item["parent_trace_id"] == "trace-stt-source"
    assert started["parent_trace_id"] == finished["parent_trace_id"] == "trace-stt-source"
    assert "Tester" in item["assistant_message"]
    assert EventType.TURN_STARTED in seen
    assert EventType.MEMORY_TURN_RECORDED in seen


def test_normal_runtime_turn_writes_terminal_state_only_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        ai=AiSection(chat_profile_id="builtin:echo"),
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
    counts = {"complete": 0, "fail": 0, "interrupt": 0}
    original_complete = memory.turns._history.complete_turn
    original_fail = memory.turns._history.fail_turn

    def counted_complete(*args, **kwargs):
        counts["complete"] += 1
        return original_complete(*args, **kwargs)

    def counted_fail(*args, **kwargs):
        status = str(kwargs.get("status") or "")
        counts["interrupt" if status == "interrupted" else "fail"] += 1
        return original_fail(*args, **kwargs)

    monkeypatch.setattr(memory.turns._history, "complete_turn", counted_complete)
    monkeypatch.setattr(memory.turns._history, "fail_turn", counted_fail)
    try:
        runtime.submit_user_text("只做一次终态写入。")
    finally:
        request_and_wait_for_runtime_shutdown(runtime)

    assert counts == {"complete": 1, "fail": 0, "interrupt": 0}
    assert memory.list_recent_turns(1)[0]["status"] == "completed"


def test_turn_begin_failure_rejects_and_returns_original_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path),
    )
    events = EventBus()
    observed = []
    events.subscribe(observed.append)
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
    monkeypatch.setattr(
        memory.turns,
        "begin",
        lambda **_kwargs: (_ for _ in ()).throw(OSError("history unavailable")),
    )
    original_message = "这条原文必须回到输入框。"
    try:
        runtime.submit_user_text(original_message)
    finally:
        request_and_wait_for_runtime_shutdown(runtime)

    rejected = [
        event
        for event in observed
        if event.type is EventType.TURN_REJECTED
    ]
    assert rejected[-1].payload["reason"] == "turn_persistence_failed"
    assert rejected[-1].payload["message"] == original_message
    assert not any(event.type is EventType.TURN_FAILED for event in observed)
    assert not any(event.type is EventType.TURN_FINISHED for event in observed)
    restarted = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    assert restarted.list_recent_turns(10) == []


def test_terminal_storage_failure_still_publishes_error_and_restart_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path),
    )
    events = EventBus()
    failures: list[dict[str, object]] = []
    events.subscribe(
        lambda event: failures.append(dict(event.payload))
        if event.type is EventType.TURN_FAILED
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
    monkeypatch.setattr(
        memory.turns._history,
        "complete_turn",
        lambda *_args, **_kwargs: (
            _ for _ in ()
        ).throw(OSError("complete unavailable")),
    )
    monkeypatch.setattr(
        memory.turns._history,
        "fail_turn",
        lambda *_args, **_kwargs: (
            _ for _ in ()
        ).throw(OSError("failure unavailable")),
    )
    runtime.submit_user_text("终态写盘失败也不能吞掉可见错误。")

    assert len(failures) == 1
    assert failures[0]["kind"] == "unexpected"
    assert failures[0]["persistence_error"] == "OSError"
    pending = memory.list_recent_turns(1)[0]
    assert pending["status"] == "pending"
    pending_id = str(pending["id"])
    request_and_wait_for_runtime_shutdown(runtime)

    restart_events = EventBus()
    restarted_memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=restart_events,
        recent_turn_limit=20,
    )
    restarted_runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=restart_events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=restart_events,
            memory=restarted_memory,
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(restart_events),
    )
    try:
        recovered = restarted_memory.list_recent_turns(1)[0]
        assert recovered["id"] == pending_id
        assert recovered["status"] == "interrupted"
        assert pending_id in restarted_memory.recovered_turn_ids
    finally:
        request_and_wait_for_runtime_shutdown(restarted_runtime)


def test_runtime_speaks_completed_reply_as_one_utterance(tmp_path: Path) -> None:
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
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = MultiSentenceLLMProvider()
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

    runtime.submit_user_text("hello")

    deadline = time.time() + 2
    while not providers.tts.spoken and time.time() < deadline:
        time.sleep(0.01)

    assert providers.tts.spoken == ["你好呀！有什么可以帮你的吗？"]

def test_speech_chunks_keep_short_reply_and_split_long_reply() -> None:
    short = "你好呀！有什么可以帮你的吗？"
    long = (
        "第一段先接住你的状态，不急着把所有事情都塞给你。"
        "第二句会把最重要的方向说清楚，让你知道现在不用同时处理十件事。"
        "第三句只给一个很小的下一步，保证你能马上开始。"
        "第四句会停一下，让语音有呼吸感。"
        "\n\n"
        "另一个段落会单独读出来，这样语音不会像一整块日志压过来。"
    )

    chunks = speech_chunks(long)

    assert speech_chunks(short) == [short]
    assert len(chunks) >= 3
    assert chunks[0].startswith("第一段先接住")
    assert chunks[-1] == "另一个段落会单独读出来，这样语音不会像一整块日志压过来。"
    assert all(len(chunk) <= 180 for chunk in chunks)


def test_role_gate_rejects_stage_directions_before_display_or_tts() -> None:
    from lumina_lite.companion.role.gate import TurnEnvelopeError, parse_turn_envelope
    from lumina_lite.companion.speech_pipeline import clean_spoken_text

    payload = json.dumps(
        {
            "route": "conversation",
            "dialogue_act": "respond",
            "user_need": "information",
            "response_mode": "answer",
            "speech": "（轻轻点头）台风天要当心。",
            "grounding": {"claims": [], "uncertain_points": []},
            "task": None,
            "task_control": None,
            "memory_intent": None,
        },
        ensure_ascii=False,
    )
    with pytest.raises(TurnEnvelopeError):
        parse_turn_envelope(
            payload,
            evidence_ids=frozenset(),
            runtime_ids=frozenset(),
            conversation_ids=frozenset(),
            agent_enabled=False,
            display_name="夜希",
        )
    assert clean_spoken_text("台风天要当心。") == "台风天要当心。"


def test_turn_kernel_uses_positive_direct_speech_contract() -> None:
    from lumina_lite.companion.role.contracts import CONVERSATION_TURN_KERNEL

    assert "直接说出口" in CONVERSATION_TURN_KERNEL
    assert "不要" not in CONVERSATION_TURN_KERNEL


def test_spoken_text_no_longer_silently_rewrites_role_output() -> None:
    from lumina_lite.companion.speech_pipeline import clean_spoken_text

    source = "建议使用 Python（3.10 或更高版本）。"
    assert clean_spoken_text(source) == source


def test_spoken_text_preserves_ampersand_content() -> None:
    from lumina_lite.companion.speech_pipeline import clean_spoken_text

    assert clean_spoken_text("R&D 与 A&B 都要原样朗读。") == "R&D 与 A&B 都要原样朗读。"


def test_spoken_text_removes_emoji_and_joiners_without_changing_display_text() -> None:
    from lumina_lite.companion.speech_pipeline import clean_spoken_text

    displayed = "已经放好啦💕🙂！一家人👨‍👩‍👧‍👦，编号1️⃣也不读图标。"

    assert clean_spoken_text(displayed) == "已经放好啦！一家人，编号也不读图标。"


def test_motion_hint_uses_last_tag_and_maps_neutral_to_idle() -> None:
    from lumina_lite.companion.speech_pipeline import motion_hint_from_text

    assert motion_hint_from_text("[thinking]先想想，[happy]想到了。") == "happy"
    assert motion_hint_from_text("<|HAPPY|>说完了（neutral）") == "idle"


def test_runtime_uses_role_harness_instead_of_legacy_visible_reply_prompt(tmp_path: Path) -> None:
    runtime, _providers, _events = _build_lifecycle_runtime(tmp_path)
    try:
        from lumina_lite.companion.role.contracts import CONVERSATION_TURN_KERNEL

        assert runtime._services.role_harness is not None
        assert "不要" not in CONVERSATION_TURN_KERNEL
        assert "用户可见回复协议" not in CONVERSATION_TURN_KERNEL
        assert not hasattr(runtime, "_effective_chat_system_prompt")
    finally:
        request_and_wait_for_runtime_shutdown(runtime)

def test_runtime_publishes_validated_role_envelope_atomically(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    deltas: list[str] = []
    events.subscribe(
        lambda event: deltas.append(str(event.payload.get("content") or ""))
        if event.type is EventType.ASSISTANT_MESSAGE_DELTA
        else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = SlowStreamingLLMProvider()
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

    runtime.submit_user_text("hello")

    assert deltas == ["first second third"]
    assert list((tmp_path / "memory" / "history").glob("*.jsonl"))


def test_runtime_only_blocks_config_that_replaces_active_turn_services(
    tmp_path: Path,
) -> None:
    class BlockingLLM:
        provider_id = "blocking"
        context_window_tokens = DEFAULT_CONTEXT_WINDOW_TOKENS
        max_output_tokens = DEFAULT_MAX_OUTPUT_TOKENS

        def __init__(self) -> None:
            self.started = threading.Event()
            self.release = threading.Event()

        def start(self) -> None:
            return None

        def generate_reply(self, context, pack):
            if pack.request_purpose == "conversation_turn":
                self.started.set()
                self.release.wait(2)
                return role_envelope_for(pack, "done")
            return role_envelope_for(pack, "done")

        def stream_reply(self, context, pack):
            yield self.generate_reply(context, pack)

        def stop(self) -> None:
            self.release.set()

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
    blocking = BlockingLLM()
    providers.llm = blocking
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
    thread = threading.Thread(target=lambda: runtime.submit_user_text("hello"))
    thread.start()
    assert blocking.started.wait(1)
    assert runtime.turn_active()

    runtime.apply_config_patch({"app": {"language": "en-US"}}, persist=False)
    assert runtime.config.app.language == "en-US"
    assert thread.is_alive()
    assert runtime._services.providers.llm is blocking

    with pytest.raises(RuntimeError, match="while a turn is running"):
        runtime.apply_config_patch(
            {"companion": {"system_prompt": "新的角色说明"}},
            persist=False,
        )

    blocking.release.set()
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert not runtime.turn_active()
    config_audit_path = tmp_path / "audit" / "config_changes.jsonl"
    config_audit = json.loads(config_audit_path.read_text(encoding="utf-8").splitlines()[-1])
    assert config_audit["operation"] == "config_change"
    assert config_audit["trace_id"].startswith("trace_config_")
    assert config_audit["persisted"] is False
    assert any(change["field"] == "app.language" for change in config_audit["changes"])
    request_and_wait_for_runtime_shutdown(runtime)


def test_inflight_reply_survives_inactive_profile_and_tts_updates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    class BlockingLifecycleLLM:
        provider_id = "profile_active_chat"
        context_window_tokens = 16_384
        max_output_tokens = 2_048

        def __init__(self) -> None:
            self.entered = threading.Event()
            self.release = threading.Event()
            self.start_count = 0
            self.stop_count = 0

        def start(self) -> None:
            self.start_count += 1

        def generate_reply(self, context, pack) -> str:
            del context
            if pack.request_purpose == "conversation_turn":
                self.entered.set()
                assert self.release.wait(2)
            return role_envelope_for(pack, "原回复完整完成")

        def stream_reply(self, context, pack):
            yield self.generate_reply(context, pack)

        def stop(self) -> None:
            self.stop_count += 1
            self.release.set()

    class RecordingTTS:
        provider_id = "sapi"
        available = True

        def __init__(self) -> None:
            self.started = 0
            self.stopped = 0
            self.spoken: list[str] = []
            self.spoken_event = threading.Event()

        def start(self) -> None:
            self.started += 1

        def speak(self, text: str, *, style: str = "natural") -> None:
            del style
            self.spoken.append(text)
            self.spoken_event.set()

        def stop(self) -> None:
            self.stopped += 1

    config, active_profile, inactive_profile = _hot_update_config(tmp_path)
    runtime, providers, _events = _build_lifecycle_runtime(
        tmp_path,
        config=config,
    )
    blocking_llm = BlockingLifecycleLLM()
    providers.llm = blocking_llm
    runtime._services.role_harness._providers = providers
    runtime._services.conversation_curator._provider = blocking_llm
    original_agent_runtime = runtime._services.agent_runtime
    original_role_harness = runtime._services.role_harness
    replacement_tts = RecordingTTS()
    monkeypatch.setattr(
        ProviderRegistry,
        "_create_tts",
        lambda _registry, _provider_id: replacement_tts,
    )
    turn_thread = threading.Thread(
        target=runtime.submit_user_text,
        args=("保持这条回复继续运行",),
    )
    turn_thread.start()
    try:
        assert blocking_llm.entered.wait(1)
        updated_inactive = replace(
            inactive_profile,
            chat_model="inactive-model-v2",
            execution_model="inactive-execution-model-v2",
        )
        runtime.apply_config_patch(
            {
                "ai": {
                    "profiles": (
                        active_profile,
                        updated_inactive,
                    )
                }
            },
            persist=False,
        )

        assert runtime.config.ai.profiles[1] == updated_inactive
        assert runtime._services.providers is providers
        assert runtime._services.providers.llm is blocking_llm
        assert runtime._services.agent_runtime is original_agent_runtime
        assert runtime._services.role_harness is original_role_harness
        assert blocking_llm.start_count == 1
        assert blocking_llm.stop_count == 0
        assert turn_thread.is_alive()

        runtime.apply_config_patch(
            {"providers": {"tts": "sapi"}},
            persist=False,
        )

        assert runtime._services.providers.llm is blocking_llm
        assert runtime._services.providers.tts is replacement_tts
        assert runtime._speech._providers.tts is replacement_tts
        assert blocking_llm.stop_count == 0
        assert turn_thread.is_alive()
        generation = runtime._speech.current_tts_generation()
        utterance_id = runtime._speech.queue_speech(
            "热更新后的语音可以使用",
            generation,
            "natural",
        )
        assert utterance_id
        assert replacement_tts.spoken_event.wait(1)
        assert replacement_tts.spoken == ["热更新后的语音可以使用"]
        assert replacement_tts.started == 1

        updated_active = replace(active_profile, chat_model="active-model-v2")
        with pytest.raises(RuntimeError, match="while a turn is running"):
            runtime.apply_config_patch(
                {
                    "ai": {
                        "profiles": (
                            updated_active,
                            updated_inactive,
                        )
                    }
                },
                persist=False,
            )
        assert runtime.config.ai.profiles[0] == active_profile
        assert blocking_llm.stop_count == 0
        assert turn_thread.is_alive()
    finally:
        blocking_llm.release.set()
        turn_thread.join(timeout=2)
        request_and_wait_for_runtime_shutdown(runtime)

    assert not turn_thread.is_alive()


def test_idle_active_chat_change_stops_old_provider_and_uses_new_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    class OldLifecycleLLM(NoopLLMRequestLifecycle):
        provider_id = "profile_active_chat"
        context_window_tokens = 16_384
        max_output_tokens = 2_048

        def __init__(self) -> None:
            self.stop_count = 0

        def stop(self) -> None:
            self.stop_count += 1

    class NewLifecycleLLM:
        provider_id = "profile_active_chat"
        context_window_tokens = 16_384
        max_output_tokens = 2_048

        def __init__(self) -> None:
            self.start_count = 0
            self.generate_count = 0
            self.stop_count = 0

        def start(self) -> None:
            self.start_count += 1

        def generate_reply(self, context, pack) -> str:
            del context
            self.generate_count += 1
            return role_envelope_for(pack, "来自新连接")

        def stream_reply(self, context, pack):
            yield self.generate_reply(context, pack)

        def stop(self) -> None:
            self.stop_count += 1

    config, active_profile, inactive_profile = _hot_update_config(tmp_path)
    runtime, providers, events = _build_lifecycle_runtime(
        tmp_path,
        config=config,
    )
    old_llm = OldLifecycleLLM()
    providers.llm = old_llm
    runtime._services.role_harness._providers = providers
    runtime._services.conversation_curator._provider = old_llm
    old_agent_runtime = runtime._services.agent_runtime
    old_tts = runtime._services.providers.tts
    new_llm = NewLifecycleLLM()
    monkeypatch.setattr(
        ProviderRegistry,
        "_create_llm",
        lambda _registry: new_llm,
    )
    deltas: list[str] = []
    events.subscribe(
        lambda event: deltas.append(str(event.payload.get("content") or ""))
        if event.type is EventType.ASSISTANT_MESSAGE_DELTA
        else None
    )
    try:
        updated_active = replace(active_profile, chat_model="active-model-v2")
        runtime.apply_config_patch(
            {
                "ai": {
                    "profiles": (
                        updated_active,
                        inactive_profile,
                    )
                }
            },
            persist=False,
        )

        assert old_llm.stop_count == 1
        assert runtime._services.providers.llm is new_llm
        assert runtime._services.agent_runtime is old_agent_runtime
        assert runtime._services.providers.tts is old_tts

        runtime.submit_user_text("确认新连接")

        assert new_llm.start_count == 1
        assert new_llm.generate_count == 1
        assert deltas == ["来自新连接"]
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_runtime_uses_role_envelope_as_the_only_affect_and_avatar_source(tmp_path: Path) -> None:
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
    context_pack_events: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type is EventType.ROLE_TURN_DECIDED:
            role_turns.append(event.payload)
        if event.type is EventType.CONTEXT_PACK_BUILT:
            context_pack_events.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = CompanionStateCaptureLLMProvider(affect="sad")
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

    runtime.submit_user_text("我今天有点焦虑，也有点难受。")

    assert role_turns
    assert role_turns[-1]["route"] == "conversation"
    assert role_turns[-1]["dialogue_act"] == "respond"
    assert role_turns[-1]["affect"] == "sad"
    assert context_pack_events[-1]["phase"] == "conversation_turn"
    assert context_pack_events[-1]["request_purpose"] == "conversation_turn"
    assert context_pack_events[-1]["section_present"]["companion_state"] is True
    assert context_pack_events[-1]["section_lengths"]["companion_state"] > 0
    assert "recent_turns" in context_pack_events[-1]["section_lengths"]
    assert len(str(context_pack_events[-1]["previews"]["companion_state"])) <= 160
    assert providers.llm.last_companion_state is not None
    role_context = json.loads(providers.llm.last_companion_state)
    assert (
        role_context["sources"]["current_message"]["content"]
        == "见当前 user message"
    )
    assert role_context["character_axes"]["warmth"] == 0.0
    assert "contract" in role_context

def test_runtime_uses_existing_curated_preferences_on_later_turn(tmp_path: Path) -> None:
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
    runtime.create_memory_item(category="relationship", content="关系定位：用户希望夜希像长期伙伴。")
    runtime.create_memory_item(category="preference", content="用户偏好：默认用中文直接说重点。")

    runtime.submit_user_text("下一步怎么做？")

    evidence = runtime._services.role_harness._evidence.evidence_for("下一步怎么做？")
    evidence_text = "\n".join(item.content for item in evidence)
    assert "长期伙伴" in evidence_text
    assert "默认用中文直接说重点" in evidence_text

def test_runtime_uses_existing_curated_interaction_contract_on_later_echo_turn(tmp_path: Path) -> None:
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
    role_turns: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type is EventType.ROLE_TURN_DECIDED:
            role_turns.append(event.payload)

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
        category="relationship",
        content="相处反馈：避免工单口吻，先接住用户状态，再给建议或步骤。",
    )

    runtime.submit_user_text("下一步具体怎么做？")

    assert role_turns[-1]["route"] == "conversation"
    assert "relationship_observation" not in role_turns[-1]
    assert role_turns[-1]["user_need"] == "connection"
    assert role_turns[-1]["response_mode"] == "engage"
    evidence = runtime._services.role_harness._evidence.evidence_for("下一步具体怎么做？")
    assert any("避免工单口吻" in item.content for item in evidence)
    assert "relationship" in role_turns[-1]["role_state"]

def test_runtime_uses_recent_turns_on_later_echo_turn(tmp_path: Path) -> None:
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
    events.subscribe(
        lambda event: replies.append(str(event.payload.get("content") or ""))
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED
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

    runtime.submit_user_text("今天先聊一个没有长期记忆标记的话题。")
    runtime.submit_user_text("刚才我们说到哪了？")

    conversation = runtime._services.role_harness._evidence.conversation()
    assert any(message.content == "今天先聊一个没有长期记忆标记的话题。" for message in conversation)
    assert any(message.content == "刚才我们说到哪了？" for message in conversation)

def test_provider_definitions_keep_protocol_surfaces_separate() -> None:
    deepseek = get_provider_definition("deepseek")
    assert deepseek is not None
    assert deepseek.chat_endpoint.endswith("/chat/completions")
    assert deepseek.anthropic_base_url.endswith("/anthropic")
    assert deepseek.openai_base_url == "https://api.deepseek.com"
    assert deepseek.chat_endpoint != deepseek.anthropic_base_url
    assert deepseek.execution_model == "deepseek-v4-pro"
def test_runtime_strips_protocol_tokens_and_extended_emotion_tags(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    messages: list[str] = []
    motions: list[str] = []
    events.subscribe(
        lambda event: messages.append(str(event.payload.get("content") or ""))
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED
        else None
    )
    events.subscribe(
        lambda event: motions.append(str(event.payload.get("motion") or ""))
        if event.type is EventType.AVATAR_MOTION_REQUESTED
        else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = ProtocolMarkupLLMProvider()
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

    runtime.submit_user_text("hello")

    assert "happy" in motions
    assert messages == ["我在这里。"]
    assert memory.list_recent_turns(1)[0]["assistant_message"] == "我在这里。"

def test_runtime_exposes_paginated_continuous_history(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory", recent_turn_limit=20),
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

    runtime.submit_user_text("one")
    runtime.submit_user_text("two")
    runtime.submit_user_text("three")
    recent = runtime.recent_history(2)
    earlier = runtime.recent_history(2, before=str(recent[0]["time"]))

    assert [turn["user_message"] for turn in recent] == ["two", "three"]
    assert [turn["user_message"] for turn in earlier] == ["one"]

def test_default_lite_checks_include_desktop_smoke() -> None:
    checks = {check.name: check for check in default_lite_checks()}

    desktop_smoke = checks["desktop_smoke"]

    assert desktop_smoke.action.tool == "run_command"
    assert desktop_smoke.action.arguments["command"] == [
        sys.executable,
        "-m",
        "lumina_lite.smoke",
    ]
    assert checks["compile"].action.arguments["command"] == [
        sys.executable,
        "-m",
        "compileall",
        "-q",
        "lumina_lite",
        "scripts",
        "tests",
    ]
    assert checks["ruff"].action.arguments["command"] == [
        sys.executable,
        "-m",
        "ruff",
        "check",
        "lumina_lite",
        "scripts",
        "tests",
    ]
    assert checks["mypy"].action.arguments["command"] == [
        sys.executable,
        "-m",
        "mypy",
        "lumina_lite",
    ]
    assert checks["runtime_tests"].action.arguments["command"][0] == sys.executable
    assert "env" not in desktop_smoke.action.arguments
    assert list(checks) == [
        "worktree_status",
        "compile",
        "ruff",
        "mypy",
        "runtime_tests",
        "desktop_smoke",
        "no_old_multimodal_runtime",
        "documentation_boundaries",
    ]
    docs_check = checks["documentation_boundaries"]
    assert docs_check.action.arguments["success_exit_codes"] == [1]
    old_runtime_pattern = checks["no_old_multimodal_runtime"].action.arguments[
        "command"
    ][2]
    assert re.search(old_runtime_pattern, "revision") is None
    assert re.search(old_runtime_pattern, "chat_verification_revision") is None
    assert re.search(old_runtime_pattern, "vis" + "ion") is not None
    assert re.search(old_runtime_pattern, "None" + "Vis" + "ionProvider") is not None

def test_runtime_reports_llm_error_without_raising(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    errors: list[dict[str, object]] = []
    events.subscribe(
        lambda event: errors.append(dict(event.payload))
        if event.type is EventType.TURN_FAILED
        else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = BrokenLLMProvider()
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

    runtime.submit_user_text("hello")

    assert errors
    assert errors[0]["kind"] == "unexpected"
    assert "broken llm" in str(errors[0]["detail"])
    assert str(errors[0]["turn_id"]).startswith("turn_")
    failed = runtime.recent_history(1)[0]
    assert failed["user_message"] == "hello"
    assert failed["assistant_message"] == ""
    assert failed["status"] == "failed"
    assert failed["failure"]["kind"] == "unexpected"

    restarted_memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    restarted = restarted_memory.list_recent_turns(1)[0]
    assert restarted["id"] == failed["id"]
    assert restarted["status"] == "failed"
    assert restarted["failure"]["detail"] == "broken llm"


def test_unfinished_turn_is_recovered_as_interrupted_from_markdown_source(
    tmp_path: Path,
) -> None:
    memory_root = tmp_path / "memory"
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        avatar_id="yexi",
        session_id="crashed-session",
        turn_id="turn_crashed_after_input",
    )
    first = MemoryService(
        store=MarkdownMemoryStore(memory_root),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )

    assert first.turns.begin(context=context, user_message="这条输入不能丢") == context.turn_id

    restarted = MemoryService(
        store=MarkdownMemoryStore(memory_root),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    restarted.recover_incomplete_turns_at_startup()
    recovered = restarted.list_recent_turns(1)[0]

    assert restarted.recovered_turn_ids == (context.turn_id,)
    assert recovered["user_message"] == "这条输入不能丢"
    assert recovered["status"] == "interrupted"
    assert recovered["failure"]["kind"] == "application_restart"


def test_memory_service_construction_never_masquerades_as_application_restart(
    tmp_path: Path,
) -> None:
    memory_root = tmp_path / "memory"
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        avatar_id="yexi",
        session_id="active-session",
        turn_id="turn_still_running",
    )
    active = MemoryService(
        store=MarkdownMemoryStore(memory_root),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    active.turns.begin(context=context, user_message="这个回合仍在运行")

    hot_candidate = MemoryService(
        store=MarkdownMemoryStore(memory_root),
        event_bus=EventBus(),
        recent_turn_limit=50,
    )

    assert hot_candidate.recovered_turn_ids == ()
    assert hot_candidate.list_recent_turns(1)[0]["status"] == "pending"
    assert active.turns.complete(context.turn_id, "正常完成") is True
    assert hot_candidate.list_recent_turns(1)[0]["status"] == "completed"


def test_persisted_timestamps_remain_monotonic_after_restart_and_clock_rollback(
    tmp_path: Path,
) -> None:
    from datetime import datetime, timezone

    memory_root = tmp_path / "memory"
    store = MarkdownMemoryStore(memory_root)
    store.ensure_initialized()
    future = datetime(2099, 1, 1, tzinfo=timezone.utc)
    store.history.append_turn(
        context=CompanionContext(
            user_id="tester",
            user_name="Tester",
            avatar_id="yexi",
            session_id="future-session",
            turn_id="turn_future_seed",
        ),
        user_message="future user",
        assistant_message="future assistant",
        created_at=future,
    )
    store.append_memory_item(
        category="profile",
        content="future memory",
        created_at=future,
    )

    restarted = MemoryService(
        store=MarkdownMemoryStore(memory_root),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    restarted.turns.record_completed(
        context=CompanionContext(
            user_id="tester",
            user_name="Tester",
            avatar_id="yexi",
            session_id="after-restart",
            turn_id="turn_after_clock_rollback",
        ),
        user_message="new user",
        assistant_message="new assistant",
    )
    new_memory_id = restarted.create_memory_item(
        category="profile",
        content="new memory",
    )
    turns = {
        str(turn["id"]): datetime.fromisoformat(str(turn["time"]))
        for turn in restarted.list_recent_turns(10)
    }
    memories = {
        str(item["id"]): datetime.fromisoformat(str(item["created_at"]))
        for item in restarted.memory_items_page(
            status="",
            page=1,
            page_size=200,
        )["items"]
    }

    assert turns["turn_after_clock_rollback"] > future
    assert memories[new_memory_id] > future


def test_malformed_companion_section_cannot_replace_yexi_defaults(tmp_path: Path) -> None:
    config_path = tmp_path / "malformed-companion.toml"
    config_path.write_text(
        """
companion = "broken"
""".strip(),
        encoding="utf-8",
    )

    loaded = load_config(config_path)

    assert loaded.config_recovery.recovered is True
    assert loaded.config_recovery.reason == "invalid_fields"
    assert loaded.config_recovery.invalid_fields == ("companion",)
    assert loaded.companion.avatar_id == "yexi"
    assert loaded.companion.system_prompt == DEFAULT_CONFIG["companion"]["system_prompt"]
    assert loaded.ai.chat_profile_id == DEFAULT_CONFIG["ai"]["chat_profile_id"]

def test_custom_companion_prompt_is_not_migrated(tmp_path: Path) -> None:
    config_path = tmp_path / "custom-prompt.toml"
    config_path.write_text(
        """
[companion]
system_prompt = "你是我的自定义长期伙伴。"
""".strip(),
        encoding="utf-8",
    )

    loaded = load_config(config_path)

    assert loaded.companion.system_prompt == "你是我的自定义长期伙伴。"


def test_empty_companion_prompt_leaves_role_identity_unseeded(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(system_prompt=""),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path / "workspace"),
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

    assert runtime._services.role_harness._display_name == "夜希"
    assert runtime._services.role_harness._identity_notes == ""


def test_custom_companion_notes_render_inside_role_identity_data(tmp_path: Path) -> None:
    runtime, _providers, _events = _build_lifecycle_runtime(tmp_path)
    try:
        runtime.apply_config_patch(
            {"companion": {"system_prompt": "我的名字是{$name}。"}},
            persist=False,
        )
        assert runtime._services.role_harness._identity_notes == "我的名字是夜希。"

        runtime.apply_config_patch(
            {"companion": {"system_prompt": "完全由用户定义的提示。"}},
            persist=False,
        )
        assert runtime._services.role_harness._identity_notes == "完全由用户定义的提示。"
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_config_patch_rejects_unknown_character_without_committing(tmp_path: Path) -> None:
    runtime, _providers, _events = _build_lifecycle_runtime(tmp_path)
    previous = runtime.config
    try:
        with pytest.raises(ValueError, match="not registered"):
            runtime.apply_config_patch(
                {"companion": {"avatar_id": "missing-character"}},
                persist=False,
            )

        assert runtime.config == previous
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_config_patch_keeps_old_service_graph_when_candidate_build_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lumina_lite.companion.runtime_service_graph as service_graph_module

    runtime, _providers, _events = _build_lifecycle_runtime(tmp_path)
    previous = runtime.config
    previous_providers = runtime._services.providers

    def fail_provider_build(
        _cls,
        _config: AppConfig,
        _current: ProviderRegistry,
        **_kwargs,
    ) -> ProviderRegistry:
        raise RuntimeError("candidate provider failed")

    monkeypatch.setattr(
        service_graph_module.ProviderRegistry,
        "reconfigured",
        classmethod(fail_provider_build),
    )
    try:
        with pytest.raises(RuntimeError, match="candidate provider failed"):
            runtime.apply_config_patch(
                {"providers": {"tts": "edge"}},
                persist=False,
            )

        assert runtime.config == previous
        assert runtime._services.providers is previous_providers
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_candidate_build_failure_does_not_interrupt_real_curator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lumina_lite.companion.runtime_config_coordinator as coordinator_module

    runtime, _providers, _events = _build_lifecycle_runtime(tmp_path)
    previous = runtime.config
    previous_services = runtime._services
    first_generate_entered = threading.Event()
    release = threading.Event()

    class BlockingCuratorProvider(NoopLLMRequestLifecycle):
        provider_id = "blocking_curator"
        context_window_tokens = 16_384
        max_output_tokens = 2_048

        def __init__(self) -> None:
            self.generate_count = 0

        def generate_reply(self, context, pack) -> str:
            del context, pack
            self.generate_count += 1
            if self.generate_count == 1:
                first_generate_entered.set()
                assert release.wait(2)
            return (
                '{"memory_operations":[],"role_observations":[],'
                '"tendency_operations":[]}'
            )

        def stream_reply(self, context, pack):
            yield self.generate_reply(context, pack)

        def stop(self) -> None:
            release.set()

    provider = BlockingCuratorProvider()
    previous_services.providers.llm = provider
    previous_services.conversation_curator._provider = provider
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        avatar_id="yexi",
        session_id=runtime.session_id,
        turn_id="turn_curator_service_change",
    )
    previous_services.turns.begin(context, "请记住这个真实回合。")
    assert previous_services.turns.complete(context, "我收到了。")
    runtime._runtime_memory.schedule_curation(force=True)
    assert first_generate_entered.wait(2)

    def fail_while_curator_is_live(*args, **kwargs):
        del args, kwargs
        thread = runtime._runtime_memory._curation_thread
        assert thread is not None and thread.is_alive()
        assert not release.is_set()
        raise RuntimeError("candidate build failed while old curator remained live")

    monkeypatch.setattr(
        coordinator_module,
        "prepare_service_graph_update",
        fail_while_curator_is_live,
    )
    try:
        with pytest.raises(
            RuntimeError,
            match="candidate build failed while old curator remained live",
        ):
            runtime.apply_config_patch(
                {"providers": {"tts": "sapi"}},
                persist=False,
            )

        assert runtime.config == previous
        assert runtime._services is previous_services
        thread = runtime._runtime_memory._curation_thread
        assert thread is not None and thread.is_alive()
        assert provider.generate_count == 1
    finally:
        release.set()
        request_and_wait_for_runtime_shutdown(runtime)


def test_curation_worker_failure_cleans_state_and_next_schedule_retries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    runtime, _providers, _events = _build_lifecycle_runtime(tmp_path)
    services = runtime._services
    context = CompanionContext(
        user_id="tester",
        user_name="Tester",
        avatar_id="yexi",
        session_id=runtime.session_id,
        turn_id="turn_curator_retry",
    )
    services.turns.begin(context, "这条真实回合必须在失败后可重试。")
    assert services.turns.complete(context, "我会保留它。")
    first_attempt_started = threading.Event()
    release_first_attempt = threading.Event()
    retry_completed = threading.Event()
    attempts = 0

    def flaky_process_available(
        _context,
        *,
        force: bool,
        should_stop,
    ) -> int:
        nonlocal attempts
        del force, should_stop
        attempts += 1
        if attempts == 1:
            first_attempt_started.set()
            assert release_first_attempt.wait(2)
            raise RuntimeError("curator injected failure")
        retry_completed.set()
        return 1

    monkeypatch.setattr(
        services.conversation_curator,
        "process_available",
        flaky_process_available,
    )
    try:
        with caplog.at_level(logging.ERROR, logger="lumina_lite.runtime.memory"):
            runtime._runtime_memory.schedule_curation(force=True)
            assert first_attempt_started.wait(2)
            runtime._runtime_memory.schedule_curation(force=True)
            assert runtime._runtime_memory._curation_force_requested is True
            release_first_attempt.set()
            with runtime._runtime_memory._curation_lock:
                first_thread = runtime._runtime_memory._curation_thread
            assert first_thread is not None
            first_thread.join(2)

            assert runtime._runtime_memory._curation_thread is None
            assert runtime._runtime_memory._curation_force_requested is False
            assert "curator injected failure" in caplog.text

            runtime._runtime_memory.schedule_curation(force=True)
            assert retry_completed.wait(2)
            with runtime._runtime_memory._curation_lock:
                retry_thread = runtime._runtime_memory._curation_thread
            if retry_thread is not None:
                retry_thread.join(2)

        assert attempts == 2
        assert runtime._runtime_memory._curation_thread is None
        assert runtime._runtime_memory._curation_force_requested is False
    finally:
        release_first_attempt.set()
        request_and_wait_for_runtime_shutdown(runtime)


def test_config_persist_failure_does_not_interrupt_old_runtime_services(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, _providers, _events = _build_lifecycle_runtime(tmp_path)
    previous = runtime.config
    previous_services = runtime._services
    stopped: list[str] = []
    monkeypatch.setattr(runtime, "_stop_all_llm", lambda: stopped.append("llm"))
    monkeypatch.setattr(
        runtime._speech,
        "stop_tts_for_provider_replacement",
        lambda: stopped.append("speech"),
    )

    try:
        with pytest.raises(RuntimeError, match="in-memory config cannot be persisted"):
            runtime.apply_config_patch(
                {"providers": {"tts": "sapi"}},
                persist=True,
            )

        assert stopped == []
        assert runtime.config == previous
        assert runtime._services is previous_services
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_runtime_rejects_data_root_changes_instead_of_splitting_persistent_stores(
    tmp_path: Path,
) -> None:
    runtime, _providers, _events = _build_lifecycle_runtime(tmp_path)
    previous = runtime.config
    previous_services = runtime._services
    previous_task_manager = runtime._background_agent._tasks

    try:
        with pytest.raises(ValueError, match="startup boundary"):
            runtime.apply_config_patch(
                {"app": {"data_dir": str(tmp_path / "other-data")}},
                persist=False,
            )

        assert runtime.config == previous
        assert runtime._services is previous_services
        assert runtime._background_agent._tasks is previous_task_manager
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_config_service_stop_failure_rolls_back_config_and_service_graph(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, _providers, _events = _build_lifecycle_runtime(tmp_path)
    previous = runtime.config
    previous_services = runtime._services

    def fail_speech_stop() -> None:
        raise RuntimeError("speech stop failed")

    monkeypatch.setattr(
        runtime._speech,
        "stop_tts_for_provider_replacement",
        fail_speech_stop,
    )

    try:
        with pytest.raises(RuntimeError, match="speech stop failed"):
            runtime.apply_config_patch(
                {"providers": {"tts": "sapi"}},
                persist=False,
            )

        assert runtime.config == previous
        assert runtime._services is previous_services
        assert runtime._speech._providers is previous_services.providers
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_config_restore_keeps_runtime_truth_when_disk_rollback_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    import lumina_lite.config.service as config_service_module

    previous = AppConfig(app=AppSection(data_dir=tmp_path))
    next_config = replace(
        previous,
        app=replace(previous.app, language="en-US"),
    )
    service = ConfigService(
        config=previous,
        path=tmp_path / "lumina-lite.toml",
    )
    service.commit(next_config, persist=False)
    monkeypatch.setattr(
        config_service_module,
        "save_config",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("disk unavailable")),
    )

    with pytest.raises(OSError, match="disk unavailable"):
        service.restore(previous, persist=True)

    assert service.config == previous


def test_config_patch_does_not_commit_while_old_memory_curator_is_running(
    tmp_path: Path,
) -> None:
    runtime, _providers, _events = _build_lifecycle_runtime(tmp_path)
    previous = runtime.config
    previous_memory = runtime._services.memory

    class StillRunningCurator:
        def join(self, timeout: float) -> None:
            assert timeout == 5

        def is_alive(self) -> bool:
            return True

    runtime._runtime_memory._curation_thread = StillRunningCurator()  # type: ignore[assignment]
    try:
        with pytest.raises(RuntimeError, match="Memory curation did not stop"):
            runtime.apply_config_patch(
                {"memory": {"path": str(tmp_path / "new-memory")}},
                persist=False,
            )

        assert runtime.config == previous
        assert runtime._services.memory is previous_memory
    finally:
        runtime._runtime_memory._curation_thread = None
        request_and_wait_for_runtime_shutdown(runtime)


def test_config_patch_blocks_every_service_graph_change_during_background_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, _providers, _events = _build_lifecycle_runtime(tmp_path)
    previous = runtime.config
    previous_agent_runtime = runtime._services.agent_runtime
    previous_llm = runtime._services.providers.llm
    monkeypatch.setattr(
        runtime._background_agent,
        "active_snapshots",
        lambda: [{"task_id": "task_active", "status": "running"}],
    )

    try:
        inactive_profile = ModelProviderProfile(
            profile_id="profile_background_inactive",
            name="Inactive while task runs",
            provider_id="custom",
            chat_endpoint="https://inactive.example/v1/chat/completions",
            chat_model="inactive-chat",
            openai_base_url="https://inactive.example/v1",
            execution_model="inactive-execution",
        )
        runtime.apply_config_patch(
            {"ai": {"profiles": (inactive_profile,)}},
            persist=False,
        )
        assert runtime.config.ai.profiles == (inactive_profile,)
        assert runtime._services.agent_runtime is previous_agent_runtime
        assert runtime._services.providers.llm is previous_llm

        for patch in (
            {"memory": {"path": str(tmp_path / "new-memory")}},
            {"companion": {"display_name": "另一位角色"}},
            {"companion": {"system_prompt": "新的角色说明"}},
        ):
            with pytest.raises(
                RuntimeError,
                match="Runtime services cannot change while a background task is active",
            ):
                runtime.apply_config_patch(patch, persist=False)

        runtime.apply_config_patch({"desktop": {"avatar_always_on_top": False}}, persist=False)
        runtime.apply_config_patch({"agent": {"mode": "agent"}}, persist=False)
        assert runtime.config.memory == previous.memory
        assert runtime.config.companion == previous.companion
        assert runtime.config.agent.mode == "agent"
    finally:
        request_and_wait_for_runtime_shutdown(runtime)


def test_memory_operation_finishes_on_one_service_graph_before_path_switch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, _providers, _events = _build_lifecycle_runtime(tmp_path)
    old_memory = runtime._services.memory
    original_create = old_memory.create_memory_item
    entered = threading.Event()
    release = threading.Event()
    created_ids: list[str] = []

    def blocked_create_memory_item(**kwargs) -> str:
        entered.set()
        assert release.wait(2)
        return original_create(**kwargs)

    monkeypatch.setattr(old_memory, "create_memory_item", blocked_create_memory_item)
    memory_thread = threading.Thread(
        target=lambda: created_ids.append(
            runtime.create_memory_item(
                category="profile",
                content="这条记录必须完整写入旧服务图。",
            )
        )
    )
    config_thread = threading.Thread(
        target=lambda: runtime.apply_config_patch(
            {"memory": {"path": str(tmp_path / "new-memory")}},
            persist=False,
        )
    )

    try:
        memory_thread.start()
        assert entered.wait(1)
        config_thread.start()
        time.sleep(0.05)
        assert config_thread.is_alive()

        release.set()
        memory_thread.join(timeout=2)
        config_thread.join(timeout=2)

        assert not memory_thread.is_alive()
        assert not config_thread.is_alive()
        assert created_ids
        assert created_ids[0] in {
            str(item.get("id") or "")
            for item in old_memory.memory_items_page(
                status="",
                page=1,
                page_size=200,
            )["items"]
        }
        assert runtime._services.memory is not old_memory
        assert created_ids[0] not in {
            str(item.get("id") or "")
            for item in runtime._services.memory.memory_items_page(
                status="",
                page=1,
                page_size=200,
            )["items"]
        }
    finally:
        release.set()
        memory_thread.join(timeout=2)
        config_thread.join(timeout=2)
        request_and_wait_for_runtime_shutdown(runtime)


def test_sprite_player_lists_sequence_frames(tmp_path: Path) -> None:
    motion_dir = tmp_path / "idle"
    motion_dir.mkdir()
    (motion_dir / "frame_0002.png").write_bytes(b"")
    (motion_dir / "frame_0001.webp").write_bytes(b"")
    manifest_path = tmp_path / "avatar.json"
    manifest_path.write_text(
        """{
  "avatar_id": "test",
  "display_name": "Test",
  "default_motion": "idle",
  "motions": {
    "idle": {
      "path": "idle",
      "fps": 24,
      "loop": true,
      "anchor": {"x": 0.25, "y": 0.75, "space": "frame"}
    }
  }
}""",
        encoding="utf-8",
    )
    player = SpritePlayer(load_avatar_manifest(manifest_path))

    frames = player.current_frame_paths()

    assert [path.name for path in frames] == ["frame_0001.webp", "frame_0002.png"]
    assert player.current_fps() == 24
    assert player.current_anchor().x == 0.25
    assert player.current_anchor().y == 0.75
    assert player.current_anchor().space == "frame"
