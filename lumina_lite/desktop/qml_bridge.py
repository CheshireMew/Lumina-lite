from __future__ import annotations

from PySide6.QtCore import Property, QCoreApplication, QObject

from lumina_lite.avatar.registry import AvatarResolution
from lumina_lite.companion.runtime_contracts import DesktopRuntimePort
from lumina_lite.contracts.events import EventType, RuntimeEvent
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.event_bridge import QtEventBridge
from lumina_lite.desktop.qml_agent_bridge import QmlAgentBridge
from lumina_lite.desktop.qml_avatar_bridge import QmlAvatarBridge
from lumina_lite.desktop.qml_configuration_bridge import QmlConfigurationBridge
from lumina_lite.desktop.qml_connections_bridge import QmlConnectionsBridge
from lumina_lite.desktop.qml_continuity_bridge import QmlContinuityBridge
from lumina_lite.desktop.qml_conversation_bridge import QmlConversationBridge
from lumina_lite.desktop.qml_memory_bridge import QmlMemoryBridge
from lumina_lite.desktop.qml_settings_bridge import QmlSettingsBridge
from lumina_lite.desktop.qml_setup_bridge import QmlSetupBridge
from lumina_lite.desktop.qml_speech_bridge import QmlSpeechBridge
from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
from lumina_lite.desktop.settings_controller import DesktopSettingsController
from lumina_lite.desktop.task_runner import DesktopTaskRunner, DesktopWorkLane
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport

_RUNTIME_ONLY_EVENT_TYPES = frozenset(
    {
        EventType.AGENT_CLI_OUTPUT_DELTA,
        EventType.AGENT_CLI_ERROR_DELTA,
        EventType.AGENT_CLI_JSON,
    }
)


