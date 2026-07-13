from __future__ import annotations

import logging
import subprocess
import sys

import pytest

from tests.runtime_test_support import *  # noqa: F403


def test_desktop_close_hides_to_tray_without_shutting_down_runtime() -> None:
    script = """
from lumina_lite.companion.events import EventType
from lumina_lite.desktop.app_shell import DesktopShell

shell = DesktopShell()
assert shell.control_window.bridge._playback is shell.avatar_playback
assert shell.avatar_window._playback is shell.avatar_playback
assert shell.avatar_playback.bound_view_count() == 1
assert shell.control_window.window.title() == shell.config.app.name
assert shell.tray._tray.toolTip() == shell.config.app.name
shell.tray.set_language("en-US")
assert shell.tray._tray.toolTip() == shell.config.app.name
shell.tray.set_app_name("Renamed Companion")
assert shell.tray._tray.toolTip() == "Renamed Companion"
shell.tray.set_language("zh-CN")
assert shell.tray._tray.toolTip() == "Renamed Companion"
calls = []
original_set_frames = shell.avatar_playback.set_frames
def counted_set_frames(*args, **kwargs):
    calls.append((args, kwargs))
    return original_set_frames(*args, **kwargs)
shell.avatar_playback.set_frames = counted_set_frames
shell.events.publish(
    EventType.AVATAR_MOTION_REQUESTED,
    {
        "motion": "thinking",
        "display_name": "共享角色",
        "frame_paths": ["missing-frame-a.png", "missing-frame-b.png"],
        "loop": True,
    },
)
shell.app.processEvents()
assert len(calls) == 1
assert shell.avatar_playback.frame_index == 0
shell.avatar_playback._advance_frame()
assert shell.avatar_playback.frame_index == 0
assert shell.avatar_window.windowTitle() == "共享角色"
assert shell.control_window.bridge.characterName == "共享角色"
assert shell.control_window.bridge.avatarSource.endswith("missing-frame-a.png")
shell.avatar_window._frame_view.set_view_transform(scale=1.6)
assert shell.avatar_window._frame_view.view_transform()["scale"] == 1.6
assert not hasattr(shell.avatar_window, "_frame_timer")
assert not hasattr(shell.control_window, "_frame_timer")
shell.avatar_playback.set_frames(
    [],
    fps=8,
    frame_duration_ms=0,
    display_name="共享角色",
    motion="idle",
    loop=True,
    anchor_x=0.5,
    anchor_y=1.0,
)
shell.control_window.show()
shell.app.processEvents()
shell.control_window.bridge.windowAction("close")
shell.app.processEvents()
assert not shell.control_window.isVisible()
assert not shell.runtime._shutdown_event.is_set()
shell.show_control_window()
shell.app.processEvents()
assert shell.control_window.isVisible()
shell.tray._tray.hide()
shell.shutdown()
print("desktop-lifecycle-ok")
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
    assert "desktop-lifecycle-ok" in result.stdout


def test_avatar_frames_decode_off_main_thread_and_stale_results_are_ignored() -> None:
    script = r'''
import time

from PySide6.QtCore import QObject
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import QApplication

from lumina_lite.avatar.frame_cache import shared_image_cache
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController


class FakeView(QObject):
    def __init__(self):
        super().__init__()
        self.pixmap = QPixmap()

    def set_frame(self, pixmap, _anchor_x, _anchor_y):
        self.pixmap = pixmap


app = QApplication.instance() or QApplication([])
view = FakeView()
controller = AvatarPlaybackController()
controller.bind_view(view, lambda _name, _motion: QPixmap(2, 2))

original_load = shared_image_cache.load
def delayed_load(path):
    name = str(path)
    if "old" in name:
        time.sleep(0.25)
        size = 6
        color = QColor("red")
    else:
        time.sleep(0.02)
        size = 7
        color = QColor("green")
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(color)
    return image

shared_image_cache.load = delayed_load
started = time.perf_counter()
controller.set_frames(
    ["old-frame.webp", "old-frame-2.webp"],
    fps=8,
    frame_duration_ms=0,
    display_name="Avatar",
    motion="old",
    loop=True,
    anchor_x=0.5,
    anchor_y=1.0,
)
assert time.perf_counter() - started < 0.1
assert view.pixmap.size().width() == 2
assert not controller.timer_is_active()

controller.set_frames(
    ["new-frame.webp"],
    fps=8,
    frame_duration_ms=0,
    display_name="Avatar",
    motion="new",
    loop=True,
    anchor_x=0.5,
    anchor_y=1.0,
)
deadline = time.monotonic() + 2
while time.monotonic() < deadline and view.pixmap.size().width() != 7:
    app.processEvents()
    time.sleep(0.01)
assert view.pixmap.size().width() == 7

deadline = time.monotonic() + 1
while time.monotonic() < deadline:
    app.processEvents()
    time.sleep(0.01)
assert view.pixmap.size().width() == 7
assert controller.motion == "new"
controller.stop()
shared_image_cache.load = original_load
print("avatar-background-decode-ok")
'''
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "avatar-background-decode-ok" in result.stdout


def test_avatar_non_looping_timeline_waits_for_frames_and_finishes_once() -> None:
    script = r'''
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from lumina_lite.desktop.avatar_playback import AvatarPlaybackController

app = QApplication.instance() or QApplication([])
controller = AvatarPlaybackController()
finished = []
controller.motion_finished.connect(finished.append)
controller._start_frame_load = lambda generation, paths: None
controller.set_frames(
    ["frame-0.webp", "frame-1.webp", "frame-2.webp"],
    fps=8,
    frame_duration_ms=0,
    display_name="Avatar",
    motion="wave",
    loop=False,
    anchor_x=0.5,
    anchor_y=1.0,
)
assert not controller.timer_is_active()
first_image = QImage(2, 2, QImage.Format.Format_ARGB32)
controller._accept_decoded_image(controller._load_generation, "frame-0.webp", first_image)
assert controller.timer_is_active()
controller._frame_timer.stop()

controller._advance_frame()
assert controller.frame_index == 0
assert finished == []

controller._decoded_images["frame-1.webp"] = QImage(2, 2, QImage.Format.Format_ARGB32)
controller._advance_frame()
assert controller.frame_index == 1
controller._decoded_images["frame-2.webp"] = QImage(2, 2, QImage.Format.Format_ARGB32)
controller._advance_frame()
assert controller.frame_index == 2
controller._advance_frame()
assert finished == ["wave"]
assert not controller.timer_is_active()
controller.stop()
print("avatar-complete-timeline-ok")
'''
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "avatar-complete-timeline-ok" in result.stdout


def test_motion_tester_only_latest_action_can_return_to_idle() -> None:
    script = r'''
from pathlib import Path

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication

from lumina_lite.config.models import AppConfig, AppSection, CompanionSection
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.qml_bridge import QmlBridge

class FakeRuntime:
    def __init__(self):
        self.config = AppConfig(
            app=AppSection(data_dir=Path.cwd() / ".tmp-motion-tester"),
            companion=CompanionSection(character_id="yexi"),
        )
        self.played = []
        self.idle_calls = 0
    def recent_history(self, limit, *, before=None): return []
    def memory_snapshot(self): return {}
    def memory_items(self, **kwargs): return []
    def play_avatar_motion(self, motion, *, loop=None):
        self.played.append((motion, loop))
        return 6000
    def return_avatar_idle(self): self.idle_calls += 1
    def cancel_audio(self): pass

app = QApplication.instance() or QApplication([])
runtime = FakeRuntime()
playback = AvatarPlaybackController()
bridge = QmlBridge(runtime=runtime, playback=playback)
bridge.playMotion("sad")
bridge.playMotion("sleepy")
assert runtime.played == [("sad", False), ("sleepy", False)]

bridge._handle_avatar_metadata("Avatar", "sad")
playback.motion_finished.emit("sad")
assert runtime.idle_calls == 0
bridge._handle_avatar_metadata("Avatar", "sleepy")
playback.motion_finished.emit("sleepy")
assert runtime.idle_calls == 1
playback.motion_finished.emit("sleepy")
assert runtime.idle_calls == 1

bridge.shutdown()
playback.stop()
QThreadPool.globalInstance().waitForDone(3000)
print("latest-motion-owns-idle-ok")
'''
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "latest-motion-owns-idle-ok" in result.stdout


def test_avatar_motion_switch_keeps_current_pose_until_crossfade_target_is_ready() -> None:
    script = r'''
import time

from PySide6.QtCore import QObject
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import QApplication

from lumina_lite.avatar.frame_cache import shared_image_cache
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController, MOTION_TRANSITION_MS


class FakeView(QObject):
    def __init__(self):
        super().__init__()
        self.pixmap = QPixmap()
        self.transitions = []

    def set_frame(self, pixmap, _anchor_x, _anchor_y):
        self.pixmap = pixmap

    def transition_to_frame(self, pixmap, _anchor_x, _anchor_y, *, duration_ms):
        self.transitions.append((self.pixmap.width(), pixmap.width(), duration_ms))
        self.pixmap = pixmap


app = QApplication.instance() or QApplication([])
view = FakeView()
controller = AvatarPlaybackController()
controller.bind_view(view, lambda _name, _motion: QPixmap(2, 2))

original_load = shared_image_cache.load
def delayed_load(path):
    name = str(path)
    if "next" in name:
        time.sleep(0.2)
        size = 9
        color = QColor("green")
    else:
        size = 7
        color = QColor("red")
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(color)
    return image

shared_image_cache.load = delayed_load
controller.set_frames(
    ["current-frame.webp"],
    fps=8,
    frame_duration_ms=0,
    display_name="Avatar",
    motion="current",
    loop=True,
    anchor_x=0.5,
    anchor_y=1.0,
)
deadline = time.monotonic() + 1
while time.monotonic() < deadline and view.pixmap.width() != 7:
    app.processEvents()
    time.sleep(0.01)
assert view.pixmap.width() == 7

controller.set_frames(
    ["next-frame.webp"],
    fps=8,
    frame_duration_ms=0,
    display_name="Avatar",
    motion="next",
    loop=True,
    anchor_x=0.5,
    anchor_y=1.0,
)
assert view.pixmap.width() == 7
assert view.transitions == []

deadline = time.monotonic() + 1
while time.monotonic() < deadline and not view.transitions:
    app.processEvents()
    time.sleep(0.01)
assert view.transitions == [(7, 9, MOTION_TRANSITION_MS)]
assert view.pixmap.width() == 9
controller.stop()
shared_image_cache.load = original_load
print("avatar-motion-crossfade-ok")
'''
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "avatar-motion-crossfade-ok" in result.stdout


def test_avatar_frame_view_crossfade_survives_target_frame_advances() -> None:
    script = r'''
import time

from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QApplication

from lumina_lite.desktop.avatar_frame_view import AvatarFrameView


app = QApplication.instance() or QApplication([])
view = AvatarFrameView(minimum_size=(20, 20))
old_frame = QPixmap(8, 8)
old_frame.fill(QColor("red"))
first_target = QPixmap(9, 9)
first_target.fill(QColor("green"))
next_target = QPixmap(10, 10)
next_target.fill(QColor("blue"))

view.set_frame(old_frame, 0.5, 1.0)
view.transition_to_frame(first_target, 0.5, 1.0, duration_ms=120)
assert view.transition_is_active()
assert view._previous_pixmap.width() == 8

view.set_frame(next_target, 0.5, 1.0)
assert view.transition_is_active()
assert view._previous_pixmap.width() == 8
assert view._pixmap.width() == 10

deadline = time.monotonic() + 1
while time.monotonic() < deadline and view.transition_is_active():
    app.processEvents()
    time.sleep(0.01)
assert not view.transition_is_active()
assert view._previous_pixmap.isNull()
assert view._pixmap.width() == 10
print("avatar-view-crossfade-ok")
'''
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "avatar-view-crossfade-ok" in result.stdout


def archived_widget_test_desktop_conversation_and_memory_layout_remain_usable_on_small_windows() -> None:
    script = r"""
