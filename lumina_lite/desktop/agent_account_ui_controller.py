from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import replace

from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.companion.runtime_contracts import AgentConnectionRuntimePort
from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
from lumina_lite.desktop.settings_controller import DesktopSettingsController
from lumina_lite.desktop.task_runner import DesktopTaskRunner, DesktopWorkLane

logger = logging.getLogger("lumina_lite.desktop.agent_account_ui")
AGENT_ACCOUNT_LOGIN_TASK = "agent-account-login"


class AgentAccountUiController:
    """Owns account-login state, cancellation, and localized presentation."""

    def __init__(
        self,
        *,
        runtime: AgentConnectionRuntimePort,
        system: QmlSystemBridge,
        task_runner: DesktopTaskRunner,
        settings: DesktopSettingsController,
        status_changed: Callable[[], None],
        progress: Callable[[AgentAccountStatus], None],
        refresh_capabilities: Callable[[], None],
    ) -> None:
        self._runtime = runtime
        self._system = system
        self._task_runner = task_runner
        self._settings = settings
        self._status_changed = status_changed
        self._progress = progress
        self._refresh_capabilities = refresh_capabilities
        self._active = False
        self._cancel_requested = threading.Event()

    @property
    def login_active(self) -> bool:
        return self._active

    def refresh(self) -> bool:
        if self._active:
            return False
        return self._settings.refresh_cli_catalogs(force=True)

    def login(self) -> bool:
        config = self._runtime.config.agent
        current = self.status()
        if (
            config.auth_mode != "account"
            or self._active
            or self._task_runner.is_running(AGENT_ACCOUNT_LOGIN_TASK)
            or current.active
            or current.authenticated
        ):
            return False
        self._cancel_requested.clear()
        self._active = True
        self._settings.apply_agent_account_status(
            replace(
                current,
                cli_id=config.cli_id,
                phase="starting",
                authenticated=False,
                active=True,
                verification_url="",
                user_code="",
                message="",
                error="",
                reason_code="",
            )
        )
        self._status_changed()
        self._task_runner.start(
            AGENT_ACCOUNT_LOGIN_TASK,
            self._login_work,
            self._finish_login,
            lane=DesktopWorkLane.IO,
            cancel=self._runtime.cancel_agent_account_login,
            failed=lambda _error: self._finish_login(None),
        )
        return True

    def cancel(self) -> bool:
        if not self._active:
            return False
        self._cancel_requested.set()
        try:
            self._runtime.cancel_agent_account_login()
        except Exception:
            logger.exception("AGENT ACCOUNT LOGIN CANCELLATION FAILED")
        self._settings.apply_agent_account_status(
            replace(
                self.status(),
                phase="cancelling",
                authenticated=False,
                active=True,
                message="",
                error="",
            )
        )
        self._status_changed()
        return True

    def accept_progress(self, status: object) -> None:
        if not self._active or not isinstance(status, AgentAccountStatus):
            return
        self._settings.apply_agent_account_status(status)
        self._status_changed()

    def shutdown(self) -> None:
        if self._active:
            self.cancel()

    def status(self) -> AgentAccountStatus:
        raw = self._settings.agent_account_snapshot()
        return AgentAccountStatus(
            cli_id=str(raw.get("cli_id") or self._runtime.config.agent.cli_id),
            phase=str(raw.get("phase") or "checking"),
            authenticated=bool(raw.get("authenticated")),
            active=bool(raw.get("active")),
            verification_url=str(raw.get("verification_url") or ""),
            user_code=str(raw.get("user_code") or ""),
            message=str(raw.get("message") or ""),
            error=str(raw.get("error") or ""),
            reason_code=str(raw.get("reason_code") or ""),
            dedicated_home=str(raw.get("dedicated_home") or ""),
        )

    def snapshot(self) -> dict[str, object]:
        status = self.status()
        phase = status.phase or "checking"
        known_phases = {
            "not_required",
            "checking",
            "logged_out",
            "starting",
            "waiting_for_user",
            "authenticated",
            "cancelling",
            "cancelled",
            "error",
            "unavailable",
        }
        phase_key = phase if phase in known_phases else "error"
        account_selected = self._runtime.config.agent.auth_mode == "account"
        active = self._active or status.active
        login_active = self._active or (
            status.active
            and phase in {"starting", "waiting_for_user", "cancelling"}
        )
        reason_keys = {
            "dedicated_account_login_required",
            "dedicated_account_login_unsupported",
            "not_found",
            "account_status_probe_failed",
            "account_login_cancelled",
            "account_login_failed",
            "account_login_not_verified",
            "invalid_account_login_result",
        }
        reason_text = (
            self._system.i18n.t(
                f"connections.account_login.reason.{status.reason_code}"
            )
            if status.reason_code in reason_keys
            else ""
        )
        return {
            "cliId": status.cli_id,
            "phase": phase,
            "phaseText": self._system.i18n.t(
                f"connections.account_login.phase.{phase_key}"
            ),
            "authenticated": status.authenticated,
            "active": active,
            "verificationUrl": status.verification_url,
            "userCode": status.user_code,
            "reasonText": reason_text,
            "technicalDetail": status.error if phase == "error" else "",
            "reasonCode": status.reason_code,
            "dedicatedHome": status.dedicated_home,
            "canLogin": (
                account_selected
                and not active
                and not status.authenticated
                and phase in {"logged_out", "cancelled", "error"}
            ),
            "canCancel": login_active,
            "needsUserAction": phase == "waiting_for_user",
        }

    def _login_work(self) -> AgentAccountStatus:
        current = self.status()
        if self._cancel_requested.is_set():
            return replace(
                current,
                phase="cancelled",
                authenticated=False,
                active=False,
                message="",
                error="",
            )

        def report(status: AgentAccountStatus) -> None:
            if self._cancel_requested.is_set() and status.active:
                self._runtime.cancel_agent_account_login()
            try:
                self._progress(status)
            except RuntimeError:
                pass

        try:
            return self._runtime.login_agent_account(on_status=report)
        except Exception as exc:
            logger.exception("AGENT ACCOUNT LOGIN FAILED")
            return replace(
                current,
                phase="error",
                authenticated=False,
                active=False,
                message="",
                error=str(exc),
                reason_code="account_login_failed",
            )

    def _finish_login(self, result: object) -> None:
        self._active = False
        status = (
            result
            if isinstance(result, AgentAccountStatus)
            else replace(
                self.status(),
                phase="error",
                authenticated=False,
                active=False,
                message="",
                error=self._system.i18n.t(
                    "connections.account_login.invalid_result"
                ),
                reason_code="invalid_account_login_result",
            )
        )
        self._settings.apply_agent_account_status(status)
        self._status_changed()
        self._refresh_capabilities()
        if status.authenticated:
            self._system.show_toast(
                "success",
                self._system.i18n.t("connections.account_login.title"),
                self._system.i18n.t("connections.account_login.success"),
            )
            self._settings.refresh_cli_catalogs(force=True)
        elif status.phase == "cancelled":
            self._system.show_toast(
                "info",
                self._system.i18n.t("connections.account_login.title"),
                self._system.i18n.t("connections.account_login.cancelled"),
            )
        elif status.phase == "error":
            if status.error:
                logger.error(
                    "AGENT ACCOUNT LOGIN TECHNICAL DETAIL | cli_id=%s | reason_code=%s | error=%s",
                    status.cli_id,
                    status.reason_code,
                    status.error,
                )
            reason_text = str(self.snapshot().get("reasonText") or "")
            self._system.show_toast(
                "error",
                self._system.i18n.t("connections.account_login.title"),
                reason_text
                or self._system.i18n.t("connections.account_login.failed"),
            )
