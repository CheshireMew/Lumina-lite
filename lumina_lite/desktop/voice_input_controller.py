from __future__ import annotations

from collections import deque
from collections.abc import Callable
from typing import Protocol

from PySide6.QtCore import QTimer

from lumina_lite.companion.runtime_contracts import (
    AvatarRuntimePort,
    SpeechRuntimePort,
)
from lumina_lite.desktop.i18n import Translator
from lumina_lite.desktop.workers import VoiceInputThread
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport

VOICE_TRANSCRIPT_QUEUE_MAX_ITEMS = 3


class VoiceRuntime(SpeechRuntimePort, AvatarRuntimePort, Protocol):
    pass


class VoiceInputController:
    """Owns microphone worker state and turn handoff for voice input."""

    def __init__(
        self,
        *,
        runtime: VoiceRuntime,
        translator: Callable[[], Translator],
        turn_running: Callable[[], bool],
        start_message_turn: Callable[[str, str], bool],
        set_status: Callable[[str, str], None],
        show_toast: Callable[[str, str, str], None],
        emit_ui_changed: Callable[[], None],
    ) -> None:
        self._runtime = runtime
        self._translator = translator
        self._turn_running = turn_running
        self._start_message_turn = start_message_turn
        self._set_status = set_status
        self._show_toast = show_toast
        self._emit_ui_changed = emit_ui_changed
        self._thread: VoiceInputThread | None = None
        self._active = False
        self._text = translator().t("common.ready")
        self._pending_transcripts: deque[tuple[str, str]] = deque()
        self._audio_drop_notified = False
        self._transcript_queue_full_notified = False
        self._dispatch_timer = QTimer()
        self._dispatch_timer.setSingleShot(True)
        self._dispatch_timer.timeout.connect(self._dispatch_next_transcript)
        self._input_suppressed = False

    @property
    def active(self) -> bool:
        return self._active

    @property
    def text(self) -> str:
        return self._text

    def toggle(self) -> None:
        if self._thread is None:
            self._start()
        else:
            self._stop()

    def suppress_for_tts(self) -> None:
        self._input_suppressed = True
        if self._thread is not None:
            self._thread.set_input_suppressed(True)

    def release_tts_guard(self) -> None:
        self._input_suppressed = False
        if self._thread is not None:
            self._thread.set_input_suppressed(False)
        if not self._turn_running():
            self._set_status(self._translator().t("common.ready"), "idle")

    def resume_pending_after_turn(self) -> None:
        if self._pending_transcripts and not self._turn_running():
            self._schedule_dispatch(0)

    def request_shutdown(self) -> None:
        self._clear_pending_transcripts()
        if self._thread is None:
            return
        thread = self._thread
        thread.requestInterruption()
        self._runtime.cancel_stt()

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        thread = self._thread
        if thread is None:
            return ShutdownReport()
        stopped = thread.wait(deadline.remaining_milliseconds())
        if stopped and self._thread is thread:
            self._thread = None
            self._active = False
        return ShutdownReport(() if stopped else ("voice-input",))

    def _start(self) -> None:
        if not self._runtime.stt_available():
            self._reject_start(
                self._runtime.stt_unavailable_reason()
                or self._translator().t("main.voice_unavailable")
            )
            return
        if (
            self._runtime.config.providers.stt == "sensevoice"
            and not self._runtime.stt_model_ready()
        ):
            self._reject_start(
                self._translator().t("main.voice_model_required")
            )
            return
        thread = VoiceInputThread(runtime=self._runtime)
        self._thread = thread
        thread.set_input_suppressed(self._input_suppressed)
        thread.transcript_ready.connect(self._handle_transcript)
        thread.status_changed.connect(self._handle_status)
        thread.error_text.connect(self._handle_error)
        thread.finished.connect(lambda: self._clear_thread(thread))
        thread.finished.connect(thread.deleteLater)
        self._active = True
        self._text = self._translator().t("main.waiting_voice")
        self._emit_ui_changed()
        thread.start()

    def _reject_start(self, message: str) -> None:
        self._text = message
        self._set_status(message, "error")
        self._show_toast(
            "error",
            self._translator().t("main.voice.input"),
            message,
        )
        self._emit_ui_changed()

    def _stop(self) -> None:
        if self._thread is None:
            return
        self._clear_pending_transcripts()
        if self._thread.stop_requested():
            return
        self._thread.requestInterruption()
        self._runtime.cancel_stt()
        self._text = self._translator().t("main.stopping_voice")
        self._set_status(self._text, "stopping")
        self._emit_ui_changed()

    def _handle_transcript(self, text: str, trace_id: str) -> None:
        message = text.strip()
        if not message or self._input_suppressed:
            return
        if len(self._pending_transcripts) >= VOICE_TRANSCRIPT_QUEUE_MAX_ITEMS:
            self._notify_transcript_queue_full()
            return
        self._text = message
        self._emit_ui_changed()
        self._pending_transcripts.append((message, trace_id))
        if self._turn_running():
            self._set_status(
                self._translator().t(
                    "main.voice_queued",
                    count=len(self._pending_transcripts),
                ),
                "listening",
            )
            return
        if not self._dispatch_timer.isActive():
            self._schedule_dispatch(300)

    def _schedule_dispatch(self, delay_ms: int) -> None:
        self._dispatch_timer.start(max(0, delay_ms))

    def _dispatch_next_transcript(self) -> None:
        if self._turn_running() or not self._pending_transcripts:
            return
        message, trace_id = self._pending_transcripts.popleft()
        self._transcript_queue_full_notified = False
        self._start_message_turn(message, trace_id)

    def _clear_pending_transcripts(self) -> None:
        self._dispatch_timer.stop()
        self._pending_transcripts.clear()
        self._transcript_queue_full_notified = False

    def _handle_status(self, status: str) -> None:
        mapping = {
            "listening": ("main.listening", "listening"),
            "transcribing": ("main.transcribing", "thinking"),
            "loading_model": ("main.loading_model", "thinking"),
            "empty": ("main.empty_voice", "idle"),
            "audio_dropped": ("main.voice_audio_dropped", "error"),
            "idle": ("common.ready", "idle"),
        }
        key, kind = mapping.get(status, ("common.ready", "idle"))
        self._text = self._translator().t(key)
        self._set_status(self._text, kind)
        if status == "audio_dropped" and not self._audio_drop_notified:
            self._audio_drop_notified = True
            self._show_toast(
                "error",
                self._translator().t("main.voice.input"),
                self._text,
            )
        elif status == "idle":
            self._audio_drop_notified = False
        self._emit_ui_changed()

    def _notify_transcript_queue_full(self) -> None:
        self._text = self._translator().t("main.voice_queue_full")
        self._set_status(self._text, "error")
        if not self._transcript_queue_full_notified:
            self._transcript_queue_full_notified = True
            self._show_toast(
                "error",
                self._translator().t("main.voice.input"),
                self._text,
            )
        self._emit_ui_changed()

    def _handle_error(self, message: str) -> None:
        self._text = message
        self._set_status(message, "error")
        self._show_toast(
            "error",
            self._translator().t("main.voice.input"),
            message,
        )

    def _clear_thread(self, thread: VoiceInputThread) -> None:
        if self._thread is not thread:
            return
        self._thread = None
        self._active = False
        self._input_suppressed = False
        self._runtime.return_avatar_idle()
        self._set_status(self._translator().t("main.voice_closed"), "idle")
        self._emit_ui_changed()
