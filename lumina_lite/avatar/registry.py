from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from lumina_lite.assets import package_asset_path
from lumina_lite.avatar.frame_cache import (
    AvatarImageBoundaryError,
    validate_avatar_image_header,
)
from lumina_lite.avatar.manifest import (
    MAX_AVATAR_ID_CHARACTERS,
    AvatarManifest,
    load_avatar_manifest,
)
from lumina_lite.avatar.sprite_player import (
    AvatarAssetLimitError,
    motion_frame_paths,
)

DEFAULT_AVATAR_ID = "yexi"
MAX_CACHED_AVATAR_RESOLUTIONS = 32


class AvatarResolutionError(ValueError):
    def __init__(
        self,
        avatar_id: str,
        reason_code: str,
        detail: str,
    ) -> None:
        super().__init__(detail)
        self.avatar_id = avatar_id
        self.reason_code = reason_code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class AvatarOption:
    avatar_id: str
    display_name: str
    manifest_path: Path


@dataclass(frozen=True, slots=True)
class AvatarResolution:
    requested_avatar_id: str
    active_avatar_id: str
    display_name: str
    manifest_path: Path | None
    manifest: AvatarManifest | None
    recovery_reason: str = ""
    recovery_detail: str = ""

    @property
    def recovered(self) -> bool:
        return bool(self.recovery_reason)


@dataclass(frozen=True, slots=True)
class _CachedAvatarResolution:
    manifest_identity: tuple[int, int]
    asset_identity: tuple[tuple[str, int, int], ...]
    resolution: AvatarResolution


_resolution_cache: OrderedDict[
    tuple[str, str],
    _CachedAvatarResolution,
] = OrderedDict()
_resolution_cache_lock = threading.RLock()


def list_avatar_options(root: str | Path | None = None) -> list[AvatarOption]:
    avatars_root = _avatars_root(root)
    if not avatars_root.is_dir():
        return []

    options: list[AvatarOption] = []
    for manifest_path in sorted(avatars_root.glob("*/avatar.json")):
        avatar_id = manifest_path.parent.name
        try:
            resolved_manifest, manifest = _load_registered_manifest(
                avatar_id,
                avatars_root,
            )
            if not _has_renderable_asset_path(manifest):
                continue
        except AvatarResolutionError:
            continue
        options.append(
            AvatarOption(
                avatar_id=avatar_id,
                display_name=manifest.display_name,
                manifest_path=resolved_manifest,
            )
        )
    return sorted(
        options,
        key=lambda option: (
            option.avatar_id != DEFAULT_AVATAR_ID,
            option.avatar_id,
        ),
    )


def user_avatar_root(data_root: str | Path) -> Path:
    """Return the durable registry reserved for user-imported avatar packages."""

    return Path(data_root).expanduser().resolve() / "avatars"


def list_available_avatars(data_root: str | Path) -> list[AvatarOption]:
    """List user-imported and bundled avatars as one collision-free registry."""

    options: dict[str, AvatarOption] = {}
    for root in (user_avatar_root(data_root), _avatars_root(None)):
        for option in list_avatar_options(root):
            options.setdefault(option.avatar_id, option)
    return sorted(
        options.values(),
        key=lambda option: (
            option.avatar_id != DEFAULT_AVATAR_ID,
            option.avatar_id,
        ),
    )


def resolve_available_avatar(
    avatar_id: str,
    data_root: str | Path,
) -> AvatarResolution:
    """Resolve one avatar from the user registry, then the bundled registry."""

    errors: list[AvatarResolutionError] = []
    for root in (user_avatar_root(data_root), _avatars_root(None)):
        try:
            return resolve_registered_avatar(avatar_id, root)
        except AvatarResolutionError as exc:
            errors.append(exc)
    meaningful = next(
        (error for error in errors if error.reason_code != "not_registered"),
        errors[-1],
    )
    raise AvatarResolutionError(
        avatar_id,
        meaningful.reason_code,
        meaningful.detail,
    ) from meaningful


def resolve_startup_available_avatar(
    avatar_id: str,
    data_root: str | Path,
) -> AvatarResolution:
    """Resolve startup avatar across both registries with a safe fallback."""

    try:
        return resolve_available_avatar(avatar_id, data_root)
    except AvatarResolutionError as requested_error:
        for candidate in list_available_avatars(data_root):
            if candidate.avatar_id == avatar_id:
                continue
            try:
                fallback = resolve_available_avatar(candidate.avatar_id, data_root)
            except AvatarResolutionError:
                continue
            return AvatarResolution(
                requested_avatar_id=avatar_id,
                active_avatar_id=fallback.active_avatar_id,
                display_name=fallback.display_name,
                manifest_path=fallback.manifest_path,
                manifest=fallback.manifest,
                recovery_reason=requested_error.reason_code,
                recovery_detail=requested_error.detail,
            )
        return AvatarResolution(
            requested_avatar_id=avatar_id,
            active_avatar_id="",
            display_name="Lumina",
            manifest_path=None,
            manifest=None,
            recovery_reason=requested_error.reason_code,
            recovery_detail=(
                f"{requested_error.detail}; no registered avatar has a "
                "renderable asset"
            ),
        )


