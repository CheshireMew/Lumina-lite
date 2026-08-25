from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads

MAX_AVATAR_MANIFEST_BYTES = 256 * 1024
MAX_AVATAR_MOTIONS = 64
MAX_AVATAR_ID_CHARACTERS = 128
MAX_AVATAR_DISPLAY_NAME_CHARACTERS = 256
MAX_AVATAR_MOTION_NAME_CHARACTERS = 128
MAX_AVATAR_ASSET_PATH_CHARACTERS = 4_096


@dataclass(frozen=True)
class MotionAnchor:
    x: float = 0.5
    y: float = 1.0
    space: str = "frame"


@dataclass(frozen=True)
class MotionSpec:
    name: str
    path: Path
    fps: int = 8
    loop: bool = True
    fallback: str = "idle"
    anchor: MotionAnchor = field(default_factory=MotionAnchor)


@dataclass(frozen=True)
class AvatarManifest:
    avatar_id: str
    display_name: str
    default_motion: str
    fallback_image: Path | None
    motions: dict[str, MotionSpec] = field(default_factory=dict)
    affect_motions: dict[str, str] = field(default_factory=dict)


def load_avatar_manifest(path: str | Path) -> AvatarManifest:
    manifest_path = Path(path)
    try:
        data = strict_json_loads(_read_manifest_text(manifest_path))
    except JsonDocumentError as exc:
        raise ValueError(
            f"Invalid avatar manifest JSON in {manifest_path}: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise ValueError(f"Avatar manifest must be a JSON object: {manifest_path}")
    _reject_unknown_fields(
        data,
        {"avatar_id", "display_name", "default_motion", "fallback_image", "motions", "affect_motions"},
        manifest_path=manifest_path,
        field="root",
    )
    avatar_id = _required_string(
        data,
        "avatar_id",
        manifest_path=manifest_path,
        limit=MAX_AVATAR_ID_CHARACTERS,
    )
    display_name = _required_string(
        data,
        "display_name",
        manifest_path=manifest_path,
        limit=MAX_AVATAR_DISPLAY_NAME_CHARACTERS,
    )
    default_motion = _required_string(
        data,
        "default_motion",
        manifest_path=manifest_path,
        limit=MAX_AVATAR_MOTION_NAME_CHARACTERS,
    )
    base = manifest_path.parent
    raw_motions = data.get("motions")
    if not isinstance(raw_motions, dict) or not raw_motions:
        raise ValueError(f"Avatar manifest must define motions: {manifest_path}")
    if len(raw_motions) > MAX_AVATAR_MOTIONS:
        raise ValueError(
            f"Avatar manifest exceeds the {MAX_AVATAR_MOTIONS}-motion limit: "
            f"{manifest_path}"
        )
    motions: dict[str, MotionSpec] = {}
    for raw_name, raw_spec in raw_motions.items():
        if (
            not isinstance(raw_name, str)
            or not raw_name.strip()
            or raw_name != raw_name.strip()
            or len(raw_name) > MAX_AVATAR_MOTION_NAME_CHARACTERS
            or not isinstance(raw_spec, dict)
        ):
            raise ValueError(
                f"Invalid avatar motion entry in {manifest_path}: "
                "motion names must be non-empty trimmed strings and specs must be objects"
            )
        name = raw_name
        field = f"motions.{name}"
        _reject_unknown_fields(
            raw_spec,
            {"path", "fps", "loop", "fallback", "anchor"},
            manifest_path=manifest_path,
            field=field,
        )
        raw_path = _required_string(
            raw_spec,
            "path",
            manifest_path=manifest_path,
            prefix=field,
            limit=MAX_AVATAR_ASSET_PATH_CHARACTERS,
        )
        motion_path = _safe_asset_path(
            base,
            raw_path,
            manifest_path=manifest_path,
            field=f"{field}.path",
        )
        fps = raw_spec.get("fps", 8)
        if isinstance(fps, bool) or not isinstance(fps, int) or not 1 <= fps <= 240:
            raise ValueError(
                f"Invalid avatar manifest {manifest_path}: {field}.fps "
                "must be an integer from 1 to 240"
            )
        loop = raw_spec.get("loop", True)
        if not isinstance(loop, bool):
            raise ValueError(
                f"Invalid avatar manifest {manifest_path}: {field}.loop "
                "must be a boolean"
            )
        fallback = raw_spec.get("fallback", "idle")
        if (
            not isinstance(fallback, str)
            or not fallback.strip()
            or fallback != fallback.strip()
            or len(fallback) > MAX_AVATAR_MOTION_NAME_CHARACTERS
        ):
            raise ValueError(
                f"Invalid avatar manifest {manifest_path}: {field}.fallback "
                "must be a non-empty trimmed string"
            )
        motions[name] = MotionSpec(
            name=name,
            path=motion_path,
            fps=fps,
            loop=loop,
            fallback=fallback,
            anchor=_load_anchor(
                raw_spec.get("anchor"),
                manifest_path=manifest_path,
                field=f"{field}.anchor",
            ),
        )
    if default_motion not in motions:
        raise ValueError(
            f"Invalid avatar manifest {manifest_path}: default_motion "
            f"{default_motion!r} is not defined"
        )
    for name, spec in motions.items():
        if spec.fallback and spec.fallback not in motions:
            raise ValueError(
                f"Invalid avatar manifest {manifest_path}: motion {name!r} "
                f"has unknown fallback {spec.fallback!r}"
            )
    fallback = data.get("fallback_image", "")
    if (
        not isinstance(fallback, str)
        or fallback != fallback.strip()
        or len(fallback) > MAX_AVATAR_ASSET_PATH_CHARACTERS
    ):
        raise ValueError(
            f"Invalid avatar manifest {manifest_path}: fallback_image "
            "must be a trimmed string"
        )
    fallback_path = (
        _safe_asset_path(
            base,
            fallback,
            manifest_path=manifest_path,
            field="fallback_image",
        )
        if fallback
        else None
    )
    raw_affect_motions = data.get("affect_motions", {})
    if not isinstance(raw_affect_motions, dict):
        raise ValueError(
            f"Invalid avatar manifest {manifest_path}: affect_motions must be an object"
        )
    allowed_affects = {
        "neutral", "happy", "sad", "sleepy", "thinking", "listening", "serious"
    }
    affect_motions: dict[str, str] = {}
    for raw_affect, raw_motion in raw_affect_motions.items():
        if raw_affect not in allowed_affects:
            raise ValueError(
                f"Invalid avatar manifest {manifest_path}: unknown affect {raw_affect!r}"
            )
        if not isinstance(raw_motion, str) or raw_motion not in motions:
            raise ValueError(
                f"Invalid avatar manifest {manifest_path}: affect {raw_affect!r} references an unknown motion"
            )
        affect_motions[raw_affect] = raw_motion
    return AvatarManifest(
        avatar_id=avatar_id,
        display_name=display_name,
        default_motion=default_motion,
        fallback_image=fallback_path,
        motions=motions,
        affect_motions=affect_motions,
    )


def _read_manifest_text(manifest_path: Path) -> str:
    if manifest_path.stat().st_size > MAX_AVATAR_MANIFEST_BYTES:
        raise _manifest_size_error(manifest_path)
    with manifest_path.open("rb") as manifest_file:
        payload = manifest_file.read(MAX_AVATAR_MANIFEST_BYTES + 1)
    if len(payload) > MAX_AVATAR_MANIFEST_BYTES:
        raise _manifest_size_error(manifest_path)
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"Invalid avatar manifest encoding in {manifest_path}: UTF-8 is required"
        ) from exc


