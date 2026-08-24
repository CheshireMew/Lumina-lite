from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication

from lumina_lite.companion.runtime_contracts import SystemRuntimePort
from lumina_lite.desktop.i18n import Translator, translator
from lumina_lite.desktop.task_runner import DesktopTaskRunner, DesktopWorkLane
from lumina_lite.diagnostics import create_diagnostic_bundle, log_file_path
from lumina_lite.observability import new_trace_id, observability_scope

LOG_VIEW_TAIL_BYTES = 400_000
LOG_REFRESH_TASK_TOKEN = "log-tail-refresh"


@dataclass(frozen=True, slots=True)
class LogTailUpdate:
    text: str
    payload: str
    trim_start: int
    trim_count: int
    reset: bool


class IncrementalLogTailReader:
    """Read only newly appended log bytes and keep one bounded display tail."""

    def __init__(self, max_bytes: int = LOG_VIEW_TAIL_BYTES) -> None:
        self._max_bytes = max(0, int(max_bytes))
        self._identity: tuple[str, int, int] | None = None
        self._offset = 0
        self._tail = b""
        self._notice_prefix = ""
        self._text = ""

    def read(self, path: str | Path, *, omitted_notice: str) -> LogTailUpdate | None:
        target = Path(path)
        try:
            stat = target.stat()
        except OSError:
            if not self._text:
                return None
            return self._reset_empty()
        identity = (str(target.resolve()), int(stat.st_dev), int(stat.st_ino))
        if identity != self._identity or stat.st_size < self._offset:
            return self._read_reset(target, stat.st_size, identity, omitted_notice)
        if stat.st_size == self._offset:
            return None
        growth = stat.st_size - self._offset
        if growth > self._max_bytes:
            return self._read_reset(target, stat.st_size, identity, omitted_notice)
        try:
            with target.open("rb") as handle:
                handle.seek(self._offset)
                appended = handle.read(growth)
        except OSError:
            return None
        if not appended:
            return None
        previous_notice = self._notice_prefix
        combined = self._tail + appended
        cut = max(0, len(combined) - self._max_bytes)
        cut = _next_utf8_boundary(combined, cut)
        removed = self._tail[: min(cut, len(self._tail))]
        self._tail = combined[cut:]
        self._offset += len(appended)
        omitted = max(0, self._offset - len(self._tail))
        self._notice_prefix = _log_notice(omitted, omitted_notice)
        tail_text = self._tail.decode("utf-8", errors="replace")
        self._text = self._notice_prefix + tail_text
        if previous_notice != self._notice_prefix or cut > len(removed):
            return LogTailUpdate(self._text, self._text, 0, 0, True)
        return LogTailUpdate(
            self._text,
            appended.decode("utf-8", errors="replace"),
            len(self._notice_prefix),
            len(removed.decode("utf-8", errors="replace")),
            False,
        )

    def _read_reset(
        self,
        target: Path,
        size: int,
        identity: tuple[str, int, int],
        omitted_notice: str,
    ) -> LogTailUpdate | None:
        offset = max(0, size - self._max_bytes)
        try:
            with target.open("rb") as handle:
                handle.seek(offset)
                tail = handle.read(self._max_bytes)
        except OSError:
            return None
        skipped = _next_utf8_boundary(tail, 0)
        tail = tail[skipped:]
        omitted = offset + skipped
        self._identity = identity
        self._offset = size
        self._tail = tail
        self._notice_prefix = _log_notice(omitted, omitted_notice)
        self._text = self._notice_prefix + tail.decode("utf-8", errors="replace")
        return LogTailUpdate(self._text, self._text, 0, 0, True)

    def _reset_empty(self) -> LogTailUpdate:
        self._identity = None
        self._offset = 0
        self._tail = b""
        self._notice_prefix = ""
        self._text = ""
        return LogTailUpdate("", "", 0, 0, True)


def _next_utf8_boundary(value: bytes, offset: int) -> int:
    boundary = min(max(0, offset), len(value))
    while boundary < len(value) and value[boundary] & 0xC0 == 0x80:
        boundary += 1
    return boundary


def _log_notice(omitted: int, notice: str) -> str:
    if omitted <= 0:
        return ""
    message = notice or (
        f"… {omitted} earlier bytes omitted; open the log file for full content …"
    )
    return message + "\n\n"


