from __future__ import annotations

import queue
import re
import threading
from uuid import uuid4

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.turn_service import TurnService
from lumina_lite.config.models import AppConfig
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry


class CompanionRuntime:
    def __init__(
        self,
        *,
        config: AppConfig,
        event_bus: EventBus,
        memory: MemoryService,
        providers: ProviderRegistry,
        avatar_director: AvatarDirector,
    ) -> None:
        self._config = config
        self._events = event_bus
        self._avatar = avatar_director
        self._memory = memory
        self._providers = providers
        self._turns = TurnService(
            memory=memory,
            providers=providers,
            system_prompt=config.companion.system_prompt,
        )
        self._session_id = f"session_{uuid4().hex[:12]}"
        self._interrupt_event = threading.Event()
        self._tts_queue: queue.Queue[str | None] = queue.Queue()
        self._tts_thread = threading.Thread(target=self._tts_worker, daemon=True)
        self._tts_thread.start()

    def start(self) -> None:
        self._events.publish("runtime_ready", {"session_id": self._session_id})
        self._avatar.set_state("idle")

    def submit_user_text(self, text: str) -> None:
        message = text.strip()
        if not message:
            return

        self._interrupt_event.set()
        self._drain_tts_queue()
        self._stop_tts()
        self._interrupt_event.clear()
        context = self._context()
        self._events.publish("turn_started", {"session_id": context.session_id})
        self._events.publish("user_message_recorded", {"content": message})
        self._events.publish("turn_status", {"status": "thinking", "message": "正在思考"})
        self._avatar.set_state("thinking")

        try:
            assistant_raw = ""
            assistant_message = ""
            speech_buffer = ""
            last_motion = ""
            self._events.publish("assistant_message_started", {})
            for chunk in self._turns.stream_turn(
                context,
                message,
                should_stop=self._interrupt_event.is_set,
            ):
                if self._interrupt_event.is_set():
                    break
                assistant_raw += chunk
                assistant_message = _strip_emotion_tags(assistant_raw)
                speech_buffer += chunk
                motion = _motion_hint_from_text(assistant_raw)
                if motion and motion != last_motion:
                    last_motion = motion
                    self._avatar.set_state(motion, loop=False)
                self._events.publish(
                    "assistant_message_delta",
                    {"content": assistant_message, "delta": chunk},
                )
                speech_buffer = self._queue_completed_speech(speech_buffer)

            if self._interrupt_event.is_set():
                self._events.publish("assistant_message_interrupted", {"content": assistant_message})
                self._events.publish("turn_status", {"status": "idle", "message": "已中断"})
                return

            self._queue_speech(speech_buffer)
            if assistant_message:
                self._turns.record_turn(context, message, assistant_message)
            self._events.publish("assistant_message_finished", {"content": assistant_message})
            self._events.publish("turn_status", {"status": "idle", "message": "完成"})
        except Exception as exc:
            self._events.publish("runtime_error", {"message": str(exc)})
            self._events.publish("turn_status", {"status": "error", "message": str(exc)})
        finally:
            self._avatar.set_state("idle")
            self._events.publish("turn_finished", {"session_id": context.session_id})

    def interrupt(self) -> None:
        self._interrupt_event.set()
        self._drain_tts_queue()
        self._stop_tts()
        self._events.publish("turn_status", {"status": "idle", "message": "已中断"})
        self._avatar.set_state("idle")

    def _context(self) -> CompanionContext:
        companion = self._config.companion
        return CompanionContext(
            user_id=companion.user_id,
            user_name=companion.user_name,
            character_id=companion.character_id,
            session_id=self._session_id,
        )

    @property
    def config(self) -> AppConfig:
        return self._config

    @property
    def session_id(self) -> str:
        return self._session_id

    def memory_snapshot(self) -> dict[str, str]:
        return {
            "context": self._memory.build_context(""),
            "recent_turns": self._memory.get_recent_turns_text(),
        }

    def recent_history(self, limit: int = 50) -> list[dict[str, object]]:
        return self._memory.list_recent_turns(limit)

    def create_memory_item(self, *, category: str, content: str) -> str:
        return self._memory.create_memory_item(
            category=category,
            content=content,
            source="control_window",
        )

    def rebuild_memory_index(self) -> int:
        return self._memory.rebuild_index()

    def capability_snapshot(self) -> dict[str, dict[str, object]]:
        return self._providers.capability_status()

    def stt_available(self) -> bool:
        return self._providers.stt.available

    def stt_unavailable_reason(self) -> str:
        return str(getattr(self._providers.stt, "unavailable_reason", ""))

    def stt_model_ready(self) -> bool:
        return bool(getattr(self._providers.stt, "model_ready", True))

    def transcribe_user_audio(self, audio_data) -> str:
        if not self._providers.stt.available:
            reason = self.stt_unavailable_reason() or "STT is disabled."
            raise RuntimeError(reason)
        provider = self._providers.stt.provider_id
        self._events.publish("stt_started", {"provider": provider})
        try:
            text = self._providers.stt.transcribe_audio(audio_data).strip()
            self._events.publish("stt_finished", {"provider": provider, "text": text})
            return text
        except Exception as exc:
            self._events.publish("runtime_error", {"message": f"STT failed: {exc}"})
            raise

    def play_avatar_motion(self, motion: str, *, loop: bool | None = None) -> int:
        return self._avatar.set_state(motion, loop=loop)

    def return_avatar_idle(self) -> None:
        self._avatar.set_state("idle")

    def _queue_completed_speech(self, buffer: str) -> str:
        while True:
            match = re.search(r"([。！？!?;；\n])", buffer)
            if match is None:
                return buffer
            sentence = buffer[: match.end()].strip()
            buffer = buffer[match.end() :]
            self._queue_speech(sentence)

    def _queue_speech(self, text: str) -> None:
        message = _clean_spoken_text(text)
        if not message or not self._providers.tts.available:
            return
        self._tts_queue.put(message)

    def _tts_worker(self) -> None:
        while True:
            text = self._tts_queue.get()
            try:
                if text is None:
                    return
                if self._interrupt_event.is_set():
                    continue
                self._speak_assistant_message(text)
            finally:
                self._tts_queue.task_done()

    def _drain_tts_queue(self) -> None:
        while True:
            try:
                self._tts_queue.get_nowait()
            except queue.Empty:
                return
            else:
                self._tts_queue.task_done()

    def _stop_tts(self) -> None:
        stop = getattr(self._providers.tts, "stop", None)
        if callable(stop):
            stop()

    def _speak_assistant_message(self, assistant_message: str) -> None:
        if not self._providers.tts.available or self._interrupt_event.is_set():
            return

        speech_duration_ms = _estimate_speech_duration_ms(assistant_message)
        self._events.publish(
            "tts_started",
            {
                "provider": self._providers.tts.provider_id,
                "estimated_duration_ms": speech_duration_ms,
            },
        )
        self._avatar.set_state("speaking", loop=False, duration_ms=speech_duration_ms)
        try:
            self._providers.tts.speak(assistant_message)
        except Exception as exc:
            self._events.publish("runtime_error", {"message": f"TTS failed: {exc}"})
        finally:
            self._events.publish("tts_finished", {"provider": self._providers.tts.provider_id})


