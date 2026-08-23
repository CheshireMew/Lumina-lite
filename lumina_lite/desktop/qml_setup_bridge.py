from __future__ import annotations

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

    @Property(bool, notify=changed)
    def required(self) -> bool:
        return not bool(self._runtime.config.app.setup_completed)

    @Slot(result="QVariantMap")
    def diagnosticSnapshot(self) -> dict[str, object]:
        return self._controller.setup_diagnostic_snapshot()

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
        self.changed.emit()

    def handle_config_changed(self, sections: set[str]) -> None:
        if sections:
            self.changed.emit()

    def _finish_completion(self, outcome: ConfigMutationOutcome) -> None:
        result = self._configuration.apply_settings_outcome(
            outcome,
            title=self._system.i18n.t("setup.title"),
        )
        self.setupCompletionFinished.emit(result is not None, outcome.error)
