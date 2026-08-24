from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from lumina_lite.contracts.events import RuntimeEvent


class QtEventBridge(QObject):
    event_received = Signal(object)

    def post(self, event: RuntimeEvent) -> None:
        self.event_received.emit(event)
