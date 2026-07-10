from __future__ import annotations

import os
import threading
import time
import json
from pathlib import Path

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.avatar.manifest import load_avatar_manifest
from lumina_lite.avatar.registry import list_avatar_characters, resolve_avatar_manifest_path
from lumina_lite.avatar.sprite_player import SpritePlayer
from lumina_lite.assets import package_asset_path
from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.action_executor import ActionResult, AgentAction, ActionExecutor
from lumina_lite.companion.agent_runtime import (
    AgentExecutionRequest,
    AgentRuntimeService,
    ClaudeCodeBackend,
    CodexCliBackend,
    build_agent_backend,
    default_agent_cli_command,
)
from lumina_lite.companion.agent_task_service import AgentTaskResult, _summarize_task_result
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.iteration_controller import (
    artifact_digest,
    build_iteration_status,
    build_active_task,
    group_dirty_paths,
    inspect_next_task_freshness,
    load_next_task,
    verify_iteration_artifact_chain,
    write_active_task_artifact,
    write_artifact_chain_report,
    write_iteration_status_report,
    write_active_task,
    write_stabilization_report,
)
from lumina_lite.companion.project_iteration import (
    action_result_status,
    build_next_task,
    default_lite_checks,
    IterationCheck,
    diagnose_iteration_result,
    report_digest,
    write_iteration_reports,
    write_next_task_artifact,
    write_next_task,
    write_project_iteration_artifacts,
)
from lumina_lite.companion.runtime import CompanionRuntime, _format_agent_task_reply, _speech_chunks
from lumina_lite.config.models import (
    AppConfig,
    AppSection,
    AudioSection,
    AgentCliConfig,
    AgentSection,
    CompanionSection,
    ConfigRecoveryStatus,
    DesktopSection,
    MemorySection,
    PackagingSection,
    ProvidersSection,
)
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry
from lumina_lite.providers.llm.pollinations import PollinationsLLMProvider
from lumina_lite.providers.tts.edge import _voice_tuning_for_style
from lumina_lite.providers.tts.sapi import _sapi_rate_for_style
from lumina_lite.providers.stt.sensevoice import _clean_sensevoice_text, _prepare_audio_for_sensevoice
from lumina_lite.providers.stt.vad_processor import VADProcessor
from lumina_lite.config.defaults import DEFAULT_CONFIG
from lumina_lite.config.loader import load_config
from lumina_lite.config.writer import save_config


def test_runtime_records_turn_to_json_history(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, allow_shell=True),
    )
    events = EventBus()
    seen: list[str] = []

    def capture(event) -> None:
        seen.append(event.type)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.start()
    runtime.submit_user_text("hello")

    history_files = list((tmp_path / "memory" / "history").glob("*.jsonl"))
    assert history_files
    raw_text = history_files[0].read_text(encoding="utf-8")
    item = json.loads(raw_text.splitlines()[0])
    assert item["user_message"] == "hello"
    assert item["user_id"] == "default_user"
    assert "Tester" in item["assistant_message"]
    assert "turn_started" in seen
    assert "memory_turn_recorded" in seen


def test_runtime_emits_onboarding_hint_for_empty_local_profile(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, allow_shell=True),
    )
    events = EventBus()
    hints: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type == "companion_onboarding_hint":
            hints.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.start()
    runtime.start()

    assert len(hints) == 1
    assert hints[0]["memory_store"] == "markdown"
    assert hints[0]["memory_scope"] == "local"
    assert hints[0]["agent_default"] == "chat"
    assert hints[0]["agent_requires_authorized_folder"] is True


def test_runtime_skips_onboarding_hint_when_memory_already_exists(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, allow_shell=True),
    )
    events = EventBus()
    hints: list[dict[str, object]] = []
    def capture(event) -> None:
        if event.type == "companion_onboarding_hint":
            hints.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    memory.create_memory_item(category="profile", content="用户正在打造 Lumina Lite。", source="test")
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.start()

    assert hints == []


def test_runtime_emits_config_recovery_notice_on_start(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, allow_shell=True),
        config_recovery=ConfigRecoveryStatus(
            recovered=True,
            reason="damaged_toml",
            source_path=str(tmp_path / "lumina-lite.toml"),
        ),
    )
    events = EventBus()
    notices: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type == "config_recovery_notice":
            notices.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.start()
    runtime.start()

    assert len(notices) == 1
    assert notices[0]["reason"] == "damaged_toml"
    assert notices[0]["source_path"].endswith("lumina-lite.toml")


def test_runtime_clears_config_recovery_status_after_settings_save(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, allow_shell=True),
        config_recovery=ConfigRecoveryStatus(
            recovered=True,
            reason="invalid_section",
            source_path=str(tmp_path / "lumina-lite.toml"),
            invalid_sections=("companion",),
        ),
    )
    events = EventBus()
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=MemoryService(
            store=MarkdownMemoryStore(config.memory.path),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.clear_config_recovery_status()

    assert runtime.config.config_recovery.recovered is False
    assert runtime.config.config_recovery.reason == ""
    assert runtime.config.config_recovery.invalid_sections == ()
    assert runtime.config.config_recovery.source_path.endswith("lumina-lite.toml")


def test_runtime_emits_tts_events_when_tts_available(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, allow_shell=True),
    )
    events = EventBus()
    seen: list[str] = []
    avatar_events = []
    tts_started_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type == "avatar_motion_requested":
            avatar_events.append(event)
        if event.type == "tts_started":
            tts_started_payloads.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.tts = FakeTTSProvider()
    manifest = load_avatar_manifest(package_asset_path("characters", "yexi", "avatar.json"))
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events, sprite_player=SpritePlayer(manifest)),
    )

    runtime.submit_user_text("我今天有点焦虑，也有点难受。")

    deadline = time.time() + 2
    while not providers.tts.spoken and time.time() < deadline:
        time.sleep(0.01)

    assert "tts_started" in seen
    assert "tts_finished" in seen
    assert tts_started_payloads[-1]["style"] == "soft"
    assert providers.tts.spoken
    assert providers.tts.styles
    assert all(style == "soft" for style in providers.tts.styles)
    speaking_event = next(
        event for event in avatar_events if event.payload["motion"] == "speaking"
    )
    assert speaking_event.payload["duration_ms"] > 0
    assert speaking_event.payload["frame_duration_ms"] >= 16
    assert speaking_event.payload["loop"] is False


def test_runtime_speaks_completed_reply_as_one_utterance(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, allow_shell=True),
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
        config=config,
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


def test_runtime_tts_keeps_commas_and_control_breaks_in_one_utterance(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, command_timeout_seconds=45),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = PunctuatedLLMProvider()
    providers.tts = FakeTTSProvider()
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("hello")

    deadline = time.time() + 2
    while not providers.tts.spoken and time.time() < deadline:
        time.sleep(0.01)

    assert providers.tts.spoken == ["你好，我在，稍等马上来。"]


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

    chunks = _speech_chunks(long)

    assert _speech_chunks(short) == [short]
    assert len(chunks) >= 3
    assert chunks[0].startswith("第一段先接住")
    assert chunks[-1] == "另一个段落会单独读出来，这样语音不会像一整块日志压过来。"
    assert all(len(chunk) <= 180 for chunk in chunks)


