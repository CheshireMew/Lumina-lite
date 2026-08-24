from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from uuid import uuid4

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from lumina_lite.companion.runtime_contracts import AgentConnectionRuntimePort
from lumina_lite.config.ollama import discover_ollama_models
from lumina_lite.desktop.agent_account_ui_controller import AgentAccountUiController
from lumina_lite.desktop.config_mutation_queue import ConfigMutationOutcome
from lumina_lite.desktop.connection_verification_controller import (
    ConnectionVerificationController,
)
from lumina_lite.desktop.connection_view_model import (
    ConnectionViewModel,
    build_connection_view_state,
    validate_provider_profile,
)
from lumina_lite.desktop.qml_configuration_bridge import QmlConfigurationBridge
from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
from lumina_lite.desktop.settings_controller import DesktopSettingsController
from lumina_lite.desktop.task_runner import DesktopTaskRunner, DesktopWorkLane

logger = logging.getLogger("lumina_lite.desktop.connections_bridge")


class QmlConnectionsBridge(QObject):
    """QML boundary for model connections, execution CLI, and CLI accounts."""

    optionsChanged = Signal()
    connectionTestBusyChanged = Signal()
    connectionTestFinished = Signal(bool, str)
    cliInstallFinished = Signal(str, bool, str)
    providerSaveFinished = Signal(str, int, str, bool, str, str)
    providerDeleteFinished = Signal(bool, str, str)
    routingSaveFinished = Signal(bool, str)
    agentAccountChanged = Signal()
    agentAccountProgressReceived = Signal(object)
    agentExtensionsChanged = Signal()
    ollamaModelsChanged = Signal()
    providerDraftChanged = Signal()
    routingViewChanged = Signal()

    def __init__(
        self,
        *,
        runtime: AgentConnectionRuntimePort,
        system: QmlSystemBridge,
        task_runner: DesktopTaskRunner,
        controller: DesktopSettingsController,
        configuration: QmlConfigurationBridge,
        refresh_capabilities: Callable[[], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._system = system
        self._task_runner = task_runner
        self._controller = controller
        self._configuration = configuration
        self._refresh_capabilities = refresh_capabilities
        self._shutdown_requested = False
        self._view = ConnectionViewModel(
            snapshot=self._controller.provider_snapshot,
            translate=self._system.i18n.t,
        )
        self._provider_draft: dict[str, object] | None = None
        self._provider_draft_session_id = ""
        self._provider_draft_revision = 0
        self._provider_saved_revision = 0
        self._provider_enqueued_revision = 0
        self._provider_draft_timer = QTimer(self)
        self._provider_draft_timer.setSingleShot(True)
        self._provider_draft_timer.setInterval(650)
        self._provider_draft_timer.timeout.connect(self.flush_provider_draft)
        self._cli_install_cancel_requested = threading.Event()
        self._agent_extensions: dict[str, object] = {
            "loading": False,
            "supported": False,
            "verified": False,
            "items": [],
        }
        self._ollama_models: list[str] = []
        self._ollama_discovery_busy = False
        self._verification = ConnectionVerificationController(
            runtime=runtime,
            system=system,
            task_runner=task_runner,
            settings=controller,
            configuration=configuration,
            busy_changed=self.connectionTestBusyChanged.emit,
            finished=self.connectionTestFinished.emit,
        )
        self._account = AgentAccountUiController(
            runtime=runtime,
            system=system,
            task_runner=task_runner,
            settings=controller,
            status_changed=self.agentAccountChanged.emit,
            progress=self.agentAccountProgressReceived.emit,
            refresh_capabilities=refresh_capabilities,
        )
        self.agentAccountProgressReceived.connect(self._accept_agent_account_progress)
        self._system.languageChanged.connect(self._handle_language_changed)

    @Property(bool, notify=connectionTestBusyChanged)
    def connectionTestBusy(self) -> bool:
        return self._verification.busy

    @Property("QVariantMap", notify=agentAccountChanged)  # type: ignore[arg-type]
    def agentAccountStatus(self) -> dict[str, object]:
        return self._account.snapshot()

    @Property("QVariantMap", notify=agentExtensionsChanged)  # type: ignore[arg-type]
    def agentExtensionStatus(self) -> dict[str, object]:
        return dict(self._agent_extensions)

    @Property("QVariantList", notify=ollamaModelsChanged)  # type: ignore[arg-type]
    def ollamaModels(self) -> list[str]:
        return list(self._ollama_models)

    @Property(bool, notify=ollamaModelsChanged)
    def ollamaDiscoveryBusy(self) -> bool:
        return self._ollama_discovery_busy

    @Property(bool, notify=providerDraftChanged)
    def providerDraftDirty(self) -> bool:
        return self._provider_draft_revision > self._provider_saved_revision

    @Property(bool, notify=providerDraftChanged)
    def providerSavePending(self) -> bool:
        return self._configuration.contains("provider-editor")

    @Property(str, notify=providerDraftChanged)
    def providerDraftSessionId(self) -> str:
        return self._provider_draft_session_id

    @Property(int, notify=providerDraftChanged)
    def providerDraftRevision(self) -> int:
        return self._provider_draft_revision

    @Property("QVariantMap", notify=routingViewChanged)  # type: ignore[arg-type]
    def routingViewState(self) -> dict[str, object]:
        return self._view.state

    @Slot(result="QVariantMap")
    def providerSnapshot(self) -> dict[str, object]:
        return self._controller.provider_snapshot()

    @Slot(str, str, str, result="QVariantMap")
    def connectionViewState(
        self,
        cli_id: str = "",
        auth_mode: str = "",
        execution_profile_id: str = "",
    ) -> dict[str, object]:
        return build_connection_view_state(
            self._controller.provider_snapshot(),
            translate=self._system.i18n.t,
            cli_id=cli_id,
            auth_mode=auth_mode,
            execution_profile_id=execution_profile_id,
        )

    @Slot(bool, result="QVariantMap")
    def reloadConnectionView(self, preserve_draft: bool = True) -> dict[str, object]:
        state = self._view.reload(preserve_draft=preserve_draft)
        self.routingViewChanged.emit()
        return state

    @Slot("QVariantMap", result="QVariantMap")
    def updateRoutingDraft(self, values: dict[str, object]) -> dict[str, object]:
        state = self._view.update_routing(dict(values))
        self.routingViewChanged.emit()
        return state

    @Slot("QVariantMap", result="QVariantMap")
    def validateProviderDraft(self, profile: dict[str, object]) -> dict[str, str]:
        snapshot = self._controller.provider_snapshot()
        boundaries = snapshot.get("boundaries")
        boundary_map = boundaries if isinstance(boundaries, dict) else {}
        numeric = boundary_map.get("numeric")
        numeric_map = numeric if isinstance(numeric, dict) else {}

        def boundary(name: str) -> tuple[int, int]:
            raw = numeric_map.get(name)
            values = raw if isinstance(raw, dict) else {}
            return (
                int(str(values.get("minimum") or 0)),
                int(str(values.get("maximum") or 0)),
            )

        return validate_provider_profile(
            dict(profile),
            numeric_boundary=boundary,
            required_name_message=self._system.i18n.t("connections.name_required"),
            range_message=lambda field, minimum, maximum: self._system.i18n.t(
                "settings.validation.integer_range",
                field=self._system.i18n.t(f"connections.{field}"),
                minimum=minimum,
                maximum=maximum,
            ),
        )

    @Slot("QVariantMap", result=bool)
    def saveProvider(self, raw_profile: dict[str, object]) -> bool:
        payload = dict(raw_profile)
        request_id = str(payload.pop("_edit_session_id", "") or self._provider_draft_session_id or uuid4().hex)
        source_profile_id = str(payload.get("profile_id") or "")
        try:
            revision = int(str(payload.pop("_edit_revision", 0)))
        except (TypeError, ValueError):
            revision = 0
        return self._enqueue_provider_save(
            payload,
            request_id=request_id,
            revision=revision,
            source_profile_id=source_profile_id,
        )

    @Slot(str, result=str)
    def beginProviderDraft(self, _profile_id: str = "") -> str:
        self._provider_draft_session_id = f"provider-editor-{uuid4().hex}"
        self._provider_draft = None
        self._provider_draft_revision = 0
        self._provider_saved_revision = 0
        self._provider_enqueued_revision = 0
        self._provider_draft_timer.stop()
        self.providerDraftChanged.emit()
        return self._provider_draft_session_id

    @Slot("QVariantMap", bool, result=bool)
    def stageProvider(self, raw_profile: dict[str, object], immediate: bool = False) -> bool:
        if self._shutdown_requested:
            return False
        if not self._provider_draft_session_id:
            self.beginProviderDraft(str(raw_profile.get("profile_id") or ""))
        self._provider_draft = dict(raw_profile)
        self._provider_draft_revision += 1
        self.providerDraftChanged.emit()
        if immediate:
            self._provider_draft_timer.stop()
            return self.flush_provider_draft()
        self._provider_draft_timer.start()
        return True

    @Slot(result=bool)
    def flushProviderDraft(self) -> bool:
        return self.flush_provider_draft()

    def flush_provider_draft(self) -> bool:
        payload = self._provider_draft
        if payload is None or self._provider_draft_revision <= self._provider_saved_revision:
            return True
        revision = self._provider_draft_revision
        if revision <= self._provider_enqueued_revision:
            return True
        return self._enqueue_provider_save(
            dict(payload),
            request_id=self._provider_draft_session_id,
            revision=revision,
            source_profile_id=str(payload.get("profile_id") or ""),
        )

    def _enqueue_provider_save(
        self,
        payload: dict[str, object],
        *,
        request_id: str,
        revision: int,
        source_profile_id: str,
    ) -> bool:
        default_name = self._system.i18n.t("connections.unnamed_connection")
        accepted = self._configuration.enqueue(
            "provider-editor",
            lambda: self._controller.save_provider(
                payload,
                default_name=default_name,
            ),
            lambda outcome: self._finish_provider_save(
                request_id,
                revision,
                source_profile_id,
                outcome,
            ),
            replace_pending=True,
        )
        if accepted and request_id == self._provider_draft_session_id:
            self._provider_enqueued_revision = max(
                self._provider_enqueued_revision,
                revision,
            )
        self.providerDraftChanged.emit()
        return accepted

    @Slot(str, result=bool)
    def deleteProvider(self, profile_id: str) -> bool:
        normalized_id = profile_id.strip()
        key = f"provider-delete:{normalized_id}"
        if not normalized_id or self._configuration.contains(key):
            return False
        self._configuration.enqueue(
            key,
            lambda: self._controller.delete_provider(normalized_id),
            lambda outcome: self._finish_provider_delete(normalized_id, outcome),
        )
        return True

    @Slot("QVariantMap", result=bool)
    def saveRoutingSettings(self, values: dict[str, object]) -> bool:
        self._view.update_routing(dict(values))
        self.routingViewChanged.emit()
        return self.saveRoutingDraft()

    @Slot(result=bool)
    def saveRoutingDraft(self) -> bool:
        patch = self._view.routing_patch()
        self._configuration.enqueue(
            "routing",
            lambda: self._controller.save(patch),
            self._finish_routing_save,
            replace_pending=True,
        )
        return True

    @Slot("QVariantMap")
    def testProvider(self, raw: dict[str, object]) -> None:
        self._verification.test_provider(dict(raw))

    @Slot()
    def testActiveChatConnection(self) -> None:
        self._verification.test_active()

    @Slot(str, result=bool)
    def discoverOllamaModels(self, endpoint: str) -> bool:
        if self._shutdown_requested or self._ollama_discovery_busy:
            return False
        self._ollama_discovery_busy = True
        self._ollama_models = []
        self.ollamaModelsChanged.emit()
        token = f"ollama-models:{uuid4().hex}"

        def finish(result: object) -> None:
            data = result if isinstance(result, dict) else {}
            raw_models = data.get("models")
            self._ollama_models = (
                [str(item) for item in raw_models if str(item).strip()]
                if isinstance(raw_models, list)
                else []
            )
            self._ollama_discovery_busy = False
            self.ollamaModelsChanged.emit()
            key = (
                "connections.ollama.models_found"
                if data.get("ok")
                else "connections.ollama.discovery_failed"
            )
            self._system.show_toast(
                "success" if data.get("ok") else "error",
                "Ollama",
                self._system.i18n.t(
                    key,
                    count=len(self._ollama_models),
                    reason=str(data.get("reason") or ""),
                ),
            )

        self._task_runner.start(
            token,
            lambda: discover_ollama_models(endpoint),
            finish,
            lane=DesktopWorkLane.PROBE,
            deadline_seconds=30,
            failed=lambda _error: self._settle_ollama_discovery(),
        )
        return True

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
            self._controller.refresh_cli_catalogs()

        self._task_runner.start(
            token,
            lambda: self._controller.install_cli(
                cli_id,
                cancel_event=self._cli_install_cancel_requested,
            ),
            complete,
            lane=DesktopWorkLane.IO,
            cancel=self._cli_install_cancel_requested.set,
        )

    @Slot(result=bool)
    def rescanCliCatalogs(self) -> bool:
        accepted = self._controller.refresh_cli_catalogs(force=True)
        self.refreshAgentExtensions()
        return accepted

    @Slot(result=bool)
    def refreshAgentExtensions(self) -> bool:
        if self._shutdown_requested:
            return False
        token = "agent-extension-catalog"
        if self._task_runner.is_running(token):
            return False
        self._agent_extensions = {
            **self._agent_extensions,
            "loading": True,
        }
        self.agentExtensionsChanged.emit()

        def load() -> dict[str, object]:
            try:
                value = self._runtime.agent_extension_snapshot()
            except Exception as exc:
                logger.exception("AGENT EXTENSION DISCOVERY FAILED")
                return {
                    "supported": False,
                    "verified": False,
                    "reason": str(exc).strip() or type(exc).__name__,
                    "items": [],
                }
            return value if isinstance(value, dict) else {}

        def finish(result: object) -> None:
            value = result if isinstance(result, dict) else {}
            self._agent_extensions = {**value, "loading": False}
            self.agentExtensionsChanged.emit()

        self._task_runner.start(
            token,
            load,
            finish,
            lane=DesktopWorkLane.PROBE,
            deadline_seconds=30,
            failed=lambda _error: self._settle_agent_extensions(),
        )
        return True

    def _settle_ollama_discovery(self) -> None:
        if self._ollama_discovery_busy:
            self._ollama_discovery_busy = False
            self.ollamaModelsChanged.emit()

    def _settle_agent_extensions(self) -> None:
        if bool(self._agent_extensions.get("loading")):
            self._agent_extensions = {
                **self._agent_extensions,
                "loading": False,
            }
            self.agentExtensionsChanged.emit()

    @Slot(result=bool)
    def refreshAgentAccountStatus(self) -> bool:
        return self._account.refresh()

    @Slot(result=bool)
    def loginAgentAccount(self) -> bool:
        return self._account.login()

    @Slot(result=bool)
    def cancelAgentAccountLogin(self) -> bool:
        return self._account.cancel()

    def notify_options_changed(self) -> None:
        self._view.reload(preserve_draft=True)
        self.routingViewChanged.emit()
        self.optionsChanged.emit()
        self.agentAccountChanged.emit()

    def handle_config_changed(self, sections: set[str]) -> None:
        if "agent" in sections:
            self._controller.refresh_cli_catalogs(force=True)
            self.refreshAgentExtensions()
        if sections:
            self.notify_options_changed()

    def request_shutdown(self) -> None:
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        self._provider_draft_timer.stop()
        self._cli_install_cancel_requested.set()
        self._account.shutdown()

    def _finish_routing_save(self, outcome: ConfigMutationOutcome) -> None:
        result = self._configuration.apply_settings_outcome(
            outcome,
            title=self._system.i18n.t("connections.title"),
        )
        self.routingSaveFinished.emit(result is not None, outcome.error)

    def _finish_provider_save(
        self,
        request_id: str,
        revision: int,
        source_profile_id: str,
        outcome: ConfigMutationOutcome,
    ) -> None:
        saved_id = str(outcome.value or "") if outcome.ok else ""
        if not saved_id:
            if request_id == self._provider_draft_session_id:
                if revision >= self._provider_enqueued_revision:
                    self._provider_enqueued_revision = self._provider_saved_revision
                self.providerDraftChanged.emit()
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
        if request_id == self._provider_draft_session_id:
            self._provider_saved_revision = max(
                self._provider_saved_revision,
                revision,
            )
            if self._provider_draft_revision <= self._provider_saved_revision:
                self._provider_draft = None
            else:
                self._provider_draft_timer.start()
            self.providerDraftChanged.emit()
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
        self._verification.finish(
            result,
            verification_fingerprint=verification_fingerprint,
        )

    def _begin_connection_test(self) -> None:
        self._verification.begin()

    @Slot(object)
    def _accept_agent_account_progress(self, status: object) -> None:
        self._account.accept_progress(status)

    @Slot()
    def _handle_language_changed(self) -> None:
        self._view.reload(preserve_draft=True)
        self.routingViewChanged.emit()
        self.agentAccountChanged.emit()
