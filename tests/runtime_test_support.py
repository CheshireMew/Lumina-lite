from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

from lumina_lite.assets import package_asset_path
from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.avatar.manifest import load_avatar_manifest
from lumina_lite.avatar.registry import (
    AvatarResolutionError,
    list_avatar_options,
    resolve_registered_avatar,
    resolve_startup_avatar,
)
from lumina_lite.avatar.sprite_player import SpritePlayer
from lumina_lite.companion.action_executor import ActionExecutor, ActionResult, AgentAction
from lumina_lite.companion.agent_backend_claude import ClaudeCodeBackend
from lumina_lite.companion.agent_backend_codex import CodexCliBackend
from lumina_lite.companion.agent_backend_grok import GrokBuildBackend
from lumina_lite.companion.agent_cli_protocol import default_agent_cli_argv
from lumina_lite.companion.agent_models import AgentExecutionRequest
from lumina_lite.companion.agent_results import AgentArtifact, AgentTaskResult
from lumina_lite.companion.agent_runtime import (
    AgentRuntimeService,
    build_agent_backend,
)
from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.companion.runtime_service_graph import RuntimeServiceGraph
from lumina_lite.companion.speech_pipeline import speech_chunks
from lumina_lite.config.ai_connections import (
    get_provider_definition,
    resolve_cli_provider_config,
    resolve_profile,
)
from lumina_lite.config.defaults import (
    DEFAULT_CONFIG,
    DEFAULT_CONTEXT_WINDOW_TOKENS,
    DEFAULT_MAX_OUTPUT_TOKENS,
)
from lumina_lite.config.loader import load_config
from lumina_lite.config.models import (
    AgentSection,
    AiSection,
    AppConfig,
    AppSection,
    AudioSection,
    CliProviderConfig,
    CompanionSection,
    ConfigRecoveryStatus,
    DesktopSection,
    MemorySection,
    ModelProviderProfile,
    ProvidersSection,
)
from lumina_lite.config.service import ConfigService
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.llm.openai_compatible import OpenAICompatibleLLMProvider
from lumina_lite.providers.registry import ProviderRegistry
from lumina_lite.providers.stt.sensevoice import _clean_sensevoice_text, _prepare_audio_for_sensevoice
from lumina_lite.providers.stt.vad_processor import VADProcessor
from lumina_lite.providers.tts.edge import _voice_tuning_for_style
from lumina_lite.providers.tts.sapi import _sapi_rate_for_style
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport
from lumina_lite.tooling.iteration_controller import (
    build_active_task,
    build_iteration_status,
    group_dirty_paths,
    inspect_next_task_freshness,
    load_next_task,
    verify_iteration_artifact_chain,
    write_active_task,
    write_active_task_artifact,
    write_artifact_chain_report,
    write_iteration_status_report,
    write_stabilization_report,
)
from lumina_lite.tooling.json_artifacts import json_digest
from lumina_lite.tooling.project_iteration import (
    IterationCheck,
    ProjectIterationService,
    action_result_status,
    build_next_task,
    default_lite_checks,
    diagnose_iteration_result,
    write_iteration_reports,
    write_next_task,
    write_next_task_artifact,
    write_project_iteration_artifacts,
)


def request_and_wait_for_runtime_shutdown(
    runtime: CompanionRuntime,
    *,
    timeout_ms: int = 5_000,
) -> ShutdownReport:
    runtime.request_shutdown()
    return runtime.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(timeout_ms)
    )


def override_test_cli_process(
    runtime: AgentRuntimeService,
    command: list[str],
    *,
    create_workspace: bool = True,
) -> None:
    """Install a real child-process command with an explicit UTF-8 boundary."""
    if create_workspace:
        runtime.workspace_root.mkdir(parents=True, exist_ok=True)
    normalized = list(command)
    try:
        uses_test_python = bool(normalized) and (
            Path(normalized[0]).resolve() == Path(sys.executable).resolve()
        )
    except OSError:
        uses_test_python = False
    if uses_test_python and "utf8" not in normalized[1:4]:
        normalized[1:1] = ["-X", "utf8"]
    runtime._backend._command = lambda: list(normalized)  # type: ignore[method-assign]
    if hasattr(runtime._backend, "_inspect_isolation"):
        runtime._backend._inspect_isolation = lambda _executable: {  # type: ignore[method-assign]
            "available": True,
            "reason_code": "",
            "detail": "",
        }


def stub_lumina_cli_runtime_available(monkeypatch) -> None:
    """Make only the bundled-runtime presence precondition deterministic."""
    import lumina_lite.companion.agent_backend_lumina as backend_module

    monkeypatch.setattr(
        backend_module,
        "lumina_cli_command",
        lambda: ("fake-lumina.exe",),
    )
    monkeypatch.setattr(
        backend_module,
        "lumina_cli_runtime_files",
        lambda: {
            "command": "fake-lumina.exe",
            "cli_entry": "fake-lumina.exe",
            "agent_host": "fake-lumina-agent.exe",
            "sandbox_helper": "fake-lumina-sandbox.ps1",
            "expected_version": backend_module.LUMINA_CLI_VERSION,
        },
    )


