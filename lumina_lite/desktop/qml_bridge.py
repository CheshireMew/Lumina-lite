from __future__ import annotations

from PySide6.QtCore import Property, QObject

from lumina_lite.avatar.registry import AvatarResolution
from lumina_lite.companion.events import EventType, RuntimeEvent
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.event_bridge import QtEventBridge
from lumina_lite.desktop.qml_agent_bridge import QmlAgentBridge
from lumina_lite.desktop.qml_avatar_bridge import QmlAvatarBridge
from lumina_lite.desktop.qml_conversation_bridge import QmlConversationBridge
from lumina_lite.desktop.qml_memory_bridge import QmlMemoryBridge
from lumina_lite.desktop.qml_settings_bridge import QmlSettingsBridge
from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
from lumina_lite.desktop.task_runner import DesktopTaskRunner
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport


class QmlBridge(QObject):
    """Composes the QML domain bridges and routes runtime events."""

    def __init__(
        self,
        *,
        runtime: CompanionRuntime,
        playback: AvatarPlaybackController,
        avatar_resolution: AvatarResolution | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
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
        self._settings = QmlSettingsBridge(
            runtime=runtime,
            system=self._system,
            task_runner=self._task_runner,
            apply_config_changed=self._apply_config_changed,
            refresh_capabilities=lambda: self._agent.refresh_capabilities(),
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
        self._event_bridge = QtEventBridge(self)
        self._event_bridge.event_received.connect(self.handle_event)
        self._settings.load_catalogs()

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
    def memory(self) -> QmlMemoryBridge:
        return self._memory

    @Property(QObject, constant=True)
    def avatar(self) -> QmlAvatarBridge:
        return self._avatar

    def post_event(self, event: RuntimeEvent) -> None:
        self._event_bridge.post(event)

    def handle_event(self, event: RuntimeEvent) -> None:
        if self._shutdown_requested:
            return
        if event.type is EventType.CONFIG_CHANGED:
            sections = {
                str(value)
                for value in event.payload.get("sections", [])
                if isinstance(value, str)
            }
            self._apply_config_changed(sections)
            return
        self._agent.handle_event(event)
        self._avatar.handle_event(event)
        self._conversation.handle_event(event)
        self._memory.handle_event(event)

    def request_shutdown(self) -> None:
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        self._settings.request_shutdown()
        self._conversation.request_shutdown()
        self._agent.request_shutdown()
        self._memory.request_shutdown()
        self._task_runner.request_shutdown()

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        reports = [
            self._conversation.wait_for_shutdown(deadline),
            self._agent.wait_for_shutdown(deadline),
        ]
        if not self._task_runner.wait_for_done(
            deadline.remaining_milliseconds()
        ):
            reports.append(ShutdownReport(("desktop-task-pool",)))
        return ShutdownReport.combine(*reports)

    def _apply_config_changed(self, sections: set[str]) -> None:
        self._system.handle_config_changed(sections)
        self._settings.handle_config_changed(sections)
        self._agent.handle_config_changed(sections)
        self._avatar.handle_config_changed(sections)
        self._conversation.handle_config_changed(sections)
        self._memory.handle_config_changed(sections)