def resolve_registered_avatar(
    avatar_id: str,
    root: str | Path | None = None,
) -> AvatarResolution:
    avatars_root = _avatars_root(root)
    resolved_manifest, manifest = _load_registered_manifest(
        avatar_id,
        avatars_root,
    )
    try:
        manifest_stat = resolved_manifest.stat()
    except OSError as exc:
        raise AvatarResolutionError(
            avatar_id,
            "unreadable",
            f"Avatar manifest cannot be read: {resolved_manifest}",
        ) from exc
    manifest_identity = (manifest_stat.st_mtime_ns, manifest_stat.st_size)
    asset_identity = _asset_identity(manifest)
    cache_key = (str(avatars_root), avatar_id)
    with _resolution_cache_lock:
        cached = _resolution_cache.get(cache_key)
        if (
            cached is not None
            and cached.manifest_identity == manifest_identity
            and cached.asset_identity == asset_identity
        ):
            _resolution_cache.move_to_end(cache_key)
            return cached.resolution
    resolution = _validate_resolution(
        avatar_id,
        resolved_manifest,
        manifest,
    )
    with _resolution_cache_lock:
        _resolution_cache[cache_key] = _CachedAvatarResolution(
            manifest_identity=manifest_identity,
            asset_identity=asset_identity,
            resolution=resolution,
        )
        _resolution_cache.move_to_end(cache_key)
        while len(_resolution_cache) > MAX_CACHED_AVATAR_RESOLUTIONS:
            _resolution_cache.popitem(last=False)
    return resolution


def _load_registered_manifest(
    avatar_id: str,
    avatars_root: Path,
) -> tuple[Path, AvatarManifest]:
    if not _is_avatar_id(avatar_id):
        raise AvatarResolutionError(
            str(avatar_id),
            "invalid_avatar_id",
            f"Invalid avatar id: {avatar_id!r}",
        )
    manifest_path = avatars_root / avatar_id / "avatar.json"
    try:
        resolved_manifest = manifest_path.resolve()
    except OSError as exc:
        raise AvatarResolutionError(
            avatar_id,
            "unreadable",
            f"Avatar manifest path cannot be resolved: {manifest_path}",
        ) from exc
    if not _is_within(resolved_manifest, avatars_root):
        raise AvatarResolutionError(
            avatar_id,
            "path_escape",
            f"Avatar manifest escapes the registry root: {manifest_path}",
        )
    if not resolved_manifest.is_file():
        raise AvatarResolutionError(
            avatar_id,
            "not_registered",
            f"Avatar {avatar_id!r} is not registered under {avatars_root}",
        )
    try:
        manifest = load_avatar_manifest(resolved_manifest)
    except OSError as exc:
        raise AvatarResolutionError(
            avatar_id,
            "unreadable",
            f"Avatar manifest cannot be read: {resolved_manifest}",
        ) from exc
    except ValueError as exc:
        raise AvatarResolutionError(
            avatar_id,
            "invalid_manifest",
            str(exc),
        ) from exc
    if manifest.avatar_id != avatar_id:
        raise AvatarResolutionError(
            avatar_id,
            "avatar_id_mismatch",
            f"Avatar manifest id {manifest.avatar_id!r} does not match "
            f"registry directory {avatar_id!r}: {resolved_manifest}",
        )
    return resolved_manifest, manifest


def _validate_resolution(
    avatar_id: str,
    resolved_manifest: Path,
    manifest: AvatarManifest,
) -> AvatarResolution:
    try:
        renderable = _validate_renderable_assets(manifest)
    except AvatarAssetLimitError as exc:
        raise AvatarResolutionError(
            avatar_id,
            "asset_limit_exceeded",
            str(exc),
        ) from exc
    except AvatarImageBoundaryError as exc:
        raise AvatarResolutionError(
            avatar_id,
            (
                "asset_limit_exceeded"
                if exc.reason_code
                in {
                    "frame_file_too_large",
                    "frame_dimensions_too_large",
                }
                else "invalid_image_asset"
            ),
            exc.detail,
        ) from exc
    except OSError as exc:
        raise AvatarResolutionError(
            avatar_id,
            "unreadable",
            f"Avatar assets cannot be scanned: {resolved_manifest.parent}",
        ) from exc
    if not renderable:
        raise AvatarResolutionError(
            avatar_id,
            "no_renderable_asset",
            f"Avatar {avatar_id!r} has no renderable frame or fallback image: "
            f"{resolved_manifest}",
        )
    return AvatarResolution(
        requested_avatar_id=avatar_id,
        active_avatar_id=avatar_id,
        display_name=manifest.display_name,
        manifest_path=resolved_manifest,
        manifest=manifest,
    )


