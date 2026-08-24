from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import Property, QObject, QTimer, Signal

from lumina_lite.companion.runtime_contracts import ConfigurationRuntimePort
from lumina_lite.desktop.config_mutation_queue import (
    ConfigMutationOutcome,
    ConfigMutationQueue,
)
from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
from lumina_lite.desktop.settings_controller import SettingsSaveResult
from lumina_lite.desktop.task_runner import DesktopTaskRunner, DesktopWorkLane
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport

logger = logging.getLogger("lumina_lite.desktop.configuration_bridge")


class QmlConfigurationBridge(QObject):
    """Serializes every persisted configuration mutation for all QML domains."""

    changed = Signal()

    def __init__(
        self,
        *,
        runtime: ConfigurationRuntimePort,
        system: QmlSystemBridge,
        task_runner: DesktopTaskRunner,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._system = system
        self._deferred_notified = False
        self._resume_timer = QTimer(self)
        self._resume_timer.setInterval(250)
        self._resume_timer.timeout.connect(self._resume)
        self._queue = ConfigMutationQueue(
            start_task=lambda token, work, complete: task_runner.start(
                token,
                work,
                complete,
                lane=DesktopWorkLane.CONFIG,
            ),
            busy_changed=self._handle_busy_changed,
            idle_ready=self._runtime_config_idle,
            deferred_changed=self._handle_deferred_changed,
        )

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return self._queue.busy

    @Property(bool, notify=changed)
    def deferred(self) -> bool:
        return self._queue.deferred

    def contains(self, key: str) -> bool:
        return self._queue.contains(key)

    def enqueue(
        self,
        key: str,
        work: Callable[[], object],
        complete: Callable[[ConfigMutationOutcome], None],
        *,
        replace_pending: bool = False,
    ) -> bool:
        return self._queue.enqueue(
            key,
            work,
            complete,
            replace_pending=replace_pending,
        )

    def apply_settings_outcome(
        self,
        outcome: ConfigMutationOutcome,
        *,
        title: str,
    ) -> SettingsSaveResult | None:
        if not outcome.ok or not isinstance(outcome.value, SettingsSaveResult):
            message = outcome.error or "Configuration save returned an invalid result."
            logger.error(
                "CONFIGURATION MUTATION FAILED | exception_type=%s | error=%s",
                outcome.exception_type or "invalid_result",
                message,
            )
            self._system.show_toast("error", title, message)
            return None
        result = outcome.value
        return result

    def request_shutdown(self) -> None:
        self._queue.request_shutdown()

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        del deadline
        self._queue.resume()
        return ShutdownReport(("configuration-mutations",) if self._queue.busy else ())

    def _runtime_config_idle(self) -> bool:
        try:
            status = self._runtime.config_mutation_status()
        except Exception:
            logger.exception("CONFIGURATION MUTATION STATUS PROBE FAILED")
            return False
        return not bool(status.get("blocked"))

    def _resume(self) -> None:
        self._queue.resume()

    def _handle_busy_changed(self, busy: bool) -> None:
        if not busy:
            self._deferred_notified = False
            self._resume_timer.stop()
        self.changed.emit()

    def _handle_deferred_changed(self, deferred: bool) -> None:
        if deferred:
            self._resume_timer.start()
            if not self._deferred_notified:
                self._deferred_notified = True
                self._system.show_toast(
                    "info",
                    self._system.i18n.t("settings.changes_deferred.title"),
                    self._system.i18n.t("settings.changes_deferred.detail"),
                )
        else:
            self._resume_timer.stop()
        self.changed.emit()
