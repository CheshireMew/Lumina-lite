from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot
from PySide6.QtWidgets import QFileDialog

from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.config.ai_connections import resolve_chat_connection
from lumina_lite.config.connection_test import (
    ConnectionTestResult,
    chat_connection_fingerprint,
)
from lumina_lite.config.models import AiSection
from lumina_lite.desktop.config_mutation_queue import (
    ConfigMutationOutcome,
    ConfigMutationQueue,
)
from lumina_lite.desktop.connection_service import model_profile_from_editor_fields
from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
from lumina_lite.desktop.settings_controller import (
    DesktopSettingsController,
    SettingsSaveResult,
)
from lumina_lite.desktop.task_runner import DesktopTaskRunner
from lumina_lite.desktop.workers import connection_test_work
from lumina_lite.providers.stt.sensevoice import ModelPreparationStatus

logger = logging.getLogger("lumina_lite.desktop.settings_bridge")
SPEECH_MODEL_TASK = "speech-model-preparation"
AGENT_ACCOUNT_LOGIN_TASK = "agent-account-login"
SENSEVOICE_DOWNLOAD_ESTIMATE_BYTES = 158 * 1024 * 1024


class QmlSettingsBridge(QObject):
    changed = Signal()
    configMutationChanged = Signal()
    connectionTestBusyChanged = Signal()
    optionsChanged = Signal()
    connectionTestFinished = Signal(bool, str)
    cliInstallFinished = Signal(str, bool, str)
    settingsSaved = Signal(str)
    settingsSaveFailed = Signal(str)
    providerSaveFinished = Signal(str, int, str, bool, str, str)
    providerDeleteFinished = Signal(bool, str, str)
    routingSaveFinished = Signal(bool, str)
    setupCompletionFinished = Signal(bool, str)
    speechModelChanged = Signal()
    speechModelProgressReceived = Signal(object)
    agentAccountChanged = Signal()
    agentAccountProgressReceived = Signal(object)
    roleTendencyOperationFinished = Signal(str, str, bool, str)

    def __init__(
        self,
        *,
        runtime: CompanionRuntime,
        system: QmlSystemBridge,
        task_runner: DesktopTaskRunner,
        apply_config_changed: Callable[[set[str]], None],
        refresh_capabilities: Callable[[], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._system = system
        self._task_runner = task_runner
        self._apply_config_changed = apply_config_changed
        self._refresh_capabilities = refresh_capabilities
        self._shutdown_requested = False
        self._config_deferred_notified = False
        self._config_resume_timer = QTimer(self)
        self._config_resume_timer.setInterval(250)
        self._config_resume_timer.timeout.connect(self._config_mutations_resume)
        self._config_mutations = ConfigMutationQueue(
            start_task=task_runner.start,
            busy_changed=self._handle_config_busy_changed,
            idle_ready=self._runtime_config_idle,
            deferred_changed=self._handle_config_deferred_changed,
        )
        self._pending_role_axes: dict[str, object] | None = None
        self._role_tendency_operations_active = 0
        self._connection_tests_active = 0
        self._speech_model_status = ModelPreparationStatus()
        self._speech_model_preparing = False
        self._speech_model_cancel_requested = threading.Event()
        self._agent_account_login_active = False
        self._agent_account_cancel_requested = threading.Event()
        self._cli_install_cancel_requested = threading.Event()
        self.speechModelProgressReceived.connect(self._accept_speech_model_progress)
        self.agentAccountProgressReceived.connect(self._accept_agent_account_progress)
        self._system.languageChanged.connect(self.agentAccountChanged.emit)
        self._settings = DesktopSettingsController(
            runtime=runtime,
            translator=lambda: system.i18n,
            start_task=task_runner.start,
            is_task_running=task_runner.is_running,
            emit_options_changed=self._emit_options_changed,
        )

    @Property(bool, notify=configMutationChanged)
    def configMutationBusy(self) -> bool:
        return self._config_mutations.busy

    @Property(bool, notify=configMutationChanged)
    def configMutationDeferred(self) -> bool:
        return self._config_mutations.deferred

    @Property(bool, notify=connectionTestBusyChanged)
    def connectionTestBusy(self) -> bool:
        return self._connection_tests_active > 0

    @Property(bool, notify=changed)
    def roleTendencyBusy(self) -> bool:
        return self._role_tendency_operations_active > 0

    @Property(bool, notify=changed)
    def setupWizardRequired(self) -> bool:
        return not bool(self._runtime.config.app.setup_completed)

    @Property("QVariantMap", notify=speechModelChanged)  # type: ignore[arg-type]
    def speechModelStatus(self) -> dict[str, object]:
        return self._speech_model_status_snapshot()

    @Property("QVariantMap", notify=agentAccountChanged)  # type: ignore[arg-type]
    def agentAccountStatus(self) -> dict[str, object]:
        return self._agent_account_status_snapshot()

    def load_catalogs(self) -> None:
        self._settings.load_catalogs()

    @Slot(result="QVariantMap")
    def settingsSnapshot(self) -> dict[str, object]:
        return self._settings.settings_snapshot()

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
        )
        return True

    @Slot(result="QVariantMap")
    def setupDiagnosticSnapshot(self) -> dict[str, object]:
        return self._settings.setup_diagnostic_snapshot()

    @Slot(result=bool)
    def completeSetupWizard(self) -> bool:
        if self._config_mutations.contains("setup-complete"):
            return False
        self._config_mutations.enqueue(
            "setup-complete",
            lambda: self._settings.save({"app": {"setup_completed": True}}),
            self._finish_setup_completion,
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
        initial = str(
            current if current and current.is_dir() else Path.cwd()
        )
        selected = QFileDialog.getExistingDirectory(
            None,
            self._system.i18n.t("settings.choose_workspace"),
            initial,
        )
        return str(Path(selected).resolve()) if selected else ""

    @Slot("QVariantMap", result=bool)
    def saveSettings(self, values: dict[str, object]) -> bool:
        payload = dict(values)
        self._config_mutations.enqueue(
            "settings",
            lambda: self._settings.save(payload),
            self._finish_settings_save,
            replace_pending=True,
        )
        return True

    @Slot(result="QVariantMap")
    def providerSnapshot(self) -> dict[str, object]:
        return self._settings.provider_snapshot()

    @Slot("QVariantMap", result=bool)
    def saveProvider(self, raw_profile: dict[str, object]) -> bool:
        if self._config_mutations.contains("provider-editor"):
            return False
        payload = dict(raw_profile)
        request_id = str(payload.pop("_edit_session_id", "") or uuid4().hex)
        source_profile_id = str(payload.get("profile_id") or "")
        try:
            revision = int(str(payload.pop("_edit_revision", 0)))
        except (TypeError, ValueError):
            revision = 0
        default_name = self._system.i18n.t("connections.unnamed_connection")
        self._config_mutations.enqueue(
            "provider-editor",
            lambda: self._settings.save_provider(
                payload,
                default_name=default_name,
            ),
            lambda outcome: self._finish_provider_save(
                request_id,
                revision,
                source_profile_id,
                outcome,
            ),
        )
        return True

    @Slot(str, result=bool)
    def deleteProvider(self, profile_id: str) -> bool:
        normalized_id = profile_id.strip()
        key = f"provider-delete:{normalized_id}"
        if not normalized_id or self._config_mutations.contains(key):
            return False
        self._config_mutations.enqueue(
            key,
            lambda: self._settings.delete_provider(normalized_id),
            lambda outcome: self._finish_provider_delete(normalized_id, outcome),
        )
        return True

    @Slot("QVariantMap", result=bool)
    def saveRoutingSettings(self, values: dict[str, object]) -> bool:
        payload = dict(values)
        patch: dict[str, object] = {
            "agent": {
                "cli_id": str(payload.get("cli_id") or ""),
                "auth_mode": str(payload.get("auth_mode") or ""),
                "permission_mode": str(payload.get("permission_mode") or ""),
            },
            "ai": {
                "chat_profile_id": str(payload.get("chat_profile_id") or ""),
                "execution_profile_id": str(
                    payload.get("execution_profile_id") or ""
                ),
            },
        }
        self._config_mutations.enqueue(
            "routing",
            lambda: self._settings.save(patch),
            self._finish_routing_save,
            replace_pending=True,
        )
        return True

    @Slot("QVariantMap")
    def testProvider(self, raw: dict[str, object]) -> None:
        payload = dict(raw)
        raw_profile_id = str(payload.get("profile_id") or "")
        if raw_profile_id in {"builtin:pollinations", "builtin:echo"}:
            ai = AiSection(chat_profile_id=raw_profile_id)
        else:
            editor_profile_id = (
                raw_profile_id
                if raw_profile_id and not raw_profile_id.startswith("builtin:")
                else f"editor:{uuid4().hex}"
            )
            profile = model_profile_from_editor_fields(
                payload,
                profile_id=editor_profile_id,
                default_name=self._system.i18n.t("connections.unnamed_connection"),
            )
            ai = AiSection(
                chat_profile_id=editor_profile_id,
                profiles=(profile,),
            )
        connection = resolve_chat_connection(ai)
        candidate_fingerprint = chat_connection_fingerprint(connection)
        active_fingerprint = chat_connection_fingerprint(
            resolve_chat_connection(self._runtime.config.ai)
        )
        verification_fingerprint = (
            candidate_fingerprint
            if candidate_fingerprint == active_fingerprint
            else ""
        )
        token = f"connection:{uuid4().hex}"
        self._begin_connection_test()

        def complete(result: object) -> None:
            self._finish_connection_test(
                result,
                verification_fingerprint=verification_fingerprint,
            )

        self._task_runner.start(
            token,
            connection_test_work(connection),
            complete,
        )

    @Slot()
    def testActiveChatConnection(self) -> None:
        connection = resolve_chat_connection(self._runtime.config.ai)
        verification_fingerprint = chat_connection_fingerprint(connection)
        token = f"setup-chat-test:{uuid4().hex}"
        self._begin_connection_test()

        def complete(result: object) -> None:
            self._finish_connection_test(
                result,
                verification_fingerprint=verification_fingerprint,
            )

        self._task_runner.start(
            token,
            connection_test_work(connection),
            complete,
        )

    @Slot(str)
    def installCli(self, cli_id: str) -> None:
        if self._shutdown_requested:
            return
        self._cli_install_cancel_requested.clear()
        token = f"cli-install:{cli_id}:{uuid4().hex}"

        def complete(result: object) -> None:
            data = result if isinstance(result, dict) else {}
            ok = bool(data.get("ok"))
            message = str(data.get("message") or "")
            self.cliInstallFinished.emit(cli_id, ok, message)
            self._system.show_toast("success" if ok else "error", "CLI", message)
            self._refresh_capabilities()
            self._settings.refresh_cli_catalogs()

        self._task_runner.start(
            token,
            lambda: self._settings.install_cli(
                cli_id,
                cancel_event=self._cli_install_cancel_requested,
            ),
            complete,
        )

    @Slot(result=bool)
    def rescanCliCatalogs(self) -> bool:
        return self._settings.refresh_cli_catalogs(force=True)

    @Slot(result=bool)
    def refreshAgentAccountStatus(self) -> bool:
        if self._agent_account_login_active:
            return False
        return self._settings.refresh_cli_catalogs(force=True)

    @Slot(result=bool)
    def loginAgentAccount(self) -> bool:
        config = self._runtime.config.agent
        current = self._agent_account_status()
        if (
            config.auth_mode != "account"
            or self._agent_account_login_active
            or self._task_runner.is_running(AGENT_ACCOUNT_LOGIN_TASK)
            or current.active
            or current.authenticated
        ):
            return False
        self._agent_account_cancel_requested.clear()
        self._agent_account_login_active = True
        self._settings.apply_agent_account_status(
            replace(
                current,
                cli_id=config.cli_id,
                phase="starting",
                authenticated=False,
                active=True,
                verification_url="",
                user_code="",
                message="",
                error="",
                reason_code="",
            )
        )
        self._task_runner.start(
            AGENT_ACCOUNT_LOGIN_TASK,
            self._login_agent_account,
            self._finish_agent_account_login,
        )
        return True

    @Slot(result=bool)
    def cancelAgentAccountLogin(self) -> bool:
        if not self._agent_account_login_active:
            return False
        self._agent_account_cancel_requested.set()
        try:
            self._runtime.cancel_agent_account_login()
        except Exception:
            logger.exception("AGENT ACCOUNT LOGIN CANCELLATION FAILED")
        current = self._agent_account_status()
        self._settings.apply_agent_account_status(
            replace(
                current,
                phase="cancelling",
                authenticated=False,
                active=True,
                message="",
                error="",
            )
        )
        return True

    @Slot(result="QVariantMap")
    def refreshSpeechModelStatus(self) -> dict[str, object]:
        if not self._speech_model_preparing:
            try:
                self._speech_model_status = (
                    self._runtime.stt_model_preparation_status()
                )
            except Exception as exc:
                logger.exception("SPEECH MODEL STATUS FAILED")
                self._speech_model_status = ModelPreparationStatus(
                    phase="error",
                    message=self._system.i18n.t("settings.speech_model.status_error"),
                    error=str(exc),
                )
        self.speechModelChanged.emit()
        return self._speech_model_status_snapshot()

    @Slot(result=bool)
    def prepareSpeechModel(self) -> bool:
        if (
            self._runtime.config.providers.stt != "sensevoice"
            or self._speech_model_preparing
            or self._task_runner.is_running(SPEECH_MODEL_TASK)
        ):
            return False
        current = self.refreshSpeechModelStatus()
        if bool(current.get("ready")):
            return False
        self._speech_model_cancel_requested.clear()
        self._speech_model_preparing = True
        self._speech_model_status = ModelPreparationStatus(
            phase="starting",
            downloaded_bytes=self._speech_model_status.downloaded_bytes,
            total_bytes=self._speech_model_status.total_bytes,
            message=self._system.i18n.t("settings.speech_model.starting"),
            resumable=self._speech_model_status.resumable,
        )
        self.speechModelChanged.emit()
        self._task_runner.start(
            SPEECH_MODEL_TASK,
            self._prepare_speech_model,
            self._finish_speech_model_preparation,
        )
        return True

    @Slot(result=bool)
    def cancelSpeechModelPreparation(self) -> bool:
        if not self._speech_model_preparing:
            return False
        self._speech_model_cancel_requested.set()
        try:
            self._runtime.cancel_stt_model_preparation()
        except Exception:
            logger.exception("SPEECH MODEL CANCELLATION FAILED")
        status = self._speech_model_status
        self._speech_model_status = ModelPreparationStatus(
            phase="cancelling",
            downloaded_bytes=status.downloaded_bytes,
            total_bytes=status.total_bytes,
            message=self._system.i18n.t("settings.speech_model.cancelling"),
            resumable=status.resumable,
        )
        self.speechModelChanged.emit()
        return True

    def handle_config_changed(self, sections: set[str]) -> None:
        if "agent" in sections:
            self._settings.refresh_cli_catalogs(force=True)
        if "providers" in sections:
            self.refreshSpeechModelStatus()
        if sections:
            self.changed.emit()

    def request_shutdown(self) -> None:
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        self._config_resume_timer.stop()
        self._pending_role_axes = None
        self._config_mutations.request_shutdown()
        self._settings.request_shutdown()
        self._cli_install_cancel_requested.set()
        if self._agent_account_login_active:
            self.cancelAgentAccountLogin()
        if self._speech_model_preparing:
            self.cancelSpeechModelPreparation()

    def _runtime_config_idle(self) -> bool:
        status_reader = getattr(self._runtime, "config_mutation_status", None)
        if not callable(status_reader):
            return True
        try:
            status = status_reader()
        except Exception:
            logger.exception("CONFIGURATION MUTATION STATUS PROBE FAILED")
            return False
        return not bool(status.get("blocked")) if isinstance(status, dict) else True

    def _config_mutations_resume(self) -> None:
        self._config_mutations.resume()

    def _handle_config_busy_changed(self, busy: bool) -> None:
        if not busy:
            self._config_deferred_notified = False
            self._config_resume_timer.stop()
        self.configMutationChanged.emit()

    def _handle_config_deferred_changed(self, deferred: bool) -> None:
        if deferred:
            self._config_resume_timer.start()
            if not self._config_deferred_notified:
                self._config_deferred_notified = True
                self._system.show_toast(
                    "info",
                    self._system.i18n.t("settings.changes_deferred.title"),
                    self._system.i18n.t("settings.changes_deferred.detail"),
                )
        else:
            self._config_resume_timer.stop()
        self.configMutationChanged.emit()

    def _finish_settings_save(self, outcome: ConfigMutationOutcome) -> None:
        result = self._apply_settings_outcome(
            outcome,
            title=self._system.i18n.t("settings.title"),
        )
        if result is None:
            self.settingsSaveFailed.emit(outcome.error)
            return
        self.settingsSaved.emit(result.path)

    def _finish_routing_save(self, outcome: ConfigMutationOutcome) -> None:
        result = self._apply_settings_outcome(
            outcome,
            title=self._system.i18n.t("connections.title"),
        )
        self.routingSaveFinished.emit(result is not None, outcome.error)

    def _finish_setup_completion(self, outcome: ConfigMutationOutcome) -> None:
        result = self._apply_settings_outcome(
            outcome,
            title=self._system.i18n.t("setup.title"),
        )
        if result is not None:
            self.settingsSaved.emit(result.path)
        self.setupCompletionFinished.emit(result is not None, outcome.error)

    def _apply_settings_outcome(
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
        self._apply_config_changed(set(result.sections))
        self._refresh_capabilities()
        return result

    def _finish_provider_save(
        self,
        request_id: str,
        revision: int,
        source_profile_id: str,
        outcome: ConfigMutationOutcome,
    ) -> None:
        saved_id = str(outcome.value or "") if outcome.ok else ""
        if not saved_id:
            message = outcome.error or "Provider save returned an invalid result."
            logger.error(
                "PROVIDER SAVE FAILED | exception_type=%s | error=%s",
                outcome.exception_type or "invalid_result",
                message,
            )
            self._system.show_toast(
                "error",
                self._system.i18n.t("connections.title"),
                message,
            )
            self.providerSaveFinished.emit(
                request_id,
                revision,
                source_profile_id,
                False,
                "",
                message,
            )
            return
        self._refresh_capabilities()
        self.providerSaveFinished.emit(
            request_id,
            revision,
            source_profile_id,
            True,
            saved_id,
            "",
        )

    def _finish_provider_delete(
        self,
        profile_id: str,
        outcome: ConfigMutationOutcome,
    ) -> None:
        deleted = bool(outcome.value) if outcome.ok else False
        if not deleted:
            message = outcome.error or f"Provider was not deleted: {profile_id}"
            logger.error(
                "PROVIDER DELETE FAILED | profile_id=%s | exception_type=%s | error=%s",
                profile_id,
                outcome.exception_type or "not_deleted",
                message,
            )
            self._system.show_toast(
                "error",
                self._system.i18n.t("connections.title"),
                message,
            )
            self.providerDeleteFinished.emit(False, profile_id, message)
            return
        self._refresh_capabilities()
        self.providerDeleteFinished.emit(True, profile_id, "")

    def _finish_connection_test(
        self,
        result: object,
        *,
        verification_fingerprint: str = "",
    ) -> None:
        if (
            isinstance(result, ConnectionTestResult)
            and result.ok
            and verification_fingerprint
            and self._active_chat_fingerprint() == verification_fingerprint
        ):
            def save_verification() -> SettingsSaveResult | None:
                return self._save_chat_verification(verification_fingerprint)

            def finish_verification(outcome: ConfigMutationOutcome) -> None:
                self._finish_connection_verification(result, outcome)

            self._config_mutations.enqueue(
                "chat-verification",
                save_verification,
                finish_verification,
                replace_pending=True,
            )
            return
        self._present_connection_test(result)

    def _save_chat_verification(
        self,
        fingerprint: str,
    ) -> SettingsSaveResult | None:
        if self._active_chat_fingerprint() != fingerprint:
            return None
        revision = self._runtime.config.ai.chat_verification_revision + 1
        return self._settings.save(
            {
                "ai": {
                    "chat_verified_fingerprint": fingerprint,
                    "chat_verification_revision": revision,
                }
            }
        )

    def _finish_connection_verification(
        self,
        test_result: ConnectionTestResult,
        outcome: ConfigMutationOutcome,
    ) -> None:
        if outcome.ok and outcome.value is None:
            self._present_connection_test(test_result)
            return
        saved = self._apply_settings_outcome(
            outcome,
            title=self._system.i18n.t("connections.title"),
        )
        if saved is None:
            self._connection_tests_active = max(0, self._connection_tests_active - 1)
            self.connectionTestBusyChanged.emit()
            message = self._system.i18n.t(
                "connections.verification_save_failed"
            )
            self.connectionTestFinished.emit(False, message)
            return
        self._present_connection_test(test_result)

    def _active_chat_fingerprint(self) -> str:
        return chat_connection_fingerprint(
            resolve_chat_connection(self._runtime.config.ai)
        )

    def _present_connection_test(self, result: object) -> None:
        self._connection_tests_active = max(0, self._connection_tests_active - 1)
        self.connectionTestBusyChanged.emit()
        ok = bool(getattr(result, "ok", False))
        endpoint = str(getattr(result, "endpoint", ""))
        reason_code = str(getattr(result, "reason_code", "") or "")
        status_code = int(getattr(result, "status_code", 0) or 0)
        raw_reason = str(getattr(result, "reason", "") or "")
        reason = self._connection_failure_text(
            reason_code,
            status_code=status_code,
            raw_reason=raw_reason,
        )
        key = "connections.connection_ok" if ok else "connections.connection_failed"
        message = self._system.i18n.t(key, endpoint=endpoint, reason=reason)
        self.connectionTestFinished.emit(ok, message)
        self._system.show_toast(
            "success" if ok else "error",
            self._system.i18n.t("connections.title"),
            message,
        )

    def _connection_failure_text(
        self,
        reason_code: str,
        *,
        status_code: int,
        raw_reason: str,
    ) -> str:
        normalized = reason_code.strip().lower()
        if not normalized:
            if status_code in {401, 403}:
                normalized = "authentication"
            elif status_code in {402, 429}:
                normalized = "rate_limit"
            elif status_code >= 500:
                normalized = "unavailable"
        known = {
            "profile_not_found",
            "missing_endpoint",
            "invalid_endpoint",
            "missing_model",
            "missing_api_key",
            "authentication",
            "rate_limit",
            "timeout",
            "network",
            "incompatible_response",
            "invalid_response",
            "unavailable",
            "request",
        }
        if normalized in known:
            if raw_reason:
                logger.info(
                    "CONNECTION TEST TECHNICAL DETAIL | reason_code=%s "
                    "| status=%s | detail=%s",
                    normalized,
                    status_code,
                    raw_reason,
                )
            return self._system.i18n.t(
                f"connections.failure_reason.{normalized}"
            )
        detail = raw_reason or str(status_code or normalized or "unknown")
        return self._system.i18n.t(
            "connections.failure_reason.unknown",
            detail=detail,
        )

    def _begin_connection_test(self) -> None:
        self._connection_tests_active += 1
        self.connectionTestBusyChanged.emit()

    def _login_agent_account(self) -> AgentAccountStatus:
        current = self._agent_account_status()
        if self._agent_account_cancel_requested.is_set():
            return replace(
                current,
                phase="cancelled",
                authenticated=False,
                active=False,
                message="",
                error="",
            )

        def report(status: AgentAccountStatus) -> None:
            if (
                self._agent_account_cancel_requested.is_set()
                and status.active
            ):
                self._runtime.cancel_agent_account_login()
            try:
                self.agentAccountProgressReceived.emit(status)
            except RuntimeError:
                pass

        try:
            return self._runtime.login_agent_account(on_status=report)
        except Exception as exc:
            logger.exception("AGENT ACCOUNT LOGIN FAILED")
            return replace(
                current,
                phase="error",
                authenticated=False,
                active=False,
                message="",
                error=str(exc),
                reason_code="account_login_failed",
            )

    @Slot(object)
    def _accept_agent_account_progress(self, status: object) -> None:
        if (
            not self._agent_account_login_active
            or not isinstance(status, AgentAccountStatus)
        ):
            return
        self._settings.apply_agent_account_status(status)

    def _finish_agent_account_login(self, result: object) -> None:
        self._agent_account_login_active = False
        if isinstance(result, AgentAccountStatus):
            status = result
        else:
            status = replace(
                self._agent_account_status(),
                phase="error",
                authenticated=False,
                active=False,
                message="",
                error=self._system.i18n.t(
                    "connections.account_login.invalid_result"
                ),
                reason_code="invalid_account_login_result",
            )
        self._settings.apply_agent_account_status(status)
        self._refresh_capabilities()
        if status.authenticated:
            self._system.show_toast(
                "success",
                self._system.i18n.t("connections.account_login.title"),
                self._system.i18n.t("connections.account_login.success"),
            )
            self._settings.refresh_cli_catalogs(force=True)
        elif status.phase == "cancelled":
            self._system.show_toast(
                "info",
                self._system.i18n.t("connections.account_login.title"),
                self._system.i18n.t("connections.account_login.cancelled"),
            )
        elif status.phase == "error":
            if status.error:
                logger.error(
                    "AGENT ACCOUNT LOGIN TECHNICAL DETAIL | cli_id=%s "
                    "| reason_code=%s | error=%s",
                    status.cli_id,
                    status.reason_code,
                    status.error,
                )
            reason_text = str(
                self._agent_account_status_snapshot().get("reasonText") or ""
            )
            self._system.show_toast(
                "error",
                self._system.i18n.t("connections.account_login.title"),
                reason_text
                or self._system.i18n.t("connections.account_login.failed"),
            )

    def _prepare_speech_model(self) -> ModelPreparationStatus:
        if self._speech_model_cancel_requested.is_set():
            return ModelPreparationStatus(
                phase="cancelled",
                message=self._system.i18n.t("settings.speech_model.cancelled"),
            )

        def report(status: ModelPreparationStatus) -> None:
            if self._speech_model_cancel_requested.is_set() and status.active:
                self._runtime.cancel_stt_model_preparation()
            try:
                self.speechModelProgressReceived.emit(status)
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
    def _accept_speech_model_progress(self, status: object) -> None:
        if (
            not self._speech_model_preparing
            or not isinstance(status, ModelPreparationStatus)
        ):
            return
        self._speech_model_status = status
        self.speechModelChanged.emit()

    def _finish_speech_model_preparation(self, result: object) -> None:
        self._speech_model_preparing = False
        if isinstance(result, ModelPreparationStatus):
            self._speech_model_status = result
        else:
            self._speech_model_status = ModelPreparationStatus(
                phase="error",
                message=self._system.i18n.t("settings.speech_model.failed"),
                error=self._system.i18n.t("settings.speech_model.invalid_result"),
            )
        self.speechModelChanged.emit()
        status = self._speech_model_status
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
                status.error or self._system.i18n.t("settings.speech_model.failed"),
            )

    def _speech_model_status_snapshot(self) -> dict[str, object]:
        status = self._speech_model_status
        selected = self._runtime.config.providers.stt == "sensevoice"
        total_bytes = status.total_bytes or SENSEVOICE_DOWNLOAD_ESTIMATE_BYTES
        downloaded_bytes = max(0, status.downloaded_bytes)
        phase = status.phase or "idle"
        active = self._speech_model_preparing or status.active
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

    def _emit_options_changed(self) -> None:
        self.optionsChanged.emit()
        self.agentAccountChanged.emit()

    def _agent_account_status(self) -> AgentAccountStatus:
        raw = self._settings.agent_account_snapshot()
        return AgentAccountStatus(
            cli_id=str(raw.get("cli_id") or self._runtime.config.agent.cli_id),
            phase=str(raw.get("phase") or "checking"),
            authenticated=bool(raw.get("authenticated")),
            active=bool(raw.get("active")),
            verification_url=str(raw.get("verification_url") or ""),
            user_code=str(raw.get("user_code") or ""),
            message=str(raw.get("message") or ""),
            error=str(raw.get("error") or ""),
            reason_code=str(raw.get("reason_code") or ""),
            dedicated_home=str(raw.get("dedicated_home") or ""),
        )

    def _agent_account_status_snapshot(self) -> dict[str, object]:
        status = self._agent_account_status()
        phase = status.phase or "checking"
        known_phases = {
            "not_required",
            "checking",
            "logged_out",
            "starting",
            "waiting_for_user",
            "authenticated",
            "cancelling",
            "cancelled",
            "error",
            "unavailable",
        }
        phase_key = phase if phase in known_phases else "error"
        account_selected = self._runtime.config.agent.auth_mode == "account"
        active = self._agent_account_login_active or status.active
        login_active = self._agent_account_login_active or (
            status.active
            and phase in {"starting", "waiting_for_user", "cancelling"}
        )
        reason_keys = {
            "dedicated_account_login_required",
            "dedicated_account_login_unsupported",
            "not_found",
            "account_status_probe_failed",
            "account_login_cancelled",
            "account_login_failed",
            "account_login_not_verified",
            "invalid_account_login_result",
        }
        reason_text = (
            self._system.i18n.t(
                f"connections.account_login.reason.{status.reason_code}"
            )
            if status.reason_code in reason_keys
            else ""
        )
        return {
            "cliId": status.cli_id,
            "phase": phase,
            "phaseText": self._system.i18n.t(
                f"connections.account_login.phase.{phase_key}"
            ),
            "authenticated": status.authenticated,
            "active": active,
            "verificationUrl": status.verification_url,
            "userCode": status.user_code,
            "reasonText": reason_text,
            "technicalDetail": status.error if phase == "error" else "",
            "reasonCode": status.reason_code,
            "dedicatedHome": status.dedicated_home,
            "canLogin": (
                account_selected
                and not active
                and not status.authenticated
                and phase in {"logged_out", "cancelled", "error"}
            ),
            "canCancel": login_active,
            "needsUserAction": phase == "waiting_for_user",
        }


def _format_megabytes(size_bytes: int) -> str:
    return f"{max(0, size_bytes) / (1024 * 1024):.1f} MB"
