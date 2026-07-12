from __future__ import annotations

import pytest

from tests.runtime_test_support import *  # noqa: F403


def _build_lifecycle_runtime(tmp_path: Path):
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
    return runtime, providers, events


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
        memory=MemoryService(
            store=MarkdownMemoryStore(config.memory.path),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("hello")
    assert blocking_tts.started.wait(2)
    runtime.shutdown()
    runtime.shutdown()

    assert blocking_tts.stopped.is_set()
    assert not runtime._tts_thread.is_alive()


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
        generation = runtime._current_tts_generation()
        runtime._speak_assistant_message(
            "same provider",
            generation,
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
        runtime.shutdown()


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
    generation = runtime._current_tts_generation()
    worker = threading.Thread(
        target=lambda: runtime._speak_assistant_message(
            "must not play",
            generation,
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
        runtime.shutdown()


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


def test_runtime_rejects_settings_while_stt_session_is_active(tmp_path: Path) -> None:
    runtime, providers, _events = _build_lifecycle_runtime(tmp_path)

    class StartBarrierSTT:
        provider_id = "start_barrier_stt"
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
        assert len(settings_errors) == 1
        assert "voice input session is active" in str(settings_errors[0])
        with pytest.raises(RuntimeError, match="voice input session is active"):
            runtime.update_agent_settings(mode="agent")

        runtime.finish_stt_session()
        runtime.apply_config_patch({"app": {"language": "en-US"}}, persist=False)
        assert runtime.config.app.language == "en-US"
    finally:
        stt.release_start.set()
        runtime.finish_stt_session()
        runtime.shutdown()


def test_turn_token_cancelled_before_worker_submit_never_calls_llm(tmp_path: Path) -> None:
    runtime, providers, _events = _build_lifecycle_runtime(tmp_path)

    class CountingLLM:
        provider_id = "counting"

        def __init__(self) -> None:
            self.calls = 0

        def start(self) -> None:
            return None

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
        runtime.shutdown()


def test_turn_service_checks_cancellation_before_creating_provider_stream(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.turn_service import TurnService

    runtime, providers, _events = _build_lifecycle_runtime(tmp_path)

    class CountingLLM:
        provider_id = "counting"

        def __init__(self) -> None:
            self.calls = 0

        def start(self) -> None:
            return None

        def stream_reply(self, context, pack):
            self.calls += 1
            yield "must not run"

        def stop(self) -> None:
            return None

    llm = CountingLLM()
    providers.llm = llm
    turns = TurnService(memory=runtime._memory, providers=providers)

    try:
        chunks = list(
            turns.stream_turn(
                CompanionContext(
                    user_id="user",
                    user_name="Tester",
                    character_id="default",
                    session_id="session",
                ),
                "cancel before provider",
                should_stop=lambda: True,
            )
        )

        assert chunks == []
        assert llm.calls == 0
    finally:
        runtime.shutdown()


def test_runtime_character_switch_keeps_director_and_rebuilds_identity_prompt(
    tmp_path: Path,
) -> None:
    runtime, providers, _events = _build_lifecycle_runtime(tmp_path)
    director = runtime._avatar
    default_manifest = load_avatar_manifest(
        package_asset_path("characters", "default", "avatar.json")
    )
    director.set_sprite_player(SpritePlayer(default_manifest))

    class PromptCaptureLLM:
        provider_id = "prompt_capture"

        def __init__(self) -> None:
            self.system_prompts: list[str] = []

        def start(self) -> None:
            return None

        def stream_reply(self, context, pack):
            self.system_prompts.append(pack.system_prompt)
            yield "ok"

        def stop(self) -> None:
            return None

    llm = PromptCaptureLLM()
    providers.llm = llm

    try:
        runtime.apply_config_patch(
            {"companion": {"character_id": "default"}},
            persist=False,
        )
        runtime.submit_user_text("before switch")
        runtime.apply_config_patch(
            {"companion": {"character_id": "yexi"}},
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
        assert "你的名字是Lumina" in llm.system_prompts[0]
        assert "你的名字是夜希" in llm.system_prompts[1]
        assert "你的名字是小夜" in llm.system_prompts[2]
        assert all("{$name}" not in prompt for prompt in llm.system_prompts)
    finally:
        runtime.shutdown()


def test_user_runtime_exposes_only_selected_cli_boundary(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(cli_id="lumina_agent", workspace_root=tmp_path),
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

    try:
        assert runtime.available_agent_tools() == ["lumina_agent"]
    finally:
        runtime.shutdown()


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
        memory=memory,
        providers=ProviderRegistry(config),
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
        memory=memory,
        providers=providers,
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


def test_spoken_text_removes_stage_directions_but_keeps_display_text() -> None:
    from lumina_lite.companion.speech_pipeline import clean_spoken_text, strip_emotion_tags

    response = (
        "[thinking]（轻轻点头，语气关切）嗯，台风天要当心呢。"
        "手机和充电宝提前充满电，还有……（稍作停顿）别站在窗边看热闹哦。"
    )

    assert strip_emotion_tags(response) == (
        "（轻轻点头，语气关切）嗯，台风天要当心呢。"
        "手机和充电宝提前充满电，还有……（稍作停顿）别站在窗边看热闹哦。"
    )
    assert clean_spoken_text(response) == (
        "嗯，台风天要当心呢。手机和充电宝提前充满电，还有…… 别站在窗边看热闹哦。"
    )


def test_spoken_text_removes_all_supported_bracket_asides_including_nested_text() -> None:
    from lumina_lite.companion.speech_pipeline import clean_spoken_text

    assert clean_spoken_text(
        "开始[动作提示]继续 (softly) 再说【旁白（低声）】结束<|HAPPY|>。"
    ) == "开始 继续 再说 结束。"


def test_spoken_text_removes_emoji_and_joiners_without_changing_display_text() -> None:
    from lumina_lite.companion.speech_pipeline import clean_spoken_text

    displayed = "已经放好啦💕🙂！一家人👨‍👩‍👧‍👦，编号1️⃣也不读图标。"

    assert clean_spoken_text(displayed) == "已经放好啦！一家人，编号也不读图标。"


def test_motion_hint_uses_last_tag_and_maps_neutral_to_idle() -> None:
    from lumina_lite.companion.speech_pipeline import motion_hint_from_text

    assert motion_hint_from_text("[thinking]先想想，[happy]想到了。") == "happy"
    assert motion_hint_from_text("<|HAPPY|>说完了（neutral）") == "idle"


def test_runtime_appends_fixed_avatar_response_protocol_to_chat_prompt(tmp_path: Path) -> None:
    runtime, _providers, _events = _build_lifecycle_runtime(tmp_path)
    try:
        prompt = runtime._effective_chat_system_prompt()

        assert "每次普通聊天回复开头只输出一个动作标签" in prompt
        assert "[happy]" in prompt
        assert "除上述动作标签外，不要用圆括号、方括号或星号输出" in prompt
        assert "形象动作协议" not in runtime._effective_system_prompt()
    finally:
        runtime.shutdown()

def test_runtime_streams_deltas_and_can_interrupt(tmp_path: Path) -> None:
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
        lambda event: deltas.append(str(event.payload.get("delta") or ""))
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
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    thread = threading.Thread(target=lambda: runtime.submit_user_text("hello"))
    thread.start()
    deadline = time.time() + 1
    while not deltas and time.time() < deadline:
        time.sleep(0.005)
    runtime.interrupt()
    thread.join(timeout=2)

    assert deltas
    assert "".join(deltas) != "first second third"
    assert not list((tmp_path / "memory" / "history").glob("*.jsonl"))


def test_runtime_rejects_service_graph_changes_while_turn_is_active(tmp_path: Path) -> None:
    class BlockingLLM:
        provider_id = "blocking"

        def __init__(self) -> None:
            self.started = threading.Event()
            self.release = threading.Event()

        def start(self) -> None:
            return None

        def stream_reply(self, context, pack):
            self.started.set()
            self.release.wait(2)
            yield "done"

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
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )
    thread = threading.Thread(target=lambda: runtime.submit_user_text("hello"))
    thread.start()
    assert blocking.started.wait(1)
    assert runtime.turn_active()

    with pytest.raises(RuntimeError, match="while a turn is running"):
        runtime.apply_config_patch({"app": {"language": "en-US"}}, persist=False)

    blocking.release.set()
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert not runtime.turn_active()
    runtime.apply_config_patch({"app": {"language": "en-US"}}, persist=False)
    assert runtime.config.app.language == "en-US"
    config_audit_path = tmp_path / "audit" / "config_changes.jsonl"
    config_audit = json.loads(config_audit_path.read_text(encoding="utf-8").splitlines()[-1])
    assert config_audit["operation"] == "config_change"
    assert config_audit["trace_id"].startswith("trace_config_")
    assert config_audit["persisted"] is False
    assert any(change["field"] == "app.language" for change in config_audit["changes"])
    runtime.shutdown()

def test_runtime_assesses_emotional_support_turn_and_injects_prompt_state(tmp_path: Path) -> None:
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
    emotions: list[str] = []
    context_pack_events: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type is EventType.COMPANION_TURN_ASSESSED:
            assessments.append(event.payload)
        if event.type is EventType.EMOTION_CHANGED:
            emotions.append(str(event.payload.get("emotion") or ""))
        if event.type is EventType.CONTEXT_PACK_BUILT:
            context_pack_events.append(event.payload)

    events.subscribe(capture)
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

    runtime.submit_user_text("我今天有点焦虑，也有点难受。")

    assert assessments
    assert assessments[-1]["intent"] == "emotional_support"
    assert assessments[-1]["emotion"] == "low"
    assert assessments[-1]["intimacy"] == "needs_comfort"
    assert assessments[-1]["avatar_cue"] == "concerned"
    assert assessments[-1]["signals"] == {
        "emotion_category": "low",
        "has_planning": False,
        "wants_direct_answer": False,
        "wants_local_task": False,
    }
    assert assessments[-1]["response_strategy"]["priority"] == "comfort_first"
    assert assessments[-1]["response_strategy"]["opening"] == "先用短句接住用户状态"
    assert emotions[-1] == "low"
    assert context_pack_events[-1]["phase"] == "chat"
    assert context_pack_events[-1]["intent"] == "emotional_support"
    assert context_pack_events[-1]["emotion"] == "low"
    assert context_pack_events[-1]["response_strategy"]["priority"] == "comfort_first"
    assert context_pack_events[-1]["section_present"]["companion_state"] is True
    assert context_pack_events[-1]["section_present"]["capability_boundary"] is True
    assert context_pack_events[-1]["section_lengths"]["companion_state"] > 0
    assert "relationship_context" in context_pack_events[-1]["section_lengths"]
    assert "continuity_context" in context_pack_events[-1]["section_lengths"]
    assert len(str(context_pack_events[-1]["previews"]["companion_state"])) <= 160
    assert providers.llm.last_companion_state is not None
    assert "- 意图: emotional_support" in providers.llm.last_companion_state
    assert "- 回复风格: gentle" in providers.llm.last_companion_state
    assert "- 回复优先级: comfort_first" in providers.llm.last_companion_state
    assert "- 开场方式: 先用短句接住用户状态" in providers.llm.last_companion_state
    assert "不要把低落当成效率问题" in providers.llm.last_companion_state
    assert "wants_local_task" not in providers.llm.last_companion_state
    assert "has_planning" not in providers.llm.last_companion_state
    assert "回应要求:" in providers.llm.last_companion_state
    assert "先用短句接住用户状态" in providers.llm.last_companion_state
    assert "不要立刻展开任务清单" in providers.llm.last_companion_state
    assert providers.llm.last_capability_boundary is not None
    assert "默认作为普通陪伴聊天回应" in providers.llm.last_capability_boundary

def test_assessment_detects_common_tired_and_pressure_phrases() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn
    from lumina_lite.companion.speech_pipeline import tts_style_for_assessment

    assessment = assess_companion_turn("我今天有点累，压力也有点大。", agent_enabled=False)

    assert assessment.intent == "emotional_support"
    assert assessment.emotion == "low"
    assert assessment.intimacy == "needs_comfort"
    assert assessment.avatar_cue == "concerned"
    assert assessment.response_style == "gentle"
    assert tts_style_for_assessment(assessment) == "soft"

def test_assessment_emotion_classification_matrix_is_stable() -> None:
    from lumina_lite.companion.assessment import EMOTION_CATEGORIES, assess_companion_turn

    category_names = [category.emotion for category in EMOTION_CATEGORIES]
    assert category_names == ["frustrated", "low", "happy"]

    cases = [
        ("我今天真的撑不住。", "emotional_support", "low", "needs_comfort", "gentle", "concerned"),
        ("这个问题卡住了，我有点焦虑。", "emotional_support", "frustrated", "needs_comfort", "practical", "concerned"),
        ("太好了，终于成功了！", "chat", "happy", "warm", "gentle", "smile"),
        ("下一步具体怎么做？", "planning", "focused", "warm", "practical", "thinking"),
    ]

    for message, intent, emotion, intimacy, response_style, avatar_cue in cases:
        assessment = assess_companion_turn(message, agent_enabled=False)
        assert assessment.intent == intent
        assert assessment.emotion == emotion
        assert assessment.intimacy == intimacy
        assert assessment.response_style == response_style
        assert assessment.avatar_cue == avatar_cue

def test_assessment_intent_boundary_matrix_is_stable() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn, classify_companion_turn_signals

    cases = [
        ("我们聊聊今天的状态。", False, "chat", "calm", "warm", "gentle", False, False),
        ("这个项目下一步具体怎么做？", False, "planning", "focused", "warm", "practical", True, False),
        ("我今天很焦虑，但这个项目下一步具体怎么做？", False, "emotional_support", "low", "needs_comfort", "gentle", True, False),
        ("帮我运行项目检查。", False, "chat", "calm", "warm", "gentle", False, False),
        ("帮我运行项目检查。", True, "agent_request", "focused", "neutral", "practical", False, True),
        ("我现在很焦虑，帮我运行项目检查。", True, "agent_request", "low", "needs_comfort", "practical", False, True),
        ("我现在很焦虑，别安慰我，直接做：帮我运行项目检查。", True, "agent_request", "low", "needs_space", "practical", False, True),
    ]

    for message, agent_enabled, intent, emotion, intimacy, response_style, has_planning, wants_local_task in cases:
        signals = classify_companion_turn_signals(message, agent_enabled=agent_enabled)
        assessment = assess_companion_turn(message, agent_enabled=agent_enabled)

        assert signals.has_planning is has_planning
        assert signals.wants_local_task is wants_local_task
        assert assessment.intent == intent
        assert assessment.emotion == emotion
        assert assessment.intimacy == intimacy
        assert assessment.response_style == response_style
        assert assessment.to_event_payload()["signals"] == signals.to_dict()
        assert "wants_local_task" not in assessment.to_prompt_section()
        assert "has_planning" not in assessment.to_prompt_section()

def test_assessment_prompt_guidance_changes_with_practical_planning() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    assessment = assess_companion_turn("下一步具体怎么做？", agent_enabled=False)
    prompt_section = assessment.to_prompt_section()

    assert assessment.intent == "planning"
    assert assessment.response_style == "practical"
    assert assessment.response_strategy is not None
    assert assessment.response_strategy.priority == "shared_progress"
    assert "回应要求:" in prompt_section
    assert "- 回复优先级: shared_progress" in prompt_section
    assert "- 展开节奏: 给清晰步骤、关键取舍和下一步" in prompt_section
    assert "清晰步骤和取舍" in prompt_section
    assert "不要把用户当成工单" in prompt_section

def test_assessment_prioritizes_comfort_when_emotion_and_planning_overlap() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn
    from lumina_lite.companion.speech_pipeline import tts_style_for_assessment

    assessment = assess_companion_turn("我现在很焦虑，但这个项目下一步具体怎么做？", agent_enabled=False)
    prompt_section = assessment.to_prompt_section()

    assert assessment.intent == "emotional_support"
    assert assessment.emotion == "low"
    assert assessment.intimacy == "needs_comfort"
    assert assessment.response_style == "gentle"
    assert assessment.response_strategy is not None
    assert assessment.response_strategy.priority == "comfort_first"
    assert tts_style_for_assessment(assessment) == "soft"
    assert "- 回复优先级: comfort_first" in prompt_section
    assert "先用短句接住用户状态" in prompt_section

def test_assessment_respects_direct_answer_request_without_losing_state() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn
    from lumina_lite.companion.speech_pipeline import tts_style_for_assessment

    assessment = assess_companion_turn(
        "我现在很焦虑，别安慰我，直接告诉我下一步怎么做。",
        agent_enabled=False,
    )
    prompt_section = assessment.to_prompt_section()

    assert assessment.intent == "emotional_support"
    assert assessment.emotion == "low"
    assert assessment.intimacy == "needs_space"
    assert assessment.response_style == "practical"
    assert assessment.response_strategy is not None
    assert assessment.response_strategy.priority == "direct_but_warm"
    assert tts_style_for_assessment(assessment) == "clear"
    assert "- 回复优先级: direct_but_warm" in prompt_section
    assert "不要过度安慰" in prompt_section
    assert "尊重用户想直接推进" in prompt_section
    assert "少安慰和少铺垫" in prompt_section

def test_assessment_uses_recent_user_state_episode_as_prompt_cue() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    assessment = assess_companion_turn(
        "下一步怎么做？",
        agent_enabled=False,
        episodes_context="用户状态：我最近总是焦虑\n\n当时回应：我先听你说完。",
    )
    prompt_section = assessment.to_prompt_section()

    assert assessment.intent == "planning"
    assert assessment.recent_user_state == "我最近总是焦虑"
    assert "- 近期状态: 我最近总是焦虑" in prompt_section
    assert "注意近期用户状态，先放轻节奏再推进" in prompt_section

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
    runtime.create_memory_item(category="relationship", content="关系定位：用户希望夜希像长期伙伴。")
    runtime.create_memory_item(category="preference", content="用户偏好：默认用中文直接说重点。")

    runtime.submit_user_text("下一步怎么做？")

    assert "我记得我们的相处方式：" in replies[-1]
    assert "长期伙伴" in replies[-1]
    assert "我会按你已经说明的偏好来回应。" in replies[-1]
    assert "我会遵守你留下的长期指令。" not in replies[-1]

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
        category="relationship",
        content="相处反馈：避免工单口吻，先接住用户状态，再给建议或步骤。",
    )

    runtime.submit_user_text("下一步具体怎么做？")

    assert assessments[-1]["relationship_role"] == "companion"
    assert "避免工单口吻" in assessments[-1]["relationship_contract"]
    assert "先接住用户状态" in assessments[-1]["relationship_contract"]
    assert "我会按我们的相处契约：" in replies[-1]
    assert "避免工单口吻，先确认用户状态再推进" in replies[-1]
    assert "先接住用户状态，再给建议或步骤" in replies[-1]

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
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("今天先聊一个没有长期记忆标记的话题。")
    runtime.submit_user_text("刚才我们说到哪了？")

    assert "我也记得刚才我们聊过的内容。" in replies[-1]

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
        memory=memory,
        providers=providers,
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
        memory=memory,
        providers=ProviderRegistry(config),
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
    assert desktop_smoke.action.arguments["command"] == ["python", "-m", "lumina_lite.main"]
    assert desktop_smoke.action.arguments["env"] == {
        "QT_QPA_PLATFORM": "offscreen",
        "LUMINA_LITE_SMOKE_MS": "300",
    }
    assert list(checks) == [
        "worktree_status",
        "compile",
        "runtime_tests",
        "desktop_smoke",
        "no_old_multimodal_runtime",
        "documentation_boundaries",
        "package_build",
    ]
    docs_check = checks["documentation_boundaries"]
    assert docs_check.action.arguments["success_exit_codes"] == [1]
    package_check = checks["package_build"]
    assert package_check.action.arguments["command"] == [
        "powershell",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        "scripts/build_lite.ps1",
    ]
    assert package_check.action.arguments["timeout_seconds"] == 300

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
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("hello")

    assert errors
    assert errors[0]["kind"] == "unexpected"
    assert "broken llm" in str(errors[0]["detail"])


def test_custom_legacy_named_companion_prompt_is_preserved(tmp_path: Path) -> None:
    config_path = tmp_path / "legacy-prompt.toml"
    config_path.write_text(
        """
[companion]
system_prompt = "你是 Lumina Lite，一个本地优先的 AI 伴侣。用自然、简洁的中文回复。"
""".strip(),
        encoding="utf-8",
    )

    loaded = load_config(config_path)

    assert loaded.companion.system_prompt == "你是 Lumina Lite，一个本地优先的 AI 伴侣。用自然、简洁的中文回复。"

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
    assert loaded.companion.character_id == "yexi"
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


def test_empty_companion_prompt_uses_default_identity_rules_at_runtime(tmp_path: Path) -> None:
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
        memory=MemoryService(
            store=MarkdownMemoryStore(tmp_path / "memory"),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    prompt = runtime._effective_chat_system_prompt()

    assert f"你的名字是{runtime._avatar.display_name}" in prompt
    assert "正在角色扮演一个真实的人类" in prompt
    assert "不要暴露你是AI" in prompt
    assert "形象动作协议" in prompt


def test_custom_companion_prompt_controls_name_placeholder_without_forced_persona(tmp_path: Path) -> None:
    runtime, _providers, _events = _build_lifecycle_runtime(tmp_path)
    try:
        runtime.apply_config_patch(
            {"companion": {"system_prompt": "我的名字是{$name}。"}},
            persist=False,
        )
        assert runtime._effective_system_prompt() == f"我的名字是{runtime._avatar.display_name}。"

        runtime.apply_config_patch(
            {"companion": {"system_prompt": "完全由用户定义的提示。"}},
            persist=False,
        )
        assert runtime._effective_system_prompt() == "完全由用户定义的提示。"
    finally:
        runtime.shutdown()

def test_sprite_player_lists_sequence_frames(tmp_path: Path) -> None:
    motion_dir = tmp_path / "idle"
    motion_dir.mkdir()
    (motion_dir / "frame_0002.png").write_bytes(b"")
    (motion_dir / "frame_0001.webp").write_bytes(b"")
    manifest_path = tmp_path / "avatar.json"
    manifest_path.write_text(
        """{
  "character_id": "test",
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
