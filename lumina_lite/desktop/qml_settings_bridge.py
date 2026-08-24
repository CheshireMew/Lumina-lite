from __future__ import annotations

import logging
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot
from PySide6.QtWidgets import QFileDialog

from lumina_lite.companion.runtime_contracts import SettingsRuntimePort
from lumina_lite.desktop.config_mutation_queue import ConfigMutationOutcome
from lumina_lite.desktop.qml_configuration_bridge import QmlConfigurationBridge
from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
from lumina_lite.desktop.settings_controller import DesktopSettingsController
from lumina_lite.desktop.task_runner import DesktopTaskRunner, DesktopWorkLane

logger = logging.getLogger("lumina_lite.desktop.settings_bridge")


class QmlSettingsBridge(QObject):
    """QML boundary for personal preferences and role customization only."""

    changed = Signal()
    optionsChanged = Signal()
    settingsSaved = Signal(str)
    settingsSaveFailed = Signal(str)
    draftChanged = Signal()
    roleTendencyOperationFinished = Signal(str, str, bool, str)

    def __init__(
        self,
        *,
        runtime: SettingsRuntimePort,
        system: QmlSystemBridge,
        task_runner: DesktopTaskRunner,
        controller: DesktopSettingsController,
        configuration: QmlConfigurationBridge,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._system = system
        self._task_runner = task_runner
        self._controller = controller
        self._configuration = configuration
        self._shutdown_requested = False
        self._draft_payload: dict[str, object] | None = None
        self._draft_revision = 0
        self._saved_revision = 0
        self._enqueued_revision = 0
        self._draft_timer = QTimer(self)
        self._draft_timer.setSingleShot(True)
        self._draft_timer.setInterval(450)
        self._draft_timer.timeout.connect(self.flush_pending_draft)
        self._pending_role_axes: dict[str, object] | None = None
        self._role_tendency_operations_active = 0

    @Property(bool, notify=changed)
    def roleTendencyBusy(self) -> bool:
        return self._role_tendency_operations_active > 0

    @Property(bool, notify=draftChanged)
    def draftDirty(self) -> bool:
        return self._draft_revision > self._saved_revision

    @Property(bool, notify=draftChanged)
    def draftSavePending(self) -> bool:
        return self._configuration.contains("settings")

    @Slot(result="QVariantMap")
    def settingsSnapshot(self) -> dict[str, object]:
        return self._controller.settings_snapshot()

    @Slot("QVariantMap", result=bool)
    def saveSettings(self, values: dict[str, object]) -> bool:
        return self.stageSettings(values, True)

    @Slot("QVariantMap", bool, result=bool)
    def stageSettings(self, values: dict[str, object], immediate: bool = False) -> bool:
        if self._shutdown_requested:
            return False
        self._draft_payload = dict(values)
        self._draft_revision += 1
        self.draftChanged.emit()
        if immediate:
            self._draft_timer.stop()
            return self.flush_pending_draft()
        self._draft_timer.start()
        return True

    @Slot(result=bool)
    def flushPendingDraft(self) -> bool:
        return self.flush_pending_draft()

    def flush_pending_draft(self) -> bool:
        if self._draft_payload is None or self._draft_revision <= self._saved_revision:
            return True
        payload = dict(self._draft_payload)
        revision = self._draft_revision
        if revision <= self._enqueued_revision:
            return True
        accepted = self._configuration.enqueue(
            "settings",
            lambda: self._controller.save(payload),
            lambda outcome: self._finish_settings_save(revision, outcome),
            replace_pending=True,
        )
        if accepted:
            self._enqueued_revision = max(self._enqueued_revision, revision)
        self.draftChanged.emit()
        return accepted

    @Slot("QVariantMap", result=bool)
    def saveRoleAxes(self, values: dict[str, object]) -> bool:
        normalized = dict(values)
        if self._task_runner.is_running("role-axes-save"):
            self._pending_role_axes = normalized
            return True
        self._pending_role_axes = None
        self._start_role_axes_save(normalized)
        return True

    def _start_role_axes_save(self, values: dict[str, object]) -> None:
        if self._shutdown_requested:
            return
        self._task_runner.start(
            "role-axes-save",
            lambda: self._runtime.set_manual_character_axes(values),
            self._role_axes_saved,
            lane=DesktopWorkLane.IO,
        )

    def _role_axes_saved(self, _result: object) -> None:
        if self._shutdown_requested:
            self._pending_role_axes = None
            return
        self.optionsChanged.emit()
        pending = self._pending_role_axes
        self._pending_role_axes = None
        if pending is not None:
            QTimer.singleShot(
                0,
                lambda values=pending: self._start_role_axes_save(values),
            )

    @Slot(str, str, result=bool)
    def saveRoleTendency(self, tendency_id: str, content: str) -> bool:
        return self._start_role_tendency_operation(
            "update" if tendency_id.strip() else "create",
            tendency_id=tendency_id,
            content=content,
        )

    @Slot(str, result=bool)
    def confirmRoleTendency(self, content: str) -> bool:
        return self._start_role_tendency_operation(
            "confirm",
            tendency_id="",
            content=content,
        )

    @Slot(str, result=bool)
    def archiveRoleTendency(self, tendency_id: str) -> bool:
        return self._start_role_tendency_operation(
            "archive",
            tendency_id=tendency_id,
            content="",
        )

    def _start_role_tendency_operation(
        self,
        action: str,
        *,
        tendency_id: str,
        content: str,
    ) -> bool:
        normalized_id = tendency_id.strip()
        normalized_content = content.strip()
        if (
            self._shutdown_requested
            or self._role_tendency_operations_active
            or (action in {"create", "update", "confirm"} and not normalized_content)
            or (action in {"update", "archive"} and not normalized_id)
        ):
            return False
        token = f"role-tendency:{action}:{uuid4().hex}"
        self._role_tendency_operations_active += 1
        self.changed.emit()

        def work() -> dict[str, object]:
            try:
                if action == "archive":
                    archived = self._runtime.archive_manual_role_tendency(
                        normalized_id
                    )
                    if not archived:
                        raise ValueError("manual_tendency_not_found")
                    result: object = archived
                else:
                    result = self._runtime.save_manual_role_tendency(
                        normalized_content,
                        tendency_id=(
                            normalized_id if action == "update" else ""
                        ),
                    )
                return {"ok": True, "result": result}
            except Exception as exc:
                logger.exception(
                    "ROLE TENDENCY OPERATION FAILED | action=%s tendency_id=%s",
                    action,
                    normalized_id or "new",
                )
                return {
                    "ok": False,
                    "error": str(exc).strip() or type(exc).__name__,
                }

        try:
            self._task_runner.start(
                token,
                work,
                lambda result: self._finish_role_tendency_operation(
                    action,
                    normalized_id,
                    result,
                ),
                lane=DesktopWorkLane.IO,
            )
        except Exception:
            self._role_tendency_operations_active -= 1
            self.changed.emit()
            raise
        return True

    def _finish_role_tendency_operation(
        self,
        action: str,
        tendency_id: str,
        result: object,
    ) -> None:
        self._role_tendency_operations_active = max(
            0,
            self._role_tendency_operations_active - 1,
        )
        self.changed.emit()
        payload = result if isinstance(result, dict) else {}
        ok = bool(payload.get("ok"))
        error = str(payload.get("error") or "")
        if ok:
            self.optionsChanged.emit()
        else:
            message = self._system.i18n.t(
                "settings.personality.operation_failed"
            )
            if error:
                message = f"{message} ({error})"
            self._system.show_toast(
                "error",
                self._system.i18n.t("common.error"),
                message,
            )
        self.roleTendencyOperationFinished.emit(
            action,
            tendency_id,
            ok,
            error,
        )

    @Slot(result=bool)
    def resetAutomaticRoleGrowth(self) -> bool:
        if self._task_runner.is_running("role-growth-reset"):
            return False
        self._task_runner.start(
            "role-growth-reset",
            self._runtime.reset_automatic_role_growth,
            lambda _result: self.optionsChanged.emit(),
            lane=DesktopWorkLane.IO,
        )
        return True

    @Slot(str, result=str)
    def chooseBackgroundImage(self, current_path: str = "") -> str:
        current = Path(current_path.strip()) if current_path.strip() else None
        initial = str(
            current.parent if current and current.parent.is_dir() else Path.home()
        )
        selected, _filter = QFileDialog.getOpenFileName(
            None,
            self._system.i18n.t("settings.choose_background"),
            initial,
            "Images (*.png *.jpg *.jpeg *.webp *.bmp);;All files (*)",
        )
        return str(Path(selected).resolve()) if selected else ""

    @Slot(str, result=str)
    def chooseWorkspaceFolder(self, current_path: str = "") -> str:
        current = Path(current_path.strip()) if current_path.strip() else None
        initial = str(current if current and current.is_dir() else Path.cwd())
        selected = QFileDialog.getExistingDirectory(
            None,
            self._system.i18n.t("settings.choose_workspace"),
            initial,
        )
        return str(Path(selected).resolve()) if selected else ""

    def notify_options_changed(self) -> None:
        self.optionsChanged.emit()

    def handle_config_changed(self, sections: set[str]) -> None:
        if sections:
            self.changed.emit()

    def request_shutdown(self) -> None:
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        self._draft_timer.stop()
        self._pending_role_axes = None

    def _finish_settings_save(
        self,
        revision: int,
        outcome: ConfigMutationOutcome,
    ) -> None:
        result = self._configuration.apply_settings_outcome(
            outcome,
            title=self._system.i18n.t("settings.title"),
        )
        if result is None:
            if revision >= self._enqueued_revision:
                self._enqueued_revision = self._saved_revision
            self.settingsSaveFailed.emit(outcome.error)
            self.draftChanged.emit()
            return
        self._saved_revision = max(self._saved_revision, revision)
        if self._draft_revision <= self._saved_revision:
            self._draft_payload = None
        else:
            self._draft_timer.start()
        self.draftChanged.emit()
        self.settingsSaved.emit(result.path)
