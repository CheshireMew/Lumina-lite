from __future__ import annotations

import re
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.companion.agent_models import limit_cli_output
from lumina_lite.subprocess_environment import (
    platform_process_command,
    start_external_process,
    terminate_external_process,
)

ACCOUNT_STREAM_CHUNK_CHARS = 64 * 1024


class CliAccountSession:
    """Owns one external CLI account probe and interactive login lifecycle."""

    def __init__(
        self,
        *,
        engine: str,
        auth_mode: str,
        state_root: Path,
        resolved_executable: Callable[[], str],
        process_environment: Callable[[], dict[str, str]],
        account_home: Callable[[], Path | None],
        prepare_home: Callable[[], None],
        login_command: Callable[[str], list[str]],
        probe_account: Callable[[str], AgentAccountStatus],
    ) -> None:
        self._engine = engine
        self._auth_mode = auth_mode
        self._state_root = state_root
        self._resolved_executable = resolved_executable
        self._process_environment = process_environment
        self._account_home = account_home
        self._prepare_home = prepare_home
        self._login_command = login_command
        self._probe_account = probe_account
        self._lock = threading.RLock()
        self._cancel_event = threading.Event()
        self._process: subprocess.Popen[Any] | None = None
        self._login_active = False
        self._callback: Callable[[AgentAccountStatus], None] | None = None
        self._state = self.new_status(
            phase="not_required" if auth_mode != "account" else "logged_out",
            reason_code=(
                "" if auth_mode != "account" else "dedicated_account_login_required"
            ),
        )

    def status(self) -> AgentAccountStatus:
        if self._auth_mode != "account":
            return self.store(
                self.new_status(
                    phase="not_required",
                    message="当前执行连接使用 API 鉴权，无需 CLI 账号登录。",
                )
            )
        if self._account_home() is None:
            return self.store(
                self.new_status(
                    phase="unavailable",
                    message="当前 CLI 不提供 Lumina 专用账号登录。",
                    reason_code="dedicated_account_login_unsupported",
                )
            )
        with self._lock:
            if self._login_active:
                return self._state
        self.store(
            self.new_status(
                phase="checking",
                active=True,
                message="正在检查 Lumina 专用 CLI 登录状态。",
            )
        )
        executable = self._resolved_executable()
        if not executable:
            return self.store(
                self.new_status(
                    phase="unavailable",
                    message="未找到执行 CLI。",
                    reason_code="not_found",
                )
            )
        try:
            status = self._probe_account(executable)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            status = self.new_status(
                phase="error",
                message="无法检查 Lumina 专用 CLI 登录状态。",
                error=str(exc),
                reason_code="account_status_probe_failed",
            )
        return self.store(status)

    def login(
        self,
        on_status: Callable[[AgentAccountStatus], None] | None = None,
    ) -> AgentAccountStatus:
        if self._auth_mode != "account" or self._account_home() is None:
            status = self.status()
            self.notify(status, on_status)
            return status
        current = self.status()
        if current.authenticated:
            self.notify(current, on_status)
            return current
        executable = self._resolved_executable()
        if not executable:
            status = self.new_status(
                phase="unavailable",
                message="未找到执行 CLI。",
                reason_code="not_found",
            )
            self.notify(status, on_status)
            return self.store(status)
        command = self._login_command(executable)
        if not command:
            status = self.new_status(
                phase="unavailable",
                message="当前 CLI 不提供 Lumina 专用账号登录。",
                reason_code="dedicated_account_login_unsupported",
            )
            self.notify(status, on_status)
            return self.store(status)
        with self._lock:
            if self._login_active:
                return self._state
            self._login_active = True
            self._callback = on_status
            self._cancel_event.clear()
        self.publish(
            self.new_status(
                phase="starting",
                active=True,
                message="正在启动 Lumina 专用 CLI 设备登录。",
            )
        )
        output = ""
        try:
            cancelled = self._cancelled_status()
            if cancelled is not None:
                return self.publish(cancelled)
            self._prepare_home()
            cancelled = self._cancelled_status()
            if cancelled is not None:
                return self.publish(cancelled)
            process = start_external_process(
                platform_process_command(command),
                cwd=self._state_root,
                env=self._process_environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            with self._lock:
                self._process = process
            stream = process.stdout
            if stream is not None:
                while True:
                    chunk = stream.readline(ACCOUNT_STREAM_CHUNK_CHARS)
                    if not chunk:
                        break
                    output = _bounded_output(output, chunk)
                    progress = _account_progress(output, current=self._state)
                    if progress is not None:
                        self.publish(
                            self.new_status(
                                phase="waiting_for_user",
                                active=True,
                                verification_url=progress[0],
                                user_code=progress[1],
                                message=(
                                    "请在浏览器中打开验证地址，并输入设备码完成登录。"
                                ),
                            )
                        )
                    if self._cancel_event.is_set():
                        terminate_external_process(process)
                        break
            return_code = process.wait()
            cancelled = self._cancelled_status()
            if cancelled is not None:
                return self.publish(cancelled)
            if return_code != 0:
                return self.publish(
                    self.new_status(
                        phase="error",
                        message="Lumina 专用 CLI 登录失败。",
                        error=limit_cli_output(output, limit=1_000),
                        reason_code="account_login_failed",
                    )
                )
            status = self._probe_account(executable)
            cancelled = self._cancelled_status()
            if cancelled is not None:
                return self.publish(cancelled)
            if status.authenticated:
                return self.publish(status)
            return self.publish(
                self.new_status(
                    phase="error",
                    message="CLI 登录进程已结束，但专用账号仍未通过验证。",
                    reason_code="account_login_not_verified",
                )
            )
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            status = self._cancelled_status() or self.new_status(
                phase="error",
                message="无法启动 Lumina 专用 CLI 登录。",
                error=str(exc),
                reason_code="account_login_failed",
            )
            return self.publish(status)
        finally:
            with self._lock:
                self._process = None
                self._login_active = False
                self._callback = None

    def cancel(self) -> None:
        with self._lock:
            process = self._process
            if not self._login_active:
                return
            self._cancel_event.set()
            callback = self._callback
            status = self.new_status(
                phase="cancelling",
                active=True,
                verification_url=self._state.verification_url,
                user_code=self._state.user_code,
                message="正在取消 Lumina 专用 CLI 登录。",
            )
            self._state = status
        self.notify(status, callback)
        if process is not None:
            terminate_external_process(process)

    def new_status(
        self,
        *,
        phase: str,
        authenticated: bool = False,
        active: bool = False,
        verification_url: str = "",
        user_code: str = "",
        message: str = "",
        error: str = "",
        reason_code: str = "",
    ) -> AgentAccountStatus:
        home = self._account_home()
        return AgentAccountStatus(
            cli_id=self._engine,
            phase=phase,
            authenticated=authenticated,
            active=active,
            verification_url=verification_url,
            user_code=user_code,
            message=message,
            error=error,
            reason_code=reason_code,
            dedicated_home=str(home) if home is not None else "",
        )

    def store(self, status: AgentAccountStatus) -> AgentAccountStatus:
        with self._lock:
            self._state = status
        return status

    def publish(self, status: AgentAccountStatus) -> AgentAccountStatus:
        with self._lock:
            self._state = status
            callback = self._callback
        self.notify(status, callback)
        return status

    @staticmethod
    def notify(
        status: AgentAccountStatus,
        callback: Callable[[AgentAccountStatus], None] | None,
    ) -> None:
        if callback is None:
            return
        try:
            callback(status)
        except Exception:
            return

    def _cancelled_status(self) -> AgentAccountStatus | None:
        if not self._cancel_event.is_set():
            return None
        return self.new_status(
            phase="cancelled",
            message="Lumina 专用 CLI 登录已取消。",
            reason_code="account_login_cancelled",
        )


def _account_progress(
    output: str,
    *,
    current: AgentAccountStatus,
) -> tuple[str, str] | None:
    urls = re.findall(r"https?://[^\s<>'\"]+", output)
    verification_url = urls[-1].rstrip(".,);]") if urls else ""
    codes = re.findall(r"\b[A-Z0-9]{3,}(?:-[A-Z0-9]{3,})+\b", output.upper())
    user_code = codes[-1] if codes else ""
    verification_url = verification_url or current.verification_url
    user_code = user_code or current.user_code
    if not verification_url and not user_code:
        return None
    if (
        verification_url == current.verification_url
        and user_code == current.user_code
        and current.phase == "waiting_for_user"
    ):
        return None
    return verification_url, user_code


def _bounded_output(current: str, line: str) -> str:
    combined = current + line
    return combined if len(combined) <= 8_000 else combined[-8_000:]
