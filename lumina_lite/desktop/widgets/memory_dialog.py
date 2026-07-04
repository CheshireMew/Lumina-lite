from __future__ import annotations

from datetime import datetime

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from lumina_lite.companion.runtime import CompanionRuntime


class MemoryDialog(QDialog):
    def __init__(self, *, runtime: CompanionRuntime, parent=None) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self.setWindowTitle("记忆")
        self.resize(720, 520)

        self.category = QComboBox()
        self.category.addItems(["preference", "profile", "relationship", "instruction", "episode"])
        self.new_memory = QTextEdit()
        self.new_memory.setPlaceholderText("写入一条长期记忆...")
        self.snapshot = QTextEdit()
        self.snapshot.setReadOnly(True)
        self.history_limit = QComboBox()
        for value in (10, 25, 50, 100):
            self.history_limit.addItem(f"最近 {value} 条", value)
        self.history = QTextEdit()
        self.history.setReadOnly(True)

        add_button = QPushButton("写入记忆")
        add_button.clicked.connect(self._add_memory)
        refresh_button = QPushButton("刷新")
        refresh_button.clicked.connect(self.refresh)
        rebuild_button = QPushButton("重建索引")
        rebuild_button.clicked.connect(self._rebuild_index)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("类型"))
        controls.addWidget(self.category)
        controls.addWidget(add_button)
        controls.addWidget(refresh_button)
        controls.addWidget(rebuild_button)

        history_controls = QHBoxLayout()
        history_controls.addWidget(QLabel("历史对话"))
        history_controls.addWidget(self.history_limit)
        history_controls.addStretch(1)
        self.history_limit.currentIndexChanged.connect(self.refresh)

        layout = QVBoxLayout(self)
        layout.addLayout(controls)
        layout.addWidget(QLabel("新增长期记忆"))
        layout.addWidget(self.new_memory)
        layout.addWidget(QLabel("长期记忆上下文"))
        layout.addWidget(self.snapshot)
        layout.addLayout(history_controls)
        layout.addWidget(self.history)
        self.refresh()

    def refresh(self) -> None:
        snapshot = self._runtime.memory_snapshot()
        self.snapshot.setPlainText(
            f"{snapshot['context'] or '(空)'}"
        )
        self.history.setPlainText(self._format_history())

    def _add_memory(self) -> None:
        content = self.new_memory.toPlainText().strip()
        if not content:
            QMessageBox.information(self, "记忆", "先写入记忆内容。")
            return
        memory_id = self._runtime.create_memory_item(
            category=self.category.currentText(),
            content=content,
        )
        self.new_memory.clear()
        self.refresh()
        QMessageBox.information(self, "记忆", f"已写入：{memory_id}")

    def _rebuild_index(self) -> None:
        count = self._runtime.rebuild_memory_index()
        QMessageBox.information(self, "记忆", f"索引已重建：{count} 个 Markdown 文件。")

    def _format_history(self) -> str:
        limit = int(self.history_limit.currentData() or 25)
        turns = self._runtime.recent_history(limit)
        if not turns:
            return "(暂无历史对话)"

        blocks: list[str] = []
        for item in turns:
            raw_time = str(item.get("time") or "")
            try:
                when = datetime.fromisoformat(raw_time).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                when = raw_time
            user_message = str(item.get("user_message") or "").strip()
            assistant_message = str(item.get("assistant_message") or "").strip()
            blocks.append(f"[{when}]\n你：{user_message}\nLumina：{assistant_message}")
        return "\n\n".join(blocks)
