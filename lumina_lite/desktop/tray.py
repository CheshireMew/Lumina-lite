from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget


class TrayController:
    def __init__(
        self,
        *,
        app: QApplication,
        avatar_window: QWidget,
        control_window: QWidget,
    ) -> None:
        self._app = app
        self._avatar_window = avatar_window
        self._control_window = control_window
        self._tray = QSystemTrayIcon(_app_icon(), app)
        self._tray.setToolTip("Lumina Lite")
        self._tray.setContextMenu(self._build_menu())
        self._tray.show()

    def _build_menu(self) -> QMenu:
        menu = QMenu()

        open_chat = QAction("打开聊天", menu)
        open_chat.triggered.connect(self._control_window.show)
        menu.addAction(open_chat)

        toggle_avatar = QAction("显示/隐藏角色", menu)
        toggle_avatar.triggered.connect(self._toggle_avatar)
        menu.addAction(toggle_avatar)

        quit_action = QAction("退出", menu)
        quit_action.triggered.connect(self._app.quit)
        menu.addAction(quit_action)

        return menu

    def _toggle_avatar(self) -> None:
        if self._avatar_window.isVisible():
            self._avatar_window.hide()
        else:
            self._avatar_window.show()


def _app_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setBrush(QColor("#f472b6"))
    painter.setPen(Qt.NoPen)
    painter.drawEllipse(6, 6, 52, 52)
    painter.setPen(QPen(QColor("white"), 5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.drawEllipse(19, 18, 26, 28)
    painter.drawArc(15, 21, 20, 23, 80 * 16, 230 * 16)
    painter.drawArc(29, 21, 20, 23, -130 * 16, 230 * 16)
    painter.drawLine(32, 18, 32, 47)
    painter.end()
    return QIcon(pixmap)
