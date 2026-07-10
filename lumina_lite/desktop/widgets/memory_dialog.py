from __future__ import annotations

from datetime import datetime

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.desktop.i18n import translator


class MemoryDialog(QDialog):
    def __init__(self, *, runtime: CompanionRuntime, parent=None) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._i18n = translator(runtime.config.app.language)
        self.setWindowTitle(self._i18n.t("memory.title"))
        self.resize(860, 620)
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
        self.category.addItems(["preference", "profile", "relationship", "instruction", "episode"])
        self.new_memory = QTextEdit()
        tr = self._i18n.t
        self.new_memory.setPlaceholderText(tr("memory.placeholder"))
        self.snapshot = QTextEdit()
        self.snapshot.setReadOnly(True)
        self.memory_items = QComboBox()
        self.memory_item_detail = QTextEdit()
        self.memory_item_detail.setReadOnly(True)
        self.memory_item_detail.setMaximumHeight(140)
        self.memory_item_editor = QTextEdit()
        self.memory_item_editor.setMaximumHeight(110)
        self._memory_item_cache: dict[str, dict[str, str]] = {}
        self.memory_category_filter = QComboBox()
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
        for value in (10, 25, 50, 100):
            self.history_limit.addItem(tr("memory.recent_count", count=value), value)
        self.history = QTextEdit()
        self.history.setReadOnly(True)

        add_button = QPushButton(tr("memory.write"))
        add_button.clicked.connect(self._add_memory)
        refresh_button = QPushButton(tr("memory.refresh"))
        refresh_button.clicked.connect(self.refresh)
        rebuild_button = QPushButton(tr("memory.rebuild"))
        rebuild_button.clicked.connect(self._rebuild_index)
        archive_button = QPushButton(tr("memory.archive"))
        archive_button.clicked.connect(self._archive_selected_memory)
        confirm_button = QPushButton(tr("memory.confirm"))
        confirm_button.clicked.connect(self._confirm_selected_memory)
        confirm_all_button = QPushButton(tr("memory.confirm_all_pending"))
        confirm_all_button.clicked.connect(self._confirm_all_pending_memory)
        archive_all_button = QPushButton(tr("memory.archive_all_pending"))
        archive_all_button.clicked.connect(self._archive_all_pending_memory)
        update_button = QPushButton(tr("memory.update"))
        update_button.clicked.connect(self._update_selected_memory)
        self.memory_items.currentIndexChanged.connect(self._update_memory_item_detail)
        self.memory_category_filter.currentIndexChanged.connect(self._refresh_memory_items)
        self.show_archived.stateChanged.connect(self._refresh_memory_items)

        history_controls = QHBoxLayout()
        history_controls.addWidget(QLabel(tr("memory.history")))
        history_controls.addWidget(self.history_limit)
        history_controls.addStretch(1)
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
        title_column.addWidget(title)
        title_column.addWidget(subtitle)
        header.addWidget(icon)
        header.addLayout(title_column)
        header.addStretch(1)
        layout.addLayout(header)

        body = QHBoxLayout()
        body.setSpacing(0)
        sidebar = QFrame()
        sidebar.setObjectName("memorySidebar")
        sidebar.setFixedWidth(220)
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
            button.clicked.connect(lambda checked=False, index=index: self._select_view(index))
            sidebar_layout.addWidget(button)
            self._view_buttons.append(button)
        sidebar_layout.addStretch(1)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._history_page(history_controls, refresh_button))
        self.stack.addWidget(
            self._long_term_page(
                rebuild_button,
                archive_button,
                confirm_button,
                confirm_all_button,
                archive_all_button,
                update_button,
            )
        )
        self.stack.addWidget(self._write_page(add_button))
        body.addWidget(sidebar)
        body.addWidget(self.stack, 1)
        layout.addLayout(body, 1)
        self._select_view(0)
        self.refresh()

    def _history_page(self, history_controls: QHBoxLayout, refresh_button: QPushButton) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 14, 18, 18)
        title_row = QHBoxLayout()
        title = QLabel(self._i18n.t("memory.turns"))
        title.setObjectName("memoryPanelTitle")
        title_row.addWidget(title)
        title_row.addStretch(1)
        title_row.addWidget(refresh_button)
        layout.addLayout(title_row)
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
        title_row = QHBoxLayout()
        title = QLabel(self._i18n.t("memory.long_term"))
        title.setObjectName("memoryPanelTitle")
        title_row.addWidget(title)
        title_row.addStretch(1)
        title_row.addWidget(rebuild_button)
        layout.addLayout(title_row)
        correction_row = QHBoxLayout()
        correction_row.addWidget(QLabel(self._i18n.t("memory.correct_item")))
        correction_row.addWidget(self.memory_category_filter)
        correction_row.addWidget(self.show_archived)
        correction_row.addWidget(self.memory_items, 1)
        correction_row.addWidget(confirm_button)
        correction_row.addWidget(archive_button)
        correction_row.addWidget(confirm_all_button)
        correction_row.addWidget(archive_all_button)
        layout.addLayout(correction_row)
        detail_label = QLabel(self._i18n.t("memory.item_detail"))
        detail_label.setObjectName("memoryPanelTitle")
        layout.addWidget(detail_label)
        layout.addWidget(self.memory_item_detail)
        edit_row = QHBoxLayout()
        edit_label = QLabel(self._i18n.t("memory.edit_item"))
        edit_label.setObjectName("memoryPanelTitle")
        edit_row.addWidget(edit_label)
        edit_row.addStretch(1)
        edit_row.addWidget(update_button)
        layout.addLayout(edit_row)
        layout.addWidget(self.memory_item_editor)
        layout.addWidget(self.snapshot, 1)
        return page

    def _write_page(self, add_button: QPushButton) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(18, 14, 18, 18)
        title = QLabel(self._i18n.t("memory.write_memory"))
        title.setObjectName("memoryPanelTitle")
        controls = QHBoxLayout()
        controls.addWidget(QLabel(self._i18n.t("memory.type")))
        controls.addWidget(self.category)
        controls.addStretch(1)
        controls.addWidget(add_button)
        layout.addWidget(title)
        layout.addLayout(controls)
        layout.addWidget(self.new_memory, 1)
        return page

    def _select_view(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        for button_index, button in enumerate(self._view_buttons):
            button.setProperty("active", button_index == index)
            button.style().unpolish(button)
            button.style().polish(button)
            button.update()

    def refresh(self) -> None:
        snapshot = self._runtime.memory_snapshot()
        self.snapshot.setPlainText(self._format_snapshot(snapshot))
        self.history.setPlainText(self._format_history())
        self._refresh_memory_items()

    def _add_memory(self) -> None:
        content = self.new_memory.toPlainText().strip()
        if not content:
            QMessageBox.information(self, self._i18n.t("memory.title"), self._i18n.t("memory.no_content"))
            return
        memory_id = self._runtime.create_memory_item(
            category=self.category.currentText(),
            content=content,
        )
        self.new_memory.clear()
        self.refresh()
        QMessageBox.information(
            self,
            self._i18n.t("memory.title"),
            self._i18n.t("memory.written", memory_id=memory_id),
        )

    def _rebuild_index(self) -> None:
        count = self._runtime.rebuild_memory_index()
        QMessageBox.information(
            self,
            self._i18n.t("memory.title"),
            self._i18n.t("memory.rebuilt", count=count),
        )

    def _archive_selected_memory(self) -> None:
        memory_id = str(self.memory_items.currentData() or "")
        if not memory_id:
            QMessageBox.information(self, self._i18n.t("memory.title"), self._i18n.t("memory.no_item_selected"))
            return
        if not self._runtime.archive_memory_item(memory_id):
            QMessageBox.information(
                self,
                self._i18n.t("memory.title"),
                self._i18n.t("memory.archive_missing", memory_id=memory_id),
            )
            return
        self.refresh()
        QMessageBox.information(
            self,
            self._i18n.t("memory.title"),
            self._i18n.t("memory.archived", memory_id=memory_id),
        )

    def _confirm_selected_memory(self) -> None:
        memory_id = str(self.memory_items.currentData() or "")
        if not memory_id:
            QMessageBox.information(self, self._i18n.t("memory.title"), self._i18n.t("memory.no_item_selected"))
            return
        if not self._runtime.confirm_memory_item(memory_id):
            QMessageBox.information(
                self,
                self._i18n.t("memory.title"),
                self._i18n.t("memory.confirm_missing", memory_id=memory_id),
            )
            return
        self.refresh()
        QMessageBox.information(
            self,
            self._i18n.t("memory.title"),
            self._i18n.t("memory.confirmed", memory_id=memory_id),
        )

    def _confirm_all_pending_memory(self) -> None:
        confirmed = self._runtime.confirm_pending_memory_items()
        if not confirmed:
            QMessageBox.information(self, self._i18n.t("memory.title"), self._i18n.t("memory.no_pending_items"))
            return
        self.refresh()
        QMessageBox.information(
            self,
            self._i18n.t("memory.title"),
            self._i18n.t("memory.confirmed_count", count=len(confirmed)),
        )

    def _archive_all_pending_memory(self) -> None:
        archived = self._runtime.archive_pending_memory_items()
        if not archived:
            QMessageBox.information(self, self._i18n.t("memory.title"), self._i18n.t("memory.no_pending_items"))
            return
        self.refresh()
        QMessageBox.information(
            self,
            self._i18n.t("memory.title"),
            self._i18n.t("memory.archived_count", count=len(archived)),
        )

    def _update_selected_memory(self) -> None:
        memory_id = str(self.memory_items.currentData() or "")
        content = self.memory_item_editor.toPlainText().strip()
        if not memory_id:
            QMessageBox.information(self, self._i18n.t("memory.title"), self._i18n.t("memory.no_item_selected"))
            return
        if not content:
            QMessageBox.information(self, self._i18n.t("memory.title"), self._i18n.t("memory.no_content"))
            return
        if not self._runtime.update_memory_item_content(memory_id, content):
            QMessageBox.information(
                self,
                self._i18n.t("memory.title"),
                self._i18n.t("memory.update_missing", memory_id=memory_id),
            )
            return
        self.refresh()
        QMessageBox.information(
            self,
            self._i18n.t("memory.title"),
            self._i18n.t("memory.updated", memory_id=memory_id),
        )

    def _refresh_memory_items(self) -> None:
        current_id = str(self.memory_items.currentData() or "")
        self._memory_item_cache = {}
        self.memory_items.clear()
        items = self._runtime.memory_items(
            include_pending=True,
            include_archived=self.show_archived.isChecked(),
        )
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

    def _format_history(self) -> str:
        limit = int(self.history_limit.currentData() or 25)
        turns = self._runtime.recent_history(limit)
        if not turns:
            return self._i18n.t("memory.no_history")

        blocks: list[str] = []
        for item in turns:
            raw_time = str(item.get("time") or "")
            try:
                when = datetime.fromisoformat(raw_time).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                when = raw_time
            user_message = str(item.get("user_message") or "").strip()
            assistant_message = str(item.get("assistant_message") or "").strip()
            blocks.append(f"[{when}]\n{self._i18n.t('memory.you')}：{user_message}\nLumina：{assistant_message}")
        return "\n\n".join(blocks)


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


def _format_memory_snapshot(snapshot: dict[str, str], tr) -> str:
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


def _format_memory_item_label(item: dict[str, str], *, pending_index: int | None = None, tr=None) -> str:
    category = str(item.get("category") or "")
    status = str(item.get("status") or "")
    content = _single_line(str(item.get("content") or ""))
    status_text = _memory_status_label(status, tr)
    if status == "pending" and pending_index is not None:
        status_text = tr("memory.pending_index", index=pending_index) if callable(tr) else f"pending {pending_index}"
    return f"{category} · {status_text} | {content[:80]}"


def _filter_memory_items(items: list[dict[str, str]], *, category: str = "") -> list[dict[str, str]]:
    target = category.strip()
    if not target:
        return items
    return [item for item in items if str(item.get("category") or "") == target]


def _memory_status_label(status: str, tr=None) -> str:
    key = {
        "active": "memory.status_active",
        "pending": "memory.status_pending",
        "archived": "memory.status_archived",
    }.get(status)
    if key and callable(tr):
        return tr(key)
    return status


def _format_memory_item_detail(item: dict[str, str] | None, tr) -> str:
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


def _episode_type_label(episode_type: str, tr) -> str:
    key = {
        "task_result": "memory.episode_type.task_result",
        "common_experience": "memory.episode_type.common_experience",
        "phase_milestone": "memory.episode_type.phase_milestone",
    }.get(episode_type)
    if key and callable(tr):
        return tr(key)
    return episode_type
