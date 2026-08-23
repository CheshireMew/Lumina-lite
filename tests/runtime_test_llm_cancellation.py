from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.role.harness import RoleHarness
from lumina_lite.config.defaults import (
    DEFAULT_CONTEXT_WINDOW_TOKENS,
    DEFAULT_MAX_OUTPUT_TOKENS,
)
from lumina_lite.config.models import AppConfig, AppSection, MemorySection, ProvidersSection
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.llm.openai_compatible import OpenAICompatibleLLMProvider
from lumina_lite.providers.registry import ProviderRegistry
from lumina_lite.providers.types import ProviderRequestError


def _context() -> CompanionContext:
    return CompanionContext(
        user_id="tester",
        user_name="Tester",
        avatar_id="default",
        session_id="test",
    )


def _pack(message: str = "hello") -> ContextPack:
    return ContextPack(user_message=message)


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


class _StaticResponse:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = lines

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def __iter__(self):
        return iter(self._lines)

    def read(self, size: int = -1) -> bytes:
        body = b"".join(self._lines)
        return body if size < 0 else body[:size]

    def close(self) -> None:
        return None


def test_sync_error_payload_preserves_service_failure(monkeypatch) -> None:
    monkeypatch.setattr(
        "lumina_lite.providers.llm.openai_compatible.urlopen",
        lambda request, timeout: _StaticResponse(
            [b'{"error":{"code":"insufficient_quota","message":"Credits exhausted"}}']
        ),
    )
    provider = _provider()

    provider.start()
    with pytest.raises(ProviderRequestError) as captured:
        provider.generate_reply(_context(), _pack())

    assert captured.value.kind == "rate_limit"
    assert captured.value.detail == "Credits exhausted"


def test_stream_error_payload_is_not_reported_as_an_empty_success(monkeypatch) -> None:
    monkeypatch.setattr(
        "lumina_lite.providers.llm.openai_compatible.urlopen",
        lambda request, timeout: _StaticResponse(
            [b'data: {"error":{"type":"authentication_error","message":"Bad API key"}}\n']
        ),
    )
    provider = _provider()

    provider.start()
    with pytest.raises(ProviderRequestError) as captured:
        list(provider.stream_reply(_context(), _pack()))

    assert captured.value.kind == "authentication"
    assert captured.value.detail == "Bad API key"


def test_malformed_stream_data_is_not_silently_discarded(monkeypatch) -> None:
    monkeypatch.setattr(
        "lumina_lite.providers.llm.openai_compatible.urlopen",
        lambda request, timeout: _StaticResponse([b"data: {broken json}\n"]),
    )
    provider = _provider()

    provider.start()
    with pytest.raises(ProviderRequestError) as captured:
        list(provider.stream_reply(_context(), _pack()))

    assert captured.value.kind == "invalid_response"
    assert "malformed JSON" in captured.value.detail


def test_textless_completed_stream_is_not_reported_as_success(monkeypatch) -> None:
    monkeypatch.setattr(
        "lumina_lite.providers.llm.openai_compatible.urlopen",
        lambda request, timeout: _StaticResponse(
            [
                b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n',
                b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n',
                b"data: [DONE]\n",
            ]
        ),
    )
    provider = _provider()

    provider.start()
    with pytest.raises(ProviderRequestError) as captured:
        list(provider.stream_reply(_context(), _pack()))

    assert captured.value.kind == "invalid_response"
    assert "without any text" in captured.value.detail


def test_sync_response_accepts_standard_text_content_parts(monkeypatch) -> None:
    monkeypatch.setattr(
        "lumina_lite.providers.llm.openai_compatible.urlopen",
        lambda request, timeout: _StaticResponse(
            [
                json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": [
                                        {"type": "text", "text": "hello "},
                                        {"type": "text", "text": "world"},
                                    ]
                                }
                            }
                        ]
                    }
                ).encode("utf-8")
            ]
        ),
    )
    provider = _provider()

    provider.start()

    assert provider.generate_reply(_context(), _pack()) == "hello world"


def test_sync_response_is_rejected_before_an_unbounded_read(monkeypatch) -> None:
    import lumina_lite.providers.llm.openai_compatible as openai_module

    class OversizedResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self, size: int) -> bytes:
            assert size == openai_module.MAX_JSON_RESPONSE_BYTES + 1
            return b"x" * size

        def close(self) -> None:
            return None

    monkeypatch.setattr(
        openai_module,
        "urlopen",
        lambda request, timeout: OversizedResponse(),
    )
    provider = _provider()
    provider.start()

    with pytest.raises(ProviderRequestError) as captured:
        provider.generate_reply(_context(), _pack())

    assert captured.value.kind == "invalid_response"
    assert "byte limit" in captured.value.detail


def test_stream_uses_bounded_readline_and_rejects_oversized_line(
    monkeypatch,
) -> None:
    import lumina_lite.providers.llm.openai_compatible as openai_module

    class OversizedStream:
        def __init__(self) -> None:
            self.read_sizes: list[int] = []

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def readline(self, size: int) -> bytes:
            self.read_sizes.append(size)
            return b"x" * size

        def close(self) -> None:
            return None

    response = OversizedStream()
    monkeypatch.setattr(
        openai_module,
        "urlopen",
        lambda request, timeout: response,
    )
    provider = _provider()
    provider.start()

    with pytest.raises(ProviderRequestError) as captured:
        list(provider.stream_reply(_context(), _pack()))

    assert captured.value.kind == "invalid_response"
    assert "stream line exceeded" in captured.value.detail
    assert response.read_sizes == [openai_module.MAX_STREAM_LINE_BYTES + 1]


def test_stream_rejects_many_small_lines_after_total_response_limit(
    monkeypatch,
) -> None:
    import lumina_lite.providers.llm.openai_compatible as openai_module

    monkeypatch.setattr(openai_module, "MAX_STREAM_RESPONSE_BYTES", 120)
    response = _StaticResponse(
        [
            (
                b'data: {"choices":[{"delta":{"content":"'
                + str(index).encode("ascii")
                + b'"}}]}\n'
            )
            for index in range(20)
        ]
    )
    monkeypatch.setattr(
        openai_module,
        "urlopen",
        lambda request, timeout: response,
    )
    provider = _provider()
    provider.start()

    with pytest.raises(ProviderRequestError) as captured:
        list(provider.stream_reply(_context(), _pack()))

    assert captured.value.kind == "invalid_response"
    assert "model stream exceeded" in captured.value.detail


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

    def read(self, size: int = -1) -> bytes:
        self.read_started.set()
        self.release_read.wait(2)
        return self._payload if size < 0 else self._payload[:size]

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
    context_window_tokens = DEFAULT_CONTEXT_WINDOW_TOKENS
    max_output_tokens = DEFAULT_MAX_OUTPUT_TOKENS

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


def _role_harness(tmp_path: Path, provider: _CancelDuringStartProvider) -> RoleHarness:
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
    return RoleHarness(memory=memory, providers=registry, display_name="夜希")


def test_role_harness_rechecks_cancellation_after_start_before_sync_request(tmp_path: Path) -> None:
    provider = _CancelDuringStartProvider()
    harness = _role_harness(tmp_path, provider)

    reply = harness.respond(
        _context(),
        user_message="hello",
        fallback="cancelled",
        should_stop=lambda: provider.cancelled,
    )

    assert reply.speech == "cancelled"
    assert provider.start_count == 1
    assert provider.stop_count == 1
    assert provider.generate_count == 0
