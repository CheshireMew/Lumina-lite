from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QObject, QRunnable, QThread, Signal, Slot

from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.config.ai_connections import ResolvedChatConnection
from lumina_lite.config.connection_test import ConnectionTestResult, test_openai_chat_connection
from lumina_lite.config.models import AppConfig
from lumina_lite.desktop import attachments
from lumina_lite.observability import new_trace_id, observability_scope
from lumina_lite.providers.stt.audio_capture import MicrophoneCapture

logger = logging.getLogger("lumina_lite.desktop.workers")
VOICE_AUDIO_QUEUE_MAX_SEGMENTS = 2


class VoiceWorkerRuntime(Protocol):
    @property
    def config(self) -> AppConfig:
        ...

    def stt_cancellation_token(self) -> int:
        ...

    def stt_available(self) -> bool:
        ...

    def stt_unavailable_reason(self) -> str:
        ...

    def start_stt_session(self, cancellation_token: int) -> None:
        ...

    def stt_model_ready(self) -> bool:
        ...

    def transcribe_user_audio(self, audio_data: object) -> str:
        ...

    def stt_trace_id(self) -> str:
        ...

    def finish_stt_session(self) -> None:
        ...


class TurnThread(QThread):
    completed = Signal(int, str, str)

    def __init__(
        self,
        *,
        runtime: CompanionRuntime,
        text: str,
        parent_trace_id: str = "",
        generation: int,
        submission_id: str,
    ) -> None:
        super().__init__()
        self._runtime = runtime
        self._text = text
        self._parent_trace_id = parent_trace_id
        self._generation = generation
        self._submission_id = submission_id
        self._cancellation_token = runtime.turn_cancellation_token()

    def run(self) -> None:
        error = ""
        try:
            self._runtime.submit_user_text(
                self._text,
                cancellation_token=self._cancellation_token,
                parent_trace_id=self._parent_trace_id,
                submission_id=self._submission_id,
            )
        except Exception as exc:
            logger.exception(
                "FOREGROUND TURN WORKER RETURNED WITHOUT A TERMINAL EVENT | "
                "generation=%s submission_id=%s",
                self._generation,
                self._submission_id,
            )
            error = (
                f"{type(exc).__name__}: "
                f"{str(exc).strip() or type(exc).__name__}"
            )
        finally:
            self.completed.emit(
                self._generation,
                self._submission_id,
                error,
            )


class AgentCapabilityThread(QThread):
    snapshot_ready = Signal(int, str, object)

    def __init__(self, *, runtime: CompanionRuntime, generation: int, engine: str) -> None:
        super().__init__()
        self._runtime = runtime
        self._generation = generation
        self._engine = engine

    def run(self) -> None:
        if self.isInterruptionRequested():
            return
        try:
            snapshot = self._runtime.capability_snapshot()
        except Exception:
            logger.exception("AGENT CAPABILITY SNAPSHOT FAILED | engine=%s", self._engine)
            snapshot = {}
        if self.isInterruptionRequested():
            return
        self.snapshot_ready.emit(self._generation, self._engine, snapshot)


class _InterruptibleThread(QThread):
    def __init__(self) -> None:
        super().__init__()
        self._stop_requested = threading.Event()

    def requestInterruption(self) -> None:
        self._stop_requested.set()
        super().requestInterruption()

    def stop_requested(self) -> bool:
        return self._stop_requested.is_set() or super().isInterruptionRequested()


