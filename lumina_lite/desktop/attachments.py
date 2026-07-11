from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from lumina_lite.desktop.i18n import Translator

COPY_CHUNK_BYTES = 1024 * 1024


class AttachmentStagingCancelled(InterruptedError):
    pass


def copy_files_to_uploads(
    files: list[str],
    *,
    workspace_root: Path | str,
    should_stop: Callable[[], bool],
) -> list[str]:
    _raise_if_staging_cancelled(should_stop)
    root = Path(workspace_root).expanduser()
    upload_dir = root / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    staging_dir = upload_dir / ".staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    records: list[tuple[Path, Path, Path]] = []
    committed: list[Path] = []
    reserved: set[Path] = set()
    try:
        for value in files:
            _raise_if_staging_cancelled(should_stop)
            source = Path(value).expanduser()
            if not source.is_file():
                raise FileNotFoundError(str(source))
            target = _unique_upload_target(upload_dir, source.name, reserved=reserved)
            reserved.add(target)
            partial = staging_dir / f"{uuid4().hex}-{target.name}.part"
            _copy_file_in_chunks(source, partial, should_stop=should_stop)
            records.append((source, partial, target))
        _raise_if_staging_cancelled(should_stop)
        for _, partial, target in records:
            partial.replace(target)
            committed.append(target)
        return [target.relative_to(root).as_posix() for _, _, target in records]
    except Exception:
        for _, partial, target in records:
            if partial.exists():
                _archive_staging_file(partial, upload_dir)
            if target in committed and target.exists():
                _archive_staging_file(target, upload_dir)
        raise


def _copy_file_in_chunks(
    source: Path,
    partial: Path,
    *,
    should_stop: Callable[[], bool],
) -> None:
    try:
        with source.open("rb") as source_handle, partial.open("xb") as target_handle:
            while True:
                _raise_if_staging_cancelled(should_stop)
                chunk = source_handle.read(COPY_CHUNK_BYTES)
                if not chunk:
                    break
                target_handle.write(chunk)
            target_handle.flush()
            os.fsync(target_handle.fileno())
        shutil.copystat(source, partial)
        _raise_if_staging_cancelled(should_stop)
    except Exception:
        if partial.exists():
            _archive_staging_file(partial, partial.parent.parent)
        raise


def _raise_if_staging_cancelled(should_stop: Callable[[], bool]) -> None:
    if should_stop():
        raise AttachmentStagingCancelled("Attachment staging was cancelled.")


def _archive_staging_file(path: Path, upload_dir: Path) -> None:
    archive_dir = upload_dir / ".staging-archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    archived = _unique_upload_target(archive_dir, f"{path.name}.cancelled")
    path.replace(archived)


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