from dataclasses import replace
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
            companion=CompanionSection(character_id="yexi"),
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
            companion=CompanionSection(character_id="yexi"),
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


def test_setup_check_reports_only_required_missing_dependencies() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import setup_check_text

    text = setup_check_text(
        {
            "tools": {
                "node": {"available": False, "required": False},
                "codex": {"available": False, "required": True},
            },
            "chat_connection": {"configured": False},
            "agent_connection": {"configured": True},
            "workspace_required": False,
            "workspace_exists": False,
        },
        translator("zh-CN"),
    )

    assert "codex" in text
    assert "聊天连接还没有配置完整" in text
    assert "node" not in text
    assert "授权文件夹还不存在" not in text


def test_turn_thread_uses_the_token_captured_before_start() -> None:
    from lumina_lite.desktop.workers import TurnThread

    class FakeRuntime:
        def __init__(self) -> None:
            self.calls: list[tuple[str, int | None, str]] = []

        def turn_cancellation_token(self) -> int:
            return 17

        def submit_user_text(
            self,
            text: str,
            *,
            cancellation_token: int | None = None,
            parent_trace_id: str = "",
        ) -> None:
            self.calls.append((text, cancellation_token, parent_trace_id))

    runtime = FakeRuntime()
    thread = TurnThread(runtime=runtime, text="hello")  # type: ignore[arg-type]
    thread.run()

    assert runtime.calls == [("hello", 17, "")]


def test_voice_input_thread_finishes_stt_session_when_capture_start_fails(monkeypatch) -> None:
    from types import SimpleNamespace

    import lumina_lite.desktop.workers as workers

    class FakeRuntime:
        config = SimpleNamespace(audio=object())

        def __init__(self) -> None:
            self.started = 0
            self.finished = 0

        def stt_cancellation_token(self) -> int:
            return 4

        def stt_available(self) -> bool:
            return True

        def stt_unavailable_reason(self) -> str:
            return ""

        def start_stt_session(self, cancellation_token: int) -> None:
            assert cancellation_token == 4
            self.started += 1

        def finish_stt_session(self) -> None:
            self.finished += 1

    def fail_capture(**kwargs):
        del kwargs
        raise RuntimeError("microphone unavailable")

    monkeypatch.setattr(workers, "MicrophoneCapture", fail_capture)
    runtime = FakeRuntime()
    thread = workers.VoiceInputThread(runtime=runtime)  # type: ignore[arg-type]
    thread.run()

    assert runtime.started == 1
    assert runtime.finished == 1


def test_voice_input_thread_honors_stop_before_session_and_between_expensive_phases() -> None:
    from PySide6.QtCore import QCoreApplication

    from lumina_lite.desktop.workers import VoiceInputThread

    QCoreApplication.instance() or QCoreApplication([])

    class FakeRuntime:
        def __init__(self) -> None:
            self.availability_calls = 0
            self.started_tokens: list[int] = []
            self.cancelled = 0
            self.availability_entered = threading.Event()
            self.release_availability = threading.Event()

        def stt_cancellation_token(self) -> int:
            return 9

        def stt_available(self) -> bool:
            self.availability_calls += 1
            self.availability_entered.set()
            assert self.release_availability.wait(2)
            return True

        def stt_unavailable_reason(self) -> str:
            return ""

        def start_stt_session(self, cancellation_token: int) -> None:
            self.started_tokens.append(cancellation_token)

        def finish_stt_session(self) -> None:
            raise AssertionError("a cancelled session was marked as started")

        def cancel_stt(self) -> None:
            self.cancelled += 1

    stopped_before_run = FakeRuntime()
    first = VoiceInputThread(runtime=stopped_before_run)  # type: ignore[arg-type]
    first.requestInterruption()
    first.run()
    assert stopped_before_run.availability_calls == 0
    assert stopped_before_run.started_tokens == []

    runtime = FakeRuntime()
    thread = VoiceInputThread(runtime=runtime)  # type: ignore[arg-type]
    thread.start()
    assert runtime.availability_entered.wait(2)
    thread.requestInterruption()
    runtime.cancel_stt()
    runtime.release_availability.set()
    assert thread.wait(2_000)
    assert runtime.cancelled == 1
    assert runtime.started_tokens == []


def test_runtime_stt_session_token_prevents_cancelled_start_from_rearming_provider(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        memory=MemorySection(path=tmp_path / "memory"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path),
    )
    events = EventBus()
    providers = ProviderRegistry(config)

    class LifecycleSTT:
        provider_id = "lifecycle"
        available = True

        def __init__(self) -> None:
            self.start_count = 0
            self.stop_count = 0

        def start(self) -> None:
            self.start_count += 1

        def stop(self) -> None:
            self.stop_count += 1

    provider = LifecycleSTT()
    providers.stt = provider  # type: ignore[assignment]
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=MemoryService(
            store=MarkdownMemoryStore(config.memory.path),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=providers,
        avatar_director=AvatarDirector(events),
    )
    stale_token = runtime.stt_cancellation_token()

    runtime.cancel_stt()
    try:
        runtime.start_stt_session(stale_token)
    except InterruptedError:
        pass
    else:
        raise AssertionError("cancelled STT session token rearmed the provider")

    assert provider.start_count == 0
    current_token = runtime.stt_cancellation_token()
    runtime.start_stt_session(current_token)
    assert provider.start_count == 1
    runtime.finish_stt_session()
    runtime.shutdown()


def test_config_loader_rejects_semantically_invalid_values(tmp_path: Path) -> None:
    config_path = tmp_path / "invalid-values.toml"
    config_path.write_text(
        """
[agent]
permission_mode = "unsafe"
command_timeout_seconds = -1

[providers]
tts = "unknown"

[audio]
speech_start_threshold = 0.1
speech_end_threshold = 0.9
""".strip(),
        encoding="utf-8",
    )

    loaded = load_config(config_path)

    assert loaded.config_recovery.reason == "invalid_fields"
    assert set(loaded.config_recovery.invalid_fields) >= {
        "agent.permission_mode",
        "agent.command_timeout_seconds",
        "providers.tts",
        "audio.speech_start_threshold",
        "audio.speech_end_threshold",
    }
    assert loaded.agent.permission_mode == DEFAULT_CONFIG["agent"]["permission_mode"]
    assert loaded.agent.command_timeout_seconds == DEFAULT_CONFIG["agent"]["command_timeout_seconds"]
    assert loaded.providers.tts == DEFAULT_CONFIG["providers"]["tts"]


def test_config_service_rejects_unknown_patch_boundaries() -> None:
    service = ConfigService.in_memory(AppConfig())

    try:
        service.update({"packaging": {"portable_mode": True}}, persist=False)
    except ValueError as exc:
        assert "unknown config sections" in str(exc)
    else:
        raise AssertionError("unknown config section was silently ignored")


def test_runtime_emits_config_recovery_notice_on_start(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path),
        config_recovery=ConfigRecoveryStatus(
            recovered=True,
            reason="damaged_toml",
            source_path=str(tmp_path / "lumina-lite.toml"),
        ),
    )
    events = EventBus()
    notices: list[dict[str, object]] = []

    def capture(event) -> None:
        if event.type is EventType.CONFIG_RECOVERY_NOTICE:
            notices.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.start()
    runtime.start()

    assert len(notices) == 1
    assert notices[0]["reason"] == "damaged_toml"
    assert notices[0]["source_path"].endswith("lumina-lite.toml")


def test_runtime_clears_config_recovery_status_after_settings_save(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path),
        config_recovery=ConfigRecoveryStatus(
            recovered=True,
            reason="invalid_fields",
            source_path=str(tmp_path / "lumina-lite.toml"),
            invalid_fields=("companion",),
        ),
    )
    events = EventBus()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=MemoryService(
            store=MarkdownMemoryStore(config.memory.path),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )

    runtime.clear_config_recovery_status()

    assert runtime.config.config_recovery.recovered is False
    assert runtime.config.config_recovery.reason == ""
    assert runtime.config.config_recovery.invalid_fields == ()
    assert runtime.config.config_recovery.source_path.endswith("lumina-lite.toml")


def test_runtime_emits_tts_events_when_tts_available(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path),
    )
    events = EventBus()
    seen: list[EventType] = []
    avatar_events = []
    tts_started_payloads: list[dict[str, object]] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type is EventType.AVATAR_MOTION_REQUESTED:
            avatar_events.append(event)
        if event.type is EventType.TTS_STARTED:
            tts_started_payloads.append(event.payload)

    events.subscribe(capture)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.tts = FakeTTSProvider()
    manifest = load_avatar_manifest(package_asset_path("characters", "yexi", "avatar.json"))
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events, sprite_player=SpritePlayer(manifest)),
    )

    runtime.submit_user_text("我今天有点焦虑，也有点难受。")

    deadline = time.time() + 2
    while not providers.tts.spoken and time.time() < deadline:
        time.sleep(0.01)

    assert EventType.TTS_STARTED in seen
    assert EventType.TTS_FINISHED in seen
    assert tts_started_payloads[-1]["style"] == "soft"
    assert providers.tts.spoken
    assert providers.tts.styles
    assert all(style == "soft" for style in providers.tts.styles)
    speaking_event = next(event for event in avatar_events if event.payload["motion"] == "speaking")
    assert speaking_event.payload["duration_ms"] > 0
    assert speaking_event.payload["frame_duration_ms"] >= 16
    assert speaking_event.payload["loop"] is False


def test_runtime_tts_keeps_commas_and_control_breaks_in_one_utterance(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path, command_timeout_seconds=45),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = PunctuatedLLMProvider()
    providers.tts = FakeTTSProvider()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("hello")

    deadline = time.time() + 2
    while not providers.tts.spoken and time.time() < deadline:
        time.sleep(0.01)

    assert providers.tts.spoken == ["你好，我在，稍等马上来。"]


def test_runtime_splits_long_completed_reply_for_tts(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path, command_timeout_seconds=45),
    )
    events = EventBus()
    tts_started_payloads: list[dict[str, object]] = []
    events.subscribe(lambda event: tts_started_payloads.append(event.payload) if event.type is EventType.TTS_STARTED else None)
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = LongReplyLLMProvider()
    providers.tts = FakeTTSProvider()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("hello")

    deadline = time.time() + 2
    while len(providers.tts.spoken) < 3 and time.time() < deadline:
        time.sleep(0.01)

    assert providers.tts.spoken == speech_chunks(LongReplyLLMProvider.REPLY)
    assert len(providers.tts.spoken) >= 3
    assert [payload["chunk_index"] for payload in tts_started_payloads] == list(range(1, len(providers.tts.spoken) + 1))
    assert {payload["chunk_count"] for payload in tts_started_payloads} == {len(providers.tts.spoken)}
    assert providers.tts.styles == ["natural"] * len(providers.tts.spoken)


