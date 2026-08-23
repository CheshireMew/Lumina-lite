from __future__ import annotations

import logging
import os
import stat
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from lumina_lite.config_audit import config_revision, plain_value
from lumina_lite.diagnostic_redaction import developer_json, redact_text_secrets
from lumina_lite.runtime_diagnostics import (
    CRASH_LOG_FILE_NAME,
    LOG_DIRECTORY_NAME,
    LOG_FILE_BACKUP_COUNT,
    LOG_FILE_MAX_BYTES,
    runtime_environment_snapshot,
)

DIAGNOSTIC_TOTAL_MAX_BYTES = 64 * 1024 * 1024
DIAGNOSTIC_FILE_MAX_BYTES = 4 * 1024 * 1024
DIAGNOSTIC_FILE_MAX_COUNT = 512
DIAGNOSTIC_SCAN_MAX_ENTRIES = 8_192
DIAGNOSTIC_OMISSIONS_RESERVE_BYTES = 256 * 1024
DIAGNOSTIC_OMISSION_DETAIL_LIMIT = 256

logger = logging.getLogger("lumina_lite.runtime_events")


def create_diagnostic_bundle(
    *,
    data_dir: str | Path,
    config: object,
    config_path: str | Path | None,
    memory_root: str | Path,
    runtime_snapshot: Mapping[str, object] | None = None,
) -> Path:
    root = Path(data_dir).resolve()
    output_dir = root / "diagnostics"
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    bundle_id = uuid4().hex[:8]
    output_path = output_dir / f"lumina-diagnostic-{timestamp}-{bundle_id}.zip"
    temporary_path = output_dir / f".{output_path.name}.partial"
    logger.info("DIAGNOSTIC BUNDLE EXPORT STARTED | output=%s", output_path)
    environment = runtime_environment_snapshot(Path(__file__).resolve().parents[1])
    manifest = {
        "generated_at": datetime.now().astimezone().isoformat(),
        "config_path": str(config_path or ""),
        "config_revision": config_revision(config),
        "log_policy": {
            "max_bytes": LOG_FILE_MAX_BYTES,
            "backup_count": LOG_FILE_BACKUP_COUNT,
        },
    }
    try:
        with ZipFile(temporary_path, "x", compression=ZIP_DEFLATED) as archive:
            writer = _DiagnosticBundleWriter(archive)
            writer.write_json("manifest.json", manifest)
            writer.write_json("environment.json", environment)
            writer.write_json("config/config.json", plain_value(config))
            if runtime_snapshot is not None:
                writer.write_json("runtime/snapshot.json", runtime_snapshot)
            logs_dir = root / LOG_DIRECTORY_NAME
            for path in sorted(logs_dir.glob("lumina-lite.log*")):
                writer.write_source_file(
                    f"logs/{path.name}",
                    path,
                    boundary=logs_dir,
                    keep_tail=True,
                )
            crash_path = logs_dir / CRASH_LOG_FILE_NAME
            writer.write_source_file(
                f"logs/{crash_path.name}",
                crash_path,
                boundary=logs_dir,
                keep_tail=True,
            )
            memory_path = Path(memory_root).resolve()
            for folder in ("role", "curation", "items", "audit", "history"):
                source = memory_path / folder
                excluded_top_level_directories = (
                    frozenset({"archive"}) if folder == "history" else frozenset()
                )
                for path in _collect_diagnostic_files(
                    source,
                    writer,
                    excluded_top_level_directories=excluded_top_level_directories,
                ):
                    relative = path.relative_to(memory_path).as_posix()
                    writer.write_source_file(
                        f"memory/{relative}",
                        path,
                        boundary=source,
                        keep_tail=path.suffix.lower() in {".jsonl", ".log"},
                    )
                    if writer.source_file_limit_reached:
                        break
                if writer.source_file_limit_reached:
                    writer.record_omission(
                        source=source,
                        archive_name=f"memory/{folder}/",
                        reason="bundle_file_count_limit",
                    )
                    break
            for folder in ("audit", "tasks"):
                source = root / folder
                for path in _collect_diagnostic_files(source, writer):
                    writer.write_source_file(
                        f"{folder}/{path.relative_to(source).as_posix()}",
                        path,
                        boundary=source,
                        keep_tail=path.suffix.lower() in {".jsonl", ".log"},
                    )
                    if writer.source_file_limit_reached:
                        break
                if writer.source_file_limit_reached:
                    writer.record_omission(
                        source=source,
                        archive_name=f"{folder}/",
                        reason="bundle_file_count_limit",
                    )
                    break
            writer.finish()
        os.replace(temporary_path, output_path)
    except Exception:
        failed_path: Path | None = None
        if temporary_path.exists():
            failed_dir = output_dir / "failed"
            failed_dir.mkdir(parents=True, exist_ok=True)
            failed_path = failed_dir / f"{output_path.stem}.partial.zip"
            temporary_path.replace(failed_path)
        logger.exception(
            "DIAGNOSTIC BUNDLE EXPORT FAILED | output=%s | partial=%s",
            output_path,
            failed_path or "",
        )
        raise
    logger.info("DIAGNOSTIC BUNDLE EXPORT FINISHED | output=%s", output_path)
    return output_path


