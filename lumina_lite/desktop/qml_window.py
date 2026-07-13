from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QTimer, QUrl
from PySide6.QtGui import QGuiApplication, QImage, QWindow
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow
from PySide6.QtQuickControls2 import QQuickStyle

from lumina_lite.companion.events import RuntimeEvent
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.qml_bridge import QmlBridge


class QmlControlWindow(QObject):
    """Owns the single Qt Quick desktop surface and its Python bridge."""

    def __init__(
        self,
        *,
        runtime: CompanionRuntime,
        playback: AvatarPlaybackController,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._reload_pending = False
        self._shutting_down = False
        self.bridge = QmlBridge(runtime=runtime, playback=playback, parent=self)
        QQuickStyle.setStyle("Basic")
        self.bridge.windowActionRequested.connect(self._handle_window_action)
        self.bridge.languageChanged.connect(self._schedule_qml_reload)
        self.engine, self.window = self._create_qml_window()
        self.window.setTitle(runtime.config.app.name)
        self._fit_initial_size_to_screen()

    def _create_qml_window(self) -> tuple[QQmlApplicationEngine, QQuickWindow]:
        engine = QQmlApplicationEngine(self)
        engine.rootContext().setContextProperty("bridge", self.bridge)
        qml_path = Path(__file__).resolve().with_name("qml") / "Main.qml"
        engine.load(QUrl.fromLocalFile(str(qml_path)))
        roots = engine.rootObjects()
        if not roots or not isinstance(roots[0], QQuickWindow):
            engine.deleteLater()
            raise RuntimeError(f"Failed to load Lumina QML window: {qml_path}")
        return engine, roots[0]

    def _schedule_qml_reload(self) -> None:
        if self._reload_pending or self._shutting_down:
            return
        self._reload_pending = True
        QTimer.singleShot(0, self._reload_qml)

    def _reload_qml(self) -> None:
        self._reload_pending = False
        if self._shutting_down:
            return
        old_engine = self.engine
        old_window = self.window
        geometry = old_window.geometry()
        visibility = old_window.visibility()
        was_visible = old_window.isVisible()
        new_engine, new_window = self._create_qml_window()
        new_window.setTitle(str(self.bridge.appName))
        new_window.setGeometry(geometry)
        old_window.hide()
        self.engine = new_engine
        self.window = new_window
        if was_visible:
            if visibility == QWindow.Visibility.Maximized:
                new_window.showMaximized()
            elif visibility == QWindow.Visibility.Minimized:
                new_window.showMinimized()
            elif visibility == QWindow.Visibility.FullScreen:
                new_window.showFullScreen()
            else:
                new_window.show()
        old_engine.deleteLater()

    def _fit_initial_size_to_screen(self) -> None:
        screen = self.window.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        width = max(900, min(1280, available.width() - 48))
        height = max(620, min(820, available.height() - 48))
        self.window.resize(width, height)
        self.window.setX(available.x() + (available.width() - width) // 2)
        self.window.setY(available.y() + (available.height() - height) // 2)

    def _handle_window_action(self, action: str) -> None:
        if action in {"close", "hide"}:
            self.window.hide()
        elif action == "minimize":
            self.window.showMinimized()
        elif action == "maximize":
            if self.window.visibility() == QWindow.Visibility.Maximized:
                self.window.showNormal()
            else:
                self.window.showMaximized()

    def show(self) -> None:
        self.window.show()

    def hide(self) -> None:
        self.window.hide()

    def raise_(self) -> None:
        self.window.raise_()

    def activateWindow(self) -> None:
        self.window.requestActivate()

    def isMinimized(self) -> bool:
        return self.window.visibility() == QWindow.Visibility.Minimized

    def showNormal(self) -> None:
        self.window.showNormal()

    def isVisible(self) -> bool:
        return self.window.isVisible()

    def grab(self) -> QImage:
        return self.window.grabWindow()

    def post_event(self, event: RuntimeEvent) -> None:
        self.bridge.post_event(event)

    def shutdown(self) -> None:
        self._shutting_down = True
        self.bridge.shutdown()
        self.window.hide()
        app = QGuiApplication.instance()
        if app is not None:
            # The QML engine must be destroyed before the context object it reads.
            # Reparenting for final shutdown prevents teardown bindings from seeing
            # a null `bridge` while the root QML tree is still alive.
            self.bridge.setParent(app)
