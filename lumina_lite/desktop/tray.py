from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

from lumina_lite.desktop.i18n import translator


class TrayController:
    def __init__(
        self,
        *,
        app: QApplication,
        avatar_window: QWidget,
        show_control_window: Callable[[], None],
        request_quit: Callable[[], None],
        app_name: str,
        language: str = "zh-CN",
    ) -> None:
        self._app = app
        self._avatar_window = avatar_window
        self._show_control_window = show_control_window
        self._request_quit = request_quit
        self._app_name = app_name
        self._i18n = translator(language)
        self._tray = QSystemTrayIcon(_app_icon(), app)
        self._tray.setToolTip(self._app_name)
        self._tray.setContextMenu(self._build_menu())
        self._tray.activated.connect(self._handle_activation)
        self._system_available = bool(QSystemTrayIcon.isSystemTrayAvailable())
        if self._system_available:
            self._tray.show()

    @property
    def available(self) -> bool:
        return self._system_available and self._tray.isVisible()

    def set_language(self, language: str) -> None:
        self._i18n = translator(language)
        previous_menu = self._tray.contextMenu()
        self._tray.setContextMenu(self._build_menu())
        if previous_menu is not None:
            previous_menu.deleteLater()

    def set_app_name(self, app_name: str) -> None:
        self._app_name = app_name
        self._tray.setToolTip(app_name)

    def show_message(self, title: str, message: str) -> bool:
        if not self.available or not message.strip():
            return False
        self._tray.showMessage(
            title or self._app_name,
            message,
            QSystemTrayIcon.MessageIcon.Information,
            8_000,
        )
        return True

    def _build_menu(self) -> QMenu:
        menu = QMenu()

        open_chat = QAction(self._i18n.t("tray.open_chat"), menu)
        open_chat.triggered.connect(self._show_control_window)
        menu.addAction(open_chat)

        toggle_avatar = QAction(self._i18n.t("tray.toggle_avatar"), menu)
        toggle_avatar.triggered.connect(self._toggle_avatar)
        menu.addAction(toggle_avatar)

        quit_action = QAction(self._i18n.t("tray.quit"), menu)
        quit_action.triggered.connect(self._request_quit)
        menu.addAction(quit_action)

        return menu

    def _handle_activation(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self._show_control_window()

    def _toggle_avatar(self) -> None:
        if self._avatar_window.isVisible():
            self._avatar_window.hide()
        else:
            self._avatar_window.show()

    def toggle_avatar(self) -> None:
        self._toggle_avatar()


def _app_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#f472b6"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(6, 6, 52, 52)
    painter.setPen(
        QPen(
            QColor("white"),
            5,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    painter.drawEllipse(19, 18, 26, 28)
    painter.drawArc(15, 21, 20, 23, 80 * 16, 230 * 16)
    painter.drawArc(29, 21, 20, 23, -130 * 16, 230 * 16)
    painter.drawLine(32, 18, 32, 47)
    painter.end()
    return QIcon(pixmap)
