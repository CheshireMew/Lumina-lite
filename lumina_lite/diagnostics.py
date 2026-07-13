from __future__ import annotations

import faulthandler
import hashlib
import json
import logging
import os
import platform
import re
import subprocess
import sys
import threading
from collections.abc import Mapping, Sequence
from dataclasses import asdict, is_dataclass
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

from lumina_lite import __version__
from lumina_lite.companion.events import EventType, RuntimeEvent
from lumina_lite.observability import current_observability_context

logger = logging.getLogger("lumina_lite.runtime_events")

LOG_DIRECTORY_NAME = "logs"
LOG_FILE_NAME = "lumina-lite.log"
LOG_FILE_MAX_BYTES = 25 * 1024 * 1024
LOG_FILE_BACKUP_COUNT = 12
CRASH_LOG_FILE_NAME = "lumina-crash.log"

_crash_log_handle: Any = None
_crash_log_path: Path | None = None
_exception_logging_installed = False
_qt_message_handler: Any = None

_SENSITIVE_KEYS = {
    "api_key",
    "apikey",
    "authorization",
    "password",
    "secret",
    "token",
}
_LOGGED_EVENTS = {
    EventType.AGENT_CLI_ERROR_DELTA,
    EventType.AGENT_CLI_JSON,
    EventType.AGENT_CLI_OUTPUT_DELTA,
    EventType.AGENT_CLI_PERMISSION_REQUIRED,
    EventType.AGENT_DECISION_MADE,
    EventType.AGENT_STEP_FINISHED,
    EventType.AGENT_STEP_STARTED,
    EventType.AGENT_TASK_FINISHED,
    EventType.AGENT_TASK_PLAN_CREATED,
    EventType.AGENT_TASK_STARTED,
    EventType.ASSISTANT_MESSAGE_FINISHED,
    EventType.ASSISTANT_MESSAGE_INTERRUPTED,
    EventType.COMPANION_TURN_ASSESSED,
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
    return logging.Formatter(
        fmt=(
            "%(asctime)s.%(msecs)03d | %(levelname)s | %(threadName)s | %(name)s "
            "| trace=%(trace_id)s | parent=%(trace_parent_id)s | turn=%(trace_turn_id)s | task=%(trace_task_id)s "
            "| op=%(trace_operation)s | %(message)s"
        ),
        datefmt="%Y-%m-%d %H:%M:%S",
    )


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
    git_dir = root / ".git"
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref: "):
            return head[:40]
        ref = head.removeprefix("ref: ").strip()
        return (git_dir / ref).read_text(encoding="utf-8").strip()[:40]
    except OSError:
        return ""


def _git_dirty(root: Path) -> bool | None:
    if not (root / ".git").exists():
        return None
    try:
        completed = subprocess.run(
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
    output_path = output_dir / f"lumina-diagnostic-{timestamp}.zip"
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
    with ZipFile(output_path, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", developer_json(manifest) + "\n")
        archive.writestr("environment.json", developer_json(environment) + "\n")
        archive.writestr("config/config.json", developer_json(_plain_value(config)) + "\n")
        if runtime_snapshot is not None:
            archive.writestr("runtime/snapshot.json", developer_json(runtime_snapshot) + "\n")
        logs_dir = root / LOG_DIRECTORY_NAME
        for path in sorted(logs_dir.glob("lumina-lite.log*")):
            if path.is_file():
                archive.writestr(
                    f"logs/{path.name}",
                    redact_text_secrets(path.read_text(encoding="utf-8", errors="replace")),
                )
        crash_path = logs_dir / CRASH_LOG_FILE_NAME
        if crash_path.is_file():
            archive.writestr(
                f"logs/{crash_path.name}",
                redact_text_secrets(crash_path.read_text(encoding="utf-8", errors="replace")),
            )
        memory_path = Path(memory_root).resolve()
        for folder in ("history", "items", "curation", "audit"):
            source = memory_path / folder
            if not source.is_dir():
                continue
            for path in sorted(source.rglob("*")):
                if not path.is_file():
                    continue
                relative = path.relative_to(memory_path).as_posix()
                archive.writestr(
                    f"memory/{relative}",
                    redact_text_secrets(path.read_text(encoding="utf-8", errors="replace")),
                )
        audit_dir = root / "audit"
        if audit_dir.is_dir():
            for path in sorted(audit_dir.rglob("*")):
                if path.is_file():
                    archive.writestr(
                        f"audit/{path.relative_to(audit_dir).as_posix()}",
                        redact_text_secrets(path.read_text(encoding="utf-8", errors="replace")),
                    )
    logger.info("DIAGNOSTIC BUNDLE EXPORT FINISHED | output=%s", output_path)
    return output_path


def redact_text_secrets(text: str) -> str:
    redacted = re.sub(
        r"(?i)\bBearer\s+[A-Za-z0-9._~+\-/=]+",
        "Bearer [redacted]",
        text,
    )
    redacted = re.sub(r"\bsk-[A-Za-z0-9_-]{12,}\b", "[redacted]", redacted)
    redacted = re.sub(
        r"(?i)(api[_-]?key|auth[_-]?token|authorization|password|secret)"
        r"(\s*[\"']?\s*[:=]\s*[\"']?)([^\"'\s,}\]]+)",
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
    for field in sorted(set(previous) | set(current)):
        old = previous.get(field)
        new = current.get(field)
        if old == new:
            continue
        key = field.rsplit(".", 1)[-1]
        changes.append(
            {
                "field": field,
                "before": redact_sensitive(old, parent_key=key),
                "after": redact_sensitive(new, parent_key=key),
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
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return record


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