def agent_artifact_folder_from_link(
    link: str,
    workspace_root: str | Path,
) -> Path | None:
    parsed = urlparse(str(link or ""))
    if parsed.scheme != "lumina-folder":
        return None
    values = parse_qs(parsed.query).get("path", [])
    if not values or not values[0].strip():
        return None
    root = Path(workspace_root).resolve()
    candidate = Path(values[0]).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    folder = candidate if candidate.is_dir() else candidate.parent
    return folder if folder.is_dir() else None


def mask_api_key(value: str) -> str:
    secret = str(value or "")
    if not secret:
        return ""
    if len(secret) <= 12:
        return "*" * len(secret)
    prefix = secret[:8]
    suffix = secret[-4:]
    hidden_count = max(8, min(24, len(secret) - len(prefix) - len(suffix)))
    return f"{prefix}{'*' * hidden_count}{suffix}"


def read_log_tail(
    path: str | Path,
    *,
    max_bytes: int = LOG_VIEW_TAIL_BYTES,
    omitted_notice: str = "",
) -> str:
    target = Path(path)
    limit = max(0, int(max_bytes))
    try:
        with target.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            omitted = max(0, size - limit)
            handle.seek(omitted)
            content = handle.read(limit).decode("utf-8", errors="replace")
    except OSError:
        return ""
    if omitted:
        notice = omitted_notice or (
            f"… {omitted} earlier bytes omitted; open the log file for full content …"
        )
        return f"{notice}\n\n{content}"
    return content


