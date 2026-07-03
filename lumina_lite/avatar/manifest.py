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
    base = manifest_path.parent
    motions = {
        name: MotionSpec(
            name=name,
            path=base / spec.get("path", name),
            fps=int(spec.get("fps", 8)),
            loop=bool(spec.get("loop", True)),
            fallback=str(spec.get("fallback", "idle")),
            anchor=_load_anchor(spec.get("anchor")),
        )
        for name, spec in data.get("motions", {}).items()
    }
    fallback = str(data.get("fallback_image") or "").strip()
    return AvatarManifest(
        character_id=str(data.get("character_id", "default")),
        display_name=str(data.get("display_name", "Lumina")),
        default_motion=str(data.get("default_motion", "idle")),
        fallback_image=(base / fallback) if fallback else None,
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
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _clamp_unit(value: float) -> float:
    return min(1.0, max(0.0, value))


def _anchor_space(raw: object) -> str:
    space = str(raw or "frame").strip().lower()
    return space if space == "frame" else "frame"
