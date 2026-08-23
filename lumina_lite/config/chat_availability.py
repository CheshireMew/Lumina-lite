from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TypedDict

from lumina_lite.config.ai_connections import (
    ResolvedChatConnection,
    resolve_chat_connection,
)
from lumina_lite.config.connection_fingerprint import chat_connection_fingerprint
from lumina_lite.config.models import AppConfig

ALLOW_TEST_PROVIDER_ENV = "LUMINA_LITE_ALLOW_TEST_PROVIDER"
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


class ChatAvailabilitySnapshot(TypedDict):
    profile_id: str
    name: str
    model: str
    endpoint: str
    configured: bool
    available: bool
    verified: bool
    reason: str
    reason_code: str
    credential_source: str


@dataclass(frozen=True, slots=True)
class ChatAvailability:
    """Authoritative decision for whether normal text chat may run."""

    connection: ResolvedChatConnection
    configured: bool
    verified: bool
    available: bool
    reason: str = ""
    reason_code: str = ""

    def to_dict(self) -> ChatAvailabilitySnapshot:
        connection = self.connection
        return {
            "profile_id": connection.profile_id,
            "name": connection.name,
            "model": connection.model,
            "endpoint": connection.endpoint,
            "configured": self.configured,
            "available": self.available,
            "verified": self.verified,
            "reason": self.reason,
            "reason_code": self.reason_code,
            "credential_source": connection.credential_source,
        }


def resolve_chat_availability(
    config: AppConfig,
    *,
    environment: Mapping[str, str] | None = None,
) -> ChatAvailability:
    environment = os.environ if environment is None else environment
    connection = resolve_chat_connection(config.ai, environment=environment)
    configured = bool(connection.available)
    test_provider_allowed = test_provider_enabled(environment)

    if connection.provider_id == "echo":
        if not test_provider_allowed:
            return ChatAvailability(
                connection=connection,
                configured=False,
                verified=False,
                available=False,
                reason="The local Echo provider is available only in explicit test mode.",
                reason_code="test_provider_disabled",
            )
        return ChatAvailability(
            connection=connection,
            configured=configured,
            verified=configured,
            available=configured,
            reason=connection.reason,
            reason_code=connection.reason_code,
        )

    fingerprint = chat_connection_fingerprint(connection) if configured else ""
    verified = bool(
        configured
        and (
            test_provider_allowed
            or (
                config.ai.chat_verification_revision > 0
                and config.ai.chat_verified_fingerprint == fingerprint
            )
        )
    )
    if not configured:
        return ChatAvailability(
            connection=connection,
            configured=False,
            verified=False,
            available=False,
            reason=connection.reason,
            reason_code=connection.reason_code or "not_configured",
        )
    if not verified:
        return ChatAvailability(
            connection=connection,
            configured=True,
            verified=False,
            available=False,
            reason="The selected chat connection has not passed its current connection test.",
            reason_code="connection_not_verified",
        )
    return ChatAvailability(
        connection=connection,
        configured=True,
        verified=True,
        available=True,
    )


def chat_availability_signature(
    config: AppConfig,
    *,
    environment: Mapping[str, str] | None = None,
) -> tuple[object, ...]:
    availability = resolve_chat_availability(config, environment=environment)
    connection = availability.connection
    return (
        availability.available,
        availability.verified,
        availability.reason_code,
        connection.profile_id,
        connection.provider_id,
        connection.endpoint,
        connection.model,
        connection.api_key,
        connection.streaming,
        connection.context_window_tokens,
        connection.max_output_tokens,
    )


def test_provider_enabled(
    environment: Mapping[str, str] | None = None,
) -> bool:
    environment = os.environ if environment is None else environment
    return str(environment.get(ALLOW_TEST_PROVIDER_ENV) or "").strip().lower() in _TRUE_VALUES
