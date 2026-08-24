from __future__ import annotations

import logging
import threading

from PySide6.QtCore import Property, QObject, Signal, Slot

from lumina_lite.companion.runtime_contracts import SpeechRuntimePort
from lumina_lite.contracts.speech import ModelPreparationStatus
from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
from lumina_lite.desktop.task_runner import DesktopTaskRunner, DesktopWorkLane

logger = logging.getLogger("lumina_lite.desktop.speech_bridge")
SPEECH_MODEL_TASK = "speech-model-preparation"


class QmlSpeechBridge(QObject):
    """QML boundary for optional speech-model lifecycle."""

    changed = Signal()
    progressReceived = Signal(object)

    def __init__(
        self,
        *,
        runtime: SpeechRuntimePort,
        system: QmlSystemBridge,
        task_runner: DesktopTaskRunner,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._system = system
        self._task_runner = task_runner
        self._status = ModelPreparationStatus()
        self._preparing = False
        self._cancel_requested = threading.Event()
        self.progressReceived.connect(self._accept_progress)

    @Property("QVariantMap", notify=changed)  # type: ignore[arg-type]
    def status(self) -> dict[str, object]:
        return self._status_snapshot()

    @Slot(result="QVariantMap")
    def refreshStatus(self) -> dict[str, object]:
        if not self._preparing:
            try:
                self._status = self._runtime.stt_model_preparation_status()
            except Exception as exc:
                logger.exception("SPEECH MODEL STATUS FAILED")
                self._status = ModelPreparationStatus(
                    phase="error",
                    message=self._system.i18n.t(
                        "settings.speech_model.status_error"
                    ),
                    error=str(exc),
                )
        self.changed.emit()
        return self._status_snapshot()

    @Slot(result=bool)
    def prepare(self) -> bool:
        if (
            self._runtime.config.providers.stt != "sensevoice"
            or self._preparing
            or self._task_runner.is_running(SPEECH_MODEL_TASK)
        ):
            return False
        current = self.refreshStatus()
        if bool(current.get("ready")):
            return False
        self._cancel_requested.clear()
        self._preparing = True
        self._status = ModelPreparationStatus(
            phase="starting",
            downloaded_bytes=self._status.downloaded_bytes,
            total_bytes=self._status.total_bytes,
            message=self._system.i18n.t("settings.speech_model.starting"),
            resumable=self._status.resumable,
        )
        self.changed.emit()
        self._task_runner.start(
            SPEECH_MODEL_TASK,
            self._prepare_model,
            self._finish_preparation,
            lane=DesktopWorkLane.IO,
            cancel=self._runtime.cancel_stt_model_preparation,
            failed=lambda _error: self._finish_preparation(None),
        )
        return True

    @Slot(result=bool)
    def cancelPreparation(self) -> bool:
        if not self._preparing:
            return False
        self._cancel_requested.set()
        try:
            self._runtime.cancel_stt_model_preparation()
        except Exception:
            logger.exception("SPEECH MODEL CANCELLATION FAILED")
        status = self._status
        self._status = ModelPreparationStatus(
            phase="cancelling",
            downloaded_bytes=status.downloaded_bytes,
            total_bytes=status.total_bytes,
            message=self._system.i18n.t("settings.speech_model.cancelling"),
            resumable=status.resumable,
        )
        self.changed.emit()
        return True

    def handle_config_changed(self, sections: set[str]) -> None:
        if "providers" in sections:
            self.refreshStatus()

    def request_shutdown(self) -> None:
        if self._preparing:
            self.cancelPreparation()

    def _prepare_model(self) -> ModelPreparationStatus:
        if self._cancel_requested.is_set():
            return ModelPreparationStatus(
                phase="cancelled",
                message=self._system.i18n.t("settings.speech_model.cancelled"),
            )

        def report(status: ModelPreparationStatus) -> None:
            if self._cancel_requested.is_set() and status.active:
                self._runtime.cancel_stt_model_preparation()
            try:
                self.progressReceived.emit(status)
            except RuntimeError:
                pass

        try:
            return self._runtime.prepare_stt_model(on_status=report)
        except Exception as exc:
            logger.exception("SPEECH MODEL PREPARATION FAILED")
            return ModelPreparationStatus(
                phase="error",
                message=self._system.i18n.t("settings.speech_model.failed"),
                error=str(exc),
                resumable=True,
            )

    @Slot(object)
    def _accept_progress(self, status: object) -> None:
        if not self._preparing or not isinstance(status, ModelPreparationStatus):
            return
        self._status = status
        self.changed.emit()

    def _finish_preparation(self, result: object) -> None:
        self._preparing = False
        if isinstance(result, ModelPreparationStatus):
            self._status = result
        else:
            self._status = ModelPreparationStatus(
                phase="error",
                message=self._system.i18n.t("settings.speech_model.failed"),
                error=self._system.i18n.t(
                    "settings.speech_model.invalid_result"
                ),
            )
        self.changed.emit()
        status = self._status
        if status.ready:
            self._system.show_toast(
                "success",
                self._system.i18n.t("settings.speech_model.title"),
                self._system.i18n.t("settings.speech_model.ready"),
            )
        elif status.phase == "error":
            self._system.show_toast(
                "error",
                self._system.i18n.t("settings.speech_model.title"),
                status.error
                or self._system.i18n.t("settings.speech_model.failed"),
            )

    def _status_snapshot(self) -> dict[str, object]:
        status = self._status
        selected = self._runtime.config.providers.stt == "sensevoice"
        total_bytes = status.total_bytes or status.expected_total_bytes
        downloaded_bytes = max(0, status.downloaded_bytes)
        phase = status.phase or "idle"
        active = self._preparing or status.active
        phase_key = (
            phase
            if phase
            in {
                "idle",
                "starting",
                "downloading",
                "verifying",
                "extracting",
                "ready",
                "cancelling",
                "cancelled",
                "error",
                "not_required",
                "unavailable",
            }
            else "error"
        )
        return {
            "selected": selected,
            "phase": phase,
            "phaseText": self._system.i18n.t(
                f"settings.speech_model.phase.{phase_key}"
            ),
            "ready": status.ready,
            "active": active,
            "downloadedBytes": downloaded_bytes,
            "totalBytes": total_bytes,
            "progress": (
                min(1.0, downloaded_bytes / total_bytes) if total_bytes else 0.0
            ),
            "progressText": self._system.i18n.t(
                "settings.speech_model.progress",
                downloaded=_format_megabytes(downloaded_bytes),
                total=_format_megabytes(total_bytes),
            ),
            "error": status.error,
            "reasonCode": status.reason_code,
            "resumable": status.resumable,
            "canDownload": selected and not active and not status.ready,
            "canCancel": active,
        }


def _format_megabytes(size_bytes: int) -> str:
    return f"{max(0, size_bytes) / (1024 * 1024):.1f} MB"