class AttachmentStagingThread(_InterruptibleThread):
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
        self.error_code = ""
        self.error_details: dict[str, object] = {}
        self.cancelled = False

    def run(self) -> None:
        try:
            self.rel_paths = attachments.copy_files_to_uploads(
                self.files,
                workspace_root=self.workspace_root,
                should_stop=self.stop_requested,
            )
        except attachments.AttachmentStagingCancelled as exc:
            self.cancelled = True
            self.error_details = {
                "recovery_paths": list(exc.recovery_paths),
                "cleanup_failures": list(exc.cleanup_failures),
            }
            if exc.cleanup_failures:
                self.error = "cancelled_cleanup_incomplete"
                self.error_code = "cancelled_cleanup_incomplete"
        except attachments.AttachmentStagingError as exc:
            self.error = exc.reason_code
            self.error_code = exc.reason_code
            self.error_details = dict(exc.details)
        except Exception as exc:
            logger.exception(
                "ATTACHMENT STAGING FAILED | generation=%s | files=%s",
                self.generation,
                self.files,
            )
            self.error = str(exc)
            self.error_code = "copy_failed"


class VoiceInputThread(_InterruptibleThread):
    transcript_ready = Signal(str, str)
    status_changed = Signal(str)
    error_text = Signal(str)

    def __init__(self, *, runtime: VoiceWorkerRuntime) -> None:
        super().__init__()
        self._runtime = runtime
        self._cancellation_token = runtime.stt_cancellation_token()
        self._audio_queue: queue.Queue[object] = queue.Queue(
            maxsize=VOICE_AUDIO_QUEUE_MAX_SEGMENTS
        )
        self._capture: MicrophoneCapture | None = None
        self._input_suppressed = threading.Event()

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
                on_speech_end=self._queue_audio_segment,
                on_status=self.status_changed.emit,
            )
            self._capture.set_suspended(self._input_suppressed.is_set())
            self._capture.start()
            while not self.stop_requested():
                try:
                    audio_data = self._audio_queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                try:
                    if (
                        self.stop_requested()
                        or self._input_suppressed.is_set()
                    ):
                        continue
                    try:
                        self.status_changed.emit(
                            "transcribing"
                            if self._runtime.stt_model_ready()
                            else "loading_model"
                        )
                        text = self._runtime.transcribe_user_audio(audio_data)
                    except Exception as exc:
                        if not self.stop_requested():
                            logger.exception("VOICE TRANSCRIPTION FAILED")
                            self.error_text.emit(str(exc))
                            self.status_changed.emit("idle")
                        continue
                    if text:
                        self.transcript_ready.emit(
                            text,
                            self._runtime.stt_trace_id(),
                        )
                    else:
                        self.status_changed.emit("empty")
                    self.status_changed.emit("idle")
                finally:
                    self._audio_queue.task_done()
        except InterruptedError:
            pass
        except Exception as exc:
            if not self.stop_requested():
                logger.exception("VOICE INPUT SESSION FAILED")
                self.error_text.emit(str(exc))
        finally:
            try:
                if self._capture is not None:
                    try:
                        self._capture.stop()
                    except Exception as exc:
                        logger.exception("VOICE INPUT CAPTURE SHUTDOWN FAILED")
                        if not self.stop_requested():
                            self.error_text.emit(str(exc))
                    finally:
                        self._capture = None
            finally:
                try:
                    self._drain_audio_queue()
                finally:
                    if session_started:
                        try:
                            self._runtime.finish_stt_session()
                        except Exception:
                            logger.exception(
                                "VOICE INPUT SESSION FINALIZATION FAILED"
                            )

    def _queue_audio_segment(self, audio_data: object) -> None:
        if self.stop_requested() or self._input_suppressed.is_set():
            return
        try:
            self._audio_queue.put_nowait(audio_data)
        except queue.Full:
            self.status_changed.emit("audio_dropped")

    def _drain_audio_queue(self) -> None:
        while True:
            try:
                self._audio_queue.get_nowait()
            except queue.Empty:
                return
            else:
                self._audio_queue.task_done()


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
        try:
            self.signals.completed.emit(self.token, result, error)
        except RuntimeError:
            # The owning bridge may already be gone after a bounded shutdown wait.
            return


def connection_test_work(
    connection: ResolvedChatConnection,
) -> Callable[[], ConnectionTestResult]:
    return lambda: test_openai_chat_connection(connection=connection)