class _DiagnosticBundleWriter:
    def __init__(self, archive: ZipFile) -> None:
        self._archive = archive
        self._content_bytes = 0
        self._source_file_count = 0
        self._omissions: list[dict[str, object]] = []
        self._additional_omission_count = 0

    @property
    def source_file_limit_reached(self) -> bool:
        return self._source_file_count >= DIAGNOSTIC_FILE_MAX_COUNT

    def write_json(self, archive_name: str, value: object) -> None:
        payload = (developer_json(value) + "\n").encode("utf-8")
        if len(payload) > DIAGNOSTIC_FILE_MAX_BYTES:
            original_bytes = len(payload)
            self.record_omission(
                source="generated",
                archive_name=archive_name,
                reason="entry_size_limit",
                original_bytes=original_bytes,
            )
            payload = (
                developer_json(
                    {
                        "omitted": True,
                        "reason": "entry_size_limit",
                        "original_bytes": original_bytes,
                    }
                )
                + "\n"
            ).encode("utf-8")
        if not self._write_content(archive_name, payload):
            self.record_omission(
                source="generated",
                archive_name=archive_name,
                reason="bundle_total_size_limit",
                original_bytes=len(payload),
            )

    def write_source_file(
        self,
        archive_name: str,
        source: Path,
        *,
        boundary: Path,
        keep_tail: bool,
    ) -> None:
        try:
            if not source.exists() and not _is_link_like(source):
                return
        except OSError:
            pass
        if self.source_file_limit_reached:
            self.record_omission(
                source=source,
                archive_name=archive_name,
                reason="bundle_file_count_limit",
            )
            return
        validation_error = _validate_diagnostic_source(source, boundary)
        if validation_error:
            self.record_omission(
                source=source,
                archive_name=archive_name,
                reason=validation_error,
            )
            return
        remaining = self._remaining_content_bytes()
        if remaining <= 0:
            self.record_omission(
                source=source,
                archive_name=archive_name,
                reason="bundle_total_size_limit",
            )
            return
        read_limit = min(DIAGNOSTIC_FILE_MAX_BYTES, remaining)
        try:
            payload, original_bytes, truncated, partial_line_omitted = (
                _read_redacted_text_window(
                    source,
                    max_bytes=read_limit,
                    keep_tail=keep_tail,
                )
            )
        except OSError as exc:
            self.record_omission(
                source=source,
                archive_name=archive_name,
                reason="read_error",
                detail=type(exc).__name__,
            )
            return
        if not payload and original_bytes:
            self.record_omission(
                source=source,
                archive_name=archive_name,
                reason="oversized_line",
                original_bytes=original_bytes,
            )
            return
        if not self._write_content(archive_name, payload):
            self.record_omission(
                source=source,
                archive_name=archive_name,
                reason="bundle_total_size_limit",
                original_bytes=original_bytes,
            )
            return
        self._source_file_count += 1
        if truncated:
            self.record_omission(
                source=source,
                archive_name=archive_name,
                reason="file_size_limit",
                original_bytes=original_bytes,
                included_bytes=len(payload),
                detail="tail" if keep_tail else "head",
            )
        if partial_line_omitted:
            self.record_omission(
                source=source,
                archive_name=archive_name,
                reason="partial_line_omitted",
                original_bytes=original_bytes,
                included_bytes=len(payload),
            )

    def record_omission(
        self,
        *,
        source: str | Path,
        archive_name: str,
        reason: str,
        original_bytes: int | None = None,
        included_bytes: int | None = None,
        detail: str = "",
    ) -> None:
        if len(self._omissions) >= DIAGNOSTIC_OMISSION_DETAIL_LIMIT:
            self._additional_omission_count += 1
            return
        item: dict[str, object] = {
            "archive_name": _bounded_diagnostic_text(archive_name),
            "source": _bounded_diagnostic_text(str(source)),
            "reason": reason,
        }
        if original_bytes is not None:
            item["original_bytes"] = original_bytes
        if included_bytes is not None:
            item["included_bytes"] = included_bytes
        if detail:
            item["detail"] = _bounded_diagnostic_text(detail, max_characters=256)
        self._omissions.append(item)

    def finish(self) -> None:
        payload = {
            "policy": {
                "max_uncompressed_content_bytes": DIAGNOSTIC_TOTAL_MAX_BYTES,
                "max_source_file_bytes": DIAGNOSTIC_FILE_MAX_BYTES,
                "max_source_file_count": DIAGNOSTIC_FILE_MAX_COUNT,
                "max_scanned_entries_per_root": DIAGNOSTIC_SCAN_MAX_ENTRIES,
            },
            "included_source_file_count": self._source_file_count,
            "included_uncompressed_content_bytes": self._content_bytes,
            "omissions": self._omissions,
            "additional_omission_count": self._additional_omission_count,
        }
        encoded = (developer_json(payload) + "\n").encode("utf-8")
        if len(encoded) > DIAGNOSTIC_OMISSIONS_RESERVE_BYTES:
            payload["omissions"] = self._omissions[:32]
            payload["additional_omission_count"] = (
                self._additional_omission_count + len(self._omissions) - 32
            )
            encoded = (developer_json(payload) + "\n").encode("utf-8")
        self._archive.writestr("omissions.json", encoded)
        self._content_bytes += len(encoded)

    def _write_content(self, archive_name: str, payload: bytes) -> bool:
        if len(payload) > self._remaining_content_bytes():
            return False
        self._archive.writestr(archive_name, payload)
        self._content_bytes += len(payload)
        return True

    def _remaining_content_bytes(self) -> int:
        return max(
            0,
            DIAGNOSTIC_TOTAL_MAX_BYTES
            - DIAGNOSTIC_OMISSIONS_RESERVE_BYTES
            - self._content_bytes,
        )


