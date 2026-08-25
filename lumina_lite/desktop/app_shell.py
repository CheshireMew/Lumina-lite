from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.avatar.registry import resolve_startup_available_avatar
from lumina_lite.avatar.sprite_player import SpritePlayer
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.companion.runtime_service_graph import RuntimeServiceGraph
from lumina_lite.config.service import ConfigService
from lumina_lite.contracts.events import EventBus, EventType, RuntimeEvent
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.avatar_window import AvatarWindow
from lumina_lite.desktop.event_bridge import QtEventBridge
from lumina_lite.desktop.global_hotkeys import WindowsGlobalHotkeys
from lumina_lite.desktop.qml_window import QmlControlWindow
from lumina_lite.desktop.quit_coordinator import ApplicationQuitCoordinator
from lumina_lite.desktop.tray import TrayController
from lumina_lite.diagnostics import (
    config_revision,
    configure_file_logging,
    developer_json,
    install_global_exception_logging,
    runtime_environment_snapshot,
)
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport
from lumina_lite.smoke_flags import smoke_duration_ms

logger = logging.getLogger("lumina_lite.app")
APPLICATION_SHUTDOWN_TIMEOUT_MS = 30_000


class DesktopShell:
    def __init__(
        self,
        *,
        config_service: ConfigService | None = None,
        app: QApplication | None = None,
    ) -> None:
        self.config_service = config_service or ConfigService.load()
        self.config = self.config_service.config
        self.log_path = configure_file_logging(self.config.app.data_dir)
        self.crash_log_path = install_global_exception_logging(self.config.app.data_dir)
        existing_app = app if app is not None else QApplication.instance()
        if existing_app is None:
            self.app = QApplication(sys.argv)
        elif isinstance(existing_app, QApplication):
            self.app = existing_app
        else:
            raise RuntimeError("Lumina Lite requires a QApplication instance.")
        self.events = EventBus()
        self.avatar_resolution = resolve_startup_available_avatar(
            self.config.companion.avatar_id,
            self.config.app.data_dir,
        )
        if self.avatar_resolution.recovered:
            logger.warning(
                "AVATAR STARTUP RECOVERED | requested=%s | active=%s | "
                "reason=%s | detail=%s",
                self.avatar_resolution.requested_avatar_id,
                self.avatar_resolution.active_avatar_id or "placeholder",
                self.avatar_resolution.recovery_reason,
                self.avatar_resolution.recovery_detail,
            )
        self.avatar_director = AvatarDirector(
            self.events,
            sprite_player=SpritePlayer(self.avatar_resolution.manifest),
        )
        service_graph = RuntimeServiceGraph.create(
            config=self.config,
            events=self.events,
            avatar=self.avatar_resolution,
        )
        self.memory = service_graph.memory
        self.providers = service_graph.providers
        logger.info(
            "APPLICATION STARTUP\n%s",
            developer_json(
                {
                    "app_name": self.config.app.name,
                    "language": self.config.app.language,
                    "config_path": self.config_service.path,
                    "config_revision": config_revision(self.config),
                    "data_dir": self.config.app.data_dir,
                    "log_path": self.log_path,
                    "crash_log_path": self.crash_log_path,
                    "environment": runtime_environment_snapshot(Path(__file__).resolve().parents[2]),
                    "configured_avatar_id": self.config.companion.avatar_id,
                    "active_avatar_id": (
                        self.avatar_resolution.active_avatar_id
                        or "placeholder"
                    ),
                    "avatar_recovery_reason": (
                        self.avatar_resolution.recovery_reason
                    ),
                    "agent_mode": self.config.agent.mode,
                    "execution_cli": self.config.agent.cli_id,
                    "execution_auth_mode": self.config.agent.auth_mode,
                    "workspace_root": self.config.agent.workspace_root,
                    "providers": self.providers.capability_status(),
                    "execution_cli_status": {"cli_id": self.config.agent.cli_id},
                }
            ),
        )
        self.runtime = CompanionRuntime(
            config_service=self.config_service,
            event_bus=self.events,
            service_graph=service_graph,
            avatar_director=self.avatar_director,
        )
        self.avatar_playback = AvatarPlaybackController(display_name=self.avatar_director.display_name)
        self.avatar_window = AvatarWindow(
            always_on_top=self.config.desktop.avatar_always_on_top,
            on_double_click=self.show_control_window,
            on_toggle_voice=lambda: self.control_window.bridge.conversation.toggleVoice(),
            on_stop_speech=lambda: self.control_window.bridge.conversation.stopSpeech(),
            on_send_message=lambda message: self._send_avatar_message(message),
            on_open_tasks=self._open_latest_agent_task,
            on_answer_permission=lambda answer: self.control_window.bridge.agent.answerPermission(answer),
            playback=self.avatar_playback,
            display_name=self.avatar_director.display_name,
            language=self.config.app.language,
        )
        self.tray: TrayController | None = None
        self.control_window = QmlControlWindow(
            runtime=self.runtime,
            playback=self.avatar_playback,
            avatar_resolution=self.avatar_resolution,
            can_hide_to_tray=lambda: bool(
                self.tray is not None
                and self.tray.available
            ),
            request_application_quit=self.request_quit,
        )
        tray = TrayController(
            app=self.app,
            avatar_window=self.avatar_window,
            show_control_window=self.show_control_window,
            request_quit=self.request_quit,
            app_name=self.config.app.name,
            language=self.config.app.language,
        )
        self.tray = tray
        self.global_hotkeys = WindowsGlobalHotkeys(
            open_chat=self.show_control_window,
            toggle_voice=lambda: self.control_window.bridge.conversation.toggleVoice(),
            stop_speech=lambda: self.control_window.bridge.conversation.stopSpeech(),
            toggle_avatar=self.toggle_avatar_window,
        )
        self.app.setQuitOnLastWindowClosed(not tray.available)
        self._shell_event_bridge = QtEventBridge()
        self._shell_event_bridge.event_received.connect(self._handle_runtime_event)
        self.events.subscribe(self.avatar_playback.post_event)
        self.events.subscribe(self.control_window.post_event)
        self.events.subscribe(self._post_shell_event)
        self._shutdown_report: ShutdownReport | None = None
        self._shutdown_requested = False
        self._quit_coordinator = ApplicationQuitCoordinator(
            app=self.app,
            request_shutdown=self._request_shutdown_domains,
            wait_for_shutdown=self._wait_for_shutdown_domains,
            commit_quit=self.app.quit,
            language=lambda: self.config.app.language,
            on_terminal=self._record_shutdown_report,
            timeout_ms=APPLICATION_SHUTDOWN_TIMEOUT_MS,
            parent=self.app,
        )
        self.app.aboutToQuit.connect(
            self._quit_coordinator.ensure_shutdown_requested
        )

    def run(self) -> int:
        self._show_initial_windows()
        self._configure_global_hotkeys()
        self.runtime.start()
        smoke_ms = smoke_duration_ms()
        if smoke_ms > 0:
            self.control_window.exercise_overlays_for_smoke(smoke_ms)
            QTimer.singleShot(smoke_ms, self.request_quit)
        return self.app.exec()

    def _show_initial_windows(self) -> None:
        if self.config.desktop.start_avatar_window:
            self.avatar_window.show()
        if self.config.desktop.start_control_window:
            self.control_window.show()
        if (
            not self.config.desktop.start_avatar_window
            and not self.config.desktop.start_control_window
            and not (self.tray is not None and self.tray.available)
        ):
            logger.warning(
                "No startup window was configured and the system tray is "
                "unavailable; opening the control window to keep the app reachable."
            )
            self.control_window.show()

    def shutdown(self) -> ShutdownReport:
        if self._shutdown_report is not None:
            return self._shutdown_report
        logger.info("APPLICATION SHUTDOWN requested")
        started_at = time.monotonic()
        deadline = ShutdownDeadline.after_milliseconds(
            APPLICATION_SHUTDOWN_TIMEOUT_MS
        )
        self._request_shutdown_domains()
        report = self._wait_for_shutdown_domains(deadline)
        self._record_shutdown_report(report)
        elapsed_ms = round((time.monotonic() - started_at) * 1000)
        if report.ok:
            logger.info(
                "APPLICATION SHUTDOWN COMPLETE | elapsed_ms=%s",
                elapsed_ms,
            )
        else:
            logger.critical(
                "APPLICATION SHUTDOWN INCOMPLETE | elapsed_ms=%s | "
                "lingering_workers=%s",
                elapsed_ms,
                ",".join(report.lingering_workers),
            )
        return report

    def request_quit(self) -> None:
        self._quit_coordinator.request_quit()

    def _request_shutdown_domains(self) -> None:
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        # Every domain receives cancellation before any domain begins waiting.
        # Avatar decoding and desktop work own separate pools and are drained in
        # that order before the runtime services are closed.
        self.avatar_playback.stop()
        global_hotkeys = getattr(self, "global_hotkeys", None)
        if global_hotkeys is not None:
            global_hotkeys.stop()
        self.control_window.request_shutdown()
        self.runtime.prepare_for_shutdown()

    def _wait_for_shutdown_domains(
        self,
        deadline: ShutdownDeadline,
    ) -> ShutdownReport:
        desktop_report = self.control_window.wait_for_shutdown(deadline)
        if not desktop_report.ok:
            return desktop_report
        if not self.avatar_playback.wait_for_done(
            deadline.remaining_milliseconds()
        ):
            return ShutdownReport(("avatar-frame-decoder",))
        self.runtime.request_shutdown()
        runtime_report = self.runtime.wait_for_shutdown(deadline)
        return ShutdownReport.combine(desktop_report, runtime_report)

    def _record_shutdown_report(self, report: ShutdownReport) -> None:
        self._shutdown_report = report

    def show_control_window(self) -> None:
        if self.control_window.isMinimized():
            self.control_window.restore_from_minimized()
        else:
            self.control_window.show()
        self.control_window.raise_()
        self.control_window.activateWindow()

    def toggle_avatar_window(self) -> None:
        tray = self.tray
        if tray is not None:
            tray.toggle_avatar()
        elif self.avatar_window.isVisible():
            self.avatar_window.hide()
        else:
            self.avatar_window.show()

    def _send_avatar_message(self, message: str) -> bool:
        accepted = self.control_window.bridge.conversation.sendMessage(message)
        if accepted:
            self.avatar_window.show_speech(
                self.control_window.bridge.system_bridge.i18n.t(
                    "avatar.quick.sent"
                ),
                duration_ms=2_500,
            )
        return accepted

    def _open_latest_agent_task(self) -> None:
        tasks = self.runtime.active_agent_tasks()
        if not tasks:
            history = self.runtime.agent_task_history(page=1, page_size=1)
            raw_items = history.get("items") if isinstance(history, dict) else []
            tasks = [dict(item) for item in raw_items if isinstance(item, dict)]
        if tasks:
            self.control_window.bridge.agent.showAgentTaskDetail(
                str(tasks[-1].get("task_id") or "")
            )
        self.show_control_window()

    def _configure_global_hotkeys(self) -> None:
        failed = self.global_hotkeys.configure(
            self.config.desktop.global_hotkeys_enabled
        )
        if not failed:
            return
        tr = self.control_window.bridge.system_bridge.i18n
        self.control_window.bridge.system_bridge.show_toast(
            "error",
            tr.t("settings.global_hotkeys.conflict.title"),
            tr.t(
                "settings.global_hotkeys.conflict.detail",
                actions=", ".join(failed),
            ),
        )

    def _handle_runtime_event(self, event: RuntimeEvent) -> None:
        if event.type is EventType.AGENT_CLI_PERMISSION_REQUIRED:
            self.avatar_window.handle_event(event)
            self.avatar_window.show_speech(
                self.control_window.bridge.system_bridge.i18n.t(
                    "avatar.quick.permission_pending"
                )
            )
            return
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED:
            self.avatar_window.show_speech(str(event.payload.get("content") or ""))
            return
        if event.type is EventType.CONTINUITY_DELIVERY_PRESENTED:
            if bool(event.payload.get("desktop_notifications")):
                tray = self.tray
                if tray is not None:
                    tray.show_message(
                        self.avatar_director.display_name,
                        str(event.payload.get("speech") or ""),
                    )
            return
        if event.type is not EventType.CONFIG_CHANGED:
            return
        self.config = self.runtime.config
        self.log_path = configure_file_logging(self.config.app.data_dir)
        self.crash_log_path = install_global_exception_logging(self.config.app.data_dir)
        logger.info(
            "APPLICATION CONFIG APPLIED\n%s",
            developer_json(
                {
                    "language": self.config.app.language,
                    "avatar_id": self.config.companion.avatar_id,
                    "agent_mode": self.config.agent.mode,
                    "execution_cli": self.config.agent.cli_id,
                    "chat_profile_id": self.config.ai.chat_profile_id,
                    "execution_profile_id": self.config.ai.execution_profile_id,
                }
            ),
        )
        tray = self.tray
        if tray is not None:
            tray.set_language(self.config.app.language)
            tray.set_app_name(self.config.app.name)
        self.control_window.set_app_name(self.config.app.name)
        self.avatar_window.set_always_on_top(self.config.desktop.avatar_always_on_top)
        self.avatar_window.set_language(self.config.app.language)
        self._configure_global_hotkeys()

    def _post_shell_event(self, event: RuntimeEvent) -> None:
        if event.type in {
            EventType.CONFIG_CHANGED,
            EventType.ASSISTANT_MESSAGE_FINISHED,
            EventType.CONTINUITY_DELIVERY_PRESENTED,
            EventType.AGENT_CLI_PERMISSION_REQUIRED,
        }:
            self._shell_event_bridge.post(event)
