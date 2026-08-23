from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication

from lumina_lite.companion.runtime_contracts import SystemRuntimePort
from lumina_lite.desktop.i18n import Translator, translator
from lumina_lite.desktop.task_runner import DesktopTaskRunner
from lumina_lite.diagnostics import create_diagnostic_bundle, log_file_path
from lumina_lite.observability import new_trace_id, observability_scope

LOG_VIEW_TAIL_BYTES = 400_000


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
        self._log_text = ""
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
        text = read_log_tail(
            log_file_path(self._runtime.config.app.data_dir),
            omitted_notice=self._i18n.t("main.logs.omitted", count=LOG_VIEW_TAIL_BYTES),
        )
        if text == self._log_text:
            return
        self._log_text = text
        self.logChanged.emit()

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