def test_runtime_stops_previous_tts_when_new_turn_starts(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = ShortSentenceLLMProvider()
    providers.tts = BlockingTTSProvider()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("first")
    assert providers.tts.started.wait(2)
    stop_count_before = providers.tts.stop_count

    runtime.submit_user_text("second")

    assert providers.tts.stop_count > stop_count_before
    providers.tts.stop()


def test_vad_does_not_start_from_short_noise() -> None:
    import numpy as np

    vad = VADProcessor(window_size=15, speech_start_threshold=0.8)
    vad.vad = None
    timeline = np.arange(vad.frame_size, dtype=np.float32) / vad.sample_rate
    frame = (0.04 * np.sin(2 * np.pi * 220 * timeline)).astype(np.float32)

    statuses = [vad.process_frame(frame).status for _ in range(3)]

    assert statuses == ["silence", "silence", "silence"]
    assert vad.is_speaking is False


def test_vad_finishes_when_noise_is_not_voice_like() -> None:
    import numpy as np

    vad = VADProcessor(window_size=5, speech_start_threshold=0.8, speech_end_threshold=0.2)
    vad.vad = None
    timeline = np.arange(vad.frame_size, dtype=np.float32) / vad.sample_rate
    voiced = (0.04 * np.sin(2 * np.pi * 220 * timeline)).astype(np.float32)
    non_voice_noise = np.full(vad.frame_size, 0.02, dtype=np.float32)

    statuses = [vad.process_frame(voiced).status for _ in range(15)]
    statuses.extend(vad.process_frame(non_voice_noise).status for _ in range(5))

    assert "speech_start" in statuses
    assert "speech_end" in statuses
    assert vad.is_speaking is False


def test_vad_ends_after_short_tail_silence_even_if_vad_sticks() -> None:
    import numpy as np

    vad = VADProcessor(window_size=5, speech_start_threshold=0.8, speech_end_threshold=0.2)
    vad.vad = None
    timeline = np.arange(vad.frame_size, dtype=np.float32) / vad.sample_rate
    voiced = (0.04 * np.sin(2 * np.pi * 220 * timeline)).astype(np.float32)

    for _ in range(15):
        vad.process_frame(voiced)
    assert vad.is_speaking is True

    vad._is_tail_silence = lambda is_speech, rms, peak: True  # type: ignore[method-assign]
    statuses = [vad.process_frame(voiced).status for _ in range(vad.end_silence_frames)]

    assert statuses[-1] == "speech_end"
    assert vad.is_speaking is False


def test_sensevoice_prepares_low_volume_audio() -> None:
    import numpy as np

    timeline = np.arange(16000, dtype=np.float32) / 16000
    quiet = (0.004 * np.sin(2 * np.pi * 220 * timeline) + 0.02).astype(np.float32)

    prepared = _prepare_audio_for_sensevoice(quiet)

    assert prepared.dtype == np.float32
    assert abs(float(np.mean(prepared))) < 0.0001
    assert float(np.sqrt(np.mean(prepared**2))) > 0.03
    assert float(np.max(np.abs(prepared))) <= 1.0


def test_sensevoice_cleans_mixed_case_protocol_tags() -> None:
    text = "<|zh|><|NEUTRAL|><|Speech|><|withitn|>你好"

    assert _clean_sensevoice_text(text) == "你好"


def test_runtime_ignores_stt_filler_noise(tmp_path: Path) -> None:
    import numpy as np

    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    finished: list[str] = []
    events.subscribe(
        lambda event: finished.append(str(event.payload.get("text") or "")) if event.type is EventType.STT_FINISHED else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.stt = FakeSTTProvider("嗯。")
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    text = runtime.transcribe_user_audio(np.zeros(16000, dtype=np.float32))

    assert text == ""
    assert finished == [""]


def test_recent_user_state_softens_practical_tts_style() -> None:
    from lumina_lite.companion.assessment import assess_companion_turn
    from lumina_lite.companion.speech_pipeline import tts_style_for_assessment

    assessment = assess_companion_turn(
        "下一步怎么做？",
        episodes_context="用户状态：我最近总是焦虑\n\n当时回应：我先听你说完。",
    )
    direct_assessment = assess_companion_turn(
        "我现在很焦虑，别安慰我，直接告诉我下一步怎么做。",
        episodes_context="用户状态：我最近总是焦虑",
    )

    assert assessment.response_style == "practical"
    assert assessment.recent_user_state == "我最近总是焦虑"
    assert tts_style_for_assessment(assessment) == "soft"
    assert direct_assessment.intimacy == "needs_space"
    assert tts_style_for_assessment(direct_assessment) == "clear"


def test_control_window_copies_attachments_into_workspace_uploads(tmp_path: Path) -> None:
    from lumina_lite.desktop.attachments import copy_files_to_uploads, merge_input_with_uploads
    from lumina_lite.desktop.i18n import translator

    source = tmp_path / "source.txt"
    source.write_text("hello", encoding="utf-8")
    workspace = tmp_path / "workspace"

    first = copy_files_to_uploads([str(source)], workspace_root=workspace, should_stop=lambda: False)
    second = copy_files_to_uploads([str(source)], workspace_root=workspace, should_stop=lambda: False)

    assert first == ["uploads/source.txt"]
    assert second == ["uploads/source-2.txt"]
    assert (workspace / "uploads" / "source.txt").read_text(encoding="utf-8") == "hello"
    assert merge_input_with_uploads("总结一下", first, translator("zh-CN")) == (
        "总结一下 请读取这些已上传文件：uploads/source.txt"
    )


def test_attachment_staging_cancellation_archives_only_its_partial_file(tmp_path: Path) -> None:
    from lumina_lite.desktop.attachments import AttachmentStagingCancelled, copy_files_to_uploads

    source = tmp_path / "large.bin"
    source.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    workspace = tmp_path / "workspace"
    checks = 0

    def should_stop() -> bool:
        nonlocal checks
        checks += 1
        return checks >= 4

    with pytest.raises(AttachmentStagingCancelled):
        copy_files_to_uploads(
            [str(source)],
            workspace_root=workspace,
            should_stop=should_stop,
        )

    assert not (workspace / "uploads" / "large.bin").exists()
    assert not list((workspace / "uploads" / ".staging").glob("*.part"))
    archived = list((workspace / "uploads" / ".staging-archive").glob("*.cancelled"))
    assert len(archived) == 1
    assert archived[0].stat().st_size == 1024 * 1024


def test_attachment_thread_cancelled_before_run_never_touches_workspace(tmp_path: Path) -> None:
    from lumina_lite.desktop.workers import AttachmentStagingThread

    source = tmp_path / "source.txt"
    source.write_text("hello", encoding="utf-8")
    workspace = tmp_path / "workspace"
    thread = AttachmentStagingThread(
        files=[str(source)],
        workspace_root=workspace,
        generation=1,
    )

    thread.requestInterruption()
    thread.run()

    assert thread.cancelled is True
    assert thread.rel_paths == []
    assert not workspace.exists()


def test_control_window_summarizes_assistant_finished_companion_status() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import assistant_finished_status_text

    payload = {
        "assessment": {
            "intent": "planning",
            "relationship_role": "long_term_companion",
        }
    }

    assert assistant_finished_status_text(payload, translator("zh-CN")) == "长期伙伴·推进"
    assert assistant_finished_status_text(payload, translator("en-US")) == "Long-term Planning"
    assert assistant_finished_status_text({"assessment": {"intent": "chat"}}, translator("zh-CN")) == "陪伴模式"
    assert assistant_finished_status_text({}, translator("zh-CN")) == ""


def test_control_window_summarizes_response_strategy_in_companion_status() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import assistant_finished_status_text

    support_payload = {
        "assessment": {
            "intent": "emotional_support",
            "relationship_role": "long_term_companion",
            "response_strategy": {"priority": "comfort_first"},
        }
    }
    direct_payload = {
        "assessment": {
            "intent": "emotional_support",
            "response_strategy": {"priority": "direct_but_warm"},
        }
    }
    unknown_payload = {
        "assessment": {
            "intent": "planning",
            "response_strategy": {"priority": "custom_strategy"},
        }
    }

    assert assistant_finished_status_text(support_payload, translator("zh-CN")) == "长期伙伴·安抚·先安抚"
    assert assistant_finished_status_text(direct_payload, translator("zh-CN")) == "安抚·直接但温和模式"
    assert assistant_finished_status_text(support_payload, translator("en-US")) == "Long-term Support · comfort first"
    assert assistant_finished_status_text(unknown_payload, translator("zh-CN")) == "推进·custom_strategy模式"


def test_control_window_formats_turn_state_detail_text() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import turn_state_detail_text

    tr = translator("zh-CN")
    assessment = {
        "intent": "emotional_support",
        "emotion": "low",
        "intimacy": "needs_comfort",
        "response_style": "gentle",
        "relationship_role": "long_term_companion",
        "relationship_stage": "established",
        "response_strategy": {
            "priority": "comfort_first",
            "opening": "先用短句接住用户状态",
            "depth": "先陪伴，再给一个很小、可承受的下一步",
            "avoid": "不要立刻抛任务清单",
        },
        "signals": {
            "emotion_category": "low",
            "has_planning": False,
        },
    }
    context_pack = {
        "phase": "chat",
        "intent": "emotional_support",
        "emotion": "low",
        "response_style": "gentle",
        "user_message_chars": 14,
        "section_lengths": {
            "relationship_context": 32,
            "capability_boundary": 28,
            "episodes_context": 0,
        },
        "section_present": {
            "relationship_context": True,
            "capability_boundary": True,
            "episodes_context": False,
        },
        "previews": {
            "relationship_context": "关系角色：长期伙伴",
            "companion_state": "- 回复优先级: comfort_first",
        },
    }

    text = turn_state_detail_text(assessment, context_pack, tr)

    assert "本轮判断" in text
    assert "意图: emotional_support" in text
    assert "策略: 先安抚" in text
    assert "开场: 先用短句接住用户状态" in text
    assert "判断信号: emotion_category=low" in text
    assert "进入模型的上下文" in text
    assert "用户输入长度：14 字" in text
    assert "- relationship_context: 有, 32 字" in text
    assert "- episodes_context: 无, 0 字" in text
    assert "关系角色：长期伙伴" in text
    assert turn_state_detail_text({}, {}, tr) == "还没有可查看的回合状态。先发送一条消息，再回来查看。"


def test_control_window_formats_turn_state_history_newest_first_and_limited() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import turn_state_history_detail_text

    tr = translator("zh-CN")
    history = [
        {
            "user_message": f"第 {index} 轮用户消息",
            "assistant_message": f"第 {index} 轮回复",
            "assessment": {
                "intent": "planning" if index % 2 else "emotional_support",
                "emotion": "focused" if index % 2 else "low",
                "response_strategy": {
                    "priority": "shared_progress" if index % 2 else "comfort_first",
                    "opening": "先给判断" if index % 2 else "先用短句接住用户状态",
                },
            },
            "context_packs": [
                {
                    "phase": "chat",
                    "intent": "planning" if index % 2 else "emotional_support",
                    "user_message_chars": index,
                    "section_lengths": {"relationship_context": index},
                    "section_present": {"relationship_context": True},
                }
            ],
        }
        for index in range(1, 10)
    ]

    text = turn_state_history_detail_text(history, tr, limit=3)

    assert text.index("回合 9") < text.index("回合 8") < text.index("回合 7")
    assert "第 9 轮用户消息" in text
    assert "第 8 轮回复" in text
    assert "策略: 共同推进" in text
    assert "策略: 先安抚" in text
    assert "回合 6" not in text
    assert turn_state_history_detail_text([], tr) == "还没有可查看的回合状态。先发送一条消息，再回来查看。"


def test_control_window_formats_config_recovery_notice_plainly() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import config_recovery_notice_text

    text = config_recovery_notice_text(
        {
            "reason": "invalid_fields",
            "source_path": "config/lumina-lite.toml",
            "invalid_fields": ["companion.system_prompt"],
        },
        translator("zh-CN"),
    )

    assert "配置已恢复默认值" in text
    assert "未知字段或类型错误" in text
    assert "当前已使用默认配置继续启动" in text
    assert "config/lumina-lite.toml" in text
    assert "companion.system_prompt" in text


def test_settings_dialog_formats_config_recovery_notice_and_location(tmp_path: Path) -> None:
    from lumina_lite.desktop.config_recovery import config_recovery_location, config_recovery_text
    from lumina_lite.desktop.i18n import translator

    config_path = tmp_path / "config" / "lumina-lite.toml"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        config_recovery=ConfigRecoveryStatus(
            recovered=True,
            reason="damaged_toml",
            source_path=str(config_path),
            invalid_fields=("companion",),
        ),
    )

    text = config_recovery_text(config, translator("zh-CN"))

    assert "配置文件格式损坏" in text
    assert "当前已使用默认配置继续启动" in text
    assert str(config_path) in text
    assert "companion" in text
    assert config_recovery_location(config) == config_path.parent


def test_runtime_maps_emotion_tags_to_avatar_motion_and_hides_tags(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    messages: list[str] = []
    motions: list[str] = []
    events.subscribe(
        lambda event: messages.append(str(event.payload.get("content") or ""))
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED
        else None
    )
    events.subscribe(
        lambda event: motions.append(str(event.payload.get("motion") or ""))
        if event.type is EventType.AVATAR_MOTION_REQUESTED
        else None
    )
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    providers.llm = EmotionLLMProvider()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=providers,
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("hello")

    assert "happy" in motions
    assert messages == ["你好。"]
    history = memory.list_recent_turns(1)
    assert history[0]["assistant_message"] == "你好。"


def test_openai_compatible_provider_builds_chat_payload(monkeypatch) -> None:
    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return b'{"choices":[{"message":{"content":"hello from model"}}]}'

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        captured["body"] = request.data.decode("utf-8")
        captured["headers"] = dict(request.header_items())
        return FakeResponse()

    monkeypatch.setattr("lumina_lite.providers.llm.openai_compatible.urlopen", fake_urlopen)
    provider = OpenAICompatibleLLMProvider(
        connection_id="test-openai",
        endpoint="https://gen.pollinations.ai/v1/chat/completions",
        model="openai",
        api_key="sk_test",
    )

    provider.start()
    reply = provider.generate_reply(
        CompanionContext(
            user_id="tester",
            user_name="Tester",
            character_id="default",
            session_id="test",
        ),
        _pack("记住我喜欢中文"),
    )

    payload = captured["body"]
    assert reply == "hello from model"
    assert captured["url"] == "https://gen.pollinations.ai/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer sk_test"
    assert "openai" in payload
    assert "记住我喜欢中文" in payload


def test_openai_compatible_conversation_turn_requests_json_object(monkeypatch) -> None:
    from lumina_lite.companion.context_pack import ContextPack

    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return b'{"choices":[{"message":{"content":"{\\"route\\":\\"chat\\",\\"assistant_reply\\":\\"ok\\",\\"task\\":null}"}}]}'

    def fake_urlopen(request, timeout):
        captured["body"] = request.data.decode("utf-8")
        return FakeResponse()

    monkeypatch.setattr("lumina_lite.providers.llm.openai_compatible.urlopen", fake_urlopen)
    provider = OpenAICompatibleLLMProvider(
        connection_id="test-openai",
        endpoint="https://example.test/v1/chat/completions",
        model="deepseek-v4-flash",
        api_key="sk_test",
    )

    provider.start()
    provider.generate_reply(
        CompanionContext(
            user_id="tester",
            user_name="Tester",
            character_id="default",
            session_id="test",
        ),
        ContextPack(user_message="聊聊", request_purpose="conversation_turn"),
    )

    payload = json.loads(captured["body"])
    assert payload["response_format"] == {"type": "json_object"}


def test_pollinations_without_key_uses_non_streaming_anonymous_endpoint(monkeypatch, caplog) -> None:
    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return b'{"choices":[{"message":{"content":"anonymous reply"}}]}'

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["body"] = request.data.decode("utf-8")
        captured["headers"] = dict(request.header_items())
        return FakeResponse()

    monkeypatch.setattr("lumina_lite.providers.llm.openai_compatible.urlopen", fake_urlopen)
    provider = OpenAICompatibleLLMProvider(
        connection_id="builtin:pollinations",
        endpoint="https://text.pollinations.ai/openai",
        model="openai-fast",
        streaming=False,
    )

    with caplog.at_level(logging.INFO, logger="lumina_lite.ai"):
        provider.start()
        chunks = list(
            provider.stream_reply(
                CompanionContext(
                    user_id="tester",
                    user_name="Tester",
                    character_id="default",
                    session_id="test",
                ),
                _pack("hello"),
            )
        )

    headers = {key.lower(): value for key, value in captured["headers"].items()}
    assert chunks == ["anonymous reply"]
    assert captured["url"] == "https://text.pollinations.ai/openai"
    assert "authorization" not in headers
    assert "user-agent" in headers
    assert "openai-fast" in captured["body"]
    assert "AI REQUEST" in caplog.text
    assert "purpose=chat" in caplog.text
    assert "session_id=test" in caplog.text
    assert "LLM REQUEST MESSAGES BEGIN" in caplog.text
    assert '"content": "hello"' in caplog.text
    assert "AI RESPONSE" in caplog.text
    assert "LLM RESPONSE CONTENT BEGIN" in caplog.text
    assert "anonymous reply" in caplog.text
    assert "Authorization" not in caplog.text


def test_openai_compatible_provider_classifies_stream_read_timeout(monkeypatch) -> None:
    from lumina_lite.providers.types import ProviderRequestError

    class TimeoutResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def __iter__(self):
            return self

        def __next__(self):
            raise TimeoutError("The read operation timed out")

        def close(self):
            return None

    monkeypatch.setattr(
        "lumina_lite.providers.llm.openai_compatible.urlopen",
        lambda request, timeout: TimeoutResponse(),
    )
    provider = OpenAICompatibleLLMProvider(
        connection_id="test-openai",
        endpoint="https://example.test/v1/chat/completions",
        model="test-model",
    )

    provider.start()
    with pytest.raises(ProviderRequestError) as captured:
        list(
            provider.stream_reply(
                CompanionContext(
                    user_id="tester",
                    user_name="Tester",
                    character_id="default",
                    session_id="test",
                ),
                _pack("hello"),
            )
        )

    assert captured.value.kind == "timeout"
    assert "read operation timed out" in captured.value.detail


def test_openai_compatible_plain_request_has_no_implicit_role_prompt(monkeypatch) -> None:
    from lumina_lite.companion.context_pack import ContextPack

    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return b'{"choices":[{"message":{"content":"ok"}}]}'

    def fake_urlopen(request, timeout):
        captured["body"] = request.data.decode("utf-8")
        return FakeResponse()

    monkeypatch.setattr("lumina_lite.providers.llm.openai_compatible.urlopen", fake_urlopen)
    provider = OpenAICompatibleLLMProvider(
        connection_id="test-openai",
        endpoint="https://example.test/v1/chat/completions",
        model="openai",
        api_key="sk_test",
    )

    provider.start()
    provider.generate_reply(
        CompanionContext(
            user_id="tester",
            user_name="Tester",
            character_id="yexi",
            session_id="test",
        ),
        ContextPack(user_message="你好"),
    )

    payload = json.loads(captured["body"])
    assert payload["messages"] == [{"role": "user", "content": "你好"}]


def test_lite_config_writer_round_trips(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Old"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path, command_timeout_seconds=45),
    )

    config_path = tmp_path / "lumina-lite.toml"
    service = ConfigService(config=config, path=config_path)
    service.update(
        {
            "app": {"language": "en-US"},
            "desktop": {"background_image": "D:/wallpaper.png"},
            "companion": {
                "character_id": "yexi",
                "display_name": "小夜",
                "user_name": "New User",
                "system_prompt": "你是夜希。",
            },
            "memory": {"path": str(tmp_path / "memory2")},
            "ai": {
                "chat_profile_id": "chat-main",
                "execution_profile_id": "agent-main",
                "profiles": [
                    {
                        "profile_id": "chat-main",
                        "name": "Chat Main",
                        "api_key": "sk_test",
                        "chat_endpoint": "https://chat.example/v1/chat/completions",
                        "chat_model": "openai",
                        "context_window_tokens": 32768,
                        "max_output_tokens": 4096,
                    },
                    {
                        "profile_id": "agent-main",
                        "name": "Agent Main",
                        "api_key": "agent-key",
                        "anthropic_base_url": "https://agent.example/anthropic",
                        "execution_model": "agent-main",
                        "heavy_model": "agent-heavy",
                        "balanced_model": "agent-balanced",
                        "light_model": "agent-light",
                        "subagent_model": "agent-sub",
                        "effort_level": "high",
                    },
                ],
            },
            "providers": {
                "tts": "edge",
                "tts_voice": "zh-CN-XiaoxiaoNeural",
            },
            "agent": {
                "mode": "agent",
                "cli_id": "claude_code",
                "auth_mode": "api",
                "workspace_root": str(tmp_path / "agent-workspace"),
            },
        }
    )
    loaded = load_config(config_path)

    assert loaded.app.language == "en-US"
    assert loaded.companion.user_name == "New User"
    assert loaded.companion.character_id == "yexi"
    assert loaded.companion.display_name == "小夜"
    assert loaded.companion.system_prompt == "你是夜希。"
    assert Path(loaded.desktop.background_image) == Path("D:/wallpaper.png")
    assert loaded.memory.path == tmp_path / "memory2"
    chat_connection = resolve_profile(loaded.ai, loaded.ai.chat_profile_id)
    agent_connection = resolve_profile(loaded.ai, loaded.ai.execution_profile_id)
    assert chat_connection is not None
    assert chat_connection.api_key == "sk_test"
    assert chat_connection.context_window_tokens == 32768
    assert chat_connection.max_output_tokens == 4096
    assert loaded.providers.tts == "edge"
    assert loaded.providers.tts_voice == "zh-CN-XiaoxiaoNeural"
    assert loaded.agent.mode == "agent"
    assert loaded.agent.cli_id == "claude_code"
    assert loaded.agent.auth_mode == "api"
    assert loaded.agent.workspace_root == tmp_path / "agent-workspace"
    assert loaded.agent.command_timeout_seconds == 45
    assert agent_connection is not None
    assert agent_connection.api_key == "agent-key"
    cli_config = resolve_cli_provider_config(loaded.ai, loaded.agent.cli_id, loaded.agent.auth_mode)
    assert cli_config.base_url == "https://agent.example/anthropic"
    assert cli_config.model == "agent-main"
    assert cli_config.heavy_model == "agent-heavy"
    assert cli_config.balanced_model == "agent-balanced"
    assert cli_config.light_model == "agent-light"
    assert cli_config.subagent_model == "agent-sub"
    assert cli_config.effort_level == "high"


def test_lite_example_config_matches_default_runtime_schema(monkeypatch) -> None:
    monkeypatch.delenv("LUMINA_LITE_LLM_API_KEY", raising=False)

    loaded = load_config("config/lumina-lite.example.toml")

    assert loaded.app.name == DEFAULT_CONFIG["app"]["name"]
    assert loaded.desktop.start_control_window == DEFAULT_CONFIG["desktop"]["start_control_window"]
    assert loaded.companion.character_id == DEFAULT_CONFIG["companion"]["character_id"]
    assert loaded.companion.system_prompt == DEFAULT_CONFIG["companion"]["system_prompt"]
    assert loaded.companion.system_prompt == ""
    assert loaded.agent.mode == DEFAULT_CONFIG["agent"]["mode"]
    assert loaded.agent.cli_id == DEFAULT_CONFIG["agent"]["cli_id"]
    assert loaded.agent.auth_mode == DEFAULT_CONFIG["agent"]["auth_mode"]
    assert loaded.agent.workspace_root == loaded.app.data_dir / DEFAULT_CONFIG["agent"]["workspace_root"]
    assert loaded.agent.command_timeout_seconds == DEFAULT_CONFIG["agent"]["command_timeout_seconds"]
    assert loaded.memory.path == loaded.app.data_dir / DEFAULT_CONFIG["memory"]["path"]
    assert loaded.memory.recent_turn_limit == DEFAULT_CONFIG["memory"]["recent_turn_limit"]
    assert loaded.audio.vad_aggressiveness == DEFAULT_CONFIG["audio"]["vad_aggressiveness"]
    assert loaded.ai.chat_profile_id == DEFAULT_CONFIG["ai"]["chat_profile_id"]
    assert loaded.providers.tts == DEFAULT_CONFIG["providers"]["tts"]
    assert loaded.providers.stt == DEFAULT_CONFIG["providers"]["stt"]
    assert not hasattr(loaded.memory, "enable_" + "embed" + "ding_index")
    assert not hasattr(loaded.providers, "vis" + "ion")


def test_config_paths_are_rooted_independently_from_process_working_directory(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project_root = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(tmp_path)

    loaded = load_config("config/lumina-lite.example.toml")

    assert loaded.app.data_dir == project_root / "data"
    assert loaded.memory.path == loaded.app.data_dir / "memory"
    assert loaded.agent.workspace_root == loaded.app.data_dir / "agent-workspace"
    assert Path(loaded.providers.stt_model_dir) == loaded.app.data_dir / "models" / "sense-voice"


def test_config_service_normalizes_relative_data_paths_after_updates(tmp_path: Path) -> None:
    data_dir = tmp_path / "runtime-data"
    config = AppConfig(
        app=AppSection(data_dir=data_dir),
        memory=MemorySection(path=Path("memory")),
        agent=AgentSection(workspace_root=Path("agent-workspace")),
        providers=ProvidersSection(stt_model_dir="models/sense-voice"),
    )
    service = ConfigService.in_memory(config)

    assert service.config.memory.path == data_dir / "memory"
    assert service.config.agent.workspace_root == data_dir / "agent-workspace"
    assert Path(service.config.providers.stt_model_dir) == data_dir / "models" / "sense-voice"

    updated = service.update({"memory": {"path": "alternate-memory"}}, persist=False)

    assert updated.memory.path == data_dir / "alternate-memory"


def test_missing_config_uses_yexi_companion_defaults(tmp_path: Path) -> None:
    loaded = load_config(tmp_path / "missing.toml")

    assert loaded.config_recovery.recovered is False
    assert loaded.companion.character_id == "yexi"
    assert loaded.companion.system_prompt == DEFAULT_CONFIG["companion"]["system_prompt"]
    assert loaded.companion.system_prompt == ""


def test_damaged_toml_config_falls_back_to_yexi_companion_defaults(tmp_path: Path) -> None:
    config_path = tmp_path / "damaged.toml"
    config_path.write_text(
        """
[companion
system_prompt = "你是旧助手"
""".strip(),
        encoding="utf-8",
    )

    loaded = load_config(config_path)

    assert loaded.config_recovery.recovered is True
    assert loaded.config_recovery.reason == "damaged_toml"
    assert loaded.config_recovery.source_path.endswith("damaged.toml")
    assert loaded.companion.character_id == "yexi"
    assert loaded.companion.system_prompt == DEFAULT_CONFIG["companion"]["system_prompt"]
    assert loaded.companion.system_prompt == ""


def test_packaging_uses_local_webrtcvad_wheels_hook() -> None:
    spec_text = Path("lumina_lite/packaging/lumina_lite.spec").read_text(encoding="utf-8")
    hook_text = Path("lumina_lite/packaging/hooks/hook-webrtcvad.py").read_text(encoding="utf-8")

    assert 'packaging" / "hooks' in spec_text
    assert "console=True" in spec_text
    assert "webrtcvad-wheels" in hook_text
    assert 'hiddenimports = ["_webrtcvad"]' in hook_text


def test_lite_config_writer_preserves_ai_connection_on_settings_partial_save(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Old"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        ai=AiSection(
            chat_profile_id="chat-main",
            profiles=(
                ModelProviderProfile(
                    profile_id="chat-main",
                    name="Chat Main",
                    api_key="keep",
                    chat_endpoint="https://example.test/v1/chat/completions",
                    chat_model="openai-fast",
                ),
            ),
        ),
        providers=ProvidersSection(stt="sensevoice", tts="edge"),
    )

    config_path = tmp_path / "partial-settings.toml"
    ConfigService(config=config, path=config_path).update(
        {
            "companion": {"user_name": "New User"},
            "memory": {"path": str(tmp_path / "memory2")},
            "providers": {"tts": "sapi"},
            "audio": {"vad_aggressiveness": 2},
        }
    )
    loaded = load_config(config_path)

    assert loaded.companion.user_name == "New User"
    assert loaded.memory.path == tmp_path / "memory2"
    assert loaded.providers.tts == "sapi"
    assert loaded.audio.vad_aggressiveness == 2
    chat_connection = resolve_profile(loaded.ai, loaded.ai.chat_profile_id)
    assert chat_connection is not None
    assert chat_connection.api_key == "keep"


def test_lite_config_writer_preserves_app_profile_on_ai_partial_save(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(background_image="D:/wall.png"),
        companion=CompanionSection(character_id="yexi", user_name="Keep Me"),
        memory=MemorySection(path=tmp_path / "memory", recent_turn_limit=20),
        audio=AudioSection(vad_aggressiveness=3),
        providers=ProvidersSection(stt="none", tts="edge"),
    )

    config_path = tmp_path / "partial-llm.toml"
    ConfigService(config=config, path=config_path).update(
        {
            "providers": {
                "tts": "edge",
            },
            "ai": {
                "chat_profile_id": "chat-main",
                "profiles": [
                    {
                        "profile_id": "chat-main",
                        "name": "Chat Main",
                        "api_key": "new-key",
                        "chat_endpoint": "https://example.test/v1/chat/completions",
                        "chat_model": "openai-fast",
                    }
                ],
            },
            "memory": {"recent_turn_limit": 12},
        }
    )
    loaded = load_config(config_path)

    assert loaded.companion.user_name == "Keep Me"
    assert loaded.companion.character_id == "yexi"
    assert Path(loaded.desktop.background_image) == Path("D:/wall.png")
    assert loaded.audio.vad_aggressiveness == 3
    chat_connection = resolve_profile(loaded.ai, loaded.ai.chat_profile_id)
    assert chat_connection is not None
    assert chat_connection.api_key == "new-key"
    assert loaded.memory.recent_turn_limit == 12


def test_avatar_director_uses_default_manifest() -> None:
    events = EventBus()
    seen = []
    events.subscribe(lambda event: seen.append(event))
    manifest = load_avatar_manifest(package_asset_path("characters", "default", "avatar.json"))
    director = AvatarDirector(events, sprite_player=SpritePlayer(manifest))

    director.set_state("speaking")

    event = seen[-1]
    assert event.type is EventType.AVATAR_MOTION_REQUESTED
    assert event.payload["motion"] == "speaking"
    assert event.payload["requested_motion"] == "speaking"
    assert event.payload["avatar_cue"] == ""
    assert event.payload["motion_candidates"] == ["speaking"]
    assert event.payload["resolved_from_fallback"] is False
    assert event.payload["display_name"] == "Lumina"
    assert "frame_path" in event.payload
    assert "frame_paths" in event.payload
    assert event.payload["fps"] == 12
    assert event.payload["duration_ms"] == 0
    assert event.payload["frame_duration_ms"] == 0
    assert event.payload["anchor"] == {"x": 0.5, "y": 1.0, "space": "frame"}


def test_avatar_director_maps_companion_cues_to_available_manifest_motions() -> None:
    events = EventBus()
    seen = []
    events.subscribe(lambda event: seen.append(event))
    yexi = load_avatar_manifest(package_asset_path("characters", "yexi", "avatar.json"))
    default = load_avatar_manifest(package_asset_path("characters", "default", "avatar.json"))
    yexi_director = AvatarDirector(events, sprite_player=SpritePlayer(yexi))
    default_director = AvatarDirector(events, sprite_player=SpritePlayer(default))

    yexi_director.set_companion_cue("concerned")
    concerned_event = seen[-1]
    yexi_director.set_companion_cue("smile")
    smile_event = seen[-1]
    default_director.set_companion_cue("concerned")
    fallback_event = seen[-1]

    assert concerned_event.payload["avatar_cue"] == "concerned"
    assert concerned_event.payload["motion_candidates"] == ["sad", "sleepy", "thinking", "idle"]
    assert concerned_event.payload["resolved_from_fallback"] is False
    assert concerned_event.payload["requested_motion"] == "sad"
    assert concerned_event.payload["motion"] == "sad"
    assert smile_event.payload["avatar_cue"] == "smile"
    assert smile_event.payload["motion"] == "happy"
    assert fallback_event.payload["avatar_cue"] == "concerned"
    assert fallback_event.payload["motion_candidates"] == ["sad", "sleepy", "thinking", "idle"]
    assert fallback_event.payload["resolved_from_fallback"] is False
    assert fallback_event.payload["requested_motion"] == "thinking"
    assert fallback_event.payload["motion"] == "thinking"


def test_avatar_director_has_low_stimulation_cue_fallbacks() -> None:
    events = EventBus()
    seen = []
    events.subscribe(lambda event: seen.append(event))
    yexi = load_avatar_manifest(package_asset_path("characters", "yexi", "avatar.json"))
    default = load_avatar_manifest(package_asset_path("characters", "default", "avatar.json"))
    yexi_director = AvatarDirector(events, sprite_player=SpritePlayer(yexi))
    default_director = AvatarDirector(events, sprite_player=SpritePlayer(default))

    yexi_director.set_companion_cue("quiet")
    quiet_event = seen[-1]
    default_director.set_companion_cue("needs_space")
    needs_space_event = seen[-1]

    assert quiet_event.payload["avatar_cue"] == "quiet"
    assert quiet_event.payload["motion_candidates"] == ["sleepy", "idle", "thinking"]
    assert quiet_event.payload["requested_motion"] == "sleepy"
    assert quiet_event.payload["motion"] == "sleepy"
    assert needs_space_event.payload["avatar_cue"] == "needs_space"
    assert needs_space_event.payload["motion_candidates"] == ["idle", "sleepy", "thinking"]
    assert needs_space_event.payload["requested_motion"] == "idle"
    assert needs_space_event.payload["motion"] == "idle"


def test_runtime_uses_manifest_motion_for_assessment_avatar_cue(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    events = EventBus()
    finished_payloads: list[dict[str, object]] = []
    avatar_events: list[dict[str, object]] = []
    events.subscribe(
        lambda event: finished_payloads.append(event.payload) if event.type is EventType.ASSISTANT_MESSAGE_FINISHED else None
    )
    events.subscribe(
        lambda event: avatar_events.append(event.payload) if event.type is EventType.AVATAR_MOTION_REQUESTED else None
    )
    yexi = load_avatar_manifest(package_asset_path("characters", "yexi", "avatar.json"))
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=MemoryService(
            store=MarkdownMemoryStore(config.memory.path),
            event_bus=events,
            recent_turn_limit=20,
        ),
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events, sprite_player=SpritePlayer(yexi)),
    )

    runtime.submit_user_text("我今天有点难受。")

    assert finished_payloads[-1]["avatar_motion"] == "sad"
    assert any(event.get("avatar_cue") == "concerned" and event.get("motion") == "sad" for event in avatar_events)


def test_avatar_registry_lists_and_resolves_character_manifests(tmp_path: Path) -> None:
    for character_id, display_name in (("default", "Default"), ("yexi", "夜希")):
        character_dir = tmp_path / character_id
        character_dir.mkdir()
        (character_dir / "avatar.json").write_text(
            f"""{{
  "character_id": "{character_id}",
  "display_name": "{display_name}",
  "default_motion": "idle",
      "motions": {{"idle": {{"path": "idle", "fps": 8, "loop": true}}}}
}}""",
            encoding="utf-8",
        )

    options = list_avatar_characters(tmp_path)

    assert [option.character_id for option in options] == ["yexi", "default"]
    with pytest.raises(FileNotFoundError, match="missing"):
        resolve_avatar_manifest_path("missing", tmp_path)


def test_provider_registry_exposes_none_capabilities(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    registry = ProviderRegistry(config)

    status = registry.capability_status()

    assert status["llm"]["provider"] == "echo"
    assert status["llm"]["available"] is True
    assert status["stt"]["provider"] == "none"
    assert status["stt"]["available"] is False
    assert status["tts"]["provider"] == "none"
    assert status["tts"]["available"] is False


def test_default_pollinations_connection_is_anonymous_and_non_streaming(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.delenv("LUMINA_LITE_LLM_API_KEY", raising=False)
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
    )

    registry = ProviderRegistry(config)

    assert isinstance(registry.llm, OpenAICompatibleLLMProvider)
    assert registry.llm.provider_id == "builtin:pollinations"
    assert registry.llm.endpoint == "https://text.pollinations.ai/openai"
    assert registry.llm.api_key == ""
    assert registry.llm.streaming is False
    assert registry.capability_status()["llm"]["available"] is True


def test_provider_registry_exposes_sapi_tts(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="sapi"),
    )
    registry = ProviderRegistry(config)

    status = registry.capability_status()

    assert status["tts"]["provider"] == "sapi"
    assert isinstance(status["tts"]["available"], bool)


def test_sapi_tts_voice_rate_maps_companion_styles() -> None:
    assert _sapi_rate_for_style("soft") == -2
    assert _sapi_rate_for_style("bright") == 2
    assert _sapi_rate_for_style("quiet") == -4
    assert _sapi_rate_for_style("clear") == 0
    assert _sapi_rate_for_style("natural") == 0


def test_tts_voice_catalog_exposes_the_bundled_verified_edge_voices() -> None:
    from lumina_lite.providers.tts import voice_catalog

    edge = voice_catalog.tts_voice_options(
        "edge",
        configured_voice="zh-CN-XiaomengNeural",
    )
    assert [item["value"] for item in edge] == [
        voice_id for _label, voice_id in voice_catalog.VERIFIED_EDGE_TTS_VOICES
    ]
    assert all(item["value"] != "zh-CN-XiaomengNeural" for item in edge)


def test_tts_voice_catalog_preserves_installed_sapi_voice(monkeypatch) -> None:
    from lumina_lite.providers.tts import voice_catalog

    monkeypatch.setattr(voice_catalog, "list_sapi_voices", lambda: ["Voice A", "Voice B"])
    sapi = voice_catalog.tts_voice_options("sapi", configured_voice="Voice B")
    assert [item["value"] for item in sapi] == ["", "Voice A", "Voice B"]


def test_sapi_provider_registry_receives_selected_voice(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="sapi", tts_voice="Voice B"),
    )

    registry = ProviderRegistry(config)

    assert registry.tts.voice == "Voice B"


