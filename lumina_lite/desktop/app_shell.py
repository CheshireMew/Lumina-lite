from __future__ import annotations

import os
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.avatar.manifest import load_avatar_manifest
from lumina_lite.avatar.registry import resolve_avatar_manifest_path
from lumina_lite.avatar.sprite_player import SpritePlayer
from lumina_lite.companion.events import EventBus, EventType, RuntimeEvent
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.config.service import ConfigService
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.avatar_window import AvatarWindow
from lumina_lite.desktop.control_window import ControlWindow
from lumina_lite.desktop.tray import TrayController
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry


class DesktopShell:
    def __init__(self) -> None:
        self.config_service = ConfigService.load()
        self.config = self.config_service.config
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
            overflow_strategy=self.config.memory.overflow_strategy,
        )
        self.providers = ProviderRegistry(self.config)
        self.runtime = CompanionRuntime(
            config_service=self.config_service,
            event_bus=self.events,
            memory=self.memory,
            providers=self.providers,
            avatar_director=self.avatar_director,
        )
        self.avatar_playback = AvatarPlaybackController(display_name=avatar_manifest.display_name)
        self.avatar_window = AvatarWindow(
            always_on_top=self.config.desktop.avatar_always_on_top,
            on_double_click=self.show_control_window,
            playback=self.avatar_playback,
            display_name=avatar_manifest.display_name,
        )
        self.control_window = ControlWindow(runtime=self.runtime, playback=self.avatar_playback)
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
        self.tray.set_language(self.config.app.language)
        self.tray.set_app_name(self.config.app.name)
        self.avatar_window.set_always_on_top(self.config.desktop.avatar_always_on_top)
