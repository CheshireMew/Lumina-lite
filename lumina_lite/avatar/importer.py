from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from uuid import uuid4

from lumina_lite.atomic_io import atomic_write_text
from lumina_lite.avatar.frame_cache import validate_avatar_image_header
from lumina_lite.avatar.manifest import load_avatar_manifest
from lumina_lite.avatar.registry import (
    clear_avatar_resolution_cache,
    list_available_avatars,
    resolve_registered_avatar,
    user_avatar_root,
)
from lumina_lite.avatar.sprite_player import (
    SpritePlayer,
    clear_motion_frame_cache,
    default_motion_for_affect,
    motion_frame_paths,
)
from lumina_lite.json_boundary import strict_json_loads

MAX_IMPORTED_AVATAR_FILES = 16_384
MAX_IMPORTED_AVATAR_BYTES = 2 * 1024 * 1024 * 1024


class AvatarImportError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class AvatarImportPreview:
    avatar_id: str
    display_name: str
    source_dir: str
    motion_count: int
    frame_count: int
    file_count: int
    total_bytes: int
    default_motion: str
    has_fallback_image: bool
    motions: tuple[dict[str, object], ...]
    warnings: tuple[str, ...]
    affect_mapping: dict[str, str]

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class _InspectedPackage:
    preview: AvatarImportPreview
    source_dir: Path
    files: tuple[Path, ...]


class AvatarPackageImporter:
    """Validate and atomically install a frame-avatar package without overwrites."""

    def __init__(self, data_root: str | Path) -> None:
        self._data_root = Path(data_root).expanduser().resolve()

    def inspect(self, source_dir: str | Path) -> AvatarImportPreview:
        return self._inspect(source_dir).preview

    def import_package(
        self,
        source_dir: str | Path,
        *,
        affect_mapping: dict[str, str] | None = None,
    ) -> AvatarImportPreview:
        inspected = self._inspect(source_dir)
        preview = inspected.preview
        registry_root = user_avatar_root(self._data_root)
        if any(
            option.avatar_id == preview.avatar_id
            for option in list_available_avatars(self._data_root)
        ) or (registry_root / preview.avatar_id).exists():
            raise AvatarImportError(
                f"Avatar id {preview.avatar_id!r} is already registered."
            )

        operation_id = uuid4().hex
        operation_root = registry_root / ".staging" / operation_id
        staged_package = operation_root / preview.avatar_id
        final_package = registry_root / preview.avatar_id
        archive_root = registry_root / ".import-archive"
        committed = False
        imported_preview = preview
        try:
            for source in inspected.files:
                relative = source.relative_to(inspected.source_dir)
                destination = staged_package / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
            if affect_mapping is not None:
                normalized_mapping = _write_affect_mapping(
                    staged_package / "avatar.json",
                    affect_mapping,
                    allowed_motions={
                        str(item.get("name") or "")
                        for item in preview.motions
                    },
                )
                imported_preview = replace(
                    preview,
                    affect_mapping=normalized_mapping,
                )
            resolve_registered_avatar(preview.avatar_id, operation_root)
            final_package.parent.mkdir(parents=True, exist_ok=True)
            if final_package.exists():
                raise AvatarImportError(
                    f"Avatar id {preview.avatar_id!r} became occupied during import."
                )
            os.replace(staged_package, final_package)
            committed = True
            try:
                archive_root.mkdir(parents=True, exist_ok=True)
                os.replace(operation_root, archive_root / f"{operation_id}.completed")
            except OSError:
                # The installed package is already committed. Leaving an empty
                # staging wrapper is safer than reporting a false import failure.
                pass
        except Exception:
            if not committed and operation_root.exists():
                archive_root.mkdir(parents=True, exist_ok=True)
                os.replace(operation_root, archive_root / f"{operation_id}.failed")
            raise
        clear_motion_frame_cache()
        clear_avatar_resolution_cache()
        return imported_preview

    def _inspect(self, source_dir: str | Path) -> _InspectedPackage:
        source = Path(source_dir).expanduser().resolve()
        manifest_path = source / "avatar.json"
        if not source.is_dir() or not manifest_path.is_file():
            raise AvatarImportError(
                "The selected folder must contain an avatar.json manifest."
            )
        if manifest_path.is_symlink():
            raise AvatarImportError("Symbolic links are not allowed in avatar packages.")
        try:
            manifest = load_avatar_manifest(manifest_path)
        except (OSError, ValueError) as exc:
            raise AvatarImportError(str(exc)) from exc
        avatar_id_path = Path(manifest.avatar_id)
        if (
            manifest.avatar_id in {".", ".."}
            or "/" in manifest.avatar_id
            or "\\" in manifest.avatar_id
            or avatar_id_path.is_absolute()
            or avatar_id_path.anchor
            or avatar_id_path.name != manifest.avatar_id
        ):
            raise AvatarImportError(f"Invalid avatar id: {manifest.avatar_id!r}")

        files: set[Path] = {manifest_path}
        frame_count = 0
        motion_previews: list[dict[str, object]] = []
        warnings: list[str] = []
        try:
            for name, spec in manifest.motions.items():
                frames = motion_frame_paths(spec)
                frame_count += len(frames)
                for frame in frames:
                    self._admit_file(frame, source)
                    validate_avatar_image_header(frame)
                    files.add(frame)
                missing = _missing_frame_numbers(frames)
                if missing:
                    warnings.append(
                        f"Motion {name!r} has {len(missing)} missing numbered frame(s)."
                    )
                preview_path, fallback_used = _representative_frame(
                    manifest,
                    name,
                )
                if preview_path is None:
                    warnings.append(
                        f"Motion {name!r} has no renderable frame in its fallback chain."
                    )
                motion_previews.append(
                    {
                        "name": name,
                        "frame_count": len(frames),
                        "fps": spec.fps,
                        "loop": spec.loop,
                        "fallback": spec.fallback,
                        "fallback_used": fallback_used,
                        "preview_path": str(preview_path or ""),
                        "missing_frames": missing[:100],
                        "missing_frame_count": len(missing),
                    }
                )
            fallback = manifest.fallback_image
            if fallback is not None and fallback.is_file():
                self._admit_file(fallback, source)
                validate_avatar_image_header(fallback)
                files.add(fallback)
            if not SpritePlayer(manifest).current_frame_paths():
                raise AvatarImportError(
                    "The package has no renderable frames or fallback image."
                )
        except AvatarImportError:
            raise
        except (OSError, ValueError) as exc:
            raise AvatarImportError(str(exc)) from exc

        total_bytes = 0
        for file_path in files:
            try:
                total_bytes += file_path.stat().st_size
            except OSError as exc:
                raise AvatarImportError(f"Cannot read avatar asset: {file_path}") from exc
        if len(files) > MAX_IMPORTED_AVATAR_FILES:
            raise AvatarImportError(
                f"Avatar package exceeds the {MAX_IMPORTED_AVATAR_FILES}-file limit."
            )
        if total_bytes > MAX_IMPORTED_AVATAR_BYTES:
            raise AvatarImportError(
                "Avatar package exceeds the 2 GiB import limit."
            )
        ordered_files = tuple(sorted(files, key=lambda path: str(path.relative_to(source))))
        affect_mapping = {
            affect: manifest.affect_motions.get(
                affect,
                (
                    default_motion_for_affect(affect)
                    if default_motion_for_affect(affect) in manifest.motions
                    else manifest.default_motion
                ),
            )
            for affect in (
                "neutral",
                "happy",
                "sad",
                "sleepy",
                "thinking",
                "listening",
                "serious",
            )
        }
        return _InspectedPackage(
            preview=AvatarImportPreview(
                avatar_id=manifest.avatar_id,
                display_name=manifest.display_name,
                source_dir=str(source),
                motion_count=len(manifest.motions),
                frame_count=frame_count,
                file_count=len(ordered_files),
                total_bytes=total_bytes,
                default_motion=manifest.default_motion,
                has_fallback_image=bool(
                    manifest.fallback_image and manifest.fallback_image.is_file()
                ),
                motions=tuple(motion_previews),
                warnings=tuple(warnings),
                affect_mapping=affect_mapping,
            ),
            source_dir=source,
            files=ordered_files,
        )

    @staticmethod
    def _admit_file(path: Path, source: Path) -> None:
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise AvatarImportError(f"Cannot resolve avatar asset: {path}") from exc
        if path.is_symlink() or not resolved.is_file() or source not in resolved.parents:
            raise AvatarImportError(
                f"Avatar asset must be a regular file inside the selected folder: {path}"
            )