def test_provider_registry_exposes_edge_tts(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="edge"),
    )
    registry = ProviderRegistry(config)

    status = registry.capability_status()

    assert status["tts"]["provider"] == "edge"
    assert isinstance(status["tts"]["available"], bool)


def test_provider_registry_falls_back_when_configured_provider_is_unknown(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        ai=AiSection(chat_profile_id="missing-connection"),
        providers=ProvidersSection(stt="missing_stt", tts="missing_tts"),
    )
    registry = ProviderRegistry(config)

    status = registry.capability_status()

    assert status["llm"]["provider"] == "echo"
    assert status["llm"]["configured_provider"] == "missing-connection"
    assert status["llm"]["available"] is False
    assert "missing or incompatible" in str(status["llm"]["reason"])
    assert status["stt"]["provider"] == "none"
    assert status["stt"]["configured_provider"] == "missing_stt"
    assert status["stt"]["available"] is False
    assert "Unsupported STT provider" in str(status["stt"]["reason"])
    assert status["tts"]["provider"] == "none"
    assert status["tts"]["configured_provider"] == "missing_tts"
    assert status["tts"]["available"] is False
    assert "Unsupported TTS provider" in str(status["tts"]["reason"])


def test_edge_tts_voice_tuning_maps_companion_styles() -> None:
    assert _voice_tuning_for_style("soft") == ("-8%", "-10Hz")
    assert _voice_tuning_for_style("bright") == ("+8%", "+20Hz")
    assert _voice_tuning_for_style("quiet") == ("-14%", "-20Hz")
    assert _voice_tuning_for_style("clear") == ("+0%", "+0Hz")
    assert _voice_tuning_for_style("natural", default_rate="+3%", default_pitch="-2Hz") == (
        "+3%",
        "-2Hz",
    )
    assert _voice_tuning_for_style("soft", default_rate="+3%", default_pitch="-2Hz") == (
        "-5%",
        "-12Hz",
    )
    assert _voice_tuning_for_style("clear", default_rate="+3%", default_pitch="-2Hz") == (
        "+3%",
        "-2Hz",
    )


