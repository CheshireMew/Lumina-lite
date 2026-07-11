from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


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
    character_id: str
    display_name: str
    default_motion: str
    fallback_image: Path | None
    motions: dict[str, MotionSpec] = field(default_factory=dict)


def load_avatar_manifest(path: str | Path) -> AvatarManifest:
    manifest_path = Path(path)
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Avatar manifest must be a JSON object: {manifest_path}")
    base = manifest_path.parent
    raw_motions = data.get("motions", {})
    if not isinstance(raw_motions, dict) or not raw_motions:
        raise ValueError(f"Avatar manifest must define motions: {manifest_path}")
    motions: dict[str, MotionSpec] = {}
    for raw_name, raw_spec in raw_motions.items():
        name = str(raw_name).strip()
        if not name or not isinstance(raw_spec, dict):
            raise ValueError(f"Invalid avatar motion entry in {manifest_path}")
        motion_path = (base / str(raw_spec.get("path", name))).resolve()
        if motion_path != base.resolve() and base.resolve() not in motion_path.parents:
            raise ValueError(f"Avatar motion path escapes character directory: {name}")
        fps = int(raw_spec.get("fps", 8))
        if fps <= 0:
            raise ValueError(f"Avatar motion fps must be positive: {name}")
        motions[name] = MotionSpec(
            name=name,
            path=motion_path,
            fps=fps,
            loop=bool(raw_spec.get("loop", True)),
            fallback=str(raw_spec.get("fallback", "idle")).strip(),
            anchor=_load_anchor(raw_spec.get("anchor")),
        )
    default_motion = str(data.get("default_motion", "idle")).strip()
    if default_motion not in motions:
        raise ValueError(f"Avatar default motion is not defined: {default_motion}")
    for name, spec in motions.items():
        if spec.fallback and spec.fallback not in motions:
            raise ValueError(f"Avatar motion {name} has unknown fallback: {spec.fallback}")
    fallback = str(data.get("fallback_image") or "").strip()
    fallback_path = (base / fallback).resolve() if fallback else None
    if fallback_path is not None and fallback_path != base.resolve() and base.resolve() not in fallback_path.parents:
        raise ValueError("Avatar fallback image escapes character directory")
    return AvatarManifest(
        character_id=str(data.get("character_id", "default")),
        display_name=str(data.get("display_name", "Lumina")),
        default_motion=default_motion,
        fallback_image=fallback_path,
        motions=motions,
    )


def _load_anchor(raw: object) -> MotionAnchor:
    if not isinstance(raw, dict):
        return MotionAnchor()
    return MotionAnchor(
        x=_clamp_unit(_float_or_default(raw.get("x"), 0.5)),
        y=_clamp_unit(_float_or_default(raw.get("y"), 1.0)),
        space=_anchor_space(raw.get("space")),
    )


def _float_or_default(raw: object, default: float) -> float:
    if not isinstance(raw, (int, float, str)):
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _clamp_unit(value: float) -> float:
    return min(1.0, max(0.0, value))


def _anchor_space(raw: object) -> str:
    space = str(raw or "frame").strip().lower()
    return space if space == "frame" else "frame"