def _pack(user_message: str):
    from lumina_lite.companion.context_pack import ContextPack

    return ContextPack(
        user_message=user_message,
    )

class FakeTTSProvider:
    provider_id = "fake"
    available = True

    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.styles: list[str] = []

    def start(self) -> None:
        return None

    def speak(self, text: str, *, style: str = "natural") -> None:
        self.spoken.append(text)
        self.styles.append(style)

    def stop(self) -> None:
        return None

class FakeSTTProvider:
    unavailable_reason = ""
    model_ready = True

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

    def start(self) -> None:
        self._stop_event.clear()

    def speak(self, text: str, *, style: str = "natural") -> None:
        with self._lock:
            self._active = True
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

class NoopLLMRequestLifecycle:
    context_window_tokens = DEFAULT_CONTEXT_WINDOW_TOKENS
    max_output_tokens = DEFAULT_MAX_OUTPUT_TOKENS

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None


def role_envelope_for(
    pack,
    speech: str,
    *,
    affect: str = "neutral",
    route: str = "conversation",
    dialogue_act: str = "respond",
    task: dict[str, object] | None = None,
    task_control: dict[str, object] | None = None,
    uncertain_points: list[str] | None = None,
    memory_intent: dict[str, object] | None = None,
) -> str:
    if str(getattr(pack, "request_purpose", "")) not in {
        "conversation_turn",
        "runtime_event_turn",
    }:
        return speech
    try:
        role_context = json.loads(str(getattr(pack, "companion_state", "") or "{}"))
    except json.JSONDecodeError:
        role_context = {}
    contract = role_context.get("contract", {})
    forced_act = str(contract.get("forced_dialogue_act") or "")
    if forced_act:
        route = "runtime_event"
        dialogue_act = forced_act
    user_need = "action" if route in {"task", "clarify", "task_control", "runtime_event"} else "discussion"
    response_mode = {
        "task": "acknowledge",
        "clarify": "clarify",
        "runtime_event": "answer" if dialogue_act == "task_result" else "clarify",
    }.get(route, "answer")
    runtime_sources = role_context.get("sources", {}).get("runtime_facts", [])
    runtime_refs = [
        str(item.get("id") or "")
        for item in runtime_sources
        if isinstance(item, dict) and item.get("id")
    ]
    source_refs = (
        runtime_refs[:1]
        if forced_act or route == "task_control"
        else ["current_message"]
    )
    return json.dumps(
        {
            "route": route,
            "dialogue_act": dialogue_act,
            "user_need": user_need,
            "response_mode": response_mode,
            "speech": speech,
            "affect": affect,
            "grounding": {
                "claims": (
                    [{
                        "kind": "runtime" if forced_act or route == "task_control" else "conversation",
                        "text": "本轮所回应的信息",
                        "source_refs": source_refs,
                    }]
                    if source_refs
                    else []
                ),
                "uncertain_points": uncertain_points or [],
            },
            "task": task,
            "task_control": task_control,
            "memory_intent": memory_intent,
        },
        ensure_ascii=False,
    )


class BrokenLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "broken"

    def generate_reply(self, context, pack) -> str:
        raise RuntimeError("broken llm")

    def stream_reply(self, context, pack):
        raise RuntimeError("broken llm")
        yield ""


class ConversationCuratorLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "conversation_curator_test"
    context_window_tokens = 16_384
    max_output_tokens = 2_048

    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.packs = []

    def generate_reply(self, context, pack) -> str:
        del context
        self.packs.append(pack)
        if not self.responses:
            raise RuntimeError("No curator response queued")
        return self.responses.pop(0)

    def stream_reply(self, context, pack):
        yield self.generate_reply(context, pack)


class MemoryBatchRuntimeLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "memory_batch_runtime_test"
    context_window_tokens = 16_384
    max_output_tokens = 2_048

    def __init__(self, curator_response: str = '{"memory_operations":[],"role_observations":[],"tendency_operations":[]}') -> None:
        self.curator_response = curator_response
        self.curator_packs = []

    def generate_reply(self, context, pack) -> str:
        del context
        if "唯一的后台对话整理器" not in pack.system_prompt:
            return role_envelope_for(pack, "我在。")
        self.curator_packs.append(pack)
        return self.curator_response

    def stream_reply(self, context, pack):
        del context, pack
        yield "我在。"


class CompanionStateCaptureLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "companion_state_capture"

    def __init__(self, *, affect: str = "neutral") -> None:
        self.last_companion_state: str | None = None
        self.affect = affect

    def generate_reply(self, context, pack) -> str:
        self.last_companion_state = pack.companion_state
        return role_envelope_for(pack, "我在。", affect=self.affect)

    def stream_reply(self, context, pack):
        self.last_companion_state = pack.companion_state
        yield role_envelope_for(pack, "我在。", affect=self.affect)

class TurnEnvelopeLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "turn_envelope_test"
    context_window_tokens = 16_384
    max_output_tokens = 2_048

    def __init__(
        self,
        decision: dict[str, object] | str,
        *,
        result_reply: str = "任务处理好了。",
        chat_reply: str = "普通聊天回复。",
        role_kind: str = "chat",
        chat_affect: str = "neutral",
    ) -> None:
        self.decision = decision
        self.result_reply = result_reply
        self.chat_reply = chat_reply
        self.role_kind = role_kind
        self.chat_affect = chat_affect
        self.decision_packs = []
        self.result_packs = []
        self.chat_packs = []

    def generate_reply(self, context, pack) -> str:
        del context
        if "唯一的后台对话整理器" in pack.system_prompt:
            return '{"memory_operations":[],"role_observations":[],"tendency_operations":[]}'
        if pack.request_purpose == "runtime_event_turn":
            self.result_packs.append(pack)
            return role_envelope_for(pack, self.result_reply, affect="happy")
        if pack.request_purpose != "conversation_turn":
            return self.chat_reply
        try:
            role_context = json.loads(pack.companion_state or "{}")
        except json.JSONDecodeError:
            role_context = {}
        agent_enabled = bool(role_context.get("contract", {}).get("agent_enabled"))
        if agent_enabled:
            self.decision_packs.append(pack)
        else:
            self.chat_packs.append(pack)
            return role_envelope_for(pack, self.chat_reply, affect=self.chat_affect)
        if isinstance(self.decision, str):
            return self.decision
        route = str(self.decision.get("route") or "conversation")
        route = "conversation" if route == "chat" else route
        act = {
            "conversation": self.role_kind if self.role_kind in {"recall", "repair"} else "respond",
            "clarify": "clarify",
            "task": "task_ack",
            "task_control": "task_control",
        }.get(route, "respond")
        speech = str(self.decision.get("assistant_reply") or "")
        if not speech:
            speech = self.chat_reply
        return role_envelope_for(
            pack,
            speech,
            affect=self.chat_affect,
            route=route,
            dialogue_act=act,
            task=self.decision.get("task") if isinstance(self.decision.get("task"), dict) else None,
            task_control=(
                self.decision.get("task_control")
                if isinstance(self.decision.get("task_control"), dict)
                else None
            ),
            uncertain_points=(
                ["没有可确认的记忆来源"]
                if act == "recall" and route == "conversation"
                else None
            ),
        )

    def stream_reply(self, context, pack):
        yield self.generate_reply(context, pack)

class SlowStreamingLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "slow"

    def generate_reply(self, context, pack) -> str:
        return role_envelope_for(pack, "first second third")

    def stream_reply(self, context, pack):
        for chunk in ("first ", "second ", "third"):
            time.sleep(0.025)
            yield chunk

class EmotionLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "emotion"

    def generate_reply(self, context, pack) -> str:
        return role_envelope_for(pack, "你好。", affect="happy")

    def stream_reply(self, context, pack):
        yield "[happy]"
        yield "你好。"

class ProtocolMarkupLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "protocol_markup"

    def generate_reply(self, context, pack) -> str:
        return role_envelope_for(pack, "我在这里。", affect="happy")

    def stream_reply(self, context, pack):
        yield "<|HAPPY|>"
        yield "[love]"
        yield "我在这里。"

class MultiSentenceLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "multi_sentence"

    def generate_reply(self, context, pack) -> str:
        return role_envelope_for(pack, "你好呀！有什么可以帮你的吗？")

    def stream_reply(self, context, pack):
        yield "你好呀！"
        yield "有什么可以帮你的吗？"

class PunctuatedLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "punctuated"

    def generate_reply(self, context, pack) -> str:
        return role_envelope_for(pack, "你好，我在，稍等&马上来。")

    def stream_reply(self, context, pack):
        yield "你好，"
        yield "我在，"
        yield "稍等&"
        yield "马上来。"

class LongReplyLLMProvider(NoopLLMRequestLifecycle):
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
        return role_envelope_for(pack, self.REPLY)

    def stream_reply(self, context, pack):
        yield self.REPLY

class ShortSentenceLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "short"

    def generate_reply(self, context, pack) -> str:
        return role_envelope_for(pack, "你好。")

    def stream_reply(self, context, pack):
        yield "你好。"

__all__ = [name for name in globals() if not name.startswith("__")]