# Qt Quick replacements for the retired Qt Widgets UI regression tests above.
def test_desktop_conversation_and_memory_layout_remain_usable_on_small_windows() -> None:
    script = r'''
from dataclasses import replace
from pathlib import Path
import time

from PySide6.QtCore import QObject, QMetaObject, QPoint, QThreadPool, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from lumina_lite.companion.events import EventType, RuntimeEvent
from lumina_lite.config.models import AgentSection, AppConfig, AppSection, CompanionSection
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.qml_window import QmlControlWindow

class FakeRuntime:
    def __init__(self):
        self.config = AppConfig(
            app=AppSection(data_dir=Path.cwd() / ".tmp-qml-ui-test"),
            companion=CompanionSection(character_id="yexi"),
            agent=AgentSection(mode="chat"),
        )
        self.saved_patches = []
    def recent_history(self, limit, *, before=None): return []
    def history_dates(self): return []
    def history_for_date(self, day): return []
    def memory_snapshot(self): return {}
    def memory_items(self, **kwargs): return []
    def capability_snapshot(self): return {"agent":{"engine":"lumina_agent","available":True}}
    def setup_snapshot(self): return {"workspace_exists":True,"workspace_required":False,"chat_provider":{},"execution":{},"tools":{}}
    def cancel_audio(self): pass
    def cancel_stt(self): pass
    def return_avatar_idle(self): pass
    def apply_config_patch(self, patch, *, persist):
        assert persist is True
        self.saved_patches.append(patch)
        agent_patch = patch.get("agent", {})
        if "mode" in agent_patch:
            self.config = replace(self.config, agent=replace(self.config.agent, mode=agent_patch["mode"]))
        return self.config.app.data_dir / "config.toml"
    def clear_config_recovery_status(self): pass

app = QApplication.instance() or QApplication([])
runtime = FakeRuntime()
playback = AvatarPlaybackController(display_name="夜希")
surface = QmlControlWindow(runtime=runtime, playback=playback)
surface.show()
app.processEvents()
assert surface.window.minimumWidth() == 900
assert surface.window.minimumHeight() == 620
assert surface.window.rootObject if hasattr(surface.window, "rootObject") else True

for index in range(6):
    surface.bridge.handle_event(RuntimeEvent(EventType.USER_MESSAGE_RECORDED, {"content":f"user {index}"}))
    surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_DELTA, {"content":f"answer {index}"}))
assert len(surface.bridge.messages) == 12
assert surface.bridge.messages[0]["content"] == "user 0"
assert surface.bridge.messages[-1]["content"] == "answer 5"
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_STARTED, {}))
assert surface.bridge.messages[-1]["state"] == "typing"
assert surface.bridge.messages[-1]["content"] == ""
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_DELTA, {"content":"真实回复"}))
assert surface.bridge.messages[-1]["content"] == "真实回复"
assert "state" not in surface.bridge.messages[-1]
phase_start = len(surface.bridge.messages)
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_STARTED, {"phase":"task_ack"}))
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_DELTA, {"content":"我去处理一下。","phase":"task_ack"}))
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_FINISHED, {"content":"我去处理一下。","message_phase":"task_ack"}))
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_STARTED, {"phase":"task_result"}))
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_DELTA, {"content":"处理好啦。","phase":"task_result"}))
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_FINISHED, {"content":"处理好啦。","message_phase":"task_result"}))
assert [message["content"] for message in surface.bridge.messages[phase_start:]] == ["我去处理一下。", "处理好啦。"]
assert surface.bridge._current_turn_state["assistant_messages"][-1:] == [
    {"phase":"task_ack","content":"我去处理一下。"},
]
assert surface.bridge._current_turn_state["assistant_message"] == "我去处理一下。"
internal_message_count = len(surface.bridge.messages)
surface.bridge.handle_event(RuntimeEvent(EventType.AGENT_DECISION_MADE, {"source":"chat_model","mode":"task","goal":"测试任务"}))
surface.bridge.handle_event(RuntimeEvent(EventType.AGENT_TASK_PLAN_CREATED, {"goal":"测试任务","steps":[]}))
assert len(surface.bridge.messages) == internal_message_count
surface.bridge.handle_event(RuntimeEvent(EventType.AGENT_TASK_STATUS_CHANGED, {
    "task_id":"task_ui","goal":"后台测试任务","status":"running","stage":"正在测试","elapsed_seconds":3,
    "created_at":"2026-07-12T00:00:00+00:00"
}))
app.processEvents()
assert not surface.bridge.turnRunning
assert surface.bridge.activeAgentTasks[0]["goal"] == "后台测试任务"
assert surface.bridge.activeAgentTasks[0]["elapsed_text"] == "0:03"
task_card = surface.engine.rootObjects()[0].findChild(QObject, "agentTaskCard")
assert task_card is not None and task_card.property("visible")
surface.bridge.handle_event(RuntimeEvent(EventType.AGENT_TASK_STATUS_CHANGED, {
    "task_id":"task_ui","goal":"后台测试任务","status":"completed","stage":"已完成","elapsed_seconds":4,
    "created_at":"2026-07-12T00:00:00+00:00"
}))
app.processEvents()
assert surface.bridge.activeAgentTasks == []
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_STARTED, {}))
surface.bridge.handle_event(RuntimeEvent(EventType.TURN_FAILED, {"kind":"timeout"}))
assert all(message.get("state") != "typing" for message in surface.bridge.messages)
assert surface.bridge.messages[-1]["role"] == "system"
assert not surface.bridge.agentMode
root_object = surface.engine.rootObjects()[0]
mode_button = root_object.findChild(QObject, "modeToggleButton")
assert mode_button is not None
assert mode_button.property("text") == "陪伴模式"
assert QMetaObject.invokeMethod(mode_button, "click")
app.processEvents()
assert surface.bridge.agentMode
assert mode_button.property("text") == "任务模式"
assert runtime.saved_patches[-1]["agent"]["mode"] == "agent"
assert QMetaObject.invokeMethod(mode_button, "click")
app.processEvents()
assert not surface.bridge.agentMode
assert mode_button.property("text") == "陪伴模式"
assert runtime.saved_patches[-1]["agent"]["mode"] == "chat"

restored = []
surface.bridge.composerInsertRequested.connect(restored.append)
surface.bridge.handle_event(RuntimeEvent(EventType.TURN_REJECTED, {"message":"请保留这条消息"}))
assert restored == ["请保留这条消息"]
assert surface.bridge.messages[-1]["role"] == "system"
surface.bridge.handle_event(RuntimeEvent(EventType.TURN_FAILED, {"kind":"timeout"}))
assert "超时" in surface.bridge.statusText

runtime.config = replace(runtime.config, agent=replace(runtime.config.agent, mode="agent"))
surface.bridge.uiChanged.emit()
assert surface.bridge.agentMode
for name in ("settings", "connections", "memory", "state", "history"):
    surface.window.setProperty("overlay", name)
    app.processEvents()
    assert not surface.grab().isNull()
    if name == "settings":
        QTest.mouseClick(
            surface.window,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            QPoint(surface.window.width() // 2, 100),
        )
        app.processEvents()
        assert surface.window.property("overlay") == "settings"
        root = surface.engine.rootObjects()[0]
        settings_view = root.findChild(QObject, "settingsView")
        assert settings_view is not None
        permission_combo = root.findChild(QObject, "agentPermissionField")
        permission_detail = root.findChild(QObject, "agentPermissionDetail")
        assert permission_combo is not None
        assert permission_detail is not None
        assert "只开放读取" in permission_detail.property("text")
        permission_combo.setProperty("currentIndex", 1)
        app.processEvents()
        assert "自动允许" in permission_detail.property("text")
        permission_combo.setProperty("currentIndex", 2)
        app.processEvents()
        assert "全部后台批准" in permission_detail.property("text")
        settings_view.setProperty("dirty", True)
        assert QMetaObject.invokeMethod(settings_view, "persist")
        assert runtime.saved_patches
        assert runtime.saved_patches[-1]["agent"]["mode"] == "agent"
        assert runtime.saved_patches[-1]["agent"]["permission_mode"] == "auto"
    if name == "connections":
        root = surface.engine.rootObjects()[0]
        chat_combo = root.findChild(QObject, "chatAssignmentCombo")
        cli_combo = root.findChild(QObject, "executionCliCombo")
        auth_combo = root.findChild(QObject, "executionAuthCombo")
        cli_status = root.findChild(QObject, "executionCliStatus")
        assert chat_combo is not None, "missing chatAssignmentCombo"
        assert cli_combo is not None, "missing executionCliCombo"
        assert auth_combo is not None, "missing executionAuthCombo"
        assert cli_status is not None, "missing executionCliStatus"
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline and any(combo.property("currentValue") is None for combo in (chat_combo, cli_combo, auth_combo)):
            app.processEvents()
            time.sleep(0.01)
        connections_view = root.findChild(QObject, "connectionsView")
        assert chat_combo.property("currentValue") == "builtin:pollinations", (
            chat_combo.property("currentValue"), chat_combo.property("displayText"),
            chat_combo.property("currentIndex"), connections_view.property("routingChatProfileId")
        )
        assert chat_combo.property("displayText") == "Pollinations", chat_combo.property("displayText")
        assert cli_combo.property("currentValue") == "lumina_agent", (cli_combo.property("currentValue"), cli_combo.property("displayText"))
        assert cli_combo.property("displayText") == "Lumina Agent", cli_combo.property("displayText")
        assert cli_combo.property("optionLabels").toVariant() == ["Lumina Agent", "Claude Code", "Codex CLI", "Grok Build"]
        assert chat_combo.property("optionLabels").toVariant()[:2] == ["Pollinations", "Echo（本地测试）"]
        assert auth_combo.property("currentValue") == "api", (
            auth_combo.property("currentValue"), auth_combo.property("displayText"),
            auth_combo.property("currentIndex"), connections_view.property("routingAuthMode"),
            connections_view.property("authChoices").toVariant()
        )
        assert cli_status.property("text") == "Lumina Agent · 内置可用", cli_status.property("text")
        saved_before = len(runtime.saved_patches)
        assert QMetaObject.invokeMethod(connections_view, "saveRouting")
        assert len(runtime.saved_patches) == saved_before + 2
        assert runtime.saved_patches[-2]["agent"]["cli_id"] == "lumina_agent"
        assert runtime.saved_patches[-1]["ai"]["chat_profile_id"] == "builtin:pollinations"
surface.window.setProperty("overlay", "")
surface.shutdown(); playback.stop(); QThreadPool.globalInstance().waitForDone(3000)
print("responsive-qml-desktop-ok")
'''
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "QML_DISABLE_DISK_CACHE": "1"}
    result = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, text=True, timeout=20, check=False)
    assert result.returncode == 0, result.stderr
    assert "responsive-qml-desktop-ok" in result.stdout


