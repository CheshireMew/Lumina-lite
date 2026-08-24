from __future__ import annotations

import logging
import subprocess
import sys

import pytest

from lumina_lite.shutdown import ShutdownDeadline
from tests.runtime_test_support import *  # noqa: F403


def _write_test_png(path: Path) -> None:
    from PySide6.QtGui import QColor, QImage

    image = QImage(2, 2, QImage.Format.Format_ARGB32)
    image.fill(QColor("#ff77aa"))
    assert image.save(str(path), "PNG")


def test_desktop_close_hides_to_tray_without_shutting_down_runtime() -> None:
    script = """
from dataclasses import replace

from PySide6.QtCore import QObject

from lumina_lite.companion.events import EventType
from lumina_lite.desktop.app_shell import DesktopShell

shell = DesktopShell()
assert shell.control_window.bridge.avatar._playback is shell.avatar_playback
assert shell.avatar_window._playback is shell.avatar_playback
assert shell.avatar_playback.bound_view_count() == 1
assert shell.control_window.window.title() == shell.config.app.name
assert shell.tray._tray.toolTip() == shell.config.app.name
assert not shell.tray.available
assert shell.app.quitOnLastWindowClosed()
shell.avatar_window.hide()
shell.control_window.hide()
shell.config = replace(
    shell.config,
    desktop=replace(
        shell.config.desktop,
        start_avatar_window=False,
        start_control_window=False,
    ),
)
shell._show_initial_windows()
shell.app.processEvents()
assert shell.control_window.isVisible()
assert not shell.avatar_window.isVisible()
renamed = "Renamed Companion"
shell.runtime.apply_config_patch({"app":{"name":renamed}}, persist=False)
shell.app.processEvents()
assert shell.control_window.window.title() == renamed
assert shell.tray._tray.toolTip() == renamed
app_title = shell.control_window.engine.rootObjects()[0].findChild(QObject, "appTitleText")
assert app_title is not None and app_title.property("text") == renamed
shell.tray.set_language("en-US")
assert shell.tray._tray.toolTip() == renamed
shell.tray.set_app_name(renamed)
assert shell.tray._tray.toolTip() == renamed
shell.tray.set_language("zh-CN")
assert shell.tray._tray.toolTip() == renamed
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
assert shell.avatar_playback.frame_index == 1
assert shell.avatar_window.windowTitle() == "共享角色"
assert shell.control_window.bridge.avatar.characterName == "共享角色"
assert shell.control_window.bridge.avatar.avatarSource.endswith("missing-frame-b.png")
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
quit_requests = []
shell.control_window._can_hide_to_tray = lambda: False
shell.control_window._request_application_quit = lambda: quit_requests.append("quit")
shell.control_window.bridge.system.windowAction("close")
shell.app.processEvents()
assert quit_requests == ["quit"]
assert shell.control_window.isVisible()
shell.control_window._can_hide_to_tray = lambda: True
shell.control_window.bridge.system.windowAction("close")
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
        timeout=60,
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


def test_avatar_non_looping_qml_timeline_does_not_wait_for_widget_decode() -> None:
    script = r'''
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from lumina_lite.desktop.avatar_playback import AvatarPlaybackController

app = QApplication.instance() or QApplication([])
controller = AvatarPlaybackController()
controller.register_surface("qml-control")
controller.set_surface_active("qml-control", True)
finished = []
controller.motion_finished.connect(finished.append)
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
assert controller.timer_is_active()
controller._frame_timer.stop()

controller._advance_frame()
assert controller.frame_index == 1
assert finished == []
controller._advance_frame()
assert controller.frame_index == 2
controller._advance_frame()
assert finished == ["wave"]
assert not controller.timer_is_active()
controller.stop()

single = AvatarPlaybackController()
single.register_surface("qml-control")
single.set_surface_active("qml-control", True)
single_finished = []
single.motion_finished.connect(single_finished.append)
single.set_frames(
    ["single-frame.webp"],
    fps=8,
    frame_duration_ms=80,
    display_name="Avatar",
    motion="single",
    loop=False,
    anchor_x=0.5,
    anchor_y=1.0,
)
assert single.timer_is_active()
single._frame_timer.stop()
single._advance_frame()
single._advance_frame()
assert single_finished == ["single"]
single.stop()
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


def test_avatar_real_96_frame_motion_uses_bounded_caches_and_completes() -> None:
    script = r'''
import time

from PySide6.QtWidgets import QApplication

from lumina_lite.avatar.registry import resolve_registered_avatar
from lumina_lite.avatar.sprite_player import SpritePlayer
from lumina_lite.desktop.avatar_playback import (
    DECODED_CACHE_MAX_BYTES,
    DECODED_CACHE_MAX_FRAMES,
    PIXMAP_CACHE_MAX_BYTES,
    PIXMAP_CACHE_MAX_FRAMES,
    AvatarPlaybackController,
)

app = QApplication.instance() or QApplication([])
manifest = resolve_registered_avatar("yexi").manifest
assert manifest is not None
player = SpritePlayer(manifest)
assert player.set_motion("idle") == "idle"
paths = [str(path) for path in player.current_frame_paths()]
assert len(paths) == 96

controller = AvatarPlaybackController(display_name=manifest.display_name)
finished = []
controller.motion_finished.connect(finished.append)
controller.set_frames(
    paths,
    fps=player.current_fps(),
    frame_duration_ms=0,
    display_name=manifest.display_name,
    motion="long-idle",
    loop=False,
    anchor_x=0.5,
    anchor_y=1.0,
)

deadline = time.monotonic() + 20
while paths[0] not in controller._decoded_images and time.monotonic() < deadline:
    app.processEvents()
    time.sleep(0.002)
assert paths[0] in controller._decoded_images
controller._frame_timer.stop()

for expected_index in range(1, len(paths)):
    deadline = time.monotonic() + 5
    while paths[expected_index] not in controller._decoded_images and time.monotonic() < deadline:
        app.processEvents()
        controller._frame_timer.stop()
        time.sleep(0.002)
    assert paths[expected_index] in controller._decoded_images, expected_index
    controller._advance_frame()
    assert controller.frame_index == expected_index
    metrics = controller.cache_metrics()
    assert metrics["decoded_frames"] <= DECODED_CACHE_MAX_FRAMES
    assert metrics["decoded_bytes"] <= DECODED_CACHE_MAX_BYTES
    assert metrics["pixmap_frames"] <= PIXMAP_CACHE_MAX_FRAMES
    assert metrics["pixmap_bytes"] <= PIXMAP_CACHE_MAX_BYTES

controller._advance_frame()
controller._advance_frame()
assert finished == ["long-idle"]
controller.stop()
print("avatar-bounded-real-motion-ok")
'''
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "avatar-bounded-real-motion-ok" in result.stdout


def test_yexi_wave_runs_once_and_real_playback_returns_to_idle() -> None:
    script = r'''
import tempfile
import time
from pathlib import Path

from PySide6.QtWidgets import QApplication

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.avatar.registry import resolve_registered_avatar
from lumina_lite.avatar.sprite_player import SpritePlayer
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.config.models import AppConfig, AppSection, CompanionSection
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.avatar_presentation_controller import AvatarPresentationController

app = QApplication.instance() or QApplication([])
resolution = resolve_registered_avatar("yexi")
manifest = resolution.manifest
assert manifest is not None
player = SpritePlayer(manifest)
assert manifest.motions["wave"].loop is False
assert player.set_motion("blink") == "idle"
assert len(player.current_frame_paths()) == 96

events = EventBus()
director = AvatarDirector(events, player)
playback = AvatarPlaybackController(display_name=manifest.display_name)
motion_events = []
events.subscribe(playback.handle_event)
events.subscribe(
    lambda event: motion_events.append(event)
    if event.type is EventType.AVATAR_MOTION_REQUESTED
    else None
)

class Runtime:
    def __init__(self, data_dir):
        self.config = AppConfig(
            app=AppSection(data_dir=data_dir),
            companion=CompanionSection(avatar_id="yexi"),
        )
        self.idle_returns = 0

    def play_avatar_motion(self, motion, *, loop=None):
        return director.set_state(motion, loop=loop)

    def return_avatar_idle(self):
        self.idle_returns += 1
        director.set_state("idle")

with tempfile.TemporaryDirectory() as temporary:
    runtime = Runtime(Path(temporary))
    presentation = AvatarPresentationController(
        runtime=runtime,
        playback=playback,
        emit_frame_changed=lambda: None,
        emit_metadata_changed=lambda: None,
    )
    presentation.play_motion("wave", turn_running=False)
    assert motion_events[-1].payload["motion"] == "wave"
    assert motion_events[-1].payload["loop"] is False
    wave_paths = motion_events[-1].payload["frame_paths"]
    assert len(wave_paths) == 48

    deadline = time.monotonic() + 20
    while wave_paths[0] not in playback._decoded_images and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.002)
    assert wave_paths[0] in playback._decoded_images
    playback._frame_timer.stop()
    for expected_index in range(1, len(wave_paths)):
        deadline = time.monotonic() + 5
        while wave_paths[expected_index] not in playback._decoded_images and time.monotonic() < deadline:
            app.processEvents()
            playback._frame_timer.stop()
            time.sleep(0.002)
        assert wave_paths[expected_index] in playback._decoded_images, expected_index
        playback._advance_frame()
        assert playback.frame_index == expected_index
    playback._advance_frame()
    assert runtime.idle_returns == 1
    assert playback.motion == "idle"
    assert motion_events[-1].payload["motion"] == "idle"
    playback.stop()
print("avatar-wave-returned-idle-ok")
'''
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "avatar-wave-returned-idle-ok" in result.stdout


def test_sprite_player_without_manifest_has_explicit_empty_asset_state() -> None:
    from lumina_lite.avatar.sprite_player import SpritePlayer

    player = SpritePlayer()

    assert player.display_name == "Lumina"
    assert player.set_motion("wave") == "wave"
    assert player.current_motion == "wave"
    assert player.current_frame_paths() == []
    assert player.current_duration_ms() == 0
    assert player.current_loop() is True


def test_avatar_manifest_and_persisted_view_reject_nonfinite_geometry(
    tmp_path: Path,
) -> None:
    from PySide6.QtCore import QCoreApplication

    from lumina_lite.avatar.manifest import load_avatar_manifest
    from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
    from lumina_lite.desktop.avatar_presentation_controller import (
        AvatarPresentationController,
    )

    motion_dir = tmp_path / "motion"
    motion_dir.mkdir()
    manifest_path = tmp_path / "avatar.json"
    manifest_path.write_text(
        """
        {
          "avatar_id": "finite",
          "display_name": "Finite",
          "default_motion": "idle",
          "motions": {
            "idle": {
              "path": "motion",
              "fps": 8,
              "loop": true,
              "anchor": {"x": NaN, "y": Infinity}
            }
          }
        }
        """,
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="non-finite JSON number"):
        load_avatar_manifest(manifest_path)

    class Runtime:
        config = AppConfig(
            app=AppSection(data_dir=tmp_path),
            companion=CompanionSection(avatar_id="yexi"),
        )

        def play_avatar_motion(self, motion: str, *, loop=None) -> int:
            del motion, loop
            return 0

        def return_avatar_idle(self) -> None:
            return None

    QCoreApplication.instance() or QCoreApplication([])
    state_path = tmp_path / "avatar_view_state.json"
    state_path.write_text(
        '{"yexi":{"offset_x":NaN,"offset_y":Infinity,"scale":-Infinity}}',
        encoding="utf-8",
    )
    original_state = state_path.read_bytes()
    state_changes = []
    playback = AvatarPlaybackController()
    presentation = AvatarPresentationController(
        runtime=Runtime(),
        playback=playback,
        emit_frame_changed=lambda: None,
        emit_metadata_changed=lambda: None,
        emit_view_state_changed=lambda: state_changes.append("changed"),
    )

    assert presentation.view() == {
        "offset_x": 0.0,
        "offset_y": 0.0,
        "scale": 1.0,
    }
    assert presentation.view_state_error == "corrupt"
    recovery_path = Path(presentation.view_state_recovery_path)
    assert recovery_path.is_file()
    assert recovery_path.read_bytes() == original_state
    assert not presentation.save_view(9, 8, 2)
    assert state_path.read_bytes() == original_state
    assert presentation.recover_view_state(0, 0, 1)
    assert not presentation.view_state_error
    assert recovery_path.read_bytes() == original_state
    assert presentation.save_view(float("nan"), float("inf"), float("-inf"))
    assert presentation.view() == {
        "offset_x": 0.0,
        "offset_y": 0.0,
        "scale": 1.0,
    }
    assert state_changes
    playback.stop()


def test_oversized_avatar_view_state_is_moved_intact_and_default_state_can_continue(
    tmp_path: Path,
) -> None:
    from PySide6.QtCore import QCoreApplication

    from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
    from lumina_lite.desktop.avatar_presentation_controller import (
        MAX_AVATAR_VIEW_STATE_BYTES,
        AvatarPresentationController,
    )

    class Runtime:
        config = AppConfig(
            app=AppSection(data_dir=tmp_path),
            companion=CompanionSection(avatar_id="yexi"),
        )

        def play_avatar_motion(self, motion: str, *, loop=None) -> int:
            del motion, loop
            return 0

        def return_avatar_idle(self) -> None:
            return None

    QCoreApplication.instance() or QCoreApplication([])
    state_path = tmp_path / "avatar_view_state.json"
    with state_path.open("wb") as state_file:
        state_file.write(b"oversized-view-state")
        state_file.seek(MAX_AVATAR_VIEW_STATE_BYTES)
        state_file.write(b"!")
    original_size = state_path.stat().st_size
    playback = AvatarPlaybackController()
    presentation = AvatarPresentationController(
        runtime=Runtime(),
        playback=playback,
        emit_frame_changed=lambda: None,
        emit_metadata_changed=lambda: None,
    )

    assert presentation.view() == {
        "offset_x": 0.0,
        "offset_y": 0.0,
        "scale": 1.0,
    }
    assert presentation.view_state_error == "source_too_large"
    assert not presentation.view_state_attention_required
    archive_path = Path(presentation.view_state_recovery_path)
    assert not state_path.exists()
    assert archive_path.is_file()
    assert archive_path.stat().st_size == original_size
    with archive_path.open("rb") as archive_file:
        assert archive_file.read(len(b"oversized-view-state")) == b"oversized-view-state"
        archive_file.seek(-1, 2)
        assert archive_file.read(1) == b"!"

    assert presentation.save_view(12, -4, 1.25)
    assert state_path.is_file()
    assert state_path.stat().st_size < MAX_AVATAR_VIEW_STATE_BYTES
    assert not presentation.view_state_error
    assert archive_path.is_file()
    playback.stop()


def test_avatar_stage_shows_a_blocking_error_if_oversized_state_cannot_be_archived(
    tmp_path: Path,
) -> None:
    from lumina_lite.desktop.avatar_presentation_controller import (
        MAX_AVATAR_VIEW_STATE_BYTES,
    )

    state_path = tmp_path / "avatar_view_state.json"
    with state_path.open("wb") as state_file:
        state_file.seek(MAX_AVATAR_VIEW_STATE_BYTES)
        state_file.write(b"!")
    script = r'''
import sys
from pathlib import Path

from PySide6.QtCore import QObject, Property, Signal, Slot, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine

from lumina_lite.config.models import AppConfig, AppSection, CompanionSection
from lumina_lite.desktop import avatar_presentation_controller as presentation_module
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.i18n import translator
from lumina_lite.desktop.qml_avatar_bridge import QmlAvatarBridge


data_dir = Path(sys.argv[1])
state_path = data_dir / "avatar_view_state.json"
expected_size = state_path.stat().st_size


def fail_archive_move(_source, _target):
    raise PermissionError("injected archive move failure")


presentation_module.os.replace = fail_archive_move


class Runtime:
    config = AppConfig(
        app=AppSection(data_dir=data_dir),
        companion=CompanionSection(avatar_id="yexi"),
    )

    def play_avatar_motion(self, motion, *, loop=None):
        del motion, loop
        return 0

    def return_avatar_idle(self):
        return None


class System(QObject):
    languageChanged = Signal()

    def __init__(self):
        super().__init__()
        self.i18n = translator("zh-CN")
        self.toasts = []

    @Slot(str, result=str)
    def tr(self, key):
        return self.i18n.t(key)

    def show_toast(self, kind, title, message):
        self.toasts.append((kind, title, message))


class Agent(QObject):
    @Property(bool, constant=True)
    def agentMode(self):
        return False

    @Slot()
    def toggleTaskMode(self):
        return None


class Conversation(QObject):
    @Property(str, constant=True)
    def statusKind(self):
        return "idle"

    @Property(str, constant=True)
    def statusText(self):
        return "空闲"

    @Property(bool, constant=True)
    def turnRunning(self):
        return False


class Bridge(QObject):
    def __init__(self, avatar, system, agent, conversation):
        super().__init__()
        self._avatar = avatar
        self._system = system
        self._agent = agent
        self._conversation = conversation

    @Property(QObject, constant=True)
    def avatar(self):
        return self._avatar

    @Property(QObject, constant=True)
    def system(self):
        return self._system

    @Property(QObject, constant=True)
    def agent(self):
        return self._agent

    @Property(QObject, constant=True)
    def conversation(self):
        return self._conversation


app = QGuiApplication.instance() or QGuiApplication([])
playback = AvatarPlaybackController()
system = System()
avatar = QmlAvatarBridge(
    runtime=Runtime(),
    playback=playback,
    system=system,
    turn_running=lambda: False,
)
bridge = Bridge(avatar, system, Agent(), Conversation())
engine = QQmlEngine()
engine.rootContext().setContextProperty("bridge", bridge)
component = QQmlComponent(engine)
component.loadUrl(
    QUrl.fromLocalFile(
        str(
            (
                Path.cwd()
                / "lumina_lite"
                / "desktop"
                / "qml"
                / "components"
                / "AvatarStage.qml"
            ).resolve()
        )
    )
)
assert not component.isError(), [error.toString() for error in component.errors()]
stage = component.create()
assert stage is not None, [error.toString() for error in component.errors()]
stage.setProperty("width", 800)
stage.setProperty("height", 600)
app.processEvents()

card = stage.findChild(QObject, "avatarViewRecoveryCard")
message = stage.findChild(QObject, "avatarViewRecoveryText")
recover_button = stage.findChild(QObject, "recoverAvatarViewButton")
assert card is not None and bool(card.property("visible"))
assert message is not None
assert "256 KB" in message.property("text")
assert "无法移入归档" in message.property("text")
assert recover_button is not None and not bool(recover_button.property("visible"))
assert avatar.avatarViewStateAttentionRequired
assert not avatar.avatarViewRecoveryRequired
assert system.toasts
assert system.toasts[-1][0] == "error"
assert "无法移入归档" in system.toasts[-1][2]
assert state_path.is_file()
assert state_path.stat().st_size == expected_size
assert not list((data_dir / "archive" / "avatar-view-state").glob("*"))
assert not avatar.saveAvatarView(1, 2, 1.1)
assert state_path.stat().st_size == expected_size

stage.deleteLater()
engine.deleteLater()
playback.stop()
app.processEvents()
print("oversized-avatar-view-state-visible-error-ok")
'''
    env = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "QML_DISABLE_DISK_CACHE": "1",
    }
    result = subprocess.run(
        [sys.executable, "-", str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "oversized-avatar-view-state-visible-error-ok" in result.stdout


def test_avatar_initial_source_uses_sprite_player_png_frame_boundary(
    tmp_path: Path,
) -> None:
    from PySide6.QtCore import QCoreApplication

    from lumina_lite.avatar.manifest import load_avatar_manifest
    from lumina_lite.avatar.sprite_player import SpritePlayer
    from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
    from lumina_lite.desktop.avatar_presentation_controller import (
        AvatarPresentationController,
    )

    avatar_root = tmp_path / "png-only"
    idle = avatar_root / "idle"
    idle.mkdir(parents=True)
    _write_test_png(idle / "frame_0002.png")
    _write_test_png(idle / "frame_0001.png")
    manifest_path = avatar_root / "avatar.json"
    manifest_path.write_text(
        """{
  "avatar_id": "png-only",
  "display_name": "PNG Only",
  "default_motion": "idle",
  "motions": {
    "idle": {"path": "idle", "fps": 8, "loop": true}
  }
}""",
        encoding="utf-8",
    )
    from lumina_lite.avatar.registry import resolve_registered_avatar

    class Runtime:
        config = AppConfig(
            app=AppSection(data_dir=tmp_path),
            companion=CompanionSection(avatar_id="png-only"),
        )

        def play_avatar_motion(self, motion: str, *, loop=None) -> int:
            del motion, loop
            return 0

        def return_avatar_idle(self) -> None:
            return None

    QCoreApplication.instance() or QCoreApplication([])
    playback = AvatarPlaybackController(display_name="PNG Only")
    presentation = AvatarPresentationController(
        runtime=Runtime(),
        playback=playback,
        emit_frame_changed=lambda: None,
        emit_metadata_changed=lambda: None,
        avatar_resolution=resolve_registered_avatar(
            "png-only",
            tmp_path,
        ),
    )
    expected = SpritePlayer(load_avatar_manifest(manifest_path)).current_frame_paths()[0]

    assert presentation.source.endswith(expected.name)
    assert expected.name == "frame_0001.png"
    playback.stop()


def test_initial_control_window_geometry_never_exceeds_small_screen() -> None:
    from PySide6.QtCore import QRect

    from lumina_lite.desktop.qml_window import (
        constrain_window_geometry,
        initial_window_geometry,
    )

    available = QRect(40, 30, 800, 600)
    initial = initial_window_geometry(available)

    assert initial == available
    assert available.contains(initial)

    restored = constrain_window_geometry(QRect(-500, -400, 1280, 820), available)
    assert restored == available
    assert available.contains(restored)


def test_control_window_state_round_trips_and_invalid_source_is_archived(
    tmp_path: Path,
) -> None:
    from lumina_lite.desktop.control_window_state import (
        ControlWindowState,
        ControlWindowStateStore,
    )

    state_path = tmp_path / "control_window_state.json"
    store = ControlWindowStateStore(state_path)
    expected = ControlWindowState(
        x=-120,
        y=80,
        width=1100,
        height=720,
        maximized=True,
    )

    store.save(expected)
    assert store.load() == expected

    damaged = b'{"schema_version":1,"normal_geometry":'
    state_path.write_bytes(damaged)
    assert store.load() is None
    archives = list(
        (tmp_path / "archive" / "control-window-state").glob(
            "control_window_state.*.invalid.json"
        )
    )
    assert len(archives) == 1
    assert archives[0].read_bytes() == damaged
    assert state_path.read_bytes() == damaged


def test_motion_tester_only_latest_action_can_return_to_idle() -> None:
    script = r'''
from pathlib import Path

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication

from lumina_lite.config.models import AppConfig, AppSection, CompanionSection
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.qml_bridge import QmlBridge
from lumina_lite.shutdown import ShutdownDeadline

class FakeRuntime:
    def __init__(self):
        self.config = AppConfig(
            app=AppSection(data_dir=Path.cwd() / ".tmp-motion-tester"),
            companion=CompanionSection(avatar_id="yexi"),
        )
        self.played = []
        self.idle_calls = 0
    def recent_history(self, limit, *, before=None): return []
    def memory_snapshot(self): return {}
    def conversation_curation_recovery(self): return {"required":False,"count":0,"reason_codes":[]}
    def memory_items_page(self, **kwargs): return {"items":[],"page":kwargs.get("page",1),"page_size":kwargs.get("page_size",50),"total":0,"has_previous":False,"has_next":False}
    def play_avatar_motion(self, motion, *, loop=None):
        self.played.append((motion, loop))
        return 6000
    def return_avatar_idle(self): self.idle_calls += 1
    def cancel_audio(self): pass

app = QApplication.instance() or QApplication([])
runtime = FakeRuntime()
playback = AvatarPlaybackController()
bridge = QmlBridge(runtime=runtime, playback=playback)
bridge.avatar.playMotion("sad")
bridge.avatar.playMotion("sleepy")
assert runtime.played == [("sad", False), ("sleepy", False)]

playback.metadata_changed.emit("Avatar", "sad")
playback.motion_finished.emit("sad")
assert runtime.idle_calls == 0
playback.metadata_changed.emit("Avatar", "sleepy")
playback.motion_finished.emit("sleepy")
assert runtime.idle_calls == 1
playback.motion_finished.emit("sleepy")
assert runtime.idle_calls == 1

playback.stop()
bridge.request_shutdown()
assert bridge.wait_for_shutdown(ShutdownDeadline.after_milliseconds(3_000)).ok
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


def test_qt_event_bridge_delivers_worker_events_on_the_qt_thread() -> None:
    script = r'''
import threading

from PySide6.QtCore import QCoreApplication

from lumina_lite.companion.events import EventType, RuntimeEvent
from lumina_lite.desktop.event_bridge import QtEventBridge

app = QCoreApplication([])
main_thread = threading.get_ident()
received_on = []
bridge = QtEventBridge()
bridge.event_received.connect(lambda _event: received_on.append(threading.get_ident()))
worker = threading.Thread(
    target=lambda: bridge.post(RuntimeEvent(EventType.RUNTIME_READY, {}))
)
worker.start()
worker.join()
assert received_on == []
app.processEvents()
assert received_on == [main_thread]
print("qt-event-bridge-main-thread-ok")
'''
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "qt-event-bridge-main-thread-ok" in result.stdout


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


def test_setup_check_reports_only_required_missing_dependencies() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import setup_check_text

    text = setup_check_text(
        {
            "tools": {
                "node": {"available": False, "required": False},
                "codex": {"available": False, "required": True},
            },
            "chat_provider": {"configured": False, "required": True},
            "execution": {"configured": True, "required": True},
            "workspace_required": False,
            "workspace_exists": False,
        },
        translator("zh-CN"),
    )

    assert "codex" in text
    assert "聊天连接还没有配置完整" in text
    assert "node" not in text
    assert "授权文件夹还不存在" not in text
    assert "打开“模型连接”" in text
    assert "打开“设置 > Agent”" in text


def test_settings_snapshot_exposes_the_authoritative_input_boundaries() -> None:
    from lumina_lite.config.models import AppConfig, AudioSection
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.settings_presentation import (
        build_settings_snapshot,
    )

    class Runtime:
        config = AppConfig(audio=AudioSection(frame_duration_ms=20))

        def role_state_snapshot(self) -> dict[str, object]:
            return {
                "revision": 0,
                "character_axes": {},
                "relationship": {},
                "tendencies": [],
            }

    snapshot = build_settings_snapshot(
        Runtime(),  # type: ignore[arg-type]
        translator("zh-CN"),
        audio_devices=[],
        tts_voice_catalog={},
    )

    assert snapshot["providerLabels"]["none"] == "关闭"
    assert snapshot["providerLabels"]["sapi"] == "Windows SAPI"
    boundaries = snapshot["boundaries"]
    assert boundaries["text"]["companion.system_prompt"][
        "maxCharacters"
    ] == 131_072
    assert boundaries["text"]["role.tendency_content"][
        "maxCharacters"
    ] == 4_000
    assert boundaries["numeric"]["memory.recent_turn_limit"] == {
        "minimum": 1,
        "maximum": 1_000,
        "integer": True,
    }
    assert boundaries["numeric"]["agent.command_timeout_seconds"][
        "minimum"
    ] == 0.001
    assert boundaries["minSpeechFramesByDuration"] == {
        "10": 2_000,
        "20": 1_000,
        "30": 666,
    }


def test_role_tendency_bridge_keeps_learned_and_manual_operations_distinct() -> None:
    import time

    from PySide6.QtCore import QCoreApplication, QObject, Signal

    from lumina_lite.config.models import AppConfig
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.qml_settings_bridge import QmlSettingsBridge
    from lumina_lite.desktop.task_runner import DesktopTaskRunner

    class Runtime:
        config = AppConfig()

        def __init__(self) -> None:
            self.saved: list[tuple[str, str]] = []
            self.archived: list[str] = []

        def save_manual_role_tendency(
            self,
            content: str,
            *,
            tendency_id: str = "",
        ) -> dict[str, object]:
            if content == "fail":
                raise RuntimeError("injected role write failure")
            self.saved.append((tendency_id, content))
            return {"id": tendency_id or "manual_new", "content": content}

        def archive_manual_role_tendency(self, tendency_id: str) -> bool:
            self.archived.append(tendency_id)
            return tendency_id == "manual_one"

    class System(QObject):
        languageChanged = Signal()

        def __init__(self) -> None:
            super().__init__()
            self.i18n = translator("zh-CN")
            self.toasts: list[tuple[str, str, str]] = []

        def show_toast(
            self,
            kind: str,
            title: str,
            message: str,
        ) -> None:
            self.toasts.append((kind, title, message))

    app = QCoreApplication.instance() or QCoreApplication([])
    runtime = Runtime()
    system = System()
    runner = DesktopTaskRunner(lambda error: pytest.fail(error))
    bridge = QmlSettingsBridge(
        runtime=runtime,  # type: ignore[arg-type]
        system=system,  # type: ignore[arg-type]
        task_runner=runner,
        controller=object(),  # type: ignore[arg-type]
        configuration=object(),  # type: ignore[arg-type]
    )
    operations: list[tuple[str, str, bool, str]] = []
    option_refreshes: list[bool] = []
    bridge.roleTendencyOperationFinished.connect(
        lambda action, tendency_id, ok, message: operations.append(
            (action, tendency_id, ok, message)
        )
    )
    bridge.optionsChanged.connect(lambda: option_refreshes.append(True))

    def wait_for_operation_count(count: int) -> None:
        deadline = time.monotonic() + 3
        while len(operations) < count and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.005)
        assert len(operations) == count
        assert not bridge.roleTendencyBusy

    assert bridge.saveRoleTendency("manual_one", "edited manual")
    assert bridge.roleTendencyBusy
    wait_for_operation_count(1)
    assert runtime.saved == [("manual_one", "edited manual")]
    assert operations[-1][:3] == ("update", "manual_one", True)

    assert bridge.confirmRoleTendency("learned content")
    wait_for_operation_count(2)
    assert runtime.saved[-1] == ("", "learned content")
    assert operations[-1][:3] == ("confirm", "", True)

    assert bridge.archiveRoleTendency("manual_one")
    wait_for_operation_count(3)
    assert runtime.archived == ["manual_one"]
    assert operations[-1][:3] == ("archive", "manual_one", True)

    assert bridge.saveRoleTendency("", "fail")
    wait_for_operation_count(4)
    assert operations[-1][:3] == ("create", "", False)
    assert system.toasts[-1][0] == "error"
    assert "人格倾向操作失败" in system.toasts[-1][2]
    assert len(option_refreshes) == 3
    runner.request_shutdown()
    assert runner.wait_for_done(3_000)


def test_system_bridge_opens_the_public_history_archive_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PySide6.QtGui import QDesktopServices

    from lumina_lite.config.models import AppConfig, AppSection
    from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
    from lumina_lite.desktop.task_runner import DesktopTaskRunner

    archive = tmp_path / "memory" / "history" / "archive"

    class Runtime:
        config = AppConfig(app=AppSection(data_dir=tmp_path))

        def history_archive_directory(self) -> str:
            return str(archive)

    opened: list[str] = []
    monkeypatch.setattr(
        QDesktopServices,
        "openUrl",
        lambda url: opened.append(url.toLocalFile()) or True,
    )
    runner = DesktopTaskRunner(lambda error: pytest.fail(error))
    bridge = QmlSystemBridge(
        runtime=Runtime(),  # type: ignore[arg-type]
        task_runner=runner,
    )

    assert bridge.openHistoryArchiveFolder()
    assert archive.is_dir()
    assert [Path(value).resolve() for value in opened] == [archive.resolve()]
    runner.request_shutdown()
    assert runner.wait_for_done(3_000)


def test_turn_thread_uses_the_token_captured_before_start() -> None:
    from lumina_lite.desktop.workers import TurnThread

    class FakeRuntime:
        def __init__(self) -> None:
            self.calls: list[tuple[str, int | None, str, str]] = []

        def turn_cancellation_token(self) -> int:
            return 17

        def submit_user_text(
            self,
            text: str,
            *,
            cancellation_token: int | None = None,
            parent_trace_id: str = "",
            submission_id: str = "",
        ) -> None:
            self.calls.append(
                (text, cancellation_token, parent_trace_id, submission_id)
            )

    runtime = FakeRuntime()
    thread = TurnThread(
        runtime=runtime,  # type: ignore[arg-type]
        text="hello",
        generation=3,
        submission_id="desktop-test",
    )
    thread.run()

    assert runtime.calls == [("hello", 17, "", "desktop-test")]


def _build_terminal_event_test_bridge():
    from PySide6.QtCore import QCoreApplication

    from lumina_lite.config.models import AppConfig
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.qml_conversation_bridge import (
        QmlConversationBridge,
    )
    from lumina_lite.desktop.task_runner import DesktopTaskRunner

    class Runtime:
        config = AppConfig()

        def recent_history(self, _limit: int, *, before=None):
            del before
            return []

        def history_dates(self):
            return []

        def history_for_date(self, _day: str, *, limit: int, before=None):
            del limit, before
            return {"items": [], "next_before": "", "has_more": False}

        def cancel_audio(self) -> None:
            return None

        def cancel_stt(self) -> None:
            return None

        def return_avatar_idle(self) -> None:
            return None

    class System:
        i18n = translator("zh-CN")

        def __init__(self) -> None:
            self.toasts: list[tuple[str, str, str]] = []

        def show_toast(
            self,
            kind: str,
            title: str,
            message: str,
        ) -> None:
            self.toasts.append((kind, title, message))

    app = QCoreApplication.instance() or QCoreApplication([])
    system = System()
    runner = DesktopTaskRunner(lambda error: pytest.fail(error))
    bridge = QmlConversationBridge(
        runtime=Runtime(),  # type: ignore[arg-type]
        system=system,  # type: ignore[arg-type]
        task_runner=runner,
        character_name=lambda: "夜希",
        agent_mode=lambda: False,
    )
    return app, bridge, runner, system


def _activate_test_turn(
    bridge,
    *,
    generation: int,
    submission_id: str,
) -> None:
    bridge._turn_running = True
    bridge._active_turn_generation = generation
    bridge._active_submission_id = submission_id
    bridge._current_turn_id = f"turn_{generation}"


def _close_terminal_event_test_bridge(bridge, runner) -> None:
    bridge.request_shutdown()
    assert bridge.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(3_000)
    ).ok
    assert runner.wait_for_done(3_000)


def test_worker_completion_waits_for_the_correlated_terminal_event() -> None:
    from lumina_lite.companion.events import EventType, RuntimeEvent

    _app, bridge, runner, _system = _build_terminal_event_test_bridge()
    _activate_test_turn(
        bridge,
        generation=4,
        submission_id="desktop-four",
    )
    worker = object()
    bridge._turn_thread = worker

    bridge._handle_turn_thread_completed(  # type: ignore[arg-type]
        worker,
        4,
        "desktop-four",
        "",
    )

    assert bridge.turn_running
    bridge.handle_event(
        RuntimeEvent(
            EventType.TURN_FINISHED,
            {
                "turn_id": "turn_4",
                "submission_id": "desktop-four",
            },
        )
    )
    assert not bridge.turn_running
    assert bridge._active_submission_id == ""
    _close_terminal_event_test_bridge(bridge, runner)


def test_stale_terminal_event_cannot_release_a_new_foreground_turn() -> None:
    from lumina_lite.companion.events import EventType, RuntimeEvent

    _app, bridge, runner, _system = _build_terminal_event_test_bridge()
    _activate_test_turn(
        bridge,
        generation=7,
        submission_id="desktop-seven",
    )
    bridge.handle_event(
        RuntimeEvent(
            EventType.TURN_FINISHED,
            {
                "turn_id": "turn_7",
                "submission_id": "desktop-seven",
            },
        )
    )
    _activate_test_turn(
        bridge,
        generation=8,
        submission_id="desktop-eight",
    )

    bridge.handle_event(
        RuntimeEvent(
            EventType.TURN_FINISHED,
            {
                "turn_id": "turn_7",
                "submission_id": "desktop-seven",
            },
        )
    )

    assert bridge.turn_running
    assert bridge._active_submission_id == "desktop-eight"
    bridge.handle_event(
        RuntimeEvent(
            EventType.TURN_FINISHED,
            {
                "turn_id": "turn_8",
                "submission_id": "desktop-eight",
            },
        )
    )
    assert not bridge.turn_running
    _close_terminal_event_test_bridge(bridge, runner)


def test_missing_terminal_timeout_reports_and_releases_only_its_own_turn() -> None:
    _app, bridge, runner, system = _build_terminal_event_test_bridge()
    resumed: list[str] = []
    bridge._voice_input.resume_pending_after_turn = lambda: resumed.append(
        "resumed"
    )
    _activate_test_turn(
        bridge,
        generation=10,
        submission_id="desktop-ten",
    )

    bridge._detect_missing_turn_terminal(
        10,
        "desktop-ten",
        "RuntimeError: terminal missing",
    )

    assert not bridge.turn_running
    assert resumed == ["resumed"]
    assert system.toasts and system.toasts[-1][0] == "error"
    assert bridge.statusKind == "error"

    _activate_test_turn(
        bridge,
        generation=11,
        submission_id="desktop-eleven",
    )
    bridge._detect_missing_turn_terminal(
        10,
        "desktop-ten",
        "stale",
    )
    assert bridge.turn_running
    assert bridge._active_submission_id == "desktop-eleven"
    assert resumed == ["resumed"]
    bridge._release_active_turn(11, "desktop-eleven")
    _close_terminal_event_test_bridge(bridge, runner)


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


def test_microphone_stop_closes_stream_even_when_stop_raises() -> None:
    import threading

    from lumina_lite.providers.stt.audio_capture import MicrophoneCapture

    class FailingStopStream:
        def __init__(self) -> None:
            self.stop_calls = 0
            self.close_calls = 0

        def stop(self) -> None:
            self.stop_calls += 1
            raise OSError("stop failed")

        def close(self) -> None:
            self.close_calls += 1

    class FakeVad:
        def __init__(self) -> None:
            self.reset_calls = 0

        def reset(self) -> None:
            self.reset_calls += 1

    stream = FailingStopStream()
    vad = FakeVad()
    statuses: list[str] = []
    capture = object.__new__(MicrophoneCapture)
    capture.stream = stream
    capture.vad = vad
    capture._vad_lock = threading.Lock()
    capture.on_status = statuses.append

    with pytest.raises(RuntimeError, match="stop failed"):
        capture.stop()

    assert stream.stop_calls == 1
    assert stream.close_calls == 1
    assert capture.stream is None
    assert vad.reset_calls == 1
    assert statuses == ["idle"]


def test_voice_input_thread_finishes_session_when_capture_stop_raises(
    monkeypatch,
) -> None:
    from types import SimpleNamespace

    import lumina_lite.desktop.workers as workers

    class FakeRuntime:
        config = SimpleNamespace(audio=object())

        def __init__(self) -> None:
            self.finished = 0

        def stt_cancellation_token(self) -> int:
            return 5

        def stt_available(self) -> bool:
            return True

        def stt_unavailable_reason(self) -> str:
            return ""

        def start_stt_session(self, cancellation_token: int) -> None:
            assert cancellation_token == 5

        def finish_stt_session(self) -> None:
            self.finished += 1

    class FailingCapture:
        def __init__(self, **_kwargs) -> None:
            self.stop_calls = 0

        def set_suspended(self, _suppressed: bool) -> None:
            return None

        def start(self) -> None:
            raise RuntimeError("capture start failed")

        def stop(self) -> None:
            self.stop_calls += 1
            raise RuntimeError("capture stop failed")

    capture = FailingCapture()
    monkeypatch.setattr(
        workers,
        "MicrophoneCapture",
        lambda **_kwargs: capture,
    )
    runtime = FakeRuntime()
    thread = workers.VoiceInputThread(runtime=runtime)  # type: ignore[arg-type]

    thread.run()

    assert capture.stop_calls == 1
    assert runtime.finished == 1


def test_voice_audio_producer_is_nonblocking_and_bounded_when_stt_is_slow(
    monkeypatch,
) -> None:
    from types import SimpleNamespace

    from PySide6.QtCore import QCoreApplication

    import lumina_lite.desktop.workers as workers

    app = QCoreApplication.instance() or QCoreApplication([])

    class SlowRuntime:
        config = SimpleNamespace(audio=object())

        def __init__(self) -> None:
            self.transcribing = threading.Event()
            self.release = threading.Event()
            self.finished = 0

        def stt_cancellation_token(self) -> int:
            return 12

        def stt_available(self) -> bool:
            return True

        def stt_unavailable_reason(self) -> str:
            return ""

        def start_stt_session(self, cancellation_token: int) -> None:
            assert cancellation_token == 12

        def stt_model_ready(self) -> bool:
            return True

        def transcribe_user_audio(self, _audio_data: object) -> str:
            self.transcribing.set()
            assert self.release.wait(2)
            return "第一段"

        def stt_trace_id(self) -> str:
            return "trace_voice_overflow"

        def finish_stt_session(self) -> None:
            self.finished += 1

    class CallbackCapture:
        def __init__(self, **kwargs) -> None:
            self.on_speech_end = kwargs["on_speech_end"]

        def set_suspended(self, _suppressed: bool) -> None:
            return None

        def start(self) -> None:
            self.on_speech_end(bytearray(b"first"))

        def stop(self) -> None:
            return None

    capture_holder: list[CallbackCapture] = []

    def make_capture(**kwargs):
        capture = CallbackCapture(**kwargs)
        capture_holder.append(capture)
        return capture

    monkeypatch.setattr(workers, "MicrophoneCapture", make_capture)
    runtime = SlowRuntime()
    statuses: list[str] = []
    thread = workers.VoiceInputThread(runtime=runtime)  # type: ignore[arg-type]
    thread.status_changed.connect(statuses.append)
    thread.start()
    assert runtime.transcribing.wait(1)
    capture = capture_holder[0]

    started_at = time.monotonic()
    for index in range(10):
        capture.on_speech_end(bytearray(f"segment-{index}", encoding="utf-8"))
    producer_elapsed = time.monotonic() - started_at
    app.processEvents()

    assert producer_elapsed < 0.5
    assert thread._audio_queue.maxsize == workers.VOICE_AUDIO_QUEUE_MAX_SEGMENTS
    assert thread._audio_queue.qsize() == workers.VOICE_AUDIO_QUEUE_MAX_SEGMENTS
    assert "audio_dropped" in statuses

    thread.requestInterruption()
    runtime.release.set()
    assert thread.wait(2_000)
    assert thread._audio_queue.qsize() == 0
    assert runtime.finished == 1


def test_voice_transcript_queue_drops_newest_with_visible_overflow_notice() -> None:
    from PySide6.QtCore import QCoreApplication

    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.voice_input_controller import (
        VOICE_TRANSCRIPT_QUEUE_MAX_ITEMS,
        VoiceInputController,
    )

    QCoreApplication.instance() or QCoreApplication([])

    class Runtime:
        config = AppConfig(providers=ProvidersSection(stt="none"))

        def cancel_stt(self) -> None:
            return None

        def return_avatar_idle(self) -> None:
            return None

    tr = translator("zh-CN")
    statuses: list[tuple[str, str]] = []
    toasts: list[tuple[str, str, str]] = []
    controller = VoiceInputController(
        runtime=Runtime(),  # type: ignore[arg-type]
        translator=lambda: tr,
        turn_running=lambda: True,
        start_message_turn=lambda _message, _trace_id: True,
        set_status=lambda text, kind: statuses.append((text, kind)),
        show_toast=lambda kind, title, message: toasts.append(
            (kind, title, message)
        ),
        emit_ui_changed=lambda: None,
    )

    for index in range(10):
        controller._handle_transcript(
            f"语音 {index}",
            f"trace-{index}",
        )

    assert list(controller._pending_transcripts) == [
        (f"语音 {index}", f"trace-{index}")
        for index in range(VOICE_TRANSCRIPT_QUEUE_MAX_ITEMS)
    ]
    assert statuses[-1] == (tr.t("main.voice_queue_full"), "error")
    assert toasts == [
        (
            "error",
            tr.t("main.voice.input"),
            tr.t("main.voice_queue_full"),
        )
    ]

    controller._handle_status("audio_dropped")

    assert statuses[-1] == (tr.t("main.voice_audio_dropped"), "error")
    assert toasts[-1] == (
        "error",
        tr.t("main.voice.input"),
        tr.t("main.voice_audio_dropped"),
    )


def test_rejected_voice_transcript_is_not_requeued_forever() -> None:
    from PySide6.QtCore import QCoreApplication

    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.voice_input_controller import VoiceInputController

    QCoreApplication.instance() or QCoreApplication([])

    class Runtime:
        config = AppConfig(providers=ProvidersSection(stt="none"))

        def cancel_stt(self) -> None:
            return None

        def return_avatar_idle(self) -> None:
            return None

    rejected: list[tuple[str, str]] = []
    controller = VoiceInputController(
        runtime=Runtime(),  # type: ignore[arg-type]
        translator=lambda: translator("zh-CN"),
        turn_running=lambda: False,
        start_message_turn=lambda message, trace_id: (
            rejected.append((message, trace_id)) or False
        ),
        set_status=lambda _text, _kind: None,
        show_toast=lambda _kind, _title, _message: None,
        emit_ui_changed=lambda: None,
    )
    controller._pending_transcripts.append(("过长语音", "trace-rejected"))

    controller._dispatch_next_transcript()
    controller._dispatch_next_transcript()

    assert rejected == [("过长语音", "trace-rejected")]
    assert list(controller._pending_transcripts) == []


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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=MemoryService(
                store=MarkdownMemoryStore(config.memory.path),
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=providers,
        ),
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
    runtime.request_shutdown()
    assert runtime.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(3_000)
    ).ok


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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=ProviderRegistry(config),
        ),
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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=MemoryService(
                store=MarkdownMemoryStore(config.memory.path),
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=ProviderRegistry(config),
        ),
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
    providers.llm = TurnEnvelopeLLMProvider(
        {"route": "conversation"},
        chat_reply="我在，先陪你缓一缓。",
        chat_affect="sad",
    )
    providers.tts = FakeTTSProvider()
    manifest = load_avatar_manifest(package_asset_path("avatars", "yexi", "avatar.json"))
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events, sprite_player=SpritePlayer(manifest)),
    )

    runtime.submit_user_text("我今天有点焦虑，也有点难受。")

    deadline = time.time() + 2
    while EventType.TTS_FINISHED not in seen and time.time() < deadline:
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
    assert avatar_events[-1].payload["motion"] == "idle"
    assert runtime._avatar.state == "idle"
    runtime.request_shutdown()
    assert runtime.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(3_000)
    ).ok


def test_runtime_tts_keeps_commas_and_control_breaks_in_one_utterance(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(
            workspace_root=tmp_path / "agent-workspace",
            command_timeout_seconds=45,
        ),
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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("hello")

    deadline = time.time() + 2
    while not providers.tts.spoken and time.time() < deadline:
        time.sleep(0.01)

    assert providers.tts.spoken == ["你好，我在，稍等&马上来。"]


def test_runtime_splits_long_completed_reply_for_tts(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(
            workspace_root=tmp_path / "agent-workspace",
            command_timeout_seconds=45,
        ),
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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )

    text = runtime.transcribe_user_audio(np.zeros(16000, dtype=np.float32))

    assert text == ""
    assert finished == [""]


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


def test_attachment_staging_enforces_one_policy_before_copying(
    tmp_path: Path,
) -> None:
    import shutil

    from lumina_lite.desktop.attachments import (
        AttachmentStagingError,
        AttachmentStagingPolicy,
        copy_files_to_uploads,
    )

    four_bytes = tmp_path / "four.bin"
    three_bytes = tmp_path / "three.bin"
    two_bytes = tmp_path / "two.bin"
    five_bytes = tmp_path / "five.bin"
    four_bytes.write_bytes(b"1234")
    three_bytes.write_bytes(b"123")
    two_bytes.write_bytes(b"12")
    five_bytes.write_bytes(b"12345")
    policy = AttachmentStagingPolicy(
        max_files=2,
        max_file_bytes=4,
        max_total_bytes=6,
        min_free_space_after_staging_bytes=0,
    )

    with pytest.raises(AttachmentStagingError) as too_many:
        copy_files_to_uploads(
            [str(four_bytes), str(three_bytes), str(two_bytes)],
            workspace_root=tmp_path / "too-many-workspace",
            should_stop=lambda: False,
            policy=policy,
        )
    assert too_many.value.reason_code == "too_many_files"
    assert not (tmp_path / "too-many-workspace").exists()

    with pytest.raises(AttachmentStagingError) as file_too_large:
        copy_files_to_uploads(
            [str(five_bytes)],
            workspace_root=tmp_path / "file-limit-workspace",
            should_stop=lambda: False,
            policy=policy,
        )
    assert file_too_large.value.reason_code == "file_too_large"
    assert not (tmp_path / "file-limit-workspace").exists()

    with pytest.raises(AttachmentStagingError) as total_too_large:
        copy_files_to_uploads(
            [str(four_bytes), str(three_bytes)],
            workspace_root=tmp_path / "total-limit-workspace",
            should_stop=lambda: False,
            policy=policy,
        )
    assert total_too_large.value.reason_code == "total_too_large"
    assert not (tmp_path / "total-limit-workspace").exists()

    workspace = tmp_path / "allowed-workspace"
    copied = copy_files_to_uploads(
        [str(four_bytes), str(two_bytes)],
        workspace_root=workspace,
        should_stop=lambda: False,
        policy=policy,
    )
    assert copied == ["uploads/four.bin", "uploads/two.bin"]
    assert (workspace / copied[0]).read_bytes() == b"1234"
    assert (workspace / copied[1]).read_bytes() == b"12"

    real_free_bytes = shutil.disk_usage(tmp_path).free
    no_space_policy = AttachmentStagingPolicy(
        max_files=2,
        max_file_bytes=4,
        max_total_bytes=6,
        min_free_space_after_staging_bytes=real_free_bytes + 1024 * 1024,
    )
    with pytest.raises(AttachmentStagingError) as no_space:
        copy_files_to_uploads(
            [str(two_bytes)],
            workspace_root=tmp_path / "no-space-workspace",
            should_stop=lambda: False,
            policy=no_space_policy,
        )
    assert no_space.value.reason_code == "insufficient_space"
    assert not (tmp_path / "no-space-workspace").exists()


def test_attachment_limit_error_reaches_localized_user_message(
    tmp_path: Path,
) -> None:
    from lumina_lite.desktop.attachments import (
        DEFAULT_ATTACHMENT_STAGING_POLICY,
        staging_error_text,
    )
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.workers import AttachmentStagingThread

    source = tmp_path / "oversized.bin"
    with source.open("wb") as handle:
        handle.truncate(
            DEFAULT_ATTACHMENT_STAGING_POLICY.max_file_bytes + 1
        )
    workspace = tmp_path / "workspace"
    thread = AttachmentStagingThread(
        files=[str(source)],
        workspace_root=workspace,
        generation=1,
    )

    thread.run()

    assert thread.error_code == "file_too_large"
    assert thread.error_details["file_name"] == "oversized.bin"
    assert not workspace.exists()
    zh_message = staging_error_text(
        thread.error_code,
        thread.error_details,
        translator("zh-CN"),
    )
    en_message = staging_error_text(
        thread.error_code,
        thread.error_details,
        translator("en-US"),
    )
    assert zh_message == "文件“oversized.bin”超过单个附件上限 100 MB。"
    assert en_message == (
        "“oversized.bin” exceeds the per-file attachment limit of 100 MB."
    )
    assert str(tmp_path) not in zh_message
    assert str(tmp_path) not in en_message


def test_control_window_rejects_upload_directory_that_resolves_outside_workspace(
    tmp_path: Path,
) -> None:
    from lumina_lite.desktop.attachments import copy_files_to_uploads

    source = tmp_path / "source.txt"
    source.write_text("hello", encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (workspace / "uploads").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if os.name != "nt":
            pytest.skip(f"Directory symlinks are unavailable on this platform: {exc}")
        junction = subprocess.run(
            [
                "cmd",
                "/c",
                "mklink",
                "/J",
                str(workspace / "uploads"),
                str(outside),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert junction.returncode == 0, junction.stdout + junction.stderr

    with pytest.raises(ValueError, match="escapes the authorized workspace"):
        copy_files_to_uploads(
            [str(source)],
            workspace_root=workspace,
            should_stop=lambda: False,
        )

    assert list(outside.iterdir()) == []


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


def test_attachment_cleanup_keeps_the_root_error_and_continues_after_an_archive_failure(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from lumina_lite.desktop import attachments
    from lumina_lite.desktop.attachments import staging_error_text
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.workers import AttachmentStagingThread

    first_source = tmp_path / "first.txt"
    second_source = tmp_path / "second.txt"
    first_source.write_text("first", encoding="utf-8")
    second_source.write_text("second", encoding="utf-8")
    workspace = tmp_path / "workspace"
    original_copy = attachments._copy_file_in_chunks
    copy_calls = 0

    def grow_the_second_source(source, partial, **kwargs):
        nonlocal copy_calls
        copy_calls += 1
        if copy_calls == 2:
            source.write_bytes(source.read_bytes() + b"-changed")
        return original_copy(source, partial, **kwargs)

    original_archive = attachments._archive_staging_file
    archive_calls = 0

    def fail_only_the_first_archive(path, upload_dir, workspace_root):
        nonlocal archive_calls
        archive_calls += 1
        if archive_calls == 1:
            raise OSError("injected first archive failure")
        return original_archive(path, upload_dir, workspace_root)

    monkeypatch.setattr(
        attachments,
        "_copy_file_in_chunks",
        grow_the_second_source,
    )
    monkeypatch.setattr(
        attachments,
        "_archive_staging_file",
        fail_only_the_first_archive,
    )
    thread = AttachmentStagingThread(
        files=[str(first_source), str(second_source)],
        workspace_root=workspace,
        generation=1,
    )

    thread.run()

    assert thread.error_code == "source_changed"
    assert thread.error_details["file_name"] == "second.txt"
    cleanup_failures = thread.error_details["cleanup_failures"]
    recovery_paths = thread.error_details["recovery_paths"]
    assert isinstance(cleanup_failures, list) and len(cleanup_failures) == 1
    assert "injected first archive failure" in cleanup_failures[0]["error"]
    assert isinstance(recovery_paths, list) and len(recovery_paths) == 1
    assert Path(recovery_paths[0]).is_file()
    assert archive_calls == 2
    remaining_partials = list(
        (workspace / "uploads" / ".staging").glob("*.part")
    )
    assert len(remaining_partials) == 1
    assert cleanup_failures[0]["path"] == str(remaining_partials[0])
    message = staging_error_text(
        thread.error_code,
        thread.error_details,
        translator("zh-CN"),
    )
    assert "文件“second.txt”在复制过程中发生变化" in message
    assert "相关文件已移入归档" in message
    assert recovery_paths[0] in message
    assert "清理未完成" in message
    assert str(remaining_partials[0]) in message
    assert "injected first archive failure" in message


def test_attachment_commit_failure_reports_both_committed_and_partial_recovery_state(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from lumina_lite.desktop import attachments

    first_source = tmp_path / "first.txt"
    second_source = tmp_path / "second.txt"
    first_source.write_text("first", encoding="utf-8")
    second_source.write_text("second", encoding="utf-8")
    workspace = tmp_path / "workspace"
    original_replace = Path.replace
    commit_moves = 0

    def fail_the_second_commit(path, target):
        nonlocal commit_moves
        destination = Path(target)
        if path.parent.name == ".staging" and destination.parent.name == "uploads":
            commit_moves += 1
            if commit_moves == 2:
                raise OSError("injected second commit failure")
        return original_replace(path, destination)

    original_archive = attachments._archive_staging_file
    archive_calls = 0

    def fail_only_the_first_archive(path, upload_dir, workspace_root):
        nonlocal archive_calls
        archive_calls += 1
        if archive_calls == 1:
            raise PermissionError("injected committed-file archive failure")
        return original_archive(path, upload_dir, workspace_root)

    monkeypatch.setattr(Path, "replace", fail_the_second_commit)
    monkeypatch.setattr(
        attachments,
        "_archive_staging_file",
        fail_only_the_first_archive,
    )

    with pytest.raises(attachments.AttachmentStagingError) as captured:
        attachments.copy_files_to_uploads(
            [str(first_source), str(second_source)],
            workspace_root=workspace,
            should_stop=lambda: False,
        )

    error = captured.value
    assert error.reason_code == "copy_failed"
    assert error.details["original_error"] == "OSError: injected second commit failure"
    cleanup_failures = error.details["cleanup_failures"]
    recovery_paths = error.details["recovery_paths"]
    committed_path = workspace / "uploads" / "first.txt"
    assert committed_path.is_file()
    assert cleanup_failures == [
        {
            "path": str(committed_path),
            "error": "PermissionError: injected committed-file archive failure",
        }
    ]
    assert len(recovery_paths) == 1
    assert Path(recovery_paths[0]).is_file()
    assert archive_calls == 2
    assert not list((workspace / "uploads" / ".staging").glob("*.part"))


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


def test_attachment_busy_action_cancels_real_thread_and_stale_result_never_inserts() -> None:
    script = r'''
import threading
import time
from pathlib import Path

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication, QFileDialog

from lumina_lite.config.models import AgentSection, AppConfig
from lumina_lite.desktop import attachments
from lumina_lite.desktop.i18n import translator
from lumina_lite.desktop.qml_conversation_bridge import QmlConversationBridge
from lumina_lite.desktop.task_runner import DesktopTaskRunner
from lumina_lite.shutdown import ShutdownDeadline


class Runtime:
    config = AppConfig(
        agent=AgentSection(
            mode="agent",
            workspace_root=Path.cwd() / ".tmp-attachment-cancel",
        )
    )

    def recent_history(self, _limit, *, before=None):
        del before
        return []

    def history_dates(self):
        return []

    def history_for_date(self, _day, *, limit, before=None):
        del limit, before
        return {"items": [], "next_before": "", "has_more": False}

    def cancel_audio(self):
        return None

    def cancel_stt(self):
        return None

    def return_avatar_idle(self):
        return None


class System:
    i18n = translator("zh-CN")

    def __init__(self):
        self.toasts = []

    def show_toast(self, kind, title, message):
        self.toasts.append((kind, title, message))


def wait_until(app, predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


app = QApplication.instance() or QApplication([])
runner = DesktopTaskRunner(lambda error: (_ for _ in ()).throw(AssertionError(error)))
system = System()
bridge = QmlConversationBridge(
    runtime=Runtime(),
    system=system,
    task_runner=runner,
    character_name=lambda: "夜希",
    agent_mode=lambda: True,
)
inserted = []
bridge.composerInsertRequested.connect(inserted.append)
QFileDialog.getOpenFileNames = staticmethod(
    lambda *_args, **_kwargs: (["virtual-large-file.bin"], "")
)

first_started = threading.Event()
def cancellable_copy(_files, *, workspace_root, should_stop):
    del workspace_root
    first_started.set()
    while not should_stop():
        time.sleep(0.005)
    raise attachments.AttachmentStagingCancelled()

attachments.copy_files_to_uploads = cancellable_copy
bridge.attachFiles()
assert first_started.wait(1)
assert bridge.attachmentBusy
assert bridge.cancelAttachmentStaging()
assert bridge.attachmentCancelling
assert wait_until(app, lambda: not bridge.attachmentBusy)
assert inserted == []
assert bridge.statusText == "已取消附件处理"

second_started = threading.Event()
release_second = threading.Event()
def cancellation_ignoring_copy(_files, *, workspace_root, should_stop):
    del workspace_root, should_stop
    second_started.set()
    assert release_second.wait(2)
    return ["uploads/stale.bin"]

attachments.copy_files_to_uploads = cancellation_ignoring_copy
bridge.attachFiles()
assert second_started.wait(1)
assert bridge.cancelAttachmentStaging()
release_second.set()
assert wait_until(app, lambda: not bridge.attachmentBusy)
assert inserted == []
assert bridge.statusText == "已取消附件处理"

third_started = threading.Event()
def cleanup_failing_cancel(_files, *, workspace_root, should_stop):
    third_started.set()
    while not should_stop():
        time.sleep(0.005)
    error = attachments.AttachmentStagingCancelled()
    error.cleanup_failures.append({
        "path": str(workspace_root / "uploads" / ".staging" / "leftover.part"),
        "error": "PermissionError: injected cleanup failure",
    })
    raise error

attachments.copy_files_to_uploads = cleanup_failing_cancel
bridge.attachFiles()
assert third_started.wait(1)
assert bridge.cancelAttachmentStaging()
assert wait_until(app, lambda: not bridge.attachmentBusy)
assert inserted == []
assert system.toasts
assert system.toasts[-1][0] == "error"
assert "附件处理已取消" in system.toasts[-1][2]
assert "leftover.part" in system.toasts[-1][2]
assert "injected cleanup failure" in system.toasts[-1][2]
bridge.request_shutdown()
assert bridge.wait_for_shutdown(
    ShutdownDeadline.after_milliseconds(3_000)
).ok
runner.wait_for_done(3_000)
QThreadPool.globalInstance().waitForDone(3_000)
print("attachment-cancel-chain-ok")
'''
    env = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "QML_DISABLE_DISK_CACHE": "1",
    }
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
    assert "attachment-cancel-chain-ok" in result.stdout


def test_control_window_formats_turn_state_detail_text() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import turn_state_detail_text

    tr = translator("zh-CN")
    role_turn = {
        "route": "conversation",
        "dialogue_act": "respond",
        "user_need": "comfort",
        "response_mode": "comfort",
        "affect": "sad",
    }
    context_pack = {
        "phase": "chat",
        "request_purpose": "conversation_turn",
        "user_message_chars": 14,
        "section_lengths": {
            "companion_state": 32,
            "recent_turns": 0,
        },
        "section_present": {
            "companion_state": True,
            "recent_turns": False,
        },
        "previews": {
            "companion_state": "角色与关系状态",
        },
    }

    text = turn_state_detail_text(role_turn, context_pack, tr)

    assert "角色回合决定" in text
    assert "路由: conversation" in text
    assert "用户需要: comfort" in text
    assert "回应方式: comfort" in text
    assert "进入模型的上下文" in text
    assert "用户输入长度：14 字" in text
    assert "- companion_state: 有, 32 字" in text
    assert "- recent_turns: 无, 0 字" in text
    assert "角色与关系状态" in text
    assert turn_state_detail_text({}, {}, tr) == (
        "本次启动后还没有可查看的回合状态。这里不会回放上次运行的状态；"
        "发送一条新消息后即可查看。"
    )


def test_control_window_formats_turn_state_history_newest_first_and_limited() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.presentation import turn_state_history_detail_text

    tr = translator("zh-CN")
    history = [
        {
            "user_message": f"第 {index} 轮用户消息",
            "assistant_message": f"第 {index} 轮回复",
            "role_turn": {
                "route": "conversation",
                "dialogue_act": "respond",
                "user_need": "discussion" if index % 2 else "comfort",
                "response_mode": "explore" if index % 2 else "comfort",
                "affect": "thinking" if index % 2 else "sad",
            },
            "context_packs": [
                {
                    "phase": "chat",
                    "request_purpose": "conversation_turn",
                    "user_message_chars": index,
                    "section_lengths": {"companion_state": index},
                    "section_present": {"companion_state": True},
                }
            ],
        }
        for index in range(1, 10)
    ]

    text = turn_state_history_detail_text(history, tr, limit=3)

    assert text.index("回合 9") < text.index("回合 8") < text.index("回合 7")
    assert "第 9 轮用户消息" in text
    assert "第 8 轮回复" in text
    assert "回应方式: explore" in text
    assert "回应方式: comfort" in text
    assert "回合 6" not in text
    assert turn_state_history_detail_text([], tr) == (
        "本次启动后还没有可查看的回合状态。这里不会回放上次运行的状态；"
        "发送一条新消息后即可查看。"
    )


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

    oversized_text = config_recovery_notice_text(
        {
            "reason": "config_too_large",
            "source_path": "config/lumina-lite.toml",
            "invalid_fields": [],
        },
        translator("zh-CN"),
    )
    assert "配置文件超过安全大小上限" in oversized_text
    assert "当前已使用默认配置继续启动" in oversized_text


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
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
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

        def read(self, _size: int = -1) -> bytes:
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
        endpoint="https://example.test/v1/chat/completions",
        model="test-model",
        api_key="sk_test",
    )

    provider.start()
    reply = provider.generate_reply(
        CompanionContext(
            user_id="tester",
            user_name="Tester",
            avatar_id="default",
            session_id="test",
        ),
        _pack("记住我喜欢中文"),
    )

    payload = captured["body"]
    assert reply == "hello from model"
    assert captured["url"] == "https://example.test/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer sk_test"
    assert "test-model" in payload
    assert "记住我喜欢中文" in payload


@pytest.mark.parametrize(
    "response_body",
    [
        '{"choices":[],"choices":[{"message":{"content":"unsafe"}}]}',
        '{"choices":[{"message":{"content":"unsafe"}}],"usage":NaN}',
        (
            '{"choices":[{"message":{"content":"unsafe"}}],"nested":'
            + "[" * 65
            + "0"
            + "]" * 65
            + "}"
        ),
    ],
)
def test_openai_compatible_provider_rejects_ambiguous_response_json(
    monkeypatch: pytest.MonkeyPatch,
    response_body: str,
) -> None:
    from lumina_lite.providers.types import ProviderRequestError

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            del exc_type, exc, traceback
            return False

        def read(self, _size: int = -1) -> bytes:
            return response_body.encode("utf-8")

        def close(self) -> None:
            return None

    monkeypatch.setattr(
        "lumina_lite.providers.llm.openai_compatible.urlopen",
        lambda request, timeout: FakeResponse(),
    )
    provider = OpenAICompatibleLLMProvider(
        connection_id="test-strict-json",
        endpoint="https://example.test/v1/chat/completions",
        model="test-model",
    )

    provider.start()
    with pytest.raises(ProviderRequestError) as captured:
        provider.generate_reply(
            CompanionContext(
                user_id="tester",
                user_name="Tester",
                avatar_id="default",
                session_id="test",
            ),
            _pack("hello"),
        )

    assert captured.value.kind == "invalid_response"


def test_openai_compatible_conversation_turn_requests_json_object(monkeypatch) -> None:
    from lumina_lite.companion.context_pack import ContextPack

    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self, _size: int = -1) -> bytes:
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
            avatar_id="default",
            session_id="test",
        ),
        ContextPack(user_message="聊聊", request_purpose="conversation_turn"),
    )

    payload = json.loads(captured["body"])
    assert payload["response_format"] == {"type": "json_object"}


def test_fresh_desktop_config_exposes_chat_as_not_configured(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
    )
    provider_registry = ProviderRegistry(config, environment={})

    status = provider_registry.capability_status()["llm"]
    assert status["provider"] == "unavailable"
    assert status["configured_provider"] == ""
    assert status["available"] is False
    assert status["reason_code"] == "not_configured"
    assert provider_registry.chat_connection.profile_id == ""
    assert provider_registry.chat_connection.endpoint == ""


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
                    avatar_id="default",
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

        def read(self, _size: int = -1) -> bytes:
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
            avatar_id="yexi",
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
        agent=AgentSection(
            workspace_root=tmp_path / "agent-workspace",
            command_timeout_seconds=45,
        ),
    )

    config_path = tmp_path / "lumina-lite.toml"
    service = ConfigService(config=config, path=config_path)
    service.update(
        {
            "app": {"language": "en-US"},
            "desktop": {"background_image": "D:/wallpaper.png"},
            "companion": {
                "avatar_id": "yexi",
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
    assert loaded.companion.avatar_id == "yexi"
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
    assert loaded.companion.avatar_id == DEFAULT_CONFIG["companion"]["avatar_id"]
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
    assert loaded.companion.avatar_id == "yexi"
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
    assert loaded.companion.avatar_id == "yexi"
    assert loaded.companion.system_prompt == DEFAULT_CONFIG["companion"]["system_prompt"]
    assert loaded.companion.system_prompt == ""


def test_packaging_uses_local_webrtcvad_wheels_hook() -> None:
    spec_text = Path("lumina_lite/packaging/lumina_lite.spec").read_text(encoding="utf-8")
    hook_text = Path("lumina_lite/packaging/hooks/hook-webrtcvad.py").read_text(encoding="utf-8")

    assert 'packaging" / "hooks' in spec_text
    assert "console=True" in spec_text
    assert 'hide_console="hide-early"' in spec_text
    assert "console=False" not in spec_text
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
        companion=CompanionSection(avatar_id="yexi", user_name="Keep Me"),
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
    assert loaded.companion.avatar_id == "yexi"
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
    manifest = load_avatar_manifest(package_asset_path("avatars", "default", "avatar.json"))
    director = AvatarDirector(events, sprite_player=SpritePlayer(manifest))

    director.set_state("speaking")

    event = seen[-1]
    assert event.type is EventType.AVATAR_MOTION_REQUESTED
    assert event.payload["motion"] == "idle"
    assert event.payload["requested_motion"] == "speaking"
    assert event.payload["resolved_from_fallback"] is True
    assert event.payload["display_name"] == "Lumina"
    assert "frame_path" in event.payload
    assert "frame_paths" in event.payload
    assert event.payload["fps"] == 8
    assert event.payload["duration_ms"] == 0
    assert event.payload["frame_duration_ms"] == 0
    assert event.payload["anchor"] == {"x": 0.5, "y": 1.0, "space": "frame"}


def test_runtime_uses_manifest_motion_for_role_affect(tmp_path: Path) -> None:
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
    yexi = load_avatar_manifest(package_asset_path("avatars", "yexi", "avatar.json"))
    providers = ProviderRegistry(config)
    providers.llm = TurnEnvelopeLLMProvider(
        {"route": "conversation"},
        chat_reply="我在。",
        chat_affect="sad",
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=MemoryService(
                store=MarkdownMemoryStore(config.memory.path),
                event_bus=events,
                recent_turn_limit=20,
            ),
            providers=providers,
        ),
        avatar_director=AvatarDirector(events, sprite_player=SpritePlayer(yexi)),
    )

    runtime.submit_user_text("我今天有点难受。")

    assert any(event.get("motion") == "sad" for event in avatar_events)


def test_avatar_registry_lists_and_resolves_character_manifests(tmp_path: Path) -> None:
    for avatar_id, display_name in (("default", "Default"), ("yexi", "夜希")):
        character_dir = tmp_path / avatar_id
        character_dir.mkdir()
        (character_dir / "avatar.json").write_text(
            f"""{{
  "avatar_id": "{avatar_id}",
  "display_name": "{display_name}",
  "default_motion": "idle",
      "motions": {{"idle": {{"path": "idle", "fps": 8, "loop": true}}}}
}}""",
            encoding="utf-8",
        )
        idle_dir = character_dir / "idle"
        idle_dir.mkdir()
        _write_test_png(idle_dir / "frame_0000.png")

    options = list_avatar_options(tmp_path)

    assert [option.avatar_id for option in options] == ["yexi", "default"]
    assert resolve_registered_avatar("yexi", tmp_path).manifest_path == (
        tmp_path / "yexi" / "avatar.json"
    ).resolve()
    with pytest.raises(AvatarResolutionError, match="missing"):
        resolve_registered_avatar("missing", tmp_path)


def test_avatar_registry_is_the_only_manifest_resolution_boundary(
    tmp_path: Path,
) -> None:
    def create_avatar(root: Path, directory_name: str, manifest_id: str) -> Path:
        avatar_dir = root / directory_name
        avatar_dir.mkdir(parents=True)
        idle_dir = avatar_dir / "idle"
        idle_dir.mkdir()
        _write_test_png(idle_dir / "frame_0000.png")
        (avatar_dir / "avatar.json").write_text(
            f"""{{
  "avatar_id": "{manifest_id}",
  "display_name": "Test",
  "default_motion": "idle",
  "motions": {{"idle": {{"path": "idle", "fps": 8, "loop": true}}}}
}}""",
            encoding="utf-8",
        )
        return avatar_dir

    registered = create_avatar(tmp_path, "registered", "registered")
    create_avatar(tmp_path, "mismatched", "different-id")
    outside_root = tmp_path.parent / f"{tmp_path.name}-outside-avatars"
    outside_avatar = create_avatar(outside_root, "outside", "outside")

    assert [item.avatar_id for item in list_avatar_options(tmp_path)] == [
        "registered"
    ]
    assert resolve_registered_avatar(
        "registered",
        tmp_path,
    ).manifest_path == (
        registered / "avatar.json"
    ).resolve()
    for invalid_id in (
        "mismatched",
        "../outside",
        "nested/avatar",
        r"nested\avatar",
        str(outside_avatar.resolve()),
    ):
        with pytest.raises(AvatarResolutionError):
            resolve_registered_avatar(invalid_id, tmp_path)


def test_avatar_registry_rejects_symlink_escape(
    tmp_path: Path,
) -> None:
    outside_root = tmp_path.parent / f"{tmp_path.name}-outside-symlink"
    outside_avatar = outside_root / "escaped"
    (outside_avatar / "idle").mkdir(parents=True)
    _write_test_png(outside_avatar / "idle" / "frame_0000.png")
    (outside_avatar / "avatar.json").write_text(
        """{
  "avatar_id": "escaped",
  "display_name": "Escaped",
  "default_motion": "idle",
  "motions": {"idle": {"path": "idle", "fps": 8, "loop": true}}
}""",
        encoding="utf-8",
    )
    try:
        (tmp_path / "escaped").symlink_to(
            outside_avatar,
            target_is_directory=True,
        )
    except OSError as exc:
        pytest.skip(f"Directory symlinks are unavailable on this platform: {exc}")

    assert list_avatar_options(tmp_path) == []
    with pytest.raises(AvatarResolutionError):
        resolve_registered_avatar("escaped", tmp_path)


@pytest.mark.parametrize(
    ("fixture_name", "field"),
    [
        ("fps_fraction.json", "motions.idle.fps"),
        ("loop_string.json", "motions.idle.loop"),
        ("anchor_nonfinite.json", "non-finite JSON number"),
        ("empty_identity_and_path.json", "avatar_id"),
        ("anchor_out_of_range.json", "motions.idle.anchor.x"),
    ],
)
def test_avatar_manifest_rejects_malformed_fields_with_readable_errors(
    fixture_name: str,
    field: str,
) -> None:
    from lumina_lite.avatar.manifest import load_avatar_manifest

    fixture = (
        Path(__file__).resolve().parent
        / "fixtures"
        / "avatar_manifests"
        / fixture_name
    )

    with pytest.raises(ValueError) as captured:
        load_avatar_manifest(fixture)

    assert str(fixture) in str(captured.value)
    assert field in str(captured.value)


def test_avatar_manifest_rejects_a_real_file_over_the_size_limit(
    tmp_path: Path,
) -> None:
    from lumina_lite.avatar.manifest import (
        MAX_AVATAR_MANIFEST_BYTES,
        load_avatar_manifest,
    )

    manifest_path = tmp_path / "avatar.json"
    manifest_path.write_bytes(b" " * (MAX_AVATAR_MANIFEST_BYTES + 1))

    with pytest.raises(ValueError, match="exceeds.*byte limit") as captured:
        load_avatar_manifest(manifest_path)

    assert str(manifest_path) in str(captured.value)


def test_avatar_registry_skips_malformed_manifests_instead_of_presenting_them(
    tmp_path: Path,
) -> None:
    fixture_root = (
        Path(__file__).resolve().parent / "fixtures" / "avatar_manifests"
    )
    valid_root = tmp_path / "valid"
    valid_root.mkdir()
    (valid_root / "idle").mkdir()
    _write_test_png(valid_root / "idle" / "frame_0000.png")
    (valid_root / "avatar.json").write_text(
        """{
  "avatar_id": "valid",
  "display_name": "Valid",
  "default_motion": "idle",
  "motions": {
    "idle": {"path": "idle", "fps": 8, "loop": true}
  }
}""",
        encoding="utf-8",
    )
    for fixture in fixture_root.glob("*.json"):
        target = tmp_path / fixture.stem
        target.mkdir()
        (target / "avatar.json").write_text(
            fixture.read_text(encoding="utf-8"),
            encoding="utf-8",
        )

    options = list_avatar_options(tmp_path)

    assert [(item.avatar_id, item.display_name) for item in options] == [
        ("valid", "Valid")
    ]


def test_avatar_registry_rejects_an_unrenderable_default_motion_graph(
    tmp_path: Path,
) -> None:
    avatar_dir = tmp_path / "broken"
    (avatar_dir / "idle").mkdir(parents=True)
    (avatar_dir / "wave").mkdir()
    _write_test_png(avatar_dir / "wave" / "frame_0000.png")
    (avatar_dir / "avatar.json").write_text(
        """{
  "avatar_id": "broken",
  "display_name": "Broken",
  "default_motion": "idle",
  "motions": {
    "idle": {"path": "idle", "fallback": "idle"},
    "wave": {"path": "wave", "fallback": "idle"}
  }
}""",
        encoding="utf-8",
    )

    with pytest.raises(
        AvatarResolutionError,
        match="no renderable frame",
    ):
        resolve_registered_avatar("broken", tmp_path)
    assert list_avatar_options(tmp_path) == []


def test_sprite_player_routes_a_broken_motion_cycle_through_the_valid_default_chain(
    tmp_path: Path,
) -> None:
    avatar_dir = tmp_path / "recoverable"
    for motion in ("idle", "ready", "a", "b"):
        (avatar_dir / motion).mkdir(parents=True, exist_ok=True)
    ready_frame = avatar_dir / "ready" / "frame_0000.png"
    _write_test_png(ready_frame)
    (avatar_dir / "avatar.json").write_text(
        """{
  "avatar_id": "recoverable",
  "display_name": "Recoverable",
  "default_motion": "idle",
  "motions": {
    "idle": {"path": "idle", "fallback": "ready"},
    "ready": {"path": "ready", "fallback": "ready"},
    "a": {"path": "a", "fallback": "b"},
    "b": {"path": "b", "fallback": "a"}
  }
}""",
        encoding="utf-8",
    )

    resolution = resolve_registered_avatar("recoverable", tmp_path)
    player = SpritePlayer(resolution.manifest)

    assert player.set_motion("a") == "ready"
    assert player.current_frame_paths() == [ready_frame]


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


def test_default_chat_connection_is_explicitly_unavailable_until_configured(
    tmp_path: Path,
) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        memory=MemorySection(path=tmp_path / "memory"),
        providers=ProvidersSection(stt="none", tts="none"),
    )

    registry = ProviderRegistry(config)

    assert registry.llm.provider_id == "unavailable"
    status = registry.capability_status()["llm"]
    assert status["configured_provider"] == ""
    assert status["available"] is False
    assert registry.chat_connection.available is False
    assert registry.chat_connection.endpoint == ""
    assert registry.chat_connection.model == ""
    assert registry.chat_connection.api_key == ""
    assert registry.chat_connection.reason_code == "not_configured"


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
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.settings_presentation import settings_voice_options
    from lumina_lite.providers.tts import voice_catalog

    edge = voice_catalog.tts_voice_catalog("edge")
    assert [item["value"] for item in edge] == [
        voice.voice_id for voice in voice_catalog.VERIFIED_EDGE_TTS_VOICES
    ]
    assert all("label" not in item for item in edge)

    localized = settings_voice_options(
        {"edge": edge},
        tr=translator("en-US"),
        current_tts="edge",
        configured_voice="zh-CN-XiaomengNeural",
    )["edge"]
    assert localized[0]["value"] == "en-US-JennyNeural"
    assert "Jenny · Female" in localized[0]["label"]
    assert all("女声" not in item["label"] for item in localized)
    assert any(
        item["value"] == "zh-CN-XiaoxiaoNeural"
        for item in localized
    )
    assert localized[-1]["label"] == (
        "zh-CN-XiaomengNeural · current setting"
    )
    zh_localized = settings_voice_options(
        {"edge": edge},
        tr=translator("zh-CN"),
        current_tts="edge",
        configured_voice="",
    )["edge"]
    assert zh_localized[0]["value"] == "zh-CN-XiaoxiaoNeural"
    assert "晓晓 · 女声" in zh_localized[0]["label"]


def test_tts_voice_catalog_preserves_installed_sapi_voice(monkeypatch) -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.settings_presentation import settings_voice_options
    from lumina_lite.providers.tts import voice_catalog

    monkeypatch.setattr(voice_catalog, "list_sapi_voices", lambda: ["Voice A", "Voice B"])
    sapi = voice_catalog.tts_voice_catalog("sapi")
    assert [item["value"] for item in sapi] == ["", "Voice A", "Voice B"]
    assert all("label" not in item for item in sapi)
    assert settings_voice_options(
        {"sapi": sapi},
        tr=translator("en-US"),
        current_tts="sapi",
        configured_voice="Voice B",
    )["sapi"][0]["label"] == "System default voice"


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


def test_provider_registry_exposes_unavailable_provider_when_chat_profile_is_unknown(tmp_path: Path) -> None:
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

    assert status["llm"]["provider"] == "unavailable"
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
def test_real_runtime_turn_is_persisted_and_rendered_by_qml(
    tmp_path: Path,
) -> None:
    script = r'''
import json
import os
import time
from pathlib import Path

from PySide6.QtCore import QObject, QRect, QThreadPool
from PySide6.QtWidgets import QApplication

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.companion.runtime_service_graph import RuntimeServiceGraph
from lumina_lite.config.models import (
    AgentSection,
    AiSection,
    AppConfig,
    AppSection,
    CompanionSection,
    DesktopSection,
    MemorySection,
    ProvidersSection,
)
from lumina_lite.config.service import ConfigService
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.control_window_state import ControlWindowStateStore
from lumina_lite.desktop.qml_window import (
    QmlControlWindow,
    constrain_window_geometry,
)
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry
from lumina_lite.shutdown import ShutdownDeadline


def wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def visual_descendants(item):
    descendants = []
    for child in item.childItems():
        descendants.append(child)
        descendants.extend(visual_descendants(child))
    return descendants


root = Path(os.environ["LUMINA_REAL_CHAT_CHAIN_ROOT"]).resolve()
config = AppConfig(
    app=AppSection(data_dir=root, setup_completed=True),
    desktop=DesktopSection(
        start_avatar_window=False,
        start_control_window=True,
    ),
    companion=CompanionSection(user_name="Tester"),
    memory=MemorySection(path=root / "memory"),
    ai=AiSection(chat_profile_id="builtin:echo"),
    providers=ProvidersSection(stt="none", tts="none"),
    agent=AgentSection(mode="chat", workspace_root=root),
)
events = EventBus()
memory = MemoryService(
    store=MarkdownMemoryStore(config.memory.path),
    event_bus=events,
    recent_turn_limit=20,
)
runtime = CompanionRuntime(
    config_service=ConfigService.in_memory(config),
    event_bus=events,
    service_graph=RuntimeServiceGraph.create(
        config=config,
        events=events,
        memory=memory,
        providers=ProviderRegistry(config),
    ),
    avatar_director=AvatarDirector(events),
)
app = QApplication.instance() or QApplication([])
playback = AvatarPlaybackController(display_name="夜希")
surface = QmlControlWindow(runtime=runtime, playback=playback)
restored_surface = None
restored_playback = None
events.subscribe(surface.post_event)
surface.show()

try:
    message = "请走完整的真实聊天链路"
    expected_reply = f"Tester，我已经收到：{message}"
    assert surface.bridge.conversation.sendMessage(message)
    assert wait_until(
        lambda: (
            not surface.bridge.conversation.turnRunning
            and len(surface.bridge.conversation.messages) == 2
        )
    ), surface.bridge.conversation.messages

    bridge_messages = surface.bridge.conversation.messages
    assert [item["role"] for item in bridge_messages] == ["user", "assistant"]
    assert bridge_messages[0]["content"] == message
    assert bridge_messages[1]["content"] == expected_reply

    history_files = list((config.memory.path / "history").glob("*.jsonl"))
    assert len(history_files) == 1
    persisted_records = [
        json.loads(line)
        for line in history_files[0].read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(persisted_records) == 1
    persisted_turn = persisted_records[0]
    assert persisted_turn["status"] == "completed"
    assert persisted_turn["user_message"] == message
    assert persisted_turn["assistant_message"] == expected_reply
    recent_turn = runtime.recent_history(1)[0]
    assert recent_turn["status"] == "completed"
    assert recent_turn["user_message"] == message
    assert recent_turn["assistant_message"] == expected_reply

    message_list = surface.engine.rootObjects()[0].findChild(
        QObject,
        "messageList",
    )
    assert message_list is not None
    assert wait_until(lambda: message_list.property("count") == 2)

    def rendered_bodies():
        return [
            str(item.property("text"))
            for item in visual_descendants(message_list)
            if item.objectName() == "chatMessageBody"
        ]

    assert wait_until(
        lambda: any(expected_reply in body for body in rendered_bodies())
    ), rendered_bodies()

    surface.window.setGeometry(QRect(72, 64, 960, 680))
    app.processEvents()
    surface._handle_window_state_changed(surface.window)
    surface._flush_window_state()
    saved_window_state = ControlWindowStateStore(
        root / "control_window_state.json"
    ).load()
    assert saved_window_state is not None
    actual_geometry = surface.window.geometry()
    assert (
        saved_window_state.x,
        saved_window_state.y,
        saved_window_state.width,
        saved_window_state.height,
    ) == (
        actual_geometry.x(),
        actual_geometry.y(),
        actual_geometry.width(),
        actual_geometry.height(),
    )

    restored_playback = AvatarPlaybackController(display_name="夜希")
    restored_surface = QmlControlWindow(
        runtime=runtime,
        playback=restored_playback,
    )
    available = restored_surface.window.screen().availableGeometry()
    assert restored_surface.window.geometry() == constrain_window_geometry(
        actual_geometry,
        available,
    )
finally:
    if restored_surface is not None:
        restored_surface.request_shutdown()
    if restored_playback is not None:
        restored_playback.stop()
    playback.stop()
    surface.request_shutdown()
    runtime.request_shutdown()
    deadline = ShutdownDeadline.after_milliseconds(5_000)
    if restored_surface is not None:
        assert restored_surface.wait_for_shutdown(deadline).ok
    assert surface.wait_for_shutdown(deadline).ok
    assert runtime.wait_for_shutdown(deadline).ok
    assert QThreadPool.globalInstance().waitForDone(3_000)

print("real-runtime-qml-chat-chain-ok")
'''
    env = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "QML_DISABLE_DISK_CACHE": "1",
        "LUMINA_REAL_CHAT_CHAIN_ROOT": str(tmp_path),
    }
    result = subprocess.run(
        [sys.executable, "-"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "real-runtime-qml-chat-chain-ok" in result.stdout


def test_desktop_conversation_and_memory_layout_remain_usable_on_small_windows(
    tmp_path: Path,
) -> None:
    script = r'''
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import time

from PySide6.QtCore import QObject, QMetaObject, QPoint, QThreadPool, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.companion.events import EventType, RuntimeEvent
from lumina_lite.config.ai_connections import resolve_chat_connection
from lumina_lite.config.connection_fingerprint import chat_connection_fingerprint
from lumina_lite.connection_verification import test_openai_chat_connection
from lumina_lite.config.exceptions import ConfigMutationBlockedError
from lumina_lite.config.models import AiSection, AgentSection, AppConfig, AppSection, CompanionSection
from lumina_lite.desktop import settings_controller
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.qml_window import QmlControlWindow
from lumina_lite.contracts.speech import ModelPreparationStatus
from lumina_lite.shutdown import ShutdownDeadline

settings_controller.list_input_devices = lambda: []
settings_controller.tts_voice_catalog = lambda _provider_id: []

class FakeRuntime:
    def __init__(self):
        self.config = AppConfig(
            app=AppSection(data_dir=Path(os.environ["LUMINA_QML_UI_TEST_ROOT"])),
            companion=CompanionSection(avatar_id="yexi"),
            agent=AgentSection(mode="chat"),
        )
        self.saved_patches = []
        self.saved_axes = []
        self.permission_answers = []
        self.sent_messages = []
        self.config_blocked = False
        self.agent_task_records = {}
        self.agent_history_calls = []
        self.cancelled_task_ids = []
    def recent_history(self, limit, *, before=None): return []
    def history_dates(self): return []
    def history_for_date(self, day, *, limit, before=None): return {"items":[],"next_before":"","has_more":False}
    def memory_snapshot(self): return {}
    def conversation_curation_recovery(self): return {"required":False,"count":0,"reason_codes":[]}
    def memory_items_page(self, **kwargs): return {"items":[],"page":kwargs.get("page",1),"page_size":kwargs.get("page_size",50),"total":0,"has_previous":False,"has_next":False}
    def role_state_snapshot(self):
        return {
            "revision": 0,
            "character_axes": {
                "assertiveness": 0.0, "warmth": 0.0, "playfulness": 0.0,
                "candor": 0.0, "initiative": 0.0,
            },
            "relationship": {"familiarity": 0.0, "trust": 0.0, "friction": 0.0},
            "tendencies": [],
        }
    def set_manual_character_axes(self, values):
        time.sleep(0.1)
        self.saved_axes.append(dict(values))
        return self.role_state_snapshot()
    def capability_snapshot(self): return {"agent":{"engine":"lumina_cli","available":True}}
    def chat_availability_snapshot(self): return {"available":True,"reason_code":""}
    def setup_snapshot(self):
        connection = resolve_chat_connection(self.config.ai)
        fingerprint = chat_connection_fingerprint(connection)
        return {
            "workspace_exists":True,
            "workspace_required":False,
            "chat_provider":{
                "configured":connection.available,
                "available":connection.available,
                "verified":bool(
                    self.config.ai.chat_verification_revision > 0
                    and self.config.ai.chat_verified_fingerprint == fingerprint
                ),
                "verification_revision":self.config.ai.chat_verification_revision,
                "profile_id":connection.profile_id,
                "name":connection.name,
            },
            "execution":{"required":False,"configured":True},
            "tools":{},
        }
    def cancel_audio(self): pass
    def cancel_stt(self): pass
    def return_avatar_idle(self): pass
    def answer_agent_permission(self, question_id, answer):
        self.permission_answers.append((question_id, answer))
        return True
    def active_agent_tasks(self):
        return [
            dict(item)
            for item in self.agent_task_records.values()
            if item.get("status") not in {"completed", "failed", "cancelled", "interrupted"}
        ]
    def agent_task_history(self, *, page=1, page_size=50):
        self.agent_history_calls.append((page, page_size))
        items = [
            dict(item)
            for item in self.agent_task_records.values()
            if item.get("status") in {"completed", "failed", "cancelled", "interrupted"}
        ]
        items.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
        start = (page - 1) * page_size
        page_items = items[start:start + page_size]
        return {
            "items": page_items,
            "page": page,
            "page_size": page_size,
            "total": len(items),
            "has_previous": page > 1,
            "has_next": start + len(page_items) < len(items),
        }
    def cancel_agent_task(self, task_id):
        self.cancelled_task_ids.append(task_id)
        return True
    def retry_agent_task(self, task_id): return bool(task_id)
    def stt_model_preparation_status(self): return ModelPreparationStatus(phase="idle")
    def agent_account_status(self):
        return AgentAccountStatus(cli_id="lumina_cli", phase="not_required")
    def agent_extension_snapshot(self):
        return {"supported":True,"verified":True,"reason":"","items":[]}
    def turn_cancellation_token(self): return 0
    def submit_user_text(self, text, **kwargs): self.sent_messages.append(text)
    def config_mutation_status(self): return {"blocked":self.config_blocked}
    def apply_config_patch(self, patch, *, persist):
        assert persist is True
        if self.config_blocked:
            raise ConfigMutationBlockedError(
                "background_task_active",
                "runtime service is still in use",
            )
        self.saved_patches.append(patch)
        app_patch = patch.get("app", {})
        if "setup_completed" in app_patch:
            self.config = replace(
                self.config,
                app=replace(
                    self.config.app,
                    setup_completed=bool(app_patch["setup_completed"]),
                ),
            )
        agent_patch = patch.get("agent", {})
        if "mode" in agent_patch:
            self.config = replace(self.config, agent=replace(self.config.agent, mode=agent_patch["mode"]))
        ai_patch = patch.get("ai", {})
        if ai_patch:
            self.config = replace(self.config, ai=replace(self.config.ai, **ai_patch))
        return self.config.app.data_dir / "config.toml"
    def clear_config_recovery_status(self): pass

app = QApplication.instance() or QApplication([])
runtime = FakeRuntime()
playback = AvatarPlaybackController(display_name="夜希")
surface = QmlControlWindow(runtime=runtime, playback=playback)

def wait_until(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())

surface.show()
app.processEvents()
available = surface.window.screen().availableGeometry()
assert surface.window.width() <= available.width()
assert surface.window.height() <= available.height()
assert surface.window.minimumWidth() <= available.width()
assert surface.window.minimumHeight() <= available.height()
assert surface.window.rootObject if hasattr(surface.window, "rootObject") else True

surface.bridge.handle_event(RuntimeEvent(EventType.AGENT_CLI_PERMISSION_REQUIRED, {
    "question_id":"permission_keyboard_no",
    "engine":"Codex CLI",
    "tool":"shell",
    "text":"Run a command?",
    "workspace_root":str(runtime.config.agent.workspace_root),
}))
assert wait_until(lambda: bool(surface.bridge.agent.permissionPrompt))
root_object = surface.engine.rootObjects()[0]
permission_dialog = root_object.findChild(QObject, "permissionDialog")
assert permission_dialog is not None
assert wait_until(
    lambda: (permission_dialog.property("prompt") or {}).get("question_id")
    == "permission_keyboard_no"
)
assert wait_until(lambda: permission_dialog.property("activeOptionIndex") == 0)
assert permission_dialog.property("activeOptionText") == "允许一次"
QTest.keyClick(surface.window, Qt.Key_Tab)
assert permission_dialog.property("activeOptionIndex") == 1
assert permission_dialog.property("activeOptionText") == "拒绝"
QTest.keyClick(surface.window, Qt.Key_Escape)
assert wait_until(lambda: not bool(surface.bridge.agent.permissionPrompt))
assert runtime.permission_answers[-1] == ("permission_keyboard_no", "no")

surface.bridge.handle_event(RuntimeEvent(EventType.AGENT_CLI_PERMISSION_REQUIRED, {
    "question_id":"permission_keyboard_yes",
    "engine":"Codex CLI",
    "tool":"shell",
    "text":"Run a command?",
    "workspace_root":str(runtime.config.agent.workspace_root),
}))
assert wait_until(lambda: bool(surface.bridge.agent.permissionPrompt))
root_object = surface.engine.rootObjects()[0]
permission_dialog = root_object.findChild(QObject, "permissionDialog")
assert permission_dialog is not None
assert wait_until(
    lambda: (permission_dialog.property("prompt") or {}).get("question_id")
    == "permission_keyboard_yes"
)
assert wait_until(lambda: permission_dialog.property("activeOptionIndex") == 0)
QTest.keyClick(surface.window, Qt.Key_Return)
assert wait_until(lambda: not bool(surface.bridge.agent.permissionPrompt))
assert runtime.permission_answers[-1] == ("permission_keyboard_yes", "yes")

save_started = time.monotonic()
assert surface.bridge.settings.saveRoleAxes({"warmth":0.2})
assert time.monotonic() - save_started < 0.05
assert surface.bridge.settings.saveRoleAxes({"warmth":0.9})
save_deadline = time.monotonic() + 2
while time.monotonic() < save_deadline and (not runtime.saved_axes or runtime.saved_axes[-1].get("warmth") != 0.9):
    app.processEvents()
    time.sleep(0.01)
assert runtime.saved_axes[-1]["warmth"] == 0.9

turn_id = "turn_ui"
surface.bridge.handle_event(RuntimeEvent(EventType.TURN_STARTED, {"turn_id":turn_id}))
for index in range(6):
    message_id = f"message_{index}"
    surface.bridge.handle_event(RuntimeEvent(EventType.USER_MESSAGE_RECORDED, {"content":f"user {index}","turn_id":turn_id}))
    surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_STARTED, {"message_id":message_id,"turn_id":turn_id}))
    surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_DELTA, {"content":f"answer {index}","message_id":message_id,"turn_id":turn_id}))
assert len(surface.bridge.conversation.messages) == 12
assert surface.bridge.conversation.messages[0]["content"] == "user 0"
assert surface.bridge.conversation.messages[-1]["content"] == "answer 5"
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_STARTED, {"message_id":"message_real","turn_id":turn_id}))
assert surface.bridge.conversation.messages[-1]["state"] == "typing"
assert surface.bridge.conversation.messages[-1]["content"] == ""
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_DELTA, {"content":"真实回复","message_id":"message_real","turn_id":turn_id}))
assert surface.bridge.conversation.messages[-1]["content"] == "真实回复"
assert "state" not in surface.bridge.conversation.messages[-1]
safe_markdown = (
    "**保留加粗** [文档](https://example.test/docs) "
    "![远程大图](https://example.test/huge.png) "
    "![本地图](file:///D:/huge.png) "
    '<img src="https://example.test/raw.png">'
)
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_STARTED, {"message_id":"message_safe_markdown","turn_id":turn_id}))
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_DELTA, {"content":safe_markdown,"message_id":"message_safe_markdown","turn_id":turn_id}))
presented_markdown = surface.bridge.conversation.messages[-1]["content"]
assert presented_markdown == (
    "**保留加粗** [文档](https://example.test/docs) "
    "[远程大图](https://example.test/huge.png) "
    "[本地图](file:///D:/huge.png) "
    "&lt;img src=&quot;https://example.test/raw.png&quot;&gt;"
)
message_list = surface.engine.rootObjects()[0].findChild(QObject, "messageList")
assert message_list is not None
assert wait_until(lambda: message_list.property("count") == len(surface.bridge.conversation.messages))
def visual_descendants(item):
    result = []
    for child in item.childItems():
        result.append(child)
        result.extend(visual_descendants(child))
    return result
def rendered_chat_bodies():
    return [
        str(body.property("text"))
        for body in visual_descendants(message_list)
        if body.objectName() == "chatMessageBody"
    ]
assert wait_until(lambda: any("远程大图" in text for text in rendered_chat_bodies())), rendered_chat_bodies()
rendered_safe_body = next(text for text in rendered_chat_bodies() if "远程大图" in text)
assert "[远程大图](https://example.test/huge.png)" in rendered_safe_body
assert "[本地图](file:///D:/huge.png)" in rendered_safe_body
assert "![" not in rendered_safe_body
assert "raw.png" in rendered_safe_body
phase_start = len(surface.bridge.conversation.messages)
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_STARTED, {"phase":"task_ack","message_id":"message_ack","turn_id":turn_id}))
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_DELTA, {"content":"我去处理一下。","phase":"task_ack","message_id":"message_ack","turn_id":turn_id}))
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_FINISHED, {"content":"我去处理一下。","phase":"task_ack","message_id":"message_ack","turn_id":turn_id}))
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_STARTED, {"phase":"task_result","message_id":"message_result","turn_id":"turn_result"}))
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_DELTA, {"content":"处理好啦。","phase":"task_result","message_id":"message_result","turn_id":"turn_result"}))
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_FINISHED, {"content":"处理好啦。","phase":"task_result","message_id":"message_result","turn_id":"turn_result"}))
assert [message["content"] for message in surface.bridge.conversation.messages[phase_start:]] == ["我去处理一下。", "处理好啦。"]
assert surface.bridge.agent.current_turn_state["assistant_messages"][-1:] == [
    {"phase":"task_ack","content":"我去处理一下。"},
]
assert surface.bridge.agent.current_turn_state["assistant_message"] == "我去处理一下。"
internal_message_count = len(surface.bridge.conversation.messages)
surface.bridge.handle_event(RuntimeEvent(EventType.AGENT_DECISION_MADE, {"source":"chat_model","mode":"task","goal":"测试任务"}))
surface.bridge.handle_event(RuntimeEvent(EventType.AGENT_TASK_PLAN_CREATED, {"goal":"测试任务","steps":[]}))
assert len(surface.bridge.conversation.messages) == internal_message_count
task_started = (datetime.now(timezone.utc) - timedelta(seconds=3)).isoformat()
surface.bridge.handle_event(RuntimeEvent(EventType.AGENT_TASK_STATUS_CHANGED, {
    "task_id":"task_ui","goal":"后台测试任务","status":"reserved","elapsed_seconds":0,
    "created_at":task_started
}))
reserved_task = surface.bridge.agent.activeAgentTasks[0]
assert reserved_task["status_label"] == "正在接收"
assert reserved_task["stage_label"] == "正在安全记录任务"
assert not reserved_task["can_cancel"], reserved_task
surface.bridge.handle_event(RuntimeEvent(EventType.AGENT_TASK_STATUS_CHANGED, {
    "task_id":"task_ui","goal":"后台测试任务","status":"running","phase_code":"running","elapsed_seconds":3,
    "created_at":task_started,"started_at":task_started
}))
surface.bridge.handle_event(RuntimeEvent(EventType.AGENT_TASK_STATUS_CHANGED, {
    "task_id":"task_ui_second","goal":"第二个后台任务","status":"queued","elapsed_seconds":1,
    "created_at":task_started
}))
app.processEvents()
assert not surface.bridge.conversation.turnRunning
assert surface.bridge.agent.activeAgentTasks[0]["goal"] == "后台测试任务"
assert surface.bridge.agent.activeAgentTasks[0]["elapsed_text"] == "0:03"
task_card = surface.engine.rootObjects()[0].findChild(QObject, "agentTaskCard")
assert task_card is not None and task_card.property("visible")
active_task_repeater = surface.engine.rootObjects()[0].findChild(QObject, "activeTaskRepeater")
active_task_cards = [
    item for item in visual_descendants(surface.window.contentItem())
    if item.objectName() == "activeAgentTaskCard"
]
cancel_task_buttons = [
    item for item in visual_descendants(surface.window.contentItem())
    if item.objectName() == "cancelAgentTaskButton"
]
assert active_task_repeater is not None and active_task_repeater.property("count") == 2
assert len(active_task_cards) == 2
assert len(cancel_task_buttons) == 2
assert all(button.property("visible") for button in cancel_task_buttons)
for button in cancel_task_buttons:
    assert QMetaObject.invokeMethod(button, "click")
assert wait_until(
    lambda: set(runtime.cancelled_task_ids) == {"task_ui", "task_ui_second"}
)
cancelled_second = {
    "task_id":"task_ui_second","goal":"第二个后台任务","status":"cancelled","elapsed_seconds":2,
    "created_at":"2026-07-12T00:00:01+00:00"
}
runtime.agent_task_records["task_ui_second"] = cancelled_second
surface.bridge.handle_event(RuntimeEvent(EventType.AGENT_TASK_STATUS_CHANGED, cancelled_second))
completed_first = {
    "task_id":"task_ui","goal":"后台测试任务","status":"completed","phase_code":"completed","elapsed_seconds":4,
    "created_at":"2026-07-12T00:00:00+00:00"
}
runtime.agent_task_records["task_ui"] = completed_first
surface.bridge.handle_event(RuntimeEvent(EventType.AGENT_TASK_STATUS_CHANGED, completed_first))
app.processEvents()
assert surface.bridge.agent.activeAgentTasks == []
recovered_snapshot = {
    "task_id":"task_recovered","goal":"恢复任务","status":"completed",
    "result_summary":"不应覆盖警告","presentation_error":"internal secret",
    "created_at":"2026-07-12T00:00:02+00:00"
}
runtime.agent_task_records["task_recovered"] = recovered_snapshot
surface.bridge.handle_event(RuntimeEvent(EventType.AGENT_TASK_STATUS_CHANGED, recovered_snapshot))
assert wait_until(
    lambda: not surface.bridge.agent.agentTaskHistoryLoading
    and any(
        item["task_id"] == "task_recovered"
        for item in surface.bridge.agent.agentTaskHistory
    )
)
recovered_task = next(
    item for item in surface.bridge.agent.agentTaskHistory
    if item["task_id"] == "task_recovered"
)
assert recovered_task["presentation_warning"]
assert recovered_task["display_summary"] == "执行已结束，但结果回复在退出时中断。实际任务不会重试，请检查会话和授权文件夹。"
assert "presentation_error" not in recovered_task
assert "secret" not in str(recovered_task)
assert not recovered_task["can_cancel"]
for index in range(5):
    runtime.agent_task_records[f"task_history_{index}"] = {
        "task_id":f"task_history_{index}",
        "goal":f"历史任务 {index}",
        "status":"completed",
        "result_summary":"已完成",
        "created_at":f"2026-07-11T00:00:0{index}+00:00",
    }
surface.bridge.agent.refreshAgentTaskHistory()
assert wait_until(lambda: not surface.bridge.agent.agentTaskHistoryLoading)
page_one_ids = [item["task_id"] for item in surface.bridge.agent.agentTaskHistory]
assert len(page_one_ids) == 3
assert surface.bridge.agent.agentTaskHistoryPage == 1
assert surface.bridge.agent.agentTaskHistoryHasNext
assert runtime.agent_history_calls[-1:] == [(1, 3)]
surface.bridge.agent.loadNextAgentTaskHistory()
assert wait_until(
    lambda: not surface.bridge.agent.agentTaskHistoryLoading
    and surface.bridge.agent.agentTaskHistoryPage == 2
)
page_two_ids = [item["task_id"] for item in surface.bridge.agent.agentTaskHistory]
assert len(page_two_ids) == 3
assert set(page_one_ids).isdisjoint(page_two_ids)
assert surface.bridge.agent.agentTaskHistoryPage == 2
assert surface.bridge.agent.agentTaskHistoryHasPrevious
assert runtime.agent_history_calls[-1:] == [(2, 3)]
surface.bridge.agent.loadPreviousAgentTaskHistory()
assert wait_until(
    lambda: not surface.bridge.agent.agentTaskHistoryLoading
    and surface.bridge.agent.agentTaskHistoryPage == 1
)
assert [item["task_id"] for item in surface.bridge.agent.agentTaskHistory] == page_one_ids
surface.bridge.handle_event(RuntimeEvent(EventType.RUNTIME_ERROR, {
    "kind":"agent_task_storage_corrupt",
    "message":"internal secret detail",
    "files":["D:/secret/task.json"],
}))
storage_notice = surface.bridge.conversation.messages[-1]["content"]
assert storage_notice == "部分任务历史损坏，原文件已保留且不会覆盖。损坏的记录暂时不会显示。"
assert "secret" not in storage_notice
assert surface.bridge.system_bridge.toast["message"] == storage_notice
surface.bridge.handle_event(RuntimeEvent(EventType.RUNTIME_ERROR, {
    "kind":"agent_task_persistence",
    "message":"secret retry detail",
    "files":["D:/secret/changed.txt"],
}))
persistence_notice = surface.bridge.conversation.messages[-1]["content"]
assert persistence_notice == "任务状态无法保存，后续处理已停止；文件可能已有变化，请先检查，不要直接重试。"
assert "secret" not in persistence_notice
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_STARTED, {"message_id":"message_failed","turn_id":turn_id}))
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_STARTED, {"phase":"task_result","message_id":"message_background","turn_id":"turn_background"}))
surface.bridge.handle_event(RuntimeEvent(EventType.TURN_FAILED, {"kind":"timeout","turn_id":turn_id}))
assert any(message.get("message_id") == "message_background" and message.get("state") == "typing" for message in surface.bridge.conversation.messages)
assert all(message.get("message_id") != "message_failed" for message in surface.bridge.conversation.messages)
assert surface.bridge.conversation.messages[-1]["role"] == "system"
surface.bridge.handle_event(RuntimeEvent(EventType.ASSISTANT_MESSAGE_INTERRUPTED, {"turn_id":"turn_background"}))
assert all(message.get("state") != "typing" for message in surface.bridge.conversation.messages)
assert not surface.bridge.agent.agentMode
root_object = surface.engine.rootObjects()[0]
mode_button = root_object.findChild(QObject, "modeToggleButton")
assert mode_button is not None
assert mode_button.property("text") == "陪伴模式"
assert QMetaObject.invokeMethod(mode_button, "click")
assert wait_until(lambda: surface.bridge.agent.agentMode and not surface.bridge.configuration.busy)
surface.bridge.handle_event(RuntimeEvent(EventType.CONFIG_CHANGED, {"sections":["agent"]}))
app.processEvents()
assert surface.bridge.agent.agentMode
assert mode_button.property("text") == "任务模式 · 待配置"
remediation_button = root_object.findChild(QObject, "taskModeRemediationButton")
assert remediation_button is not None
assert remediation_button.property("visible")
assert remediation_button.property("text") == "配置模型连接"
assert runtime.saved_patches[-1]["agent"]["mode"] == "agent", runtime.saved_patches[-3:]
assert QMetaObject.invokeMethod(mode_button, "click")
assert wait_until(lambda: not surface.bridge.agent.agentMode and not surface.bridge.configuration.busy)
surface.bridge.handle_event(RuntimeEvent(EventType.CONFIG_CHANGED, {"sections":["agent"]}))
app.processEvents()
assert not surface.bridge.agent.agentMode
assert mode_button.property("text") == "陪伴模式"
assert runtime.saved_patches[-1]["agent"]["mode"] == "chat"

restored = []
surface.bridge.conversation.composerInsertRequested.connect(restored.append)
surface.bridge.handle_event(RuntimeEvent(EventType.TURN_REJECTED, {"message":"请保留这条消息"}))
assert restored == ["请保留这条消息"]
assert surface.bridge.conversation.messages[-1]["role"] == "system"
surface.bridge.handle_event(RuntimeEvent(EventType.TURN_FAILED, {"kind":"timeout","turn_id":turn_id}))
assert "超时" in surface.bridge.conversation.statusText

runtime.config = replace(runtime.config, agent=replace(runtime.config.agent, mode="agent"))
surface.bridge.agent.uiChanged.emit()
assert surface.bridge.agent.agentMode
for name in ("settings", "connections", "memory", "state", "history", "setup"):
    surface.window.setProperty("overlay", name)
    app.processEvents()
    assert not surface.grab().isNull()
    if name == "setup":
        active_loader = surface.engine.rootObjects()[0].findChild(QObject, "overlayLoader")
        assert active_loader is not None
        setup_view = active_loader.property("item")
        assert setup_view is not None
        setup_primary = setup_view.findChild(QObject, "setupPrimaryAction")
        assert setup_primary is not None
        assert QMetaObject.invokeMethod(setup_primary, "click")
        assert QMetaObject.invokeMethod(setup_primary, "click")
        assert wait_until(
            lambda: setup_view.property("step") == 2
            and surface.window.property("setupStep") == 2
        ), (setup_view.property("step"), surface.window.property("setupStep"))
        setup_agent_settings = setup_view.findChild(QObject, "setupOpenAgentSettingsButton")
        assert setup_agent_settings is not None
        assert QMetaObject.invokeMethod(setup_agent_settings, "click")
        assert wait_until(
            lambda: surface.window.property("overlay") == "settings"
            and active_loader.property("item") is not None
            and active_loader.property("item").objectName() == "settingsView"
        ), (surface.window.property("overlay"), surface.window.property("setupStep"))
        linked_settings = active_loader.property("item")
        assert linked_settings is not None
        assert linked_settings.property("tab") == 3
        assert QMetaObject.invokeMethod(surface.engine.rootObjects()[0], "closeOverlay")
        assert wait_until(lambda: surface.window.property("overlay") == "setup")
        setup_view = active_loader.property("item")
        assert setup_view is not None
        assert setup_view.property("step") == 2
        setup_primary = setup_view.findChild(QObject, "setupPrimaryAction")
        assert setup_primary is not None
        assert QMetaObject.invokeMethod(setup_primary, "click")
        assert setup_view.property("step") == 3
        app.processEvents()
        assert not surface.grab().isNull()
    if name == "memory":
        root = surface.engine.rootObjects()[0]
        previous_page = root.findChild(QObject, "memoryPreviousPageButton")
        next_page = root.findChild(QObject, "memoryNextPageButton")
        page_summary = root.findChild(QObject, "memoryPageSummary")
        assert previous_page is not None and next_page is not None
        assert page_summary is not None
        assert not previous_page.property("enabled")
        assert not next_page.property("enabled")
        assert page_summary.property("text") == "第 1 页 · 共 0 条"
        memory_view = root.findChild(QObject, "memoryView")
        new_memory_editor = root.findChild(QObject, "newMemoryEditor")
        discard_dialog = root.findChild(QObject, "discardMemoryChangesDialog")
        assert memory_view is not None and new_memory_editor is not None
        assert discard_dialog is not None
        new_memory_editor.setProperty("text", "尚未保存的记忆草稿")
        app.processEvents()
        assert not memory_view.property("closeAllowed")
        assert QMetaObject.invokeMethod(memory_view, "requestClose")
        assert wait_until(lambda: discard_dialog.property("visible"))
        assert surface.window.property("overlay") == "memory"
        assert QMetaObject.invokeMethod(discard_dialog, "reject")
        new_memory_editor.setProperty("text", "")
        app.processEvents()
        assert memory_view.property("closeAllowed")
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
        settings_pages = root.findChild(QObject, "settingsPages")
        settings_footer = root.findChild(QObject, "settingsFooter")
        assert settings_pages is not None and settings_footer is not None
        assert settings_pages.property("y") + settings_pages.property("height") <= settings_footer.property("y")
        permission_combo = root.findChild(QObject, "agentPermissionField")
        permission_detail = root.findChild(QObject, "agentPermissionDetail")
        recent_limit_field = settings_view.findChild(QObject, "recentLimitField")
        assert permission_combo is not None
        assert permission_detail is not None
        assert recent_limit_field is not None
        assert "AppContainer 读取权限" in permission_detail.property("text")
        permission_combo.setProperty("currentIndex", 1)
        app.processEvents()
        assert "确认后才授予本次任务工作区写权限" in permission_detail.property("text")
        permission_combo.setProperty("currentIndex", 2)
        app.processEvents()
        assert "复用已保存的最小工作区权限" in permission_detail.property("text")
        settings_view.setProperty("dirty", True)
        saved_before = len(runtime.saved_patches)
        recent_limit_field.setProperty("text", "")
        assert QMetaObject.invokeMethod(settings_view, "persist")
        assert len(runtime.saved_patches) == saved_before
        assert settings_view.property("dirty")
        assert "近期回合数量必须是" in recent_limit_field.property("errorText")
        runtime.config_blocked = True
        recent_limit_field.setProperty("text", "51")
        assert QMetaObject.invokeMethod(settings_view, "persist")
        assert wait_until(lambda: surface.bridge.configuration.deferred)
        assert len(runtime.saved_patches) == saved_before
        assert settings_view.property("statusText") == "等待当前任务结束"
        runtime.config_blocked = False
        assert wait_until(
            lambda: len(runtime.saved_patches) == saved_before + 1
            and not surface.bridge.configuration.busy
            and not surface.bridge.configuration.deferred
        )
        assert settings_view.property("statusText") == ""
        assert runtime.saved_patches[-1]["agent"]["mode"] == "agent"
        assert runtime.saved_patches[-1]["agent"]["permission_mode"] == "auto"
        assert runtime.saved_patches[-1]["memory"]["recent_turn_limit"] == 51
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
        assert chat_combo.property("currentValue") == "", (
            chat_combo.property("currentValue"), chat_combo.property("displayText"),
            chat_combo.property("currentIndex"), connections_view.property("routingChatProfileId")
        )
        assert chat_combo.property("displayText") == "未选择", chat_combo.property("displayText")
        assert cli_combo.property("currentValue") == "lumina_cli", (cli_combo.property("currentValue"), cli_combo.property("displayText"))
        assert cli_combo.property("displayText") == "Lumina CLI", cli_combo.property("displayText")
        assert cli_combo.property("optionLabels").toVariant() == ["Lumina CLI", "Claude Code", "Codex CLI", "Grok Build"]
        assert chat_combo.property("optionLabels").toVariant()[:2] == ["未选择", "Echo（本地测试）"]
        assert auth_combo.property("currentValue") == "api", (
            auth_combo.property("currentValue"), auth_combo.property("displayText"),
            auth_combo.property("currentIndex"), connections_view.property("routingAuthMode"),
            connections_view.property("authChoices").toVariant()
        )
        assert cli_status.property("text") == "Lumina CLI · 内置可用", cli_status.property("text")
        saved_before = len(runtime.saved_patches)
        assert QMetaObject.invokeMethod(connections_view, "saveRouting")
        assert wait_until(lambda: len(runtime.saved_patches) == saved_before + 1 and not surface.bridge.configuration.busy)
        assert runtime.saved_patches[-1]["agent"]["cli_id"] == "lumina_cli"
        assert runtime.saved_patches[-1]["ai"]["chat_profile_id"] == ""

surface.window.setProperty("overlay", "")
assert wait_until(lambda: surface.window.property("overlay") == "")
composer_for_focus = surface.engine.rootObjects()[0].findChild(
    QObject,
    "messageComposer",
)
assert composer_for_focus is not None
assert QMetaObject.invokeMethod(composer_for_focus, "forceActiveFocus")
app.processEvents()
assert composer_for_focus.property("activeFocus")
surface.window.setProperty("overlay", "setup")
app.processEvents()
overlay_loader = surface.engine.rootObjects()[0].findChild(QObject, "overlayLoader")
assert overlay_loader is not None
setup_view = overlay_loader.property("item")
assert setup_view is not None
assert setup_view.property("step") == 3
assert setup_view.setProperty("step", 4)
assert setup_view.property("step") == 4, setup_view.property("step")
assert QMetaObject.invokeMethod(setup_view, "refresh")
app.processEvents()
setup_action = setup_view.findChild(QObject, "setupPrimaryAction")
assert setup_action is not None
assert setup_action.property("text") == "稍后处理并关闭向导", (
    setup_action.property("text"),
    setup_view.property("snapshot"),
)
saved_before = len(runtime.saved_patches)
assert QMetaObject.invokeMethod(setup_action, "click")
assert wait_until(
    lambda: len(runtime.saved_patches) == saved_before + 1
    and runtime.config.app.setup_completed
    and not surface.bridge.configuration.busy
)
assert runtime.saved_patches[-1]["app"]["setup_completed"] is True
assert not surface.bridge.setup.required
assert wait_until(lambda: surface.window.property("overlay") == "")
assert wait_until(lambda: bool(composer_for_focus.property("activeFocus")))

surface.window.setProperty("settingsTab", 0)
surface.window.setProperty("overlay", "settings")
assert wait_until(
    lambda: overlay_loader.property("item") is not None
    and overlay_loader.property("item").objectName() == "settingsView"
)
settings_view = overlay_loader.property("item")
setup_attention = settings_view.findChild(QObject, "setupAttentionCard")
setup_attention_detail = settings_view.findChild(QObject, "setupAttentionDetail")
assert setup_attention is not None and setup_attention.property("visible")
assert setup_attention_detail is not None
assert (
    "聊天连接尚未配置，文本聊天当前不可用"
    in setup_attention_detail.property("text")
)
settings_view.setProperty("tab", 3)
surface.window.setProperty("overlayStack", ["connections"])
composer = surface.engine.rootObjects()[0].findChild(QObject, "messageComposer")
assert composer is not None
composer.setProperty("text", "切换语言后仍要发送")
composer.setProperty("cursorPosition", 5)
old_window = surface.window
runtime.config = replace(
    runtime.config,
    app=replace(runtime.config.app, language="en-US"),
)
surface.bridge.system_bridge.handle_config_changed({"app"})
assert surface.window is old_window
assert surface.window.property("overlay") == "settings"
restored_stack = surface.window.property("overlayStack")
if hasattr(restored_stack, "toVariant"):
    restored_stack = restored_stack.toVariant()
assert restored_stack == ["connections"]
new_loader = surface.engine.rootObjects()[0].findChild(QObject, "overlayLoader")
assert new_loader is not None
assert wait_until(
    lambda: new_loader.property("item") is not None
    and new_loader.property("item").objectName() == "settingsView"
    and new_loader.property("item").property("tab") == 3
)
composer = surface.engine.rootObjects()[0].findChild(QObject, "messageComposer")
assert composer is not None
assert composer.property("text") == "切换语言后仍要发送"
assert composer.property("cursorPosition") == 5
surface.window.setProperty("overlay", "")
send_button = surface.engine.rootObjects()[0].findChild(QObject, "sendMessageButton")
assert send_button is not None
assert wait_until(lambda: bool(send_button.property("enabled")))
assert QMetaObject.invokeMethod(send_button, "click")
assert wait_until(lambda: runtime.sent_messages == ["切换语言后仍要发送"])
assert composer.property("text") == ""
assert wait_until(lambda: not surface.bridge.conversation.turnRunning)
message_limit = surface.bridge.conversation.messageCharacterLimit
composer.setProperty("text", "x" * (message_limit + 500))
app.processEvents()
assert composer.property("characterCount") == message_limit + 1
assert len(composer.property("text")) == message_limit + 1
character_counter = surface.engine.rootObjects()[0].findChild(
    QObject,
    "messageCharacterCounter",
)
assert character_counter is not None and character_counter.property("visible")
assert character_counter.property("text") == f"{message_limit + 1} / {message_limit}"
assert not send_button.property("enabled")
assert not surface.bridge.conversation.sendMessage(composer.property("text"))
assert runtime.sent_messages == ["切换语言后仍要发送"]
assert surface.bridge.system_bridge.toast["message"] == (
    f"Messages cannot exceed {message_limit} characters. "
    "Shorten this message before sending."
)
assert len(composer.property("text")) == message_limit + 1
composer.setProperty("text", "")
runtime.config = replace(
    runtime.config,
    ai=AiSection(chat_profile_id="builtin:echo"),
)
verified_connection = resolve_chat_connection(runtime.config.ai)
verified_fingerprint = chat_connection_fingerprint(verified_connection)
connection_results = []
surface.bridge.connections.connectionTestFinished.connect(
    lambda ok, message: connection_results.append((ok, message))
)
surface.bridge.connections._begin_connection_test()
surface.bridge.connections._finish_connection_test(
    test_openai_chat_connection(connection=verified_connection),
    verification_fingerprint=verified_fingerprint,
)
assert wait_until(
    lambda: runtime.config.ai.chat_verification_revision == 1
    and not surface.bridge.connections.connectionTestBusy
    and not surface.bridge.configuration.busy
)
assert runtime.config.ai.chat_verified_fingerprint == verified_fingerprint
assert connection_results and connection_results[-1][0]
verified_setup = surface.bridge.setup.diagnosticSnapshot()
assert verified_setup["chat"]["configured"]
assert verified_setup["chat"]["verified"]
assert verified_setup["ready"]
runtime.config = replace(
    runtime.config,
    ai=replace(runtime.config.ai, chat_profile_id=""),
)
invalidated_setup = surface.bridge.setup.diagnosticSnapshot()
assert not invalidated_setup["chat"]["verified"]
assert "chat" in invalidated_setup["missing_checks"]
surface.window.setProperty("overlay", "logs")
assert wait_until(
    lambda: surface.engine.rootObjects()[0].findChild(QObject, "diagnosticExportButton")
    is not None
)
export_starts = []
surface.bridge._task_runner.start = (
    lambda token, work, callback, **_options: export_starts.append(token)
)
assert not surface.bridge.system_bridge.exportDiagnosticBundle()
export_button = surface.engine.rootObjects()[0].findChild(QObject, "diagnosticExportButton")
export_dialog = surface.engine.rootObjects()[0].findChild(QObject, "diagnosticExportDialog")
export_detail = surface.engine.rootObjects()[0].findChild(QObject, "diagnosticExportDetail")
assert export_button is not None and export_dialog is not None and export_detail is not None
assert QMetaObject.invokeMethod(export_button, "click")
assert wait_until(lambda: bool(export_dialog.property("visible")))
assert export_starts == []
assert "conversation history" in export_detail.property("text")
assert "memory role data and items" in export_detail.property("text")
assert "authoritative state of Agent tasks" in export_detail.property("text")
assert "omissions.json" in export_detail.property("text")
assert "Review the bundle before sharing it" in export_detail.property("text")
assert QMetaObject.invokeMethod(export_dialog, "accept")
assert export_starts == ["diagnostic-export"]
playback.stop()
surface.request_shutdown()
assert surface.wait_for_shutdown(
    ShutdownDeadline.after_milliseconds(3_000)
).ok
QThreadPool.globalInstance().waitForDone(3000)
print("responsive-qml-desktop-ok")
'''
    fake_lumina_cli_root = tmp_path / "fake-lumina-cli"
    cli_dist = fake_lumina_cli_root / "packages" / "cli" / "dist"
    agent_dist = (
        fake_lumina_cli_root / "packages" / "coding-agent" / "dist"
    )
    cli_dist.mkdir(parents=True)
    agent_dist.mkdir(parents=True)
    (cli_dist / "lumina.exe").write_bytes(b"test executable placeholder")
    (agent_dist / "lumina-agent.exe").write_bytes(
        b"test agent host placeholder"
    )
    (cli_dist / "lumina-sandbox.ps1").write_text(
        "# test sandbox placeholder\n",
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "QML_DISABLE_DISK_CACHE": "1",
        "LUMINA_QML_UI_TEST_ROOT": str(tmp_path),
        "LUMINA_CLI_DEV_ROOT": str(fake_lumina_cli_root),
    }
    result = subprocess.run(
        [sys.executable, "-"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "responsive-qml-desktop-ok" in result.stdout


def test_control_window_uses_one_date_navigable_timeline_beside_avatar() -> None:
    script = r'''
from datetime import datetime, timedelta, timezone
from pathlib import Path
import time
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication
from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.config.models import AppConfig, AppSection, CompanionSection
from lumina_lite.desktop import settings_controller
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.qml_bridge import QmlBridge
from lumina_lite.shutdown import ShutdownDeadline

settings_controller.list_input_devices=lambda: []
settings_controller.tts_voice_catalog=lambda _provider_id: []

class FakeRuntime:
    def __init__(self):
        self.config=AppConfig(app=AppSection(data_dir=Path.cwd()/".tmp-qml-timeline"), companion=CompanionSection(avatar_id="yexi"))
        start=datetime(2026,7,1,tzinfo=timezone.utc)
        self.turns=[{"id":f"turn_{i:02d}","time":(start+timedelta(days=i//5,minutes=i)).isoformat(),"user_message":f"user {i}","assistant_message":f"answer {i}"} for i in range(35)]
    def recent_history(self,limit,*,before=None):
        eligible=[t for t in self.turns if not before or t["time"]<before]
        return eligible[-limit:]
    def history_dates(self): return sorted({t["time"][:10] for t in self.turns},reverse=True)
    def history_for_date(self,day,*,limit,before=None):
        if day=="2026-07-01": time.sleep(.2)
        eligible=[t for t in self.turns if t["time"][:10]==day and (not before or t["time"]<before)]
        items=eligible[-limit:]
        return {"items":items,"next_before":items[0]["time"] if len(eligible)>len(items) else "","has_more":len(eligible)>len(items)}
    def memory_snapshot(self): return {}
    def conversation_curation_recovery(self): return {"required":False,"count":0,"reason_codes":[]}
    def memory_items_page(self,**kwargs): return {"items":[],"page":kwargs.get("page",1),"page_size":kwargs.get("page_size",50),"total":0,"has_previous":False,"has_next":False}
    def agent_task_history(self,*,page=1,page_size=50): return {"items":[],"page":page,"page_size":page_size,"total":0,"has_previous":False,"has_next":False}
    def agent_account_status(self): return AgentAccountStatus(cli_id="lumina_cli",phase="not_required")
    def cancel_audio(self): pass

app=QApplication.instance() or QApplication([])
runtime=FakeRuntime(); playback=AvatarPlaybackController(display_name="夜希"); bridge=QmlBridge(runtime=runtime,playback=playback)
def wait_for(predicate):
    deadline=time.monotonic()+3
    while time.monotonic()<deadline and not predicate():
        app.processEvents(); time.sleep(0.01)
    assert predicate()
wait_for(lambda: len(bridge.conversation.messages)==60)
assert len(bridge.conversation.messages)==60 and bridge.conversation.messages[0]["content"]=="user 5"
assert bridge.conversation.hasEarlierHistory
bridge.conversation.loadEarlierHistory()
wait_for(lambda: len(bridge.conversation.messages)==70)
assert len(bridge.conversation.messages)==70 and bridge.conversation.messages[0]["content"]=="user 0" and not bridge.conversation.hasEarlierHistory
bridge.conversation.refreshHistoryDates(); wait_for(lambda: "2026-07-01" in bridge.conversation.historyDates)
bridge.conversation.showHistoryDate("2026-07-01")
wait_for(lambda: bridge.conversation.viewingHistory)
assert bridge.conversation.viewingHistory and len(bridge.conversation.messages)==10 and "2026-07-01" in bridge.conversation.conversationSubtitle
bridge.conversation.showLatestHistory(); wait_for(lambda: not bridge.conversation.viewingHistory and len(bridge.conversation.messages)==60)
bridge.conversation.showHistoryDate("2026-07-01");bridge.conversation.showHistoryDate("2026-07-02")
wait_for(lambda: "2026-07-02" in bridge.conversation.conversationSubtitle)
time.sleep(.25);app.processEvents()
assert "2026-07-02" in bridge.conversation.conversationSubtitle
playback.stop()
bridge.request_shutdown()
assert bridge.wait_for_shutdown(
    ShutdownDeadline.after_milliseconds(3_000)
).ok
QThreadPool.globalInstance().waitForDone(3000)
print("date-navigable-qml-timeline-ok")
'''
    env={**os.environ,"QT_QPA_PLATFORM":"offscreen"}
    result=subprocess.run([sys.executable,"-c",script],cwd=Path(__file__).resolve().parents[1],env=env,capture_output=True,text=True,timeout=20,check=False)
    assert result.returncode==0,result.stderr
    assert "date-navigable-qml-timeline-ok" in result.stdout


def test_timeline_keeps_latest_cursor_and_rejects_late_earlier_callback() -> None:
    from datetime import datetime, timedelta, timezone

    from lumina_lite.desktop.conversation_timeline import ConversationTimeline
    from lumina_lite.desktop.i18n import translator

    start = datetime(2026, 7, 1, tzinfo=timezone.utc)

    def make_turn(index: int) -> dict[str, object]:
        created = start + timedelta(hours=index)
        return {
            "id": f"turn_{index:02d}",
            "time": created.isoformat(),
            "user_message": f"user {index}",
            "assistant_message": f"answer {index}",
            "status": "completed",
            "failure": {},
        }

    class Runtime:
        def __init__(self) -> None:
            self.turns = [make_turn(index) for index in range(70)]

        def recent_history(self, limit: int, *, before=None):
            eligible = [
                turn
                for turn in self.turns
                if before is None or str(turn["time"]) < before
            ]
            return eligible[-limit:]

        def history_dates(self):
            return sorted({str(turn["time"])[:10] for turn in self.turns})

        def history_for_date(self, day: str, *, limit: int, before=None):
            eligible = [
                turn for turn in self.turns if str(turn["time"]).startswith(day)
                and (before is None or str(turn["time"]) < before)
            ]
            items = eligible[-limit:]
            return {
                "items": items,
                "next_before": (
                    str(items[0]["time"]) if len(eligible) > len(items) else ""
                ),
                "has_more": len(eligible) > len(items),
            }

        def clear_conversation_history(self):
            count = len(self.turns)
            self.turns = []
            return count

    runtime = Runtime()
    tasks: dict[str, tuple[object, object]] = {}

    def start_task(token, work, callback):
        tasks[token] = (work, callback)

    def complete(token: str) -> None:
        work, callback = tasks.pop(token)
        callback(work())

    timeline = ConversationTimeline(
        runtime=runtime,
        translator=lambda: translator("zh-CN"),
        character_name=lambda: "夜希",
        turn_running=lambda: False,
        is_task_running=lambda token: token in tasks,
        start_task=start_task,
        show_toast=lambda *_args: None,
        emit_messages_changed=lambda: None,
        emit_history_changed=lambda: None,
    )
    timeline.load_latest()
    complete(next(token for token in tasks if token.startswith("history-latest:")))
    assert timeline.messages[0]["content"] == "user 40"
    timeline.load_earlier()
    assert "history-earlier" in tasks
    timeline.show_date("2026-07-01")
    complete(next(token for token in tasks if token.startswith("history-date:")))
    assert timeline.viewing_history
    timeline.return_to_latest_for_new_turn()
    runtime.turns.append(make_turn(70))
    timeline.append_message("我", "user 70", "user", turn_id="turn_70")
    timeline.append_message("夜希", "answer 70", "assistant", turn_id="turn_70")
    timeline.reconcile_finished_turn("turn_70")
    complete("history-reconcile")
    assert timeline.messages[0]["content"] == "user 41"

    # This callback was started with the archive-era cursor. It must not prepend
    # into the restored latest view after a new persisted turn changed the page.
    complete("history-earlier")
    assert timeline.messages[0]["content"] == "user 41"

    timeline.load_earlier()
    complete("history-earlier")
    assert timeline.messages[0]["content"] == "user 11"
    assert timeline.messages[-1]["content"] == "answer 70"


def test_date_history_uses_producer_pages_and_loads_at_most_thirty_turns_each_time() -> None:
    from datetime import datetime, timedelta, timezone

    from lumina_lite.desktop.conversation_timeline import ConversationTimeline
    from lumina_lite.desktop.i18n import translator

    start = datetime(2026, 7, 1, tzinfo=timezone.utc)
    turns = [
        {
            "id": f"turn_{index:02d}",
            "time": (start + timedelta(minutes=index)).isoformat(),
            "user_message": f"user {index}",
            "assistant_message": f"answer {index}",
            "status": "completed",
        }
        for index in range(65)
    ]

    class Runtime:
        def __init__(self) -> None:
            self.date_calls: list[tuple[str, int, str | None]] = []

        def recent_history(self, _limit: int, *, before=None):
            del before
            return []

        def history_dates(self):
            return ["2026-07-01"]

        def history_for_date(
            self,
            day: str,
            *,
            limit: int,
            before=None,
        ):
            self.date_calls.append((day, limit, before))
            eligible = [
                turn
                for turn in turns
                if str(turn["time"]).startswith(day)
                and (before is None or str(turn["time"]) < before)
            ]
            items = eligible[-limit:]
            return {
                "items": items,
                "next_before": (
                    str(items[0]["time"]) if len(eligible) > len(items) else ""
                ),
                "has_more": len(eligible) > len(items),
            }

        def clear_conversation_history(self):
            return 0

    runtime = Runtime()
    timeline = ConversationTimeline(
        runtime=runtime,
        translator=lambda: translator("zh-CN"),
        character_name=lambda: "夜希",
        turn_running=lambda: False,
        is_task_running=lambda _token: False,
        start_task=lambda _token, work, callback: callback(work()),
        show_toast=lambda *_args: None,
        emit_messages_changed=lambda: None,
        emit_history_changed=lambda: None,
    )

    timeline.show_date("2026-07-01")

    assert len(timeline.messages) == 60
    assert timeline.messages[0]["content"] == "user 35"
    assert timeline.has_earlier_history
    timeline.load_earlier()
    assert len(timeline.messages) == 120
    assert timeline.messages[0]["content"] == "user 5"
    assert timeline.has_earlier_history
    timeline.load_earlier()
    assert len(timeline.messages) == 130
    assert timeline.messages[0]["content"] == "user 0"
    assert not timeline.has_earlier_history
    assert [call[1] for call in runtime.date_calls] == [30, 30, 30]
    assert runtime.date_calls[0][2] is None
    assert runtime.date_calls[1][2] == turns[35]["time"]
    assert runtime.date_calls[2][2] == turns[5]["time"]


def test_finished_live_turns_reconcile_to_real_persisted_pages(tmp_path: Path) -> None:
    from lumina_lite.companion.turn_repository import TurnRepository
    from lumina_lite.desktop.conversation_timeline import ConversationTimeline
    from lumina_lite.desktop.i18n import translator

    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=30,
    )
    turns = TurnRepository(memory.turns)

    class Runtime:
        def recent_history(self, limit: int, *, before=None):
            return memory.list_recent_turns(limit, before=before)

        def history_dates(self):
            return memory.history_dates()

        def history_for_date(self, day: str, *, limit: int, before=None):
            return memory.history_for_date(day, limit=limit, before=before)

        def clear_conversation_history(self):
            return memory.clear_history()

    timeline = ConversationTimeline(
        runtime=Runtime(),
        translator=lambda: translator("zh-CN"),
        character_name=lambda: "夜希",
        turn_running=lambda: False,
        is_task_running=lambda _token: False,
        start_task=lambda _token, work, callback: callback(work()),
        show_toast=lambda *_args: None,
        emit_messages_changed=lambda: None,
        emit_history_changed=lambda: None,
    )
    timeline.load_latest()
    for index in range(35):
        turn_id = f"turn_live_{index:02d}"
        context = CompanionContext(
            user_id="local",
            user_name="我",
            avatar_id="yexi",
            turn_id=turn_id,
        )
        assert turns.begin(context, f"user {index}") == turn_id
        timeline.append_message(
            "我",
            f"user {index}",
            "user",
            turn_id=turn_id,
        )
        timeline.append_message(
            "夜希",
            f"answer {index}",
            "assistant",
            turn_id=turn_id,
        )
        assert turns.complete(context, f"answer {index}")
        timeline.reconcile_finished_turn(turn_id)
        assert len(timeline.messages) <= 60

    assert len(timeline.messages) == 60
    assert timeline.messages[0]["content"] == "user 5"
    assert timeline.has_earlier_history
    timeline.load_earlier()
    assert len(timeline.messages) == 70
    assert timeline.messages[0]["content"] == "user 0"
    day = memory.history_dates()[0]
    timeline.show_date(day)
    assert timeline.viewing_history
    assert len(timeline.messages) == 60
    assert timeline.messages[0]["content"] == "user 5"
    assert timeline.has_earlier_history
    timeline.load_earlier()
    assert len(timeline.messages) == 70
    assert timeline.messages[0]["content"] == "user 0"
    assert not timeline.has_earlier_history


def test_failed_persisted_turn_is_localized_when_a_new_bridge_loads(
    tmp_path: Path,
) -> None:
    import time

    from PySide6.QtCore import QCoreApplication

    from lumina_lite.companion.events import RuntimeEvent
    from lumina_lite.companion.turn_repository import TurnRepository
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.qml_conversation_bridge import QmlConversationBridge
    from lumina_lite.desktop.task_runner import DesktopTaskRunner
    from lumina_lite.shutdown import ShutdownDeadline

    app = QCoreApplication.instance() or QCoreApplication([])
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(tmp_path / "memory"),
        event_bus=events,
        recent_turn_limit=30,
    )
    repository = TurnRepository(memory.turns)
    context = CompanionContext(
        user_id="local",
        user_name="我",
        avatar_id="yexi",
        turn_id="turn_failed_reload",
    )
    assert repository.begin(context, "请测试失败记录") == context.turn_id
    assert repository.fail(
        context,
        kind="authentication",
        detail="secret credential sk-live-super-secret was rejected",
        exception_type="ProviderRequestError",
        status_code=401,
    )

    class Runtime:
        def recent_history(self, limit: int, *, before=None):
            return memory.list_recent_turns(limit, before=before)

        def history_dates(self):
            return memory.history_dates()

        def history_for_date(self, day: str, *, limit: int, before=None):
            return memory.history_for_date(day, limit=limit, before=before)

        def clear_conversation_history(self):
            return memory.clear_history()

        def cancel_audio(self):
            return None

    class System:
        i18n = translator("zh-CN")

        def show_toast(self, *_args):
            return None

    errors: list[str] = []
    tasks = DesktopTaskRunner(errors.append)
    bridge = QmlConversationBridge(
        runtime=Runtime(),
        system=System(),
        task_runner=tasks,
        character_name=lambda: "夜希",
        agent_mode=lambda: False,
    )
    deadline = time.monotonic() + 3
    while len(bridge.messages) < 2 and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)

    assert [message["role"] for message in bridge.messages] == ["user", "system"]
    failure = bridge.messages[-1]
    assert failure["turn_id"] == context.turn_id
    assert "有效密钥" in failure["content"]
    assert "sk-live-super-secret" not in failure["content"]
    assert "secret credential" not in failure["content"]
    restored: list[str] = []
    bridge.composerInsertRequested.connect(restored.append)
    bridge.handle_event(
        RuntimeEvent(
            EventType.TURN_REJECTED,
            {
                "reason": "turn_persistence_failed",
                "message": "请保留原输入",
            },
        )
    )
    assert restored == ["请保留原输入"]
    assert "安全写入" in bridge.statusText
    assert "处理中" not in bridge.statusText
    assert not errors
    bridge.request_shutdown()
    assert bridge.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(3_000)
    ).ok
    assert tasks.wait_for_done(3_000)


def test_conversation_history_dialog_emphasizes_only_dates_with_records() -> None:
    qml = (Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml/views/HistoryView.qml").read_text(encoding="utf-8")
    assert "bridge.conversation.historyDates" in qml
    assert "bridge.conversation.showHistoryDate(modelData)" in qml
    assert "GridView" in qml


def test_language_changes_advance_reactive_translation_without_reloading_qml(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from lumina_lite.config.models import AppConfig, AppSection
    from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
    from lumina_lite.desktop.qml_window import QmlControlWindow
    from lumina_lite.desktop.task_runner import DesktopTaskRunner

    class Runtime:
        config = AppConfig(app=AppSection(data_dir=tmp_path, language="zh-CN"))

    runtime = Runtime()
    runner = DesktopTaskRunner(lambda error: pytest.fail(error))
    bridge = QmlSystemBridge(
        runtime=runtime,  # type: ignore[arg-type]
        task_runner=runner,
    )
    original_revision = bridge.translationRevision
    runtime.config = replace(
        runtime.config,
        app=replace(runtime.config.app, language="en-US"),
    )

    bridge.handle_config_changed({"app"})

    assert bridge.translationRevision == original_revision + 1
    assert bridge.language == "en-US"
    assert not hasattr(QmlControlWindow, "_reload_qml")
    assert not hasattr(QmlControlWindow, "_schedule_qml_reload")
    runner.request_shutdown()
    assert runner.wait_for_done(3_000)


def test_memory_dialog_slow_reads_writes_and_rebuilds_do_not_block_qt() -> None:
    script = r'''
import threading,time
from dataclasses import replace
from pathlib import Path
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication
from lumina_lite.companion.events import EventType,RuntimeEvent
from lumina_lite.config.models import AppConfig,AppSection
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.qml_bridge import QmlBridge
from lumina_lite.shutdown import ShutdownDeadline

class SlowRuntime:
    def __init__(self):
        self.config=AppConfig(app=AppSection(data_dir=Path.cwd()/".tmp-qml-memory"));self.value="initial";self.delay=.3;self.worker=[];self.main_thread=threading.get_ident();self.snapshot_started=threading.Event();self.snapshot_release=threading.Event();self.rebuild_started=threading.Event();self.rebuild_release=threading.Event()
    def recent_history(self,limit,*,before=None): return []
    def memory_snapshot(self):
        worker=threading.get_ident();assert worker!=self.main_thread;self.worker.append(worker);v=self.value;self.snapshot_started.set();assert self.snapshot_release.wait(2);time.sleep(self.delay);return {"profile":v}
    def conversation_curation_recovery(self): return {"required":False,"count":0,"reason_codes":[]}
    def memory_items_page(self,**kwargs): return {"items":[{"id":"m1","category":"profile","status":"active","content":self.value}],"page":kwargs.get("page",1),"page_size":kwargs.get("page_size",50),"total":1,"has_previous":False,"has_next":False}
    def rebuild_memory_index(self):
        worker=threading.get_ident();assert worker!=self.main_thread;self.worker.append(worker);self.rebuild_started.set();assert self.rebuild_release.wait(2);return 1
    def cancel_audio(self): pass

app=QApplication.instance() or QApplication([]);runtime=SlowRuntime();playback=AvatarPlaybackController();bridge=QmlBridge(runtime=runtime,playback=playback);assert runtime.snapshot_started.wait(1);assert bridge.memory.memorySnapshot=={};runtime.snapshot_release.set()
deadline=time.time()+3
while bridge.memory.memorySnapshot.get("profile")!="initial" and time.time()<deadline: app.processEvents();time.sleep(.01)
assert bridge.memory.memorySnapshot.get("profile")=="initial" and runtime.worker and all(t!=threading.get_ident() for t in runtime.worker)
runtime.value="stale";bridge.memory.refreshMemory();runtime.value="fresh";bridge.memory.refreshMemory()
deadline=time.time()+3
while bridge.memory.memorySnapshot.get("profile")!="fresh" and time.time()<deadline: app.processEvents();time.sleep(.01)
assert bridge.memory.memorySnapshot.get("profile")=="fresh"
runtime.value="new-memory-root"
runtime.config=replace(runtime.config,memory=replace(runtime.config.memory,path=Path.cwd()/".tmp-qml-memory-2"))
bridge.handle_event(RuntimeEvent(EventType.CONFIG_CHANGED,{"sections":["memory"]}))
deadline=time.time()+3
while bridge.memory.memorySnapshot.get("profile")!="new-memory-root" and time.time()<deadline: app.processEvents();time.sleep(.01)
assert bridge.memory.memorySnapshot.get("profile")=="new-memory-root"
bridge.memory.rebuildMemoryIndex();assert runtime.rebuild_started.wait(1);runtime.rebuild_release.set()
playback.stop()
bridge.request_shutdown()
assert bridge.wait_for_shutdown(
    ShutdownDeadline.after_milliseconds(3_000)
).ok
QThreadPool.globalInstance().waitForDone(3000)
print("async-qml-memory-ok")
'''
    env={**os.environ,"QT_QPA_PLATFORM":"offscreen"}
    result=subprocess.run([sys.executable,"-c",script],cwd=Path(__file__).resolve().parents[1],env=env,capture_output=True,text=True,timeout=20,check=False)
    assert result.returncode==0,result.stderr
    assert "async-qml-memory-ok" in result.stdout


def test_memory_panel_uses_filtered_producer_pages_and_bulk_actions_still_cover_all_pending() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.memory_panel_controller import (
        MEMORY_PAGE_SIZE,
        MemoryPanelController,
    )

    records = [
        {
            "id": f"memory_{index:03d}",
            "category": "episode" if index % 3 == 0 else "profile",
            "status": "pending" if index % 2 == 0 else "active",
            "content": f"memory content {index}",
        }
        for index in range(123)
    ]

    class Runtime:
        def __init__(self) -> None:
            self.page_calls: list[dict[str, object]] = []
            self.confirm_all_calls = 0

        def memory_snapshot(self):
            return {"profile": "bounded role snapshot"}

        def conversation_curation_recovery(self):
            return {"required": False, "count": 0, "reason_codes": []}

        def memory_items_page(
            self,
            *,
            status="",
            category="",
            page=1,
            page_size=MEMORY_PAGE_SIZE,
        ):
            self.page_calls.append(
                {
                    "status": status,
                    "category": category,
                    "page": page,
                    "page_size": page_size,
                }
            )
            filtered = [
                item
                for item in records
                if (not status or item["status"] == status)
                and (not category or item["category"] == category)
            ]
            start = (page - 1) * page_size
            items = filtered[start : start + page_size]
            return {
                "items": items,
                "page": page,
                "page_size": page_size,
                "total": len(filtered),
                "has_previous": page > 1,
                "has_next": start + page_size < len(filtered),
            }

        def confirm_pending_memory_items(self):
            self.confirm_all_calls += 1
            return [item for item in records if item["status"] == "pending"]

    runtime = Runtime()
    toasts: list[tuple[str, str, str]] = []
    changed: list[int] = []
    panel = MemoryPanelController(
        runtime=runtime,
        translator=lambda: translator("zh-CN"),
        start_task=lambda _token, work, callback: callback(work()),
        show_toast=lambda kind, title, message: toasts.append(
            (kind, title, message)
        ),
        emit_changed=lambda: changed.append(len(changed) + 1),
    )

    panel.refresh()

    assert len(panel.items) == MEMORY_PAGE_SIZE
    assert panel.page == 1
    assert panel.total == 123
    assert not panel.has_previous
    assert panel.has_next
    panel.next_page()
    assert panel.page == 2
    assert len(panel.items) == MEMORY_PAGE_SIZE
    assert panel.has_previous and panel.has_next
    panel.set_filters("pending", "episode")
    expected_filtered = [
        item
        for item in records
        if item["status"] == "pending" and item["category"] == "episode"
    ]
    assert panel.page == 1
    assert panel.total == len(expected_filtered)
    assert len(panel.items) == len(expected_filtered)
    assert runtime.page_calls[-1] == {
        "status": "pending",
        "category": "episode",
        "page": 1,
        "page_size": MEMORY_PAGE_SIZE,
    }
    assert all(
        item["status"] == "pending" and item["category"] == "episode"
        for item in panel.items
    )

    panel.confirm_all()

    all_pending_count = len(
        [item for item in records if item["status"] == "pending"]
    )
    assert runtime.confirm_all_calls == 1
    assert all_pending_count > len(panel.items)
    assert toasts[-1][0] == "success"
    assert f"已确认 {all_pending_count} 条" in toasts[-1][2]
    assert changed
    qml = (
        Path(__file__).resolve().parents[1]
        / "lumina_lite"
        / "desktop"
        / "qml"
        / "views"
        / "MemoryView.qml"
    ).read_text(encoding="utf-8")
    assert "function accepts(" not in qml
    assert "bridge.memory.setMemoryFilters" in qml
    assert 'objectName: "memoryPreviousPageButton"' in qml
    assert 'objectName: "memoryNextPageButton"' in qml


def test_memory_panel_paging_runs_through_real_markdown_service_and_runtime(
    tmp_path: Path,
) -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.memory_panel_controller import MemoryPanelController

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
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=20,
    )
    providers = ProviderRegistry(config)
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )
    source_paths: dict[str, Path] = {}
    for index in range(55):
        category = "episode" if index % 3 == 0 else "profile"
        memory_id = memory.create_memory_item(
            category=category,
            content=f"真实 Markdown 记忆 {index}",
            source="desktop_paging_test",
            status="pending" if index % 2 == 0 else "active",
        )
        source_paths[memory_id] = (
            config.memory.path / "items" / category / f"{memory_id}.md"
        )
    toasts: list[tuple[str, str, str]] = []
    panel = MemoryPanelController(
        runtime=runtime,
        translator=lambda: translator("zh-CN"),
        start_task=lambda _token, work, callback: callback(work()),
        show_toast=lambda kind, title, message: toasts.append(
            (kind, title, message)
        ),
        emit_changed=lambda: None,
    )

    panel.refresh()

    assert panel.page == 1
    assert panel.total == 55
    assert len(panel.items) == 50
    assert panel.has_next
    assert all(source_paths[str(item["id"])].is_file() for item in panel.items)
    panel.next_page()
    assert panel.page == 2
    assert len(panel.items) == 5
    assert panel.has_previous
    assert not panel.has_next
    panel.set_filters("pending", "episode")
    expected_filtered = len(
        [
            index
            for index in range(55)
            if index % 2 == 0 and index % 3 == 0
        ]
    )
    assert panel.page == 1
    assert panel.total == expected_filtered
    assert len(panel.items) == expected_filtered
    assert all(
        item["status"] == "pending" and item["category"] == "episode"
        for item in panel.items
    )

    panel.confirm_all()

    pending_after = runtime.memory_items_page(
        status="pending",
        page=1,
        page_size=50,
    )
    assert pending_after["total"] == 0
    assert toasts[-1][0] == "success"
    assert "已确认 28 条" in toasts[-1][2]


def test_memory_recovery_card_tracks_real_runtime_corruption_and_repair(
    tmp_path: Path,
) -> None:
    script = r'''
import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.companion.runtime_service_graph import RuntimeServiceGraph
from lumina_lite.config.models import (
    AppConfig,
    AppSection,
    AudioSection,
    CompanionSection,
    DesktopSection,
    MemorySection,
    ProvidersSection,
)
from lumina_lite.config.service import ConfigService
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.qml_window import QmlControlWindow
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry
from lumina_lite.shutdown import ShutdownDeadline
from tests.runtime_test_support import MemoryBatchRuntimeLLMProvider

root = Path(sys.argv[1])
config = AppConfig(
    app=AppSection(data_dir=root),
    desktop=DesktopSection(),
    companion=CompanionSection(user_name="Tester"),
    memory=MemorySection(path=root / "memory"),
    audio=AudioSection(),
    providers=ProvidersSection(stt="none", tts="none"),
)
events = EventBus()
memory = MemoryService(
    store=MarkdownMemoryStore(config.memory.path),
    event_bus=events,
    recent_turn_limit=20,
)
memory.turns.record_completed(
    context=CompanionContext(
        "tester",
        "Tester",
        "yexi",
        "visible-recovery-session",
    ),
    user_message="恢复卡片必须来自真实损坏状态。",
    assistant_message="收到。",
)
state_path = config.memory.path / "curation" / "conversation-state.json"
state_path.parent.mkdir(parents=True, exist_ok=True)
damaged = b'{"last_processed_turn_id":'
state_path.write_bytes(damaged)
providers = ProviderRegistry(config)
provider = MemoryBatchRuntimeLLMProvider()
providers.llm = provider
runtime = CompanionRuntime(
    config_service=ConfigService.in_memory(config),
    event_bus=events,
    service_graph=RuntimeServiceGraph.create(
        config=config,
        events=events,
        memory=memory,
        providers=providers,
    ),
    avatar_director=AvatarDirector(events),
)
app = QApplication([])
playback = AvatarPlaybackController()
window = QmlControlWindow(runtime=runtime, playback=playback)
runtime.start()
window.window.setProperty("overlay", "memory")

deadline = time.monotonic() + 5
card = None
while time.monotonic() < deadline:
    app.processEvents()
    card = window.window.findChild(QObject, "curationRecoveryCard")
    if (
        card is not None
        and bool(card.property("visible"))
        and bool(
            window.bridge.memory.conversationCurationRecovery.get("required")
        )
    ):
        break
    time.sleep(0.01)

assert card is not None
assert bool(card.property("visible"))
assert state_path.read_bytes() == damaged
assert window.window.findChild(
    QObject, "resetConversationCurationButton"
) is not None
assert window.window.findChild(QObject, "curationRecoveryDialog") is not None

window.bridge.memory.resetConversationCuration()
deadline = time.monotonic() + 5
while time.monotonic() < deadline:
    app.processEvents()
    if (
        not bool(
            window.bridge.memory.conversationCurationRecovery.get("required")
        )
        and provider.curator_packs
    ):
        break
    time.sleep(0.01)

assert not bool(
    window.bridge.memory.conversationCurationRecovery.get("required")
)
assert not bool(card.property("visible"))
assert len(provider.curator_packs) == 1
archives = list(state_path.parent.glob("archive/*.json"))
assert len(archives) == 1
assert archives[0].read_bytes() == damaged

window.request_shutdown()
assert window.wait_for_shutdown(
    ShutdownDeadline.after_milliseconds(3_000)
).ok
runtime.request_shutdown()
assert runtime.wait_for_shutdown(
    ShutdownDeadline.after_milliseconds(3_000)
).ok
playback.stop()
print("real-memory-recovery-card-ok")
'''
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "real-memory-recovery-card-ok" in result.stdout


def test_config_mutation_queue_serializes_and_coalesces_pending_settings() -> None:
    from lumina_lite.desktop.config_mutation_queue import ConfigMutationQueue

    started: list[tuple[object, object]] = []
    busy: list[bool] = []
    completed: list[str] = []

    def start_task(_token: str, work: object, callback: object) -> None:
        started.append((work, callback))

    queue = ConfigMutationQueue(start_task=start_task, busy_changed=busy.append)
    queue.enqueue(
        "settings",
        lambda: "first",
        lambda outcome: completed.append(str(outcome.value)),
        replace_pending=True,
    )
    queue.enqueue(
        "settings",
        lambda: "stale",
        lambda outcome: completed.append(str(outcome.value)),
        replace_pending=True,
    )
    queue.enqueue(
        "settings",
        lambda: "latest",
        lambda outcome: completed.append(str(outcome.value)),
        replace_pending=True,
    )

    first_work, first_callback = started.pop(0)
    first_callback(first_work())
    latest_work, latest_callback = started.pop(0)
    latest_callback(latest_work())

    assert completed == ["first", "latest", "latest"]
    assert busy == [True, False]
    assert queue.busy is False


def test_config_mutation_queue_continues_after_a_queued_task_fails_to_start() -> None:
    from lumina_lite.desktop.config_mutation_queue import (
        ConfigMutationOutcome,
        ConfigMutationQueue,
    )

    started: list[tuple[object, object]] = []
    attempts = 0
    busy: list[bool] = []
    completed: list[tuple[str, ConfigMutationOutcome]] = []

    def start_task(_token: str, work: object, callback: object) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            raise RuntimeError("injected synchronous start failure")
        started.append((work, callback))

    queue = ConfigMutationQueue(start_task=start_task, busy_changed=busy.append)
    for key in ("first", "cannot-start", "third"):
        queue.enqueue(
            key,
            lambda key=key: f"{key}-result",
            lambda outcome, key=key: completed.append((key, outcome)),
        )

    first_work, first_callback = started.pop(0)
    first_callback(first_work())
    third_work, third_callback = started.pop(0)
    third_callback(third_work())

    assert [key for key, _outcome in completed] == [
        "first",
        "cannot-start",
        "third",
    ]
    assert completed[0][1].value == "first-result"
    assert completed[1][1].ok is False
    assert completed[1][1].error == "injected synchronous start failure"
    assert completed[1][1].exception_type == "RuntimeError"
    assert completed[2][1].value == "third-result"
    assert attempts == 3
    assert busy == [True, False]
    assert queue.busy is False


def test_config_mutation_queue_retries_blocked_write_after_runtime_is_idle() -> None:
    from lumina_lite.config.exceptions import ConfigMutationBlockedError
    from lumina_lite.desktop.config_mutation_queue import ConfigMutationQueue

    runtime_busy = True
    started: list[tuple[object, object]] = []
    busy: list[bool] = []
    deferred: list[bool] = []
    completed: list[str] = []

    def start_task(_token: str, work: object, callback: object) -> None:
        started.append((work, callback))

    def save() -> str:
        if runtime_busy:
            raise ConfigMutationBlockedError(
                "background_task_active",
                "runtime service is still in use",
            )
        return "saved"

    queue = ConfigMutationQueue(
        start_task=start_task,
        busy_changed=busy.append,
        idle_ready=lambda: not runtime_busy,
        deferred_changed=deferred.append,
    )
    queue.enqueue("settings", save, lambda outcome: completed.append(str(outcome.value)))

    blocked_work, blocked_callback = started.pop(0)
    blocked_callback(blocked_work())

    assert queue.busy
    assert queue.deferred
    assert completed == []
    assert busy == [True]
    assert deferred == [True]

    queue.resume()
    assert started == []

    runtime_busy = False
    queue.resume()
    resumed_work, resumed_callback = started.pop(0)
    resumed_callback(resumed_work())

    assert completed == ["saved"]
    assert busy == [True, False]
    assert deferred == [True, False]
    assert not queue.busy
    assert not queue.deferred


def test_config_mutation_queue_drains_accepted_writes_during_shutdown() -> None:
    from lumina_lite.desktop.config_mutation_queue import ConfigMutationQueue

    started: list[tuple[object, object]] = []
    completed: list[tuple[str, str]] = []

    def start_task(_token: str, work: object, callback: object) -> None:
        started.append((work, callback))

    queue = ConfigMutationQueue(
        start_task=start_task,
        busy_changed=lambda _busy: None,
    )
    assert queue.enqueue(
        "first",
        lambda: "first-saved",
        lambda outcome: completed.append(("first", str(outcome.value))),
    )
    assert queue.enqueue(
        "second",
        lambda: "second-saved",
        lambda outcome: completed.append(("second", str(outcome.value))),
    )

    queue.request_shutdown()
    first_work, first_callback = started.pop(0)
    first_callback(first_work())
    second_work, second_callback = started.pop(0)
    second_callback(second_work())

    rejected = []
    assert not queue.enqueue(
        "late",
        lambda: "must-not-run",
        rejected.append,
    )
    assert completed == [
        ("first", "first-saved"),
        ("second", "second-saved"),
    ]
    assert rejected[0].reason_code == "configuration_shutting_down"
    assert not queue.busy


def test_config_mutation_callback_failure_is_reported_and_next_mutation_runs() -> None:
    from PySide6.QtCore import QCoreApplication

    from lumina_lite.desktop.config_mutation_queue import ConfigMutationQueue
    from lumina_lite.desktop.task_runner import DesktopTaskRunner

    app = QCoreApplication.instance() or QCoreApplication([])
    errors: list[str] = []
    busy: list[bool] = []
    work_completed: list[str] = []
    callbacks_completed: list[str] = []
    runner = DesktopTaskRunner(errors.append)
    queue = ConfigMutationQueue(
        start_task=runner.start,
        busy_changed=busy.append,
    )

    def first_complete(_outcome) -> None:
        raise RuntimeError("injected completion failure")

    queue.enqueue(
        "first",
        lambda: work_completed.append("first") or "first-result",
        first_complete,
    )
    queue.enqueue(
        "second",
        lambda: work_completed.append("second") or "second-result",
        lambda outcome: callbacks_completed.append(str(outcome.value)),
    )

    deadline = time.monotonic() + 3
    while queue.busy and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()

    assert work_completed == ["first", "second"]
    assert callbacks_completed == ["second-result"]
    assert busy == [True, False]
    assert queue.busy is False
    assert len(errors) == 1
    assert "injected completion failure" in errors[0]
    runner.wait_for_done(3_000)


def test_desktop_task_runner_rejects_duplicate_token_without_crossing_callbacks() -> None:
    from PySide6.QtCore import QCoreApplication

    from lumina_lite.desktop.task_runner import (
        DesktopTaskRunner,
        DesktopTaskTokenBusyError,
    )

    app = QCoreApplication.instance() or QCoreApplication([])
    release_slow = threading.Event()
    slow_started = threading.Event()
    callbacks: list[tuple[str, object]] = []
    errors: list[str] = []
    runner = DesktopTaskRunner(errors.append)

    def slow_work() -> str:
        slow_started.set()
        assert release_slow.wait(2)
        return "slow-result"

    runner.start(
        "shared-token",
        slow_work,
        lambda result: callbacks.append(("slow", result)),
    )
    assert slow_started.wait(1)
    with pytest.raises(
        DesktopTaskTokenBusyError,
        match="shared-token",
    ):
        runner.start(
            "shared-token",
            lambda: "must-not-run",
            lambda result: callbacks.append(("duplicate", result)),
        )
    runner.start(
        "fast-token",
        lambda: "fast-result",
        lambda result: callbacks.append(("fast", result)),
    )
    deadline = time.monotonic() + 2
    while not callbacks and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert callbacks == [("fast", "fast-result")]

    release_slow.set()
    deadline = time.monotonic() + 2
    while len(callbacks) < 2 and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert callbacks == [
        ("fast", "fast-result"),
        ("slow", "slow-result"),
    ]
    assert errors == []

    runner.start(
        "shared-token",
        lambda: "reused-result",
        lambda result: callbacks.append(("reused", result)),
    )
    deadline = time.monotonic() + 2
    while len(callbacks) < 3 and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert callbacks[-1] == ("reused", "reused-result")
    assert runner.wait_for_done(3_000)


def test_desktop_work_and_avatar_decoding_use_owned_thread_pools() -> None:
    from PySide6.QtCore import QThreadPool

    from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
    from lumina_lite.desktop.task_runner import DesktopTaskRunner

    global_pool = QThreadPool.globalInstance()
    runner = DesktopTaskRunner(lambda _error: None)
    playback = AvatarPlaybackController()

    assert all(pool is not global_pool for pool in runner._pools.values())
    assert playback._decode_pool is not global_pool
    assert all(pool is not playback._decode_pool for pool in runner._pools.values())

    runner.request_shutdown()
    assert runner.wait_for_done(1_000)
    playback.stop()
    assert playback.wait_for_done(1_000)


def test_settings_save_runs_off_the_qt_gui_thread() -> None:
    script = r'''
import threading,time
from dataclasses import replace
from pathlib import Path
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication
from lumina_lite.config.models import AppConfig,AppSection
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.qml_bridge import QmlBridge
from lumina_lite.shutdown import ShutdownDeadline

class SlowRuntime:
    def __init__(self):
        self.config=AppConfig(app=AppSection(data_dir=Path.cwd()/".tmp-qml-settings"));self.workers=[]
    def recent_history(self,limit,*,before=None): return []
    def memory_snapshot(self): return {}
    def conversation_curation_recovery(self): return {"required":False,"count":0,"reason_codes":[]}
    def memory_items_page(self,**kwargs): return {"items":[],"page":kwargs.get("page",1),"page_size":kwargs.get("page_size",50),"total":0,"has_previous":False,"has_next":False}
    def apply_config_patch(self,patch,*,persist=True):
        self.workers.append(threading.get_ident());time.sleep(.35)
        language=patch.get("app",{}).get("language",self.config.app.language)
        self.config=replace(self.config,app=replace(self.config.app,language=language))
        return None
    def clear_config_recovery_status(self): pass
    def cancel_audio(self): pass

app=QApplication.instance() or QApplication([]);runtime=SlowRuntime();playback=AvatarPlaybackController();bridge=QmlBridge(runtime=runtime,playback=playback)
saved=[];failed=[];bridge.settings.settingsSaved.connect(saved.append);bridge.settings.settingsSaveFailed.connect(failed.append)
start=time.perf_counter();assert bridge.settings.saveSettings({"app":{"language":"en-US"}});assert time.perf_counter()-start<.15
assert bridge.configuration.busy
deadline=time.time()+3
while not saved and not failed and time.time()<deadline: app.processEvents();time.sleep(.01)
assert saved and not failed and runtime.config.app.language=="en-US"
assert runtime.workers and all(worker!=threading.get_ident() for worker in runtime.workers)
playback.stop()
bridge.request_shutdown()
assert bridge.wait_for_shutdown(
    ShutdownDeadline.after_milliseconds(3_000)
).ok
QThreadPool.globalInstance().waitForDone(3000)
print("async-qml-settings-ok")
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
    assert "async-qml-settings-ok" in result.stdout


def test_shutdown_flushes_python_owned_settings_and_provider_drafts() -> None:
    script = r'''
from pathlib import Path
from PySide6.QtWidgets import QApplication
from lumina_lite.config.models import AppConfig, AppSection
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.qml_bridge import QmlBridge
from lumina_lite.shutdown import ShutdownDeadline

class Runtime:
    def __init__(self):
        self.config = AppConfig(app=AppSection(data_dir=Path.cwd()/".tmp-draft-flush"))
        self.patches = []
    def recent_history(self, limit, *, before=None): return []
    def memory_snapshot(self): return {}
    def conversation_curation_recovery(self): return {"required":False,"count":0,"reason_codes":[]}
    def memory_items_page(self, **kwargs): return {"items":[],"page":kwargs.get("page",1),"page_size":kwargs.get("page_size",50),"total":0,"has_previous":False,"has_next":False}
    def apply_config_patch(self, patch, *, persist=True):
        assert persist
        self.patches.append(patch)
        return Path("config/lumina-lite.toml")
    def clear_config_recovery_status(self): pass
    def cancel_audio(self): pass

app = QApplication.instance() or QApplication([])
runtime = Runtime()
playback = AvatarPlaybackController()
bridge = QmlBridge(runtime=runtime, playback=playback)
assert bridge.settings.stageSettings({"desktop":{"always_on_top":False}}, False)
bridge.connections.beginProviderDraft("")
assert bridge.connections.stageProvider({
    "profile_id":"",
    "provider_id":"custom",
    "name":"Draft Provider",
    "chat_endpoint":"https://example.test/v1/chat/completions",
    "chat_model":"model",
    "context_window_tokens":8192,
    "max_output_tokens":1024,
}, False)
bridge.request_shutdown()
report = bridge.wait_for_shutdown(ShutdownDeadline.after_milliseconds(5000))
assert report.ok, report.lingering_workers
assert any("desktop" in patch for patch in runtime.patches)
assert any("ai" in patch and patch["ai"].get("profiles") for patch in runtime.patches)
assert not bridge.settings.draftDirty
assert not bridge.connections.providerDraftDirty
playback.stop()
assert playback.wait_for_done(1000)
print("python-owned-drafts-flushed")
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
    assert "python-owned-drafts-flushed" in result.stdout


def test_voice_shutdown_keeps_thread_reference_until_worker_really_stops() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.voice_input_controller import VoiceInputController
    from lumina_lite.shutdown import ShutdownDeadline

    class Runtime:
        def __init__(self) -> None:
            self.cancelled = 0

        def cancel_stt(self) -> None:
            self.cancelled += 1

        def return_avatar_idle(self) -> None:
            return None

    class Thread:
        def __init__(self) -> None:
            self.stopped = False
            self.interrupted = False

        def requestInterruption(self) -> None:
            self.interrupted = True

        def wait(self, _timeout_ms: int) -> bool:
            return self.stopped

    runtime = Runtime()
    controller = VoiceInputController(
        runtime=runtime,
        translator=lambda: translator("zh-CN"),
        turn_running=lambda: False,
        start_message_turn=lambda _message, _trace_id: True,
        set_status=lambda _message, _kind: None,
        show_toast=lambda _kind, _title, _message: None,
        emit_ui_changed=lambda: None,
    )
    thread = Thread()
    controller._thread = thread  # type: ignore[assignment]
    controller._active = True

    controller.request_shutdown()
    first_report = controller.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(1)
    )

    assert not first_report.ok
    assert controller._thread is thread
    assert controller.active
    assert thread.interrupted
    assert runtime.cancelled == 1

    thread.stopped = True
    second_report = controller.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(1)
    )
    assert second_report.ok
    assert controller._thread is None
    assert not controller.active


def test_voice_transcripts_queue_in_order_and_stop_cancels_all_pending(
    monkeypatch,
) -> None:
    from PySide6.QtCore import QCoreApplication, QObject, Signal

    from lumina_lite.desktop import voice_input_controller
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.shutdown import ShutdownDeadline

    app = QCoreApplication.instance() or QCoreApplication([])

    class FakeVoiceThread(QObject):
        transcript_ready = Signal(str, str)
        status_changed = Signal(str)
        error_text = Signal(str)
        finished = Signal()

        def __init__(self, *, runtime) -> None:
            super().__init__()
            self.runtime = runtime
            self.interrupted = False

        def set_input_suppressed(self, _suppressed: bool) -> None:
            return None

        def start(self) -> None:
            return None

        def stop_requested(self) -> bool:
            return self.interrupted

        def requestInterruption(self) -> None:
            self.interrupted = True

        def wait(self, _timeout_ms: int) -> bool:
            return True

    class Runtime:
        config = AppConfig(providers=ProvidersSection(stt="none"))

        def __init__(self) -> None:
            self.cancel_calls = 0

        def stt_available(self) -> bool:
            return True

        def stt_unavailable_reason(self) -> str:
            return ""

        def cancel_stt(self) -> None:
            self.cancel_calls += 1

        def return_avatar_idle(self) -> None:
            return None

    monkeypatch.setattr(
        voice_input_controller,
        "VoiceInputThread",
        FakeVoiceThread,
    )
    runtime = Runtime()
    running = {"value": True}
    sent: list[tuple[str, str]] = []
    statuses: list[tuple[str, str]] = []

    def start_turn(message: str, trace_id: str) -> bool:
        sent.append((message, trace_id))
        running["value"] = True
        return True

    controller = voice_input_controller.VoiceInputController(
        runtime=runtime,  # type: ignore[arg-type]
        translator=lambda: translator("zh-CN"),
        turn_running=lambda: running["value"],
        start_message_turn=start_turn,
        set_status=lambda text, kind: statuses.append((text, kind)),
        show_toast=lambda _kind, _title, _message: None,
        emit_ui_changed=lambda: None,
    )
    controller.toggle()
    thread = controller._thread
    assert isinstance(thread, FakeVoiceThread)
    thread.transcript_ready.emit("第一条", "trace-1")
    thread.transcript_ready.emit("第二条", "trace-2")
    assert "2 条语音" in statuses[-1][0]

    running["value"] = False
    controller.resume_pending_after_turn()
    app.processEvents()
    assert sent == [("第一条", "trace-1")]
    running["value"] = False
    controller.resume_pending_after_turn()
    app.processEvents()
    assert sent == [
        ("第一条", "trace-1"),
        ("第二条", "trace-2"),
    ]

    running["value"] = False
    thread.transcript_ready.emit("不应发送", "trace-cancelled")
    assert controller._dispatch_timer.isActive()
    controller.toggle()
    assert runtime.cancel_calls == 1
    deadline = time.monotonic() + 0.4
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    controller.resume_pending_after_turn()
    app.processEvents()
    assert sent == [
        ("第一条", "trace-1"),
        ("第二条", "trace-2"),
    ]
    assert list(controller._pending_transcripts) == []
    assert not controller._dispatch_timer.isActive()
    controller.request_shutdown()
    assert controller.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(1)
    ).ok


def test_voice_input_does_not_start_before_sensevoice_model_is_prepared() -> None:
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.voice_input_controller import VoiceInputController

    class Runtime:
        config = AppConfig(providers=ProvidersSection(stt="sensevoice"))

        def stt_available(self) -> bool:
            return True

        def stt_unavailable_reason(self) -> str:
            return ""

        def stt_model_ready(self) -> bool:
            return False

    statuses: list[tuple[str, str]] = []
    toasts: list[tuple[str, str, str]] = []
    controller = VoiceInputController(
        runtime=Runtime(),  # type: ignore[arg-type]
        translator=lambda: translator("zh-CN"),
        turn_running=lambda: False,
        start_message_turn=lambda _message, _trace_id: True,
        set_status=lambda message, kind: statuses.append((message, kind)),
        show_toast=lambda kind, title, message: toasts.append(
            (kind, title, message)
        ),
        emit_ui_changed=lambda: None,
    )

    controller.toggle()

    assert not controller.active
    assert controller._thread is None
    assert statuses[-1][1] == "error"
    assert "设置 > 声音与聆听" in statuses[-1][0]
    assert toasts[-1][2] == statuses[-1][0]


def test_speech_model_preparation_reports_progress_and_cancels_in_background() -> None:
    from PySide6.QtCore import QCoreApplication, QObject, Signal

    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.qml_speech_bridge import (
        SPEECH_MODEL_TASK,
        QmlSpeechBridge,
    )
    from lumina_lite.desktop.task_runner import DesktopTaskRunner
    from lumina_lite.contracts.speech import ModelPreparationStatus

    app = QCoreApplication.instance() or QCoreApplication([])

    class Runtime:
        config = AppConfig(providers=ProvidersSection(stt="sensevoice"))

        def __init__(self) -> None:
            self.status = ModelPreparationStatus(phase="idle")
            self.started = threading.Event()
            self.cancelled = threading.Event()

        def stt_model_preparation_status(self) -> ModelPreparationStatus:
            return self.status

        def prepare_stt_model(self, on_status=None) -> ModelPreparationStatus:
            self.status = ModelPreparationStatus(
                phase="downloading",
                downloaded_bytes=4,
                total_bytes=10,
                message="downloading",
                resumable=True,
            )
            if on_status is not None:
                on_status(self.status)
            self.started.set()
            assert self.cancelled.wait(2)
            self.status = ModelPreparationStatus(
                phase="cancelled",
                downloaded_bytes=4,
                total_bytes=10,
                message="cancelled",
                resumable=True,
            )
            if on_status is not None:
                on_status(self.status)
            return self.status

        def cancel_stt_model_preparation(self) -> None:
            self.cancelled.set()

    class System(QObject):
        languageChanged = Signal()
        i18n = translator("zh-CN")

        def __init__(self) -> None:
            super().__init__()
            self.toasts: list[tuple[str, str, str]] = []

        def show_toast(self, kind: str, title: str, message: str) -> None:
            self.toasts.append((kind, title, message))

    runtime = Runtime()
    system = System()
    errors: list[str] = []
    runner = DesktopTaskRunner(errors.append)
    bridge = QmlSpeechBridge(
        runtime=runtime,  # type: ignore[arg-type]
        system=system,  # type: ignore[arg-type]
        task_runner=runner,
    )

    assert bridge.prepare()
    assert bridge.status["active"] is True
    deadline = time.monotonic() + 2
    while not runtime.started.is_set() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert runtime.started.is_set()
    deadline = time.monotonic() + 2
    while bridge.status["phase"] != "downloading" and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert bridge.status["downloadedBytes"] == 4
    assert bridge.status["progress"] == pytest.approx(0.4)

    assert bridge.cancelPreparation()
    deadline = time.monotonic() + 2
    while runner.is_running(SPEECH_MODEL_TASK) and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()

    assert not runner.is_running(SPEECH_MODEL_TASK)
    assert bridge.status["phase"] == "cancelled"
    assert bridge.status["active"] is False
    assert bridge.status["resumable"] is True
    assert errors == []


def test_speech_model_cancel_before_worker_start_never_enters_provider() -> None:
    from PySide6.QtCore import QCoreApplication, QObject, Signal

    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.qml_speech_bridge import QmlSpeechBridge
    from lumina_lite.contracts.speech import ModelPreparationStatus

    class Runtime:
        config = AppConfig(providers=ProvidersSection(stt="sensevoice"))

        def __init__(self) -> None:
            self.prepare_calls = 0
            self.cancel_calls = 0

        def stt_model_preparation_status(self) -> ModelPreparationStatus:
            return ModelPreparationStatus(phase="idle")

        def prepare_stt_model(self, on_status=None) -> ModelPreparationStatus:
            del on_status
            self.prepare_calls += 1
            return ModelPreparationStatus(phase="ready")

        def cancel_stt_model_preparation(self) -> None:
            self.cancel_calls += 1

    class System(QObject):
        languageChanged = Signal()
        i18n = translator("zh-CN")

        def show_toast(self, kind: str, title: str, message: str) -> None:
            del kind, title, message

    class QueuedRunner:
        def __init__(self) -> None:
            self.tasks: dict[str, tuple[object, object]] = {}

        def is_running(self, token: str) -> bool:
            return token in self.tasks

        def start(
            self,
            token: str,
            work: object,
            callback: object,
            **_options: object,
        ) -> None:
            self.tasks[token] = (work, callback)

    runtime = Runtime()
    runner = QueuedRunner()
    bridge = QmlSpeechBridge(
        runtime=runtime,  # type: ignore[arg-type]
        system=System(),  # type: ignore[arg-type]
        task_runner=runner,  # type: ignore[arg-type]
    )

    assert bridge.prepare()
    assert bridge.cancelPreparation()
    work, callback = runner.tasks.pop("speech-model-preparation")
    result = work()  # type: ignore[operator]
    callback(result)  # type: ignore[operator]

    assert runtime.cancel_calls == 1
    assert runtime.prepare_calls == 0
    assert bridge.status["phase"] == "cancelled"
    assert bridge.status["active"] is False


def test_agent_account_login_progress_success_and_cancellation_reach_the_desktop() -> None:
    from PySide6.QtCore import QCoreApplication, QObject, Signal

    from lumina_lite.companion.agent_account import AgentAccountStatus
    from lumina_lite.desktop.agent_account_ui_controller import (
        AGENT_ACCOUNT_LOGIN_TASK,
    )
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.qml_connections_bridge import QmlConnectionsBridge
    from lumina_lite.desktop.settings_controller import DesktopSettingsController
    from lumina_lite.desktop.task_runner import DesktopTaskRunner

    app = QCoreApplication.instance() or QCoreApplication([])

    class System(QObject):
        languageChanged = Signal()

        def __init__(self) -> None:
            super().__init__()
            self.i18n = translator("zh-CN")
            self.toasts: list[tuple[str, str, str]] = []

        def show_toast(self, kind: str, title: str, message: str) -> None:
            self.toasts.append((kind, title, message))

        def set_language(self, language: str) -> None:
            self.i18n = translator(language)
            self.languageChanged.emit()

    class Runtime:
        config = AppConfig(
            agent=AgentSection(
                mode="agent",
                cli_id="codex_cli",
                auth_mode="account",
            )
        )

        def __init__(self) -> None:
            self.status = AgentAccountStatus(
                cli_id="codex_cli",
                phase="logged_out",
                reason_code="dedicated_account_login_required",
                dedicated_home="D:/Lumina/codex-home",
            )
            self.login_mode = "success"
            self.login_started = threading.Event()
            self.cancelled = threading.Event()
            self.cancel_calls = 0

        def agent_account_status(self) -> AgentAccountStatus:
            return self.status

        def login_agent_account(self, on_status=None) -> AgentAccountStatus:
            waiting = AgentAccountStatus(
                cli_id="codex_cli",
                phase="waiting_for_user",
                active=True,
                verification_url="https://example.test/device",
                user_code="ABCD-EFGH",
                message="backend-owned raw progress",
                dedicated_home="D:/Lumina/codex-home",
            )
            if on_status is not None:
                on_status(waiting)
            self.login_started.set()
            if self.login_mode == "cancel":
                assert self.cancelled.wait(2)
                self.status = AgentAccountStatus(
                    cli_id="codex_cli",
                    phase="cancelled",
                    reason_code="account_login_cancelled",
                    dedicated_home="D:/Lumina/codex-home",
                )
                return self.status
            self.status = AgentAccountStatus(
                cli_id="codex_cli",
                phase="authenticated",
                authenticated=True,
                dedicated_home="D:/Lumina/codex-home",
            )
            return self.status

        def cancel_agent_account_login(self) -> None:
            self.cancel_calls += 1
            self.cancelled.set()

    runtime = Runtime()
    system = System()
    errors: list[str] = []
    capability_refreshes: list[bool] = []
    runner = DesktopTaskRunner(errors.append)
    controller = DesktopSettingsController(
        runtime=runtime,  # type: ignore[arg-type]
        translator=lambda: system.i18n,
        start_task=runner.start,
        is_task_running=runner.is_running,
        emit_options_changed=lambda: bridge.notify_options_changed(),
    )
    bridge = QmlConnectionsBridge(
        runtime=runtime,  # type: ignore[arg-type]
        system=system,  # type: ignore[arg-type]
        task_runner=runner,
        controller=controller,
        configuration=object(),  # type: ignore[arg-type]
        refresh_capabilities=lambda: capability_refreshes.append(True),
    )
    controller._cli_catalog.probe = lambda: {"snapshots": []}
    controller.apply_agent_account_status(runtime.status)
    observed: list[dict[str, object]] = []
    bridge.agentAccountChanged.connect(
        lambda: observed.append(dict(bridge.agentAccountStatus))
    )

    assert bridge.loginAgentAccount()
    deadline = time.monotonic() + 3
    while (
        runner.is_running(AGENT_ACCOUNT_LOGIN_TASK)
        or bridge.agentAccountStatus["phase"] != "authenticated"
    ) and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()

    assert bridge.agentAccountStatus["phase"] == "authenticated"
    assert bridge.agentAccountStatus["authenticated"] is True
    assert bridge.agentAccountStatus["dedicatedHome"] == "D:/Lumina/codex-home"
    assert any(item["phase"] == "waiting_for_user" for item in observed)
    assert all("backend-owned raw progress" not in str(item) for item in observed)
    assert capability_refreshes
    assert system.toasts[-1][0] == "success"

    runtime.login_mode = "cancel"
    runtime.login_started.clear()
    runtime.cancelled.clear()
    runtime.status = AgentAccountStatus(
        cli_id="codex_cli",
        phase="logged_out",
        reason_code="dedicated_account_login_required",
        dedicated_home="D:/Lumina/codex-home",
    )
    controller.apply_agent_account_status(runtime.status)
    assert bridge.loginAgentAccount()
    deadline = time.monotonic() + 2
    while (
        bridge.agentAccountStatus["phase"] != "waiting_for_user"
        and time.monotonic() < deadline
    ):
        app.processEvents()
        time.sleep(0.005)
    assert bridge.agentAccountStatus["verificationUrl"] == (
        "https://example.test/device"
    )
    assert bridge.agentAccountStatus["userCode"] == "ABCD-EFGH"
    assert bridge.cancelAgentAccountLogin()
    assert bridge.agentAccountStatus["phase"] == "cancelling"
    deadline = time.monotonic() + 3
    while (
        runner.is_running(AGENT_ACCOUNT_LOGIN_TASK)
        or bridge.agentAccountStatus["phase"] != "cancelled"
    ) and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()

    assert bridge.agentAccountStatus["phase"] == "cancelled"
    assert bridge.agentAccountStatus["active"] is False
    assert runtime.cancel_calls >= 1
    assert system.toasts[-1][0] == "info"
    assert errors == []
    runner.wait_for_done(3_000)


def test_agent_account_primary_text_is_localized_and_raw_errors_stay_technical() -> None:
    from PySide6.QtCore import QObject, Signal

    from lumina_lite.companion.agent_account import AgentAccountStatus
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.qml_connections_bridge import QmlConnectionsBridge
    from lumina_lite.desktop.settings_controller import DesktopSettingsController

    class System(QObject):
        languageChanged = Signal()

        def __init__(self) -> None:
            super().__init__()
            self.i18n = translator("zh-CN")

        def show_toast(self, kind: str, title: str, message: str) -> None:
            del kind, title, message

        def set_language(self, language: str) -> None:
            self.i18n = translator(language)
            self.languageChanged.emit()

    class Runtime:
        config = AppConfig(
            agent=AgentSection(
                mode="agent",
                cli_id="codex_cli",
                auth_mode="account",
            )
        )

    class Runner:
        def is_running(self, _token: str) -> bool:
            return False

        def start(self, _token: str, _work: object, _callback: object) -> None:
            raise AssertionError("No background task expected")

    system = System()
    runtime = Runtime()
    runner = Runner()
    controller = DesktopSettingsController(
        runtime=runtime,  # type: ignore[arg-type]
        translator=lambda: system.i18n,
        start_task=runner.start,
        is_task_running=runner.is_running,
        emit_options_changed=lambda: bridge.notify_options_changed(),
    )
    bridge = QmlConnectionsBridge(
        runtime=runtime,  # type: ignore[arg-type]
        system=system,  # type: ignore[arg-type]
        task_runner=runner,  # type: ignore[arg-type]
        controller=controller,
        configuration=object(),  # type: ignore[arg-type]
        refresh_capabilities=lambda: None,
    )
    controller.apply_agent_account_status(
        AgentAccountStatus(
            cli_id="codex_cli",
            phase="error",
            reason_code="account_login_failed",
            error="RAW_BACKEND_FAILURE",
            message="RAW_BACKEND_MESSAGE",
        )
    )

    zh = bridge.agentAccountStatus
    assert zh["phaseText"] == "登录出错"
    assert zh["reasonText"] == "专用账号登录没有完成，请查看技术详情后重试。"
    assert zh["technicalDetail"] == "RAW_BACKEND_FAILURE"
    assert "RAW_BACKEND_MESSAGE" not in str(zh)
    system.set_language("en-US")
    en = bridge.agentAccountStatus
    assert en["phaseText"] == "Login error"
    assert "dedicated-account login did not finish" in en["reasonText"]
    assert en["technicalDetail"] == "RAW_BACKEND_FAILURE"


def test_permission_producer_reaches_localized_bridge_and_task_errors_stay_in_logs(
    tmp_path: Path,
) -> None:
    import queue

    from PySide6.QtCore import QCoreApplication, QObject, Signal

    from lumina_lite.companion.agent_models import (
        CliPermissionQuestion,
        CliRunState,
    )
    from lumina_lite.companion.agent_permissions import CliPermissionCoordinator
    from lumina_lite.companion.events import RuntimeEvent
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.qml_agent_bridge import QmlAgentBridge
    from lumina_lite.desktop.task_runner import DesktopTaskRunner
    from lumina_lite.shutdown import ShutdownDeadline

    app = QCoreApplication.instance() or QCoreApplication([])

    class System(QObject):
        languageChanged = Signal()

        def __init__(self) -> None:
            super().__init__()
            self.i18n = translator("zh-CN")

        def set_language(self, language: str) -> None:
            self.i18n = translator(language)
            self.languageChanged.emit()

        def show_toast(self, kind: str, title: str, message: str) -> None:
            del kind, title, message

    class Runtime:
        config = AppConfig(
            app=AppSection(language="zh-CN"),
            agent=AgentSection(mode="agent", workspace_root=tmp_path),
        )

        def __init__(self) -> None:
            self.coordinator: CliPermissionCoordinator | None = None
            self.task_records: dict[str, dict[str, object]] = {}

        def answer_agent_permission(self, question_id: str, answer: str) -> bool:
            assert self.coordinator is not None
            return self.coordinator.answer(question_id, answer)

        def active_agent_tasks(self) -> list[dict[str, object]]:
            return [
                dict(item)
                for item in self.task_records.values()
                if item.get("status")
                not in {"completed", "failed", "cancelled", "interrupted"}
            ]

        def agent_task_history(
            self,
            *,
            page: int,
            page_size: int,
        ) -> dict[str, object]:
            items = [
                dict(item)
                for item in self.task_records.values()
                if item.get("status")
                in {"completed", "failed", "cancelled", "interrupted"}
            ]
            items.sort(
                key=lambda item: str(item.get("created_at") or ""),
                reverse=True,
            )
            start = (page - 1) * page_size
            page_items = items[start : start + page_size]
            return {
                "items": page_items,
                "page": page,
                "page_size": page_size,
                "total": len(items),
                "has_previous": page > 1,
                "has_next": start + len(page_items) < len(items),
            }

    class Process:
        def poll(self):
            return None

    runtime = Runtime()
    system = System()
    task_runner = DesktopTaskRunner(lambda error: pytest.fail(error))
    bridge = QmlAgentBridge(
        runtime=runtime,  # type: ignore[arg-type]
        system=system,  # type: ignore[arg-type]
        turn_running=lambda: False,
        save_settings=lambda _patch: True,
        append_system_message=lambda _message: None,
        task_runner=task_runner,
    )
    events = EventBus()
    coordinator = CliPermissionCoordinator(
        engine="Codex CLI",
        events=events,
        workspace_root=tmp_path,
        allow_shell=True,
        permission_mode="ask",
    )
    runtime.coordinator = coordinator
    captured: dict[str, dict[str, object]] = {}

    def consume(event) -> None:
        bridge.handle_event(event)
        captured["zh"] = dict(bridge.permissionPrompt)
        system.set_language("en-US")
        captured["en"] = dict(bridge.permissionPrompt)
        bridge.answerPermission("yes")

    events.subscribe(consume)
    answer = coordinator.resolve_answer(
        question=CliPermissionQuestion(
            question_id="permission-real-chain",
            text="后端原始中文问题",
            tool="shell",
            tool_input={"command": "echo ok"},
            options=["一次允许", "拒绝"],
            protocol="line_answer",
            detail="echo ok",
        ),
        deadline=time.monotonic() + 1,
        stdout_queue=queue.Queue(),
        stderr_queue=queue.Queue(),
        state=CliRunState(),
        proc=Process(),  # type: ignore[arg-type]
        execution_cancelled=lambda: False,
        drain_stream=lambda _stream, _state: None,
    )

    assert answer == "yes"
    assert captured["zh"]["message"] == "是否允许 Codex CLI 执行这条命令？"
    assert captured["zh"]["options"] == [
        {"label": "允许一次", "value": "yes"},
        {"label": "拒绝", "value": "no"},
    ]
    assert captured["en"]["message"] == "Allow Codex CLI to run this command?"
    assert captured["en"]["options"] == [
        {"label": "Allow once", "value": "yes"},
        {"label": "Deny", "value": "no"},
    ]
    assert "后端原始中文问题" not in captured["en"]["message"]
    assert "Raw CLI request: 后端原始中文问题" in captured["en"]["detail"]
    assert bridge.permissionPrompt == {}

    bridge.handle_event(
        RuntimeEvent(
            EventType.AGENT_TASK_STATUS_CHANGED,
            {
                "task_id": "task-localized",
                "goal": "Background task",
                "status": "running",
                "phase_code": "running",
                "error": "RAW_TECHNICAL_FAILURE",
                "created_at": "2026-07-28T00:00:00+00:00",
            },
        )
    )
    running = bridge.activeAgentTasks[0]
    assert running["stage_label"] == "Agent is working"
    assert running["display_summary"] == "Agent is working"
    assert "正在执行后端步骤" not in str(running)
    assert "RAW_TECHNICAL_FAILURE" not in str(running["display_summary"])
    failed_snapshot = {
        "task_id": "task-localized",
        "goal": "Background task",
        "status": "failed",
        "phase_code": "failed",
        "error": "RAW_TECHNICAL_FAILURE",
        "created_at": "2026-07-28T00:00:00+00:00",
    }
    runtime.task_records["task-localized"] = failed_snapshot
    bridge.handle_event(
        RuntimeEvent(
            EventType.AGENT_TASK_STATUS_CHANGED,
            failed_snapshot,
        )
    )
    deadline = time.monotonic() + 3
    while bridge.agentTaskHistoryLoading and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert not bridge.agentTaskHistoryLoading
    failed = bridge.agentTaskHistory[0]
    assert failed["stage_label"] == "Task did not finish"
    assert failed["display_summary"] == (
        "The task did not finish. Technical errors were recorded in the log."
    )
    assert "RAW_TECHNICAL_FAILURE" not in failed["display_summary"]
    system.set_language("zh-CN")
    assert bridge.agentTaskHistory[0]["stage_label"] == "任务未能完成"
    bridge.request_shutdown()
    task_runner.request_shutdown()
    assert bridge.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(3_000)
    ).ok
    assert task_runner.wait_for_done(3_000)


def test_connection_failure_uses_stable_reason_code_in_both_languages() -> None:
    from PySide6.QtCore import QObject, Signal

    from lumina_lite.connection_verification import ConnectionTestResult
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.qml_connections_bridge import QmlConnectionsBridge

    class System(QObject):
        languageChanged = Signal()

        def __init__(self, language: str) -> None:
            super().__init__()
            self.i18n = translator(language)
            self.toasts: list[tuple[str, str, str]] = []

        def show_toast(self, kind: str, title: str, message: str) -> None:
            self.toasts.append((kind, title, message))

    class Runtime:
        config = AppConfig()

    class Runner:
        def is_running(self, _token: str) -> bool:
            return False

        def start(self, _token: str, _work: object, _callback: object) -> None:
            raise AssertionError("No background task expected")

    class Controller:
        @staticmethod
        def provider_snapshot() -> dict[str, object]:
            return {
                "profiles": [],
                "definitions": [],
                "clis": [],
                "connectionItems": [],
            }

    for language, expected in (
        ("zh-CN", "服务拒绝了当前凭据"),
        ("en-US", "service rejected the credential"),
    ):
        system = System(language)
        bridge = QmlConnectionsBridge(
            runtime=Runtime(),  # type: ignore[arg-type]
            system=system,  # type: ignore[arg-type]
            task_runner=Runner(),  # type: ignore[arg-type]
            controller=Controller(),  # type: ignore[arg-type]
            configuration=object(),  # type: ignore[arg-type]
            refresh_capabilities=lambda: None,
        )
        received: list[tuple[bool, str]] = []
        bridge.connectionTestFinished.connect(
            lambda ok, message, target=received: target.append((ok, message))
        )
        bridge._connection_tests_active = 1
        bridge._finish_connection_test(
            ConnectionTestResult(
                ok=False,
                endpoint="https://example.test/v1",
                reason="RAW_UPSTREAM_CREDENTIAL_ERROR",
                reason_code="authentication",
                status_code=401,
            )
        )

        assert received and received[-1][0] is False
        assert expected in received[-1][1]
        assert "RAW_UPSTREAM_CREDENTIAL_ERROR" not in received[-1][1]
        assert system.toasts[-1][2] == received[-1][1]


def test_tts_guard_is_released_only_by_the_matching_terminal_event() -> None:
    from PySide6.QtCore import QCoreApplication

    from lumina_lite.companion.events import RuntimeEvent
    from lumina_lite.desktop.i18n import translator
    from lumina_lite.desktop.qml_conversation_bridge import QmlConversationBridge
    from lumina_lite.desktop.task_runner import DesktopTaskRunner
    from lumina_lite.shutdown import ShutdownDeadline

    app = QCoreApplication.instance() or QCoreApplication([])

    class Runtime:
        config = AppConfig(providers=ProvidersSection(stt="none", tts="none"))

        def __init__(self) -> None:
            self.cancel_audio_calls = 0

        def recent_history(self, _limit: int, *, before=None):
            del before
            return []

        def history_dates(self):
            return []

        def history_for_date(self, _day: str, *, limit: int, before=None):
            del limit, before
            return {"items": [], "next_before": "", "has_more": False}

        def cancel_audio(self) -> None:
            self.cancel_audio_calls += 1

        def cancel_stt(self) -> None:
            return None

        def return_avatar_idle(self) -> None:
            return None

    class System:
        i18n = translator("zh-CN")

        def show_toast(self, kind: str, title: str, message: str) -> None:
            del kind, title, message

    runtime = Runtime()
    runner = DesktopTaskRunner(lambda error: pytest.fail(error))
    bridge = QmlConversationBridge(
        runtime=runtime,  # type: ignore[arg-type]
        system=System(),  # type: ignore[arg-type]
        task_runner=runner,
        character_name=lambda: "夜希",
        agent_mode=lambda: False,
    )
    bridge.handle_event(
        RuntimeEvent(EventType.TTS_STARTED, {"generation": 7})
    )
    assert bridge.speechActive
    assert bridge._voice_input._input_suppressed is True

    bridge.handle_event(
        RuntimeEvent(
            EventType.TTS_FINISHED,
            {
                "generation": 7,
                "chunk_index": 3,
                "chunk_count": 3,
                "utterance_finished": False,
                "cancelled": False,
            },
        )
    )
    app.processEvents()
    assert bridge.speechActive
    assert bridge._voice_input._input_suppressed is True
    bridge.handle_event(
        RuntimeEvent(
            EventType.TTS_FINISHED,
            {
                "generation": 6,
                "utterance_finished": True,
                "cancelled": True,
            },
        )
    )
    app.processEvents()
    assert bridge.speechActive

    bridge.stopSpeech()
    assert runtime.cancel_audio_calls == 1
    assert bridge.speechActive
    assert bridge._voice_input._input_suppressed is True
    bridge.handle_event(
        RuntimeEvent(
            EventType.TTS_FINISHED,
            {
                "generation": 7,
                "utterance_finished": True,
                "cancelled": True,
            },
        )
    )
    deadline = time.monotonic() + 1
    while bridge.speechActive and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)

    assert bridge.speechActive is False
    assert bridge._voice_input._input_suppressed is False
    bridge.request_shutdown()
    assert bridge.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(3_000)
    ).ok
    runner.wait_for_done(3_000)


def test_dialog_focusable_fields_have_direct_accessible_names_or_buddies() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml"
    assert "Accessible.name: label" in (
        root / "components/IconButton.qml"
    ).read_text(encoding="utf-8")
    assert "Accessible.name: text" in (
        root / "components/PrimaryButton.qml"
    ).read_text(encoding="utf-8")
    assert "label: root.label" in (
        root / "components/LabeledField.qml"
    ).read_text(encoding="utf-8")
    assert "accessibleName: root.label" in (
        root / "components/LabeledCombo.qml"
    ).read_text(encoding="utf-8")
    overlay_shell = (root / "components/OverlayShell.qml").read_text(
        encoding="utf-8"
    )
    assert "Accessible.role: Accessible.Dialog" in overlay_shell
    assert "Keys.onPressed" in overlay_shell
    assert "Qt.Key_Escape" in overlay_shell
    assert "nextItemInFocusChain" in overlay_shell
    for relative_path in (
        "views/MemoryView.qml",
        "views/SettingsView.qml",
        "views/ConnectionsProfileList.qml",
        "views/HistoryView.qml",
        "components/MotionDrawer.qml",
    ):
        source = (root / relative_path).read_text(encoding="utf-8")
        assert "Accessible.name:" in source, relative_path


def test_overlay_shell_is_an_accessible_modal_keyboard_boundary() -> None:
    script = r'''
from pathlib import Path

from PySide6.QtCore import QObject, Property, Qt, QUrl, Slot
from PySide6.QtGui import QAccessible, QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtTest import QTest


class System(QObject):
    @Slot(str, result=str)
    def tr(self, key):
        return {"common.close": "Close"}.get(key, key)


class Bridge(QObject):
    def __init__(self):
        super().__init__()
        self._system = System()

    @Property(QObject, constant=True)
    def system(self):
        return self._system


def belongs_to(item, ancestor):
    candidate = item
    while candidate is not None:
        if candidate == ancestor:
            return True
        candidate = candidate.parent()
    return False


app = QGuiApplication.instance() or QGuiApplication([])
engine = QQmlEngine()
bridge = Bridge()
engine.rootContext().setContextProperty("bridge", bridge)
components_url = QUrl.fromLocalFile(
    str((Path.cwd() / "lumina_lite/desktop/qml/components").resolve())
).toString()
source = f"""
import QtQuick
import QtQuick.Controls
import "{components_url}" as Components