class QmlSystemBridge(QObject):
    uiChanged = Signal()
    logChanged = Signal()
    logTailUpdated = Signal(str, int, int, bool)
    toastChanged = Signal()
    languageChanged = Signal()
    windowActionRequested = Signal(str)

    def __init__(
        self,
        *,
        runtime: SystemRuntimePort,
        task_runner: DesktopTaskRunner,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._task_runner = task_runner
        self._i18n = translator(runtime.config.app.language)
        self._language = runtime.config.app.language
        self._translation_revision = 0
        self._log_text = ""
        self._log_tail_reader = IncrementalLogTailReader()
        self._log_refresh_pending = False
        self._toast: dict[str, str] = {}
        self._diagnostic_export_confirmation_pending = False

    @property
    def i18n(self) -> Translator:
        return self._i18n

    @Property(str, notify=uiChanged)
    def appName(self) -> str:
        return self.app_name

    @property
    def app_name(self) -> str:
        return self._runtime.config.app.name

    @Property(str, notify=languageChanged)
    def language(self) -> str:
        return self._language

    @Property(int, notify=languageChanged)
    def translationRevision(self) -> int:
        return self._translation_revision

    @Property(str, notify=uiChanged)
    def backgroundSource(self) -> str:
        path = Path(self._runtime.config.desktop.background_image.strip())
        return QUrl.fromLocalFile(str(path)).toString() if path.is_file() else ""

    @Property(str, notify=logChanged)
    def logText(self) -> str:
        return self._log_text

    @Property("QVariantMap", notify=toastChanged)  # type: ignore[arg-type]
    def toast(self) -> dict[str, str]:
        return dict(self._toast)

    @Slot(str, result=str)
    def tr(self, key: str) -> str:  # type: ignore[override]
        return self._i18n.t(key)

    @Slot(str, "QVariantMap", result=str)
    def trv(self, key: str, values: dict[str, object]) -> str:
        return self._i18n.t(key, **dict(values))

    @Slot(str, result=str)
    def maskSecret(self, value: str) -> str:
        return mask_api_key(value)

    @Slot(str, result=bool)
    def copyText(self, value: str) -> bool:
        text = str(value or "")
        if not text or QGuiApplication.instance() is None:
            return False
        QGuiApplication.clipboard().setText(text)
        return True

    @Slot(str, result=bool)
    def openMessageLink(self, link: str) -> bool:
        folder = agent_artifact_folder_from_link(
            link,
            self._runtime.config.agent.workspace_root,
        )
        if folder is not None:
            return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))))
        parsed = urlparse(str(link or ""))
        if parsed.scheme in {"http", "https", "mailto"}:
            return bool(QDesktopServices.openUrl(QUrl(link)))
        return False

    @Slot(str, result=bool)
    def openWorkspaceItem(self, relative_path: str) -> bool:
        target = self._workspace_item(relative_path)
        if target is None or not target.exists():
            return False
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))))

    @Slot(str, result=bool)
    def revealWorkspaceItem(self, relative_path: str) -> bool:
        target = self._workspace_item(relative_path)
        if target is None:
            return False
        if target.exists():
            import subprocess

            try:
                subprocess.Popen(
                    ["explorer.exe", "/select,", str(target)],
                    close_fds=True,
                )
                return True
            except OSError:
                return False
        parent = target.parent
        return bool(
            parent.is_dir()
            and QDesktopServices.openUrl(QUrl.fromLocalFile(str(parent)))
        )

    def _workspace_item(self, relative_path: str) -> Path | None:
        root = Path(self._runtime.config.agent.workspace_root).resolve()
        candidate = (root / str(relative_path or "")).resolve()
        if candidate == root or root not in candidate.parents:
            return None
        return candidate

    @Slot(result=bool)
    def openLogFolder(self) -> bool:
        folder = log_file_path(self._runtime.config.app.data_dir).parent
        folder.mkdir(parents=True, exist_ok=True)
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))))

    @Slot(result=bool)
    def openHistoryArchiveFolder(self) -> bool:
        folder = Path(self._runtime.history_archive_directory()).resolve()
        folder.mkdir(parents=True, exist_ok=True)
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))))

    @Slot()
    def refreshLogs(self) -> None:
        if self._task_runner.is_running(LOG_REFRESH_TASK_TOKEN):
            self._log_refresh_pending = True
            return
        self._start_log_refresh()

    def _start_log_refresh(self) -> None:
        path = log_file_path(self._runtime.config.app.data_dir)
        notice = self._i18n.t("main.logs.omitted", count=LOG_VIEW_TAIL_BYTES)
        self._log_refresh_pending = False
        self._task_runner.start(
            LOG_REFRESH_TASK_TOKEN,
            lambda: self._log_tail_reader.read(path, omitted_notice=notice),
            self._finish_log_refresh,
            lane=DesktopWorkLane.IO,
            settled=self._settle_log_refresh,
        )

    def _finish_log_refresh(self, result: Any) -> None:
        if not isinstance(result, LogTailUpdate):
            return
        self._log_text = result.text
        self.logChanged.emit()
        self.logTailUpdated.emit(
            result.payload,
            result.trim_start,
            result.trim_count,
            result.reset,
        )

    def _settle_log_refresh(self) -> None:
        if self._log_refresh_pending:
            self._start_log_refresh()

    @Slot(result=bool)
    def beginDiagnosticExportConfirmation(self) -> bool:
        if self._task_runner.is_running("diagnostic-export"):
            return False
        self._diagnostic_export_confirmation_pending = True
        return True

    @Slot()
    def cancelDiagnosticExportConfirmation(self) -> None:
        self._diagnostic_export_confirmation_pending = False

    @Slot(result=bool)
    def exportDiagnosticBundle(self) -> bool:
        if not self._diagnostic_export_confirmation_pending:
            return False
        self._diagnostic_export_confirmation_pending = False
        if self._task_runner.is_running("diagnostic-export"):
            return False

        def work() -> Path:
            with observability_scope(
                trace_id=new_trace_id("trace_diagnostic"),
                session_id=self._runtime.session_id,
                operation="diagnostic_export",
            ):
                return create_diagnostic_bundle(
                    data_dir=self._runtime.config.app.data_dir,
                    config=self._runtime.config,
                    config_path=self._runtime.config_path,
                    memory_root=self._runtime.config.memory.path,
                    runtime_snapshot=self._runtime.diagnostic_snapshot(),
                )

        self._task_runner.start(
            "diagnostic-export",
            work,
            self._finish_diagnostic_export,
            lane=DesktopWorkLane.IO,
        )
        return True

    @Slot(str)
    def windowAction(self, action: str) -> None:
        self.windowActionRequested.emit(action)

    @Slot()
    def clearToast(self) -> None:
        if self._toast:
            self._toast = {}
            self.toastChanged.emit()

    def show_toast(self, kind: str, title: str, message: str) -> None:
        self._toast = {"kind": kind, "title": title, "message": message}
        self.toastChanged.emit()

    def handle_config_changed(self, sections: set[str]) -> None:
        language = self._runtime.config.app.language
        language_changed = language != self._language
        if language_changed:
            self._language = language
            self._i18n = translator(language)
            self._translation_revision += 1
            self.languageChanged.emit()
        if "app" in sections:
            self.refreshLogs()
        if sections or language_changed:
            self.uiChanged.emit()

    def _finish_diagnostic_export(self, result: Any) -> None:
        if not isinstance(result, Path):
            return
        self.show_toast(
            "success",
            self._i18n.t("main.logs.export"),
            self._i18n.t("main.logs.exported", path=str(result)),
        )
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(result.parent)))
