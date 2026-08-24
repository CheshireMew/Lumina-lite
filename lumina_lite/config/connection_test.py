"""Compatibility exports for the former config-owned verification use case."""

from lumina_lite.config.connection_fingerprint import chat_connection_fingerprint
from lumina_lite.connection_verification import (
    ConnectionTestResult,
    test_openai_chat_connection,
)

__all__ = [
    "ConnectionTestResult",
    "chat_connection_fingerprint",
    "test_openai_chat_connection",
]
