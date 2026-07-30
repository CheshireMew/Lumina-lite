from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from lumina_lite.desktop.i18n import Translator

COPY_CHUNK_BYTES = 1024 * 1024


class AttachmentStagingCancelled(InterruptedError):
    def __init__(self, message: str = "Attachment staging was cancelled.") -> None:
        super().__init__(message)
        self.recovery_paths: list[str] = []
        self.cleanup_failures: list[dict[str, str]] = []


class AttachmentStagingError(RuntimeError):
    def __init__(self, reason_code: str, **details: object) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code
        self.details = dict(details)


@dataclass(frozen=True, slots=True)
class AttachmentStagingPolicy:
    max_files: int = 20
    max_file_bytes: int = 100 * 1024 * 1024
    max_total_bytes: int = 250 * 1024 * 1024
    min_free_space_after_staging_bytes: int = 256 * 1024 * 1024


DEFAULT_ATTACHMENT_STAGING_POLICY = AttachmentStagingPolicy()


def copy_files_to_uploads(
    files: list[str],
    *,
    workspace_root: Path | str,
    should_stop: Callable[[], bool],
    policy: AttachmentStagingPolicy = DEFAULT_ATTACHMENT_STAGING_POLICY,
) -> list[str]:
    _raise_if_staging_cancelled(should_stop)
    sources, total_bytes = _validate_sources(files, policy=policy)
    if not sources:
        return []
    root = Path(workspace_root).expanduser().resolve()
    upload_dir = _workspace_path(root, root / "uploads")
    free_bytes = shutil.disk_usage(_nearest_existing_path(upload_dir)).free
    required_free_bytes = (
        total_bytes + policy.min_free_space_after_staging_bytes
    )
    if free_bytes < required_free_bytes:
        raise AttachmentStagingError(
            "insufficient_space",
            required_bytes=required_free_bytes,
            reserve_bytes=policy.min_free_space_after_staging_bytes,
        )
    upload_dir.mkdir(parents=True, exist_ok=True)
    upload_dir = _workspace_path(root, upload_dir)
    staging_dir = _workspace_path(root, upload_dir / ".staging")
    staging_dir.mkdir(parents=True, exist_ok=True)
    staging_dir = _workspace_path(root, staging_dir)
    records: list[tuple[Path, Path, Path]] = []
    committed: list[Path] = []
    reserved: set[Path] = set()
    staged_bytes = 0
    try:
        for source, expected_size in sources:
            _raise_if_staging_cancelled(should_stop)
            target = _unique_upload_target(upload_dir, source.name, reserved=reserved)
            target = _workspace_path(root, target)
            reserved.add(target)
            partial = _workspace_path(
                root,
                staging_dir / f"{uuid4().hex}-{target.name}.part",
            )
            copied_bytes = _copy_file_in_chunks(
                source,
                partial,
                workspace_root=root,
                should_stop=should_stop,
                expected_size=expected_size,
                max_file_bytes=policy.max_file_bytes,
                max_total_bytes=policy.max_total_bytes - staged_bytes,
            )
            staged_bytes += copied_bytes
            records.append((source, partial, target))
        _raise_if_staging_cancelled(should_stop)
        for _, partial, target in records:
            partial.replace(target)
            committed.append(target)
        return [target.relative_to(root).as_posix() for _, _, target in records]
    except Exception as exc:
        cleanup_candidates: list[Path] = []
        for _, partial, target in records:
            cleanup_candidates.append(partial)
            if target in committed:
                cleanup_candidates.append(target)
        recovery_paths, cleanup_failures = _archive_staging_files_best_effort(
            cleanup_candidates,
            upload_dir=upload_dir,
            workspace_root=root,
        )
        _attach_cleanup_report(
            exc,
            recovery_paths=recovery_paths,
            cleanup_failures=cleanup_failures,
        )
        if isinstance(exc, (AttachmentStagingCancelled, AttachmentStagingError)):
            raise
        raise AttachmentStagingError(
            "copy_failed",
            original_error=_exception_text(exc),
            recovery_paths=recovery_paths,
            cleanup_failures=cleanup_failures,
        ) from exc