_FRAME_NUMBER = re.compile(r"(\d+)$")


def _missing_frame_numbers(frames: list[Path]) -> list[int]:
    numbers: list[int] = []
    for frame in frames:
        match = _FRAME_NUMBER.search(frame.stem)
        if match is None:
            return []
        numbers.append(int(match.group(1)))
    if len(numbers) < 2:
        return []
    present = set(numbers)
    return [value for value in range(min(present), max(present) + 1) if value not in present]


def _write_affect_mapping(
    manifest_path: Path,
    mapping: dict[str, str],
    *,
    allowed_motions: set[str],
) -> dict[str, str]:
    allowed_affects = {
        "neutral", "happy", "sad", "sleepy", "thinking", "listening", "serious"
    }
    normalized = {
        str(affect).strip().lower(): str(motion).strip()
        for affect, motion in mapping.items()
    }
    if set(normalized) != allowed_affects:
        raise AvatarImportError("Affect mapping must define every supported affect.")
    if any(not motion or motion not in allowed_motions for motion in normalized.values()):
        raise AvatarImportError("Affect mapping references an unknown motion.")
    payload = strict_json_loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise AvatarImportError("Avatar manifest must be an object.")
    payload["affect_motions"] = normalized
    atomic_write_text(
        manifest_path,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
    )
    return normalized


def _representative_frame(
    manifest: object,
    motion_name: str,
) -> tuple[Path | None, bool]:
    motions = getattr(manifest, "motions", {})
    candidate = motion_name
    visited: set[str] = set()
    while candidate and candidate not in visited:
        visited.add(candidate)
        spec = motions.get(candidate)
        if spec is None:
            break
        frames = motion_frame_paths(spec)
        if frames:
            return frames[0], candidate != motion_name
        candidate = spec.fallback
    fallback = getattr(manifest, "fallback_image", None)
    if isinstance(fallback, Path) and fallback.is_file():
        return fallback, True
    return None, False
