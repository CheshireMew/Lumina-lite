from __future__ import annotations

import faulthandler
import logging
import os
import platform
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from lumina_lite import __version__
from lumina_lite.contracts.events import EventType, RuntimeEvent
from lumina_lite.diagnostic_redaction import developer_json, redact_text_secrets
from lumina_lite.observability import current_observability_context
from lumina_lite.subprocess_environment import run_external_process

LOG_DIRECTORY_NAME = "logs"
LOG_FILE_NAME = "lumina-lite.log"
LOG_FILE_MAX_BYTES = 25 * 1024 * 1024
LOG_FILE_BACKUP_COUNT = 12
CRASH_LOG_FILE_NAME = "lumina-crash.log"
GIT_METADATA_FILE_MAX_BYTES = 1024 * 1024

logger = logging.getLogger("lumina_lite.runtime_events")
_crash_log_handle: Any = None
_crash_log_path: Path | None = None
_exception_logging_installed = False
_qt_message_handler: Any = None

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
    if any(
        getattr(handler, "_lumina_console_handler", False)
        for handler in namespace_logger.handlers
    ):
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
    from logging.handlers import RotatingFileHandler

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
    global _crash_log_handle, _crash_log_path
    global _exception_logging_installed, _qt_message_handler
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
        def log_uncaught(
            exc_type: type[BaseException],
            exc: BaseException,
            tb: Any,
        ) -> None:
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
            logging.getLogger("lumina_lite.crash").exception(
                "Could not install Qt message handler"
            )
    return crash_path


def runtime_environment_snapshot(
    project_root: str | Path | None = None,
) -> dict[str, object]:
    try:
        import PySide6
        from PySide6.QtCore import qVersion

        pyside_version = str(getattr(PySide6, "__version__", ""))
        qt_version = str(qVersion())
    except ImportError:
        pyside_version = ""
        qt_version = ""
    root = (
        Path(project_root).resolve()
        if project_root is not None
        else Path.cwd().resolve()
    )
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


def log_runtime_event(event: RuntimeEvent) -> None:
    if event.type not in _LOGGED_EVENTS or not logger.isEnabledFor(logging.INFO):
        return
    logger.info(
        "RUNTIME EVENT %s | event_time=%s\n%s",
        event.type.value,
        event.created_at.isoformat(),
        developer_json(event.payload),
    )
