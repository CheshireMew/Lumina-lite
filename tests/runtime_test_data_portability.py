from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from lumina_lite.config.models import (
    AgentSection,
    AiSection,
    AppConfig,
    AppSection,
    MemorySection,
    ModelProviderProfile,
)
from lumina_lite.data_portability import (
    BACKUP_MANIFEST_NAME,
    BackupValidationError,
    DataPortabilityService,
)


def _config(tmp_path: Path) -> AppConfig:
    data = tmp_path / "data"
    return AppConfig(
        app=AppSection(data_dir=data),
        memory=MemorySection(path=data / "memory"),
        agent=AgentSection(workspace_root=tmp_path / "workspace"),
        ai=AiSection(
            profiles=(
                ModelProviderProfile(
                    profile_id="custom-main",
                    name="Custom",
                    api_key="sk-secret-backup-test",
                ),
            ),
        ),
    )


def test_backup_is_verified_scoped_and_redacts_credentials_by_default(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    data = config.app.data_dir
    memory_file = data / "memory" / "profile" / "memory.md"
    memory_file.parent.mkdir(parents=True)
    memory_file.write_text("用户偏好中文", encoding="utf-8")
    (data / "models").mkdir(parents=True)
    (data / "models" / "large.bin").write_bytes(b"not backed up")
    config_path = tmp_path / "config" / "lumina-lite.toml"
    service = DataPortabilityService(
        data_root=data,
        config_path=config_path,
        config=config,
    )

    result = service.create_backup()

    backup = Path(str(result["path"]))
    assert backup.is_file()
    with zipfile.ZipFile(backup) as archive:
        names = archive.namelist()
        assert BACKUP_MANIFEST_NAME in names
        assert "payload/data/memory/profile/memory.md" in names
        assert all("models" not in name for name in names)
        saved_config = archive.read("payload/config/lumina-lite.toml").decode("utf-8")
        assert "custom-main" in saved_config
        assert "sk-secret-backup-test" not in saved_config
    preview = service.preview_restore(backup)
    assert preview["counts"]["same"] == 1
    assert preview["counts"]["add"] == 1
    assert preview["counts"]["change"] == 0


def test_restore_archives_overwritten_files_and_keeps_unrelated_data(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    data = config.app.data_dir
    memory_file = data / "memory" / "profile" / "memory.md"
    memory_file.parent.mkdir(parents=True)
    memory_file.write_text("备份版本", encoding="utf-8")
    config_path = tmp_path / "config" / "lumina-lite.toml"
    service = DataPortabilityService(
        data_root=data,
        config_path=config_path,
        config=config,
    )
    backup = Path(str(service.create_backup()["path"]))
    memory_file.write_text("当前版本", encoding="utf-8")
    unrelated = data / "notes-not-managed.txt"
    unrelated.write_text("必须保留", encoding="utf-8")
    preview = service.preview_restore(backup)
    assert preview["counts"]["change"] == 1

    restored = service.restore(
        backup,
        expected_manifest_digest=str(preview["manifest_digest"]),
    )

    assert memory_file.read_text(encoding="utf-8") == "备份版本"
    assert unrelated.read_text(encoding="utf-8") == "必须保留"
    archive = Path(str(restored["archive_path"]))
    assert (archive / "data" / "memory" / "profile" / "memory.md").read_text(
        encoding="utf-8"
    ) == "当前版本"
    assert config_path.is_file()
    assert restored["requires_restart"] is True


def test_restore_requires_the_exact_previewed_manifest(tmp_path: Path) -> None:
    config = _config(tmp_path)
    service = DataPortabilityService(
        data_root=config.app.data_dir,
        config_path=tmp_path / "lumina-lite.toml",
        config=config,
    )
    backup = Path(str(service.create_backup()["path"]))

    with pytest.raises(BackupValidationError, match="changed_after_preview"):
        service.restore(backup, expected_manifest_digest="wrong")
