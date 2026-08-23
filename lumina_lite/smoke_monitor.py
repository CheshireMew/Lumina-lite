from __future__ import annotations

import logging

from lumina_lite.smoke_flags import smoke_duration_ms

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
            marker in normalized for marker in QML_STANDALONE_ERROR_MARKERS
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
