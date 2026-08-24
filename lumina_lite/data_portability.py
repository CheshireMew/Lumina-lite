from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import zipfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from uuid import uuid4

from lumina_lite.atomic_io import atomic_write_bytes
from lumina_lite.config.models import AppConfig
from lumina_lite.config.writer import config_to_toml

BACKUP_SCHEMA_VERSION = 1
MAX_BACKUP_FILES = 100_000
MAX_BACKUP_FILE_BYTES = 512 * 1024 * 1024
MAX_BACKUP_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
BACKUP_MANIFEST_NAME = "lumina-backup-manifest.json"

_DATA_DIRECTORIES = (
    "memory",
    "tasks",
    "audit",
    "avatars",
)
_DATA_FILES = (
    "avatar_view_state.json",
    "control_window_state.json",
    "workspace-profiles.md",
)


class BackupValidationError(ValueError):
    pass


class DataPortabilityService:
    """Creates verified backups and restores without deleting current user data."""

    def __init__(
        self,
        *,
        data_root: str | Path,
        config_path: str | Path | None,
        config: AppConfig,
    ) -> None:
        self.data_root = Path(data_root).expanduser().resolve()
        self.config_path = (
            Path(config_path).expanduser().resolve()
            if config_path is not None
            else None
        )
        self.config = config
        self._lock = threading.RLock()

    def create_backup(
        self,
        *,
        destination: str | Path | None = None,
        include_credentials: bool = False,
    ) -> dict[str, object]:
        with self._lock:
            target = self._backup_target(destination)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                raise BackupValidationError("backup_target_exists")
            temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
            entries: list[dict[str, object]] = []
            sources = self._collect_sources(include_credentials=include_credentials)
            try:
                with zipfile.ZipFile(
                    temporary,
                    mode="x",
                    compression=zipfile.ZIP_DEFLATED,
                    compresslevel=6,
                ) as archive:
                    for scope, relative_path, payload in sources:
                        archive_name = f"payload/{scope}/{relative_path.as_posix()}"
                        archive.writestr(archive_name, payload)
                        entries.append(
                            {
                                "scope": scope,
                                "relative_path": relative_path.as_posix(),
                                "size": len(payload),
                                "sha256": hashlib.sha256(payload).hexdigest(),
                            }
                        )
                    manifest = {
                        "schema_version": BACKUP_SCHEMA_VERSION,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                        "credentials_included": include_credentials,
                        "entry_count": len(entries),
                        "total_bytes": sum(int(item["size"]) for item in entries),
                        "entries": entries,
                    }
                    archive.writestr(
                        BACKUP_MANIFEST_NAME,
                        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                    )
                os.replace(temporary, target)
            finally:
                if temporary.exists():
                    failed_root = self.data_root / "backup-failures"
                    failed_root.mkdir(parents=True, exist_ok=True)
                    temporary.replace(
                        failed_root / f"{uuid4().hex}-{temporary.name}.failed"
                    )
            return {
                "path": str(target),
                "entry_count": len(entries),
                "total_bytes": sum(int(item["size"]) for item in entries),
                "credentials_included": include_credentials,
            }

    def preview_restore(self, backup_path: str | Path) -> dict[str, object]:
        source = Path(backup_path).expanduser().resolve()
        with self._lock:
            manifest, payloads = self._read_verified(source)
            changes: list[dict[str, object]] = []
            for entry, _payload in payloads:
                target = self._restore_target(entry)
                if not target.exists():
                    status = "add"
                elif not target.is_file():
                    status = "conflict"
                else:
                    current_hash = _file_sha256(target)
                    status = "same" if current_hash == entry["sha256"] else "change"
                changes.append(
                    {
                        **entry,
                        "target": str(target),
                        "status": status,
                    }
                )
            digest = hashlib.sha256(
                json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            return {
                "path": str(source),
                "manifest_digest": digest,
                "created_at": manifest["created_at"],
                "credentials_included": manifest["credentials_included"],
                "entry_count": manifest["entry_count"],
                "total_bytes": manifest["total_bytes"],
                "changes": changes,
                "counts": {
                    status: sum(1 for item in changes if item["status"] == status)
                    for status in ("add", "change", "same", "conflict")
                },
            }

    def restore(
        self,
        backup_path: str | Path,
        *,
        expected_manifest_digest: str,
    ) -> dict[str, object]:
        source = Path(backup_path).expanduser().resolve()
        with self._lock:
            manifest, payloads = self._read_verified(source)
            actual_digest = hashlib.sha256(
                json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            if actual_digest != expected_manifest_digest:
                raise BackupValidationError("backup_changed_after_preview")
            conflicts = [
                self._restore_target(entry)
                for entry, _payload in payloads
                if self._restore_target(entry).exists()
                and not self._restore_target(entry).is_file()
            ]
            if conflicts:
                raise BackupValidationError("restore_target_conflict")
            archive_root = (
                self.data_root
                / "restore-archives"
                / (
                    datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
                    + f"-{uuid4().hex[:8]}"
                )
            )
            originals: dict[Path, Path] = {}
            written: list[Path] = []
            try:
                for entry, payload in payloads:
                    target = self._restore_target(entry)
                    if target.is_file():
                        archived = archive_root / str(entry["scope"]) / str(
                            entry["relative_path"]
                        )
                        archived.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(target, archived)
                        originals[target] = archived
                    atomic_write_bytes(target, payload)
                    written.append(target)
            except Exception:
                failed_root = archive_root / "failed-new-files"
                for target in reversed(written):
                    original = originals.get(target)
                    try:
                        if original is not None and original.is_file():
                            atomic_write_bytes(target, original.read_bytes())
                        elif target.is_file():
                            relative = target.name
                            failed_root.mkdir(parents=True, exist_ok=True)
                            target.replace(
                                failed_root
                                / f"{uuid4().hex[:8]}-{relative}.restore-failed"
                            )
                    except OSError:
                        continue
                raise
            return {
                "path": str(source),
                "archive_path": str(archive_root) if originals else "",
                "restored": [str(path) for path in written],
                "restored_count": len(written),
                "requires_restart": True,
            }

    def _backup_target(self, destination: str | Path | None) -> Path:
        if destination is not None:
            target = Path(destination).expanduser().resolve()
            if target.suffix.lower() != ".zip":
                target = target.with_suffix(".zip")
            return target
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        return self.data_root / "backups" / f"lumina-backup-{timestamp}.zip"

    def _collect_sources(
        self,
        *,
        include_credentials: bool,
    ) -> list[tuple[str, PurePosixPath, bytes]]:
        sources: list[tuple[str, PurePosixPath, bytes]] = []
        config = self.config
        if not include_credentials:
            config = replace(
                config,
                ai=replace(
                    config.ai,
                    profiles=tuple(
                        replace(profile, api_key="")
                        for profile in config.ai.profiles
                    ),
                ),
            )
        config_payload = config_to_toml(config).encode("utf-8")
        sources.append(("config", PurePosixPath("lumina-lite.toml"), config_payload))
        for directory_name in _DATA_DIRECTORIES:
            root = self.data_root / directory_name
            if not root.is_dir():
                continue
            for path in sorted(root.rglob("*")):
                if path.is_symlink() or not path.is_file():
                    continue
                relative_to_root = path.relative_to(root)
                if directory_name == "avatars" and any(
                    part in {".staging", ".import-archive"}
                    for part in relative_to_root.parts
                ):
                    continue
                relative = PurePosixPath(directory_name) / PurePosixPath(
                    relative_to_root.as_posix()
                )
                sources.append(("data", relative, _bounded_read(path)))
        for filename in _DATA_FILES:
            path = self.data_root / filename
            if path.is_file() and not path.is_symlink():
                sources.append(
                    ("data", PurePosixPath(filename), _bounded_read(path))
                )
        _validate_source_collection(sources)
        return sources

    def _read_verified(
        self,
        source: Path,
    ) -> tuple[dict[str, object], list[tuple[dict[str, object], bytes]]]:
        if not source.is_file():
            raise BackupValidationError("backup_not_found")
        try:
            with zipfile.ZipFile(source, "r") as archive:
                names = archive.namelist()
                if names.count(BACKUP_MANIFEST_NAME) != 1:
                    raise BackupValidationError("backup_manifest_missing")
                manifest_value = json.loads(
                    archive.read(BACKUP_MANIFEST_NAME).decode("utf-8")
                )
                manifest = _validate_manifest(manifest_value)
                payloads: list[tuple[dict[str, object], bytes]] = []
                expected_names = {BACKUP_MANIFEST_NAME}
                for raw_entry in manifest["entries"]:
                    entry = dict(raw_entry)
                    archive_name = (
                        f"payload/{entry['scope']}/{entry['relative_path']}"
                    )
                    expected_names.add(archive_name)
                    info = archive.getinfo(archive_name)
                    if info.file_size != entry["size"]:
                        raise BackupValidationError("backup_entry_size_mismatch")
                    payload = archive.read(info)
                    if hashlib.sha256(payload).hexdigest() != entry["sha256"]:
                        raise BackupValidationError("backup_entry_hash_mismatch")
                    payloads.append((entry, payload))
                if set(names) != expected_names:
                    raise BackupValidationError("backup_contains_unexpected_entries")
                return manifest, payloads
        except (OSError, UnicodeDecodeError, KeyError, json.JSONDecodeError, zipfile.BadZipFile) as exc:
            if isinstance(exc, BackupValidationError):
                raise
            raise BackupValidationError("backup_unreadable") from exc

    def _restore_target(self, entry: dict[str, object]) -> Path:
        relative = _safe_relative_path(str(entry["relative_path"]))
        scope = entry["scope"]
        if scope == "config":
            if self.config_path is None:
                raise BackupValidationError("config_restore_target_unavailable")
            if relative != PurePosixPath("lumina-lite.toml"):
                raise BackupValidationError("invalid_config_backup_entry")
            return self.config_path
        if scope != "data":
            raise BackupValidationError("invalid_backup_scope")
        target = (self.data_root / Path(*relative.parts)).resolve()
        if target != self.data_root and self.data_root not in target.parents:
            raise BackupValidationError("backup_path_escape")
        return target


def _validate_source_collection(
    values: list[tuple[str, PurePosixPath, bytes]],
) -> None:
    if len(values) > MAX_BACKUP_FILES:
        raise BackupValidationError("too_many_backup_files")
    total = 0
    identities: set[tuple[str, str]] = set()
    for scope, relative, payload in values:
        _safe_relative_path(relative.as_posix())
        identity = (scope, relative.as_posix())
        if identity in identities:
            raise BackupValidationError("duplicate_backup_entry")
        identities.add(identity)
        if len(payload) > MAX_BACKUP_FILE_BYTES:
            raise BackupValidationError("backup_file_too_large")
        total += len(payload)
        if total > MAX_BACKUP_TOTAL_BYTES:
            raise BackupValidationError("backup_total_too_large")


def _validate_manifest(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or set(value) != {
        "schema_version",
        "created_at",
        "credentials_included",
        "entry_count",
        "total_bytes",
        "entries",
    }:
        raise BackupValidationError("invalid_backup_manifest")
    if value["schema_version"] != BACKUP_SCHEMA_VERSION:
        raise BackupValidationError("unsupported_backup_schema")
    entries = value["entries"]
    if not isinstance(entries, list) or len(entries) > MAX_BACKUP_FILES:
        raise BackupValidationError("invalid_backup_entries")
    if value["entry_count"] != len(entries):
        raise BackupValidationError("backup_entry_count_mismatch")
    total = 0
    identities: set[tuple[str, str]] = set()
    for raw in entries:
        if not isinstance(raw, dict) or set(raw) != {
            "scope",
            "relative_path",
            "size",
            "sha256",
        }:
            raise BackupValidationError("invalid_backup_entry")
        if raw["scope"] not in {"config", "data"}:
            raise BackupValidationError("invalid_backup_scope")
        relative = _safe_relative_path(str(raw["relative_path"]))
        identity = (str(raw["scope"]), relative.as_posix())
        if identity in identities:
            raise BackupValidationError("duplicate_backup_entry")
        identities.add(identity)
        size = raw["size"]
        if type(size) is not int or size < 0 or size > MAX_BACKUP_FILE_BYTES:
            raise BackupValidationError("invalid_backup_entry_size")
        digest = str(raw["sha256"])
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise BackupValidationError("invalid_backup_entry_hash")
        total += size
        if total > MAX_BACKUP_TOTAL_BYTES:
            raise BackupValidationError("backup_total_too_large")
    if value["total_bytes"] != total:
        raise BackupValidationError("backup_total_size_mismatch")
    if type(value["credentials_included"]) is not bool:
        raise BackupValidationError("invalid_backup_credentials_flag")
    try:
        created = datetime.fromisoformat(str(value["created_at"]))
    except ValueError as exc:
        raise BackupValidationError("invalid_backup_created_at") from exc
    if created.tzinfo is None or created.utcoffset() is None:
        raise BackupValidationError("invalid_backup_created_at")
    return value


def _safe_relative_path(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or ".." in path.parts
        or "." in path.parts
        or "\\" in value
        or ":" in value
    ):
        raise BackupValidationError("invalid_backup_relative_path")
    return path


def _bounded_read(path: Path) -> bytes:
    size = path.stat().st_size
    if size > MAX_BACKUP_FILE_BYTES:
        raise BackupValidationError("backup_file_too_large")
    with path.open("rb") as handle:
        payload = handle.read(MAX_BACKUP_FILE_BYTES + 1)
    if len(payload) > MAX_BACKUP_FILE_BYTES:
        raise BackupValidationError("backup_file_too_large")
    return payload


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()
