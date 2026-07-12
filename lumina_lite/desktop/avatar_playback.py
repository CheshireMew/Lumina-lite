from __future__ import annotations

import threading
import weakref
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap

from lumina_lite.avatar.frame_cache import shared_image_cache
from lumina_lite.companion.events import EventType, RuntimeEvent
from lumina_lite.desktop.avatar_frame_view import AvatarFrameView, parse_anchor
from lumina_lite.desktop.event_bridge import QtEventBridge

PlaceholderFactory = Callable[[str, str], QPixmap]
MOTION_TRANSITION_MS = 160


class FrameLoadSignals(QObject):
    image_ready = Signal(int, str, QImage)
    finished = Signal(object)


class FrameLoadTask(QRunnable):
    def __init__(self, generation: int, frame_paths: list[str]) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self.generation = generation
        self.frame_paths = frame_paths
        self.signals = FrameLoadSignals()
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def run(self) -> None:
        try:
            for frame_path in self.frame_paths:
                if self._cancelled.is_set():
                    return
                image = shared_image_cache.load(Path(frame_path))
                if self._cancelled.is_set():
                    return
                try:
                    self.signals.image_ready.emit(self.generation, frame_path, image)
                except RuntimeError:
                    return
        finally:
            try:
                self.signals.finished.emit(self)
            except RuntimeError:
                pass