def _clean_spoken_text(text: str) -> str:
    return _strip_emotion_tags(text)


def _strip_emotion_tags(text: str) -> str:
    return re.sub(
        r"\s*[\[\(（<](happy|sad|sleepy|wave|thinking|listening|neutral|angry|surprised)[\]\)）>]\s*",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()


def _motion_hint_from_text(text: str) -> str:
    lowered = text.lower()
    for tag, motion in (
        ("happy", "happy"),
        ("sad", "sad"),
        ("sleepy", "sleepy"),
        ("wave", "wave"),
        ("listening", "listening"),
        ("thinking", "thinking"),
    ):
        if f"[{tag}]" in lowered or f"({tag})" in lowered or f"<{tag}>" in lowered:
            return motion
    return ""


def _estimate_speech_duration_ms(text: str) -> int:
    message = text.strip()
    if not message:
        return 0

    cjk_chars = sum(1 for char in message if "\u4e00" <= char <= "\u9fff")
    latin_words = len(re.findall(r"[A-Za-z0-9]+(?:'[A-Za-z0-9]+)?", message))
    sentence_breaks = sum(1 for char in message if char in "。！？!?;；\n")
    soft_breaks = sum(1 for char in message if char in "，、,:：")

    seconds = 0.0
    seconds += cjk_chars / 4.6
    seconds += latin_words / 2.6
    seconds += min(5.0, sentence_breaks * 0.35 + soft_breaks * 0.12)
    if cjk_chars == 0 and latin_words == 0:
        seconds = len(message) / 8.0

    return max(900, min(90_000, round(seconds * 1000)))