def _copy_file_in_chunks(
    source: Path,
    partial: Path,
    *,
    workspace_root: Path,
    should_stop: Callable[[], bool],
    expected_size: int,
    max_file_bytes: int,
    max_total_bytes: int,
) -> int:
    copied_bytes = 0
    try:
        with source.open("rb") as source_handle, partial.open("xb") as target_handle:
            while True:
                _raise_if_staging_cancelled(should_stop)
                chunk = source_handle.read(COPY_CHUNK_BYTES)
                if not chunk:
                    break
                copied_bytes += len(chunk)
                if copied_bytes > max_file_bytes:
                    raise AttachmentStagingError(
                        "file_too_large",
                        file_name=source.name,
                        limit_bytes=max_file_bytes,
                    )
                if copied_bytes > max_total_bytes:
                    raise AttachmentStagingError(
                        "total_too_large",
                        limit_bytes=max_total_bytes,
                    )
                target_handle.write(chunk)
            target_handle.flush()
            os.fsync(target_handle.fileno())
        if copied_bytes != expected_size:
            raise AttachmentStagingError(
                "source_changed",
                file_name=source.name,
            )
        shutil.copystat(source, partial)
        _raise_if_staging_cancelled(should_stop)
        return copied_bytes
    except Exception as exc:
        recovery_paths, cleanup_failures = _archive_staging_files_best_effort(
            [partial],
            upload_dir=partial.parent.parent,
            workspace_root=workspace_root,
        )
        _attach_cleanup_report(
            exc,
            recovery_paths=recovery_paths,
            cleanup_failures=cleanup_failures,
        )
        if isinstance(exc, (AttachmentStagingCancelled, AttachmentStagingError)):
            raise
        raise AttachmentStagingError(
            "copy_failed",
            original_error=_exception_text(exc),
            recovery_paths=recovery_paths,
            cleanup_failures=cleanup_failures,
        ) from exc


def _validate_sources(
    files: list[str],
    *,
    policy: AttachmentStagingPolicy,
) -> tuple[list[tuple[Path, int]], int]:
    if len(files) > policy.max_files:
        raise AttachmentStagingError(
            "too_many_files",
            max_files=policy.max_files,
        )
    sources: list[tuple[Path, int]] = []
    total_bytes = 0
    for value in files:
        source = Path(value).expanduser()
        if not source.is_file():
            raise AttachmentStagingError(
                "copy_failed",
                file_name=source.name,
            )
        size = source.stat().st_size
        if size > policy.max_file_bytes:
            raise AttachmentStagingError(
                "file_too_large",
                file_name=source.name,
                limit_bytes=policy.max_file_bytes,
            )
        total_bytes += size
        if total_bytes > policy.max_total_bytes:
            raise AttachmentStagingError(
                "total_too_large",
                limit_bytes=policy.max_total_bytes,
            )
        sources.append((source, size))
    return sources, total_bytes


def _nearest_existing_path(path: Path) -> Path:
    candidate = path
    while not candidate.exists() and candidate.parent != candidate:
        candidate = candidate.parent
    return candidate


def _raise_if_staging_cancelled(should_stop: Callable[[], bool]) -> None:
    if should_stop():
        raise AttachmentStagingCancelled("Attachment staging was cancelled.")


def _workspace_path(root: Path, path: Path) -> Path:
    resolved = path.resolve()
    if resolved != root and root not in resolved.parents:
        raise ValueError(
            f"Attachment destination escapes the authorized workspace: {resolved}"
        )
    return resolved


def _archive_staging_file(
    path: Path,
    upload_dir: Path,
    workspace_root: Path,
) -> Path:
    archive_dir = _workspace_path(workspace_root, upload_dir / ".staging-archive")
    archive_dir.mkdir(parents=True, exist_ok=True)
    archive_dir = _workspace_path(workspace_root, archive_dir)
    archived = _workspace_path(
        workspace_root,
        _unique_upload_target(archive_dir, f"{path.name}.cancelled"),
    )
    path.replace(archived)
    return archived


def _archive_staging_files_best_effort(
    paths: list[Path],
    *,
    upload_dir: Path,
    workspace_root: Path,
) -> tuple[list[str], list[dict[str, str]]]:
    recovery_paths: list[str] = []
    cleanup_failures: list[dict[str, str]] = []
    seen: set[Path] = set()
    for path in paths:
        if path in seen:
            continue
        seen.add(path)
        try:
            if not path.exists():
                continue
            archived = _archive_staging_file(path, upload_dir, workspace_root)
        except Exception as exc:
            cleanup_failures.append(
                {
                    "path": str(path),
                    "error": _exception_text(exc),
                }
            )
            continue
        recovery_paths.append(str(archived))
    return recovery_paths, cleanup_failures