def _collect_diagnostic_files(
    source_root: Path,
    writer: _DiagnosticBundleWriter,
    *,
    excluded_top_level_directories: frozenset[str] = frozenset(),
) -> list[Path]:
    try:
        if not source_root.is_dir() or _is_link_like(source_root):
            if source_root.exists() and _is_link_like(source_root):
                writer.record_omission(
                    source=source_root,
                    archive_name="",
                    reason="linked_directory",
                )
            return []
    except OSError as exc:
        writer.record_omission(
            source=source_root,
            archive_name="",
            reason="scan_error",
            detail=type(exc).__name__,
        )
        return []

    files: list[tuple[int, Path]] = []
    directories = [source_root]
    scanned = 0
    while directories:
        directory = directories.pop()
        try:
            entries = os.scandir(directory)
        except OSError as exc:
            writer.record_omission(
                source=directory,
                archive_name="",
                reason="scan_error",
                detail=type(exc).__name__,
            )
            continue
        with entries:
            for entry in entries:
                scanned += 1
                if scanned > DIAGNOSTIC_SCAN_MAX_ENTRIES:
                    writer.record_omission(
                        source=source_root,
                        archive_name="",
                        reason="scan_entry_limit",
                    )
                    return [
                        path
                        for _, path in sorted(
                            files,
                            key=lambda item: (item[0], str(item[1])),
                            reverse=True,
                        )
                    ]
                path = Path(entry.path)
                try:
                    if _is_link_like(path):
                        writer.record_omission(
                            source=path,
                            archive_name="",
                            reason="linked_path",
                        )
                    elif entry.is_dir(follow_symlinks=False):
                        if (
                            directory == source_root
                            and entry.name in excluded_top_level_directories
                        ):
                            writer.record_omission(
                                source=path,
                                archive_name="",
                                reason="user_archived_content",
                            )
                            continue
                        directories.append(path)
                    elif entry.is_file(follow_symlinks=False):
                        modified_ns = entry.stat(follow_symlinks=False).st_mtime_ns
                        files.append((modified_ns, path))
                except OSError as exc:
                    writer.record_omission(
                        source=path,
                        archive_name="",
                        reason="scan_error",
                        detail=type(exc).__name__,
                    )
    return [
        path
        for _, path in sorted(
            files,
            key=lambda item: (item[0], str(item[1])),
            reverse=True,
        )
    ]


def _validate_diagnostic_source(source: Path, boundary: Path) -> str:
    try:
        if _is_link_like(source):
            return "linked_path"
        if not source.is_file():
            return "not_regular_file"
        resolved_boundary = boundary.resolve(strict=True)
        resolved_source = source.resolve(strict=True)
        resolved_source.relative_to(resolved_boundary)
        relative = source.relative_to(boundary)
        current = boundary
        for part in relative.parts:
            current = current / part
            if _is_link_like(current):
                return "linked_path"
    except (OSError, ValueError):
        return "outside_source_boundary"
    return ""


def _is_link_like(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction) and is_junction():
        return True
    try:
        attributes = int(getattr(os.lstat(path), "st_file_attributes", 0))
    except OSError:
        return False
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _read_redacted_text_window(
    source: Path,
    *,
    max_bytes: int,
    keep_tail: bool,
) -> tuple[bytes, int, bool, bool]:
    partial_line_omitted = False
    with source.open("rb") as handle:
        original_bytes = os.fstat(handle.fileno()).st_size
        if original_bytes <= max_bytes:
            raw = handle.read(max_bytes + 1)
            if len(raw) <= max_bytes:
                payload = redact_text_secrets(
                    raw.decode("utf-8", errors="replace")
                ).encode("utf-8")
                return payload, original_bytes, False, False
            original_bytes = max(
                original_bytes,
                len(raw),
                os.fstat(handle.fileno()).st_size,
            )
        if keep_tail:
            handle.seek(max(0, original_bytes - max_bytes))
            raw = handle.read(max_bytes)
            newline = raw.find(b"\n")
            if newline < 0:
                raw = b""
            else:
                raw = raw[newline + 1 :]
                partial_line_omitted = True
        else:
            raw = handle.read(max_bytes)
            newline = raw.rfind(b"\n")
            if newline < 0:
                raw = b""
            else:
                raw = raw[: newline + 1]
                partial_line_omitted = True
    payload = redact_text_secrets(raw.decode("utf-8", errors="replace")).encode(
        "utf-8"
    )
    if len(payload) > max_bytes:
        return b"", original_bytes, True, True
    return payload, original_bytes, True, partial_line_omitted


def _bounded_diagnostic_text(
    value: str,
    *,
    max_characters: int = 1_024,
) -> str:
    redacted = redact_text_secrets(value)
    if len(redacted) <= max_characters:
        return redacted
    return redacted[:max_characters] + "…[truncated]"
