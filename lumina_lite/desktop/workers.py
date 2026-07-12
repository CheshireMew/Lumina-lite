from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThread, Signal, Slot

from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.config.connection_test import ConnectionTestResult, test_openai_chat_connection
from lumina_lite.desktop import attachments
from lumina_lite.providers.stt.audio_capture import MicrophoneCapture
from lumina_lite.observability import new_trace_id, observability_scope


logger = logging.getLogger("lumina_lite.desktop.workers")


class TurnThread(QThread):
    completed = Signal()

    def __init__(
        self,
        *,
        runtime: CompanionRuntime,
        text: str,
        parent_trace_id: str = "",
    ) -> None:
        super().__init__()
        self._runtime = runtime
        self._text = text
        self._parent_trace_id = parent_trace_id
        self._cancellation_token = runtime.turn_cancellation_token()

    def run(self) -> None:
        try:
            self._runtime.submit_user_text(
                self._text,
                cancellation_token=self._cancellation_token,
                parent_trace_id=self._parent_trace_id,
            )
        finally:
            self.completed.emit()


class AgentCapabilityThread(QThread):
    snapshot_ready = Signal(int, str, object)

    def __init__(self, *, runtime: CompanionRuntime, generation: int, engine: str) -> None:
        super().__init__()
        self._runtime = runtime
        self._generation = generation
        self._engine = engine

    def run(self) -> None:
        try:
            snapshot = self._runtime.capability_snapshot()
        except Exception:
            logger.exception("AGENT CAPABILITY SNAPSHOT FAILED | engine=%s", self._engine)
            snapshot = {}
        self.snapshot_ready.emit(self._generation, self._engine, snapshot)


class AttachmentStagingThread(QThread):
    def __init__(
        self,
        *,
        files: list[str],
        workspace_root: Path,
        generation: int,
    ) -> None:
        super().__init__()
        self.files = list(files)
        self.workspace_root = workspace_root
        self.generation = generation
        self.rel_paths: list[str] = []
        self.error = ""
        self.cancelled = False
        self._stop_requested = threading.Event()

    def requestInterruption(self) -> None:
        self._stop_requested.set()
        super().requestInterruption()

    def stop_requested(self) -> bool:
        return self._stop_requested.is_set() or super().isInterruptionRequested()

    def run(self) -> None:
        try:
            self.rel_paths = attachments.copy_files_to_uploads(
                self.files,
                workspace_root=self.workspace_root,
                should_stop=self.stop_requested,
            )
        except attachments.AttachmentStagingCancelled:
            self.cancelled = True
        except Exception as exc:
            logger.exception(
                "ATTACHMENT STAGING FAILED | generation=%s | files=%s",
                self.generation,
                self.files,
            )
            self.error = str(exc)


class VoiceInputThread(QThread):
    transcript_ready = Signal(str, str)
    status_changed = Signal(str)
    error_text = Signal(str)

    def __init__(self, *, runtime: CompanionRuntime) -> None:
        super().__init__()
        self._runtime = runtime
        self._cancellation_token = runtime.stt_cancellation_token()
        self._audio_queue: queue.Queue[object] = queue.Queue()
        self._capture: MicrophoneCapture | None = None
        self._input_suppressed = threading.Event()
        self._stop_requested = threading.Event()

    def requestInterruption(self) -> None:
        self._stop_requested.set()
        super().requestInterruption()

    def stop_requested(self) -> bool:
        return self._stop_requested.is_set() or super().isInterruptionRequested()

    def set_input_suppressed(self, suppressed: bool) -> None:
        if suppressed:
            self._input_suppressed.set()
        else:
            self._input_suppressed.clear()
        if self._capture is not None:
            self._capture.set_suspended(suppressed)

    def run(self) -> None:
        if self.stop_requested():
            return
        if not self._runtime.stt_available():
            self.error_text.emit(
                self._runtime.stt_unavailable_reason() or "STT provider is unavailable."
            )
            return
        if self.stop_requested():
            return
        session_started = False
        try:
            self._runtime.start_stt_session(self._cancellation_token)
            session_started = True
            if self.stop_requested():
                return
            self._capture = MicrophoneCapture(
                config=self._runtime.config.audio,
                on_speech_start=lambda: self.status_changed.emit("listening"),
                on_speech_end=self._audio_queue.put,
                on_status=self.status_changed.emit,
            )
            self._capture.set_suspended(self._input_suppressed.is_set())
            self._capture.start()
            while not self.stop_requested():
                try:
                    audio_data = self._audio_queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if self.stop_requested() or self._input_suppressed.is_set():
                    continue
                try:
                    self.status_changed.emit(
                        "transcribing" if self._runtime.stt_model_ready() else "loading_model"
                    )
                    text = self._runtime.transcribe_user_audio(audio_data)
                except Exception as exc:
                    if not self.stop_requested():
                        logger.exception("VOICE TRANSCRIPTION FAILED")
                        self.error_text.emit(str(exc))
                        self.status_changed.emit("idle")
                    continue
                if text:
                    self.transcript_ready.emit(text, self._runtime.stt_trace_id())
                else:
                    self.status_changed.emit("empty")
                self.status_changed.emit("idle")
        except InterruptedError:
            pass
        except Exception as exc:
            if not self.stop_requested():
                logger.exception("VOICE INPUT SESSION FAILED")
                self.error_text.emit(str(exc))
        finally:
            if self._capture is not None:
                self._capture.stop()
                self._capture = None
            if session_started:
                self._runtime.finish_stt_session()


class WorkSignals(QObject):
    completed = Signal(str, object, str)


class WorkTask(QRunnable):
    def __init__(self, token: str, work: Callable[[], object]) -> None:
        super().__init__()
        self.token = token
        self._work = work
        self._trace_id = new_trace_id("trace_work")
        self.signals = WorkSignals()

    @Slot()
    def run(self) -> None:
        with observability_scope(trace_id=self._trace_id, operation=f"work:{self.token}"):
            try:
                result = self._work()
                error = ""
            except Exception as exc:
                logger.exception("BACKGROUND WORK TASK FAILED | token=%s", self.token)
                result = None
                error = str(exc)
        self.signals.completed.emit(self.token, result, error)


def connection_test_work(*, endpoint: str, api_key: str, model: str) -> Callable[[], ConnectionTestResult]:
    return lambda: test_openai_chat_connection(
        endpoint=endpoint,
        api_key=api_key,
        model=model,
    )