def test_runtime_splits_long_completed_reply_for_tts(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, command_timeout_seconds=45),
    )
    events = EventBus()
    tts_started_payloads: list[dict[str, object]] = []
    events.subscribe(
        lambda event: tts_started_payloads.append(event.payload)
        if event.type == "tts_started"
        else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = LongReplyLLMProvider()
    providers.tts = FakeTTSProvider()
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("hello")

    deadline = time.time() + 2
    while len(providers.tts.spoken) < 3 and time.time() < deadline:
        time.sleep(0.01)

    assert providers.tts.spoken == _speech_chunks(LongReplyLLMProvider.REPLY)
    assert len(providers.tts.spoken) >= 3
    assert [payload["chunk_index"] for payload in tts_started_payloads] == list(
        range(1, len(providers.tts.spoken) + 1)
    )
    assert {payload["chunk_count"] for payload in tts_started_payloads} == {len(providers.tts.spoken)}
    assert providers.tts.styles == ["natural"] * len(providers.tts.spoken)


def test_runtime_stops_previous_tts_when_new_turn_starts(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, allow_shell=True),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = ShortSentenceLLMProvider()
    providers.tts = BlockingTTSProvider()
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("first")
    assert providers.tts.started.wait(2)
    stop_count_before = providers.tts.stop_count

    runtime.submit_user_text("second")

    assert providers.tts.stop_count > stop_count_before
    providers.tts.stop()


def test_vad_does_not_start_from_short_noise() -> None:
    import numpy as np

    vad = VADProcessor(window_size=15, speech_start_threshold=0.8)
    vad.vad = None
    timeline = np.arange(vad.frame_size, dtype=np.float32) / vad.sample_rate
    frame = (0.04 * np.sin(2 * np.pi * 220 * timeline)).astype(np.float32)

    statuses = [vad.process_frame(frame).status for _ in range(3)]

    assert statuses == ["silence", "silence", "silence"]
    assert vad.is_speaking is False


def test_vad_finishes_when_noise_is_not_voice_like() -> None:
    import numpy as np

    vad = VADProcessor(window_size=5, speech_start_threshold=0.8, speech_end_threshold=0.2)
    vad.vad = None
    timeline = np.arange(vad.frame_size, dtype=np.float32) / vad.sample_rate
    voiced = (0.04 * np.sin(2 * np.pi * 220 * timeline)).astype(np.float32)
    non_voice_noise = np.full(vad.frame_size, 0.02, dtype=np.float32)

    statuses = [vad.process_frame(voiced).status for _ in range(15)]
    statuses.extend(vad.process_frame(non_voice_noise).status for _ in range(5))

    assert "speech_start" in statuses
    assert "speech_end" in statuses
    assert vad.is_speaking is False


def test_vad_ends_after_short_tail_silence_even_if_vad_sticks() -> None:
    import numpy as np

    vad = VADProcessor(window_size=5, speech_start_threshold=0.8, speech_end_threshold=0.2)
    vad.vad = None
    timeline = np.arange(vad.frame_size, dtype=np.float32) / vad.sample_rate
    voiced = (0.04 * np.sin(2 * np.pi * 220 * timeline)).astype(np.float32)

    for _ in range(15):
        vad.process_frame(voiced)
    assert vad.is_speaking is True

    vad._is_tail_silence = lambda is_speech, rms, peak: True  # type: ignore[method-assign]
    statuses = [vad.process_frame(voiced).status for _ in range(vad.end_silence_frames)]

    assert statuses[-1] == "speech_end"
    assert vad.is_speaking is False


def test_sensevoice_prepares_low_volume_audio() -> None:
    import numpy as np

    timeline = np.arange(16000, dtype=np.float32) / 16000
    quiet = (0.004 * np.sin(2 * np.pi * 220 * timeline) + 0.02).astype(np.float32)

    prepared = _prepare_audio_for_sensevoice(quiet)

    assert prepared.dtype == np.float32
    assert abs(float(np.mean(prepared))) < 0.0001
    assert float(np.sqrt(np.mean(prepared**2))) > 0.03
    assert float(np.max(np.abs(prepared))) <= 1.0


def test_sensevoice_cleans_mixed_case_protocol_tags() -> None:
    text = "<|zh|><|NEUTRAL|><|Speech|><|withitn|>你好"

    assert _clean_sensevoice_text(text) == "你好"


def test_runtime_ignores_stt_filler_noise(tmp_path: Path) -> None:
    import numpy as np

    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    finished: list[str] = []
    events.subscribe(
        lambda event: finished.append(str(event.payload.get("text") or ""))
        if event.type == "stt_finished"
        else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.stt = FakeSTTProvider("嗯。")
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    text = runtime.transcribe_user_audio(np.zeros(16000, dtype=np.float32))

    assert text == ""
    assert finished == [""]


def test_runtime_streams_deltas_and_can_interrupt(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    deltas: list[str] = []
    events.subscribe(
        lambda event: deltas.append(str(event.payload.get("delta") or ""))
        if event.type == "assistant_message_delta"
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
        config=config,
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


def test_runtime_assesses_emotional_support_turn_and_injects_prompt_state(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    assessments: list[dict[str, str]] = []
    emotions: list[str] = []
    context_pack_events: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type == "companion_turn_assessed":
            assessments.append(event.payload)
        if event.type == "emotion_changed":
            emotions.append(str(event.payload.get("emotion") or ""))
        if event.type == "context_pack_built":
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
        config=config,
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
    assert "memory_context" in context_pack_events[-1]["section_lengths"]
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
    from lumina_lite.companion.runtime import _tts_style_for_assessment

    assessment = assess_companion_turn("我今天有点累，压力也有点大。", agent_enabled=False)

    assert assessment.intent == "emotional_support"
    assert assessment.emotion == "low"
    assert assessment.intimacy == "needs_comfort"
    assert assessment.avatar_cue == "concerned"
    assert assessment.response_style == "gentle"
    assert _tts_style_for_assessment(assessment) == "soft"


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
    from lumina_lite.companion.runtime import _tts_style_for_assessment

    assessment = assess_companion_turn("我现在很焦虑，但这个项目下一步具体怎么做？", agent_enabled=False)
    prompt_section = assessment.to_prompt_section()

    assert assessment.intent == "emotional_support"
    assert assessment.emotion == "low"
    assert assessment.intimacy == "needs_comfort"
    assert assessment.response_style == "gentle"
    assert assessment.response_strategy is not None
    assert assessment.response_strategy.priority == "comfort_first"
    assert _tts_style_for_assessment(assessment) == "soft"
    assert "- 回复优先级: comfort_first" in prompt_section
    assert "先用短句接住用户状态" in prompt_section


def test_assessment_respects_direct_answer_request_without_losing_state() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn
    from lumina_lite.companion.runtime import _tts_style_for_assessment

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
    assert _tts_style_for_assessment(assessment) == "clear"
    assert "- 回复优先级: direct_but_warm" in prompt_section
    assert "不要过度安慰" in prompt_section
    assert "尊重用户想直接推进" in prompt_section
    assert "少安慰和少铺垫" in prompt_section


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


def test_assessment_agent_request_preserves_user_emotion_and_agent_boundary_guidance() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn
    from lumina_lite.companion.runtime import _tts_style_for_assessment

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
    assert _tts_style_for_assessment(assessment) == "soft"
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
        relationship_context=(
            "相处反馈：你刚才太像工单了\n"
            "相处反馈：没有接住我的状态\n"
            "相处反馈：有点冷"
        ),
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


def test_recent_user_state_softens_practical_tts_style() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn
    from lumina_lite.companion.runtime import _tts_style_for_assessment

    assessment = assess_companion_turn(
        "下一步怎么做？",
        agent_enabled=False,
        episodes_context="用户状态：我最近总是焦虑\n\n当时回应：我先听你说完。",
    )
    direct_assessment = assess_companion_turn(
        "我现在很焦虑，别安慰我，直接告诉我下一步怎么做。",
        agent_enabled=False,
        episodes_context="用户状态：我最近总是焦虑",
    )

    assert assessment.response_style == "practical"
    assert assessment.recent_user_state == "我最近总是焦虑"
    assert _tts_style_for_assessment(assessment) == "soft"
    assert direct_assessment.intimacy == "needs_space"
    assert _tts_style_for_assessment(direct_assessment) == "clear"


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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    assessments: list[dict[str, str]] = []
    finished_payloads: list[dict[str, object]] = []
    events.subscribe(
        lambda event: assessments.append(event.payload)
        if event.type == "companion_turn_assessed"
        else None
    )
    events.subscribe(
        lambda event: finished_payloads.append(event.payload)
        if event.type == "assistant_message_finished"
        else None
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
        config=config,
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    captured_memory: list[dict[str, object]] = []
    finished_payloads: list[dict[str, object]] = []
    events.subscribe(
        lambda event: captured_memory.append(event.payload)
        if event.type == "companion_memory_captured"
        else None
    )
    events.subscribe(
        lambda event: finished_payloads.append(event.payload)
        if event.type == "assistant_message_finished"
        else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = CompanionStateCaptureLLMProvider()
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text(
        "我们这个项目追求有记忆、有温度的 AI 虚拟伴侣，"
        "我希望你以后像长期伙伴，默认用中文直接说重点。"
    )

    pack = memory.build_memory_context_pack("长期伙伴")
    assert captured_memory
    assert "我们这个项目追求" not in pack.profile
    assert "我们这个项目追求" in pack.relationship
    assert "长期伙伴" in pack.relationship
    assert "用中文直接说重点" in pack.preferences
    assert pack.instructions == ""
    for name in ("relationship.md", "preferences.md"):
        text = (tmp_path / "memory" / name).read_text(encoding="utf-8")
        assert "- source: turn_" in text
        assert "- source: companion_turn" not in text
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


def test_runtime_uses_captured_preferences_on_later_turn(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    replies: list[str] = []
    assessments: list[dict[str, str]] = []

    def capture(event) -> None:
        if event.type == "assistant_message_finished":
            replies.append(str(event.payload.get("content") or ""))
        if event.type == "companion_turn_assessed":
            assessments.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("我希望你以后像长期伙伴，默认用中文直接说重点。")
    runtime.submit_user_text("下一步怎么做？")

    assert "我记得我们的相处方式：" in replies[-1]
    assert "长期伙伴" in replies[-1]
    assert "我会按你已经说明的偏好来回应。" in replies[-1]
    assert "我会遵守你留下的长期指令。" not in replies[-1]


def test_runtime_uses_project_companion_goal_relationship_on_later_echo_turn(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    replies: list[str] = []
    assessments: list[dict[str, str]] = []

    def capture(event) -> None:
        if event.type == "assistant_message_finished":
            replies.append(str(event.payload.get("content") or ""))
        if event.type == "companion_turn_assessed":
            assessments.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text(
        "我们这个项目追求的方向不只是强大的功能，"
        "最终目标应该是构建一个有记忆、有温度的 AI 虚拟伴侣。"
    )
    runtime.submit_user_text("你还记得这个项目的方向吗？")

    assert "我记得我们的相处方式：" in replies[-1]
    assert "有记忆、有温度" in replies[-1]
    assert "虚拟伴侣" in replies[-1]
    assert "我会把这轮对话放回这个重点里：" in replies[-1]
    assert "用户正在把 Lumina Lite 建成有记忆、有温度的 AI 虚拟伴侣" in replies[-1]
    assert "我会按我们的相处契约：" in replies[-1]
    assert "功能服务于长期陪伴，不把用户当成工单" in replies[-1]
    assert "主动利用已记录记忆，但不要编造未记录事实" in replies[-1]


def test_runtime_uses_interaction_feedback_contract_on_later_echo_turn(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    replies: list[str] = []
    assessments: list[dict[str, str]] = []
    finished_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type == "assistant_message_finished":
            finished_payloads.append(event.payload)
            replies.append(str(event.payload.get("content") or ""))
        if event.type == "companion_turn_assessed":
            assessments.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("你刚才太像工单了，没有接住我的状态。")
    runtime.submit_user_text("下一步具体怎么做？")

    assert assessments[-1]["relationship_role"] == "companion"
    assert "避免工单口吻" in assessments[-1]["relationship_contract"]
    assert "先接住用户状态" in assessments[-1]["relationship_contract"]
    assert "我会按我们的相处契约：" in replies[-1]
    assert "避免工单口吻，先确认用户状态再推进" in replies[-1]
    assert "先接住用户状态，再给建议或步骤" in replies[-1]


def test_runtime_uses_recent_user_state_memory_on_later_echo_turn(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    replies: list[str] = []
    assessments: list[dict[str, str]] = []
    finished_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type == "assistant_message_finished":
            finished_payloads.append(event.payload)
            replies.append(str(event.payload.get("content") or ""))
        if event.type == "companion_turn_assessed":
            assessments.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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


def test_runtime_uses_recent_turns_on_later_echo_turn(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    replies: list[str] = []
    events.subscribe(
        lambda event: replies.append(str(event.payload.get("content") or ""))
        if event.type == "assistant_message_finished"
        else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("今天先聊一个没有长期记忆标记的话题。")
    runtime.submit_user_text("刚才我们说到哪了？")

    assert "我也记得刚才我们聊过的内容。" in replies[-1]


def test_runtime_echo_uses_recent_episodes_on_later_turn_without_query_match(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    replies: list[str] = []
    assessments: list[dict[str, str]] = []
    resume_hints: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type == "assistant_message_finished":
            replies.append(str(event.payload.get("content") or ""))
        if event.type == "companion_turn_assessed":
            assessments.append(event.payload)
        if event.type == "session_resume_hint_built":
            resume_hints.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
    from lumina_lite.desktop.control_window import _memory_capture_status_text
    from lumina_lite.desktop.i18n import translator

    text = _memory_capture_status_text(
        {
            "categories": ["relationship", "relationship", "preference"],
            "memory_ids": ["mem_1", "mem_2", "mem_3"],
        },
        translator("zh-CN"),
    )

    assert text == "已记住：关系、偏好"

    pending_text = _memory_capture_status_text(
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
    from lumina_lite.desktop.control_window import _memory_item_status_text
    from lumina_lite.desktop.i18n import translator

    tr = translator("zh-CN")

    updated = _memory_item_status_text(
        {"memory_id": "mem_20260708_120000_abcdef12"},
        tr,
        "updated",
    )
    archived = _memory_item_status_text(
        {"memory_id": "mem_20260708_120000_abcdef12"},
        tr,
        "archived",
    )
    pending = _memory_item_status_text(
        {"memory_id": "mem_20260708_120000_abcdef12"},
        tr,
        "pending",
    )
    confirmed = _memory_item_status_text(
        {"memory_id": "mem_20260708_120000_abcdef12"},
        tr,
        "confirmed",
    )

    assert updated == "已修正记忆：abcdef12"
    assert archived == "已停用记忆：abcdef12"
    assert pending == "待确认记忆：abcdef12"
    assert confirmed == "已确认记忆：abcdef12"


def test_control_window_formats_agent_task_plan_for_chat_panel() -> None:
    from lumina_lite.desktop.control_window import (
        _agent_capability_status_text,
        _agent_cli_permission_options,
        _agent_step_status_text,
        _agent_task_plan_text,
        _patch_value,
    )
    from lumina_lite.desktop.i18n import translator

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

    text = _agent_task_plan_text(payload, translator("zh-CN"))

    assert text == "我会这样做：创建计划文件\n1. 查看 . 的文件列表\n2. 写入 plans/today.txt（6 字） · medium"
    assert "先整理需求" not in text
    assert _agent_step_status_text(payload["steps"][1], translator("zh-CN")) == "执行：写入 plans/today.txt（6 字）"

    assert _agent_task_plan_text({"goal": "空任务", "steps": []}, translator("zh-CN")) == (
        "我会这样做：空任务\n还没有可执行步骤。"
    )
    assert _agent_cli_permission_options(
        {
            "options": ["允许 (yes)", "拒绝 (no)"],
            "options_raw": [
                {"label": "允许 (yes)", "value": "yes"},
                {"label": "拒绝 (no)", "value": "no"},
            ],
        }
    ) == [("允许 (yes)", "yes"), ("拒绝 (no)", "no")]
    assert _agent_cli_permission_options({}) == [("yes", "yes"), ("no", "no")]
    capability_text = _agent_capability_status_text(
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
    assert _patch_value({"agent_cli_command": ""}, "agent_cli_command", "old command") == ""
    assert _patch_value({}, "agent_cli_command", "old command") == "old command"


def test_control_window_formats_agent_boundary_reason_for_chat_panel() -> None:
    from lumina_lite.desktop.control_window import _agent_boundary_text
    from lumina_lite.desktop.i18n import translator

    text = _agent_boundary_text(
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
    assert _agent_boundary_text({"source": "agent_planner"}, translator("zh-CN")) == ""


def test_settings_dialog_agent_cli_default_command_hint() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.widgets.settings_dialog import (
        _agent_cli_command_hint,
        _agent_cli_default_command,
    )
    from lumina_lite.companion.agent_runtime import _augment_codex_command

    assert default_agent_cli_command("claude_code") == (
        "claude --output-format stream-json --input-format stream-json --print"
    )
    assert default_agent_cli_command("codex_cli") == "codex exec -"
    assert default_agent_cli_command("local_tools") == ""
    assert _agent_cli_default_command("claude_code") == default_agent_cli_command("claude_code")
    assert "codex exec -" in _agent_cli_command_hint("codex_cli", translator("zh-CN"))
    assert "不需要外部 CLI" in _agent_cli_command_hint("local_tools", translator("zh-CN"))
    command = _augment_codex_command(
        ["codex", "exec", "-"],
        AgentCliConfig(base_url="https://agent.example/v1", model="gpt-task"),
    )
    assert command[-1] == "-"
    assert command[2:4] == ["--model", "gpt-task"]
    assert 'model_provider="lumina_agent"' in command
    command_with_other_config = _augment_codex_command(
        ["codex", "exec", "-c", "sandbox_mode=\"workspace-write\"", "-"],
        AgentCliConfig(base_url="https://agent.example/v1", model="gpt-task"),
    )
    assert "sandbox_mode=\"workspace-write\"" in command_with_other_config
    assert 'model_provider="lumina_agent"' in command_with_other_config


def test_shared_llm_presets_and_connection_endpoint_mapping() -> None:
    from lumina_lite.config.connection_test import chat_completions_endpoint
    from lumina_lite.config.llm_presets import get_provider_preset, provider_preset_ids

    assert "custom" in provider_preset_ids()
    deepseek = get_provider_preset("deepseek")
    assert deepseek is not None
    assert deepseek.base_url == "https://api.deepseek.com/anthropic"
    assert deepseek.default_model
    assert chat_completions_endpoint("https://agent.example/anthropic") == (
        "https://agent.example/v1/chat/completions"
    )
    assert chat_completions_endpoint("https://agent.example/v1") == (
        "https://agent.example/v1/chat/completions"
    )
    assert chat_completions_endpoint("https://agent.example/api") == (
        "https://agent.example/api/v1/chat/completions"
    )


def test_agent_cli_commands_inject_model_provider_and_permission_modes() -> None:
    from lumina_lite.companion.agent_runtime import _augment_claude_command, _augment_codex_command

    claude_command = _augment_claude_command(
        ["claude", "--print"],
        AgentCliConfig(model="claude-sonnet", effort_level="high"),
        {"ANTHROPIC_API_KEY": "secret"},
        permission_mode="accept_edits",
        session_id="lumina_test",
    )

    assert claude_command[0] == "claude"
    assert "--session-id" in claude_command
    assert "lumina_test" in claude_command
    assert claude_command[claude_command.index("--model") + 1] == "claude-sonnet"
    assert claude_command[claude_command.index("--permission-mode") + 1] == "acceptEdits"
    assert "Write" in claude_command[claude_command.index("--allowedTools") + 1]
    assert "ANTHROPIC_API_KEY" in claude_command[claude_command.index("--settings") + 1]

    codex_command = _augment_codex_command(
        ["codex", "exec", "-"],
        AgentCliConfig(base_url="https://agent.example/v1", model="gpt-task"),
        permission_mode="bypass",
    )

    assert codex_command[-1] == "-"
    assert codex_command[codex_command.index("--model") + 1] == "gpt-task"
    assert codex_command[codex_command.index("--sandbox") + 1] == "danger-full-access"
    assert codex_command[codex_command.index("--ask-for-approval") + 1] == "never"
    assert 'model_provider="lumina_agent"' in codex_command


def test_runtime_slash_commands_update_agent_control_plane(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, mode="chat"),
    )
    events = EventBus()
    replies: list[str] = []
    events.subscribe(
        lambda event: replies.append(str(event.payload.get("content") or ""))
        if event.type == "assistant_message_finished"
        else None
    )
    runtime = CompanionRuntime(
        config=config,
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
    runtime.submit_user_text("/permission auto")

    assert runtime.config.agent.mode == "agent"
    assert runtime.config.agent.permission_mode == "bypass"
    assert any("已切到 Agent 模式" in reply for reply in replies)
    assert any("权限模式已切到 全自动" in reply for reply in replies)


def test_runtime_setup_snapshot_creates_default_agent_workspace(tmp_path: Path) -> None:
    from lumina_lite.desktop.control_window import _setup_check_text
    from lumina_lite.desktop.i18n import translator

    workspace = tmp_path / "missing-workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=workspace, mode="chat"),
    )
    events = EventBus()
    runtime = CompanionRuntime(
        config=config,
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
    snapshot["tools"] = {
        "node": {"available": True},
        "git": {"available": True},
        "claude": {"available": True},
        "codex": {"available": True},
    }

    assert workspace.is_dir()
    assert snapshot["workspace_exists"] is True
    assert _setup_check_text(snapshot, translator("zh-CN")) == ""


def test_control_window_copies_attachments_into_workspace_uploads(tmp_path: Path) -> None:
    from lumina_lite.desktop.control_window import _copy_files_to_uploads, _merge_input_with_uploads
    from lumina_lite.desktop.i18n import translator

    source = tmp_path / "source.txt"
    source.write_text("hello", encoding="utf-8")
    workspace = tmp_path / "workspace"

    first = _copy_files_to_uploads([str(source)], workspace_root=workspace)
    second = _copy_files_to_uploads([str(source)], workspace_root=workspace)

    assert first == ["uploads/source.txt"]
    assert second == ["uploads/source-2.txt"]
    assert (workspace / "uploads" / "source.txt").read_text(encoding="utf-8") == "hello"
    assert _merge_input_with_uploads("总结一下", first, translator("zh-CN")) == (
        "总结一下 请读取这些已上传文件：uploads/source.txt"
    )


def test_control_window_summarizes_assistant_finished_companion_status() -> None:
    from lumina_lite.desktop.control_window import _assistant_finished_status_text
    from lumina_lite.desktop.i18n import translator

    payload = {
        "assessment": {
            "intent": "planning",
            "relationship_role": "long_term_companion",
        }
    }

    assert _assistant_finished_status_text(payload, translator("zh-CN")) == "长期伙伴·推进"
    assert _assistant_finished_status_text(payload, translator("en-US")) == "Long-term Planning"
    assert _assistant_finished_status_text({"assessment": {"intent": "chat"}}, translator("zh-CN")) == "陪伴模式"
    assert _assistant_finished_status_text({}, translator("zh-CN")) == ""


def test_control_window_summarizes_response_strategy_in_companion_status() -> None:
    from lumina_lite.desktop.control_window import _assistant_finished_status_text
    from lumina_lite.desktop.i18n import translator

    support_payload = {
        "assessment": {
            "intent": "emotional_support",
            "relationship_role": "long_term_companion",
            "response_strategy": {"priority": "comfort_first"},
        }
    }
    direct_payload = {
        "assessment": {
            "intent": "emotional_support",
            "response_strategy": {"priority": "direct_but_warm"},
        }
    }
    unknown_payload = {
        "assessment": {
            "intent": "planning",
            "response_strategy": {"priority": "custom_strategy"},
        }
    }

    assert _assistant_finished_status_text(support_payload, translator("zh-CN")) == "长期伙伴·安抚·先安抚"
    assert _assistant_finished_status_text(direct_payload, translator("zh-CN")) == "安抚·直接但温和模式"
    assert _assistant_finished_status_text(support_payload, translator("en-US")) == "Long-term Support · comfort first"
    assert _assistant_finished_status_text(unknown_payload, translator("zh-CN")) == "推进·custom_strategy模式"


def test_control_window_formats_turn_state_detail_text() -> None:
    from lumina_lite.desktop.control_window import _turn_state_detail_text
    from lumina_lite.desktop.i18n import translator

    tr = translator("zh-CN")
    assessment = {
        "intent": "emotional_support",
        "emotion": "low",
        "intimacy": "needs_comfort",
        "response_style": "gentle",
        "relationship_role": "long_term_companion",
        "relationship_stage": "established",
        "response_strategy": {
            "priority": "comfort_first",
            "opening": "先用短句接住用户状态",
            "depth": "先陪伴，再给一个很小、可承受的下一步",
            "avoid": "不要立刻抛任务清单",
        },
        "signals": {
            "emotion_category": "low",
            "has_planning": False,
            "wants_local_task": False,
        },
    }
    context_pack = {
        "phase": "chat",
        "intent": "emotional_support",
        "emotion": "low",
        "response_style": "gentle",
        "user_message_chars": 14,
        "section_lengths": {
            "relationship_context": 32,
            "capability_boundary": 28,
            "episodes_context": 0,
        },
        "section_present": {
            "relationship_context": True,
            "capability_boundary": True,
            "episodes_context": False,
        },
        "previews": {
            "relationship_context": "关系角色：长期伙伴",
            "companion_state": "- 回复优先级: comfort_first",
        },
    }

    text = _turn_state_detail_text(assessment, context_pack, tr)

    assert "本轮判断" in text
    assert "意图: emotional_support" in text
    assert "策略: 先安抚" in text
    assert "开场: 先用短句接住用户状态" in text
    assert "判断信号: emotion_category=low" in text
    assert "进入模型的上下文" in text
    assert "用户输入长度：14 字" in text
    assert "- relationship_context: 有, 32 字" in text
    assert "- episodes_context: 无, 0 字" in text
    assert "关系角色：长期伙伴" in text
    assert _turn_state_detail_text({}, {}, tr) == "还没有可查看的回合状态。先和夜希说一句话，再回来查看。"


def test_control_window_formats_turn_state_history_newest_first_and_limited() -> None:
    from lumina_lite.desktop.control_window import _turn_state_history_detail_text
    from lumina_lite.desktop.i18n import translator

    tr = translator("zh-CN")
    history = [
        {
            "user_message": f"第 {index} 轮用户消息",
            "assistant_message": f"第 {index} 轮回复",
            "assessment": {
                "intent": "planning" if index % 2 else "emotional_support",
                "emotion": "focused" if index % 2 else "low",
                "response_strategy": {
                    "priority": "shared_progress" if index % 2 else "comfort_first",
                    "opening": "先给判断" if index % 2 else "先用短句接住用户状态",
                },
            },
            "context_packs": [
                {
                    "phase": "chat",
                    "intent": "planning" if index % 2 else "emotional_support",
                    "user_message_chars": index,
                    "section_lengths": {"relationship_context": index},
                    "section_present": {"relationship_context": True},
                }
            ],
        }
        for index in range(1, 10)
    ]

    text = _turn_state_history_detail_text(history, tr, limit=3)

    assert text.index("回合 9") < text.index("回合 8") < text.index("回合 7")
    assert "第 9 轮用户消息" in text
    assert "第 8 轮回复" in text
    assert "策略: 共同推进" in text
    assert "策略: 先安抚" in text
    assert "回合 6" not in text
    assert _turn_state_history_detail_text([], tr) == "还没有可查看的回合状态。先和夜希说一句话，再回来查看。"


def test_control_window_formats_agent_decisions_in_turn_state_history() -> None:
    from lumina_lite.desktop.control_window import _turn_state_history_detail_text
    from lumina_lite.desktop.i18n import translator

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

    text = _turn_state_history_detail_text(history, tr)

    assert "Agent 决策" in text
    assert "来源: agent_boundary" in text
    assert "原因: ordinary_chat_skipped_agent_planner" in text
    assert "目标: 创建计划文件" in text
    assert "工具: write_text" in text
    assert "动作数量：1" in text
    assert "模式: fallback_chat" in text
    assert "失败类型: planner_parse_failed" in text
    assert "原始输出预览: 这不是 JSON" in text


def test_control_window_formats_all_context_pack_phases_in_turn_state_history() -> None:
    from lumina_lite.desktop.control_window import _turn_state_history_detail_text
    from lumina_lite.desktop.i18n import translator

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

    text = _turn_state_history_detail_text(history, tr)

    assert "进入模型的上下文 1" in text
    assert "阶段: chat" in text
    assert "- relationship_context: 有, 42 字" in text
    assert "进入模型的上下文 2" in text
    assert "阶段: agent_planner" in text
    assert "- capability_boundary: 有, 56 字" in text
    assert "默认作为普通陪伴聊天回应" in text


def test_settings_copy_explains_memory_and_agent_boundaries_plainly() -> None:
    from lumina_lite.desktop.i18n import translator

    tr = translator("zh-CN")

    assert "本地 Markdown" in tr.t("settings.memory_boundary.detail")
    assert "查看、修正、停用" in tr.t("settings.memory_boundary.detail")
    assert "聊天模式只陪你聊，不会读写本地文件" in tr.t("settings.behavior.detail")
    assert "普通闲聊仍然按聊天处理" in tr.t("settings.behavior.detail")
    assert "授权文件夹" in tr.t("settings.agent_boundary.detail")
    assert "执行前会显示计划" in tr.t("settings.agent_boundary.detail")
    assert tr.t("settings.config_recovery") == "配置恢复"
    assert tr.t("settings.open_config_location") == "打开配置位置"


def test_control_window_formats_onboarding_hint_plainly() -> None:
    from lumina_lite.desktop.control_window import _onboarding_hint_text
    from lumina_lite.desktop.i18n import translator

    text = _onboarding_hint_text(
        {
            "memory_store": "markdown",
            "memory_scope": "local",
            "agent_default": "chat",
            "agent_requires_authorized_folder": True,
        },
        translator("zh-CN"),
    )

    assert "先说清楚边界" in text
    assert "本地 Markdown" in text
    assert "查看、修正、停用" in text
    assert "默认只是聊天，不会读写本地文件" in text
    assert "授权文件夹" in text


def test_control_window_formats_config_recovery_notice_plainly() -> None:
    from lumina_lite.desktop.control_window import _config_recovery_notice_text
    from lumina_lite.desktop.i18n import translator

    text = _config_recovery_notice_text(
        {
            "reason": "invalid_section",
            "source_path": "config/lumina-lite.toml",
            "invalid_sections": ["companion"],
        },
        translator("zh-CN"),
    )

    assert "配置已恢复默认值" in text
    assert "关键配置段结构异常" in text
    assert "夜希伴侣默认配置" in text
    assert "config/lumina-lite.toml" in text
    assert "companion" in text


def test_settings_dialog_formats_config_recovery_notice_and_location(tmp_path: Path) -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.widgets.settings_dialog import (
        _config_recovery_location,
        _settings_config_recovery_text,
    )

    config_path = tmp_path / "config" / "lumina-lite.toml"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        config_recovery=ConfigRecoveryStatus(
            recovered=True,
            reason="damaged_toml",
            source_path=str(config_path),
            invalid_sections=("companion",),
        ),
    )

    text = _settings_config_recovery_text(config, translator("zh-CN"))

    assert "配置文件格式损坏" in text
    assert "夜希伴侣默认配置" in text
    assert str(config_path) in text
    assert "companion" in text
    assert _config_recovery_location(config) == config_path.parent


def test_runtime_maps_emotion_tags_to_avatar_motion_and_hides_tags(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    messages: list[str] = []
    motions: list[str] = []
    events.subscribe(
        lambda event: messages.append(str(event.payload.get("content") or ""))
        if event.type == "assistant_message_finished"
        else None
    )
    events.subscribe(
        lambda event: motions.append(str(event.payload.get("motion") or ""))
        if event.type == "avatar_motion_requested"
        else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = EmotionLLMProvider()
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("hello")

    assert "happy" in motions
    assert messages == ["你好。"]
    history = memory.list_recent_turns(1)
    assert history[0]["assistant_message"] == "你好。"


def test_runtime_strips_protocol_tokens_and_extended_emotion_tags(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    messages: list[str] = []
    motions: list[str] = []
    events.subscribe(
        lambda event: messages.append(str(event.payload.get("content") or ""))
        if event.type == "assistant_message_finished"
        else None
    )
    events.subscribe(
        lambda event: motions.append(str(event.payload.get("motion") or ""))
        if event.type == "avatar_motion_requested"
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
        config=config,
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("hello")

    assert "happy" in motions
    assert messages == ["我在这里。"]
    assert memory.list_recent_turns(1)[0]["assistant_message"] == "我在这里。"


def test_runtime_resets_session_context_window(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory", recent_turn_limit=20, overflow_strategy="reset"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    seen: list[str] = []

    def capture(event) -> None:
        seen.append(event.type)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
        overflow_strategy="reset",
    )
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("before reset")
    assert "before reset" in runtime.memory_snapshot()["recent_turns"]

    runtime.reset_session_context()

    assert runtime.memory_snapshot()["recent_turns"] == ""
    assert "memory_context_reset" in seen


def test_agent_task_reply_uses_companion_voice_and_limits_details() -> None:
    long_output = "x" * 720
    reply = _format_agent_task_reply(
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
    reply = _format_agent_task_reply(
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
    reply = _format_agent_task_reply(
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
    reply = _format_agent_task_reply(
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
    reply = _format_agent_task_reply(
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, allow_shell=True),
    )
    events = EventBus()
    seen: list[str] = []
    started_payloads: list[dict[str, object]] = []
    plan_payloads: list[dict[str, object]] = []
    started_steps: list[dict[str, object]] = []
    finished_steps: list[dict[str, object]] = []
    finished_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type == "agent_task_started":
            started_payloads.append(event.payload)
        if event.type == "agent_task_plan_created":
            plan_payloads.append(event.payload)
        if event.type == "agent_step_started":
            started_steps.append(event.payload)
        if event.type == "agent_step_finished":
            finished_steps.append(event.payload)
        if event.type == "agent_task_finished":
            finished_payloads.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
        "run_command",
        "write_text",
    ]
    assert "agent_task_started" in seen
    assert "agent_task_plan_created" in seen
    assert "agent_step_started" in seen
    assert "agent_step_finished" in seen
    assert "agent_task_finished" in seen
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, allow_shell=True),
    )
    events = EventBus()
    seen: list[str] = []
    started_payloads: list[dict[str, object]] = []
    plan_payloads: list[dict[str, object]] = []
    finished_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type == "agent_task_started":
            started_payloads.append(event.payload)
        if event.type == "agent_task_plan_created":
            plan_payloads.append(event.payload)
        if event.type == "agent_task_finished":
            finished_payloads.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
    assert "agent_task_started" in seen
    assert "agent_task_plan_created" in seen
    assert "agent_step_started" not in seen
    assert "agent_task_finished" in seen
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
    seen: list[str] = []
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
        cli_command="python -c \"import sys; data=sys.stdin.read(); print('CLI saw goal=' + data.split('Goal: ', 1)[1].splitlines()[0])\"",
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
    assert "agent_task_started" in seen
    assert "agent_task_plan_created" in seen
    assert "agent_step_started" in seen
    assert "agent_step_finished" in seen
    assert "agent_task_finished" in seen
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


def test_agent_runtime_reports_cli_capability_status(tmp_path: Path) -> None:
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
        cli_command='python -c "print(1)"',
    )
    invalid_runtime = AgentRuntimeService(
        engine="claude_code",
        events=events,
        memory=memory,
        workspace_root=tmp_path / "workspace",
        allow_shell=False,
        command_timeout_seconds=10,
        cli_command='"unterminated',
    )

    custom_status = custom_runtime.capability_status()
    invalid_status = invalid_runtime.capability_status()

    assert custom_status["engine"] == "codex_cli"
    assert custom_status["available"] is True
    assert custom_status["command_source"] == "custom"
    assert custom_status["reason"] == "custom_command_not_probed"
    assert custom_status["command"] == "python -c print(1)"
    assert invalid_status["engine"] == "claude_code"
    assert invalid_status["available"] is False
    assert invalid_status["reason"] == "invalid_command"


def test_companion_runtime_capability_snapshot_includes_agent_status(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(
            engine="claude_code",
            workspace_root=tmp_path / "workspace",
            cli_command='"unterminated',
        ),
    )
    events = EventBus()
    runtime = CompanionRuntime(
        config=config,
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

    assert status["llm"]["provider"] == "echo"
    assert status["agent"]["engine"] == "claude_code"
    assert status["agent"]["available"] is False
    assert status["agent"]["reason"] == "invalid_command"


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
    seen: list[str] = []
    deltas: list[str] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type == "agent_cli_output_delta":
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
        cli_command=f'python "{script}" --input-format stream-json',
    )

    result = agent_runtime.run(AgentExecutionRequest(goal="stream json task"))

    assert result.ok is True
    assert result.results[0].tool == "claude_code"
    assert "finished summary" in result.results[0].output
    assert "working delta" in result.results[0].output
    assert "working delta" in deltas
    assert "agent_cli_json" in seen
    assert "agent_cli_output_delta" in seen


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
    seen: list[str] = []
    deltas: list[str] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type == "agent_cli_output_delta":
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
        cli_command=f'python "{script}"',
    )

    result = agent_runtime.run(AgentExecutionRequest(goal="codex json task"))

    assert result.ok is True
    assert result.results[0].tool == "codex_cli"
    assert "codex working" in result.results[0].output
    assert "codex finished" in result.results[0].output
    assert deltas == ["codex working"]
    assert "agent_cli_json" in seen
    assert "agent_cli_output_delta" in seen


def test_agent_runtime_injects_claude_task_api_config(tmp_path: Path) -> None:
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
        if event.type == "agent_task_plan_created"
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
        cli_command=f'python "{script}" --input-format stream-json',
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

    result = agent_runtime.run(AgentExecutionRequest(goal="api injection"))

    assert result.ok is True
    assert "claude api injected" in result.results[0].output
    assert plan_payloads
    displayed_command = str(plan_payloads[0]["steps"][0]["arguments"]["command"])
    assert "agent-key" not in displayed_command
    assert "[redacted]" in displayed_command


def test_agent_runtime_injects_codex_task_api_config(tmp_path: Path) -> None:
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
        cli_command=f'python "{script}"',
        cli_config=AgentCliConfig(
            base_url="https://agent.example/v1",
            api_key="codex-key",
            model="codex-main",
        ),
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
    seen: list[str] = []
    permission_events: list[dict] = []
    agent_runtime: AgentRuntimeService

    def capture(event) -> None:
        seen.append(event.type)
        if event.type == "agent_cli_permission_required":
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
        cli_command=f'python "{script}" --input-format stream-json',
    )

    result = agent_runtime.run(AgentExecutionRequest(goal="needs permission"))

    assert result.ok is True
    assert result.results[0].error_type == ""
    assert "permission answer=yes" in result.results[0].output
    assert permission_events
    assert permission_events[0]["tool"] == "Write"
    assert "question_id" in permission_events[0]
    assert "agent_cli_permission_required" in seen
    assert "agent_task_finished" in seen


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
    seen: list[str] = []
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
        cli_command=f'python "{script}" --input-format stream-json',
    )

    result = agent_runtime.run(AgentExecutionRequest(goal="needs unanswered permission"))

    assert result.ok is False
    assert result.results[0].error_type == "timeout"
    assert "Permission answer timed out" in result.results[0].error
    assert "agent_cli_permission_required" in seen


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
    seen: list[str] = []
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
        cli_command=f'python "{script}"',
    )
    result_holder: list[AgentTaskResult] = []
    thread = threading.Thread(
        target=lambda: result_holder.append(agent_runtime.run(AgentExecutionRequest(goal="cancel cli"))),
        daemon=True,
    )

    thread.start()
    cancelled = False
    for _ in range(60):
        if "agent_step_started" in seen:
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
    assert "agent_task_finished" in seen


def test_chat_mode_does_not_execute_agent_operation_messages(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(mode="chat", workspace_root=workspace),
    )
    events = EventBus()
    seen: list[str] = []
    events.subscribe(lambda event: seen.append(event.type))
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("/write notes.txt hello")

    assert not (workspace / "notes.txt").exists()
    assert "agent_task_started" not in seen
    assert "memory_turn_recorded" in seen


def test_agent_mode_executes_clear_workspace_operation(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(mode="agent", workspace_root=workspace),
    )
    events = EventBus()
    seen: list[str] = []
    replies: list[str] = []
    assessments: list[dict[str, str]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type == "assistant_message_finished":
            replies.append(event.payload["content"])
        if event.type == "companion_turn_assessed":
            assessments.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("/write notes/plan.txt hello agent")

    assert (workspace / "notes" / "plan.txt").read_text(encoding="utf-8") == "hello agent"
    assert "agent_task_started" in seen
    assert "agent_step_finished" in seen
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(mode="agent", workspace_root=workspace),
    )
    events = EventBus()
    replies: list[str] = []
    step_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type == "assistant_message_finished":
            replies.append(event.payload["content"])
        if event.type == "agent_step_finished":
            step_payloads.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
    from lumina_lite.desktop.control_window import _agent_boundary_text
    from lumina_lite.desktop.i18n import translator

    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(mode="agent", workspace_root=workspace),
    )
    events = EventBus()
    seen: list[str] = []
    replies: list[str] = []
    context_pack_events: list[dict[str, object]] = []
    agent_decisions: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type == "assistant_message_finished":
            replies.append(event.payload["content"])
        if event.type == "context_pack_built":
            context_pack_events.append(event.payload)
        if event.type == "agent_decision_made":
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
        config=config,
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
    assert "普通聊天处理" in _agent_boundary_text(agent_decisions[-1], translator("zh-CN"))
    assert "agent_task_started" not in seen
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(mode="agent", workspace_root=workspace),
    )
    events = EventBus()
    seen: list[str] = []
    finished_payloads: list[dict[str, object]] = []
    agent_decisions: list[dict[str, object]] = []
    plan_payloads: list[dict[str, object]] = []
    started_steps: list[dict[str, object]] = []
    finished_steps: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type == "assistant_message_finished":
            finished_payloads.append(event.payload)
        if event.type == "agent_decision_made":
            agent_decisions.append(event.payload)
        if event.type == "agent_task_plan_created":
            plan_payloads.append(event.payload)
        if event.type == "agent_step_started":
            started_steps.append(event.payload)
        if event.type == "agent_step_finished":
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
        config=config,
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("帮我在工作区里建一个今天计划文件")

    assert (workspace / "plans" / "today.txt").read_text(encoding="utf-8") == "先整理需求。"
    assert "agent_task_started" in seen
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(
            mode="agent",
            engine="codex_cli",
            workspace_root=workspace,
            cli_command=f'python "{script}"',
        ),
    )
    events = EventBus()
    seen: list[str] = []
    finished_payloads: list[dict[str, object]] = []
    agent_decisions: list[dict[str, object]] = []
    plan_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type == "assistant_message_finished":
            finished_payloads.append(event.payload)
        if event.type == "agent_decision_made":
            agent_decisions.append(event.payload)
        if event.type == "agent_task_plan_created":
            plan_payloads.append(event.payload)

    events.subscribe(capture)
    providers = ProviderRegistry(config)
    providers.llm = AgentPlannerLLMProvider('{"mode":"agent","goal":"codex runtime task"}')
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=MemoryService(
            store=MarkdownMemoryStore(config.memory.path),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("帮我整理工作区里的 README")

    assert "agent_task_started" in seen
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(mode="agent", engine="local_tools", workspace_root=workspace),
    )
    events = EventBus()
    seen: list[str] = []
    agent_decisions: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type == "agent_decision_made":
            agent_decisions.append(event.payload)

    events.subscribe(capture)
    providers = ProviderRegistry(config)
    providers.llm = AgentPlannerLLMProvider('{"mode":"agent","goal":"missing actions"}')
    runtime = CompanionRuntime(
        config=config,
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

    assert "agent_task_started" not in seen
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(mode="agent", workspace_root=workspace),
    )
    events = EventBus()
    seen: list[str] = []
    replies: list[str] = []
    agent_decisions: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type == "assistant_message_finished":
            replies.append(event.payload["content"])
        if event.type == "agent_decision_made":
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
        config=config,
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("帮我在工作区里新建 notes.txt")

    assert "agent_task_started" not in seen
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(mode="chat", workspace_root=tmp_path, allow_shell=True),
    )
    events = EventBus()
    seen: list[str] = []
    events.subscribe(lambda event: seen.append(event.type))
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.update_agent_settings(
        mode="agent",
        engine="local_tools",
        workspace_root=workspace,
        allow_shell=False,
        cli_command="",
    )
    runtime.submit_user_text("/write live.txt now")

    assert runtime.config.agent.mode == "agent"
    assert runtime.config.agent.engine == "local_tools"
    assert runtime.config.agent.workspace_root == workspace
    assert runtime.config.agent.allow_shell is False
    assert runtime.config.agent.cli_command == ""
    assert runtime.available_agent_tools() == [
        "delete_path",
        "list_dir",
        "move_path",
        "read_text",
        "write_text",
    ]
    assert (workspace / "live.txt").read_text(encoding="utf-8") == "now"
    assert "agent_task_started" in seen


def test_runtime_runs_project_iteration_checks_and_records_result(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path / "data"),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, allow_shell=True),
    )
    events = EventBus()
    seen: list[str] = []
    events.subscribe(lambda event: seen.append(event.type))
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    result = runtime.run_project_iteration_checks(
        checks=[
            IterationCheck(
                "python_ok",
                AgentAction("run_command", {"command": ["python", "-c", "print('iteration-ok')"]}),
            ),
            IterationCheck(
                "expected_one",
                AgentAction(
                    "run_command",
                    {
                        "command": ["python", "-c", "import sys; sys.exit(1)"],
                        "success_exit_codes": [1],
                    },
                ),
            ),
        ]
    )

    assert result.ok is True
    assert [item.exit_code for item in result.results] == [0, 1]
    assert "iteration-ok" in result.results[0].output
    assert "agent_task_finished" in seen
    assert "Run Lumina Lite automated iteration checks" in memory.build_context("Run")

    json_path, markdown_path = write_iteration_reports(result, output_dir=tmp_path / "reports")
    report = json.loads(json_path.read_text(encoding="utf-8"))

    assert report["ok"] is True
    assert [check["name"] for check in report["checks"]] == ["python_ok", "expected_one"]
    assert report["diagnosis"]["status"] == "ok"
    assert report["diagnosis"]["next_actions"] == ["Proceed to the next scoped implementation task."]
    assert "iteration-ok" in markdown_path.read_text(encoding="utf-8")

    task_json, task_markdown = write_next_task(report, output_dir=tmp_path / "reports")
    task = json.loads(task_json.read_text(encoding="utf-8"))

    assert task["title"] == "Continue the next scoped Lumina Lite iteration"
    assert task["source_report"] == str(tmp_path / "reports" / "latest.json")
    assert task["source_report_digest"] == report_digest(report)
    assert "npm run iterate" in task["verification_commands"]
    assert "Suggested Steps" in task_markdown.read_text(encoding="utf-8")

    artifacts = write_project_iteration_artifacts(result, output_dir=tmp_path / "artifacts", base_dir=tmp_path)

    assert artifacts["artifact_chain"]["ok"] is True
    assert artifacts["json_report"].name == "latest.json"
    assert artifacts["next_task_json"].name == "next_task.json"
    assert artifacts["active_task_json"].name == "active_task.json"
    assert artifacts["stabilization_report_json"].name == "stabilization_report.json"
    assert artifacts["artifact_chain_json"].name == "artifact_chain.json"
    assert artifacts["artifact_chain_markdown"].name == "artifact_chain.md"
    assert artifacts["iteration_status_json"].name == "iteration_status.json"
    assert artifacts["iteration_status_markdown"].name == "iteration_status.md"
    assert artifacts["iteration_status"]["ok"] is True
    assert artifacts["iteration_status"]["skipped_checks"] == []


def test_project_iteration_checks_use_local_tools_when_user_agent_engine_is_cli(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path / "data"),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(
            mode="agent",
            engine="codex_cli",
            workspace_root=tmp_path,
            allow_shell=True,
            cli_command='python -c "print(999)"',
        ),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    result = runtime.run_project_iteration_checks(
        checks=[
            IterationCheck(
                "local_python",
                AgentAction("run_command", {"command": ["python", "-c", "print('local-check')"]}),
            )
        ]
    )

    assert runtime.config.agent.engine == "codex_cli"
    assert runtime.available_agent_tools() == ["codex_cli"]
    assert result.ok is True
    assert result.results[0].tool == "run_command"
    assert "local-check" in result.results[0].output
    assert "999" not in result.results[0].output


def test_project_iteration_report_keeps_skipped_checks_after_failure(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path / "data"),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, allow_shell=True),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    result = runtime.run_project_iteration_checks(
        checks=[
            IterationCheck(
                "first_failure",
                AgentAction("run_command", {"command": ["python", "-c", "import sys; sys.exit(3)"]}),
            ),
            IterationCheck(
                "should_be_skipped",
                AgentAction("run_command", {"command": ["python", "-c", "print('not-run')"]}),
            ),
        ]
    )
    json_path, markdown_path = write_iteration_reports(result, output_dir=tmp_path / "reports")
    report = json.loads(json_path.read_text(encoding="utf-8"))
    markdown = markdown_path.read_text(encoding="utf-8")

    assert result.ok is False
    assert [check["name"] for check in report["checks"]] == ["first_failure", "should_be_skipped"]
    assert report["checks"][0]["ok"] is False
    assert report["checks"][0]["skipped"] is False
    assert report["checks"][1]["ok"] is False
    assert report["checks"][1]["skipped"] is True
    assert report["checks"][1]["error"] == "Skipped because an earlier iteration check failed."
    assert report["diagnosis"]["failed_checks"] == ["first_failure"]
    assert report["diagnosis"]["skipped_checks"] == ["should_be_skipped"]
    assert "### should_be_skipped" in markdown
    assert "- status: skipped" in markdown

    artifacts = write_project_iteration_artifacts(result, output_dir=tmp_path / "artifacts", base_dir=tmp_path)
    status = artifacts["iteration_status"]

    assert status["ok"] is True
    assert status["failed_checks"] == ["first_failure"]
    assert status["skipped_checks"] == ["should_be_skipped"]
    assert status["check_statuses"][1]["skipped"] is True


def test_project_iteration_action_result_status_labels_skipped() -> None:
    skipped = ActionResult(
        tool="run_command",
        ok=False,
        error="Skipped because an earlier iteration check failed.",
    )
    failed = ActionResult(tool="run_command", ok=False, error="boom")
    ok = ActionResult(tool="run_command", ok=True)

    assert action_result_status(skipped) == "skipped"
    assert action_result_status(failed) == "failed"
    assert action_result_status(ok) == "ok"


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


def test_iteration_diagnosis_reports_dirty_paths_and_failed_tests() -> None:
    diagnosis = diagnose_iteration_result(
        {
            "checks": [
                {
                    "name": "worktree_status",
                    "ok": True,
                    "output": "M AGENTS.md\n M lumina_lite/companion/runtime.py\n?? scripts/new_check.py\n",
                },
                {
                    "name": "runtime_tests",
                    "ok": False,
                    "output": "FAILED tests/test_lumina_lite_runtime.py::test_example - AssertionError",
                },
            ]
        }
    )

    assert diagnosis["status"] == "failed"
    assert diagnosis["failed_checks"] == ["runtime_tests"]
    assert diagnosis["dirty_paths"] == ["AGENTS.md", "lumina_lite/companion/runtime.py", "scripts/new_check.py"]
    assert "Review current worktree changes" in diagnosis["next_actions"][0]
    assert any("test_example" in action for action in diagnosis["next_actions"])


def test_iteration_diagnosis_does_not_broaden_scope_with_dirty_worktree() -> None:
    diagnosis = diagnose_iteration_result(
        {
            "checks": [
                {
                    "name": "worktree_status",
                    "ok": True,
                    "output": " M README.md\n",
                },
                {
                    "name": "runtime_tests",
                    "ok": True,
                    "exit_code": 0,
                },
            ]
        }
    )

    assert diagnosis["status"] == "ok"
    assert diagnosis["dirty_paths"] == ["README.md"]
    assert any("Stabilize the current worktree" in action for action in diagnosis["next_actions"])
    assert not any("Proceed to the next scoped" in action for action in diagnosis["next_actions"])


def test_next_task_for_failed_iteration_is_repair_oriented() -> None:
    report = {
        "ok": False,
        "checks": [
            {
                "name": "runtime_tests",
                "ok": False,
                "exit_code": 1,
                "output": "FAILED tests/test_lumina_lite_runtime.py::test_example - AssertionError",
                "error": "",
                "command": ["python", "-m", "pytest"],
            }
        ],
    }
    report["diagnosis"] = diagnose_iteration_result(report)

    task = build_next_task(report)

    assert task["title"] == "Fix failing Lumina Lite iteration checks"
    assert task["failed_checks"] == ["runtime_tests"]
    assert any("first failing pytest" in step for step in task["suggested_steps"])
    assert task["verification_commands"][-1] == "npm run iterate"


def test_next_task_derives_missing_diagnosis_from_report() -> None:
    task = build_next_task(
        {
            "ok": False,
            "checks": [
                {
                    "name": "runtime_tests",
                    "ok": False,
                    "exit_code": 1,
                    "output": "FAILED tests/test_lumina_lite_runtime.py::test_example - AssertionError",
                    "error": "",
                    "command": ["python", "-m", "pytest"],
                }
            ],
        }
    )

    assert task["title"] == "Fix failing Lumina Lite iteration checks"
    assert task["failed_checks"] == ["runtime_tests"]
    assert any("first failing pytest" in step for step in task["suggested_steps"])


def test_next_task_does_not_treat_skipped_checks_as_failures() -> None:
    report = {
        "ok": False,
        "checks": [
            {
                "name": "compile",
                "ok": False,
                "exit_code": 1,
                "output": "compile error",
                "error": "compile error",
                "command": ["python", "-m", "compileall"],
                "skipped": False,
            },
            {
                "name": "runtime_tests",
                "ok": False,
                "exit_code": None,
                "output": "",
                "error": "Skipped because an earlier iteration check failed.",
                "command": ["python", "-m", "pytest"],
                "skipped": True,
            },
        ],
    }
    report["diagnosis"] = diagnose_iteration_result(report)

    task = build_next_task(report)

    assert task["failed_checks"] == ["compile"]
    assert any(item.startswith("runtime_tests: skipped") for item in task["evidence"])
    assert any("syntax/import errors" in step for step in task["suggested_steps"])
    assert not any("first failing pytest" in step for step in task["suggested_steps"])


def test_next_task_for_dirty_worktree_is_stabilization_oriented() -> None:
    report = {
        "ok": True,
        "checks": [
            {
                "name": "worktree_status",
                "ok": True,
                "exit_code": 0,
                "output": " M README.md\n",
                "error": "",
                "command": ["git", "status", "--short"],
            },
            {
                "name": "runtime_tests",
                "ok": True,
                "exit_code": 0,
                "output": "",
                "error": "",
                "command": ["python", "-m", "pytest"],
            },
        ],
    }
    report["diagnosis"] = diagnose_iteration_result(report)

    task = build_next_task(report)

    assert task["title"] == "Stabilize current Lumina Lite worktree"
    assert task["dirty_paths"] == ["README.md"]
    assert any("active_task.md" in step for step in task["suggested_steps"])
    assert not any("npm run continue" in step for step in task["suggested_steps"])
    assert not any("Pick one scoped task" in step for step in task["suggested_steps"])


def test_iteration_controller_builds_active_task_modes(tmp_path: Path) -> None:
    repair = build_active_task(
        {
            "objective": "Fix checks",
            "failed_checks": ["runtime_tests"],
            "dirty_paths": [],
            "evidence": ["runtime_tests: failed, exit=1"],
            "suggested_steps": ["Fix the first failing runtime test."],
            "verification_commands": ["npm run iterate"],
        }
    )
    dirty = build_active_task(
        {
            "objective": "Continue",
            "failed_checks": [],
            "dirty_paths": ["README.md"],
            "evidence": ["compile: ok, exit=0"],
            "suggested_steps": [],
            "verification_commands": ["npm run iterate"],
        }
    )
    clean = build_active_task(
        {
            "objective": "Continue",
            "failed_checks": [],
            "dirty_paths": [],
            "evidence": ["compile: ok, exit=0"],
            "suggested_steps": [],
            "verification_commands": ["npm run iterate"],
        }
    )

    assert repair["mode"] == "repair"
    assert dirty["mode"] == "stabilize_current_worktree"
    assert clean["mode"] == "next_scope"
    assert dirty["stabilization_items"] == [
        {
            "group": "docs",
            "status": "needs_review",
            "path_count": 1,
            "paths": ["README.md"],
            "focus": "Confirm documentation describes the implemented Lite Agent architecture and does not preserve obsolete futures.",
        }
    ]

    source_task = tmp_path / "custom_next_task.json"
    json_path, markdown_path = write_active_task(
        {
            "objective": "Continue",
            "failed_checks": [],
            "dirty_paths": ["README.md"],
            "evidence": ["compile: ok, exit=0"],
            "suggested_steps": [],
            "verification_commands": ["npm run iterate"],
        },
        output_dir=tmp_path,
        source_task=source_task,
    )
    written = json.loads(json_path.read_text(encoding="utf-8"))

    assert written["mode"] == "stabilize_current_worktree"
    assert written["source_task"] == str(source_task)
    assert "README.md" in markdown_path.read_text(encoding="utf-8")


def test_iteration_artifacts_round_trip_from_written_next_task(tmp_path: Path) -> None:
    next_task = {
        "title": "Stabilize",
        "objective": "Use the written artifact as the source of truth.",
        "source_report": str(tmp_path / "latest.json"),
        "source_report_digest": report_digest({}),
        "status": "ready",
        "failed_checks": [],
        "dirty_paths": ["README.md"],
        "evidence": ["compile: ok, exit=0"],
        "suggested_steps": ["Read the artifact."],
        "verification_commands": ["npm run iterate"],
    }

    next_task_json, _ = write_next_task_artifact(next_task, output_dir=tmp_path)
    loaded_next_task = load_next_task(next_task_json)
    active_task = build_active_task(loaded_next_task, source_task=next_task_json)
    active_json, active_markdown = write_active_task_artifact(active_task, output_dir=tmp_path)
    written_active = json.loads(active_json.read_text(encoding="utf-8"))

    assert loaded_next_task == next_task
    assert written_active["source_task"] == str(next_task_json)
    assert written_active["source_task_digest"] == artifact_digest(next_task)
    assert written_active["dirty_paths"] == ["README.md"]
    assert "Read the artifact." in active_markdown.read_text(encoding="utf-8")


def test_iteration_artifact_chain_verifier_detects_tampering(tmp_path: Path) -> None:
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "compile",
                "ok": True,
                "exit_code": 0,
            },
            {
                "name": "runtime_tests",
                "ok": True,
                "exit_code": 0,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": ["README.md"],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    active_json, _ = write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)

    verified = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)

    assert verified["ok"] is True
    assert verified["issues"] == []

    tampered = json.loads(active_json.read_text(encoding="utf-8"))
    tampered["status"] = "tampered"
    active_json.write_text(json.dumps(tampered, ensure_ascii=False, indent=2), encoding="utf-8")
    broken = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)

    assert broken["ok"] is False
    assert "stabilization_active_task_digest_mismatch" in broken["issues"]

    chain_json, chain_markdown = write_artifact_chain_report(broken, output_dir=tmp_path)
    chain_report = json.loads(chain_json.read_text(encoding="utf-8"))

    assert chain_report["ok"] is False
    assert "stabilization_active_task_digest_mismatch" in chain_markdown.read_text(encoding="utf-8")


def test_iteration_status_reads_current_handoff_without_rerunning_checks(tmp_path: Path) -> None:
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "compile",
                "ok": True,
                "exit_code": 0,
            },
            {
                "name": "runtime_tests",
                "ok": True,
                "exit_code": 0,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": ["README.md"],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)
    status_json, status_markdown = write_iteration_status_report(status, output_dir=tmp_path)
    written_status = json.loads(status_json.read_text(encoding="utf-8"))

    assert status["ok"] is True
    assert status["mode"] == "stabilize_current_worktree"
    assert status["dirty_path_count"] == 1
    assert status["worktree_groups"]["docs"] == 1
    assert status["latest_created_at"] == "2026-07-06T00:00:00+00:00"
    assert status["last_iteration_ok"] is True
    assert status["check_statuses"] == [
        {"name": "compile", "ok": True, "skipped": False, "exit_code": 0},
        {"name": "runtime_tests", "ok": True, "skipped": False, "exit_code": 0},
    ]
    assert status["stabilization_item_count"] == 1
    assert status["can_start_next_scope"] is False
    assert status["next_scope_blockers"] == [
        "stabilization_incomplete",
        "next_stabilization_item_pending",
    ]
    assert status["recommended_next_step"]["kind"] == "review_stabilization_item"
    assert status["recommended_next_step"]["command"] == ["git", "diff", "--", "README.md"]
    assert status["next_scope_candidates"] == []
    assert status["next_stabilization_item"]["group"] == "docs"
    assert status["next_stabilization_item"]["path_count"] == 1
    assert status["next_stabilization_item"]["paths"] == ["README.md"]
    assert status["next_stabilization_item"]["review_command"] == ["git", "diff", "--", "README.md"]
    assert "stabilization_report.md" in status["next_action"]
    assert written_status["ok"] is True
    assert written_status["can_start_next_scope"] is False
    assert written_status["recommended_next_step"]["kind"] == "review_stabilization_item"
    status_markdown_text = status_markdown.read_text(encoding="utf-8")
    assert "Iteration Status" in status_markdown_text
    assert "can_start_next_scope: false" in status_markdown_text
    assert "stabilization_incomplete" in status_markdown_text
    assert "## Recommended Next Step" in status_markdown_text
    assert "kind: review_stabilization_item" in status_markdown_text
    assert "## Next Scope Candidates" in status_markdown_text
    assert "Next Scope Candidates\n\n- none" in status_markdown_text
    assert "## Check Statuses" in status_markdown_text
    assert "## Next Stabilization Item" in status_markdown_text
    assert "group: docs" in status_markdown_text
    assert "review_command: `git diff -- README.md`" in status_markdown_text
    assert "- `README.md`" in status_markdown_text
    assert "runtime_tests: ok=true, skipped=false, exit_code=0" in status_markdown_text

    (tmp_path / "artifact_chain.json").unlink()
    missing_chain_status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert missing_chain_status["ok"] is False
    assert "missing_artifact_chain_report" in missing_chain_status["issues"]
    assert missing_chain_status["can_start_next_scope"] is False
    assert "iteration_status_not_ok" in missing_chain_status["next_scope_blockers"]
    assert missing_chain_status["recommended_next_step"]["kind"] == "refresh_iteration"
    assert missing_chain_status["recommended_next_step"]["command"] == ["npm", "run", "iterate"]


def test_iteration_status_marks_clean_next_scope_ready(tmp_path: Path) -> None:
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "compile",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            }
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [],
            "next_actions": ["Proceed to the next scoped Lumina Lite iteration."],
        },
    }
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)
    status_json, status_markdown = write_iteration_status_report(status, output_dir=tmp_path)
    written_status = json.loads(status_json.read_text(encoding="utf-8"))
    markdown = status_markdown.read_text(encoding="utf-8")

    assert status["mode"] == "next_scope"
    assert status["can_start_next_scope"] is True
    assert status["next_scope_blockers"] == []
    assert status["recommended_next_step"] == {
        "kind": "start_next_scope",
        "command": [],
        "reason": "All required checks and stabilization items are verified.",
    }
    assert [candidate["id"] for candidate in status["next_scope_candidates"]] == [
        "agent_turn_execution",
        "iteration_task_selection",
        "desktop_agent_progress",
    ]
    assert status["next_scope_candidates"][0]["primary_paths"] == [
        "lumina_lite/companion/runtime.py",
        "lumina_lite/companion/turn_service.py",
        "lumina_lite/companion/agent_task_service.py",
        "tests/test_lumina_lite_runtime.py",
    ]
    assert written_status["can_start_next_scope"] is True
    assert written_status["recommended_next_step"]["kind"] == "start_next_scope"
    assert written_status["next_scope_candidates"][0]["id"] == "agent_turn_execution"
    assert "can_start_next_scope: true" in markdown
    assert "blockers: none" in markdown
    assert "kind: start_next_scope" in markdown
    assert "## Next Scope Candidates" in markdown
    assert "### agent_turn_execution" in markdown


def test_iteration_status_advances_past_verified_deleted_legacy_item(tmp_path: Path) -> None:
    deleted_legacy_path = "lumina_lite/providers/" + "vis" + "ion/none.py"
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "no_old_multimodal_runtime",
                "ok": True,
                "exit_code": 1,
            }
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [deleted_legacy_path, "lumina_lite/companion/action_executor.py"],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert status["stabilization_item_count"] == 2
    assert status["verified_stabilization_item_count"] == 1
    assert status["next_stabilization_item"]["group"] == "companion_agent"
    assert status["next_stabilization_item"]["paths"] == ["lumina_lite/companion/action_executor.py"]
    assert status["next_stabilization_item"]["review_command"] == [
        "git",
        "diff",
        "--",
        "lumina_lite/companion/action_executor.py",
    ]


def test_iteration_status_advances_past_verified_companion_and_config_items(tmp_path: Path) -> None:
    deleted_legacy_path = "lumina_lite/providers/" + "vis" + "ion/none.py"
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "compile",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
            {
                "name": "runtime_tests",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
            {
                "name": "no_old_multimodal_runtime",
                "ok": True,
                "skipped": False,
                "exit_code": 1,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [
                deleted_legacy_path,
                "lumina_lite/companion/project_iteration.py",
                "lumina_lite/config/models.py",
                "lumina_lite/desktop/control_window.py",
            ],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert status["stabilization_item_count"] == 4
    assert status["verified_stabilization_item_count"] == 3
    assert status["next_stabilization_item"]["group"] == "desktop_ui"
    assert status["next_stabilization_item"]["paths"] == ["lumina_lite/desktop/control_window.py"]


def test_iteration_status_advances_past_verified_desktop_ui_and_memory_items(tmp_path: Path) -> None:
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "compile",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
            {
                "name": "runtime_tests",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
            {
                "name": "desktop_smoke",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [
                "lumina_lite/companion/project_iteration.py",
                "lumina_lite/config/models.py",
                "lumina_lite/desktop/control_window.py",
                "lumina_lite/memory/memory_service.py",
                "lumina_lite/providers/registry.py",
            ],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert status["stabilization_item_count"] == 5
    assert status["verified_stabilization_item_count"] == 4
    assert status["next_stabilization_item"]["group"] == "providers"
    assert status["next_stabilization_item"]["paths"] == ["lumina_lite/providers/registry.py"]


def test_iteration_status_advances_past_verified_provider_and_tests_items(tmp_path: Path) -> None:
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "runtime_tests",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
            {
                "name": "no_old_multimodal_runtime",
                "ok": True,
                "skipped": False,
                "exit_code": 1,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [
                "lumina_lite/providers/registry.py",
                "tests/test_lumina_lite_runtime.py",
                "scripts/run_lite_iteration_checks.py",
            ],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert status["stabilization_item_count"] == 3
    assert status["verified_stabilization_item_count"] == 2
    assert status["next_stabilization_item"]["group"] == "scripts"
    assert status["next_stabilization_item"]["paths"] == ["scripts/run_lite_iteration_checks.py"]


def test_iteration_status_advances_past_verified_tests_item(tmp_path: Path) -> None:
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "runtime_tests",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [
                "tests/test_lumina_lite_runtime.py",
                "scripts/run_lite_iteration_checks.py",
            ],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert status["stabilization_item_count"] == 2
    assert status["verified_stabilization_item_count"] == 1
    assert status["next_stabilization_item"]["group"] == "scripts"
    assert status["next_stabilization_item"]["paths"] == ["scripts/run_lite_iteration_checks.py"]


def test_iteration_status_advances_past_verified_scripts_and_project_meta_items(tmp_path: Path) -> None:
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "runtime_tests",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
            {
                "name": "desktop_smoke",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
            {
                "name": "no_old_multimodal_runtime",
                "ok": True,
                "skipped": False,
                "exit_code": 1,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [
                "scripts/run_lite_iteration_checks.py",
                "package.json",
                "README.md",
            ],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert status["stabilization_item_count"] == 3
    assert status["verified_stabilization_item_count"] == 2
    assert status["next_stabilization_item"]["group"] == "docs"
    assert status["next_stabilization_item"]["paths"] == ["README.md"]


def test_iteration_status_verifies_docs_with_documentation_boundary_check(tmp_path: Path) -> None:
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "documentation_boundaries",
                "ok": True,
                "skipped": False,
                "exit_code": 1,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": ["README.md"],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)
    status_json, status_markdown = write_iteration_status_report(status, output_dir=tmp_path)
    written_status = json.loads(status_json.read_text(encoding="utf-8"))
    markdown = status_markdown.read_text(encoding="utf-8")

    assert status["stabilization_item_count"] == 1
    assert status["verified_stabilization_item_count"] == 1
    assert status["evaluated_stabilization_items"][0]["group"] == "docs"
    assert status["evaluated_stabilization_items"][0]["status"] == "verified"
    assert "documentation_boundaries passed" in status["evaluated_stabilization_items"][0]["evidence"]
    assert status["stabilization_complete"] is True
    assert status["status"] == "verified"
    assert status["can_start_next_scope"] is True
    assert status["next_scope_blockers"] == []
    assert status["recommended_next_step"]["kind"] == "start_next_scope"
    assert status["recommended_next_step"]["command"] == []
    assert status["next_scope_candidates"][0]["id"] == "agent_turn_execution"
    assert status["next_stabilization_item"] == {}
    assert "All stabilization items are verified" in status["next_action"]
    assert written_status["stabilization_complete"] is True
    assert written_status["evaluated_stabilization_items"][0]["status"] == "verified"
    assert written_status["can_start_next_scope"] is True
    assert "stabilization_complete: true" in markdown
    assert "can_start_next_scope: true" in markdown
    assert "## Evaluated Stabilization Items" in markdown
    assert "documentation_boundaries passed" in markdown


def test_iteration_status_verifies_packaging_with_package_build_check(tmp_path: Path) -> None:
    report = {
        "created_at": "2026-07-06T00:00:00+00:00",
        "goal": "Run checks",
        "ok": True,
        "checks": [
            {
                "name": "package_build",
                "ok": True,
                "skipped": False,
                "exit_code": 0,
            },
        ],
        "diagnosis": {
            "status": "ok",
            "failed_checks": [],
            "dirty_paths": [
                "lumina_lite/packaging/lumina_lite.spec",
                "lumina_lite/packaging/hooks/hook-webrtcvad.py",
            ],
            "next_actions": ["Stabilize the current worktree before starting a new implementation scope."],
        },
    }
    latest_path = tmp_path / "latest.json"
    latest_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    next_task_json, _ = write_next_task(report, output_dir=tmp_path, source_report=latest_path)
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    write_active_task_artifact(active_task, output_dir=tmp_path)
    write_stabilization_report(active_task, output_dir=tmp_path)
    chain = verify_iteration_artifact_chain(output_dir=tmp_path, base_dir=tmp_path)
    write_artifact_chain_report(chain, output_dir=tmp_path)

    status = build_iteration_status(output_dir=tmp_path, base_dir=tmp_path)

    assert status["worktree_groups"]["packaging"] == 2
    assert status["stabilization_item_count"] == 1
    assert status["verified_stabilization_item_count"] == 1
    assert status["evaluated_stabilization_items"][0]["group"] == "packaging"
    assert status["evaluated_stabilization_items"][0]["status"] == "verified"
    assert "package_build passed" in status["evaluated_stabilization_items"][0]["evidence"]
    assert status["stabilization_complete"] is True
    assert status["status"] == "verified"
    assert status["can_start_next_scope"] is True
    assert status["next_scope_blockers"] == []
    assert status["recommended_next_step"]["kind"] == "start_next_scope"
    assert len(status["next_scope_candidates"]) == 3
    assert status["next_stabilization_item"] == {}


def test_iteration_controller_detects_stale_next_task(tmp_path: Path) -> None:
    latest = tmp_path / "latest.json"
    next_task_path = tmp_path / "next_task.json"
    latest.write_text("{}", encoding="utf-8")
    next_task = {"source_report": str(latest), "source_report_digest": report_digest({})}
    next_task_path.write_text(json.dumps(next_task), encoding="utf-8")
    os.utime(latest, (1000, 1000))
    os.utime(next_task_path, (2000, 2000))

    fresh = inspect_next_task_freshness(next_task_path, next_task, base_dir=tmp_path)

    assert fresh["fresh"] is True
    assert fresh["issues"] == []

    os.utime(latest, (3000, 3000))
    stale = inspect_next_task_freshness(next_task_path, next_task, base_dir=tmp_path)

    assert stale["fresh"] is False
    assert "next_task_older_than_latest_report" in stale["issues"]
    assert "next_task_older_than_source_report" in stale["issues"]


def test_iteration_controller_detects_next_task_from_different_latest_report(tmp_path: Path) -> None:
    latest = tmp_path / "latest.json"
    old_report = tmp_path / "old_latest.json"
    next_task_path = tmp_path / "next_task.json"
    latest.write_text("{}", encoding="utf-8")
    old_report.write_text("{}", encoding="utf-8")
    next_task = {"source_report": str(old_report), "source_report_digest": report_digest({})}
    next_task_path.write_text(json.dumps(next_task), encoding="utf-8")
    os.utime(latest, (1000, 1000))
    os.utime(old_report, (1000, 1000))
    os.utime(next_task_path, (2000, 2000))

    freshness = inspect_next_task_freshness(next_task_path, next_task, latest_report=latest, base_dir=tmp_path)

    assert freshness["fresh"] is False
    assert "source_report_differs_from_latest" in freshness["issues"]


def test_iteration_controller_detects_source_report_digest_mismatch(tmp_path: Path) -> None:
    latest = tmp_path / "latest.json"
    next_task_path = tmp_path / "next_task.json"
    latest.write_text(json.dumps({"ok": True}), encoding="utf-8")
    next_task = {"source_report": str(latest), "source_report_digest": report_digest({"ok": False})}
    next_task_path.write_text(json.dumps(next_task), encoding="utf-8")
    os.utime(latest, (1000, 1000))
    os.utime(next_task_path, (2000, 2000))

    freshness = inspect_next_task_freshness(next_task_path, next_task, latest_report=latest, base_dir=tmp_path)

    assert freshness["fresh"] is False
    assert "source_report_digest_mismatch" in freshness["issues"]


def test_iteration_controller_groups_dirty_paths_and_writes_stabilization_report(tmp_path: Path) -> None:
    deleted_legacy_path = "lumina_lite/providers/" + "vis" + "ion/none.py"
    dirty_paths = [
        "README.md",
        "config/lumina-lite.example.toml",
        "lumina_lite/companion/action_executor.py",
        "lumina_lite/desktop/control_window.py",
        "lumina_lite/memory/memory_service.py",
        "lumina_lite/providers/types.py",
        deleted_legacy_path,
        "tests/test_lumina_lite_runtime.py",
        "scripts/run_lite_iteration_checks.py",
        "lumina_lite/packaging/lumina_lite.spec",
        "package.json",
        "notes/local.txt",
    ]

    groups = group_dirty_paths(dirty_paths)
    active_task = build_active_task(
        {
            "objective": "Continue",
            "failed_checks": [],
            "dirty_paths": dirty_paths,
            "evidence": ["compile: ok, exit=0"],
            "suggested_steps": [],
            "verification_commands": ["npm run iterate"],
        }
    )
    json_path, markdown_path = write_stabilization_report(active_task, output_dir=tmp_path)
    report = json.loads(json_path.read_text(encoding="utf-8"))
    markdown = markdown_path.read_text(encoding="utf-8")

    assert groups["docs"] == ["README.md"]
    assert groups["deleted_legacy"] == [deleted_legacy_path]
    assert groups["packaging"] == ["lumina_lite/packaging/lumina_lite.spec"]
    assert groups["other"] == ["notes/local.txt"]
    assert report["dirty_path_count"] == len(dirty_paths)
    assert report["active_task_digest"] == artifact_digest(active_task)
    assert report["source_task_digest"] == active_task["source_task_digest"]
    assert report["worktree_groups"]["companion_agent"] == ["lumina_lite/companion/action_executor.py"]
    item_groups = [item["group"] for item in report["stabilization_items"]]
    assert item_groups[:3] == ["deleted_legacy", "companion_agent", "config"]
    assert "packaging" in item_groups
    assert item_groups[-2:] == ["docs", "other"]
    companion_item = next(
        item for item in report["stabilization_items"] if item["group"] == "companion_agent"
    )
    assert companion_item["status"] == "needs_review"
    assert companion_item["path_count"] == 1
    assert "iteration automation" in companion_item["focus"]
    packaging_item = next(item for item in report["stabilization_items"] if item["group"] == "packaging")
    assert packaging_item["paths"] == ["lumina_lite/packaging/lumina_lite.spec"]
    assert "PyInstaller" in packaging_item["focus"]
    assert any("deleted legacy provider files" in item for item in report["stabilization_plan"])
    assert any("package build succeeds" in item for item in report["stabilization_plan"])
    assert "## Stabilization Plan" in markdown
    assert "## Stabilization Items" in markdown
    assert "source_task_digest" in markdown
    assert "### companion_agent" in markdown


def test_runtime_disables_shell_agent_tool_when_configured(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path / "data"),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, allow_shell=False),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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


def test_runtime_reports_llm_error_without_raising(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    errors: list[str] = []
    events.subscribe(
        lambda event: errors.append(event.payload["message"])
        if event.type == "runtime_error"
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
        config=config,
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("hello")

    assert errors
    assert "broken llm" in errors[0]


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
    assert count >= 4
    assert index_path.exists()
    assert "preferences.md" in index_path.read_text(encoding="utf-8")
    assert "用户希望默认使用中文。" in (tmp_path / "memory" / "preferences.md").read_text(
        encoding="utf-8"
    )


def test_memory_archive_removes_stable_item_from_context_without_deleting_source(tmp_path: Path) -> None:
    events = EventBus()
    archived_events: list[dict[str, object]] = []
    events.subscribe(
        lambda event: archived_events.append(event.payload)
        if event.type == "memory_item_archived"
        else None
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
    source_text = (tmp_path / "memory" / "relationship.md").read_text(encoding="utf-8")

    assert pack.relationship == ""
    assert "长期伙伴" not in pack.full_text()
    assert f"- id: {memory_id}" in source_text
    assert "- status: archived" in source_text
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
        lambda event: updated_events.append(event.payload)
        if event.type == "memory_item_updated"
        else None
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
    source_text = (tmp_path / "memory" / "relationship.md").read_text(encoding="utf-8")
    items = memory.list_memory_items()

    assert "新方向" in pack.relationship
    assert "旧方向" not in pack.relationship
    assert f"- id: {memory_id}" in source_text
    assert "- source: test_source" in source_text
    assert "- status: active" in source_text
    assert items[0]["content"] == "关系定位：新方向是有记忆、有温度的虚拟伴侣。"
    assert updated_events[-1]["memory_id"] == memory_id


def test_markdown_memory_store_updates_exact_memory_id_only(tmp_path: Path) -> None:
    store = MarkdownMemoryStore(tmp_path / "memory")
    store.ensure_initialized()
    profile_path = tmp_path / "memory" / "profile.md"
    profile_path.write_text(
        """
# Profile

## 2026-07-09 10:00 | profile | confidence: 1.00

- id: mem_1
- source: test
- status: active

第一条记忆。

## 2026-07-09 10:01 | profile | confidence: 1.00

- id: mem_10
- source: test
- status: active

第十条记忆。
""".lstrip(),
        encoding="utf-8",
    )

    assert store.archive_memory_item("mem_1") is True
    assert store.update_memory_item_content("mem_1", "第一条记忆已修正。") is True

    items = {item["id"]: item for item in store.list_memory_items(include_archived=True)}

    assert items["mem_1"]["status"] == "archived"
    assert items["mem_1"]["content"] == "第一条记忆已修正。"
    assert items["mem_10"]["status"] == "active"
    assert items["mem_10"]["content"] == "第十条记忆。"


def test_companion_memory_correction_archives_old_item_and_records_replacement(tmp_path: Path) -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    events = EventBus()
    archived_events: list[dict[str, object]] = []
    captured_events: list[dict[str, object]] = []
    events.subscribe(
        lambda event: archived_events.append(event.payload)
        if event.type == "memory_item_archived"
        else None
    )
    events.subscribe(
        lambda event: captured_events.append(event.payload)
        if event.type == "companion_memory_captured"
        else None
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
    relationship_source = (tmp_path / "memory" / "relationship.md").read_text(encoding="utf-8")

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
    assert f"- id: {old_id}" in relationship_source
    assert "- status: archived" in relationship_source
    assert captured_events[-1]["memory_ids"] == [captures[0].memory_id]


def test_relationship_change_memory_is_pending_until_confirmed(tmp_path: Path) -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    events = EventBus()
    pending_events: list[dict[str, object]] = []
    confirmed_events: list[dict[str, object]] = []
    events.subscribe(
        lambda event: pending_events.append(event.payload)
        if event.type == "memory_item_pending"
        else None
    )
    events.subscribe(
        lambda event: confirmed_events.append(event.payload)
        if event.type == "memory_item_confirmed"
        else None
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
        item
        for item in memory.list_memory_items(include_pending=True)
        if item["id"] == captures[0].memory_id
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
    assert [
        item["status"]
        for item in memory.list_memory_items()
        if item["id"] == captures[0].memory_id
    ] == ["active"]


def test_memory_service_confirms_latest_pending_memory(tmp_path: Path) -> None:
    events = EventBus()
    confirmed_events: list[dict[str, object]] = []
    events.subscribe(
        lambda event: confirmed_events.append(event.payload)
        if event.type == "memory_item_confirmed"
        else None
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
        lambda event: archived_events.append(event.payload)
        if event.type == "memory_item_archived"
        else None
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    replies: list[str] = []
    finished_payloads: list[dict[str, object]] = []
    captured_memory: list[dict[str, object]] = []
    confirmed_events: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type == "assistant_message_finished":
            finished_payloads.append(event.payload)
            replies.append(str(event.payload.get("content") or ""))
        if event.type == "companion_memory_captured":
            captured_memory.append(event.payload)
        if event.type == "memory_item_confirmed":
            confirmed_events.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    replies: list[str] = []
    finished_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type == "assistant_message_finished":
            finished_payloads.append(event.payload)
            replies.append(str(event.payload.get("content") or ""))

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    replies: list[str] = []
    finished_payloads: list[dict[str, object]] = []
    captured_memory: list[dict[str, object]] = []
    archived_events: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type == "assistant_message_finished":
            finished_payloads.append(event.payload)
            replies.append(str(event.payload.get("content") or ""))
        if event.type == "companion_memory_captured":
            captured_memory.append(event.payload)
        if event.type == "memory_item_archived":
            archived_events.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    replies: list[str] = []
    finished_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type == "assistant_message_finished":
            finished_payloads.append(event.payload)
            replies.append(str(event.payload.get("content") or ""))

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    archived_events: list[dict[str, object]] = []
    finished_payloads: list[dict[str, object]] = []
    events.subscribe(
        lambda event: archived_events.append(event.payload)
        if event.type == "memory_item_archived"
        else None
    )
    events.subscribe(
        lambda event: finished_payloads.append(event.payload)
        if event.type == "assistant_message_finished"
        else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config=config,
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
    assert [item["content"] for item in active_items] == [
        "关系定位：Lumina Lite 的方向是有记忆、有温度的虚拟伴侣。"
    ]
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


def test_memory_records_agent_task_results_as_markdown_episodes(tmp_path: Path) -> None:
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=20,
    )

    memory_id = memory.record_task_result(goal="检查项目", result="Status: ok\n1. compile: ok")
    episode_files = list((tmp_path / "memory" / "episodes").glob("*.md"))

    assert memory_id.startswith("mem_")
    assert episode_files
    content = "\n".join(path.read_text(encoding="utf-8") for path in episode_files)
    assert "| task |" in content
    assert "- source: agent_task" in content
    assert "- episode_type: task_result" in content
    assert memory.list_memory_items()[0]["episode_type"] == "task_result"
    assert "检查项目" in content
    assert "Status: ok" in memory.build_context("检查项目")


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
    content = "\n".join(path.read_text(encoding="utf-8") for path in (tmp_path / "memory" / "episodes").glob("*.md"))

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
    assert content.count("- status: archived") == 3
    assert "- source: task_phase_summary" in content
    assert "- episode_type: phase_milestone" in content


def test_recent_episodes_feed_later_context_without_query_match(tmp_path: Path) -> None:
    from lumina_lite.companion.turn_service import TurnService

    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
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
    assert "- id: mem_" in memory_pack.recent_episodes
    assert "- source: agent_task" in memory_pack.recent_episodes
    assert "- status: active" in memory_pack.recent_episodes
    assert "- episode_type: task_result" in memory_pack.recent_episodes
    assert "confidence:" in memory_pack.recent_episodes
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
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
        config=config,
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )
    context_pack = TurnService(memory, ProviderRegistry(config)).build_context_pack("我们现在做什么？")
    snapshot = runtime.memory_snapshot()

    assert "第 0 条相处约定" in snapshot["relationship"]
    assert "- id: mem_" in snapshot["relationship"]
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
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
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
    message = (
        "我们这个项目追求有记忆、有温度的 AI 虚拟伴侣，"
        "我希望你以后像长期伙伴，默认用中文直接说重点。"
    )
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


def test_memory_captures_project_companion_goal_as_relationship(tmp_path: Path) -> None:
    from lumina_lite.companion.assessment import assess_companion_turn

    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=EventBus(),
        recent_turn_limit=20,
    )
    message = (
        "我是独立开发者。我们这个项目追求的方向不只是强大的功能，"
        "最终目标应该是构建一个有记忆、有温度的 AI 虚拟伴侣。"
    )

    captures = memory.capture_companion_turn_memory(
        user_message=message,
        assistant_message="我会把这个产品方向放在前面。",
        assessment=assess_companion_turn(message, agent_enabled=False),
    )
    pack = memory.build_memory_context_pack("虚拟伴侣")

    assert [item.category for item in captures] == ["profile", "relationship"]
    assert "独立开发者" in captures[0].content
    assert "有记忆、有温度" in captures[1].content
    assert "独立开发者" in pack.profile
    assert "有记忆、有温度" in pack.relationship
    assert "虚拟伴侣" in pack.relationship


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
    seen: list[str] = []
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
    assert "memory_context_reset" in seen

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


def test_pollinations_provider_builds_openai_compatible_payload(monkeypatch) -> None:
    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return b'{"choices":[{"message":{"content":"hello from model"}}]}'

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        captured["body"] = request.data.decode("utf-8")
        captured["headers"] = dict(request.header_items())
        return FakeResponse()

    monkeypatch.setattr("lumina_lite.providers.llm.pollinations.urlopen", fake_urlopen)
    provider = PollinationsLLMProvider(
        model="openai",
        base_url="https://gen.pollinations.ai/v1",
        api_key="sk_test",
    )

    reply = provider.generate_reply(
        CompanionContext(
            user_id="tester",
            user_name="Tester",
            character_id="default",
            session_id="test",
        ),
        _pack("记住我喜欢中文"),
    )

    payload = captured["body"]
    assert reply == "hello from model"
    assert captured["url"] == "https://gen.pollinations.ai/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer sk_test"
    assert "openai" in payload
    assert "记住我喜欢中文" in payload


def test_pollinations_provider_without_key_uses_anonymous_endpoint(monkeypatch) -> None:
    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return b'{"choices":[{"message":{"content":"anonymous reply"}}]}'

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["body"] = request.data.decode("utf-8")
        captured["headers"] = dict(request.header_items())
        return FakeResponse()

    monkeypatch.setattr("lumina_lite.providers.llm.pollinations.urlopen", fake_urlopen)
    provider = PollinationsLLMProvider(
        model="openai-fast",
        base_url="https://gen.pollinations.ai/v1",
    )

    reply = provider.generate_reply(
        CompanionContext(
            user_id="tester",
            user_name="Tester",
            character_id="default",
            session_id="test",
        ),
        _pack("hello"),
    )

    headers = {key.lower(): value for key, value in captured["headers"].items()}
    assert reply == "anonymous reply"
    assert captured["url"] == "https://text.pollinations.ai/openai"
    assert "authorization" not in headers
    assert "user-agent" in headers
    assert "openai-fast" in captured["body"]


def test_pollinations_provider_injects_structured_companion_memory(monkeypatch) -> None:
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

    monkeypatch.setattr("lumina_lite.providers.llm.pollinations.urlopen", fake_urlopen)
    provider = PollinationsLLMProvider(model="openai", api_key="sk_test")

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


def test_pollinations_provider_default_prompt_is_yexi_companion(monkeypatch) -> None:
    from lumina_lite.companion.context_pack import ContextPack

    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return b'{"choices":[{"message":{"content":"ok"}}]}'

    def fake_urlopen(request, timeout):
        captured["body"] = request.data.decode("utf-8")
        return FakeResponse()

    monkeypatch.setattr("lumina_lite.providers.llm.pollinations.urlopen", fake_urlopen)
    provider = PollinationsLLMProvider(model="openai", api_key="sk_test")

    provider.generate_reply(
        CompanionContext(
            user_id="tester",
            user_name="Tester",
            character_id="yexi",
            session_id="test",
        ),
        ContextPack(memory_context="", recent_turns="", user_message="你好"),
    )

    payload = json.loads(captured["body"])
    system_message = payload["messages"][0]["content"]

    assert "你是夜希" in system_message
    assert "长期陪伴用户的 AI 虚拟伴侣" in system_message
    assert "不要声称已经执行本地操作" in system_message


def test_lite_config_writer_round_trips(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Old"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
        agent=AgentSection(workspace_root=tmp_path, command_timeout_seconds=45),
    )

    config_path = save_config(
        config,
        path=tmp_path / "lumina-lite.toml",
        language="en-US",
        character_id="yexi",
        user_name="New User",
        system_prompt="你是夜希。",
        background_image="D:/wallpaper.png",
        memory_path=str(tmp_path / "memory2"),
        llm="pollinations",
        llm_model="openai",
        llm_base_url="https://gen.pollinations.ai/v1",
        llm_api_key="sk_test",
        tts="edge",
        tts_voice="zh-CN-XiaoxiaoNeural",
        agent_mode="agent",
        agent_engine="claude_code",
        agent_workspace_root=str(tmp_path / "agent-workspace"),
        agent_allow_shell=False,
        agent_cli_command="claude --output-format stream-json --input-format stream-json --print",
        agent_cli_base_url="https://agent.example/anthropic",
        agent_cli_api_key="agent-key",
        agent_cli_model="agent-main",
        agent_cli_heavy_model="agent-heavy",
        agent_cli_balanced_model="agent-balanced",
        agent_cli_light_model="agent-light",
        agent_cli_subagent_model="agent-sub",
        agent_cli_effort_level="high",
    )
    loaded = load_config(config_path)

    assert loaded.app.language == "en-US"
    assert loaded.companion.user_name == "New User"
    assert loaded.companion.character_id == "yexi"
    assert loaded.companion.system_prompt == "你是夜希。"
    assert loaded.desktop.background_image == "D:/wallpaper.png"
    assert loaded.memory.path == tmp_path / "memory2"
    assert loaded.providers.llm == "pollinations"
    assert loaded.providers.llm_api_key == "sk_test"
    assert loaded.providers.tts == "edge"
    assert loaded.providers.tts_voice == "zh-CN-XiaoxiaoNeural"
    assert loaded.agent.mode == "agent"
    assert loaded.agent.engine == "claude_code"
    assert loaded.agent.workspace_root == tmp_path / "agent-workspace"
    assert loaded.agent.allow_shell is False
    assert loaded.agent.command_timeout_seconds == 45
    assert loaded.agent.cli_command == "claude --output-format stream-json --input-format stream-json --print"
    assert loaded.agent.cli_base_url == "https://agent.example/anthropic"
    assert loaded.agent.cli_api_key == "agent-key"
    assert loaded.agent.cli_model == "agent-main"
    assert loaded.agent.cli_heavy_model == "agent-heavy"
    assert loaded.agent.cli_balanced_model == "agent-balanced"
    assert loaded.agent.cli_light_model == "agent-light"
    assert loaded.agent.cli_subagent_model == "agent-sub"
    assert loaded.agent.cli_effort_level == "high"


def test_lite_example_config_matches_default_runtime_schema(monkeypatch) -> None:
    monkeypatch.delenv("LUMINA_LITE_LLM_API_KEY", raising=False)

    loaded = load_config("config/lumina-lite.example.toml")

    assert loaded.app.name == DEFAULT_CONFIG["app"]["name"]
    assert loaded.desktop.start_control_window == DEFAULT_CONFIG["desktop"]["start_control_window"]
    assert loaded.companion.character_id == DEFAULT_CONFIG["companion"]["character_id"]
    assert loaded.companion.system_prompt == DEFAULT_CONFIG["companion"]["system_prompt"]
    assert "夜希" in loaded.companion.system_prompt
    assert "AI 虚拟伴侣" in loaded.companion.system_prompt
    assert "不要声称已经执行本地操作" in loaded.companion.system_prompt
    assert loaded.agent.mode == DEFAULT_CONFIG["agent"]["mode"]
    assert loaded.agent.engine == DEFAULT_CONFIG["agent"]["engine"]
    assert loaded.agent.workspace_root == Path(DEFAULT_CONFIG["agent"]["workspace_root"])
    assert loaded.agent.allow_shell == DEFAULT_CONFIG["agent"]["allow_shell"]
    assert loaded.agent.command_timeout_seconds == DEFAULT_CONFIG["agent"]["command_timeout_seconds"]
    assert loaded.agent.cli_command == DEFAULT_CONFIG["agent"]["cli_command"]
    assert loaded.memory.path == Path(DEFAULT_CONFIG["memory"]["path"])
    assert loaded.memory.recent_turn_limit == DEFAULT_CONFIG["memory"]["recent_turn_limit"]
    assert loaded.audio.vad_aggressiveness == DEFAULT_CONFIG["audio"]["vad_aggressiveness"]
    assert loaded.providers.llm == DEFAULT_CONFIG["providers"]["llm"]
    assert loaded.providers.tts == DEFAULT_CONFIG["providers"]["tts"]
    assert loaded.providers.stt == DEFAULT_CONFIG["providers"]["stt"]
    assert not hasattr(loaded.memory, "enable_" + "embed" + "ding_index")
    assert not hasattr(loaded.providers, "vis" + "ion")


def test_legacy_default_companion_prompt_migrates_to_yexi(tmp_path: Path) -> None:
    config_path = tmp_path / "legacy-prompt.toml"
    config_path.write_text(
        """
[companion]
system_prompt = "你是 Lumina Lite，一个本地优先的 AI 伴侣。用自然、简洁的中文回复。"
""".strip(),
        encoding="utf-8",
    )

    loaded = load_config(config_path)

    assert loaded.companion.system_prompt == DEFAULT_CONFIG["companion"]["system_prompt"]
    assert "夜希" in loaded.companion.system_prompt
    assert "AI 虚拟伴侣" in loaded.companion.system_prompt


def test_missing_config_uses_yexi_companion_defaults(tmp_path: Path) -> None:
    loaded = load_config(tmp_path / "missing.toml")

    assert loaded.config_recovery.recovered is False
    assert loaded.companion.character_id == "yexi"
    assert loaded.companion.system_prompt == DEFAULT_CONFIG["companion"]["system_prompt"]
    assert "夜希" in loaded.companion.system_prompt
    assert "AI 虚拟伴侣" in loaded.companion.system_prompt
    assert "不要声称已经执行本地操作" in loaded.companion.system_prompt


def test_damaged_toml_config_falls_back_to_yexi_companion_defaults(tmp_path: Path) -> None:
    config_path = tmp_path / "damaged.toml"
    config_path.write_text(
        """
[companion
system_prompt = "你是旧助手"
""".strip(),
        encoding="utf-8",
    )

    loaded = load_config(config_path)

    assert loaded.config_recovery.recovered is True
    assert loaded.config_recovery.reason == "damaged_toml"
    assert loaded.config_recovery.source_path.endswith("damaged.toml")
    assert loaded.companion.character_id == "yexi"
    assert loaded.companion.system_prompt == DEFAULT_CONFIG["companion"]["system_prompt"]
    assert "夜希" in loaded.companion.system_prompt
    assert "AI 虚拟伴侣" in loaded.companion.system_prompt


def test_malformed_companion_section_cannot_replace_yexi_defaults(tmp_path: Path) -> None:
    config_path = tmp_path / "malformed-companion.toml"
    config_path.write_text(
        """
companion = "broken"

[providers]
llm = "echo"
""".strip(),
        encoding="utf-8",
    )

    loaded = load_config(config_path)

    assert loaded.config_recovery.recovered is True
    assert loaded.config_recovery.reason == "invalid_section"
    assert loaded.config_recovery.invalid_sections == ("companion",)
    assert loaded.companion.character_id == "yexi"
    assert loaded.companion.system_prompt == DEFAULT_CONFIG["companion"]["system_prompt"]
    assert loaded.providers.llm == "echo"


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


def test_package_scripts_route_to_lite_iteration_commands() -> None:
    package = json.loads(Path("package.json").read_text(encoding="utf-8"))
    scripts = package["scripts"]

    assert scripts["iterate"] == "powershell -ExecutionPolicy Bypass -File scripts/run_lite_iteration_checks.ps1"
    assert scripts["continue"] == "powershell -ExecutionPolicy Bypass -File scripts/continue_lite_iteration.ps1"
    assert scripts["status"] == "powershell -ExecutionPolicy Bypass -File scripts/iteration_status.ps1"
    assert scripts["test"] == "python -m pytest tests/test_lumina_lite_runtime.py -q"
    assert scripts["lint"] == "python -m compileall -q lumina_lite"


def test_packaging_uses_local_webrtcvad_wheels_hook() -> None:
    spec_text = Path("lumina_lite/packaging/lumina_lite.spec").read_text(encoding="utf-8")
    hook_text = Path("lumina_lite/packaging/hooks/hook-webrtcvad.py").read_text(encoding="utf-8")

    assert "packaging\" / \"hooks" in spec_text
    assert "webrtcvad-wheels" in hook_text
    assert "hiddenimports = [\"_webrtcvad\"]" in hook_text


def test_lite_config_writer_preserves_llm_on_settings_partial_save(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Old"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(
            llm="pollinations",
            llm_model="openai-fast",
            llm_base_url="https://gen.pollinations.ai/v1",
            llm_api_key="keep",
            stt="sensevoice",
            tts="edge",
        ),
        packaging=PackagingSection(),
    )

    config_path = save_config(
        config,
        path=tmp_path / "partial-settings.toml",
        user_name="New User",
        memory_path=str(tmp_path / "memory2"),
        tts="sapi",
        vad_aggressiveness=2,
    )
    loaded = load_config(config_path)

    assert loaded.companion.user_name == "New User"
    assert loaded.memory.path == tmp_path / "memory2"
    assert loaded.providers.tts == "sapi"
    assert loaded.audio.vad_aggressiveness == 2
    assert loaded.providers.llm == "pollinations"
    assert loaded.providers.llm_api_key == "keep"


def test_lite_config_writer_preserves_profile_on_llm_partial_save(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(background_image="D:/wall.png"),
        companion=CompanionSection(character_id="yexi", user_name="Keep Me"),
        memory=MemorySection(path=tmp_path / "memory", recent_turn_limit=20),
        audio=AudioSection(vad_aggressiveness=3),
        providers=ProvidersSection(llm="echo", stt="none", tts="edge"),
        packaging=PackagingSection(),
    )

    config_path = save_config(
        config,
        path=tmp_path / "partial-llm.toml",
        llm="pollinations",
        llm_model="openai-fast",
        llm_base_url="https://gen.pollinations.ai/v1",
        llm_api_key="new-key",
        recent_turn_limit=12,
    )
    loaded = load_config(config_path)

    assert loaded.companion.user_name == "Keep Me"
    assert loaded.companion.character_id == "yexi"
    assert loaded.desktop.background_image == "D:/wall.png"
    assert loaded.audio.vad_aggressiveness == 3
    assert loaded.providers.llm == "pollinations"
    assert loaded.providers.llm_api_key == "new-key"
    assert loaded.memory.recent_turn_limit == 12


def test_avatar_director_uses_default_manifest() -> None:
    events = EventBus()
    seen = []
    events.subscribe(lambda event: seen.append(event))
    manifest = load_avatar_manifest(package_asset_path("characters", "default", "avatar.json"))
    director = AvatarDirector(events, sprite_player=SpritePlayer(manifest))

    director.set_state("speaking")

    event = seen[-1]
    assert event.type == "avatar_motion_requested"
    assert event.payload["motion"] == "speaking"
    assert event.payload["requested_motion"] == "speaking"
    assert event.payload["avatar_cue"] == ""
    assert event.payload["motion_candidates"] == ["speaking"]
    assert event.payload["resolved_from_fallback"] is False
    assert event.payload["display_name"] == "Lumina"
    assert "frame_path" in event.payload
    assert "frame_paths" in event.payload
    assert event.payload["fps"] == 12
    assert event.payload["duration_ms"] == 0
    assert event.payload["frame_duration_ms"] == 0
    assert event.payload["anchor"] == {"x": 0.5, "y": 1.0, "space": "frame"}


def test_avatar_director_maps_companion_cues_to_available_manifest_motions() -> None:
    events = EventBus()
    seen = []
    events.subscribe(lambda event: seen.append(event))
    yexi = load_avatar_manifest(package_asset_path("characters", "yexi", "avatar.json"))
    default = load_avatar_manifest(package_asset_path("characters", "default", "avatar.json"))
    yexi_director = AvatarDirector(events, sprite_player=SpritePlayer(yexi))
    default_director = AvatarDirector(events, sprite_player=SpritePlayer(default))

    yexi_director.set_companion_cue("concerned")
    concerned_event = seen[-1]
    yexi_director.set_companion_cue("smile")
    smile_event = seen[-1]
    default_director.set_companion_cue("concerned")
    fallback_event = seen[-1]

    assert concerned_event.payload["avatar_cue"] == "concerned"
    assert concerned_event.payload["motion_candidates"] == ["sad", "sleepy", "thinking", "idle"]
    assert concerned_event.payload["resolved_from_fallback"] is False
    assert concerned_event.payload["requested_motion"] == "sad"
    assert concerned_event.payload["motion"] == "sad"
    assert smile_event.payload["avatar_cue"] == "smile"
    assert smile_event.payload["motion"] == "happy"
    assert fallback_event.payload["avatar_cue"] == "concerned"
    assert fallback_event.payload["motion_candidates"] == ["sad", "sleepy", "thinking", "idle"]
    assert fallback_event.payload["resolved_from_fallback"] is False
    assert fallback_event.payload["requested_motion"] == "thinking"
    assert fallback_event.payload["motion"] == "thinking"


def test_avatar_director_has_low_stimulation_cue_fallbacks() -> None:
    events = EventBus()
    seen = []
    events.subscribe(lambda event: seen.append(event))
    yexi = load_avatar_manifest(package_asset_path("characters", "yexi", "avatar.json"))
    default = load_avatar_manifest(package_asset_path("characters", "default", "avatar.json"))
    yexi_director = AvatarDirector(events, sprite_player=SpritePlayer(yexi))
    default_director = AvatarDirector(events, sprite_player=SpritePlayer(default))

    yexi_director.set_companion_cue("quiet")
    quiet_event = seen[-1]
    default_director.set_companion_cue("needs_space")
    needs_space_event = seen[-1]

    assert quiet_event.payload["avatar_cue"] == "quiet"
    assert quiet_event.payload["motion_candidates"] == ["sleepy", "idle", "thinking"]
    assert quiet_event.payload["requested_motion"] == "sleepy"
    assert quiet_event.payload["motion"] == "sleepy"
    assert needs_space_event.payload["avatar_cue"] == "needs_space"
    assert needs_space_event.payload["motion_candidates"] == ["idle", "sleepy", "thinking"]
    assert needs_space_event.payload["requested_motion"] == "idle"
    assert needs_space_event.payload["motion"] == "idle"


def test_runtime_uses_manifest_motion_for_assessment_avatar_cue(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    events = EventBus()
    finished_payloads: list[dict[str, object]] = []
    avatar_events: list[dict[str, object]] = []
    events.subscribe(
        lambda event: finished_payloads.append(event.payload)
        if event.type == "assistant_message_finished"
        else None
    )
    events.subscribe(
        lambda event: avatar_events.append(event.payload)
        if event.type == "avatar_motion_requested"
        else None
    )
    yexi = load_avatar_manifest(package_asset_path("characters", "yexi", "avatar.json"))
    runtime = CompanionRuntime(
        config=config,
        event_bus=events,
        memory=MemoryService(
            store=MarkdownMemoryStore(config.memory.path),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events, sprite_player=SpritePlayer(yexi)),
    )

    runtime.submit_user_text("我今天有点难受。")

    assert finished_payloads[-1]["avatar_motion"] == "sad"
    assert any(
        event.get("avatar_cue") == "concerned" and event.get("motion") == "sad"
        for event in avatar_events
    )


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


def test_avatar_registry_lists_and_resolves_character_manifests(tmp_path: Path) -> None:
    for character_id, display_name in (("default", "Default"), ("yexi", "夜希")):
        character_dir = tmp_path / character_id
        character_dir.mkdir()
        (character_dir / "avatar.json").write_text(
            f"""{{
  "character_id": "{character_id}",
  "display_name": "{display_name}",
  "default_motion": "idle",
  "motions": {{}}
}}""",
            encoding="utf-8",
        )

    options = list_avatar_characters(tmp_path)

    assert [option.character_id for option in options] == ["yexi", "default"]
    assert resolve_avatar_manifest_path("missing", tmp_path) == tmp_path / "yexi" / "avatar.json"


def test_provider_registry_exposes_none_capabilities(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )
    registry = ProviderRegistry(config)

    status = registry.capability_status()

    assert status["llm"]["provider"] == "echo"
    assert status["llm"]["available"] is True
    assert status["stt"]["provider"] == "none"
    assert status["stt"]["available"] is False
    assert status["tts"]["provider"] == "none"
    assert status["tts"]["available"] is False

def test_provider_registry_exposes_sapi_tts(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="sapi"),
        packaging=PackagingSection(),
    )
    registry = ProviderRegistry(config)

    status = registry.capability_status()

    assert status["tts"]["provider"] == "sapi"
    assert isinstance(status["tts"]["available"], bool)


def test_sapi_tts_voice_rate_maps_companion_styles() -> None:
    assert _sapi_rate_for_style("soft") == -2
    assert _sapi_rate_for_style("bright") == 2
    assert _sapi_rate_for_style("quiet") == -4
    assert _sapi_rate_for_style("clear") == 0
    assert _sapi_rate_for_style("natural") == 0


def test_provider_registry_exposes_edge_tts(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="edge"),
        packaging=PackagingSection(),
    )
    registry = ProviderRegistry(config)

    status = registry.capability_status()

    assert status["tts"]["provider"] == "edge"
    assert isinstance(status["tts"]["available"], bool)


def test_provider_registry_falls_back_when_configured_provider_is_unknown(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="missing_llm", stt="missing_stt", tts="missing_tts"),
        packaging=PackagingSection(),
    )
    registry = ProviderRegistry(config)

    status = registry.capability_status()

    assert status["llm"]["provider"] == "echo"
    assert status["llm"]["configured_provider"] == "missing_llm"
    assert status["llm"]["available"] is False
    assert "Unsupported LLM provider" in str(status["llm"]["reason"])
    assert status["stt"]["provider"] == "none"
    assert status["stt"]["configured_provider"] == "missing_stt"
    assert status["stt"]["available"] is False
    assert "Unsupported STT provider" in str(status["stt"]["reason"])
    assert status["tts"]["provider"] == "none"
    assert status["tts"]["configured_provider"] == "missing_tts"
    assert status["tts"]["available"] is False
    assert "Unsupported TTS provider" in str(status["tts"]["reason"])


def test_edge_tts_voice_tuning_maps_companion_styles() -> None:
    assert _voice_tuning_for_style("soft") == ("-8%", "-10Hz")
    assert _voice_tuning_for_style("bright") == ("+8%", "+20Hz")
    assert _voice_tuning_for_style("quiet") == ("-14%", "-20Hz")
    assert _voice_tuning_for_style("clear") == ("+0%", "+0Hz")
    assert _voice_tuning_for_style("natural", default_rate="+3%", default_pitch="-2Hz") == (
        "+3%",
        "-2Hz",
    )


def _pack(user_message: str):
    from lumina_lite.companion.context_pack import ContextPack

    return ContextPack(
        memory_context="# Preferences\n\n用户喜欢中文。",
        recent_turns="",
        user_message=user_message,
    )


class FakeTTSProvider:
    provider_id = "fake"
    available = True

    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.styles: list[str] = []

    def speak(self, text: str, *, style: str = "natural") -> None:
        self.spoken.append(text)
        self.styles.append(style)


class FakeSTTProvider:
    provider_id = "fake_stt"
    available = True

    def __init__(self, text: str) -> None:
        self.text = text

    def transcribe(self, audio_path: str) -> str:
        return self.text

    def transcribe_audio(self, audio_data) -> str:
        return self.text


class BlockingTTSProvider:
    provider_id = "blocking"
    available = True

    def __init__(self) -> None:
        self.started = threading.Event()
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._active = False
        self.stop_count = 0

    def speak(self, text: str, *, style: str = "natural") -> None:
        with self._lock:
            self._active = True
            self._stop_event.clear()
        self.started.set()
        self._stop_event.wait(2)
        with self._lock:
            self._active = False

    def stop(self) -> None:
        with self._lock:
            self.stop_count += 1
            active = self._active
        if active:
            self._stop_event.set()


class BrokenLLMProvider:
    provider_id = "broken"

    def generate_reply(self, context, pack) -> str:
        raise RuntimeError("broken llm")


class CompanionStateCaptureLLMProvider:
    provider_id = "companion_state_capture"

    def __init__(self) -> None:
        self.last_companion_state: str | None = None
        self.last_relationship_context: str | None = None
        self.last_capability_boundary: str | None = None

    def generate_reply(self, context, pack) -> str:
        self.last_companion_state = pack.companion_state
        self.last_relationship_context = pack.relationship_context
        self.last_capability_boundary = pack.capability_boundary
        return "我在。"

    def stream_reply(self, context, pack):
        self.last_companion_state = pack.companion_state
        self.last_relationship_context = pack.relationship_context
        self.last_capability_boundary = pack.capability_boundary
        yield "我在。"


class AgentPlannerLLMProvider:
    provider_id = "agent_planner"

    def __init__(self, planner_reply: str) -> None:
        self.planner_reply = planner_reply
        self.planner_prompt_seen = False
        self.last_relationship_context = ""
        self.last_companion_state = ""
        self.last_capability_boundary = ""

    def generate_reply(self, context, pack) -> str:
        self.planner_prompt_seen = "Agent 模式路由器" in pack.system_prompt
        self.last_relationship_context = pack.relationship_context
        self.last_companion_state = pack.companion_state
        self.last_capability_boundary = pack.capability_boundary
        return self.planner_reply

    def stream_reply(self, context, pack):
        self.planner_prompt_seen = "Agent 模式路由器" in pack.system_prompt
        self.last_relationship_context = pack.relationship_context
        self.last_companion_state = pack.companion_state
        self.last_capability_boundary = pack.capability_boundary
        yield "normal chat should not run"


class SlowStreamingLLMProvider:
    provider_id = "slow"

    def generate_reply(self, context, pack) -> str:
        return "first second third"

    def stream_reply(self, context, pack):
        for chunk in ("first ", "second ", "third"):
            time.sleep(0.025)
            yield chunk


class EmotionLLMProvider:
    provider_id = "emotion"

    def generate_reply(self, context, pack) -> str:
        return "[happy]你好。"

    def stream_reply(self, context, pack):
        yield "[happy]"
        yield "你好。"


class ProtocolMarkupLLMProvider:
    provider_id = "protocol_markup"

    def generate_reply(self, context, pack) -> str:
        return "<|HAPPY|>[love]我在这里。"

    def stream_reply(self, context, pack):
        yield "<|HAPPY|>"
        yield "[love]"
        yield "我在这里。"


class MultiSentenceLLMProvider:
    provider_id = "multi_sentence"

    def generate_reply(self, context, pack) -> str:
        return "你好呀！有什么可以帮你的吗？"

    def stream_reply(self, context, pack):
        yield "你好呀！"
        yield "有什么可以帮你的吗？"


class PunctuatedLLMProvider:
    provider_id = "punctuated"

    def generate_reply(self, context, pack) -> str:
        return "你好，我在，稍等&马上来。"

    def stream_reply(self, context, pack):
        yield "你好，"
        yield "我在，"
        yield "稍等&"
        yield "马上来。"


class LongReplyLLMProvider:
    provider_id = "long_reply"
    REPLY = (
        "第一段先接住你的状态，不急着把所有事情都塞给你。"
        "第二句会把最重要的方向说清楚，让你知道现在不用同时处理十件事。"
        "第三句只给一个很小的下一步，保证你能马上开始。"
        "第四句会停一下，让语音有呼吸感。"
        "\n\n"
        "另一个段落会单独读出来，这样语音不会像一整块日志压过来。"
    )

    def generate_reply(self, context, pack) -> str:
        return self.REPLY

    def stream_reply(self, context, pack):
        yield self.REPLY


class ShortSentenceLLMProvider:
    provider_id = "short"

    def generate_reply(self, context, pack) -> str:
        return "你好。"

    def stream_reply(self, context, pack):
        yield "你好。"
