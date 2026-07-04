from __future__ import annotations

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
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.config.models import (
    AppConfig,
    AppSection,
    AudioSection,
    CompanionSection,
    DesktopSection,
    MemorySection,
    PackagingSection,
    ProvidersSection,
)
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry
from lumina_lite.providers.llm.pollinations import PollinationsLLMProvider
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


def test_runtime_emits_tts_events_when_tts_available(tmp_path: Path) -> None:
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
    seen: list[str] = []
    avatar_events = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type == "avatar_motion_requested":
            avatar_events.append(event)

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

    runtime.submit_user_text("hello")

    deadline = time.time() + 2
    while not providers.tts.spoken and time.time() < deadline:
        time.sleep(0.01)

    assert "tts_started" in seen
    assert "tts_finished" in seen
    assert providers.tts.spoken
    speaking_event = next(
        event for event in avatar_events if event.payload["motion"] == "speaking"
    )
    assert speaking_event.payload["duration_ms"] > 0
    assert speaking_event.payload["frame_duration_ms"] >= 16
    assert speaking_event.payload["loop"] is False


def test_runtime_stops_previous_tts_when_new_turn_starts(tmp_path: Path) -> None:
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


def test_lite_config_writer_round_trips(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Old"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(llm="echo", stt="none", tts="none"),
        packaging=PackagingSection(),
    )

    config_path = save_config(
        config,
        path=tmp_path / "lumina-lite.toml",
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
    )
    loaded = load_config(config_path)

    assert loaded.companion.user_name == "New User"
    assert loaded.companion.character_id == "yexi"
    assert loaded.companion.system_prompt == "你是夜希。"
    assert loaded.desktop.background_image == "D:/wallpaper.png"
    assert loaded.memory.path == tmp_path / "memory2"
    assert loaded.providers.llm == "pollinations"
    assert loaded.providers.llm_api_key == "sk_test"
    assert loaded.providers.tts == "edge"
    assert loaded.providers.tts_voice == "zh-CN-XiaoxiaoNeural"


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
    assert event.payload["display_name"] == "Lumina"
    assert "frame_path" in event.payload
    assert "frame_paths" in event.payload
    assert event.payload["fps"] == 12
    assert event.payload["duration_ms"] == 0
    assert event.payload["frame_duration_ms"] == 0
    assert event.payload["anchor"] == {"x": 0.5, "y": 1.0, "space": "frame"}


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
        providers=ProvidersSection(llm="echo", stt="none", tts="none", vision="none"),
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
    assert status["vision"] == {"provider": "none", "available": False}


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

    def speak(self, text: str) -> None:
        self.spoken.append(text)


class BlockingTTSProvider:
    provider_id = "blocking"
    available = True

    def __init__(self) -> None:
        self.started = threading.Event()
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._active = False
        self.stop_count = 0

    def speak(self, text: str) -> None:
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


class ShortSentenceLLMProvider:
    provider_id = "short"

    def generate_reply(self, context, pack) -> str:
        return "你好。"

    def stream_reply(self, context, pack):
        yield "你好。"
