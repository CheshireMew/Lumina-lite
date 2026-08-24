from __future__ import annotations

import ctypes
import logging
import sys
from collections.abc import Callable
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication

logger = logging.getLogger("lumina_lite.desktop.hotkeys")

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000

DEFAULT_GLOBAL_HOTKEYS: tuple[tuple[int, str, int], ...] = (
    (0x4C01, "open_chat", 0x20),  # Ctrl+Alt+Space
    (0x4C02, "toggle_voice", ord("M")),
    (0x4C03, "stop_speech", ord("S")),
    (0x4C04, "toggle_avatar", ord("A")),
)


class WindowsGlobalHotkeys(QAbstractNativeEventFilter):
    """Registers stable application-wide shortcuts through the Windows API."""

    def __init__(
        self,
        *,
        open_chat: Callable[[], None],
        toggle_voice: Callable[[], None],
        stop_speech: Callable[[], None],
        toggle_avatar: Callable[[], None],
    ) -> None:
        super().__init__()
        self._callbacks = {
            "open_chat": open_chat,
            "toggle_voice": toggle_voice,
            "stop_speech": stop_speech,
            "toggle_avatar": toggle_avatar,
        }
        self._registered: dict[int, str] = {}
        self._installed = False

    @property
    def registered_actions(self) -> tuple[str, ...]:
        return tuple(self._registered.values())

    def configure(self, enabled: bool) -> tuple[str, ...]:
        self.stop()
        if not enabled or sys.platform != "win32":
            return ()
        application = QCoreApplication.instance()
        if application is None:
            return ()
        application.installNativeEventFilter(self)
        self._installed = True
        failed: list[str] = []
        user32 = ctypes.windll.user32
        for hotkey_id, action, virtual_key in DEFAULT_GLOBAL_HOTKEYS:
            registered = bool(
                user32.RegisterHotKey(
                    None,
                    hotkey_id,
                    MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
                    virtual_key,
                )
            )
            if registered:
                self._registered[hotkey_id] = action
            else:
                failed.append(action)
        if failed:
            logger.warning(
                "GLOBAL HOTKEY REGISTRATION CONFLICT | actions=%s",
                ",".join(failed),
            )
        return tuple(failed)

    def stop(self) -> None:
        if sys.platform == "win32":
            user32 = ctypes.windll.user32
            for hotkey_id in tuple(self._registered):
                user32.UnregisterHotKey(None, hotkey_id)
        self._registered.clear()
        if self._installed:
            application = QCoreApplication.instance()
            if application is not None:
                application.removeNativeEventFilter(self)
            self._installed = False

    def nativeEventFilter(self, event_type: bytes, message: int) -> tuple[bool, int]:
        del event_type
        if sys.platform != "win32":
            return False, 0
        try:
            native_message = wintypes.MSG.from_address(int(message))
        except (TypeError, ValueError):
            return False, 0
        if native_message.message != WM_HOTKEY:
            return False, 0
        action = self._registered.get(int(native_message.wParam))
        callback = self._callbacks.get(action or "")
        if callback is None:
            return False, 0
        callback()
        return True, 0
