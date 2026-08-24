from __future__ import annotations

from copy import deepcopy

from PySide6.QtCore import Property, QObject, Signal, Slot

from lumina_lite.companion.runtime_contracts import RuntimeConfigPort
from lumina_lite.desktop.config_mutation_queue import ConfigMutationOutcome
from lumina_lite.desktop.qml_configuration_bridge import QmlConfigurationBridge
from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
from lumina_lite.desktop.settings_controller import DesktopSettingsController


class QmlSetupBridge(QObject):
    """QML boundary for first-run diagnostics and setup completion."""

    changed = Signal()
    setupCompletionFinished = Signal(bool, str)

    def __init__(
        self,
        *,
        runtime: RuntimeConfigPort,
        system: QmlSystemBridge,
        controller: DesktopSettingsController,
        configuration: QmlConfigurationBridge,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._system = system
        self._controller = controller
        self._configuration = configuration
        self._diagnostic_snapshot: dict[str, object] | None = None

    @Property(bool, notify=changed)
    def required(self) -> bool:
        return not bool(self._runtime.config.app.setup_completed)

    @Slot(result="QVariantMap")
    def diagnosticSnapshot(self) -> dict[str, object]:
        self._refresh_snapshot()
        return deepcopy(self._snapshot())

    @Property(bool, notify=changed)
    def taskModeReady(self) -> bool:
        return bool(self._snapshot().get("ready"))

    @Property(str, notify=changed)
    def taskModeRemediation(self) -> str:
        raw_missing = self._snapshot().get("missing_checks")
        missing = raw_missing if isinstance(raw_missing, list) else []
        if "chat" in missing or "chat_verification" in missing:
            return "connections"
        if missing:
            return "agent"
        return ""

    @Slot(result=bool)
    def complete(self) -> bool:
        if self._configuration.contains("setup-complete"):
            return False
        self._configuration.enqueue(
            "setup-complete",
            lambda: self._controller.save(
                {"app": {"setup_completed": True}}
            ),
            self._finish_completion,
        )
        return True

    def notify_options_changed(self) -> None:
        self._diagnostic_snapshot = None
        self.changed.emit()

    def handle_config_changed(self, sections: set[str]) -> None:
        if sections:
            self._diagnostic_snapshot = None
            self.changed.emit()

    def _snapshot(self) -> dict[str, object]:
        if self._diagnostic_snapshot is None:
            self._refresh_snapshot()
        return self._diagnostic_snapshot or {}

    def _refresh_snapshot(self) -> None:
        self._diagnostic_snapshot = self._controller.setup_diagnostic_snapshot()

    def _finish_completion(self, outcome: ConfigMutationOutcome) -> None:
        result = self._configuration.apply_settings_outcome(
            outcome,
            title=self._system.i18n.t("setup.title"),
        )
        self.setupCompletionFinished.emit(result is not None, outcome.error)
