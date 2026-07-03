from __future__ import annotations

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

        layout = QVBoxLayout(self)
        layout.addLayout(controls)
        layout.addWidget(QLabel("新增长期记忆"))
        layout.addWidget(self.new_memory)
        layout.addWidget(QLabel("当前记忆上下文和最近对话"))
        layout.addWidget(self.snapshot)
        self.refresh()

    def refresh(self) -> None:
        snapshot = self._runtime.memory_snapshot()
        self.snapshot.setPlainText(
            "## 长期记忆上下文\n\n"
            f"{snapshot['context'] or '(空)'}\n\n"
            "## 最近对话\n\n"
            f"{snapshot['recent_turns'] or '(空)'}"
        )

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
