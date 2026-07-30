"""Archived tests for the removed Qt Widgets control surface.

The production desktop uses QML. These tests remain only as migration history.
"""

import os
import subprocess
import sys
from pathlib import Path


def archived_widget_test_desktop_conversation_and_memory_layout_remain_usable_on_small_windows() -> None:
    script = r"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import time

from PySide6.QtWidgets import QApplication

from lumina_lite.companion.events import EventType, RuntimeEvent
from lumina_lite.config.models import AgentSection, AppConfig, AppSection, CompanionSection
from lumina_lite.desktop.control_window import ControlWindow
from lumina_lite.desktop.widgets.memory_dialog import MemoryDialog


class FakeRuntime:
    def __init__(self):
        self.config = AppConfig(
            app=AppSection(data_dir=Path.cwd() / ".tmp-ui-test"),
            companion=CompanionSection(avatar_id="yexi"),
            agent=AgentSection(mode="chat"),
        )

    def memory_snapshot(self):
        return {}

    def recent_history(self, limit, *, before=None):
        return []

    def memory_items(self, **kwargs):
        return []

    def capability_snapshot(self):
        time.sleep(0.6)
        return {"agent": {"engine": "lumina_agent", "available": True}}

    def cancel_stt(self):
        self.stt_cancelled = True

    def return_avatar_idle(self):
        pass


app = QApplication.instance() or QApplication([])
runtime = FakeRuntime()
window = ControlWindow(runtime=runtime)
available = app.primaryScreen().availableGeometry()
assert window.width() <= available.width()
assert window.height() <= available.height()
window.resize(640, 480)
window.show()
app.processEvents()

for index in range(6):
    window.handle_event(RuntimeEvent(EventType.USER_MESSAGE_RECORDED, {"content": f"user {index}"}))
    window.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_DELTA, {"content": f"answer {index}"}))
app.processEvents()

assert window.minimumSizeHint().width() <= 640
assert window.unified_panel.width() <= window.centralWidget().width()
assert len(window._messages) == 12
assert window._messages[0] == {"speaker": "你", "content": "user 0", "role": "user"}
assert "user 0" in window.chat.toPlainText()
assert "answer 5" in window.chat.toPlainText()
assert "夜希" in window.chat.toPlainText()
assert "夜希" in window.input.placeholderText()
assert window.mode_label.text() == "陪伴模式"
assert not window.attach_button.isEnabled()

started = time.perf_counter()
window._refresh_capabilities()
assert time.perf_counter() - started < 0.2
assert window._capability_thread is not None
deadline = time.time() + 3
while window._capability_thread is not None and time.time() < deadline:
    app.processEvents()
    time.sleep(0.01)
assert window._capability_thread is None

class FakeVoiceThread:
    def __init__(self):
        self.interrupted = False

    def isInterruptionRequested(self):
        return self.interrupted

    def isRunning(self):
        return False

    def stop_requested(self):
        return self.interrupted

    def requestInterruption(self):
        self.interrupted = True

fake_voice = FakeVoiceThread()
window._voice_thread = fake_voice
window._sync_provider_config_buttons()
assert not window._toolbar_buttons["connections"].isEnabled()
assert not window._toolbar_buttons["settings"].isEnabled()
window._toggle_voice_input()
assert window._voice_thread is fake_voice
assert fake_voice.interrupted
assert runtime.stt_cancelled
assert not window.voice_button.isEnabled()
window._set_turn_running(True)
window._clear_voice_thread()
assert window._voice_thread is None
assert window.voice_button.isEnabled()
assert not window._toolbar_buttons["connections"].isEnabled()
assert not window._toolbar_buttons["settings"].isEnabled()
window._set_turn_running(False)
assert window._toolbar_buttons["connections"].isEnabled()
assert window._toolbar_buttons["settings"].isEnabled()

window.input.clear()
window.handle_event(RuntimeEvent(EventType.TURN_REJECTED, {"message": "请保留这条消息"}))
assert window.input.text() == "请保留这条消息"
assert window._messages[-1]["role"] == "system"
assert "处理中" in window._messages[-1]["content"]

window.startup_status.hide()
window.handle_event(RuntimeEvent(EventType.TURN_FAILED, {"kind": "timeout"}))
assert not window.startup_status.isVisible()
assert window._messages[-1]["role"] == "system"
assert "AI 连接响应超时" in window._messages[-1]["content"]
assert window.status_label.text() == "AI 连接超时"
assert window.status_label.isVisible()

for index in range(205):
    window._append_message("系统", f"continuous {index}", role="system")
assert len(window._messages) == 219
assert window._messages[0]["content"] == "user 0"
assert window._messages[-1]["content"] == "continuous 204"

window._set_status("正在思考", "thinking")
assert window.status_label.isVisible()

runtime.config = replace(runtime.config, agent=replace(runtime.config.agent, mode="agent"))
window._refresh_interaction_mode()
assert window.mode_label.text() == "任务模式"
assert window.attach_button.isEnabled()

runtime.config = replace(
    runtime.config,
    app=replace(runtime.config.app, language="en-US"),
)
dialog = MemoryDialog(runtime=runtime)
assert dialog.width() <= available.width()
assert dialog.height() <= available.height()
dialog.resize(560, 420)
dialog.show()
app.processEvents()
assert dialog.minimumSizeHint().width() <= 560
assert dialog.width() == 560
assert dialog.height() == 420

dialog.close()
window.hide()
app.processEvents()
print("responsive-desktop-ok")
"""
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "responsive-desktop-ok" in result.stdout


def archived_widget_test_control_window_uses_one_date_navigable_timeline_beside_avatar() -> None:
    script = r"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import time

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QBoxLayout

from lumina_lite.config.models import AppConfig, AppSection, CompanionSection
from lumina_lite.desktop.control_window import ControlWindow


class FakeRuntime:
    def __init__(self):
        self.config = AppConfig(
            app=AppSection(data_dir=Path.cwd() / ".tmp-timeline-test"),
            companion=CompanionSection(avatar_id="yexi"),
        )
        start = datetime(2026, 7, 1, tzinfo=timezone.utc)
        self.turns = [
            {
                "id": f"turn_{index:02d}",
                "time": (start + timedelta(days=index // 5, minutes=index)).isoformat(),
                "user_message": f"user {index}",
                "assistant_message": f"answer {index}",
            }
            for index in range(35)
        ]

    def recent_history(self, limit, *, before=None):
        eligible = self.turns
        if before:
            eligible = [turn for turn in eligible if turn["time"] < before]
        return eligible[-limit:]

    def history_dates(self):
        return sorted({turn["time"][:10] for turn in self.turns}, reverse=True)

    def history_for_date(self, day):
        return [turn for turn in self.turns if turn["time"][:10] == day]

    def capability_snapshot(self):
        return {"agent": {"available": True}}

    def return_avatar_idle(self):
        pass


app = QApplication.instance() or QApplication([])
window = ControlWindow(runtime=FakeRuntime())
window.resize(1100, 720)
window.show()
app.processEvents()

assert window._content_layout.direction() == QBoxLayout.Direction.LeftToRight
assert len(window._messages) == 60
assert window._messages[0]["content"] == "user 5"
assert window.history_button.isVisible()
assert window.load_earlier_button.isVisible()

scroll_bar = window.chat.verticalScrollBar()
assert scroll_bar.maximum() > scroll_bar.minimum()
previous_scroll_max = scroll_bar.maximum()
scroll_bar.setValue(scroll_bar.minimum())
app.processEvents()
app.processEvents()
assert len(window._messages) == 70
assert window._messages[0]["content"] == "user 0"
assert not window.load_earlier_button.isVisible()
assert scroll_bar.value() == scroll_bar.maximum() - previous_scroll_max
assert scroll_bar.value() > scroll_bar.minimum()

window._show_history_date("2026-07-01")
app.processEvents()
assert len(window._messages) == 10
assert window._messages[0]["content"] == "user 0"
assert window.return_latest_button.isVisible()
assert "2026-07-01" in window.conversation_date.text()
assert "user 0" in window.chat.toPlainText()

window._show_history_date("2026-07-06")
app.processEvents()
assert window.chat.verticalScrollBar().value() == window.chat.verticalScrollBar().minimum()
local_position = QPointF(10, 10)
global_position = QPointF(window.chat.viewport().mapToGlobal(QPoint(10, 10)))
wheel_up = QWheelEvent(
    local_position,
    global_position,
    QPoint(0, 0),
    QPoint(0, 120),
    Qt.MouseButton.NoButton,
    Qt.KeyboardModifier.NoModifier,
    Qt.ScrollPhase.ScrollUpdate,
    False,
)
QApplication.sendEvent(window.chat.viewport(), wheel_up)
app.processEvents()
app.processEvents()
assert len(window._messages) == 60
assert window._messages[0]["content"] == "user 0"

window._show_latest_history()
app.processEvents()
assert len(window._messages) == 60
assert not window.return_latest_button.isVisible()
assert "answer 34" in window.chat.toPlainText()

window.resize(640, 480)
app.processEvents()
assert window._content_layout.direction() == QBoxLayout.Direction.TopToBottom
assert window.unified_panel.width() <= window.centralWidget().width()

window.close()
app.processEvents()
print("date-navigable-timeline-ok")
"""
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "date-navigable-timeline-ok" in result.stdout


def archived_widget_test_conversation_history_dialog_emphasizes_only_dates_with_records() -> None:
    script = r"""
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from lumina_lite.desktop.i18n import translator
from lumina_lite.desktop.widgets.conversation_history_dialog import ConversationHistoryDialog

app = QApplication.instance() or QApplication([])
dialog = ConversationHistoryDialog(
    available_dates=["2026-07-01", "2026-07-05"],
    selected_date="2026-07-01",
    tr=translator("zh-CN").t,
)
assert dialog.width() == 430
assert dialog.selected_date() == "2026-07-01"
assert dialog.jump_button.isEnabled()

dialog.calendar.setSelectedDate(QDate(2026, 7, 3))
dialog._update_selection(dialog.calendar.selectedDate())
assert dialog.selected_date() == ""
assert not dialog.jump_button.isEnabled()
assert "没有" in dialog.selection_status.text()

dialog.calendar.setSelectedDate(QDate(2026, 7, 5))
dialog._update_selection(dialog.calendar.selectedDate())
assert dialog.selected_date() == "2026-07-05"
assert dialog.jump_button.isEnabled()
print("history-calendar-ok")
"""
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "history-calendar-ok" in result.stdout


def archived_widget_test_memory_dialog_slow_reads_writes_and_rebuilds_do_not_block_qt() -> None:
    script = r'''
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QThreadPool
from PySide6.QtWidgets import QApplication, QMessageBox

import lumina_lite.desktop.widgets.memory_dialog as dialog_module
from lumina_lite.config.models import AppConfig, AppSection


class SlowRuntime:
    def __init__(self):
        self.config = AppConfig(app=AppSection(data_dir=Path.cwd() / ".tmp-memory-dialog-test"))
        self.snapshot_value = "initial"
        self.read_delay = 0.3
        self.read_calls = 0
        self.read_started = threading.Event()
        self.worker_threads = []
        self.fail_snapshot = False

    def memory_snapshot(self):
        self.worker_threads.append(threading.get_ident())
        value = self.snapshot_value
        self.read_calls += 1
        self.read_started.set()
        time.sleep(self.read_delay)
        if self.fail_snapshot:
            raise RuntimeError("snapshot failed")
        return {"profile": value}

    def recent_history(self, limit):
        return [{"time": "2026-07-11T10:00:00", "user_message": "hi", "assistant_message": str(limit)}]

    def memory_items(self, **kwargs):
        return [{"id": "mem_1", "category": "profile", "status": "active", "content": self.snapshot_value}]

    def rebuild_memory_index(self):
        self.worker_threads.append(threading.get_ident())
        time.sleep(0.3)
        return 1


def wait_until(app, predicate, timeout=4.0):
    deadline = time.time() + timeout
    while not predicate() and time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    assert predicate()


app = QApplication.instance() or QApplication([])
runtime = SlowRuntime()
messages = []
warnings = []
dialog_module.QMessageBox.information = lambda *args, **kwargs: messages.append(args[2]) or QMessageBox.Ok
dialog_module.QMessageBox.warning = lambda *args, **kwargs: warnings.append(args[2]) or QMessageBox.Ok
main_thread = threading.get_ident()

started = time.perf_counter()
dialog = dialog_module.MemoryDialog(runtime=runtime)
elapsed = time.perf_counter() - started
assert elapsed < 0.15, elapsed
assert dialog._active_task is not None
assert not dialog.refresh_button.isEnabled()
wait_until(app, lambda: dialog._active_task is None)
assert "initial" in dialog.snapshot.toPlainText()
assert runtime.worker_threads and all(thread_id != main_thread for thread_id in runtime.worker_threads)

runtime.read_started.clear()
runtime.snapshot_value = "stale"
dialog.refresh()
assert runtime.read_started.wait(2)
runtime.snapshot_value = "fresh"
dialog.refresh()
wait_until(app, lambda: runtime.read_calls >= 3 and dialog._active_task is None)
assert "fresh" in dialog.snapshot.toPlainText()
assert "stale" not in dialog.snapshot.toPlainText()

started = time.perf_counter()
dialog._rebuild_index()
elapsed = time.perf_counter() - started
assert elapsed < 0.15, elapsed
assert not dialog.rebuild_button.isEnabled()
wait_until(app, lambda: dialog._active_task is None)
assert dialog.rebuild_button.isEnabled()
assert any("1" in message for message in messages)

runtime.read_delay = 0
runtime.fail_snapshot = True
dialog.refresh()
wait_until(app, lambda: dialog._active_task is None)
assert dialog.refresh_button.isEnabled()
assert warnings and "snapshot failed" in warnings[-1]

dialog.reject()
QThreadPool.globalInstance().waitForDone(3000)
print("async-memory-dialog-ok")
'''
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "async-memory-dialog-ok" in result.stdout