def clear_avatar_resolution_cache() -> None:
    with _resolution_cache_lock:
        _resolution_cache.clear()


def _asset_identity(manifest: AvatarManifest) -> tuple[tuple[str, int, int], ...]:
    paths = [spec.path for spec in manifest.motions.values()]
    if manifest.fallback_image is not None:
        paths.append(manifest.fallback_image)
    identity: list[tuple[str, int, int]] = []
    for path in paths:
        try:
            stat = path.stat()
        except OSError:
            identity.append((str(path), -1, -1))
        else:
            identity.append((str(path), stat.st_mtime_ns, stat.st_size))
    return tuple(identity)


def _has_renderable_asset_path(manifest: AvatarManifest) -> bool:
    fallback = manifest.fallback_image
    if fallback is not None and fallback.is_file():
        return True
    renderable_motions = {
        spec.name
        for spec in manifest.motions.values()
        if motion_frame_paths(spec)
    }
    return _motion_chain_reaches_frames(
        manifest,
        manifest.default_motion,
        renderable_motions,
    )


def resolve_startup_avatar(
    avatar_id: str,
    root: str | Path | None = None,
) -> AvatarResolution:
    avatars_root = _avatars_root(root)
    try:
        return resolve_registered_avatar(avatar_id, avatars_root)
    except AvatarResolutionError as requested_error:
        fallback_candidates: list[AvatarResolution] = []
        if avatar_id != DEFAULT_AVATAR_ID:
            try:
                fallback_candidates.append(
                    resolve_registered_avatar(
                        DEFAULT_AVATAR_ID,
                        avatars_root,
                    )
                )
            except AvatarResolutionError:
                pass
        if not fallback_candidates:
            for option in list_avatar_options(avatars_root):
                if option.avatar_id == avatar_id:
                    continue
                try:
                    fallback_candidates.append(
                        resolve_registered_avatar(
                            option.avatar_id,
                            avatars_root,
                        )
                    )
                except AvatarResolutionError:
                    continue
                break
        if fallback_candidates:
            fallback = fallback_candidates[0]
            return AvatarResolution(
                requested_avatar_id=avatar_id,
                active_avatar_id=fallback.active_avatar_id,
                display_name=fallback.display_name,
                manifest_path=fallback.manifest_path,
                manifest=fallback.manifest,
                recovery_reason=requested_error.reason_code,
                recovery_detail=requested_error.detail,
            )
        return AvatarResolution(
            requested_avatar_id=avatar_id,
            active_avatar_id="",
            display_name="Lumina",
            manifest_path=None,
            manifest=None,
            recovery_reason=requested_error.reason_code,
            recovery_detail=(
                f"{requested_error.detail}; no registered avatar has a "
                "renderable asset"
            ),
        )


def _avatars_root(root: str | Path | None) -> Path:
    return (
        Path(root).expanduser().resolve()
        if root is not None
        else package_asset_path("avatars").resolve()
    )


def _validate_renderable_assets(manifest: AvatarManifest) -> bool:
    renderable_motions: set[str] = set()
    for spec in manifest.motions.values():
        frames = motion_frame_paths(spec)
        for frame in frames:
            validate_avatar_image_header(frame)
        if frames:
            renderable_motions.add(spec.name)
    fallback = manifest.fallback_image
    if fallback is not None and fallback.is_file():
        validate_avatar_image_header(fallback)
        return True
    return _motion_chain_reaches_frames(
        manifest,
        manifest.default_motion,
        renderable_motions,
    )


def _motion_chain_reaches_frames(
    manifest: AvatarManifest,
    start: str,
    renderable_motions: set[str],
) -> bool:
    candidate = start
    visited: set[str] = set()
    while candidate not in visited:
        if candidate in renderable_motions:
            return True
        visited.add(candidate)
        spec = manifest.motions.get(candidate)
        if spec is None:
            return False
        candidate = spec.fallback
    return False


def _is_avatar_id(value: object) -> bool:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > MAX_AVATAR_ID_CHARACTERS
    ):
        return False
    if value in {".", ".."} or "/" in value or "\\" in value:
        return False
    path = Path(value)
    return not path.is_absolute() and not path.anchor and path.name == value


def _is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents
