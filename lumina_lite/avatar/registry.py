from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from lumina_lite.assets import package_asset_path
from lumina_lite.avatar.manifest import load_avatar_manifest


DEFAULT_CHARACTER_ID = "yexi"


@dataclass(frozen=True)
class CharacterOption:
    character_id: str
    display_name: str
    manifest_path: Path


def list_avatar_characters(root: str | Path | None = None) -> list[CharacterOption]:
    characters_root = Path(root) if root else package_asset_path("characters")
    if not characters_root.exists():
        return []

    options: list[CharacterOption] = []
    for manifest_path in sorted(characters_root.glob("*/avatar.json")):
        try:
            manifest = load_avatar_manifest(manifest_path)
        except (OSError, ValueError):
            continue
        options.append(
            CharacterOption(
                character_id=manifest.character_id,
                display_name=manifest.display_name,
                manifest_path=manifest_path,
            )
        )
    return sorted(options, key=lambda option: (option.character_id != DEFAULT_CHARACTER_ID, option.character_id))


def resolve_avatar_manifest_path(
    character_id: str,
    root: str | Path | None = None,
) -> Path:
    characters_root = Path(root) if root else package_asset_path("characters")
    requested = characters_root / character_id / "avatar.json"
    if requested.exists():
        return requested

    for fallback_id in (DEFAULT_CHARACTER_ID, "default"):
        fallback = characters_root / fallback_id / "avatar.json"
        if fallback.exists():
            return fallback

    options = list_avatar_characters(characters_root)
    if options:
        return options[0].manifest_path
    raise FileNotFoundError(f"No avatar manifest found under {characters_root}")
