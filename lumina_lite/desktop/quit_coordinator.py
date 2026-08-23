from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Literal

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog

from lumina_lite.desktop.i18n import translator
from lumina_lite.shutdown import ShutdownDeadline, ShutdownReport

logger = logging.getLogger("lumina_lite.app")

TimeoutDecision = Literal["wait", "force"]


class ApplicationQuitCoordinator(QObject):
    """Owns the only normal path from an exit request to QApplication.quit()."""

    def __init__(
        self,
        *,
        app: QApplication,
        request_shutdown: Callable[[], None],
        wait_for_shutdown: Callable[[ShutdownDeadline], ShutdownReport],
        commit_quit: Callable[[], None],
        language: Callable[[], str],
        on_terminal: Callable[[ShutdownReport], None],
        timeout_ms: int,
        poll_ms: int = 75,
        timeout_decision: Callable[[ShutdownReport], TimeoutDecision] | None = None,
        show_progress: bool = True,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._app = app
        self._request_shutdown = request_shutdown
        self._wait_for_shutdown = wait_for_shutdown
        self._commit_quit = commit_quit
        self._language = language
        self._on_terminal = on_terminal
        self._timeout_ms = max(1, timeout_ms)
        self._poll_ms = max(1, poll_ms)
        self._timeout_decision = timeout_decision
        self._show_progress_enabled = show_progress
        self._progress: QProgressDialog | None = None
        self._started_at = 0.0
        self._wait_cycle_started_at = 0.0
        self._shutdown_requested = False
        self._waiting = False
        self._committed = False
        self._last_report = ShutdownReport(("shutdown_pending",))

    @property
    def waiting(self) -> bool:
        return self._waiting

    @property
    def committed(self) -> bool:
        return self._committed

    def request_quit(self) -> None:
        if self._committed or self._waiting:
            return
        now = time.monotonic()
        if self._started_at <= 0:
            self._started_at = now
            logger.info("APPLICATION SHUTDOWN requested")
        self._wait_cycle_started_at = now
        self._waiting = True
        self._ensure_shutdown_requested()
        self._open_progress()
        QTimer.singleShot(0, self._poll_shutdown)

    def ensure_shutdown_requested(self) -> None:
        """Best-effort cancellation for an external Qt shutdown request."""
        if self._committed:
            return
        if not self._shutdown_requested:
            logger.warning(
                "APPLICATION SHUTDOWN was committed outside the normal quit coordinator"
            )
        self._ensure_shutdown_requested()

    def _ensure_shutdown_requested(self) -> None:
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        self._request_shutdown()

    def _poll_shutdown(self) -> None:
        if not self._waiting or self._committed:
            return
        try:
            report = self._wait_for_shutdown(
                ShutdownDeadline.after_milliseconds(self._poll_ms)
            )
        except Exception:
            logger.exception("APPLICATION SHUTDOWN polling failed")
            report = ShutdownReport(("shutdown_coordinator_error",))
        self._last_report = report
        if report.ok:
            self._finish(report, forced=False)
            return
        elapsed_cycle_ms = round(
            (time.monotonic() - self._wait_cycle_started_at) * 1000
        )
        if elapsed_cycle_ms < self._timeout_ms:
            QTimer.singleShot(self._poll_ms, self._poll_shutdown)
            return
        self._close_progress()
        decision = self._resolve_timeout_decision(report)
        if decision == "wait":
            self._wait_cycle_started_at = time.monotonic()
            self._open_progress()
            QTimer.singleShot(0, self._poll_shutdown)
            return
        self._finish(report, forced=True)

    def _resolve_timeout_decision(self, report: ShutdownReport) -> TimeoutDecision:
        if self._timeout_decision is not None:
            return self._timeout_decision(report)
        i18n = translator(self._language())
        workers = "\n".join(f"• {name}" for name in report.lingering_workers)
        dialog = QMessageBox()
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setWindowTitle(i18n.t("quit.timeout.title"))
        dialog.setText(
            i18n.t(
                "quit.timeout.detail",
                workers=workers or i18n.t("quit.timeout.unknown_worker"),
            )
        )
        wait_button = dialog.addButton(
            i18n.t("quit.timeout.wait"),
            QMessageBox.ButtonRole.AcceptRole,
        )
        force_button = dialog.addButton(
            i18n.t("quit.timeout.force"),
            QMessageBox.ButtonRole.DestructiveRole,
        )
        dialog.setDefaultButton(wait_button)
        dialog.exec()
        return "force" if dialog.clickedButton() is force_button else "wait"

    def _open_progress(self) -> None:
        if not self._show_progress_enabled or self._progress is not None:
            return
        i18n = translator(self._language())
        progress = QProgressDialog()
        progress.setWindowTitle(i18n.t("quit.progress.title"))
        progress.setLabelText(i18n.t("quit.progress.detail"))
        progress.setCancelButton(None)
        progress.setRange(0, 0)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.setWindowModality(Qt.WindowModality.ApplicationModal)
        progress.show()
        self._progress = progress
        self._app.processEvents()

    def _close_progress(self) -> None:
        progress = self._progress
        self._progress = None
        if progress is None:
            return
        progress.close()
        progress.deleteLater()

    def _finish(self, report: ShutdownReport, *, forced: bool) -> None:
        if self._committed:
            return
        self._waiting = False
        self._committed = True
        self._close_progress()
        elapsed_ms = round((time.monotonic() - self._started_at) * 1000)
        if forced:
            logger.critical(
                "APPLICATION SHUTDOWN FORCED | elapsed_ms=%s | lingering_workers=%s",
                elapsed_ms,
                ",".join(report.lingering_workers) or "unknown",
            )
        else:
            logger.info(
                "APPLICATION SHUTDOWN COMPLETE | elapsed_ms=%s",
                elapsed_ms,
            )
        self._on_terminal(report)
        self._commit_quit()
