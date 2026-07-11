from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.turn_service import TurnService
from lumina_lite.config.models import AppConfig, AppSection, MemorySection, ProvidersSection
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.llm.openai_compatible import OpenAICompatibleLLMProvider
from lumina_lite.providers.registry import ProviderRegistry


def _context() -> CompanionContext:
    return CompanionContext(
        user_id="tester",
        user_name="Tester",
        character_id="default",
        session_id="test",
    )


def _pack(message: str = "hello") -> ContextPack:
    return ContextPack(memory_context="", recent_turns="", user_message=message)


def _provider() -> OpenAICompatibleLLMProvider:
    return OpenAICompatibleLLMProvider(
        connection_id="test",
        endpoint="https://example.test/v1/chat/completions",
        model="test-model",
    )


def test_sync_request_cancelled_after_start_never_opens_network(monkeypatch) -> None:
    calls = 0

    def fake_urlopen(request, timeout):
        nonlocal calls
        calls += 1
        raise AssertionError("cancelled request must not open the network")

    monkeypatch.setattr("lumina_lite.providers.llm.openai_compatible.urlopen", fake_urlopen)
    provider = _provider()

    provider.start()
    provider.stop()

    assert provider.generate_reply(_context(), _pack()) == ""
    assert calls == 0


def test_lazy_stream_consumes_start_before_iteration_and_keeps_cancellation(monkeypatch) -> None:
    calls = 0

    def fake_urlopen(request, timeout):
        nonlocal calls
        calls += 1
        raise AssertionError("cancelled stream must not open the network")

    monkeypatch.setattr("lumina_lite.providers.llm.openai_compatible.urlopen", fake_urlopen)
    provider = _provider()

    provider.start()
    source = provider.stream_reply(_context(), _pack())
    provider.stop()

    assert list(source) == []
    assert calls == 0


def test_openai_provider_rejects_requests_without_explicit_start() -> None:
    provider = _provider()

    with pytest.raises(RuntimeError, match="must be started"):
        provider.generate_reply(_context(), _pack())
    with pytest.raises(RuntimeError, match="must be started"):
        provider.stream_reply(_context(), _pack())


class _BlockingResponse:
    def __init__(self, reply: str) -> None:
        self._payload = json.dumps(
            {"choices": [{"message": {"content": reply}}]},
            ensure_ascii=False,
        ).encode("utf-8")
        self.read_started = threading.Event()
        self.release_read = threading.Event()
        self.close_count = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self) -> bytes:
        self.read_started.set()
        self.release_read.wait(2)
        return self._payload

    def close(self) -> None:
        self.close_count += 1
        self.release_read.set()


def test_finished_request_cannot_release_another_active_response(monkeypatch) -> None:
    provider = _provider()
    responses = {
        "first": _BlockingResponse("first reply"),
        "second": _BlockingResponse("second reply"),
    }

    def fake_urlopen(request, timeout):
        payload = json.loads(request.data.decode("utf-8"))
        user_message = payload["messages"][-1]["content"]
        return responses[user_message]

    monkeypatch.setattr("lumina_lite.providers.llm.openai_compatible.urlopen", fake_urlopen)
    replies: dict[str, str] = {}

    def generate(message: str) -> None:
        provider.start()
        replies[message] = provider.generate_reply(_context(), _pack(message))

    first = threading.Thread(target=generate, args=("first",))
    second = threading.Thread(target=generate, args=("second",))
    first.start()
    assert responses["first"].read_started.wait(1)
    second.start()
    assert responses["second"].read_started.wait(1)

    responses["first"].release_read.set()
    first.join(timeout=2)
    assert not first.is_alive()
    assert replies["first"] == "first reply"

    provider.stop()
    second.join(timeout=2)

    assert not second.is_alive()
    assert responses["second"].close_count == 1
    assert replies["second"] == ""


class _CancelDuringStartProvider:
    provider_id = "cancel_during_start"

    def __init__(self) -> None:
        self.cancelled = False
        self.start_count = 0
        self.stop_count = 0
        self.generate_count = 0
        self.stream_count = 0

    def start(self) -> None:
        self.start_count += 1
        self.cancelled = True

    def generate_reply(self, context, pack) -> str:
        self.generate_count += 1
        return "must not run"

    def stream_reply(self, context, pack):
        self.stream_count += 1
        return iter(("must not run",))

    def stop(self) -> None:
        self.stop_count += 1


def _turn_service(tmp_path: Path, provider: _CancelDuringStartProvider) -> TurnService:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    registry = ProviderRegistry(config)
    registry.llm = provider
    return TurnService(memory=memory, providers=registry)


def test_turn_service_rechecks_cancellation_after_start_before_stream(tmp_path: Path) -> None:
    provider = _CancelDuringStartProvider()
    turns = _turn_service(tmp_path, provider)

    chunks = list(
        turns.stream_turn(
            _context(),
            "hello",
            should_stop=lambda: provider.cancelled,
        )
    )

    assert chunks == []
    assert provider.start_count == 1
    assert provider.stop_count == 1
    assert provider.stream_count == 0


def test_turn_service_rechecks_cancellation_after_start_before_sync_request(tmp_path: Path) -> None:
    provider = _CancelDuringStartProvider()
    turns = _turn_service(tmp_path, provider)

    reply = turns.generate_reply(
        _context(),
        _pack(),
        should_stop=lambda: provider.cancelled,
    )

    assert reply == ""
    assert provider.start_count == 1
    assert provider.stop_count == 1
    assert provider.generate_count == 0