def test_control_window_uses_one_date_navigable_timeline_beside_avatar() -> None:
    script = r'''
from datetime import datetime, timedelta, timezone
from pathlib import Path
import time
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication
from lumina_lite.config.models import AppConfig, AppSection, CompanionSection
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.qml_bridge import QmlBridge

class FakeRuntime:
    def __init__(self):
        self.config=AppConfig(app=AppSection(data_dir=Path.cwd()/".tmp-qml-timeline"), companion=CompanionSection(character_id="yexi"))
        start=datetime(2026,7,1,tzinfo=timezone.utc)
        self.turns=[{"id":f"turn_{i:02d}","time":(start+timedelta(days=i//5,minutes=i)).isoformat(),"user_message":f"user {i}","assistant_message":f"answer {i}"} for i in range(35)]
    def recent_history(self,limit,*,before=None):
        eligible=[t for t in self.turns if not before or t["time"]<before]
        return eligible[-limit:]
    def history_dates(self): return sorted({t["time"][:10] for t in self.turns},reverse=True)
    def history_for_date(self,day): return [t for t in self.turns if t["time"][:10]==day]
    def memory_snapshot(self): return {}
    def memory_items(self,**kwargs): return []
    def cancel_audio(self): pass

app=QApplication.instance() or QApplication([])
runtime=FakeRuntime(); playback=AvatarPlaybackController(display_name="夜希"); bridge=QmlBridge(runtime=runtime,playback=playback)
def wait_for(predicate):
    deadline=time.monotonic()+3
    while time.monotonic()<deadline and not predicate():
        app.processEvents(); time.sleep(0.01)
    assert predicate()
wait_for(lambda: len(bridge.messages)==60)
assert len(bridge.messages)==60 and bridge.messages[0]["content"]=="user 5"
assert bridge.hasEarlierHistory
bridge.loadEarlierHistory()
wait_for(lambda: len(bridge.messages)==70)
assert len(bridge.messages)==70 and bridge.messages[0]["content"]=="user 0" and not bridge.hasEarlierHistory
bridge.refreshHistoryDates(); wait_for(lambda: "2026-07-01" in bridge.historyDates)
bridge.showHistoryDate("2026-07-01")
wait_for(lambda: bridge.viewingHistory)
assert bridge.viewingHistory and len(bridge.messages)==10 and "2026-07-01" in bridge.conversationSubtitle
bridge.showLatestHistory(); wait_for(lambda: not bridge.viewingHistory and len(bridge.messages)==60)
bridge.shutdown(); playback.stop(); QThreadPool.globalInstance().waitForDone(3000)
print("date-navigable-qml-timeline-ok")
'''
    env={**os.environ,"QT_QPA_PLATFORM":"offscreen"}
    result=subprocess.run([sys.executable,"-c",script],cwd=Path(__file__).resolve().parents[1],env=env,capture_output=True,text=True,timeout=20,check=False)
    assert result.returncode==0,result.stderr
    assert "date-navigable-qml-timeline-ok" in result.stdout


