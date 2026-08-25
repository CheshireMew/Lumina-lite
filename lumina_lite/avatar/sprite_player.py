from __future__ import annotations

import threading
from collections import OrderedDict
from pathlib import Path

from lumina_lite.avatar.manifest import AvatarManifest, MotionAnchor, MotionSpec

FRAME_EXTENSIONS = (".png", ".webp")
MAX_AVATAR_FRAMES_PER_MOTION = 2_048
MAX_AVATAR_DIRECTORY_ENTRIES_PER_MOTION = 4_096
MAX_CACHED_MOTION_DIRECTORIES = 128


class AvatarAssetLimitError(ValueError):
    pass


_motion_frame_cache: OrderedDict[
    str,
    tuple[tuple[int, int], tuple[Path, ...]],
] = OrderedDict()
_motion_frame_cache_lock = threading.RLock()


def default_motion_for_affect(affect: str) -> str:
    return {
        "happy": "happy",
        "sad": "sad",
        "sleepy": "sleepy",
        "thinking": "thinking",
        "serious": "thinking",
        "listening": "listening",
        "neutral": "idle",
    }.get(affect, "")


class SpritePlayer:
    def __init__(self, manifest: AvatarManifest | None = None) -> None:
        self._manifest = manifest
        self._has_frame_assets = bool(manifest and _manifest_has_frames(manifest))
        self.current_motion = manifest.default_motion if manifest else "idle"

    def set_motion(self, motion: str) -> str:
        if not self._manifest:
            self.current_motion = motion
            return motion

        selected = self._resolve_motion(motion)
        self.current_motion = selected
        return selected

    def current_frame_paths(self) -> list[Path]:
        if not self._manifest:
            return []
        spec = self.current_motion_spec()
        if not spec:
            return [self._manifest.fallback_image] if self._manifest.fallback_image else []
        frames = motion_frame_paths(spec)
        if frames:
            return frames
        return [self._manifest.fallback_image] if self._manifest.fallback_image else []

    def current_motion_spec(self) -> MotionSpec | None:
        if not self._manifest:
            return None
        return self._manifest.motions.get(self.current_motion)

    def current_fps(self) -> int:
        spec = self.current_motion_spec()
        return max(1, spec.fps if spec else 8)

    def current_loop(self) -> bool:
        spec = self.current_motion_spec()
        return bool(spec.loop) if spec else True

    def current_duration_ms(self) -> int:
        frames = self.current_frame_paths()
        if not frames:
            return 0
        return max(1, round(len(frames) * 1000 / self.current_fps()))

    def current_anchor(self) -> MotionAnchor:
        spec = self.current_motion_spec()
        return spec.anchor if spec else MotionAnchor()

    @property
    def display_name(self) -> str:
        return self._manifest.display_name if self._manifest else "Lumina"

    def motion_for_affect(self, affect: str) -> str:
        fallback = default_motion_for_affect(affect) or "idle"
        if self._manifest is None:
            return fallback
        return self._manifest.affect_motions.get(affect, fallback)

    def _resolve_motion(self, motion: str) -> str:
        manifest = self._manifest
        if manifest is None:
            raise RuntimeError("A manifest is required to resolve an avatar motion.")
        candidate = motion if motion in manifest.motions else manifest.default_motion
        if not self._has_frame_assets and manifest.fallback_image is None:
            return candidate
        resolved = _first_renderable_motion(manifest, candidate)
        if resolved is not None:
            return resolved
        if candidate != manifest.default_motion:
            resolved = _first_renderable_motion(
                manifest,
                manifest.default_motion,
            )
            if resolved is not None:
                return resolved
        return manifest.default_motion


def _first_renderable_motion(
    manifest: AvatarManifest,
    start: str,
) -> str | None:
    candidate = start
    visited: set[str] = set()
    while candidate and candidate not in visited:
        visited.add(candidate)
        spec = manifest.motions.get(candidate)
        if spec is None:
            return None
        if motion_frame_paths(spec):
            return candidate
        candidate = spec.fallback
    return None


def motion_frame_paths(spec: MotionSpec) -> list[Path]:
    try:
        directory_stat = spec.path.stat()
    except OSError:
        return []
    if not spec.path.is_dir():
        return []
    cache_key = str(spec.path.resolve())
    directory_identity = (
        directory_stat.st_mtime_ns,
        directory_stat.st_ctime_ns,
    )
    with _motion_frame_cache_lock:
        cached = _motion_frame_cache.get(cache_key)
        if cached is not None and cached[0] == directory_identity:
            _motion_frame_cache.move_to_end(cache_key)
            return list(cached[1])
    frames: list[Path] = []
    for entry_count, path in enumerate(spec.path.iterdir(), start=1):
        if entry_count > MAX_AVATAR_DIRECTORY_ENTRIES_PER_MOTION:
            raise AvatarAssetLimitError(
                f"Avatar motion directory exceeds the "
                f"{MAX_AVATAR_DIRECTORY_ENTRIES_PER_MOTION}-entry limit: "
                f"{spec.path}"
            )
        if not path.is_file() or path.suffix.lower() not in FRAME_EXTENSIONS:
            continue
        frames.append(path)
        if len(frames) > MAX_AVATAR_FRAMES_PER_MOTION:
            raise AvatarAssetLimitError(
                f"Avatar motion exceeds the "
                f"{MAX_AVATAR_FRAMES_PER_MOTION}-frame limit: {spec.path}"
            )
    ordered_frames = tuple(sorted(frames))
    with _motion_frame_cache_lock:
        _motion_frame_cache[cache_key] = (directory_identity, ordered_frames)
        _motion_frame_cache.move_to_end(cache_key)
        while len(_motion_frame_cache) > MAX_CACHED_MOTION_DIRECTORIES:
            _motion_frame_cache.popitem(last=False)
    return list(ordered_frames)


def clear_motion_frame_cache() -> None:
    with _motion_frame_cache_lock:
        _motion_frame_cache.clear()


def manifest_has_renderable_assets(manifest: AvatarManifest) -> bool:
    return _manifest_has_frames(manifest) or bool(
        manifest.fallback_image
        and manifest.fallback_image.is_file()
    )


def _manifest_has_frames(manifest: AvatarManifest) -> bool:
    for spec in manifest.motions.values():
        if motion_frame_paths(spec):
            return True
    return False
