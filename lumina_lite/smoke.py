from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from pathlib import Path

from lumina_lite.atomic_io import atomic_write_text
from lumina_lite.config.paths import CONFIG_PATH_ENV, application_root

SMOKE_DURATION_ENV = "LUMINA_LITE_SMOKE_MS"
SMOKE_DURATION_MS = "300"
MAX_SMOKE_DURATION_MS = 2_147_483_647
QML_RUNTIME_ERROR_LIMIT = 20
QML_RUNTIME_ERROR_MARKERS = (
    "referenceerror:",
    "typeerror:",
    "rangeerror:",
    "syntaxerror:",
    "unable to assign",
    "cannot assign",
    "failed to load component",
    "is not a type",
)
QML_STANDALONE_ERROR_MARKERS = ("too many arguments",)
logger = logging.getLogger("lumina_lite.smoke")


class QmlSmokeErrorHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        normalized = message.casefold()
        qml_error = (
            (".qml" in normalized or "qml" in normalized)
            and any(marker in normalized for marker in QML_RUNTIME_ERROR_MARKERS)
        )
        standalone_error = any(
            marker in normalized
            for marker in QML_STANDALONE_ERROR_MARKERS
        )
        if (
            (qml_error or standalone_error)
            and len(self.messages) < QML_RUNTIME_ERROR_LIMIT
        ):
            self.messages.append(message[:2_000])


def install_qml_smoke_error_handler() -> QmlSmokeErrorHandler | None:
    if smoke_duration_ms() <= 0:
        return None
    handler = QmlSmokeErrorHandler()
    logging.getLogger("lumina_lite.qt").addHandler(handler)
    return handler


def finish_qml_smoke(
    result: int,
    handler: QmlSmokeErrorHandler | None,
) -> int:
    if handler is None:
        return result
    logging.getLogger("lumina_lite.qt").removeHandler(handler)
    if result == 0 and handler.messages:
        logger.error(
            "QML runtime errors were observed during the desktop smoke test:\n%s",
            "\n".join(handler.messages),
        )
        return 1
    return result


def smoke_duration_ms(
    environment: Mapping[str, str] | None = None,
) -> int:
    values = os.environ if environment is None else environment
    raw_value = str(values.get(SMOKE_DURATION_ENV) or "")
    value = raw_value.strip()
    if not value:
        return 0
    if re.fullmatch(r"[0-9]+", value) is None:
        logger.warning(
            "Ignoring invalid %s value; expected a finite non-negative "
            "integer, got %r",
            SMOKE_DURATION_ENV,
            raw_value,
        )
        return 0
    try:
        duration = int(value)
    except ValueError:
        logger.warning(
            "Ignoring invalid %s value; integer conversion failed",
            SMOKE_DURATION_ENV,
        )
        return 0
    if duration > MAX_SMOKE_DURATION_MS:
        logger.warning(
            "Ignoring invalid %s value; maximum is %s milliseconds",
            SMOKE_DURATION_ENV,
            MAX_SMOKE_DURATION_MS,
        )
        return 0
    return duration


def main() -> int:
    smoke_root = application_root() / "outputs" / "smoke"
    data_dir = smoke_root / "data"
    config_path = smoke_root / "lumina-lite.toml"
    smoke_root.mkdir(parents=True, exist_ok=True)
    atomic_write_text(config_path, _smoke_config(data_dir))

    os.environ[CONFIG_PATH_ENV] = str(config_path)
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ[SMOKE_DURATION_ENV] = SMOKE_DURATION_MS

    from lumina_lite.main import main as application_main

    return application_main()


def _smoke_config(data_dir: Path) -> str:
    normalized_data_dir = data_dir.resolve().as_posix().replace('"', '\\"')
    return (
        "[app]\n"
        f'data_dir = "{normalized_data_dir}"\n'
        "setup_completed = true\n\n"
        "[desktop]\n"
        "start_avatar_window = false\n"
        "start_control_window = true\n\n"
        "[agent]\n"
        'mode = "chat"\n\n'
        "[providers]\n"
        'tts = "none"\n'
        'stt = "none"\n'
    )


if __name__ == "__main__":
    raise SystemExit(main())
