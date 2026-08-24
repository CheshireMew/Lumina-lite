from __future__ import annotations

from PySide6.QtCore import Property, QObject, Signal, Slot

from lumina_lite.companion.runtime_contracts import MemoryRuntimePort
from lumina_lite.contracts.events import EventType, RuntimeEvent
from lumina_lite.desktop.memory_panel_controller import MemoryPanelController
from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
from lumina_lite.desktop.task_runner import DesktopTaskRunner, DesktopWorkLane

MEMORY_CHANGED_EVENTS = {
    EventType.MEMORY_INDEX_REBUILT,
    EventType.MEMORY_ITEM_CREATED,
    EventType.MEMORY_ITEM_PENDING,
    EventType.MEMORY_ITEM_CONFIRMED,
    EventType.MEMORY_ITEM_UPDATED,
    EventType.MEMORY_ITEM_ARCHIVED,
}


class QmlMemoryBridge(QObject):
    changed = Signal()
    createMemoryFinished = Signal(str, bool, str)

    def __init__(
        self,
        *,
        runtime: MemoryRuntimePort,
        system: QmlSystemBridge,
        task_runner: DesktopTaskRunner,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._panel = MemoryPanelController(
            runtime=runtime,
            translator=lambda: system.i18n,
            start_task=lambda token, work, complete: task_runner.start(
                token,
                work,
                complete,
                lane=DesktopWorkLane.IO,
            ),
            show_toast=system.show_toast,
            emit_changed=self.changed.emit,
            create_finished=self.createMemoryFinished.emit,
        )
        self.refreshMemory()

    @Property("QVariantList", notify=changed)  # type: ignore[arg-type]
    def memoryItems(self) -> list[dict[str, object]]:
        return self._panel.items

    @Property("QVariantMap", notify=changed)  # type: ignore[arg-type]
    def memorySnapshot(self) -> dict[str, str]:
        return self._panel.snapshot

    @Property("QVariantMap", notify=changed)  # type: ignore[arg-type]
    def conversationCurationRecovery(self) -> dict[str, object]:
        return self._panel.curation_recovery

    @Property(bool, notify=changed)
    def conversationCurationResetRunning(self) -> bool:
        return self._panel.curation_reset_running

    @Property(int, notify=changed)
    def memoryPage(self) -> int:
        return self._panel.page

    @Property(int, notify=changed)
    def memoryPageSize(self) -> int:
        return self._panel.page_size

    @Property(int, notify=changed)
    def memoryTotal(self) -> int:
        return self._panel.total

    @Property(bool, notify=changed)
    def memoryHasPrevious(self) -> bool:
        return self._panel.has_previous

    @Property(bool, notify=changed)
    def memoryHasNext(self) -> bool:
        return self._panel.has_next

    @Slot()
    def refreshMemory(self) -> None:
        self._panel.refresh()

    @Slot(str, str)
    def setMemoryFilters(self, status: str, category: str) -> None:
        self._panel.set_filters(status, category)

    @Slot()
    def previousMemoryPage(self) -> None:
        self._panel.previous_page()

    @Slot()
    def nextMemoryPage(self) -> None:
        self._panel.next_page()

    @Slot(str, str, str, result=str)
    def createMemory(self, category: str, content: str, scope_kind: str) -> str:
        return self._panel.create(category, content, scope_kind)

    @Slot(str)
    def confirmMemory(self, memory_id: str) -> None:
        self._panel.confirm(memory_id)

    @Slot(str)
    def archiveMemory(self, memory_id: str) -> None:
        self._panel.archive(memory_id)

    @Slot(str, str, str)
    def updateMemory(self, memory_id: str, content: str, scope_kind: str) -> None:
        self._panel.update(memory_id, content, scope_kind)

    @Slot()
    def confirmAllMemory(self) -> None:
        self._panel.confirm_all()

    @Slot()
    def archiveAllMemory(self) -> None:
        self._panel.archive_all()

    @Slot()
    def rebuildMemoryIndex(self) -> None:
        self._panel.rebuild_index()

    @Slot()
    def resetConversationCuration(self) -> None:
        self._panel.reset_conversation_curation()

    def request_shutdown(self) -> None:
        self._panel.request_shutdown()

    def handle_event(self, event: RuntimeEvent) -> None:
        if event.type in MEMORY_CHANGED_EVENTS:
            self.refreshMemory()

    def handle_config_changed(self, sections: set[str]) -> None:
        if "memory" in sections or "memory-content" in sections:
            self.refreshMemory()
        elif sections:
            self.changed.emit()
