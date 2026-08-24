from __future__ import annotations

import logging
from collections.abc import Callable
from uuid import uuid4

from lumina_lite.companion.runtime_contracts import AgentConnectionRuntimePort
from lumina_lite.config.ai_connections import resolve_chat_connection
from lumina_lite.config.connection_fingerprint import chat_connection_fingerprint
from lumina_lite.connection_verification import ConnectionTestResult
from lumina_lite.config.models import AiSection
from lumina_lite.desktop.config_mutation_queue import ConfigMutationOutcome
from lumina_lite.desktop.connection_service import model_profile_from_editor_fields
from lumina_lite.desktop.qml_configuration_bridge import QmlConfigurationBridge
from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
from lumina_lite.desktop.settings_controller import (
    DesktopSettingsController,
    SettingsSaveResult,
)
from lumina_lite.desktop.task_runner import DesktopTaskRunner, DesktopWorkLane
from lumina_lite.desktop.workers import connection_test_work

logger = logging.getLogger("lumina_lite.desktop.connection_verification")


class ConnectionVerificationController:
    """Owns chat-connection test execution and durable verification state."""

    def __init__(
        self,
        *,
        runtime: AgentConnectionRuntimePort,
        system: QmlSystemBridge,
        task_runner: DesktopTaskRunner,
        settings: DesktopSettingsController,
        configuration: QmlConfigurationBridge,
        busy_changed: Callable[[], None],
        finished: Callable[[bool, str], None],
    ) -> None:
        self._runtime = runtime
        self._system = system
        self._task_runner = task_runner
        self._settings = settings
        self._configuration = configuration
        self._busy_changed = busy_changed
        self._finished = finished
        self._active = 0

    @property
    def busy(self) -> bool:
        return self._active > 0

    def test_provider(self, raw: dict[str, object]) -> None:
        payload = dict(raw)
        raw_profile_id = str(payload.get("profile_id") or "")
        if raw_profile_id == "builtin:echo":
            ai = AiSection(chat_profile_id=raw_profile_id)
        else:
            editor_profile_id = (
                raw_profile_id
                if raw_profile_id and not raw_profile_id.startswith("builtin:")
                else f"editor:{uuid4().hex}"
            )
            profile = model_profile_from_editor_fields(
                payload,
                profile_id=editor_profile_id,
                default_name=self._system.i18n.t(
                    "connections.unnamed_connection"
                ),
            )
            ai = AiSection(
                chat_profile_id=editor_profile_id,
                profiles=(profile,),
            )
        connection = resolve_chat_connection(ai)
        candidate_fingerprint = chat_connection_fingerprint(connection)
        verification_fingerprint = (
            candidate_fingerprint
            if candidate_fingerprint == self._active_fingerprint()
            else ""
        )
        self._start(
            f"connection:{uuid4().hex}",
            connection,
            verification_fingerprint,
        )

    def test_active(self) -> None:
        connection = resolve_chat_connection(self._runtime.config.ai)
        self._start(
            f"setup-chat-test:{uuid4().hex}",
            connection,
            chat_connection_fingerprint(connection),
        )

    def begin(self) -> None:
        self._active += 1
        self._busy_changed()

    def finish(
        self,
        result: object,
        *,
        verification_fingerprint: str = "",
    ) -> None:
        if (
            isinstance(result, ConnectionTestResult)
            and result.ok
            and verification_fingerprint
            and self._active_fingerprint() == verification_fingerprint
        ):
            self._configuration.enqueue(
                "chat-verification",
                lambda: self._save_verification(verification_fingerprint),
                lambda outcome: self._finish_verification(result, outcome),
                replace_pending=True,
            )
            return
        self._present(result)

    def _start(
        self,
        token: str,
        connection: object,
        verification_fingerprint: str,
    ) -> None:
        self.begin()
        self._task_runner.start(
            token,
            connection_test_work(connection),  # type: ignore[arg-type]
            lambda result: self.finish(
                result,
                verification_fingerprint=verification_fingerprint,
            ),
            lane=DesktopWorkLane.PROBE,
            deadline_seconds=45,
            failed=self._fail_task,
        )

    def _fail_task(self, error: str) -> None:
        logger.error("CONNECTION TEST TASK FAILED | error=%s", error)
        self._complete_busy()
        message = self._system.i18n.t(
            "connections.connection_failed",
            endpoint="",
            reason=self._system.i18n.t(
                "connections.failure_reason.timeout"
                if error == "desktop_task_deadline_expired"
                else "connections.failure_reason.request"
            ),
        )
        self._finished(False, message)
        self._system.show_toast(
            "error",
            self._system.i18n.t("connections.title"),
            message,
        )

    def _save_verification(self, fingerprint: str) -> SettingsSaveResult | None:
        if self._active_fingerprint() != fingerprint:
            return None
        revision = self._runtime.config.ai.chat_verification_revision + 1
        return self._settings.save(
            {
                "ai": {
                    "chat_verified_fingerprint": fingerprint,
                    "chat_verification_revision": revision,
                }
            }
        )

    def _finish_verification(
        self,
        test_result: ConnectionTestResult,
        outcome: ConfigMutationOutcome,
    ) -> None:
        if outcome.ok and outcome.value is None:
            self._present(test_result)
            return
        saved = self._configuration.apply_settings_outcome(
            outcome,
            title=self._system.i18n.t("connections.title"),
        )
        if saved is None:
            self._complete_busy()
            self._finished(
                False,
                self._system.i18n.t("connections.verification_save_failed"),
            )
            return
        self._present(test_result)

    def _active_fingerprint(self) -> str:
        return chat_connection_fingerprint(
            resolve_chat_connection(self._runtime.config.ai)
        )

    def _present(self, result: object) -> None:
        self._complete_busy()
        ok = bool(getattr(result, "ok", False))
        endpoint = str(getattr(result, "endpoint", ""))
        reason_code = str(getattr(result, "reason_code", "") or "")
        status_code = int(getattr(result, "status_code", 0) or 0)
        reason = self._failure_text(
            reason_code,
            status_code=status_code,
            raw_reason=str(getattr(result, "reason", "") or ""),
        )
        key = "connections.connection_ok" if ok else "connections.connection_failed"
        message = self._system.i18n.t(key, endpoint=endpoint, reason=reason)
        self._finished(ok, message)
        self._system.show_toast(
            "success" if ok else "error",
            self._system.i18n.t("connections.title"),
            message,
        )

    def _complete_busy(self) -> None:
        self._active = max(0, self._active - 1)
        self._busy_changed()

    def _failure_text(
        self,
        reason_code: str,
        *,
        status_code: int,
        raw_reason: str,
    ) -> str:
        normalized = reason_code.strip().lower()
        if not normalized:
            if status_code in {401, 403}:
                normalized = "authentication"
            elif status_code in {402, 429}:
                normalized = "rate_limit"
            elif status_code >= 500:
                normalized = "unavailable"
        known = {
            "profile_not_found",
            "missing_endpoint",
            "invalid_endpoint",
            "missing_model",
            "missing_api_key",
            "authentication",
            "rate_limit",
            "timeout",
            "network",
            "incompatible_response",
            "invalid_response",
            "unavailable",
            "request",
        }
        if normalized in known:
            if raw_reason:
                logger.info(
                    "CONNECTION TEST TECHNICAL DETAIL | reason_code=%s | status=%s | detail=%s",
                    normalized,
                    status_code,
                    raw_reason,
                )
            return self._system.i18n.t(
                f"connections.failure_reason.{normalized}"
            )
        detail = raw_reason or str(status_code or normalized or "unknown")
        return self._system.i18n.t(
            "connections.failure_reason.unknown",
            detail=detail,
        )
