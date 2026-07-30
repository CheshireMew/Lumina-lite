from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QMetaObject, QObject, QRect, QSize, QTimer, QUrl
from PySide6.QtGui import QGuiApplication, QImage, QWindow
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow
from PySide6.QtQuickControls2 import QQuickStyle

from lumina_lite.avatar.registry import AvatarResolution
from lumina_lite.companion.events import RuntimeEvent
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.qml_bridge import QmlBridge
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport


class QmlControlWindow(QObject):
    """Owns the single Qt Quick desktop surface and its Python bridge."""

    _SMOKE_OVERLAYS = (
        "settings",
        "connections",
        "memory",
        "state",
        "logs",
        "history",
        "setup",
        "",
    )
    _OVERLAY_STATE_PROPERTIES = {
        "settingsView": ("tab",),
        "connectionsView": ("selectedIndex",),
        "memoryView": ("tab", "categoryFilter", "showArchived"),
        "setupWizard": ("step",),
    }

    def __init__(
        self,
        *,
        runtime: CompanionRuntime,
        playback: AvatarPlaybackController,
        avatar_resolution: AvatarResolution | None = None,
        can_hide_to_tray: Callable[[], bool] | None = None,
        quit_application: Callable[[], None] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._reload_pending = False
        self._shutting_down = False
        self._can_hide_to_tray = can_hide_to_tray or (lambda: False)
        self._quit_application = quit_application or self._default_quit
        self.bridge = QmlBridge(
            runtime=runtime,
            playback=playback,
            avatar_resolution=avatar_resolution,
            parent=self,
        )
        QQuickStyle.setStyle("Basic")
        self.bridge.system_bridge.windowActionRequested.connect(self._handle_window_action)
        self.bridge.system_bridge.languageChanged.connect(self._schedule_qml_reload)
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
        ui_state = self._capture_ui_state(old_window)
        new_engine, new_window = self._create_qml_window()
        new_window.setTitle(self.bridge.system_bridge.app_name)
        self._apply_screen_constrained_geometry(new_window, preferred=geometry)
        old_window.hide()
        self.engine = new_engine
        self.window = new_window
        self._restore_ui_state(new_window, ui_state)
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

    def _capture_ui_state(self, window: QQuickWindow) -> dict[str, object]:
        state: dict[str, object] = {
            "overlay": str(window.property("overlay") or ""),
            "overlay_stack": _to_python_variant(window.property("overlayStack")) or [],
            "motion_open": bool(window.property("motionOpen")),
        }
        composer = window.findChild(QObject, "messageComposer")
        if composer is not None:
            state["composer"] = {
                "text": str(composer.property("text") or ""),
                "cursor_position": int(composer.property("cursorPosition") or 0),
                "active_focus": bool(composer.property("activeFocus")),
            }
        loader = window.findChild(QObject, "overlayLoader")
        item = loader.property("item") if loader is not None else None
        if isinstance(item, QObject):
            item_name = item.objectName()
            properties = self._OVERLAY_STATE_PROPERTIES.get(item_name, ())
            state["overlay_item"] = {
                "object_name": item_name,
                "properties": {
                    name: _to_python_variant(item.property(name)) for name in properties
                },
            }
        return state

    def _restore_ui_state(
        self,
        window: QQuickWindow,
        state: dict[str, object],
    ) -> None:
        raw_overlay_stack = state.get("overlay_stack")
        overlay_stack = (
            list(raw_overlay_stack)
            if isinstance(raw_overlay_stack, (list, tuple))
            else []
        )
        window.setProperty("overlayStack", overlay_stack)
        window.setProperty("overlay", str(state.get("overlay") or ""))
        window.setProperty("motionOpen", bool(state.get("motion_open")))
        composer_state = state.get("composer")
        composer = window.findChild(QObject, "messageComposer")
        if isinstance(composer_state, dict) and composer is not None:
            text = str(composer_state.get("text") or "")
            composer.setProperty("text", text)
            cursor_position = max(
                0,
                min(int(composer_state.get("cursor_position") or 0), len(text)),
            )
            composer.setProperty("cursorPosition", cursor_position)
            if bool(composer_state.get("active_focus")):
                QTimer.singleShot(
                    0,
                    lambda target=composer: QMetaObject.invokeMethod(
                        target,
                        "forceActiveFocus",
                    ),
                )
        overlay_state = state.get("overlay_item")
        if isinstance(overlay_state, dict):
            self._restore_overlay_item_state(window, overlay_state, attempts=8)

    def _restore_overlay_item_state(
        self,
        window: QQuickWindow,
        state: dict[str, object],
        *,
        attempts: int,
    ) -> None:
        if self._shutting_down or self.window is not window:
            return
        loader = window.findChild(QObject, "overlayLoader")
        item = loader.property("item") if loader is not None else None
        expected_name = str(state.get("object_name") or "")
        if not isinstance(item, QObject) or item.objectName() != expected_name:
            if attempts > 0:
                QTimer.singleShot(
                    10,
                    lambda: self._restore_overlay_item_state(
                        window,
                        state,
                        attempts=attempts - 1,
                    ),
                )
            return
        properties = state.get("properties")
        if not isinstance(properties, dict):
            return
        for name, value in properties.items():
            item.setProperty(str(name), value)

    def _fit_initial_size_to_screen(self) -> None:
        self._apply_screen_constrained_geometry(self.window)

    @staticmethod
    def _apply_screen_constrained_geometry(
        window: QQuickWindow,
        *,
        preferred: QRect | None = None,
    ) -> None:
        screen = window.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        geometry = (
            constrain_window_geometry(preferred, available)
            if preferred is not None
            else initial_window_geometry(available)
        )
        window.setMinimumSize(
            QSize(
                min(900, geometry.width()),
                min(620, geometry.height()),
            )
        )
        window.setGeometry(geometry)

    def _handle_window_action(self, action: str) -> None:
        if action in {"close", "hide"}:
            if self._can_hide_to_tray():
                self.window.hide()
            else:
                self._quit_application()
        elif action == "minimize":
            self.window.showMinimized()
        elif action == "maximize":
            if self.window.visibility() == QWindow.Visibility.Maximized:
                self.window.showNormal()
            else:
                self.window.showMaximized()

    def show(self) -> None:
        self.window.show()

    def exercise_overlays_for_smoke(self, duration_ms: int) -> None:
        if duration_ms <= 0:
            return
        step_ms = max(1, duration_ms // (len(self._SMOKE_OVERLAYS) + 1))
        final_delay_ms = max(0, duration_ms - 1)
        for index, target in enumerate(self._SMOKE_OVERLAYS, start=1):
            delay_ms = min(final_delay_ms, step_ms * index)
            QTimer.singleShot(
                delay_ms,
                lambda target=target: self.window.setProperty(
                    "overlay",
                    target,
                ),
            )

    def hide(self) -> None:
        self.window.hide()

    def set_app_name(self, app_name: str) -> None:
        self.window.setTitle(app_name)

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

    def request_shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        self.bridge.request_shutdown()
        self.window.hide()

    def wait_for_shutdown(self, deadline: ShutdownDeadline) -> ShutdownReport:
        report = self.bridge.wait_for_shutdown(deadline)
        app = QGuiApplication.instance()
        if app is not None:
            # The QML engine must be destroyed before the context object it reads.
            # Reparenting for final shutdown prevents teardown bindings from seeing
            # a null `bridge` while the root QML tree is still alive.
            self.bridge.setParent(app)
        return report

    @staticmethod
    def _default_quit() -> None:
        app = QGuiApplication.instance()
        if app is not None:
            app.quit()


def initial_window_geometry(available: QRect) -> QRect:
    if available.width() <= 0 or available.height() <= 0:
        return QRect(available.x(), available.y(), 1, 1)
    width_margin = 48 if available.width() >= 900 + 48 else 0
    height_margin = 48 if available.height() >= 620 + 48 else 0
    width = min(1280, available.width() - width_margin)
    height = min(820, available.height() - height_margin)
    return QRect(
        available.x() + (available.width() - width) // 2,
        available.y() + (available.height() - height) // 2,
        width,
        height,
    )


def constrain_window_geometry(preferred: QRect, available: QRect) -> QRect:
    if available.width() <= 0 or available.height() <= 0:
        return QRect(available.x(), available.y(), 1, 1)
    width = min(max(1, preferred.width()), available.width())
    height = min(max(1, preferred.height()), available.height())
    maximum_x = available.x() + available.width() - width
    maximum_y = available.y() + available.height() - height
    return QRect(
        min(max(preferred.x(), available.x()), maximum_x),
        min(max(preferred.y(), available.y()), maximum_y),
        width,
        height,
    )


def _to_python_variant(value: object) -> object:
    to_variant = getattr(value, "toVariant", None)
    return to_variant() if callable(to_variant) else value
