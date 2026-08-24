from __future__ import annotations

import base64
from pathlib import Path

import pytest

from lumina_lite.avatar.importer import AvatarImportError, AvatarPackageImporter
from lumina_lite.avatar.registry import (
    list_available_avatars,
    resolve_available_avatar,
)

_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _package(root: Path, avatar_id: str = "imported_friend") -> Path:
    source = root / "source-package"
    frames = source / "idle"
    frames.mkdir(parents=True)
    (frames / "0001.png").write_bytes(_PNG_1X1)
    (source / "unused.txt").write_text("not part of the manifest", encoding="utf-8")
    (source / "avatar.json").write_text(
        f'''{{
  "avatar_id": "{avatar_id}",
  "display_name": "Imported Friend",
  "default_motion": "idle",
  "fallback_image": "",
  "motions": {{"idle": {{"path": "idle", "fps": 8, "loop": true, "fallback": "idle"}}}}
}}''',
        encoding="utf-8",
    )
    return source


def test_avatar_importer_previews_and_installs_only_manifest_assets(
    tmp_path: Path,
) -> None:
    data_root = tmp_path / "data"
    source = _package(tmp_path)
    importer = AvatarPackageImporter(data_root)

    preview = importer.inspect(source)
    installed = importer.import_package(source)

    assert preview.avatar_id == "imported_friend"
    assert preview.frame_count == 1
    assert installed == preview
    package = data_root / "avatars" / "imported_friend"
    assert (package / "avatar.json").is_file()
    assert (package / "idle" / "0001.png").is_file()
    assert not (package / "unused.txt").exists()
    assert resolve_available_avatar("imported_friend", data_root).display_name == (
        "Imported Friend"
    )
    assert "imported_friend" in {
        option.avatar_id for option in list_available_avatars(data_root)
    }


def test_avatar_importer_rejects_collisions_without_overwriting(
    tmp_path: Path,
) -> None:
    data_root = tmp_path / "data"
    source = _package(tmp_path)
    importer = AvatarPackageImporter(data_root)
    importer.import_package(source)
    original = (data_root / "avatars" / "imported_friend" / "avatar.json").read_bytes()

    with pytest.raises(AvatarImportError, match="already registered"):
        importer.import_package(source)

    assert (
        data_root / "avatars" / "imported_friend" / "avatar.json"
    ).read_bytes() == original


def test_avatar_importer_rejects_unsafe_avatar_id_before_staging(
    tmp_path: Path,
) -> None:
    source = _package(tmp_path, "../escape")

    with pytest.raises(AvatarImportError, match="Invalid avatar id"):
        AvatarPackageImporter(tmp_path / "data").inspect(source)

    assert not (tmp_path / "data" / "avatars" / ".staging").exists()
