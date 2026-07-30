from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from PySide6.QtCore import QUrl

from lumina_lite.atomic_io import atomic_write_bytes, atomic_write_json
from lumina_lite.avatar.geometry import clamp_unit, float_or_default
from lumina_lite.avatar.registry import (
    AvatarResolution,
    resolve_registered_avatar,
    resolve_startup_avatar,
)
from lumina_lite.avatar.sprite_player import SpritePlayer, motion_frame_paths
from lumina_lite.config.models import AppConfig
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads

logger = logging.getLogger("lumina_lite.desktop.avatar.presentation")
MAX_AVATAR_VIEW_STATE_BYTES = 256 * 1024
MOTION_PRESENTATION: dict[str, tuple[str, str]] = {
    "idle": ("Idle", "\uE10C"),
    "speaking": ("Speaking", "\uE720"),
    "listening": ("Listening", "\uE8F4"),
    "thinking": ("Thinking", "\uE945"),
    "happy": ("Happy", "\uE170"),
    "sad": ("Sad", "\uE11A"),
    "sleepy": ("Sleepy", "\uE708"),
    "wave": ("Wave", "\uE8FB"),
}


class AvatarViewStateTooLargeError(ValueError):
    pass


class AvatarRuntime(Protocol):
    @property
    def config(self) -> AppConfig:
        ...

    def play_avatar_motion(
        self,
        motion: str,
        *,
        loop: bool | None = None,
    ) -> int:
        ...

    def return_avatar_idle(self) -> None:
        ...


