from __future__ import annotations

from pathlib import Path

from lumina_lite.avatar.manifest import AvatarManifest, MotionAnchor, MotionSpec


FRAME_EXTENSIONS = (".png", ".webp")


class SpritePlayer:
    def __init__(self, manifest: AvatarManifest | None = None) -> None:
        self._manifest = manifest
        self.current_motion = manifest.default_motion if manifest else "idle"

    def set_motion(self, motion: str) -> str:
        if not self._manifest:
            self.current_motion = motion
            return motion

        selected = self._resolve_motion(motion)
        self.current_motion = selected
        return selected

    def current_frame_path(self) -> Path | None:
        frames = self.current_frame_paths()
        return frames[0] if frames else None

    def has_motion(self, motion: str) -> bool:
        if not self._manifest:
            return True
        return motion in self._manifest.motions

    def current_frame_paths(self) -> list[Path]:
        if not self._manifest:
            return []
        spec = self.current_motion_spec()
        if not spec or not spec.path.exists():
            return [self._manifest.fallback_image] if self._manifest.fallback_image else []
        frames = sorted(
            path
            for path in spec.path.iterdir()
            if path.is_file() and path.suffix.lower() in FRAME_EXTENSIONS
        )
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

    def _resolve_motion(self, motion: str) -> str:
        assert self._manifest is not None
        if motion in self._manifest.motions:
            return motion
        fallback = self._manifest.motions.get(self._manifest.default_motion)
        if fallback:
            return fallback.name
        return self._manifest.default_motion
