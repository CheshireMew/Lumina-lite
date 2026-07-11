from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from functools import lru_cache
from typing import Protocol

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from lumina_lite.avatar.manifest import load_avatar_manifest
from lumina_lite.avatar.registry import resolve_avatar_manifest_path
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.desktop.i18n import translator


class _MemoryTaskSignals(QObject):
    completed = Signal(int, object, str)


class _MemoryTask(QRunnable):
    def __init__(self, *, generation: int, work: Callable[[], object]) -> None:
        super().__init__()
        self._generation = generation
        self._work = work
        self.signals = _MemoryTaskSignals()

    @Slot()
    def run(self) -> None:
        try:
            result = self._work()
            error = ""
        except Exception as exc:
            result = None
            error = str(exc)
        self.signals.completed.emit(self._generation, result, error)


class MemoryDialog(QDialog):
    def __init__(self, *, runtime: CompanionRuntime, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._i18n = translator(runtime.config.app.language)
        self._active_task: _MemoryTask | None = None
        self._active_task_generation = 0
        self._active_task_success: Callable[[object], None] | None = None
        self._refresh_generation = 0
        self._refresh_pending = False
        self._all_memory_items: list[dict[str, str]] = []
        self.setWindowTitle(self._i18n.t("memory.title"))
        self.resize(860, 620)
        self.setMinimumSize(560, 420)
        self.setSizeGripEnabled(True)
        self.setStyleSheet(
            """
            QDialog {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(30, 20, 40, 245), stop:1 rgba(45, 20, 60, 250));
                color: #e5e7eb;
                font-family: "Microsoft YaHei", "Segoe UI";
            }
            QLabel#memoryTitle {
                color: #ffffff;
                font-size: 19px;
                font-weight: 800;
            }
            QLabel#memorySubtitle {
                color: rgba(255, 255, 255, 125);
                font-size: 12px;
            }
            QLabel {
                color: #e5e7eb;
                font-weight: 650;
            }
            QTextEdit, QComboBox {
                border: 1px solid rgba(244, 114, 182, 55);
                border-radius: 10px;
                background: rgba(15, 23, 42, 105);
                color: #f9fafb;
                selection-background-color: #db2777;
                padding: 8px;
            }
            QPushButton {
                min-height: 34px;
                padding: 0 14px;
                border-radius: 10px;
                border: 1px solid rgba(244, 114, 182, 70);
                background: rgba(236, 72, 153, 38);
                color: #fce7f3;
                font-weight: 750;
            }
            QPushButton:hover {
                background: rgba(236, 72, 153, 70);
            }
            QPushButton#memorySideButton {
                min-height: 48px;
                border-radius: 0;
                border: none;
                border-left: 3px solid transparent;
                background: transparent;
                color: rgba(255, 255, 255, 150);
                text-align: left;
                padding-left: 16px;
            }
            QPushButton#memorySideButton[active="true"] {
                border-left: 3px solid #ec4899;
                background: rgba(236, 72, 153, 38);
                color: white;
            }
            QFrame#memoryIcon {
                border-radius: 10px;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #ec4899, stop:1 #8b5cf6);
            }
            QFrame#memorySidebar {
                background: rgba(20, 10, 30, 78);
                border-right: 1px solid rgba(255, 105, 180, 26);
            }
            QScrollArea {
                border: none;
                background: transparent;
            }
            QScrollArea > QWidget > QWidget {
                background: transparent;
            }
            QLabel#memoryFlow {
                color: #f472b6;
                font-size: 11px;
                font-weight: 900;
                letter-spacing: 1px;
                text-transform: uppercase;
            }
            QLabel#memoryPanelTitle {
                color: white;
                font-size: 16px;
                font-weight: 800;
            }
            """
        )

        self.category = QComboBox()
        self.category.setAccessibleName(self._i18n.t("memory.type"))
        self.category.addItems(["preference", "profile", "relationship", "instruction", "episode"])
        self.new_memory = QTextEdit()
        tr = self._i18n.t
        self.new_memory.setPlaceholderText(tr("memory.placeholder"))
        self.new_memory.setAccessibleName(tr("memory.write_memory"))
        self.snapshot = QTextEdit()
        self.snapshot.setReadOnly(True)
        self.snapshot.setAccessibleName(tr("memory.long_term"))
        self.memory_items = QComboBox()
        self.memory_items.setAccessibleName(tr("memory.correct_item"))
        self.memory_item_detail = QTextEdit()
        self.memory_item_detail.setReadOnly(True)
        self.memory_item_detail.setAccessibleName(tr("memory.item_detail"))
        self.memory_item_detail.setMaximumHeight(140)
        self.memory_item_editor = QTextEdit()
        self.memory_item_editor.setAccessibleName(tr("memory.edit_item"))
        self.memory_item_editor.setMaximumHeight(110)
        self._memory_item_cache: dict[str, dict[str, str]] = {}
        self.memory_category_filter = QComboBox()
        self.memory_category_filter.setAccessibleName(tr("common.filter"))
        for label, category in (
            (tr("memory.filter_all"), ""),
            (tr("memory.profile"), "profile"),
            (tr("memory.relationship"), "relationship"),
            (tr("memory.preferences"), "preference"),
            (tr("memory.instructions"), "instruction"),
            (tr("memory.episodes"), "episode"),
            (tr("memory.tasks"), "task"),
        ):
            self.memory_category_filter.addItem(label, category)
        self.show_archived = QCheckBox(tr("memory.show_archived"))
        self.history_limit = QComboBox()
        self.history_limit.setAccessibleName(tr("memory.history"))
        for value in (10, 25, 50, 100):
            self.history_limit.addItem(tr("memory.recent_count", count=value), value)
        self.history = QTextEdit()
        self.history.setReadOnly(True)
        self.history.setAccessibleName(tr("memory.history"))

        self.add_button = QPushButton(tr("memory.write"))
        self.add_button.clicked.connect(self._add_memory)
        self.refresh_button = QPushButton(tr("memory.refresh"))
        self.refresh_button.clicked.connect(self.refresh)
        self.rebuild_button = QPushButton(tr("memory.rebuild"))
        self.rebuild_button.clicked.connect(self._rebuild_index)
        self.archive_button = QPushButton(tr("memory.archive"))
        self.archive_button.clicked.connect(self._archive_selected_memory)
        self.confirm_button = QPushButton(tr("memory.confirm"))
        self.confirm_button.clicked.connect(self._confirm_selected_memory)
        self.confirm_all_button = QPushButton(tr("memory.confirm_all_pending"))
        self.confirm_all_button.clicked.connect(self._confirm_all_pending_memory)
        self.archive_all_button = QPushButton(tr("memory.archive_all_pending"))
        self.archive_all_button.clicked.connect(self._archive_all_pending_memory)
        self.update_button = QPushButton(tr("memory.update"))
        self.update_button.clicked.connect(self._update_selected_memory)
        self.memory_items.currentIndexChanged.connect(self._update_memory_item_detail)
        self.memory_category_filter.currentIndexChanged.connect(self._refresh_memory_items)
        self.show_archived.stateChanged.connect(self._refresh_memory_items)

        history_controls = QVBoxLayout()
        history_label = QLabel(tr("memory.history"))
        history_label.setBuddy(self.history_limit)
        history_controls.addWidget(history_label)
        history_controls.addWidget(self.history_limit)
        self.history_limit.currentIndexChanged.connect(self.refresh)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 22)
        layout.setSpacing(12)

        header = QHBoxLayout()
        icon = QFrame()
        icon.setObjectName("memoryIcon")
        icon.setFixedSize(36, 36)
        title_column = QVBoxLayout()
        title_column.setSpacing(1)
        title = QLabel(tr("memory.header"))
        title.setObjectName("memoryTitle")
        subtitle = QLabel(tr("memory.subtitle"))
        subtitle.setObjectName("memorySubtitle")
        subtitle.setWordWrap(True)
        self.operation_status = QLabel()
        self.operation_status.setAccessibleName(tr("common.status"))
        self.operation_status.setWordWrap(True)
        self.operation_status.setMaximumWidth(260)
        title_column.addWidget(title)
        title_column.addWidget(subtitle)
        header.addWidget(icon)
        header.addLayout(title_column)
        header.addStretch(1)
        header.addWidget(self.operation_status)
        layout.addLayout(header)

        body = QHBoxLayout()
        body.setSpacing(0)
        sidebar = QFrame()
        sidebar.setObjectName("memorySidebar")
        sidebar.setFixedWidth(168)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(0, 16, 0, 16)
        sidebar_layout.setSpacing(4)
        flow = QLabel(tr("memory.flow"))
        flow.setObjectName("memoryFlow")
        flow.setContentsMargins(18, 0, 0, 8)
        sidebar_layout.addWidget(flow)
        self._view_buttons: list[QPushButton] = []
        for index, label in enumerate((tr("memory.turns"), tr("memory.long_term"), tr("memory.write_memory"))):
            button = QPushButton(label)
            button.setObjectName("memorySideButton")
            button.setCheckable(True)
            button.setAccessibleName(label)
            button.clicked.connect(lambda checked=False, index=index: self._select_view(index))
            sidebar_layout.addWidget(button)
            self._view_buttons.append(button)
        sidebar_layout.addStretch(1)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._history_page(history_controls, self.refresh_button))
        self.stack.addWidget(
            _scrollable_page(
                self._long_term_page(
                    self.rebuild_button,
                    self.archive_button,
                    self.confirm_button,
                    self.confirm_all_button,
                    self.archive_all_button,
                    self.update_button,
                )
            )
        )
        self.stack.addWidget(self._write_page(self.add_button))
        body.addWidget(sidebar)
        body.addWidget(self.stack, 1)
        layout.addLayout(body, 1)
        self._operation_controls: tuple[QWidget, ...] = (
            self.category,
            self.new_memory,
            self.memory_items,
            self.memory_item_editor,
            self.memory_category_filter,
            self.show_archived,
            self.history_limit,
            self.add_button,
            self.refresh_button,
            self.rebuild_button,
            self.archive_button,
            self.confirm_button,
            self.confirm_all_button,
            self.archive_all_button,
            self.update_button,
        )
        self._select_view(0)
        self.refresh()
        self._fit_initial_size_to_screen()

    def _fit_initial_size_to_screen(self) -> None:
        available = self.screen().availableGeometry()
        width = max(self.minimumWidth(), min(860, available.width() - 32))
        height = max(self.minimumHeight(), min(620, available.height() - 32))
        self.resize(width, height)

    def _history_page(self, history_controls: QVBoxLayout, refresh_button: QPushButton) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 14, 18, 18)
        title = QLabel(self._i18n.t("memory.turns"))
        title.setObjectName("memoryPanelTitle")
        layout.addWidget(title)
        history_controls.addWidget(refresh_button)
        layout.addLayout(history_controls)
        layout.addWidget(self.history, 1)
        return page

    def _long_term_page(
        self,
        rebuild_button: QPushButton,
        archive_button: QPushButton,
        confirm_button: QPushButton,
        confirm_all_button: QPushButton,
        archive_all_button: QPushButton,
        update_button: QPushButton,
    ) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 14, 18, 18)
        title = QLabel(self._i18n.t("memory.long_term"))
        title.setObjectName("memoryPanelTitle")
        layout.addWidget(title)
        layout.addWidget(rebuild_button)
        filter_label = QLabel(self._i18n.t("common.filter"))
        filter_label.setBuddy(self.memory_category_filter)
        layout.addWidget(filter_label)
        layout.addWidget(self.memory_category_filter)
        layout.addWidget(self.show_archived)
        item_label = QLabel(self._i18n.t("memory.correct_item"))
        item_label.setBuddy(self.memory_items)
        layout.addWidget(item_label)
        layout.addWidget(self.memory_items)
        action_grid = QGridLayout()
        action_grid.setContentsMargins(0, 0, 0, 0)
        action_grid.setHorizontalSpacing(8)
        action_grid.setVerticalSpacing(6)
        action_grid.addWidget(confirm_button, 0, 0)
        action_grid.addWidget(archive_button, 1, 0)
        action_grid.addWidget(confirm_all_button, 2, 0)
        action_grid.addWidget(archive_all_button, 3, 0)
        action_grid.setColumnStretch(0, 1)
        layout.addLayout(action_grid)
        detail_label = QLabel(self._i18n.t("memory.item_detail"))
        detail_label.setObjectName("memoryPanelTitle")
        detail_label.setBuddy(self.memory_item_detail)
        layout.addWidget(detail_label)
        layout.addWidget(self.memory_item_detail)
        edit_label = QLabel(self._i18n.t("memory.edit_item"))
        edit_label.setObjectName("memoryPanelTitle")
        edit_label.setBuddy(self.memory_item_editor)
        layout.addWidget(edit_label)
        layout.addWidget(update_button)
        layout.addWidget(self.memory_item_editor)
        layout.addWidget(self.snapshot, 1)
        return page

    def _write_page(self, add_button: QPushButton) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 14, 18, 18)
        title = QLabel(self._i18n.t("memory.write_memory"))
        title.setObjectName("memoryPanelTitle")
        layout.addWidget(title)
        category_label = QLabel(self._i18n.t("memory.type"))
        category_label.setBuddy(self.category)
        layout.addWidget(category_label)
        layout.addWidget(self.category)
        layout.addWidget(add_button)
        layout.addWidget(self.new_memory, 1)
        return page

    def _select_view(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        for button_index, button in enumerate(self._view_buttons):
            button.setChecked(button_index == index)
            button.setProperty("active", button_index == index)
            button.style().unpolish(button)
            button.style().polish(button)
            button.update()

    def refresh(self) -> None:
        self._refresh_generation += 1
        if self._active_task is not None:
            self._refresh_pending = True
            return
        self._refresh_pending = False
        self._start_refresh(self._refresh_generation)

    def _start_refresh(self, refresh_generation: int) -> None:
        limit = int(self.history_limit.currentData() or 25)

        def load_memory_view() -> object:
            return {
                "snapshot": self._runtime.memory_snapshot(),
                "turns": self._runtime.recent_history(limit),
                "items": self._runtime.memory_items(include_pending=True, include_archived=True),
            }

        def apply_memory_view(result: object) -> None:
            self._apply_refresh_result(refresh_generation, result)

        self._start_task(
            work=load_memory_view,
            on_success=apply_memory_view,
        )

    def _apply_refresh_result(self, refresh_generation: int, result: object) -> None:
        if refresh_generation != self._refresh_generation or not isinstance(result, dict):
            return
        snapshot = result.get("snapshot")
        turns = result.get("turns")
        items = result.get("items")
        if not isinstance(snapshot, dict) or not isinstance(turns, list) or not isinstance(items, list):
            raise TypeError("Memory view returned an invalid result.")
        self.snapshot.setPlainText(self._format_snapshot({str(key): str(value) for key, value in snapshot.items()}))
        self.history.setPlainText(self._format_history(turns))
        self._all_memory_items = [
            {str(key): str(value) for key, value in item.items()}
            for item in items
            if isinstance(item, dict)
        ]
        self._refresh_memory_items()

    def _start_task(self, *, work: Callable[[], object], on_success: Callable[[object], None]) -> bool:
        if self._active_task is not None:
            return False
        self._active_task_generation += 1
        generation = self._active_task_generation
        task = _MemoryTask(generation=generation, work=work)
        self._active_task = task
        self._active_task_success = on_success
        self._set_operation_busy(True)
        task.signals.completed.connect(self._handle_task_completed)
        QThreadPool.globalInstance().start(task)
        return True

    @Slot(int, object, str)
    def _handle_task_completed(self, generation: int, result: object, error: str) -> None:
        if self._active_task is None or generation != self._active_task_generation:
            return
        on_success = self._active_task_success
        self._active_task = None
        self._active_task_success = None
        self._set_operation_busy(False)
        if error:
            self.operation_status.setText(error)
            self.operation_status.setToolTip(error)
            QMessageBox.warning(self, self._i18n.t("memory.title"), error)
        elif on_success is not None:
            self.operation_status.clear()
            self.operation_status.setToolTip("")
            try:
                on_success(result)
            except (TypeError, ValueError) as exc:
                message = str(exc)
                self.operation_status.setText(message)
                self.operation_status.setToolTip(message)
                QMessageBox.warning(self, self._i18n.t("memory.title"), message)
        if self._refresh_pending and self._active_task is None:
            self._refresh_pending = False
            self._start_refresh(self._refresh_generation)

    def _set_operation_busy(self, busy: bool) -> None:
        for control in self._operation_controls:
            control.setEnabled(not busy)
        if busy:
            self.operation_status.setText(self._i18n.t("common.loading"))
            self.operation_status.setToolTip(self._i18n.t("common.loading"))

    def _add_memory(self) -> None:
        content = self.new_memory.toPlainText().strip()
        if not content:
            QMessageBox.information(self, self._i18n.t("memory.title"), self._i18n.t("memory.no_content"))
            return
        category = self.category.currentText()
        self._start_task(
            work=lambda: self._runtime.create_memory_item(category=category, content=content),
            on_success=lambda result: self._finish_add_memory(result),
        )

    def _finish_add_memory(self, result: object) -> None:
        memory_id = str(result or "")
        if not memory_id:
            raise ValueError("Memory write did not return an item id.")
        self.new_memory.clear()
        QMessageBox.information(
            self,
            self._i18n.t("memory.title"),
            self._i18n.t("memory.written", memory_id=memory_id),
        )
        self.refresh()

    def _rebuild_index(self) -> None:
        self._start_task(work=self._runtime.rebuild_memory_index, on_success=self._finish_rebuild_index)

    def _finish_rebuild_index(self, result: object) -> None:
        if not isinstance(result, int):
            raise TypeError("Memory index rebuild returned an invalid result.")
        QMessageBox.information(
            self,
            self._i18n.t("memory.title"),
            self._i18n.t("memory.rebuilt", count=result),
        )
        self.refresh()

    def _archive_selected_memory(self) -> None:
        memory_id = str(self.memory_items.currentData() or "")
        if not memory_id:
            QMessageBox.information(self, self._i18n.t("memory.title"), self._i18n.t("memory.no_item_selected"))
            return
        self._start_task(
            work=lambda: self._runtime.archive_memory_item(memory_id),
            on_success=lambda result: self._finish_selected_memory_action(
                result,
                memory_id=memory_id,
                missing_key="memory.archive_missing",
                success_key="memory.archived",
            ),
        )

    def _finish_selected_memory_action(
        self,
        result: object,
        *,
        memory_id: str,
        missing_key: str,
        success_key: str,
    ) -> None:
        if not result:
            QMessageBox.information(
                self,
                self._i18n.t("memory.title"),
                self._i18n.t(missing_key, memory_id=memory_id),
            )
            return
        QMessageBox.information(
            self,
            self._i18n.t("memory.title"),
            self._i18n.t(success_key, memory_id=memory_id),
        )
        self.refresh()

    def _confirm_selected_memory(self) -> None:
        memory_id = str(self.memory_items.currentData() or "")
        if not memory_id:
            QMessageBox.information(self, self._i18n.t("memory.title"), self._i18n.t("memory.no_item_selected"))
            return
        self._start_task(
            work=lambda: self._runtime.confirm_memory_item(memory_id),
            on_success=lambda result: self._finish_selected_memory_action(
                result,
                memory_id=memory_id,
                missing_key="memory.confirm_missing",
                success_key="memory.confirmed",
            ),
        )

    def _confirm_all_pending_memory(self) -> None:
        self._start_task(
            work=self._runtime.confirm_pending_memory_items,
            on_success=lambda result: self._finish_pending_memory_action(result, "memory.confirmed_count"),
        )

    def _archive_all_pending_memory(self) -> None:
        self._start_task(
            work=self._runtime.archive_pending_memory_items,
            on_success=lambda result: self._finish_pending_memory_action(result, "memory.archived_count"),
        )

    def _finish_pending_memory_action(self, result: object, success_key: str) -> None:
        if not isinstance(result, list):
            raise TypeError("Pending memory operation returned an invalid result.")
        if not result:
            QMessageBox.information(self, self._i18n.t("memory.title"), self._i18n.t("memory.no_pending_items"))
            return
        QMessageBox.information(
            self,
            self._i18n.t("memory.title"),
            self._i18n.t(success_key, count=len(result)),
        )
        self.refresh()

    def _update_selected_memory(self) -> None:
        memory_id = str(self.memory_items.currentData() or "")
        content = self.memory_item_editor.toPlainText().strip()
        if not memory_id:
            QMessageBox.information(self, self._i18n.t("memory.title"), self._i18n.t("memory.no_item_selected"))
            return
        if not content:
            QMessageBox.information(self, self._i18n.t("memory.title"), self._i18n.t("memory.no_content"))
            return
        self._start_task(
            work=lambda: self._runtime.update_memory_item_content(memory_id, content),
            on_success=lambda result: self._finish_selected_memory_action(
                result,
                memory_id=memory_id,
                missing_key="memory.update_missing",
                success_key="memory.updated",
            ),
        )

    def _refresh_memory_items(self) -> None:
        current_id = str(self.memory_items.currentData() or "")
        self._memory_item_cache = {}
        self.memory_items.clear()
        items = [
            item
            for item in self._all_memory_items
            if self.show_archived.isChecked() or str(item.get("status") or "") != "archived"
        ]
        items = _filter_memory_items(
            items,
            category=str(self.memory_category_filter.currentData() or ""),
        )
        if not items:
            self.memory_items.addItem(self._i18n.t("memory.no_visible_items"), "")
            self._update_memory_item_detail()
            return
        selected_index = 0
        pending_index = 0
        for index, item in enumerate(items):
            memory_id = str(item.get("id") or "")
            if memory_id:
                self._memory_item_cache[memory_id] = {str(key): str(value) for key, value in item.items()}
            status = str(item.get("status") or "")
            if status == "pending":
                pending_index += 1
            label = _format_memory_item_label(
                item,
                pending_index=pending_index if status == "pending" else None,
                tr=self._i18n.t,
            )
            self.memory_items.addItem(label, memory_id)
            if memory_id == current_id:
                selected_index = index
        self.memory_items.setCurrentIndex(selected_index)
        self._update_memory_item_detail()

    def _update_memory_item_detail(self) -> None:
        memory_id = str(self.memory_items.currentData() or "")
        item = self._memory_item_cache.get(memory_id)
        self.memory_item_detail.setPlainText(_format_memory_item_detail(item, self._i18n.t))
        self.memory_item_editor.setPlainText(str(item.get("content") or "") if item else "")

    def _format_snapshot(self, snapshot: dict[str, str]) -> str:
        return _format_memory_snapshot(snapshot, self._i18n.t)

    def _format_history(self, turns: list[object]) -> str:
        if not turns:
            return self._i18n.t("memory.no_history")

        blocks: list[str] = []
        for raw_item in turns:
            if not isinstance(raw_item, dict):
                continue
            item = raw_item
            raw_time = str(item.get("time") or "")
            try:
                when = datetime.fromisoformat(raw_time).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                when = raw_time
            user_message = str(item.get("user_message") or "").strip()
            assistant_message = str(item.get("assistant_message") or "").strip()
            blocks.append(
                f"[{when}]\n{self._i18n.t('memory.you')}：{user_message}\n"
                f"{_memory_character_display_name(self._runtime.config.companion.character_id)}："
                f"{assistant_message}"
            )
        return "\n\n".join(blocks)


def _scrollable_page(page: QWidget) -> QScrollArea:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setWidget(page)
    return scroll


@lru_cache(maxsize=16)
def _memory_character_display_name(character_id: str) -> str:
    value = str(character_id or "default")
    try:
        return load_avatar_manifest(resolve_avatar_manifest_path(value)).display_name
    except (OSError, TypeError, ValueError):
        return value


def _readable_memory_text(text: str) -> str:
    blocks: list[str] = []
    current: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            if current:
                blocks.append("\n".join(current))
                current = []
            continue
        if line.startswith("## ") and "confidence:" in line:
            continue
        if line.startswith(("- id:", "- source:", "- status:", "- episode_type:")):
            continue
        current.append(line)
    if current:
        blocks.append("\n".join(current))
    return "\n\n".join(blocks).strip()


class _TranslationFunction(Protocol):
    def __call__(self, key: str, **values: object) -> str:
        ...


def _format_memory_snapshot(snapshot: dict[str, str], tr: _TranslationFunction) -> str:
    sections = [
        (tr("memory.profile"), snapshot.get("profile", "")),
        (tr("memory.relationship_card"), snapshot.get("relationship_card", "")),
        (tr("memory.relationship_summary"), snapshot.get("relationship_summary", "")),
        (tr("memory.relationship"), snapshot.get("relationship", "")),
        (tr("memory.preferences"), snapshot.get("preferences", "")),
        (tr("memory.instructions"), snapshot.get("instructions", "")),
        (tr("memory.session_resume_hint"), snapshot.get("session_resume_hint", "")),
        (tr("memory.recent_episodes"), snapshot.get("recent_episodes", "")),
        (tr("memory.episodes"), snapshot.get("episodes", "")),
    ]
    blocks = [
        f"## {title}\n\n{readable_text}"
        for title, text in sections
        if (readable_text := _readable_memory_text(text))
    ]
    if blocks:
        return "\n\n".join(blocks)
    return snapshot.get("context", "").strip() or tr("memory.empty")


def _single_line(text: str) -> str:
    return " ".join(part.strip() for part in text.splitlines() if part.strip())


def _format_memory_item_label(
    item: dict[str, str],
    *,
    pending_index: int | None = None,
    tr: _TranslationFunction | None = None,
) -> str:
    category = str(item.get("category") or "")
    status = str(item.get("status") or "")
    content = _single_line(str(item.get("content") or ""))
    status_text = _memory_status_label(status, tr)
    if status == "pending" and pending_index is not None:
        status_text = tr("memory.pending_index", index=pending_index) if tr is not None else f"pending {pending_index}"
    return f"{category} · {status_text} | {content[:80]}"


def _filter_memory_items(items: list[dict[str, str]], *, category: str = "") -> list[dict[str, str]]:
    target = category.strip()
    if not target:
        return items
    return [item for item in items if str(item.get("category") or "") == target]


def _memory_status_label(status: str, tr: _TranslationFunction | None = None) -> str:
    key = {
        "active": "memory.status_active",
        "pending": "memory.status_pending",
        "archived": "memory.status_archived",
    }.get(status)
    if key and tr is not None:
        return tr(key)
    return status


def _format_memory_item_detail(
    item: dict[str, str] | None,
    tr: _TranslationFunction,
) -> str:
    if not item:
        return tr("memory.empty")
    content = str(item.get("content") or "").strip()
    episode_type = str(item.get("episode_type") or "").strip()
    lines = [
        f"{tr('memory.item_id')}：{item.get('id', '')}",
        f"{tr('memory.item_category')}：{item.get('category', '')}",
        f"{tr('memory.item_status')}：{item.get('status', '')}",
        f"{tr('memory.item_source')}：{item.get('source', '')}",
    ]
    if episode_type:
        lines.append(f"{tr('memory.item_episode_type')}：{_episode_type_label(episode_type, tr)}")
    explanation = str(item.get("explanation") or "").strip()
    related_active = str(item.get("related_active") or "").strip()
    current_relationship = str(item.get("current_relationship") or "").strip()
    pending_relationship = str(item.get("pending_relationship") or "").strip()
    if explanation:
        lines.extend(["", f"{tr('memory.item_explanation')}：", explanation])
    if current_relationship or pending_relationship:
        lines.extend(["", f"{tr('memory.item_relationship_diff')}："])
        if current_relationship:
            lines.extend([f"{tr('memory.item_current_relationship')}：", current_relationship])
        if pending_relationship:
            lines.extend([f"{tr('memory.item_pending_relationship')}：", pending_relationship])
    if related_active:
        lines.extend(["", f"{tr('memory.item_related_active')}：", related_active])
    lines.extend(["", f"{tr('memory.item_content')}：", content or tr("memory.empty")])
    return "\n".join(lines).strip()


def _episode_type_label(episode_type: str, tr: _TranslationFunction) -> str:
    key = {
        "task_result": "memory.episode_type.task_result",
        "common_experience": "memory.episode_type.common_experience",
        "phase_milestone": "memory.episode_type.phase_milestone",
    }.get(episode_type)
    if key:
        return tr(key)
    return episode_type