class QmlBridge(QObject):
    """Composes the QML domain bridges and routes runtime events."""

    def __init__(
        self,
        *,
        runtime: DesktopRuntimePort,
        playback: AvatarPlaybackController,
        avatar_resolution: AvatarResolution | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._shutdown_requested = False
        self._task_runner = DesktopTaskRunner(
            lambda error: self._system.show_toast(
                "error",
                self._system.i18n.t("common.error"),
                error,
            )
        )
        self._system = QmlSystemBridge(
            runtime=runtime,
            task_runner=self._task_runner,
            parent=self,
        )
        self._settings_controller = DesktopSettingsController(
            runtime=runtime,
            translator=lambda: self._system.i18n,
            start_task=lambda token, work, complete: self._task_runner.start(
                token,
                work,
                complete,
                lane=DesktopWorkLane.PROBE,
                deadline_seconds=30,
            ),
            is_task_running=self._task_runner.is_running,
            emit_options_changed=self._emit_options_changed,
        )
        self._configuration = QmlConfigurationBridge(
            runtime=runtime,
            system=self._system,
            task_runner=self._task_runner,
            parent=self,
        )
        self._settings = QmlSettingsBridge(
            runtime=runtime,
            system=self._system,
            task_runner=self._task_runner,
            controller=self._settings_controller,
            configuration=self._configuration,
            parent=self,
        )
        self._connections = QmlConnectionsBridge(
            runtime=runtime,
            system=self._system,
            task_runner=self._task_runner,
            controller=self._settings_controller,
            configuration=self._configuration,
            refresh_capabilities=lambda: self._agent.refresh_capabilities(),
            parent=self,
        )
        self._speech = QmlSpeechBridge(
            runtime=runtime,
            system=self._system,
            task_runner=self._task_runner,
            parent=self,
        )
        self._setup = QmlSetupBridge(
            runtime=runtime,
            system=self._system,
            controller=self._settings_controller,
            configuration=self._configuration,
            parent=self,
        )
        self._agent = QmlAgentBridge(
            runtime=runtime,
            system=self._system,
            turn_running=lambda: self._conversation.turn_running,
            save_settings=self._settings.saveSettings,
            append_system_message=lambda message: (
                self._conversation.append_system_message(message)
            ),
            task_runner=self._task_runner,
            parent=self,
        )
        self._avatar = QmlAvatarBridge(
            runtime=runtime,
            playback=playback,
            system=self._system,
            turn_running=lambda: self._conversation.turn_running,
            task_runner=self._task_runner,
            avatar_resolution=avatar_resolution,
            parent=self,
        )
        self._conversation = QmlConversationBridge(
            runtime=runtime,
            system=self._system,
            task_runner=self._task_runner,
            character_name=lambda: self._avatar.character_name,
            agent_mode=lambda: self._agent.agent_mode,
            parent=self,
        )
        self._memory = QmlMemoryBridge(
            runtime=runtime,
            system=self._system,
            task_runner=self._task_runner,
            parent=self,
        )
        self._continuity = QmlContinuityBridge(
            runtime=runtime,
            system=self._system,
            task_runner=self._task_runner,
            send_message=lambda message: self._conversation.sendMessage(message),
            parent=self,
        )
        self._event_bridge = QtEventBridge(self)
        self._event_bridge.event_received.connect(self.handle_event)
        self._settings_controller.load_catalogs()

    @Property(QObject, constant=True)
    def system(self) -> QmlSystemBridge:
        return self._system

    @property
    def system_bridge(self) -> QmlSystemBridge:
        return self._system

    @Property(QObject, constant=True)
    def conversation(self) -> QmlConversationBridge:
        return self._conversation

    @Property(QObject, constant=True)
    def agent(self) -> QmlAgentBridge:
        return self._agent

    @Property(QObject, constant=True)
    def settings(self) -> QmlSettingsBridge:
        return self._settings

    @Property(QObject, constant=True)
    def configuration(self) -> QmlConfigurationBridge:
        return self._configuration

    @Property(QObject, constant=True)
    def connections(self) -> QmlConnectionsBridge:
        return self._connections

    @Property(QObject, constant=True)
    def speech(self) -> QmlSpeechBridge:
        return self._speech

    @Property(QObject, constant=True)
    def setup(self) -> QmlSetupBridge:
        return self._setup

    @Property(QObject, constant=True)
    def memory(self) -> QmlMemoryBridge:
        return self._memory

    @Property(QObject, constant=True)
    def avatar(self) -> QmlAvatarBridge:
        return self._avatar

    @Property(QObject, constant=True)
    def continuity(self) -> QmlContinuityBridge:
        return self._continuity

    def post_event(self, event: RuntimeEvent) -> None:
        if event.type in _RUNTIME_ONLY_EVENT_TYPES:
            return
        self._event_bridge.post(event)

    def handle_event(self, event: RuntimeEvent) -> None:
        if self._shutdown_requested:
            return
        if event.type is EventType.CONFIG_CHANGED:
            raw_sections = event.payload.get("sections")
            section_values = raw_sections if isinstance(raw_sections, list) else []
            sections = {
                str(value)
                for value in section_values
                if isinstance(value, str)
            }
            self._apply_config_changed(sections)
            return
        if event.type is EventType.AVATAR_PACKAGE_IMPORTED:
            self._settings.notify_options_changed()
        self._agent.handle_event(event)
        self._avatar.handle_event(event)
        self._conversation.handle_event(event)
        self._memory.handle_event(event)
        self._continuity.handle_event(event)

    def request_shutdown(self) -> None:
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        # Draft ownership lives in Python, so the final valid revision can be
        # admitted to the serialized configuration queue before it closes.
        self._settings.flush_pending_draft()
        self._connections.flush_provider_draft()
        self._settings.request_shutdown()
        self._connections.request_shutdown()
        self._speech.request_shutdown()
        self._configuration.request_shutdown()
        self._settings_controller.request_shutdown()
        self._conversation.request_shutdown()
        self._agent.request_shutdown()
        self._memory.request_shutdown()

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        reports = [
            self._conversation.wait_for_shutdown(deadline),
            self._agent.wait_for_shutdown(deadline),
        ]
        application = QCoreApplication.instance()
        while self._configuration.busy and deadline.remaining_milliseconds() > 0:
            self._configuration.wait_for_shutdown(deadline)
            self._task_runner.wait_for_done(
                min(25, deadline.remaining_milliseconds())
            )
            if application is not None:
                application.processEvents()
        configuration_report = self._configuration.wait_for_shutdown(deadline)
        reports.append(configuration_report)
        if configuration_report.ok:
            self._task_runner.request_shutdown()
        if not self._task_runner.wait_for_done(
            deadline.remaining_milliseconds()
        ):
            reports.append(ShutdownReport(("desktop-task-pool",)))
        if application is not None:
            application.processEvents()
        return ShutdownReport.combine(*reports)

    def _apply_config_changed(self, sections: set[str]) -> None:
        self._system.handle_config_changed(sections)
        self._settings.handle_config_changed(sections)
        self._connections.handle_config_changed(sections)
        self._speech.handle_config_changed(sections)
        self._setup.handle_config_changed(sections)
        self._agent.handle_config_changed(sections)
        self._avatar.handle_config_changed(sections)
        self._conversation.handle_config_changed(sections)
        self._memory.handle_config_changed(sections)
        self._continuity.handle_config_changed(sections)

    def _emit_options_changed(self) -> None:
        self._settings.notify_options_changed()
        self._connections.notify_options_changed()
        self._setup.notify_options_changed()
