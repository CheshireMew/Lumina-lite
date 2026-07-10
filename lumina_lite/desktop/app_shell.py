from __future__ import annotations

import os
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.avatar.manifest import load_avatar_manifest
from lumina_lite.avatar.registry import resolve_avatar_manifest_path
from lumina_lite.avatar.sprite_player import SpritePlayer
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.config.loader import load_config
from lumina_lite.desktop.avatar_window import AvatarWindow
from lumina_lite.desktop.control_window import ControlWindow
from lumina_lite.desktop.tray import TrayController
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry


class DesktopShell:
    def __init__(self) -> None:
        self.config = load_config()
        self.app = QApplication.instance() or QApplication(sys.argv)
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
            config=self.config,
            event_bus=self.events,
            memory=self.memory,
            providers=self.providers,
            avatar_director=self.avatar_director,
        )
        self.avatar_window = AvatarWindow(
            always_on_top=self.config.desktop.avatar_always_on_top,
            on_double_click=lambda: self.control_window.show(),
        )
        self.control_window = ControlWindow(runtime=self.runtime)
        self.tray = TrayController(
            app=self.app,
            avatar_window=self.avatar_window,
            control_window=self.control_window,
            language=self.config.app.language,
        )
        self.events.subscribe(self.avatar_window.post_event)
        self.events.subscribe(self.control_window.post_event)
        self.app.aboutToQuit.connect(self.control_window.shutdown)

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
