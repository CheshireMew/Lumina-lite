from __future__ import annotations

import os
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from uuid import uuid4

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
    motion_frame_paths,
)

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

    def import_package(self, source_dir: str | Path) -> AvatarImportPreview:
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
        try:
            for source in inspected.files:
                relative = source.relative_to(inspected.source_dir)
                destination = staged_package / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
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
        return preview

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
        try:
            for spec in manifest.motions.values():
                frames = motion_frame_paths(spec)
                frame_count += len(frames)
                for frame in frames:
                    self._admit_file(frame, source)
                    validate_avatar_image_header(frame)
                    files.add(frame)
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
