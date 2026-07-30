from __future__ import annotations

import logging
import queue
import threading
from typing import Any
from uuid import uuid4

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.companion.speech_pipeline import (
    clean_spoken_text,
    estimate_speech_duration_ms,
    should_ignore_stt_text,
    speech_chunks,
)
from lumina_lite.observability import (
    ObservabilityContext,
    current_observability_context,
    new_trace_id,
    observability_scope,
)
from lumina_lite.providers.registry import ProviderRegistry
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport

logger = logging.getLogger("lumina_lite.runtime.speech")
TTS_QUEUE_MAX_CHUNKS = 64


class SpeechRuntime:
    """Owns the STT session and serialized TTS worker lifecycles."""

    def __init__(
        self,
        *,
        providers: ProviderRegistry,
        events: EventBus,
        avatar: AvatarDirector,
        session_id: str,
        shutdown_event: threading.Event,
        service_graph_lock: Any,
    ) -> None:
        self._providers = providers
        self._events = events
        self._avatar = avatar
        self._session_id = session_id
        self._shutdown_event = shutdown_event
        self._service_graph_lock = service_graph_lock
        self._stt_session_active = False
        self._stt_trace_id = ""
        self._stt_cancellation_generation = 0
        self._tts_queue: queue.Queue[
            tuple[int, str, str, str, int, int, ObservabilityContext] | None
        ] = queue.Queue(maxsize=TTS_QUEUE_MAX_CHUNKS)
        self._tts_enqueue_lock = threading.Lock()
        self._tts_generation = 0
        self._tts_generation_lock = threading.Lock()
        self._aborted_utterances: set[tuple[int, str]] = set()
        self._tts_thread = threading.Thread(target=self._tts_worker, daemon=True)
        self._tts_thread.start()

    def replace_providers(self, providers: ProviderRegistry) -> None:
        with self._service_graph_lock:
            self._providers = providers

    def stop_stt_for_provider_replacement(self) -> None:
        self.cancel_stt()

    def stop_tts_for_provider_replacement(self) -> None:
        self.invalidate_tts()

    def stt_available(self) -> bool:
        return self._providers.stt.available

    def stt_unavailable_reason(self) -> str:
        return str(getattr(self._providers.stt, "unavailable_reason", ""))

    def stt_model_ready(self) -> bool:
        return bool(getattr(self._providers.stt, "model_ready", True))

    def stt_cancellation_token(self) -> int:
        with self._service_graph_lock:
            return self._stt_cancellation_generation

    def start_stt_session(self, cancellation_token: int) -> None:
        with self._service_graph_lock:
            if cancellation_token != self._stt_cancellation_generation:
                raise InterruptedError(
                    "Voice input session was cancelled before it started."
                )
            if self._stt_session_active:
                raise RuntimeError("A voice input session is already active.")
            self._stt_session_active = True
            self._stt_trace_id = new_trace_id("trace_stt")
            start_stt = getattr(self._providers.stt, "start", None)
            try:
                if callable(start_stt):
                    start_stt()
            except Exception:
                self._stt_session_active = False
                self._stt_trace_id = ""
                raise

    def finish_stt_session(self) -> None:
        with self._service_graph_lock:
            self._stt_session_active = False
            self._stt_trace_id = ""

    def stt_session_active(self) -> bool:
        with self._service_graph_lock:
            return self._stt_session_active

    def stt_trace_id(self) -> str:
        with self._service_graph_lock:
            return self._stt_trace_id

    def cancel_stt(self) -> None:
        with self._service_graph_lock:
            self._stt_cancellation_generation += 1
            stop_stt = getattr(self._providers.stt, "stop", None)
            if callable(stop_stt):
                stop_stt()

    def cancel_audio(self) -> None:
        self.cancel_stt()
        self.invalidate_tts()

    def transcribe_user_audio(self, audio_data: object) -> str:
        trace_id = self._stt_trace_id or new_trace_id("trace_stt")
        with observability_scope(
            trace_id=trace_id,
            session_id=self._session_id,
            turn_id="",
            task_id="",
            operation="stt",
        ):
            return self._transcribe_user_audio_traced(audio_data)

    def queue_speech(self, text: str, generation: int, style: str) -> str:
        if self._shutdown_event.is_set():
            return ""
        message = clean_spoken_text(text)
        if not message or not self._providers.tts.available:
            return ""
        chunks = speech_chunks(message)
        if not chunks:
            return ""
        utterance_id = f"utterance_{uuid4().hex[:16]}"
        trace_context = current_observability_context()
        with self._tts_enqueue_lock:
            if (
                self._shutdown_event.is_set()
                or generation != self.current_tts_generation()
            ):
                return ""
            available = TTS_QUEUE_MAX_CHUNKS - self._tts_queue.qsize()
            if len(chunks) > available:
                self._events.publish(
                    EventType.RUNTIME_ERROR,
                    {
                        "kind": "tts_queue_full",
                        "reason_code": "queue_full",
                        "queued_chunks": self._tts_queue.qsize(),
                        "rejected_chunks": len(chunks),
                        "message": "语音队列繁忙，本次朗读已跳过。",
                    },
                )
                return ""
            for index, chunk in enumerate(chunks, start=1):
                self._tts_queue.put_nowait(
                    (
                        generation,
                        utterance_id,
                        chunk,
                        style,
                        index,
                        len(chunks),
                        trace_context,
                    )
                )
        return utterance_id

    def invalidate_tts(self) -> int:
        with self._tts_generation_lock:
            self._tts_generation += 1
            generation = self._tts_generation
        with self._tts_enqueue_lock:
            self._drain_tts_queue()
        self._stop_tts()
        return generation

    def current_tts_generation(self) -> int:
        with self._tts_generation_lock:
            return self._tts_generation

    def tts_worker_alive(self) -> bool:
        return self._tts_thread.is_alive()

    def request_shutdown(self) -> None:
        self.cancel_audio()
        if self._tts_thread.is_alive():
            self._tts_queue.put(None)

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        if self._tts_thread is not threading.current_thread():
            self._tts_thread.join(
                timeout=deadline.remaining_milliseconds() / 1000
            )
        return ShutdownReport(
            ("tts-worker",) if self._tts_thread.is_alive() else ()
        )

    def _transcribe_user_audio_traced(self, audio_data: object) -> str:
        stt = self._providers.stt
        if not stt.available:
            reason = str(getattr(stt, "unavailable_reason", "")) or "STT is disabled."
            raise RuntimeError(reason)
        provider = stt.provider_id
        audio_size = (
            len(audio_data)
            if isinstance(audio_data, (bytes, bytearray, memoryview))
            else 0
        )
        self._events.publish(
            EventType.STT_STARTED,
            {
                "provider": provider,
                "audio_type": type(audio_data).__name__,
                "audio_bytes": audio_size,
            },
        )
        try:
            text = stt.transcribe_audio(audio_data).strip()
            if should_ignore_stt_text(text):
                self._events.publish(
                    EventType.STT_FINISHED, {"provider": provider, "text": ""}
                )
                return ""
            self._events.publish(
                EventType.STT_FINISHED, {"provider": provider, "text": text}
            )
            return text
        except Exception as exc:
            logger.error(
                "STT FAILED | exception_type=%s",
                type(exc).__name__,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            self._events.publish(
                EventType.RUNTIME_ERROR, {"message": f"STT failed: {exc}"}
            )
            raise

    def _tts_worker(self) -> None:
        while True:
            item = self._tts_queue.get()
            try:
                if item is None:
                    return
                (
                    generation,
                    utterance_id,
                    text,
                    style,
                    chunk_index,
                    chunk_count,
                    trace_context,
                ) = item
                if generation != self.current_tts_generation():
                    continue
                self._aborted_utterances = {
                    key
                    for key in self._aborted_utterances
                    if key[0] >= generation
                }
                utterance_key = (generation, utterance_id)
                if utterance_key in self._aborted_utterances:
                    if chunk_index == chunk_count:
                        self._aborted_utterances.discard(utterance_key)
                    continue
                with observability_scope(
                    trace_id=trace_context.trace_id,
                    parent_trace_id=trace_context.parent_trace_id,
                    session_id=trace_context.session_id,
                    turn_id=trace_context.turn_id,
                    task_id=trace_context.task_id,
                    operation="tts",
                ):
                    failed = self._speak_assistant_message(
                        text,
                        generation,
                        utterance_id,
                        style,
                        chunk_index=chunk_index,
                        chunk_count=chunk_count,
                    )
                    if failed and chunk_index < chunk_count:
                        self._aborted_utterances.add(utterance_key)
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

    def _speak_assistant_message(
        self,
        assistant_message: str,
        generation: int,
        utterance_id: str,
        style: str,
        *,
        chunk_index: int,
        chunk_count: int,
    ) -> bool:
        tts = self._providers.tts
        if (
            self._shutdown_event.is_set()
            or not tts.available
            or generation != self.current_tts_generation()
        ):
            return False
        start = getattr(tts, "start", None)
        try:
            if callable(start):
                start()
        except Exception as exc:
            logger.error(
                "TTS START FAILED | exception_type=%s",
                type(exc).__name__,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            self._events.publish(
                EventType.RUNTIME_ERROR,
                {
                    "kind": "tts_failed",
                    "reason_code": "start_failed",
                    "provider": tts.provider_id,
                    "message": f"TTS failed to start: {exc}",
                },
            )
            self._publish_tts_finished(
                tts_provider_id=tts.provider_id,
                generation=generation,
                utterance_id=utterance_id,
                chunk_index=chunk_index,
                chunk_count=chunk_count,
                reason_code="start_failed",
            )
            return True
        if self._shutdown_event.is_set() or generation != self.current_tts_generation():
            stop = getattr(tts, "stop", None)
            if callable(stop):
                stop()
            return False
        speech_duration_ms = estimate_speech_duration_ms(assistant_message)
        self._events.publish(
            EventType.TTS_STARTED,
            {
                "provider": tts.provider_id,
                "estimated_duration_ms": speech_duration_ms,
                "style": style,
                "chunk_index": chunk_index,
                "chunk_count": chunk_count,
                "generation": generation,
                "utterance_id": utterance_id,
                "is_final_chunk": chunk_index == chunk_count,
            },
        )
        self._avatar.set_state(
            "speaking", loop=False, duration_ms=speech_duration_ms
        )
        failure: Exception | None = None
        try:
            tts.speak(assistant_message, style=style)
        except Exception as exc:
            failure = exc
        finally:
            cancelled = (
                generation != self.current_tts_generation()
                or self._shutdown_event.is_set()
            )
            if cancelled:
                reason_code = "cancelled"
            elif failure is not None:
                reason_code = _tts_failure_reason(failure)
                logger.error(
                    "TTS FAILED | reason_code=%s exception_type=%s",
                    reason_code,
                    type(failure).__name__,
                    exc_info=(
                        type(failure),
                        failure,
                        failure.__traceback__,
                    ),
                )
                self._events.publish(
                    EventType.RUNTIME_ERROR,
                    {
                        "kind": "tts_failed",
                        "reason_code": reason_code,
                        "provider": tts.provider_id,
                        "message": f"TTS failed: {failure}",
                    },
                )
            else:
                reason_code = "completed"
            if (
                chunk_index == chunk_count
                or reason_code != "completed"
            ):
                self._avatar.set_state("idle", loop=True)
            self._publish_tts_finished(
                tts_provider_id=tts.provider_id,
                generation=generation,
                utterance_id=utterance_id,
                chunk_index=chunk_index,
                chunk_count=chunk_count,
                reason_code=reason_code,
            )
        return failure is not None and not cancelled

    def _publish_tts_finished(
        self,
        *,
        tts_provider_id: str,
        generation: int,
        utterance_id: str,
        chunk_index: int,
        chunk_count: int,
        reason_code: str,
    ) -> None:
        is_final_chunk = chunk_index == chunk_count
        utterance_finished = is_final_chunk or reason_code != "completed"
        self._events.publish(
            EventType.TTS_FINISHED,
            {
                "provider": tts_provider_id,
                "generation": generation,
                "chunk_index": chunk_index,
                "chunk_count": chunk_count,
                "utterance_id": utterance_id,
                "is_final_chunk": is_final_chunk,
                "utterance_finished": utterance_finished,
                "cancelled": reason_code == "cancelled",
                "failed": reason_code not in {"completed", "cancelled"},
                "reason_code": reason_code,
            },
        )


def _tts_failure_reason(exc: Exception) -> str:
    explicit = str(getattr(exc, "reason_code", "")).strip()
    if explicit:
        return explicit
    if isinstance(exc, TimeoutError):
        return "timeout"
    return "provider_error"