ApplicationWindow {{
    id: window
    visible: true
    width: 600
    height: 420
    property int closeCount: 0

    Button {{
        id: behindButton
        objectName: "behindButton"
        text: "Behind"
        anchors.bottom: parent.bottom
    }}

    Components.OverlayShell {{
        id: dialog
        objectName: "testOverlay"
        anchors.fill: parent
        title: "Settings"
        subtitle: "Preferences"
        onCloseRequested: window.closeCount += 1
        contentItem: [
            Column {{
                anchors.fill: parent
                anchors.margins: 24
                TextField {{ objectName: "firstField"; text: "First" }}
                TextField {{ objectName: "lastField"; text: "Last" }}
            }}
        ]
    }}

    Component.onCompleted: behindButton.forceActiveFocus()
}}
"""
component = QQmlComponent(engine)
component.setData(source.encode("utf-8"), QUrl())
assert not component.isError(), [error.toString() for error in component.errors()]
window = component.create()
assert window is not None, [error.toString() for error in component.errors()]
for _ in range(4):
    app.processEvents()
overlay = window.findChild(QObject, "testOverlay")
behind = window.findChild(QObject, "behindButton")
assert overlay is not None and behind is not None
interface = QAccessible.queryAccessibleInterface(overlay)
assert interface is not None
assert interface.role() == QAccessible.Role.Dialog
assert interface.text(QAccessible.Text.Name) == "Settings"
assert belongs_to(app.focusObject(), overlay)
assert not bool(behind.property("activeFocus"))

for index in range(8):
    QTest.keyClick(window, Qt.Key_Tab)
    app.processEvents()
    focused = app.focusObject()
    assert belongs_to(focused, overlay), (
        index,
        focused.objectName() if focused is not None else "none",
    )
QTest.keyClick(window, Qt.Key_Tab, Qt.ShiftModifier)
app.processEvents()
assert belongs_to(app.focusObject(), overlay)
QTest.keyClick(window, Qt.Key_Escape)
app.processEvents()
assert window.property("closeCount") == 1
window.close()
window.deleteLater()
app.processEvents()
print("accessible-overlay-boundary-ok")
'''
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env={
            **os.environ,
            "QT_QPA_PLATFORM": "offscreen",
            "QML_DISABLE_DISK_CACHE": "1",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "accessible-overlay-boundary-ok" in result.stdout


def test_bounded_text_area_preserves_existing_suffix_and_enforces_limit_changes() -> None:
    script = r'''
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine

app = QGuiApplication.instance() or QGuiApplication([])
engine = QQmlEngine()
components_url = QUrl.fromLocalFile(
    str((Path.cwd() / "lumina_lite/desktop/qml/components").resolve())
).toString()
source = f"""
import QtQuick
import QtQuick.Controls
import \"{components_url}\" as Components