def _attach_cleanup_report(
    exc: Exception,
    *,
    recovery_paths: list[str],
    cleanup_failures: list[dict[str, str]],
) -> None:
    if isinstance(exc, AttachmentStagingCancelled):
        exc.recovery_paths.extend(recovery_paths)
        exc.cleanup_failures.extend(cleanup_failures)
        return
    if not isinstance(exc, AttachmentStagingError):
        return
    existing_paths = _detail_string_list(exc.details, "recovery_paths")
    existing_paths.extend(recovery_paths)
    if existing_paths:
        exc.details["recovery_paths"] = existing_paths
    existing_failures = _detail_cleanup_failures(exc.details)
    existing_failures.extend(cleanup_failures)
    if existing_failures:
        exc.details["cleanup_failures"] = existing_failures


def _exception_text(exc: Exception) -> str:
    message = str(exc).strip()
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def merge_input_with_uploads(
    current_text: str,
    rel_paths: list[str],
    tr: Translator,
) -> str:
    upload_text = upload_prompt_text(rel_paths, tr)
    current = current_text.strip()
    if not current:
        return upload_text
    return f"{current} {upload_text}"


def upload_prompt_text(rel_paths: list[str], tr: Translator) -> str:
    return tr.t("main.attach_prompt", files=", ".join(rel_paths))


def staging_error_text(
    reason_code: str,
    details: dict[str, object],
    tr: Translator,
) -> str:
    key = {
        "too_many_files": "main.attach_error.too_many_files",
        "file_too_large": "main.attach_error.file_too_large",
        "total_too_large": "main.attach_error.total_too_large",
        "insufficient_space": "main.attach_error.insufficient_space",
        "source_changed": "main.attach_error.source_changed",
        "cancelled_cleanup_incomplete": (
            "main.attach_error.cancelled_cleanup_incomplete"
        ),
    }.get(reason_code, "main.attach_error.copy_failed")
    message = tr.t(
        key,
        max_files=_detail_int(details, "max_files"),
        file_name=str(details.get("file_name") or ""),
        limit=_format_bytes(_detail_int(details, "limit_bytes")),
        required=_format_bytes(_detail_int(details, "required_bytes")),
    )
    recovery_paths = _detail_string_list(details, "recovery_paths")
    if recovery_paths:
        message = "\n".join(
            (
                message,
                tr.t(
                    "main.attach_error.recovery_paths",
                    paths="\n".join(recovery_paths),
                ),
            )
        )
    cleanup_failures = _detail_cleanup_failures(details)
    if cleanup_failures:
        failures = "\n".join(
            f"{item['path']}（{item['error']}）" for item in cleanup_failures
        )
        message = "\n".join(
            (
                message,
                tr.t(
                    "main.attach_error.cleanup_incomplete",
                    failures=failures,
                ),
            )
        )
    return message


def _detail_int(details: dict[str, object], key: str) -> int:
    value = details.get(key)
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float, str)):
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return 0
    return 0


def _detail_string_list(details: dict[str, object], key: str) -> list[str]:
    raw = details.get(key)
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(item) for item in raw if str(item).strip()]


def _detail_cleanup_failures(
    details: dict[str, object],
) -> list[dict[str, str]]:
    raw = details.get("cleanup_failures")
    if not isinstance(raw, (list, tuple)):
        return []
    failures: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").strip()
        error = str(item.get("error") or "").strip()
        if path or error:
            failures.append({"path": path, "error": error})
    return failures


def _format_bytes(value: int) -> str:
    size = max(0, int(value))
    for divisor, suffix in (
        (1024 * 1024 * 1024, "GB"),
        (1024 * 1024, "MB"),
        (1024, "KB"),
    ):
        if size >= divisor and size % divisor == 0:
            return f"{size // divisor} {suffix}"
    return f"{size} B"


def _unique_upload_target(
    upload_dir: Path,
    filename: str,
    *,
    reserved: set[Path] | None = None,
) -> Path:
    safe_name = Path(filename).name or "upload"
    target = upload_dir / safe_name
    reserved_paths = reserved or set()
    if not target.exists() and target not in reserved_paths:
        return target
    stem = target.stem or "upload"
    suffix = target.suffix
    for index in range(2, 1000):
        candidate = upload_dir / f"{stem}-{index}{suffix}"
        if not candidate.exists() and candidate not in reserved_paths:
            return candidate
    raise FileExistsError(f"Too many uploaded files named {safe_name}")