def _manifest_size_error(manifest_path: Path) -> ValueError:
    return ValueError(
        f"Avatar manifest exceeds the {MAX_AVATAR_MANIFEST_BYTES}-byte limit: "
        f"{manifest_path}"
    )


def _load_anchor(
    raw: object,
    *,
    manifest_path: Path,
    field: str,
) -> MotionAnchor:
    if raw is None:
        return MotionAnchor()
    if not isinstance(raw, dict):
        raise ValueError(
            f"Invalid avatar manifest {manifest_path}: {field} must be an object"
        )
    _reject_unknown_fields(
        raw,
        {"x", "y", "space"},
        manifest_path=manifest_path,
        field=field,
    )
    return MotionAnchor(
        x=_unit_number(
            raw.get("x", 0.5),
            manifest_path=manifest_path,
            field=f"{field}.x",
        ),
        y=_unit_number(
            raw.get("y", 1.0),
            manifest_path=manifest_path,
            field=f"{field}.y",
        ),
        space=_anchor_space(
            raw.get("space", "frame"),
            manifest_path=manifest_path,
            field=f"{field}.space",
        ),
    )


def _anchor_space(raw: object, *, manifest_path: Path, field: str) -> str:
    if raw != "frame":
        raise ValueError(
            f"Invalid avatar manifest {manifest_path}: {field} must be 'frame'"
        )
    return "frame"


def _unit_number(raw: object, *, manifest_path: Path, field: str) -> float:
    if (
        isinstance(raw, bool)
        or not isinstance(raw, (int, float))
        or not math.isfinite(raw)
        or not 0 <= raw <= 1
    ):
        raise ValueError(
            f"Invalid avatar manifest {manifest_path}: {field} "
            "must be a finite number from 0 to 1"
        )
    return float(raw)


def _required_string(
    values: dict[str, object],
    name: str,
    *,
    manifest_path: Path,
    prefix: str = "",
    limit: int,
) -> str:
    value = values.get(name)
    field = f"{prefix}.{name}" if prefix else name
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(
            f"Invalid avatar manifest {manifest_path}: {field} "
            "must be a non-empty trimmed string"
        )
    if len(value) > limit:
        raise ValueError(
            f"Invalid avatar manifest {manifest_path}: {field} "
            f"exceeds {limit} characters"
        )
    return value


def _reject_unknown_fields(
    values: dict[object, object],
    allowed: set[str],
    *,
    manifest_path: Path,
    field: str,
) -> None:
    unknown = sorted(str(name) for name in values if name not in allowed)
    if unknown:
        raise ValueError(
            f"Invalid avatar manifest {manifest_path}: {field} has unknown "
            f"field(s): {', '.join(unknown)}"
        )


def _safe_asset_path(
    base: Path,
    relative: str,
    *,
    manifest_path: Path,
    field: str,
) -> Path:
    path = (base / relative).resolve()
    resolved_base = base.resolve()
    if path != resolved_base and resolved_base not in path.parents:
        raise ValueError(
            f"Invalid avatar manifest {manifest_path}: {field} "
            "escapes the avatar directory"
        )
    return path