def test_conversation_history_dialog_emphasizes_only_dates_with_records() -> None:
    qml = (Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml/views/HistoryView.qml").read_text(encoding="utf-8")
    assert "bridge.historyDates" in qml
    assert "bridge.showHistoryDate(modelData)" in qml
    assert "GridView" in qml


def test_qml_window_reloads_translation_bindings_after_language_changes() -> None:
    source = (
        Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml_window.py"
    ).read_text(encoding="utf-8")
    assert "self.bridge.languageChanged.connect(self._schedule_qml_reload)" in source
    assert "new_engine, new_window = self._create_qml_window()" in source


def test_memory_dialog_slow_reads_writes_and_rebuilds_do_not_block_qt() -> None:
    script = r'''
import threading,time
from pathlib import Path
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication
from lumina_lite.config.models import AppConfig,AppSection
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.qml_bridge import QmlBridge

class SlowRuntime:
    def __init__(self):
        self.config=AppConfig(app=AppSection(data_dir=Path.cwd()/".tmp-qml-memory"));self.value="initial";self.delay=.3;self.worker=[]
    def recent_history(self,limit,*,before=None): return []
    def memory_snapshot(self): self.worker.append(threading.get_ident());v=self.value;time.sleep(self.delay);return {"profile":v}
    def memory_items(self,**kwargs): return [{"id":"m1","category":"profile","status":"active","content":self.value}]
    def rebuild_memory_index(self): self.worker.append(threading.get_ident());time.sleep(.3);return 1
    def cancel_audio(self): pass

app=QApplication.instance() or QApplication([]);runtime=SlowRuntime();playback=AvatarPlaybackController();start=time.perf_counter();bridge=QmlBridge(runtime=runtime,playback=playback);assert time.perf_counter()-start<.15
deadline=time.time()+3
while bridge.memorySnapshot.get("profile")!="initial" and time.time()<deadline: app.processEvents();time.sleep(.01)
assert bridge.memorySnapshot.get("profile")=="initial" and runtime.worker and all(t!=threading.get_ident() for t in runtime.worker)
runtime.value="stale";bridge.refreshMemory();runtime.value="fresh";bridge.refreshMemory()
deadline=time.time()+3
while bridge.memorySnapshot.get("profile")!="fresh" and time.time()<deadline: app.processEvents();time.sleep(.01)
assert bridge.memorySnapshot.get("profile")=="fresh"
start=time.perf_counter();bridge.rebuildMemoryIndex();assert time.perf_counter()-start<.15
QThreadPool.globalInstance().waitForDone(3000);bridge.shutdown();playback.stop();print("async-qml-memory-ok")
'''
    env={**os.environ,"QT_QPA_PLATFORM":"offscreen"}
    result=subprocess.run([sys.executable,"-c",script],cwd=Path(__file__).resolve().parents[1],env=env,capture_output=True,text=True,timeout=20,check=False)
    assert result.returncode==0,result.stderr
    assert "async-qml-memory-ok" in result.stdout


def test_dialog_focusable_fields_have_direct_accessible_names_or_buddies() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml"
    assert "Accessible.name: label" in (root / "components/IconButton.qml").read_text(encoding="utf-8")
    assert "Accessible.name: text" in (root / "components/PrimaryButton.qml").read_text(encoding="utf-8")
    assert "label: root.label" in (root / "components/LabeledField.qml").read_text(encoding="utf-8")
    assert "Accessible.name: root.label" in (root / "components/LabeledCombo.qml").read_text(encoding="utf-8")


def test_chat_messages_are_read_only_mouse_selectable_markdown() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml"
    bubble = (root / "components/ChatBubble.qml").read_text(encoding="utf-8")

    assert 'objectName: "chatMessageBody"' in bubble
    assert "readOnly: true" in bubble
    assert "selectByMouse: true" in bubble
    assert "textFormat: TextEdit.MarkdownText" in bubble
    assert "onLinkActivated: link => bridge.openMessageLink(link)" in bubble


def test_agent_artifact_links_only_open_folders_inside_the_workspace(tmp_path: Path) -> None:
    from urllib.parse import quote

    from lumina_lite.desktop.qml_bridge import agent_artifact_folder_from_link

    workspace = tmp_path / "workspace"
    target = workspace / "notes" / "我爱你.txt"
    target.parent.mkdir(parents=True)
    target.write_text("我爱你", encoding="utf-8")
    valid = "lumina-folder://open?path=" + quote(str(target), safe="")
    outside = tmp_path / "outside.txt"
    outside.write_text("no", encoding="utf-8")
    invalid = "lumina-folder://open?path=" + quote(str(outside), safe="")

    assert agent_artifact_folder_from_link(valid, workspace) == target.parent
    assert agent_artifact_folder_from_link(invalid, workspace) is None
    assert agent_artifact_folder_from_link("https://example.com", workspace) is None


def test_log_tail_keeps_recent_utf8_content_and_marks_omitted_bytes(tmp_path: Path) -> None:
    from lumina_lite.desktop.qml_bridge import read_log_tail

    path = tmp_path / "lumina-lite.log"
    path.write_text("旧日志\n" * 40 + "最新完整日志\n", encoding="utf-8")

    text = read_log_tail(path, max_bytes=80)

    assert "最新完整日志" in text
    assert "已省略更早" in text
    assert read_log_tail(tmp_path / "missing.log") == ""


def test_permission_dialog_uses_the_desktop_visual_hierarchy() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml"
    dialog = (root / "components/PermissionDialog.qml").read_text(encoding="utf-8")

    assert 'text: bridge.tr("main.agent_permission.eyebrow")' in dialog
    assert 'text: bridge.tr("main.agent_permission.action_detail")' in dialog
    assert 'text: bridge.tr("main.agent_permission.workspace")' in dialog
    assert 'objectName: "permissionPanel"' in dialog
    assert 'objectName: "permissionActionDetail"' in dialog
    assert 'objectName: "permissionWorkspacePath"' in dialog
    assert dialog.count("selectByMouse: true") == 2
    assert "RowLayout" in dialog
    assert "Layout.fillWidth: true" in dialog


def test_settings_and_model_routing_persist_without_save_buttons() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml/views"
    settings = (root / "SettingsView.qml").read_text(encoding="utf-8")
    connections = (root / "ConnectionsView.qml").read_text(encoding="utf-8")

    assert "function scheduleSave(immediate)" in settings
    assert "function persist()" in settings
    assert settings.count("scheduleSave(") >= 20
    assert 'text: bridge.tr("common.save")' not in settings
    assert "root.save()" not in settings
    assert "function saveRouting()" in connections
    assert connections.count("root.saveRouting()") >= 3
    assert "function scheduleProfileSave()" in connections
    assert 'text: bridge.tr("common.save")' not in connections
    assert 'text: bridge.tr("connections.save_connection")' not in connections
    assert 'routingCliId === "claude_code" ? "plan"' not in connections


def test_qml_settings_expose_character_voice_microphone_and_background_controls() -> None:
    root = Path(__file__).resolve().parents[1]
    settings = (root / "lumina_lite/desktop/qml/views/SettingsView.qml").read_text(
        encoding="utf-8"
    )
    main = (root / "lumina_lite/desktop/qml/Main.qml").read_text(encoding="utf-8")

    assert 'objectName: "characterNameField"' in settings
    assert '"display_name": characterName.text.trim()' in settings
    assert 'objectName: "ttsVoiceCombo"' in settings
    assert "model: root.voiceModel()" in settings
    assert 'objectName: "audioDeviceCombo"' in settings
    assert "model: root.snapshot.audioDevices || []" in settings
    assert '"input_device_id": audioDevice.currentValue || ""' in settings
    assert "device_name" not in settings
    assert "sampleRate" not in settings
    assert "userId" not in settings
    assert 'id: sttDevice' in settings
    assert '"value":"cuda"' in settings
    assert 'visible: tts.currentValue === "edge"' in settings
    assert "model: snapshot.agent.permission_options || []" in settings
    assert 'objectName: "agentPermissionExplanation"' in settings
    assert 'objectName: "agentPermissionDetail"' in settings
    assert "root.selectedPermissionOption().detail" in settings
    assert 'bridge.tr("settings.permission_effective_for"' in settings
    assert 'bridge.tr("settings.permission_workspace_rule")' in settings
    assert 'snapshot.agent.cli_id === "claude_code"' not in settings
    assert 'objectName: "chooseBackgroundButton"' in settings
    assert 'objectName: "restoreBackgroundButton"' in settings
    assert "bridge.chooseBackgroundImage(background.text)" in settings
    assert 'objectName: "clearHistoryButton"' in settings
    assert "danger: true" in settings
    assert "clearHistoryDialog.open()" in settings
    assert "bridge.clearConversationHistory()" in settings
    assert "bridge.openLogFolder()" in settings
    assert 'bridge.tr("settings.clear_history.confirm_message")' in settings
    assert "id: customBackground" in main
    assert "opacity: 0.16" not in main


def test_qml_exposes_searchable_live_log_view() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml"
    main = (root / "Main.qml").read_text(encoding="utf-8")
    log_view = (root / "views/LogView.qml").read_text(encoding="utf-8")

    assert 'window.overlay="logs"' in main
    assert "LogView" in main
    assert "bridge.refreshLogs()" in log_view
    assert "bridge.logText" in log_view
    assert "bridge.openLogFolder()" in log_view
    assert "bridge.exportDiagnosticBundle()" in log_view
    assert "function findNext()" in log_view
    assert "interval: 1500" in log_view


def test_qml_first_run_diagnostics_are_persistent_and_rerunnable(tmp_path: Path) -> None:
    from lumina_lite.config.loader import load_config
    from lumina_lite.config.writer import save_config

    root = Path(__file__).resolve().parents[1]
    main = (root / "lumina_lite/desktop/qml/Main.qml").read_text(encoding="utf-8")
    settings = (root / "lumina_lite/desktop/qml/views/SettingsView.qml").read_text(encoding="utf-8")
    wizard = (root / "lumina_lite/desktop/qml/views/SetupWizard.qml").read_text(encoding="utf-8")
    assert 'bridge.setupWizardRequired ? "setup" : ""' in main
    assert "SetupWizard" in main
    assert "settings.run_diagnostics" in settings
    assert "bridge.setupDiagnosticSnapshot()" in wizard
    assert "bridge.completeSetupWizard()" in wizard
    assert "bridge.testActiveChatConnection()" in wizard
    assert "settings.permission_workspace_rule" in wizard

    config_path = tmp_path / "lumina-lite.toml"
    config = AppConfig(app=AppSection(data_dir=tmp_path, setup_completed=True))
    save_config(config, path=config_path)
    loaded = load_config(config_path)
    assert loaded.app.setup_completed is True


def test_existing_config_without_setup_flag_is_not_treated_as_first_run(tmp_path: Path) -> None:
    from lumina_lite.config.loader import load_config

    legacy_path = tmp_path / "legacy.toml"
    legacy_path.write_text(
        '[app]\nname = "Lumina Lite"\nlanguage = "zh-CN"\ndata_dir = "./data"\n',
        encoding="utf-8",
    )
    explicit_path = tmp_path / "explicit.toml"
    explicit_path.write_text(
        '[app]\nname = "Lumina Lite"\nlanguage = "zh-CN"\ndata_dir = "./data"\nsetup_completed = false\n',
        encoding="utf-8",
    )

    assert load_config(legacy_path).app.setup_completed is True
    assert load_config(explicit_path).app.setup_completed is False
    assert load_config(tmp_path / "brand-new.toml").app.setup_completed is False


def test_qml_settings_numbers_are_normalized_before_persistence() -> None:
    from lumina_lite.desktop.qml_bridge import normalize_settings_patch

    patch = normalize_settings_patch(
        {
            "memory": {"recent_turn_limit": 20.0},
            "audio": {
                "frame_duration_ms": 30.0,
                "vad_aggressiveness": 2.0,
                "speech_start_threshold": 0.8,
                "speech_end_threshold": 0.15,
                "min_speech_frames": 15.0,
            },
            "agent": {"command_timeout_seconds": 120},
        }
    )

    assert patch["memory"]["recent_turn_limit"] == 20
    assert type(patch["memory"]["recent_turn_limit"]) is int
    for field in ("frame_duration_ms", "vad_aggressiveness", "min_speech_frames"):
        assert type(patch["audio"][field]) is int
    for field in ("speech_start_threshold", "speech_end_threshold"):
        assert type(patch["audio"][field]) is float
    assert type(patch["agent"]["command_timeout_seconds"]) is float


def test_audio_input_device_ids_distinguish_same_named_host_endpoints(monkeypatch) -> None:
    from lumina_lite.providers.stt import audio_capture

    devices = [
        audio_capture.AudioInputDevice(1, "Microphone", 2, 48_000, "MME"),
        audio_capture.AudioInputDevice(6, "Microphone", 2, 48_000, "DirectSound"),
        audio_capture.AudioInputDevice(12, "Microphone", 2, 48_000, "WASAPI"),
    ]
    monkeypatch.setattr(audio_capture, "list_input_devices", lambda: devices)

    assert len({device.device_id for device in devices}) == 3
    assert audio_capture.MicrophoneCapture._resolve_device_index(
        object(), devices[1].device_id
    ) == 6
    assert audio_capture.MicrophoneCapture._resolve_device_index(
        object(), devices[2].device_id
    ) == 12


def test_audio_config_exposes_only_valid_sensevoice_capture_controls() -> None:
    from dataclasses import fields

    from lumina_lite.config.models import AudioSection
    from lumina_lite.config.service import apply_config_patch

    names = {field.name for field in fields(AudioSection)}
    assert "input_device_id" in names
    assert "device_name" not in names
    assert "sample_rate" not in names

    config = AppConfig()
    for duration in (10, 20, 30):
        updated = apply_config_patch(config, {"audio": {"frame_duration_ms": duration}})
        assert updated.audio.frame_duration_ms == duration
    with pytest.raises(ValueError, match="10, 20, or 30"):
        apply_config_patch(config, {"audio": {"frame_duration_ms": 25}})
    with pytest.raises(ValueError, match="at least 5"):
        apply_config_patch(config, {"audio": {"min_speech_frames": 4}})
    with pytest.raises(ValueError, match="0.068"):
        apply_config_patch(config, {"audio": {"speech_end_threshold": 0.01}})


def test_provider_settings_reject_values_the_runtime_would_silently_ignore() -> None:
    from lumina_lite.config.service import apply_config_patch

    config = AppConfig()
    with pytest.raises(ValueError, match="stt_device"):
        apply_config_patch(config, {"providers": {"stt_device": "gpu"}})
    with pytest.raises(ValueError, match="tts_rate"):
        apply_config_patch(config, {"providers": {"tts_rate": "fast"}})
    with pytest.raises(ValueError, match="tts_pitch"):
        apply_config_patch(config, {"providers": {"tts_pitch": "high"}})


def test_companion_system_prompt_can_be_empty_but_character_id_cannot() -> None:
    from lumina_lite.config.service import apply_config_patch

    config = AppConfig()
    updated = apply_config_patch(config, {"companion": {"system_prompt": ""}})

    assert updated.companion.system_prompt == ""
    with pytest.raises(ValueError, match="character_id must not be empty"):
        apply_config_patch(config, {"companion": {"character_id": ""}})


def test_subviews_do_not_offer_controls_without_a_real_runtime_effect() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml"
    connections = (root / "views/ConnectionsView.qml").read_text(encoding="utf-8")
    memory = (root / "views/MemoryView.qml").read_text(encoding="utf-8")
    motions = (root / "components/MotionDrawer.qml").read_text(encoding="utf-8")

    assert "function profileIsReadOnly()" in connections
    assert connections.count("readOnly: root.profileIsReadOnly()") == 2
    assert "function onCliInstallFinished" in connections
    assert "root.load(profileId.text)" in connections
    assert "function reconcileSelectedItem()" in memory
    assert "function onMemoryChanged()" in memory
    assert "model: bridge.motionOptions" in motions
    assert '"motion":"happy"' not in motions


def test_saved_api_key_is_masked_without_persisting_the_mask() -> None:
    from lumina_lite.desktop.qml_bridge import mask_api_key, merge_provider_items

    secret = "sk-1e358abcdefghijklmnopqrstuvdc0e"
    masked = mask_api_key(secret)
    assert masked.startswith("sk-1e358")
    assert masked.endswith("dc0e")
    assert set(masked[8:-4]) == {"*"}
    assert secret not in masked
    assert mask_api_key("short-key") == "*********"

    qml = (
        Path(__file__).resolve().parents[1]
        / "lumina_lite/desktop/qml/views/ConnectionsView.qml"
    ).read_text(encoding="utf-8")
    assert '"api_key": storedApiKey.trim()' in qml
    assert '"api_key": apiKey.text.trim()' not in qml
    assert "apiKey.text = bridge.maskSecret(storedApiKey)" in qml

    preset = {"profile_id": "builtin:deepseek", "provider_id": "deepseek", "name": "DeepSeek"}
    saved = {
        "profile_id": "profile_deepseek",
        "provider_id": "deepseek",
        "name": "DeepSeek",
        "api_key": secret,
    }
    custom = {"profile_id": "profile_custom", "provider_id": "custom", "name": "Private API"}
    merged = merge_provider_items([preset], [saved, custom])
    assert merged == [saved, custom]
    assert preset not in merged


def test_qml_avatar_keeps_the_presented_frame_until_the_next_frame_is_ready() -> None:
    root = Path(__file__).resolve().parents[1]
    qml = (root / "lumina_lite/desktop/qml/components/AvatarStage.qml").read_text(
        encoding="utf-8"
    )
    bridge = (root / "lumina_lite/desktop/qml_bridge.py").read_text(encoding="utf-8")
    assert 'objectName: "avatarFrameA"' in qml
    assert 'objectName: "avatarFrameB"' in qml
    assert "function presentFrame(frame)" in qml
    assert "onAvatarFrameChanged" in qml
    assert "opacity: status === Image.Ready ? 1 : 0" not in qml
    assert "avatarFrameChanged = Signal()" in bridge
    assert "avatarMetadataChanged = Signal()" in bridge


def test_qml_buttons_center_content_and_keep_settings_inside_the_nav_rail() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml"
    primary = (root / "components/PrimaryButton.qml").read_text(encoding="utf-8")
    main = (root / "Main.qml").read_text(encoding="utf-8")
    assert "contentItem: Item" in primary
    assert "implicitWidth: buttonContent.implicitWidth" in primary
    assert "anchors.centerIn: parent" in primary
    assert "clip: true" in primary
    assert "nav.height-370" not in main
    assert "anchors.bottom: parent.bottom" in main
    assert 'label: bridge.tr("main.settings")' in main
