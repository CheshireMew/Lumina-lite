from __future__ import annotations

import faulthandler
import hashlib
import json
import logging
import os
import platform
import re
import stat
import subprocess
import sys
import threading
from collections.abc import Mapping, Sequence
from dataclasses import asdict, is_dataclass
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from lumina_lite import __version__
from lumina_lite.atomic_io import durable_append_text
from lumina_lite.companion.events import EventType, RuntimeEvent
from lumina_lite.observability import current_observability_context
from lumina_lite.subprocess_environment import run_external_process

logger = logging.getLogger("lumina_lite.runtime_events")

LOG_DIRECTORY_NAME = "logs"
LOG_FILE_NAME = "lumina-lite.log"
LOG_FILE_MAX_BYTES = 25 * 1024 * 1024
LOG_FILE_BACKUP_COUNT = 12
CRASH_LOG_FILE_NAME = "lumina-crash.log"
DIAGNOSTIC_TOTAL_MAX_BYTES = 64 * 1024 * 1024
DIAGNOSTIC_FILE_MAX_BYTES = 4 * 1024 * 1024
DIAGNOSTIC_FILE_MAX_COUNT = 512
DIAGNOSTIC_SCAN_MAX_ENTRIES = 8_192
DIAGNOSTIC_OMISSIONS_RESERVE_BYTES = 256 * 1024
DIAGNOSTIC_OMISSION_DETAIL_LIMIT = 256
GIT_METADATA_FILE_MAX_BYTES = 1024 * 1024
CONFIG_AUDIT_VALUE_MAX_CHARACTERS = 4_096
CONFIG_AUDIT_FIELD_MAX_CHARACTERS = 512
CONFIG_AUDIT_MAX_CHANGES = 256
CONFIG_AUDIT_RECORD_MAX_BYTES = 4 * 1024 * 1024
CONFIG_AUDIT_FILE_MAX_BYTES = 16 * 1024 * 1024

_crash_log_handle: Any = None
_crash_log_path: Path | None = None
_exception_logging_installed = False
_qt_message_handler: Any = None
_config_audit_lock = threading.RLock()

_SENSITIVE_KEYS = {
    "api_key",
    "apikey",
    "authorization",
    "password",
    "secret",
    "token",
}
_LOGGED_EVENTS = {
    EventType.AGENT_CLI_PERMISSION_REQUIRED,
    EventType.AGENT_DECISION_MADE,
    EventType.AGENT_STEP_FINISHED,
    EventType.AGENT_STEP_STARTED,
    EventType.AGENT_TASK_FINISHED,
    EventType.AGENT_TASK_PLAN_CREATED,
    EventType.AGENT_TASK_STARTED,
    EventType.ASSISTANT_MESSAGE_FINISHED,
    EventType.ASSISTANT_MESSAGE_INTERRUPTED,
    EventType.ROLE_TURN_DECIDED,
    EventType.CONFIG_CHANGED,
    EventType.CONFIG_RECOVERY_NOTICE,
    EventType.CONTEXT_PACK_BUILT,
    EventType.MEMORY_INDEX_REBUILT,
    EventType.MEMORY_ITEM_ARCHIVED,
    EventType.MEMORY_ITEM_CONFIRMED,
    EventType.MEMORY_ITEM_CREATED,
    EventType.MEMORY_ITEM_PENDING,
    EventType.MEMORY_ITEM_UPDATED,
    EventType.MEMORY_TURN_RECORDED,
    EventType.RUNTIME_ERROR,
    EventType.RUNTIME_READY,
    EventType.SETUP_CHECK_COMPLETED,
    EventType.STT_FINISHED,
    EventType.STT_STARTED,
    EventType.TTS_FINISHED,
    EventType.TTS_STARTED,
    EventType.TURN_FAILED,
    EventType.TURN_FINISHED,
    EventType.TURN_REJECTED,
    EventType.TURN_STARTED,
    EventType.TURN_STATUS,
    EventType.USER_MESSAGE_RECORDED,
}


