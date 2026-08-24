from __future__ import annotations

import threading
import weakref
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap

from lumina_lite.avatar.frame_cache import shared_image_cache
from lumina_lite.contracts.events import EventType, RuntimeEvent
from lumina_lite.desktop.avatar_frame_view import AvatarFrameView, parse_anchor
from lumina_lite.desktop.event_bridge import QtEventBridge

PlaceholderFactory = Callable[[str, str], QPixmap]
CacheValue = TypeVar("CacheValue")
MOTION_TRANSITION_MS = 160
FRAME_WINDOW_AHEAD = 10
FRAME_WINDOW_BEHIND = 2
DECODED_CACHE_MAX_FRAMES = FRAME_WINDOW_AHEAD + FRAME_WINDOW_BEHIND + 1
DECODED_CACHE_MAX_BYTES = 32 * 1024 * 1024
PIXMAP_CACHE_MAX_FRAMES = 6
PIXMAP_CACHE_MAX_BYTES = 16 * 1024 * 1024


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
        self._decoded_images: OrderedDict[str, QImage] = OrderedDict()
        self._pixmaps: OrderedDict[str, QPixmap] = OrderedDict()
        self._requested_paths: set[str] = set()
        self._desired_paths: set[str] = set()
        self._load_tasks: set[FrameLoadTask] = set()
        self._completion_emitted = False
        self._decode_pool = QThreadPool()
        self._decode_pool.setMaxThreadCount(2)
        self._bindings: dict[
            int,
            tuple[weakref.ReferenceType[AvatarFrameView], object, str | None],
        ] = {}
        self._managed_surfaces: dict[str, bool] = {}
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
        self._release_widget_images()

    def wait_for_done(self, timeout_ms: int) -> bool:
        return self._decode_pool.waitForDone(max(0, int(timeout_ms)))

    def register_surface(self, surface_id: str) -> None:
        normalized = surface_id.strip()
        if not normalized:
            raise ValueError("Avatar surface id cannot be empty.")
        if normalized in self._managed_surfaces:
            return
        self._managed_surfaces[normalized] = False
        if not self._timeline_active():
            self._suspend_inactive_timeline()

    def set_surface_active(self, surface_id: str, active: bool) -> None:
        normalized = surface_id.strip()
        if normalized not in self._managed_surfaces:
            self.register_surface(normalized)
        active = bool(active)
        if self._managed_surfaces[normalized] == active:
            return
        self._managed_surfaces[normalized] = active
        if not self._timeline_active():
            self._suspend_inactive_timeline()
            return
        self._display_current_frame()
        if self._widget_decode_active():
            self._request_frame_window()
        else:
            self._release_widget_images()
        self._start_timeline_if_needed()

    def bind_view(
        self,
        view: AvatarFrameView,
        placeholder_factory: PlaceholderFactory,
        *,
        surface_id: str | None = None,
    ) -> None:
        key = id(view)
        if surface_id is not None:
            self.register_surface(surface_id)
        try:
            placeholder_ref: object = weakref.WeakMethod(placeholder_factory)
        except TypeError:
            placeholder_ref = placeholder_factory
        self._bindings[key] = (weakref.ref(view), placeholder_ref, surface_id)
        view.destroyed.connect(lambda _object=None, key=key: self._bindings.pop(key, None))
        if self._binding_is_active(key):
            self._display_current_frame(binding_keys=(key,), emit_path=False)

    def post_event(self, event: RuntimeEvent) -> None:
        if event.type is EventType.AVATAR_MOTION_REQUESTED:
            self._event_bridge.post(event)

    def handle_event(self, event: RuntimeEvent) -> bool:
        if event.type is not EventType.AVATAR_MOTION_REQUESTED:
            return False
        payload = event.payload
        motion = str(payload.get("motion") or "idle")
        display_name = str(payload.get("display_name") or self._display_name).strip()
        frame_paths: object = payload.get("frame_paths") or []
        if not isinstance(frame_paths, list):
            frame_paths = []
        frame_path = str(payload.get("frame_path") or "")
        if not frame_paths and frame_path:
            frame_paths = [frame_path]
        anchor_x, anchor_y = parse_anchor(payload.get("anchor"))
        self.set_frames(
            [str(path) for path in frame_paths],
            fps=int(str(payload.get("fps") or 8)),
            frame_duration_ms=int(str(payload.get("frame_duration_ms") or 0)),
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
        self._completion_emitted = False
        self._motion_transition_pending = bool(
            self._frame_paths and self._has_presented_asset and motion != previous_motion
        )
        self._requested_paths.clear()
        self._desired_paths.clear()
        self._decoded_images.clear()
        self._pixmaps.clear()
        if self._frame_paths:
            interval_ms = (
                frame_duration_ms
                if frame_duration_ms > 0
                else int(1000 / max(1, fps))
            )
            self._frame_interval_ms = max(16, interval_ms)
        self.metadata_changed.emit(self._display_name, self._motion)
        if self._timeline_active():
            self._display_current_frame()
        if self._frame_paths and self._widget_decode_active():
            self._request_frame_window()
        self._start_timeline_if_needed()

    def _advance_frame(self) -> None:
        if not self._frame_paths or not self._timeline_active():
            self._frame_timer.stop()
            return
        next_index = self._frame_index + 1
        if next_index >= len(self._frame_paths):
            if not self._loop:
                self._frame_timer.stop()
                if not self._completion_emitted:
                    self._completion_emitted = True
                    self.motion_finished.emit(self._motion)
                return
            else:
                next_index = 0
        self._frame_index = next_index
        self._display_current_frame()
        if self._widget_decode_active():
            self._request_frame_window()

    def _display_current_frame(
        self,
        *,
        binding_keys: tuple[int, ...] | None = None,
        emit_path: bool = True,
    ) -> None:
        frame_path = self._frame_paths[self._frame_index] if self._frame_paths else ""
        if emit_path:
            self.frame_changed.emit(frame_path, self._anchor_x, self._anchor_y)
        pixmap = self._pixmaps.get(frame_path, QPixmap()) if frame_path else QPixmap()
        if frame_path and not pixmap.isNull():
            self._pixmaps.move_to_end(frame_path)
        if pixmap.isNull() and frame_path:
            image = self._decoded_images.get(frame_path)
            if image is not None and not image.isNull():
                self._decoded_images.move_to_end(frame_path)
                pixmap = QPixmap.fromImage(image)
                if not pixmap.isNull():
                    self._pixmaps[frame_path] = pixmap
                    self._pixmaps.move_to_end(frame_path)
                    self._trim_pixmap_cache(protected_path=frame_path)
        if frame_path and pixmap.isNull() and self._has_presented_asset:
            return
        transition = self._motion_transition_pending and not pixmap.isNull()
        keys = binding_keys or tuple(self._bindings)
        for key in keys:
            if not self._binding_is_active(key):
                continue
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
                if transition:
                    view.transition_to_frame(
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
        unique_paths = list(dict.fromkeys(frame_paths))
        if not unique_paths:
            return
        task = FrameLoadTask(generation, unique_paths)
        task.signals.image_ready.connect(self._accept_decoded_image)
        task.signals.finished.connect(self._finish_frame_load)
        self._load_tasks.add(task)
        self._decode_pool.start(task)

    def _accept_decoded_image(self, generation: int, frame_path: str, image: QImage) -> None:
        if generation != self._load_generation:
            return
        self._requested_paths.discard(frame_path)
        if frame_path not in self._desired_paths:
            return
        self._decoded_images.pop(frame_path, None)
        self._decoded_images[frame_path] = image
        self._trim_decoded_cache(
            protected_path=self._frame_paths[self._frame_index] if self._frame_paths else ""
        )
        current_path = self._frame_paths[self._frame_index] if self._frame_paths else ""
        if frame_path == current_path:
            self._display_current_frame(emit_path=False)
            self._start_timeline_if_needed()

    def _finish_frame_load(self, task: object) -> None:
        if isinstance(task, FrameLoadTask):
            self._load_tasks.discard(task)
            if task.generation == self._load_generation:
                self._requested_paths.difference_update(task.frame_paths)
                self._request_frame_window()

    def _cancel_load_tasks(self) -> None:
        for task in self._load_tasks:
            task.cancel()

    def _request_frame_window(self) -> None:
        if not self._widget_decode_active():
            return
        desired_paths = self._frame_window_paths()
        self._desired_paths = set(desired_paths)
        current_path = self._frame_paths[self._frame_index] if self._frame_paths else ""
        self._trim_decoded_cache(protected_path=current_path)
        missing_paths = [
            path
            for path in desired_paths
            if path not in self._decoded_images and path not in self._requested_paths
        ]
        if not missing_paths:
            return
        self._requested_paths.update(missing_paths)
        self._start_frame_load(self._load_generation, missing_paths)

    def _start_timeline_if_needed(self) -> None:
        timeline_required = len(self._frame_paths) > 1 or (
            len(self._frame_paths) == 1 and not self._loop
        )
        if not self._timeline_active() or not timeline_required:
            self._frame_timer.stop()
            self._timeline_started = False
            return
        current_path = self._frame_paths[self._frame_index]
        if (
            not self._managed_surfaces
            and self._widget_decode_active()
            and current_path not in self._decoded_images
        ):
            self._frame_timer.stop()
            self._timeline_started = False
            return
        self._timeline_started = True
        self._frame_timer.start(self._frame_interval_ms)

    def _timeline_active(self) -> bool:
        if not self._managed_surfaces:
            return True
        return any(self._managed_surfaces.values())

    def _binding_is_active(self, key: int) -> bool:
        binding = self._bindings.get(key)
        if binding is None:
            return False
        surface_id = binding[2]
        if surface_id is None:
            return True
        return self._managed_surfaces.get(surface_id, False)

    def _widget_decode_active(self) -> bool:
        if not self._managed_surfaces:
            return True
        return any(self._binding_is_active(key) for key in tuple(self._bindings))

    def _suspend_inactive_timeline(self) -> None:
        self._frame_timer.stop()
        self._timeline_started = False
        self._release_widget_images()

    def _release_widget_images(self) -> None:
        self._load_generation += 1
        self._cancel_load_tasks()
        self._requested_paths.clear()
        self._desired_paths.clear()
        self._decoded_images.clear()
        self._pixmaps.clear()
        shared_image_cache.clear()

    def _frame_window_paths(self) -> list[str]:
        frame_count = len(self._frame_paths)
        if frame_count == 0:
            return []
        indices = [self._frame_index]
        for offset in range(1, FRAME_WINDOW_AHEAD + 1):
            index = self._frame_index + offset
            if self._loop:
                index %= frame_count
            elif index >= frame_count:
                break
            indices.append(index)
        for offset in range(1, FRAME_WINDOW_BEHIND + 1):
            index = self._frame_index - offset
            if self._loop:
                index %= frame_count
            elif index < 0:
                break
            indices.append(index)
        return list(dict.fromkeys(self._frame_paths[index] for index in indices))

    def _trim_decoded_cache(self, *, protected_path: str) -> None:
        for frame_path in tuple(self._decoded_images):
            if frame_path not in self._desired_paths and frame_path != protected_path:
                self._decoded_images.pop(frame_path, None)
        self._trim_lru(
            self._decoded_images,
            max_items=DECODED_CACHE_MAX_FRAMES,
            max_bytes=DECODED_CACHE_MAX_BYTES,
            protected_path=protected_path,
            cost=_image_cost,
        )

    def _trim_pixmap_cache(self, *, protected_path: str) -> None:
        self._trim_lru(
            self._pixmaps,
            max_items=PIXMAP_CACHE_MAX_FRAMES,
            max_bytes=PIXMAP_CACHE_MAX_BYTES,
            protected_path=protected_path,
            cost=_pixmap_cost,
        )

    @staticmethod
    def _trim_lru(
        entries: OrderedDict[str, CacheValue],
        *,
        max_items: int,
        max_bytes: int,
        protected_path: str,
        cost: Callable[[CacheValue], int],
    ) -> None:
        while len(entries) > max_items or sum(cost(value) for value in entries.values()) > max_bytes:
            removable_path = next(
                (path for path in entries if path != protected_path),
                None,
            )
            if removable_path is None:
                return
            entries.pop(removable_path, None)

    def cache_metrics(self) -> dict[str, int]:
        return {
            "decoded_frames": len(self._decoded_images),
            "decoded_bytes": sum(_image_cost(image) for image in self._decoded_images.values()),
            "pixmap_frames": len(self._pixmaps),
            "pixmap_bytes": sum(_pixmap_cost(pixmap) for pixmap in self._pixmaps.values()),
        }


def _image_cost(image: QImage) -> int:
    if image.isNull():
        return 1
    return max(1, image.sizeInBytes())


def _pixmap_cost(pixmap: QPixmap) -> int:
    if pixmap.isNull():
        return 1
    bytes_per_pixel = max(1, (pixmap.depth() + 7) // 8)
    return max(1, pixmap.width() * pixmap.height() * bytes_per_pixel)