class AvatarPresentationController:
    """Owns QML-facing avatar metadata, preview motions, and view persistence."""

    def __init__(
        self,
        *,
        runtime: AvatarRuntime,
        playback: AvatarPlaybackController,
        emit_frame_changed: Callable[[], None],
        emit_metadata_changed: Callable[[], None],
        emit_view_state_changed: Callable[[], None] = lambda: None,
        avatar_resolution: AvatarResolution | None = None,
    ) -> None:
        self._runtime = runtime
        self._playback = playback
        self._emit_frame_changed = emit_frame_changed
        self._emit_metadata_changed = emit_metadata_changed
        self._emit_view_state_changed = emit_view_state_changed
        self._source = ""
        self._motion = "idle"
        self._anchor_x = 0.5
        self._anchor_y = 1.0
        self._tested_motion = ""
        self._avatar_resolution = (
            avatar_resolution
            or resolve_startup_avatar(
                runtime.config.companion.avatar_id
            )
        )
        self._view_state_error = ""
        self._view_state_recovery_path = ""
        self._state_path = runtime.config.app.data_dir / "avatar_view_state.json"
        playback.frame_changed.connect(self._handle_frame)
        playback.metadata_changed.connect(self._handle_metadata)
        playback.motion_finished.connect(self._handle_motion_finished)
        self._load_initial_source()

    @property
    def source(self) -> str:
        return self._source

    @property
    def motion(self) -> str:
        return self._motion

    @property
    def anchor_x(self) -> float:
        return self._anchor_x

    @property
    def anchor_y(self) -> float:
        return self._anchor_y

    @property
    def view_state_error(self) -> str:
        return self._view_state_error

    @property
    def view_state_recovery_path(self) -> str:
        return self._view_state_recovery_path

    @property
    def view_state_recovery_available(self) -> bool:
        if self._view_state_error != "corrupt":
            return False
        recovery_path = Path(self._view_state_recovery_path)
        if not self._view_state_recovery_path or recovery_path == self._state_path:
            return False
        try:
            return recovery_path.is_file()
        except OSError:
            return False

    @property
    def view_state_attention_required(self) -> bool:
        return self._view_state_error not in {"", "source_too_large"}

    @property
    def avatar_resolution(self) -> AvatarResolution:
        return self._avatar_resolution

    def motion_options(self) -> list[dict[str, str]]:
        manifest = self._avatar_resolution.manifest
        if manifest is None:
            return []
        options: list[dict[str, str]] = []
        for motion, spec in manifest.motions.items():
            if not motion_frame_paths(spec):
                continue
            label, glyph = MOTION_PRESENTATION.get(
                motion, (motion.replace("_", " ").title(), "\uE945")
            )
            options.append({"label": label, "motion": motion, "glyph": glyph})
        return options

    def reset_preview_motion(self) -> None:
        self._tested_motion = ""

    def play_motion(self, motion: str, *, turn_running: bool) -> None:
        if turn_running:
            return
        self._tested_motion = ""
        if motion == "idle":
            self._runtime.return_avatar_idle()
        else:
            self._tested_motion = motion
            self._runtime.play_avatar_motion(motion, loop=False)

    def update_data_dir(self) -> None:
        self._state_path = self._runtime.config.app.data_dir / "avatar_view_state.json"
        self._clear_view_state_error()

    def activate_configured_avatar(self) -> None:
        resolution = resolve_registered_avatar(
            self._runtime.config.companion.avatar_id
        )
        self._avatar_resolution = resolution
        self._load_initial_source()
        self._emit_frame_changed()
        self._emit_metadata_changed()

    def save_view(self, offset_x: float, offset_y: float, scale: float) -> bool:
        raw = self._read_view_state()
        if raw is None:
            return False
        raw[self._view_state_avatar_id()] = {
            "offset_x": float_or_default(offset_x, 0.0),
            "offset_y": float_or_default(offset_y, 0.0),
            "scale": _avatar_scale(scale),
        }
        try:
            atomic_write_json(self._state_path, raw)
        except OSError:
            logger.exception("AVATAR VIEW STATE SAVE FAILED | path=%s", self._state_path)
            self._set_view_state_error("unwritable", "")
            return False
        self._clear_view_state_error()
        return True

    def recover_view_state(
        self,
        offset_x: float,
        offset_y: float,
        scale: float,
    ) -> bool:
        if not self.view_state_recovery_available:
            return False
        replacement = {
            self._view_state_avatar_id(): {
                "offset_x": float_or_default(offset_x, 0.0),
                "offset_y": float_or_default(offset_y, 0.0),
                "scale": _avatar_scale(scale),
            }
        }
        try:
            atomic_write_json(self._state_path, replacement)
        except OSError:
            logger.exception(
                "AVATAR VIEW STATE RECOVERY FAILED | path=%s",
                self._state_path,
            )
            return False
        self._clear_view_state_error()
        return True

    def view(self) -> dict[str, float]:
        raw = self._read_view_state()
        state = (
            raw.get(self._view_state_avatar_id())
            if isinstance(raw, dict)
            else None
        )
        if isinstance(state, dict):
            return {
                "offset_x": float_or_default(state.get("offset_x"), 0.0),
                "offset_y": float_or_default(state.get("offset_y"), 0.0),
                "scale": _avatar_scale(state.get("scale")),
            }
        return {"offset_x": 0.0, "offset_y": 0.0, "scale": 1.0}

    def _load_initial_source(self) -> None:
        manifest = self._avatar_resolution.manifest
        if manifest is None:
            self._source = ""
            self._motion = "idle"
            return
        frames = SpritePlayer(manifest).current_frame_paths()
        self._source = (
            QUrl.fromLocalFile(str(frames[0])).toString()
            if frames
            else ""
        )
        self._motion = manifest.default_motion

    def _view_state_avatar_id(self) -> str:
        return self._avatar_resolution.active_avatar_id or "placeholder"

    def _read_view_state(self) -> dict[str, object] | None:
        try:
            payload = _read_bounded_view_state_bytes(self._state_path)
        except FileNotFoundError:
            return {}
        except AvatarViewStateTooLargeError:
            try:
                recovery_path = self._archive_oversized_view_state()
            except FileNotFoundError:
                self._clear_view_state_error()
                return {}
            except OSError:
                logger.exception(
                    "OVERSIZED AVATAR VIEW STATE ARCHIVE FAILED | path=%s",
                    self._state_path,
                )
                self._set_view_state_error(
                    "source_too_large_unarchived",
                    str(self._state_path),
                )
                return None
            self._set_view_state_error(
                "source_too_large",
                str(recovery_path),
            )
            return {}
        except OSError:
            logger.exception("AVATAR VIEW STATE LOAD FAILED | path=%s", self._state_path)
            self._set_view_state_error("unreadable", "")
            return None
        try:
            raw = strict_json_loads(payload.decode("utf-8"))
        except (JsonDocumentError, TypeError, UnicodeDecodeError):
            logger.exception(
                "AVATAR VIEW STATE IS CORRUPT | path=%s",
                self._state_path,
            )
            corrupt_archive = self._ensure_corrupt_archive(payload)
            self._set_view_state_error(
                "corrupt" if corrupt_archive is not None else "corrupt_unarchived",
                str(corrupt_archive or self._state_path),
            )
            return None
        if not isinstance(raw, dict):
            corrupt_archive = self._ensure_corrupt_archive(payload)
            self._set_view_state_error(
                "corrupt" if corrupt_archive is not None else "corrupt_unarchived",
                str(corrupt_archive or self._state_path),
            )
            return None
        self._clear_view_state_error()
        return raw

    def _ensure_corrupt_archive(self, payload: bytes) -> Path | None:
        try:
            digest = hashlib.sha256(payload).hexdigest()[:16]
            archive = (
                self._state_path.parent
                / "archive"
                / "avatar-view-state"
                / f"avatar_view_state.{digest}.corrupt.json"
            )
            if not archive.exists():
                atomic_write_bytes(archive, payload)
            self._view_state_recovery_path = str(archive)
            return archive
        except OSError:
            logger.exception(
                "AVATAR VIEW STATE ARCHIVE FAILED | path=%s",
                self._state_path,
            )
            return None

    def _archive_oversized_view_state(self) -> Path:
        archive = (
            self._state_path.parent
            / "archive"
            / "avatar-view-state"
            / f"avatar_view_state.{uuid4().hex}.too-large.json"
        )
        archive.parent.mkdir(parents=True, exist_ok=True)
        os.replace(self._state_path, archive)
        return archive

    def _set_view_state_error(self, reason: str, recovery_path: str) -> None:
        changed = (
            reason != self._view_state_error
            or recovery_path != self._view_state_recovery_path
        )
        self._view_state_error = reason
        self._view_state_recovery_path = recovery_path
        if changed:
            self._emit_view_state_changed()

    def _clear_view_state_error(self) -> None:
        if not self._view_state_error and not self._view_state_recovery_path:
            return
        self._view_state_error = ""
        self._view_state_recovery_path = ""
        self._emit_view_state_changed()

    def _handle_frame(self, path: str, anchor_x: float, anchor_y: float) -> None:
        if path:
            self._source = QUrl.fromLocalFile(path).toString()
        self._anchor_x = clamp_unit(float_or_default(anchor_x, 0.5))
        self._anchor_y = clamp_unit(float_or_default(anchor_y, 1.0))
        self._emit_frame_changed()

    def _handle_metadata(self, display_name: str, motion: str) -> None:
        del display_name
        self._motion = motion
        self._emit_metadata_changed()

    def _handle_motion_finished(self, motion: str) -> None:
        if not self._tested_motion or motion != self._tested_motion:
            return
        self._tested_motion = ""
        self._runtime.return_avatar_idle()


def _avatar_scale(raw: object) -> float:
    return min(2.4, max(0.55, float_or_default(raw, 1.0)))
def _read_bounded_view_state_bytes(path: Path) -> bytes:
    """Read one complete view-state file without allocating beyond its boundary."""

    if path.stat().st_size > MAX_AVATAR_VIEW_STATE_BYTES:
        raise AvatarViewStateTooLargeError(path)
    with path.open("rb") as state_file:
        payload = state_file.read(MAX_AVATAR_VIEW_STATE_BYTES + 1)
    if len(payload) > MAX_AVATAR_VIEW_STATE_BYTES:
        raise AvatarViewStateTooLargeError(path)
    return payload