class AvatarPlaybackController(QObject):
    """Own the avatar timeline once and project each frame into bound views."""

    metadata_changed = Signal(str, str)
    frame_changed = Signal(str, float, float)
    motion_finished = Signal(str)

    def __init__(self, *, display_name: str = "Avatar", parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._display_name = display_name.strip() or "Avatar"
        self._motion = "idle"
        self._frame_paths: list[str] = []
        self._frame_index = 0
        self._frame_interval_ms = 125
        self._timeline_started = False
        self._loop = True
        self._anchor_x = 0.5
        self._anchor_y = 1.0
        self._has_presented_asset = False
        self._motion_transition_pending = False
        self._load_generation = 0
        self._decoded_images: dict[str, QImage] = {}
        self._pixmaps: dict[str, QPixmap] = {}
        self._load_tasks: set[FrameLoadTask] = set()
        self._bindings: dict[int, tuple[weakref.ReferenceType[AvatarFrameView], object]] = {}
        self._frame_timer = QTimer(self)
        self._frame_timer.timeout.connect(self._advance_frame)
        self._event_bridge = QtEventBridge(self)
        self._event_bridge.event_received.connect(self.handle_event)

    @property
    def display_name(self) -> str:
        return self._display_name

    @property
    def motion(self) -> str:
        return self._motion

    @property
    def frame_index(self) -> int:
        return self._frame_index

    def timer_is_active(self) -> bool:
        return self._frame_timer.isActive()

    def bound_view_count(self) -> int:
        return len(self._bindings)

    def stop(self) -> None:
        self._frame_timer.stop()
        self._load_generation += 1
        self._cancel_load_tasks()

    def bind_view(self, view: AvatarFrameView, placeholder_factory: PlaceholderFactory) -> None:
        key = id(view)
        try:
            placeholder_ref: object = weakref.WeakMethod(placeholder_factory)
        except TypeError:
            placeholder_ref = placeholder_factory
        self._bindings[key] = (weakref.ref(view), placeholder_ref)
        view.destroyed.connect(lambda _object=None, key=key: self._bindings.pop(key, None))
        self._display_current_frame(binding_keys=(key,))

    def post_event(self, event: RuntimeEvent) -> None:
        self._event_bridge.post(event)

    def handle_event(self, event: RuntimeEvent) -> bool:
        if event.type is not EventType.AVATAR_MOTION_REQUESTED:
            return False
        payload = event.payload
        motion = str(payload.get("motion") or "idle")
        display_name = str(payload.get("display_name") or self._display_name).strip()
        frame_paths = payload.get("frame_paths") or []
        if not isinstance(frame_paths, list):
            frame_paths = []
        frame_path = str(payload.get("frame_path") or "")
        if not frame_paths and frame_path:
            frame_paths = [frame_path]
        anchor_x, anchor_y = parse_anchor(payload.get("anchor"))
        self.set_frames(
            [str(path) for path in frame_paths],
            fps=int(payload.get("fps") or 8),
            frame_duration_ms=int(payload.get("frame_duration_ms") or 0),
            display_name=display_name or self._display_name,
            motion=motion,
            loop=bool(payload.get("loop", True)),
            anchor_x=anchor_x,
            anchor_y=anchor_y,
        )
        return True

    def set_frames(
        self,
        frame_paths: list[str],
        *,
        fps: int,
        frame_duration_ms: int,
        display_name: str,
        motion: str,
        loop: bool,
        anchor_x: float,
        anchor_y: float,
    ) -> None:
        self._frame_timer.stop()
        self._load_generation += 1
        self._cancel_load_tasks()
        previous_motion = self._motion
        self._display_name = display_name.strip() or self._display_name
        self._motion = motion
        self._loop = loop
        self._anchor_x = anchor_x
        self._anchor_y = anchor_y
        self._frame_paths = [path for path in frame_paths if path]
        self._frame_index = 0
        self._timeline_started = False
        self._motion_transition_pending = bool(
            self._frame_paths and self._has_presented_asset and motion != previous_motion
        )
        self._decoded_images.clear()
        self._pixmaps.clear()
        self.metadata_changed.emit(self._display_name, self._motion)
        self._display_current_frame()
        if self._frame_paths:
            self._start_frame_load(self._load_generation, self._frame_paths)
        if len(self._frame_paths) > 1:
            interval_ms = frame_duration_ms if frame_duration_ms > 0 else int(1000 / max(1, fps))
            self._frame_interval_ms = max(16, interval_ms)

    def _advance_frame(self) -> None:
        if not self._frame_paths:
            self._frame_timer.stop()
            return
        next_index = self._frame_index + 1
        if next_index >= len(self._frame_paths):
            if not self._loop:
                self._frame_timer.stop()
                self.motion_finished.emit(self._motion)
                return
            else:
                next_index = 0
        next_path = self._frame_paths[next_index]
        if next_path not in self._decoded_images:
            return
        self._frame_index = next_index
        self._display_current_frame()

    def _display_current_frame(self, *, binding_keys: tuple[int, ...] | None = None) -> None:
        frame_path = self._frame_paths[self._frame_index] if self._frame_paths else ""
        self.frame_changed.emit(frame_path, self._anchor_x, self._anchor_y)
        pixmap = self._pixmaps.get(frame_path, QPixmap()) if frame_path else QPixmap()
        if pixmap.isNull() and frame_path:
            image = self._decoded_images.get(frame_path)
            if image is not None and not image.isNull():
                pixmap = QPixmap.fromImage(image)
                if not pixmap.isNull():
                    self._pixmaps[frame_path] = pixmap
        if frame_path and pixmap.isNull() and self._has_presented_asset:
            return
        transition = self._motion_transition_pending and not pixmap.isNull()
        keys = binding_keys or tuple(self._bindings)
        for key in keys:
            binding = self._bindings.get(key)
            if binding is None:
                continue
            view = binding[0]()
            if view is None:
                self._bindings.pop(key, None)
                continue
            placeholder_ref = binding[1]
            placeholder_factory = (
                placeholder_ref() if isinstance(placeholder_ref, weakref.WeakMethod) else placeholder_ref
            )
            if not callable(placeholder_factory):
                self._bindings.pop(key, None)
                continue
            view_pixmap = pixmap
            if view_pixmap.isNull():
                view_pixmap = placeholder_factory(self._display_name, self._motion)
            try:
                transition_to_frame = getattr(view, "transition_to_frame", None)
                if transition and callable(transition_to_frame):
                    transition_to_frame(
                        view_pixmap,
                        self._anchor_x,
                        self._anchor_y,
                        duration_ms=MOTION_TRANSITION_MS,
                    )
                else:
                    view.set_frame(view_pixmap, self._anchor_x, self._anchor_y)
            except RuntimeError:
                self._bindings.pop(key, None)
        if not pixmap.isNull():
            self._has_presented_asset = True
            self._motion_transition_pending = False

    def _start_frame_load(self, generation: int, frame_paths: list[str]) -> None:
        task = FrameLoadTask(generation, list(dict.fromkeys(frame_paths)))
        task.signals.image_ready.connect(self._accept_decoded_image)
        task.signals.finished.connect(self._finish_frame_load)
        self._load_tasks.add(task)
        QThreadPool.globalInstance().start(task)

    def _accept_decoded_image(self, generation: int, frame_path: str, image: QImage) -> None:
        if generation != self._load_generation or frame_path not in self._frame_paths:
            return
        self._decoded_images[frame_path] = image
        current_path = self._frame_paths[self._frame_index] if self._frame_paths else ""
        if frame_path == current_path:
            self._display_current_frame()
            if not self._timeline_started and len(self._frame_paths) > 1:
                self._timeline_started = True
                self._frame_timer.start(self._frame_interval_ms)

    def _finish_frame_load(self, task: object) -> None:
        if isinstance(task, FrameLoadTask):
            self._load_tasks.discard(task)

    def _cancel_load_tasks(self) -> None:
        for task in self._load_tasks:
            task.cancel()
