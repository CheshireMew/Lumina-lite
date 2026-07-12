from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.avatar.manifest import load_avatar_manifest
from lumina_lite.avatar.registry import resolve_avatar_manifest_path
from lumina_lite.avatar.sprite_player import SpritePlayer
from lumina_lite.companion.events import EventBus, EventType, RuntimeEvent
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.config.service import ConfigService
from lumina_lite.config.cli_catalog import cli_snapshot, get_cli_definition
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.avatar_window import AvatarWindow
from lumina_lite.desktop.qml_window import QmlControlWindow
from lumina_lite.desktop.tray import TrayController
from lumina_lite.diagnostics import (
    configure_file_logging,
    config_revision,
    developer_json,
    install_global_exception_logging,
    runtime_environment_snapshot,
)
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry

logger = logging.getLogger("lumina_lite.app")


class DesktopShell:
    def __init__(self) -> None:
        self.config_service = ConfigService.load()
        self.config = self.config_service.config
        self.log_path = configure_file_logging(self.config.app.data_dir)
        self.crash_log_path = install_global_exception_logging(self.config.app.data_dir)
        existing_app = QApplication.instance()
        if existing_app is None:
            self.app = QApplication(sys.argv)
        elif isinstance(existing_app, QApplication):
            self.app = existing_app
        else:
            raise RuntimeError("Lumina Lite requires a QApplication instance.")
        self.app.setQuitOnLastWindowClosed(False)
        self.events = EventBus()
        avatar_manifest_path = resolve_avatar_manifest_path(self.config.companion.character_id)
        avatar_manifest = load_avatar_manifest(avatar_manifest_path)
        self.avatar_director = AvatarDirector(
            self.events,
            sprite_player=SpritePlayer(avatar_manifest),
        )
        self.memory = MemoryService(
            store=MarkdownMemoryStore(self.config.memory.path),
            event_bus=self.events,
            recent_turn_limit=self.config.memory.recent_turn_limit,
        )
        self.providers = ProviderRegistry(self.config)
        cli_definition = get_cli_definition(self.config.agent.cli_id)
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
                    "character_id": self.config.companion.character_id,
                    "agent_mode": self.config.agent.mode,
                    "execution_cli": self.config.agent.cli_id,
                    "execution_auth_mode": self.config.agent.auth_mode,
                    "workspace_root": self.config.agent.workspace_root,
                    "providers": self.providers.capability_status(),
                    "execution_cli_status": (
                        cli_snapshot(cli_definition) if cli_definition is not None else {}
                    ),
                }
            ),
        )
        self.runtime = CompanionRuntime(
            config_service=self.config_service,
            event_bus=self.events,
            memory=self.memory,
            providers=self.providers,
            avatar_director=self.avatar_director,
        )
        self.avatar_playback = AvatarPlaybackController(display_name=self.avatar_director.display_name)
        self.avatar_window = AvatarWindow(
            always_on_top=self.config.desktop.avatar_always_on_top,
            on_double_click=self.show_control_window,
            playback=self.avatar_playback,
            display_name=self.avatar_director.display_name,
        )
        self.control_window = QmlControlWindow(runtime=self.runtime, playback=self.avatar_playback)
        self.tray = TrayController(
            app=self.app,
            avatar_window=self.avatar_window,
            show_control_window=self.show_control_window,
            app_name=self.config.app.name,
            language=self.config.app.language,
        )
        self.events.subscribe(self.avatar_playback.post_event)
        self.events.subscribe(self.control_window.post_event)
        self.events.subscribe(self._handle_runtime_event)
        self.app.aboutToQuit.connect(self.shutdown)

    def run(self) -> int:
        if self.config.desktop.start_avatar_window:
            self.avatar_window.show()
        if self.config.desktop.start_control_window:
            self.control_window.show()
        self.runtime.start()
        smoke_ms = int(os.environ.get("LUMINA_LITE_SMOKE_MS", "0") or "0")
        if smoke_ms > 0:
            QTimer.singleShot(smoke_ms, self.app.quit)
        return self.app.exec()

    def shutdown(self) -> None:
        logger.info("APPLICATION SHUTDOWN requested")
        self.control_window.shutdown()
        self.avatar_playback.stop()
        self.runtime.shutdown()

    def show_control_window(self) -> None:
        if self.control_window.isMinimized():
            self.control_window.showNormal()
        else:
            self.control_window.show()
        self.control_window.raise_()
        self.control_window.activateWindow()

    def _handle_runtime_event(self, event: RuntimeEvent) -> None:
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
                    "character_id": self.config.companion.character_id,
                    "agent_mode": self.config.agent.mode,
                    "execution_cli": self.config.agent.cli_id,
                    "chat_profile_id": self.config.ai.chat_profile_id,
                    "execution_profile_id": self.config.ai.execution_profile_id,
                }
            ),
        )
        self.tray.set_language(self.config.app.language)
        self.tray.set_app_name(self.config.app.name)
        self.avatar_window.set_always_on_top(self.config.desktop.avatar_always_on_top)