def archived_widget_test_dialog_focusable_fields_have_direct_accessible_names_or_buddies() -> None:
    script = r'''
import time
from pathlib import Path

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QLabel,
    QLineEdit,
    QSlider,
    QSpinBox,
    QWidget,
)

from lumina_lite.config.models import AppConfig, AppSection
from lumina_lite.desktop.widgets.ai_connections_dialog import AiConnectionsDialog
from lumina_lite.desktop.widgets.memory_dialog import MemoryDialog
from lumina_lite.desktop.widgets.settings_dialog import SettingsDialog


class MemoryRuntime:
    def __init__(self):
        self.config = AppConfig(app=AppSection(data_dir=Path.cwd() / ".tmp-accessibility-test"))

    def memory_snapshot(self):
        return {}

    def memory_items(self, **kwargs):
        return []


app = QApplication.instance() or QApplication([])
dialogs = [
    SettingsDialog(config=AppConfig()),
    AiConnectionsDialog(config=AppConfig()),
    MemoryDialog(runtime=MemoryRuntime()),
]
field_types = (QComboBox, QLineEdit, QSlider)
for dialog in dialogs:
    labels = dialog.findChildren(QLabel)
    for field in dialog.findChildren(QWidget):
        if not isinstance(field, field_types):
            continue
        if isinstance(field, QLineEdit) and isinstance(field.parentWidget(), QSpinBox):
            continue
        buddies = [label for label in labels if label.buddy() is field]
        assert field.accessibleName() or buddies, (
            type(dialog).__name__,
            type(field).__name__,
            field.objectName(),
        )

settings = dialogs[0]
assert settings.background_image.accessibleName()
assert settings.agent_workspace_root.accessibleName()
assert settings.speech_start_threshold.slider.accessibleName()
assert settings.speech_end_threshold.slider.accessibleName()
memory = dialogs[2]
assert memory.memory_category_filter.accessibleName()
assert len(memory._view_buttons) == 2
assert not hasattr(memory, "history_limit")

deadline = time.time() + 2
while memory._active_task is not None and time.time() < deadline:
    app.processEvents()
    time.sleep(0.01)
QThreadPool.globalInstance().waitForDone(3000)
print("dialog-accessibility-ok")
'''
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "dialog-accessibility-ok" in result.stdout
