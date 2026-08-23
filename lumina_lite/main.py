from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from lumina_lite.diagnostics import configure_console_logging

STARTUP_ERROR_DETAIL_MAX_CHARACTERS = 2_000


def main() -> int:
    _configure_qt_environment()
    configure_console_logging()
    startup_log_path = _configure_bootstrap_logging()
    from lumina_lite.smoke_monitor import (
        finish_qml_smoke,
        install_qml_smoke_error_handler,
    )

    qml_smoke_handler = install_qml_smoke_error_handler()
    app = None
    guard = None
    result = 1
    try:
        from PySide6.QtWidgets import QApplication

        existing_app = QApplication.instance()
        if existing_app is None:
            app = QApplication(sys.argv)
        elif isinstance(existing_app, QApplication):
            app = existing_app
        else:
            raise RuntimeError("Lumina Lite requires a QApplication instance.")

        from lumina_lite.config.service import ConfigService
        from lumina_lite.desktop.single_instance import SingleInstanceGuard

        config_service = ConfigService.load()
        startup_log_path = _configure_runtime_logging(
            config_service.config.app.data_dir,
            fallback=startup_log_path,
        )
        config_path = config_service.path
        if config_path is None:
            raise RuntimeError(
                "Lumina Lite desktop requires a persistent config path."
            )
        guard = SingleInstanceGuard(
            config_path=config_path,
            data_dir=config_service.config.app.data_dir,
        )
        if not guard.acquire_or_notify():
            result = 0
        else:
            from lumina_lite.desktop.app_shell import DesktopShell

            shell = DesktopShell(config_service=config_service, app=app)
            guard.activation_requested.connect(shell.show_control_window)
            result = shell.run()
    except Exception as exc:
        logging.getLogger("lumina_lite.crash").exception("APPLICATION STARTUP FAILED")
        _show_startup_failure(
            app,
            exc,
            log_path=startup_log_path,
        )
        result = 1
    finally:
        if guard is not None:
            guard.close()
    return finish_qml_smoke(result, qml_smoke_handler)


def _configure_bootstrap_logging() -> Path | None:
    try:
        from lumina_lite.config.paths import application_root

        return _configure_runtime_logging(
            application_root() / "data",
            fallback=None,
        )
    except Exception:
        logging.getLogger("lumina_lite.crash").exception(
            "BOOTSTRAP FILE LOGGING FAILED"
        )
        return None


def _configure_runtime_logging(
    data_dir: str | Path,
    *,
    fallback: Path | None,
) -> Path | None:
    try:
        from lumina_lite.diagnostics import (
            configure_file_logging,
            install_global_exception_logging,
        )

        log_path = configure_file_logging(data_dir)
        install_global_exception_logging(data_dir)
        return log_path
    except Exception:
        logging.getLogger("lumina_lite.crash").exception(
            "STARTUP FILE LOGGING FAILED"
        )
        return fallback


def _show_startup_failure(
    app: object | None,
    error: Exception,
    *,
    log_path: Path | None,
) -> None:
    if app is None or os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
        return
    try:
        from PySide6.QtWidgets import QMessageBox

        from lumina_lite.diagnostics import redact_text_secrets

        detail = redact_text_secrets(str(error)).strip()
        if len(detail) > STARTUP_ERROR_DETAIL_MAX_CHARACTERS:
            detail = (
                detail[:STARTUP_ERROR_DETAIL_MAX_CHARACTERS].rstrip()
                + "…"
            )
        message = "Lumina Lite 无法启动。"
        if detail:
            message += f"\n\n原因：{detail}"
        if log_path is not None:
            message += f"\n\n详细日志：{log_path}"
        QMessageBox.critical(
            None,
            "Lumina Lite 启动失败",
            message,
        )
    except Exception:
        logging.getLogger("lumina_lite.crash").exception(
            "STARTUP ERROR DIALOG FAILED"
        )


def _configure_qt_environment() -> None:
    if os.name != "nt" or os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
        return
    windows_fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    if windows_fonts.is_dir():
        os.environ.setdefault("QT_QPA_FONTDIR", str(windows_fonts))


if __name__ == "__main__":
    raise SystemExit(main())