Item {{
    property string replacementResult: ""
    property string reducedResult: ""
    property string initialOverflowResult: ""

    Components.BoundedTextArea {{
        id: field
        characterLimit: 10
    }}

    Component.onCompleted: {{
        field.text = "abcdefghij"
        field.text = "abcWXYZfghij"
        replacementResult = field.text
        field.characterLimit = 6
        reducedResult = field.text
        field.text = ""
        field.characterLimit = 4
        field.text = "123456"
        initialOverflowResult = field.text
    }}
}}
"""
component = QQmlComponent(engine)
component.setData(source.encode("utf-8"), QUrl())
assert not component.isError(), [error.toString() for error in component.errors()]
root = component.create()
assert root is not None, [error.toString() for error in component.errors()]
app.processEvents()
assert root.property("replacementResult") == "abcWXfghij"
assert root.property("reducedResult") == "abcWXf"
assert root.property("initialOverflowResult") == "1234"
'''
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_labeled_qml_controls_expose_names_and_follow_the_keyboard_focus_chain() -> None:
    script = r'''
import os
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QUrl
from PySide6.QtGui import QAccessible, QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtTest import QTest

app = QGuiApplication.instance() or QGuiApplication([])
engine = QQmlEngine()
components_url = QUrl.fromLocalFile(
    str((Path.cwd() / "lumina_lite/desktop/qml/components").resolve())
).toString()
source = f"""
import QtQuick
import QtQuick.Controls
import \"{components_url}\" as Components