def configure_console_logging() -> None:
    namespace_logger = logging.getLogger("lumina_lite")
    level_name = os.environ.get("LUMINA_LITE_LOG_LEVEL", "INFO").strip().upper()
    level = getattr(logging, level_name, logging.INFO)
    namespace_logger.setLevel(level)
    namespace_logger.propagate = False
    if any(getattr(handler, "_lumina_console_handler", False) for handler in namespace_logger.handlers):
        return
    stream = sys.stdout or sys.__stdout__
    if stream is None:
        return
    handler = logging.StreamHandler(stream)
    handler._lumina_console_handler = True  # type: ignore[attr-defined]
    handler.setLevel(level)
    handler.addFilter(_ObservabilityFilter())
    handler.setFormatter(_log_formatter())
    namespace_logger.addHandler(handler)


def log_file_path(data_dir: str | Path) -> Path:
    return Path(data_dir).resolve() / LOG_DIRECTORY_NAME / LOG_FILE_NAME


def configure_file_logging(data_dir: str | Path) -> Path:
    namespace_logger = logging.getLogger("lumina_lite")
    path = log_file_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    for handler in tuple(namespace_logger.handlers):
        if not getattr(handler, "_lumina_file_handler", False):
            continue
        current = Path(str(getattr(handler, "baseFilename", ""))).resolve()
        if current == path:
            return path
        namespace_logger.removeHandler(handler)
        handler.close()
    handler = RotatingFileHandler(
        path,
        maxBytes=LOG_FILE_MAX_BYTES,
        backupCount=LOG_FILE_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler._lumina_file_handler = True  # type: ignore[attr-defined]
    handler.setLevel(namespace_logger.level or logging.INFO)
    handler.addFilter(_ObservabilityFilter())
    handler.setFormatter(_log_formatter())
    namespace_logger.addHandler(handler)
    return path


def _log_formatter() -> logging.Formatter:
    return _RedactingFormatter(
        fmt=(
            "%(asctime)s.%(msecs)03d | %(levelname)s | %(threadName)s | %(name)s "
            "| trace=%(trace_id)s | parent=%(trace_parent_id)s | turn=%(trace_turn_id)s | task=%(trace_task_id)s "
            "| op=%(trace_operation)s | %(message)s"
        ),
        datefmt="%Y-%m-%d %H:%M:%S",
    )


class _RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact_text_secrets(super().format(record))


class _ObservabilityFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        for key, value in current_observability_context().as_log_fields().items():
            setattr(record, key, value)
        return True


def install_global_exception_logging(data_dir: str | Path) -> Path:
    global _crash_log_handle, _crash_log_path, _exception_logging_installed, _qt_message_handler
    crash_path = Path(data_dir).resolve() / LOG_DIRECTORY_NAME / CRASH_LOG_FILE_NAME
    crash_path.parent.mkdir(parents=True, exist_ok=True)
    if _crash_log_handle is not None and _crash_log_path != crash_path:
        faulthandler.disable()
        _crash_log_handle.close()
        _crash_log_handle = None
    if _crash_log_handle is None:
        _crash_log_handle = crash_path.open("a", encoding="utf-8", buffering=1)
        _crash_log_path = crash_path
        faulthandler.enable(file=_crash_log_handle, all_threads=True)
    if not _exception_logging_installed:
        def log_uncaught(exc_type: type[BaseException], exc: BaseException, tb: Any) -> None:
            logging.getLogger("lumina_lite.crash").critical(
                "UNCAUGHT MAIN THREAD EXCEPTION",
                exc_info=(exc_type, exc, tb),
            )

        def log_thread_uncaught(args: threading.ExceptHookArgs) -> None:
            exc_info = (
                (args.exc_type, args.exc_value, args.exc_traceback)
                if args.exc_value is not None
                else None
            )
            logging.getLogger("lumina_lite.crash").critical(
                "UNCAUGHT THREAD EXCEPTION | thread=%s",
                getattr(args.thread, "name", "unknown"),
                exc_info=exc_info,
            )

        sys.excepthook = log_uncaught
        threading.excepthook = log_thread_uncaught
        _exception_logging_installed = True
    if _qt_message_handler is None:
        try:
            from PySide6.QtCore import QtMsgType, qInstallMessageHandler

            qt_logger = logging.getLogger("lumina_lite.qt")

            def handle_qt_message(mode: Any, context: Any, message: str) -> None:
                details = {
                    "message": message,
                    "file": str(getattr(context, "file", "") or ""),
                    "line": int(getattr(context, "line", 0) or 0),
                    "function": str(getattr(context, "function", "") or ""),
                    "category": str(getattr(context, "category", "") or ""),
                }
                if mode == QtMsgType.QtDebugMsg:
                    qt_logger.debug("QT MESSAGE\n%s", developer_json(details))
                elif mode == QtMsgType.QtInfoMsg:
                    qt_logger.info("QT MESSAGE\n%s", developer_json(details))
                elif mode == QtMsgType.QtWarningMsg:
                    qt_logger.warning("QT MESSAGE\n%s", developer_json(details))
                else:
                    qt_logger.error("QT MESSAGE\n%s", developer_json(details))

            _qt_message_handler = handle_qt_message
            qInstallMessageHandler(_qt_message_handler)
        except (ImportError, RuntimeError):
            logging.getLogger("lumina_lite.crash").exception("Could not install Qt message handler")
    return crash_path


def runtime_environment_snapshot(project_root: str | Path | None = None) -> dict[str, object]:
    try:
        import PySide6
        from PySide6.QtCore import qVersion

        pyside_version = str(getattr(PySide6, "__version__", ""))
        qt_version = str(qVersion())
    except ImportError:
        pyside_version = ""
        qt_version = ""
    root = Path(project_root).resolve() if project_root is not None else Path.cwd().resolve()
    return {
        "app_version": __version__,
        "build_id": os.environ.get("LUMINA_LITE_BUILD_ID", ""),
        "git_revision": _git_revision(root),
        "git_dirty": _git_dirty(root),
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "python_executable": sys.executable,
        "pyside_version": pyside_version,
        "qt_version": qt_version,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "frozen": bool(getattr(sys, "frozen", False)),
    }


def _git_revision(root: Path) -> str:
    git_dir = _git_directory(root)
    if git_dir is None:
        return ""
    try:
        head = _read_bounded_text(git_dir / "HEAD", limit=4_096).strip()
        if not head.startswith("ref: "):
            return head[:40]
        ref = head.removeprefix("ref: ").strip()
        loose_ref = git_dir / ref
        if loose_ref.is_file():
            return _read_bounded_text(loose_ref, limit=4_096).strip()[:40]
        packed = _read_bounded_text(
            git_dir / "packed-refs",
            limit=GIT_METADATA_FILE_MAX_BYTES,
        )
        for line in packed.splitlines():
            if not line or line.startswith(("#", "^")):
                continue
            revision, separator, packed_ref = line.partition(" ")
            if separator and packed_ref == ref:
                return revision[:40]
    except (OSError, ValueError):
        return ""
    return ""


def _git_directory(root: Path) -> Path | None:
    marker = root / ".git"
    if marker.is_dir():
        return marker.resolve()
    if not marker.is_file():
        return None
    try:
        pointer = _read_bounded_text(marker, limit=4_096).strip()
    except (OSError, ValueError):
        return None
    if not pointer.lower().startswith("gitdir:"):
        return None
    value = pointer.split(":", 1)[1].strip()
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    return resolved if resolved.is_dir() else None


def _read_bounded_text(path: Path, *, limit: int) -> str:
    with path.open("rb") as handle:
        payload = handle.read(limit + 1)
    if len(payload) > limit:
        raise ValueError(f"Text file exceeds {limit} bytes: {path}")
    return payload.decode("utf-8")


def _git_dirty(root: Path) -> bool | None:
    if not (root / ".git").exists():
        return None
    try:
        completed = run_external_process(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=root,
            text=True,
            capture_output=True,
            timeout=3,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return bool(completed.stdout.strip()) if completed.returncode == 0 else None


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
            writer.write_json("config/config.json", _plain_value(config))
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
                    frozenset({"archive"})
                    if folder == "history"
                    else frozenset()
                )
                for path in _collect_diagnostic_files(
                    source,
                    writer,
                    excluded_top_level_directories=(
                        excluded_top_level_directories
                    ),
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
            payload, original_bytes, truncated, partial_line_omitted = _read_redacted_text_window(
                source,
                max_bytes=read_limit,
                keep_tail=keep_tail,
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
                        for _, path in sorted(files, key=lambda item: (item[0], str(item[1])), reverse=True)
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
        for _, path in sorted(files, key=lambda item: (item[0], str(item[1])), reverse=True)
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
    payload = redact_text_secrets(raw.decode("utf-8", errors="replace")).encode("utf-8")
    if len(payload) > max_bytes:
        # Redaction can theoretically expand adversarial input. Never cut the
        # transformed text because doing so could expose a secret fragment.
        return b"", original_bytes, True, True
    return payload, original_bytes, True, partial_line_omitted


def _bounded_diagnostic_text(value: str, *, max_characters: int = 1_024) -> str:
    redacted = redact_text_secrets(value)
    if len(redacted) <= max_characters:
        return redacted
    return redacted[:max_characters] + "…[truncated]"


def redact_text_secrets(text: str) -> str:
    redacted = re.sub(
        r"(?i)\b(Bearer|Basic)\s+(?!\[redacted\])[A-Za-z0-9._~+\-/=]+",
        lambda match: f"{match.group(1)} [redacted]",
        text,
    )
    redacted = re.sub(r"\bsk-[A-Za-z0-9_-]{12,}\b", "[redacted]", redacted)
    redacted = re.sub(
        r"(?i)(authorization)(\s*[\"']?\s*[:=]\s*[\"']?)"
        r"(?!Bearer\b|Basic\b|\[redacted\])([^\"'\s,}\]]+)",
        lambda match: f"{match.group(1)}{match.group(2)}[redacted]",
        redacted,
    )
    redacted = re.sub(
        r"(?i)(api[_-]?key|auth[_-]?token|password|secret)"
        r"(\s*[\"']?\s*[:=]\s*[\"']?)(?!\[redacted\])([^\"'\s,}\]]+)",
        lambda match: f"{match.group(1)}{match.group(2)}[redacted]",
        redacted,
    )
    return redacted


def log_runtime_event(event: RuntimeEvent) -> None:
    if event.type not in _LOGGED_EVENTS or not logger.isEnabledFor(logging.INFO):
        return
    logger.info(
        "RUNTIME EVENT %s | event_time=%s\n%s",
        event.type.value,
        event.created_at.isoformat(),
        developer_json(event.payload),
    )


def developer_json(value: object) -> str:
    return json.dumps(redact_sensitive(value), ensure_ascii=False, indent=2, default=str)


def config_revision(value: object) -> str:
    normalized = redact_sensitive(_plain_value(value))
    payload = json.dumps(normalized, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def config_change_audit(before: object, after: object) -> list[dict[str, object]]:
    previous = _flatten_value(_plain_value(before))
    current = _flatten_value(_plain_value(after))
    changes: list[dict[str, object]] = []
    changed_fields = [
        field
        for field in sorted(set(previous) | set(current))
        if previous.get(field) != current.get(field)
    ]
    visible_fields = changed_fields[:CONFIG_AUDIT_MAX_CHANGES]
    for field in visible_fields:
        old = previous.get(field)
        new = current.get(field)
        key = field.rsplit(".", 1)[-1]
        changes.append(
            {
                "field": _bounded_config_audit_field(field),
                "before": _bounded_config_audit_value(
                    redact_sensitive(old, parent_key=key)
                ),
                "after": _bounded_config_audit_value(
                    redact_sensitive(new, parent_key=key)
                ),
            }
        )
    omitted = len(changed_fields) - len(visible_fields)
    if omitted:
        changes.append(
            {
                "field": "<omitted>",
                "omitted_change_count": omitted,
            }
        )
    return changes


def append_config_audit(
    *,
    data_dir: str | Path,
    config_path: str | Path | None,
    before: object,
    after: object,
    persisted: bool,
) -> dict[str, object]:
    context = current_observability_context()
    record = {
        "time": datetime.now().astimezone().isoformat(),
        "trace_id": context.trace_id,
        "session_id": context.session_id,
        "turn_id": context.turn_id,
        "operation": context.operation,
        "config_path": str(config_path or ""),
        "persisted": persisted,
        "before_revision": config_revision(before),
        "after_revision": config_revision(after),
        "changes": config_change_audit(before, after),
    }
    path = Path(data_dir).resolve() / "audit" / "config_changes.jsonl"
    line = json.dumps(
        record,
        ensure_ascii=False,
        default=str,
        separators=(",", ":"),
    ) + "\n"
    encoded = line.encode("utf-8")
    if len(encoded) > CONFIG_AUDIT_RECORD_MAX_BYTES:
        raise ConfigAuditBoundaryError(
            "config_audit_record_too_large:"
            f"{len(encoded)}>{CONFIG_AUDIT_RECORD_MAX_BYTES}"
        )
    with _config_audit_lock:
        current_size = path.stat().st_size if path.is_file() else 0
        if current_size + len(encoded) > CONFIG_AUDIT_FILE_MAX_BYTES:
            _archive_config_audit(path)
        durable_append_text(path, line)
    return {
        **record,
        "audit_path": str(path),
        "audit_written": True,
    }


class ConfigAuditBoundaryError(OSError):
    pass


def _archive_config_audit(path: Path) -> Path | None:
    if not path.is_file():
        return None
    archive_directory = path.parent / "archive"
    archive_directory.mkdir(parents=True, exist_ok=True)
    archive = archive_directory / (
        f"{path.stem}."
        f"{datetime.now().astimezone().strftime('%Y%m%dT%H%M%S%f%z')}."
        f"{uuid4().hex[:8]}"
        f"{path.suffix}"
    )
    os.replace(path, archive)
    return archive


def _bounded_config_audit_field(value: str) -> str:
    if len(value) <= CONFIG_AUDIT_FIELD_MAX_CHARACTERS:
        return value
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    suffix = f"…#sha256:{digest}"
    preview = value[
        : max(0, CONFIG_AUDIT_FIELD_MAX_CHARACTERS - len(suffix))
    ].rstrip()
    return f"{preview}{suffix}"


def _bounded_config_audit_value(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = value if isinstance(value, str) else str(value)
    if len(text) <= CONFIG_AUDIT_VALUE_MAX_CHARACTERS:
        return text
    return {
        "preview": (
            text[: max(0, CONFIG_AUDIT_VALUE_MAX_CHARACTERS - 1)].rstrip()
            + "…"
        ),
        "characters": len(text),
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "truncated": True,
    }


def _plain_value(value: object) -> object:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    return value


def _flatten_value(value: object, prefix: str = "") -> dict[str, object]:
    if isinstance(value, Mapping):
        flattened: dict[str, object] = {}
        for key, item in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            flattened.update(_flatten_value(item, path))
        return flattened
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        flattened = {}
        for index, item in enumerate(value):
            path = f"{prefix}[{index}]"
            flattened.update(_flatten_value(item, path))
        return flattened or {prefix: []}
    return {prefix: value}


def redact_sensitive(value: object, *, parent_key: str = "") -> object:
    if _is_sensitive_key(parent_key):
        return "<redacted>"
    if isinstance(value, str):
        return redact_text_secrets(value)
    if isinstance(value, Mapping):
        return {
            str(key): redact_sensitive(item, parent_key=str(key))
            for key, item in value.items()
        }
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [redact_sensitive(item) for item in value]
    return value


def _is_sensitive_key(key: str) -> bool:
    normalized = key.strip().lower().replace("-", "_")
    return normalized in _SENSITIVE_KEYS or normalized.endswith(
        ("_api_key", "_password", "_secret", "_token")
    )
