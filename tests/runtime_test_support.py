from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from lumina_lite.assets import package_asset_path
from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.avatar.manifest import load_avatar_manifest
from lumina_lite.avatar.registry import list_avatar_characters, resolve_avatar_manifest_path
from lumina_lite.avatar.sprite_player import SpritePlayer
from lumina_lite.companion.action_executor import ActionExecutor, ActionResult, AgentAction
from lumina_lite.companion.agent_control import format_agent_task_reply
from lumina_lite.companion.agent_runtime import (
    AgentExecutionRequest,
    AgentRuntimeService,
    ClaudeCodeBackend,
    CodexCliBackend,
    build_agent_backend,
    default_agent_cli_argv,
)
from lumina_lite.companion.agent_task_service import AgentTaskResult, _summarize_task_result
from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.companion.iteration_controller import (
    artifact_digest,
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
from lumina_lite.companion.project_iteration import (
    IterationCheck,
    action_result_status,
    build_next_task,
    default_lite_checks,
    diagnose_iteration_result,
    report_digest,
    write_iteration_reports,
    write_next_task,
    write_next_task_artifact,
    write_project_iteration_artifacts,
)
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.companion.speech_pipeline import speech_chunks
from lumina_lite.config.ai_connections import (
    get_connection_template,
    resolve_agent_cli_config,
    resolve_connection,
)
from lumina_lite.config.defaults import DEFAULT_CONFIG
from lumina_lite.config.loader import load_config
from lumina_lite.config.models import (
    AgentCliConfig,
    AgentSection,
    AiConnectionProfile,
    AiSection,
    AppConfig,
    AppSection,
    AudioSection,
    CompanionSection,
    ConfigRecoveryStatus,
    DesktopSection,
    MemorySection,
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

    def start(self) -> None:
        return None

    def speak(self, text: str, *, style: str = "natural") -> None:
        self.spoken.append(text)
        self.styles.append(style)

    def stop(self) -> None:
        return None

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
    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None


class BrokenLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "broken"

    def generate_reply(self, context, pack) -> str:
        raise RuntimeError("broken llm")

    def stream_reply(self, context, pack):
        raise RuntimeError("broken llm")
        yield ""


class CompanionStateCaptureLLMProvider(NoopLLMRequestLifecycle):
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

class AgentPlannerLLMProvider(NoopLLMRequestLifecycle):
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

class SlowStreamingLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "slow"

    def generate_reply(self, context, pack) -> str:
        return "first second third"

    def stream_reply(self, context, pack):
        for chunk in ("first ", "second ", "third"):
            time.sleep(0.025)
            yield chunk

class EmotionLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "emotion"

    def generate_reply(self, context, pack) -> str:
        return "[happy]你好。"

    def stream_reply(self, context, pack):
        yield "[happy]"
        yield "你好。"

class ProtocolMarkupLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "protocol_markup"

    def generate_reply(self, context, pack) -> str:
        return "<|HAPPY|>[love]我在这里。"

    def stream_reply(self, context, pack):
        yield "<|HAPPY|>"
        yield "[love]"
        yield "我在这里。"

class MultiSentenceLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "multi_sentence"

    def generate_reply(self, context, pack) -> str:
        return "你好呀！有什么可以帮你的吗？"

    def stream_reply(self, context, pack):
        yield "你好呀！"
        yield "有什么可以帮你的吗？"

class PunctuatedLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "punctuated"

    def generate_reply(self, context, pack) -> str:
        return "你好，我在，稍等&马上来。"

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
        return self.REPLY

    def stream_reply(self, context, pack):
        yield self.REPLY

class ShortSentenceLLMProvider(NoopLLMRequestLifecycle):
    provider_id = "short"

    def generate_reply(self, context, pack) -> str:
        return "你好。"

    def stream_reply(self, context, pack):
        yield "你好。"

__all__ = [name for name in globals() if not name.startswith("__")]