ApplicationWindow {{
    id: window
    visible: true
    width: 400
    height: 300

    Column {{
        anchors.fill: parent
        Components.LabeledField {{
            id: nameField
            width: 300
            label: "Name"
        }}
        Components.LabeledCombo {{
            id: voiceCombo
            width: 300
            label: "Voice"
            model: ["A", "B"]
        }}
        Components.LabeledSlider {{
            id: warmthSlider
            width: 300
            label: "Warmth"
        }}
    }}

    Component.onCompleted: {{
        nameField.field.objectName = "fieldControl"
        voiceCombo.combo.objectName = "comboControl"
        warmthSlider.control.objectName = "sliderControl"
        nameField.field.forceActiveFocus()
    }}
}}
"""
component = QQmlComponent(engine)
component.setData(source.encode("utf-8"), QUrl())
assert not component.isError(), [error.toString() for error in component.errors()]
window = component.create()
assert window is not None
app.processEvents()
controls = [
    window.findChild(QObject, "fieldControl"),
    window.findChild(QObject, "comboControl"),
    window.findChild(QObject, "sliderControl"),
]
assert all(control is not None for control in controls)
assert [
    QAccessible.queryAccessibleInterface(control).text(QAccessible.Text.Name)
    for control in controls
] == ["Name", "Voice", "Warmth"]
assert [bool(control.property("activeFocus")) for control in controls] == [
    True,
    False,
    False,
]
QTest.keyClick(window, Qt.Key_Tab)
app.processEvents()
assert [bool(control.property("activeFocus")) for control in controls] == [
    False,
    True,
    False,
]
QTest.keyClick(window, Qt.Key_Tab)
app.processEvents()
assert [bool(control.property("activeFocus")) for control in controls] == [
    False,
    False,
    True,
]
window.close()
window.deleteLater()
app.processEvents()
print("accessible-qml-focus-chain-ok")
'''
    env = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "QML_DISABLE_DISK_CACHE": "1",
    }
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
    assert "accessible-qml-focus-chain-ok" in result.stdout


def test_transcript_store_reduces_history_and_live_events_without_overwrite() -> None:
    from lumina_lite.desktop.message_store import ConversationTranscriptStore

    changes: list[bool] = []
    store = ConversationTranscriptStore(lambda: changes.append(True))
    store.append(
        speaker="夜希",
        content="",
        role="assistant",
        state="typing",
        message_id="message_a",
        turn_id="turn_a",
    )
    store.append(
        speaker="夜希",
        content="第二条",
        role="assistant",
        message_id="message_b",
        turn_id="turn_b",
    )
    store.append(
        speaker="夜希",
        content="",
        role="assistant",
        state="typing",
        message_id="message_c",
        turn_id="turn_c",
    )
    store.replace_latest_history(
        [
            {
                "speaker": "我",
                "content": "旧消息",
                "role": "user",
                "turn_id": "turn_old",
            },
            {
                "speaker": "夜希",
                "content": "会被实时版本覆盖",
                "role": "assistant",
                "turn_id": "turn_a",
            },
        ]
    )

    assert store.update_assistant("message_a", "第一条") is True
    assert store.update_assistant("missing", "不能串到最后一条") is False
    assert store.remove_pending_assistant("turn_a") is False
    assert store.remove_pending_assistant("turn_c") is True
    assert [item["content"] for item in store.snapshot()] == [
        "旧消息",
        "第一条",
        "第二条",
    ]
    assert all(item.get("state") != "typing" for item in store.snapshot())
    assert len(changes) == 6


def test_chat_presentation_downgrades_images_without_losing_markdown_links() -> None:
    from lumina_lite.desktop.message_store import present_chat_markdown

    source = (
        "**bold** [docs](https://example.test/docs)\n"
        "![remote](https://example.test/huge.png)\n"
        "![local](file:///D:/huge.png)\n"
        "![diagram][img]\n"
        "[img]: https://example.test/diagram.png\n"
        r"\![escaped](https://example.test/escaped.png)"
        "\n"
        '<IMG class="hero" SRC="https://example.test/raw.png">'
    )

    presented = present_chat_markdown(source)

    assert "**bold** [docs](https://example.test/docs)" in presented
    assert "[remote](https://example.test/huge.png)" in presented
    assert "[local](file:///D:/huge.png)" in presented
    assert "[diagram][img]" in presented
    assert "[img]: https://example.test/diagram.png" in presented
    assert r"\![escaped](https://example.test/escaped.png)" in presented
    assert "![remote]" not in presented
    assert "![local]" not in presented
    assert "![diagram]" not in presented
    assert '<IMG class="hero"' not in presented
    assert (
        "&lt;IMG class=&quot;hero&quot; "
        "SRC=&quot;https://example.test/raw.png&quot;&gt;"
    ) in presented


def test_delayed_history_snapshot_cannot_erase_real_runtime_events() -> None:
    script = r'''
import time
from pathlib import Path
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication
from lumina_lite.companion.events import EventType,RuntimeEvent
from lumina_lite.config.models import AppConfig,AppSection
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.qml_bridge import QmlBridge
from lumina_lite.shutdown import ShutdownDeadline

class DelayedHistoryRuntime:
    def __init__(self): self.config=AppConfig(app=AppSection(data_dir=Path.cwd()/".tmp-timeline-race"))
    def recent_history(self,limit,*,before=None):
        time.sleep(.3)
        return [{"id":"turn_old","time":"2026-07-17T00:00:00+00:00","user_message":"旧问题","assistant_message":"旧回答"}]
    def history_dates(self): return []
    def history_for_date(self,day,*,limit,before=None): return {"items":[],"next_before":"","has_more":False}
    def memory_snapshot(self): return {}
    def conversation_curation_recovery(self): return {"required":False,"count":0,"reason_codes":[]}
    def memory_items_page(self,**kwargs): return {"items":[],"page":kwargs.get("page",1),"page_size":kwargs.get("page_size",50),"total":0,"has_previous":False,"has_next":False}
    def clear_config_recovery_status(self): pass
    def cancel_audio(self): pass

app=QApplication.instance() or QApplication([]);runtime=DelayedHistoryRuntime();playback=AvatarPlaybackController();bridge=QmlBridge(runtime=runtime,playback=playback)
turn_id="turn_live";message_id="message_live"
for event in (
    RuntimeEvent(EventType.TURN_STARTED,{"turn_id":turn_id}),
    RuntimeEvent(EventType.USER_MESSAGE_RECORDED,{"turn_id":turn_id,"content":"实时问题"}),
    RuntimeEvent(EventType.ASSISTANT_MESSAGE_STARTED,{"turn_id":turn_id,"message_id":message_id}),
    RuntimeEvent(EventType.ASSISTANT_MESSAGE_DELTA,{"turn_id":turn_id,"message_id":message_id,"content":"实时回答"}),
    RuntimeEvent(EventType.ASSISTANT_MESSAGE_FINISHED,{"turn_id":turn_id,"message_id":message_id,"content":"实时回答"}),
): bridge.post_event(event)
deadline=time.time()+3
while time.time()<deadline:
    app.processEvents();time.sleep(.01)
    if [item["content"] for item in bridge.conversation.messages]==["旧问题","旧回答","实时问题","实时回答"]: break
assert [item["content"] for item in bridge.conversation.messages]==["旧问题","旧回答","实时问题","实时回答"],bridge.conversation.messages
playback.stop()
bridge.request_shutdown()
assert bridge.wait_for_shutdown(
    ShutdownDeadline.after_milliseconds(3_000)
).ok
QThreadPool.globalInstance().waitForDone(3000)
print("timeline-race-ok")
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
    assert "timeline-race-ok" in result.stdout


def test_chat_messages_are_read_only_mouse_selectable_markdown() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml"
    bubble = (root / "components/ChatBubble.qml").read_text(encoding="utf-8")

    assert 'objectName: "chatMessageBody"' in bubble
    assert "readOnly: true" in bubble
    assert "selectByMouse: true" in bubble
    assert "textFormat: TextEdit.MarkdownText" in bubble
    assert "onLinkActivated: link => bridge.system.openMessageLink(link)" in bubble


def test_agent_artifact_links_only_open_folders_inside_the_workspace(tmp_path: Path) -> None:
    from urllib.parse import quote

    from lumina_lite.desktop.qml_system_bridge import agent_artifact_folder_from_link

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
    from lumina_lite.desktop.qml_system_bridge import read_log_tail

    path = tmp_path / "lumina-lite.log"
    path.write_text("旧日志\n" * 40 + "最新完整日志\n", encoding="utf-8")

    text = read_log_tail(
        path,
        max_bytes=80,
        omitted_notice="… 已省略更早的内容 …",
    )

    assert "最新完整日志" in text
    assert "已省略更早" in text
    assert read_log_tail(tmp_path / "missing.log") == ""


def test_permission_dialog_uses_the_desktop_visual_hierarchy() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml"
    dialog = (root / "components/PermissionDialog.qml").read_text(encoding="utf-8")

    assert 'text: I18n.tr("main.agent_permission.eyebrow")' in dialog
    assert 'text: I18n.tr("main.agent_permission.action_detail")' in dialog
    assert 'text: I18n.tr("main.agent_permission.workspace")' in dialog
    assert 'objectName: "permissionPanel"' in dialog
    assert 'objectName: "permissionActionDetail"' in dialog
    assert 'objectName: "permissionWorkspacePath"' in dialog
    assert dialog.count("selectByMouse: true") == 2
    assert "RowLayout" in dialog
    assert "Layout.fillWidth: true" in dialog


def test_settings_and_model_routing_persist_without_save_buttons() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml/views"
    settings = (root / "SettingsView.qml").read_text(encoding="utf-8")
    settings_pages = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted(root.glob("Settings*Page.qml"))
    )
    connections = (root / "ConnectionsView.qml").read_text(encoding="utf-8")
    connection_panels = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted(root.glob("Connections*Panel.qml"))
    )

    assert "function scheduleSave(immediate)" in settings
    assert "function persist()" in settings
    assert (settings + settings_pages).count("scheduleSave(") >= 20
    assert 'text: I18n.tr("common.save")' not in settings
    assert "root.save()" not in settings
    assert "function saveRouting()" in connections
    assert (connections + connection_panels).count("saveRouting()") >= 3
    assert "function scheduleProfileSave()" in connections
    assert 'text: I18n.tr("common.save")' not in connections
    assert 'text: I18n.tr("connections.save_connection")' not in connections
    assert 'routingCliId === "claude_code" ? "plan"' not in connections


def test_connection_editor_exposes_advanced_fields_with_runtime_boundaries() -> None:
    from lumina_lite.desktop.connection_service import (
        ConnectionService,
        model_profile_from_editor_fields,
    )

    class Runtime:
        config = AppConfig()

    class CliCatalog:
        def snapshots(self) -> list[dict[str, object]]:
            return []

    snapshot = ConnectionService(
        Runtime(),  # type: ignore[arg-type]
        CliCatalog(),  # type: ignore[arg-type]
    ).snapshot()
    assert snapshot["boundaries"]["numeric"]["context_window_tokens"] == {
        "minimum": 2_048,
        "maximum": 4_194_304,
        "integer": True,
    }
    assert snapshot["boundaries"]["numeric"]["max_output_tokens"] == {
        "minimum": 256,
        "maximum": 1_048_576,
        "integer": True,
    }
    assert snapshot["boundaries"]["text"]["api_key"]["maxCharacters"] == 16_384
    assert snapshot["boundaries"]["text"]["heavy_model"]["maxCharacters"] == 512

    with pytest.raises(ValueError, match="2048"):
        model_profile_from_editor_fields(
            {
                "name": "Too small",
                "context_window_tokens": 2_047,
                "max_output_tokens": 2_048,
            },
            profile_id="too-small",
            default_name="Fallback",
        )

    qml_root = (
        Path(__file__).resolve().parents[1]
        / "lumina_lite/desktop/qml/views"
    )
    qml = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (
            qml_root / "ConnectionsView.qml",
            qml_root / "ConnectionsProfileEditor.qml",
        )
    )
    assert 'objectName: "connectionAdvancedToggle"' in qml
    assert 'objectName: "contextTokensField"' in qml
    assert 'objectName: "outputTokensField"' in qml
    assert "id: heavyModel" in qml
    assert "id: balancedModel" in qml
    assert "id: lightModel" in qml
    assert "id: subagentModel" in qml
    assert "id: effortLevel" in qml
    assert "TextField { id: contextTokens; visible: false }" not in qml
    assert "function validateProfileFields()" in qml


def test_qml_settings_expose_character_voice_microphone_and_background_controls() -> None:
    root = Path(__file__).resolve().parents[1]
    settings_root = root / "lumina_lite/desktop/qml/views"
    settings = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (
            settings_root / "SettingsView.qml",
            settings_root / "SettingsGeneralPage.qml",
            settings_root / "SettingsCharacterPage.qml",
            settings_root / "SettingsVoicePage.qml",
            settings_root / "SettingsAgentPage.qml",
        )
    )
    main = (root / "lumina_lite/desktop/qml/Main.qml").read_text(encoding="utf-8")

    assert 'objectName: "characterNameField"' in settings
    assert '"display_name": characterName.text.trim()' in settings
    assert 'objectName: "ttsVoiceCombo"' in settings
    assert "model: controller.voiceModel()" in settings
    assert 'objectName: "audioDeviceCombo"' in settings
    assert "model: controller.snapshot.audioDevices || []" in settings
    assert '"input_device_id": audioDevice.currentValue || ""' in settings
    assert "device_name" not in settings
    assert "sampleRate" not in settings
    assert "userId" not in settings
    assert 'id: sttDevice' in settings
    assert '"value":"cuda"' in settings
    assert 'visible: tts.currentValue === "edge"' in settings
    assert "model: controller.snapshot.agent.permission_options || []" in settings
    assert 'objectName: "agentPermissionExplanation"' in settings
    assert 'objectName: "agentPermissionDetail"' in settings
    assert "controller.selectedPermissionOption().detail" in settings
    assert 'I18n.trv("settings.permission_effective_for"' in settings
    assert 'I18n.tr("settings.permission_workspace_rule")' in settings
    assert 'snapshot.agent.cli_id === "claude_code"' not in settings
    assert 'objectName: "chooseBackgroundButton"' in settings
    assert 'objectName: "restoreBackgroundButton"' in settings
    assert "bridge.settings.chooseBackgroundImage(background.text)" in settings
    assert 'objectName: "clearHistoryButton"' in settings
    assert "danger: true" in settings
    assert "clearHistoryDialog.open()" in settings
    assert "bridge.conversation.clearConversationHistory()" in settings
    assert "bridge.system.openLogFolder()" in settings
    assert "bridge.system.openHistoryArchiveFolder()" in settings
    assert 'I18n.tr("settings.clear_history.confirm_message")' in settings
    assert "永久清除" not in settings
    assert "id: customBackground" in main
    assert "opacity: 0.16" not in main


def test_qml_exposes_searchable_live_log_view() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml"
    main = (root / "Main.qml").read_text(encoding="utf-8")
    log_view = (root / "views/LogView.qml").read_text(encoding="utf-8")

    assert 'window.showPrimaryOverlay("logs")' in main
    assert "LogView" in main
    assert "bridge.system.refreshLogs()" in log_view
    assert "bridge.system.logText" in log_view
    assert "bridge.system.openLogFolder()" in log_view
    assert "bridge.system.exportDiagnosticBundle()" in log_view
    assert "function findNext()" in log_view
    assert "interval: 1500" in log_view


def test_qml_first_run_diagnostics_are_persistent_and_rerunnable(tmp_path: Path) -> None:
    from lumina_lite.config.loader import load_config
    from lumina_lite.config.writer import save_config

    root = Path(__file__).resolve().parents[1]
    main = (root / "lumina_lite/desktop/qml/Main.qml").read_text(encoding="utf-8")
    settings = (root / "lumina_lite/desktop/qml/views/SettingsView.qml").read_text(encoding="utf-8")
    wizard = (root / "lumina_lite/desktop/qml/views/SetupWizard.qml").read_text(encoding="utf-8")
    assert "if (bridge.setup.required)" in main
    assert 'showPrimaryOverlay("setup")' in main
    assert "function pushOverlay(target)" in main
    assert "function closeOverlay()" in main
    assert "SetupWizard" in main
    assert "settings.run_diagnostics" in settings
    assert "bridge.setup.diagnosticSnapshot()" in wizard
    assert "bridge.setup.complete()" in wizard
    assert "bridge.connections.testActiveChatConnection()" in wizard
    assert "settings.permission_workspace_rule" in wizard

    config_path = tmp_path / "lumina-lite.toml"
    config = AppConfig(app=AppSection(data_dir=tmp_path, setup_completed=True))
    save_config(config, path=config_path)
    loaded = load_config(config_path)
    assert loaded.app.setup_completed is True


def test_existing_config_without_setup_flag_uses_current_default(tmp_path: Path) -> None:
    from lumina_lite.config.loader import load_config

    implicit_path = tmp_path / "implicit.toml"
    implicit_path.write_text(
        '[app]\nname = "Lumina Lite"\nlanguage = "zh-CN"\ndata_dir = "./data"\n',
        encoding="utf-8",
    )
    explicit_path = tmp_path / "explicit.toml"
    explicit_path.write_text(
        '[app]\nname = "Lumina Lite"\nlanguage = "zh-CN"\ndata_dir = "./data"\nsetup_completed = false\n',
        encoding="utf-8",
    )

    assert load_config(implicit_path).app.setup_completed is False
    assert load_config(explicit_path).app.setup_completed is False
    assert load_config(tmp_path / "brand-new.toml").app.setup_completed is False


def test_qml_settings_numbers_are_normalized_before_persistence() -> None:
    from lumina_lite.desktop.settings_controller import normalize_settings_patch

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


def test_language_change_moves_only_the_unchanged_default_edge_voice() -> None:
    from lumina_lite.config.models import AppSection, ProvidersSection
    from lumina_lite.desktop.settings_controller import (
        apply_language_voice_default,
    )

    current = AppConfig(
        app=AppSection(language="zh-CN"),
        providers=ProvidersSection(
            tts="edge",
            tts_voice="zh-CN-XiaoxiaoNeural",
        ),
    )
    migrated = apply_language_voice_default(
        {
            "app": {"language": "en-US"},
            "providers": {
                "tts": "edge",
                "tts_voice": "zh-CN-XiaoxiaoNeural",
            },
        },
        current,
    )
    assert migrated["providers"]["tts_voice"] == "en-US-JennyNeural"

    explicit = apply_language_voice_default(
        {
            "app": {"language": "en-US"},
            "providers": {
                "tts": "edge",
                "tts_voice": "zh-CN-YunxiNeural",
            },
        },
        current,
    )
    assert explicit["providers"]["tts_voice"] == "zh-CN-YunxiNeural"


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


def test_companion_system_prompt_can_be_empty_but_avatar_id_cannot() -> None:
    from lumina_lite.config.service import apply_config_patch

    config = AppConfig()
    updated = apply_config_patch(config, {"companion": {"system_prompt": ""}})

    assert updated.companion.system_prompt == ""
    with pytest.raises(ValueError, match="avatar_id must not be empty"):
        apply_config_patch(config, {"companion": {"avatar_id": ""}})


def test_subviews_do_not_offer_controls_without_a_real_runtime_effect() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite/desktop/qml"
    connections = (root / "views/ConnectionsView.qml").read_text(encoding="utf-8")
    connection_editor = (
        root / "views/ConnectionsProfileEditor.qml"
    ).read_text(encoding="utf-8")
    connection_routing = (
        root / "views/ConnectionsRoutingPanel.qml"
    ).read_text(encoding="utf-8")
    memory = (root / "views/MemoryView.qml").read_text(encoding="utf-8")
    motions = (root / "components/MotionDrawer.qml").read_text(encoding="utf-8")

    assert "function profileIsReadOnly()" in connections
    assert connection_editor.count("readOnly: controller.profileIsReadOnly()") >= 10
    assert "function onCliInstallFinished" in connections
    assert "root.refreshCatalogs()" in connections
    assert "bridge.connections.rescanCliCatalogs()" in connection_routing
    assert "function reconcileSelectedItem()" in memory
    assert "function onChanged()" in memory
    assert "model: bridge.avatar.motionOptions" in motions
    assert '"motion":"happy"' not in motions


def test_saved_api_key_is_masked_without_persisting_the_mask() -> None:
    from lumina_lite.desktop.connection_service import merge_provider_items
    from lumina_lite.desktop.qml_system_bridge import mask_api_key

    secret = "sk-1e358abcdefghijklmnopqrstuvdc0e"
    masked = mask_api_key(secret)
    assert masked.startswith("sk-1e358")
    assert masked.endswith("dc0e")
    assert set(masked[8:-4]) == {"*"}
    assert secret not in masked
    assert mask_api_key("short-key") == "*********"

    qml = (
        Path(__file__).resolve().parents[1]
        / "lumina_lite/desktop/qml/views/ConnectionsProfileEditor.qml"
    ).read_text(encoding="utf-8")
    assert '"api_key": storedApiKey.trim()' in qml
    assert '"api_key": apiKey.text.trim()' not in qml
    assert "apiKey.text = bridge.system.maskSecret(storedApiKey)" in qml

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
    bridge = (root / "lumina_lite/desktop/qml_avatar_bridge.py").read_text(
        encoding="utf-8"
    )
    assert 'objectName: "avatarFrameA"' in qml
    assert 'objectName: "avatarFrameB"' in qml
    assert "function presentFrame(frame)" in qml
    assert "function releaseFrames()" in qml
    assert "enabled: root.surfaceActive()" in qml
    assert qml.count("cache: false") == 2
    assert "onFrameChanged" in qml
    assert "opacity: status === Image.Ready ? 1 : 0" not in qml
    assert "frameChanged = Signal()" in bridge
    assert "metadataChanged = Signal()" in bridge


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
    assert 'label: I18n.tr("main.settings")' in main


def test_desktop_shell_shutdown_cancels_avatar_frame_loading_before_the_shared_wait(
    monkeypatch,
) -> None:
    import threading

    from PySide6.QtCore import QThreadPool
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication

    from lumina_lite.avatar.frame_cache import shared_image_cache
    from lumina_lite.desktop.app_shell import DesktopShell
    from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
    from lumina_lite.shutdown import ShutdownReport

    QApplication.instance() or QApplication([])
    load_started = threading.Event()
    release_load = threading.Event()

    def slow_load(_path) -> QImage:
        load_started.set()
        assert release_load.wait(3)
        return QImage(2, 2, QImage.Format.Format_ARGB32)

    monkeypatch.setattr(shared_image_cache, "load", slow_load)
    playback = AvatarPlaybackController()
    playback.set_frames(
        ["slow-frame.webp"],
        fps=8,
        frame_duration_ms=0,
        display_name="Avatar",
        motion="idle",
        loop=True,
        anchor_x=0.5,
        anchor_y=1.0,
    )
    try:
        assert load_started.wait(2)
        load_tasks = tuple(playback._load_tasks)
        assert len(load_tasks) == 1
        shutdown_calls: list[str] = []

        deadlines: list[object] = []

        class ControlWindow:
            def request_shutdown(self) -> None:
                shutdown_calls.append("desktop-request")
                assert load_tasks[0]._cancelled.is_set()

            def wait_for_shutdown(self, deadline) -> ShutdownReport:
                shutdown_calls.append("desktop-wait")
                deadlines.append(deadline)
                assert shutdown_calls[:2] == [
                    "desktop-request",
                    "runtime-prepare",
                ]
                release_load.set()
                return ShutdownReport()

        class Runtime:
            def prepare_for_shutdown(self) -> None:
                shutdown_calls.append("runtime-prepare")

            def request_shutdown(self) -> None:
                shutdown_calls.append("runtime-request")

            def wait_for_shutdown(self, deadline) -> ShutdownReport:
                shutdown_calls.append("runtime-wait")
                deadlines.append(deadline)
                return ShutdownReport()

        shell = DesktopShell.__new__(DesktopShell)
        shell.avatar_playback = playback
        shell.control_window = ControlWindow()
        shell.runtime = Runtime()
        shell._shutdown_report = None
        shell._shutdown_requested = False

        first_report = shell.shutdown()
        second_report = shell.shutdown()

        assert first_report.ok
        assert second_report is first_report
        assert shutdown_calls == [
            "desktop-request",
            "runtime-prepare",
            "desktop-wait",
            "runtime-request",
            "runtime-wait",
        ]
        assert deadlines[0] is deadlines[1]
    finally:
        release_load.set()
        assert QThreadPool.globalInstance().waitForDone(3_000)


def test_application_quit_coordinator_waits_again_then_commits_clean_shutdown() -> None:
    from PySide6.QtWidgets import QApplication

    from lumina_lite.desktop.quit_coordinator import ApplicationQuitCoordinator
    from lumina_lite.shutdown import ShutdownReport

    app = QApplication.instance() or QApplication([])
    calls: list[str] = []
    terminal_reports: list[ShutdownReport] = []
    reports = iter(
        (
            ShutdownReport(("agent-task",)),
            ShutdownReport(),
        )
    )

    coordinator = ApplicationQuitCoordinator(
        app=app,
        request_shutdown=lambda: calls.append("request"),
        wait_for_shutdown=lambda _deadline: next(reports),
        commit_quit=lambda: calls.append("commit"),
        language=lambda: "zh-CN",
        on_terminal=terminal_reports.append,
        timeout_ms=1,
        timeout_decision=lambda _report: "wait",
        show_progress=False,
    )

    coordinator.request_quit()
    coordinator._wait_cycle_started_at -= 1
    coordinator._poll_shutdown()
    assert coordinator.waiting
    assert not coordinator.committed
    coordinator._poll_shutdown()

    assert coordinator.committed
    assert calls == ["request", "commit"]
    assert terminal_reports == [ShutdownReport()]


def test_application_quit_coordinator_force_exit_reports_lingering_workers() -> None:
    from PySide6.QtWidgets import QApplication

    from lumina_lite.desktop.quit_coordinator import ApplicationQuitCoordinator
    from lumina_lite.shutdown import ShutdownReport

    app = QApplication.instance() or QApplication([])
    calls: list[str] = []
    terminal_reports: list[ShutdownReport] = []
    lingering = ShutdownReport(("speech-output", "agent-task"))
    coordinator = ApplicationQuitCoordinator(
        app=app,
        request_shutdown=lambda: calls.append("request"),
        wait_for_shutdown=lambda _deadline: lingering,
        commit_quit=lambda: calls.append("commit"),
        language=lambda: "en-US",
        on_terminal=terminal_reports.append,
        timeout_ms=1,
        timeout_decision=lambda _report: "force",
        show_progress=False,
    )

    coordinator.request_quit()
    coordinator._wait_cycle_started_at -= 1
    coordinator._poll_shutdown()

    assert coordinator.committed
    assert calls == ["request", "commit"]
    assert terminal_reports == [lingering]
