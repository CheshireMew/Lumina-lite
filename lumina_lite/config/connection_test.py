from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass

from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextPack
from lumina_lite.companion.role.context_builder import build_role_context_pack
from lumina_lite.companion.role.contracts import (
    CONVERSATION_TURN_KERNEL,
    ROLE_STATE_SCALE,
    turn_contract,
)
from lumina_lite.companion.role.gate import TurnEnvelopeError, parse_turn_envelope
from lumina_lite.config.ai_connections import (
    ResolvedChatConnection,
    valid_http_url,
)
from lumina_lite.providers.llm.openai_compatible import OpenAICompatibleLLMProvider
from lumina_lite.providers.types import ProviderRequestError

logger = logging.getLogger("lumina_lite.connection_test")


@dataclass(frozen=True)
class ConnectionTestResult:
    ok: bool
    endpoint: str
    reason: str = ""
    reason_code: str = ""
    status_code: int = 0


def chat_connection_fingerprint(connection: ResolvedChatConnection) -> str:
    """Return a non-secret identity for the exact effective chat configuration."""

    canonical = {
        "version": 1,
        "profile_id": connection.profile_id,
        "provider_id": connection.provider_id,
        "endpoint": connection.endpoint,
        "model": connection.model,
        "api_key": connection.api_key,
        "credential_source": connection.credential_source,
        "streaming": connection.streaming,
        "context_window_tokens": connection.context_window_tokens,
        "max_output_tokens": connection.max_output_tokens,
    }
    encoded = json.dumps(
        canonical,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def test_openai_chat_connection(
    *,
    connection: ResolvedChatConnection,
    timeout_seconds: float = 30.0,
) -> ConnectionTestResult:
    endpoint = connection.endpoint
    if not connection.available:
        return ConnectionTestResult(
            False,
            endpoint=endpoint,
            reason=connection.reason,
            reason_code=connection.reason_code,
        )
    if connection.provider_id == "echo":
        return ConnectionTestResult(True, endpoint="local://echo")
    if not valid_http_url(endpoint):
        return ConnectionTestResult(
            False,
            endpoint=endpoint,
            reason="The chat endpoint must use HTTP or HTTPS.",
            reason_code="invalid_endpoint",
        )
    provider = OpenAICompatibleLLMProvider.from_connection(
        connection,
        timeout=timeout_seconds,
    )
    context = CompanionContext(
        user_id="connection-probe",
        user_name="测试用户",
        avatar_id="yexi",
        session_id="connection-probe",
        turn_id="connection-probe",
    )
    pack = _role_harness_probe_pack(connection)
    started_at = time.perf_counter()
    logger.info(
        "CONNECTION TEST REQUEST | profile_id=%s | endpoint=%s | model=%s "
        "| timeout=%.1fs | credential_source=%s | input_tokens=%s | max_output_tokens=%s",
        connection.profile_id,
        endpoint,
        connection.model,
        timeout_seconds,
        connection.credential_source,
        pack.input_token_estimate,
        connection.max_output_tokens,
    )
    try:
        provider.start()
        raw = provider.generate_reply(context, pack)
        parse_turn_envelope(
            raw,
            evidence_ids=frozenset(),
            runtime_ids=frozenset(),
            conversation_ids=frozenset(),
            agent_enabled=False,
            display_name="夜希",
        )
    except ProviderRequestError as exc:
        logger.warning(
            "CONNECTION TEST FAILED | profile_id=%s | endpoint=%s | reason_code=%s "
            "| status=%s | duration=%.3fs",
            connection.profile_id,
            endpoint,
            exc.kind,
            exc.status_code,
            time.perf_counter() - started_at,
        )
        return ConnectionTestResult(
            False,
            endpoint=endpoint,
            reason=exc.detail or exc.kind,
            reason_code=exc.kind,
            status_code=exc.status_code,
        )
    except (TurnEnvelopeError, TypeError, ValueError, KeyError) as exc:
        logger.warning(
            "CONNECTION TEST INCOMPATIBLE RESPONSE | profile_id=%s | endpoint=%s "
            "| duration=%.3fs | reason=%s",
            connection.profile_id,
            endpoint,
            time.perf_counter() - started_at,
            str(exc),
        )
        return ConnectionTestResult(
            False,
            endpoint=endpoint,
            reason=str(exc) or "The model did not return a valid Lumina conversation envelope.",
            reason_code="incompatible_response",
        )
    logger.info(
        "CONNECTION TEST PASSED | profile_id=%s | endpoint=%s | duration=%.3fs",
        connection.profile_id,
        endpoint,
        time.perf_counter() - started_at,
    )
    return ConnectionTestResult(True, endpoint=endpoint, status_code=200)


def _role_harness_probe_pack(connection: ResolvedChatConnection) -> ContextPack:
    role_context: dict[str, object] = {
        "identity": {
            "companion_name": "夜希",
            "user_name": "测试用户",
        },
        "context_priority": [
            "runtime_constraints_and_facts",
            "user_system_prompt",
            "manual_personality",
            "learned_personality",
            "relationship_and_affect",
        ],
        "character_axes": {
            axis: 0.0
            for axis in (
                "assertiveness",
                "warmth",
                "playfulness",
                "candor",
                "initiative",
            )
        },
        "relationship_state": {
            "familiarity": 0.0,
            "trust": 0.0,
            "friction": 0.0,
        },
        "manual_tendencies": [],
        "learned_tendencies": [],
        "state_scale": ROLE_STATE_SCALE,
        "sources": {
            "current_message": {
                "id": "current_message",
                "content": "见当前 user message",
            },
            "recent_turns": [],
            "memory": [],
            "memory_controls": [],
            "runtime_facts": [],
            "task_execution": [
                {
                    "id": "current_message",
                    "content": "请用一句自然、简洁的中文向我问好。",
                }
            ],
        },
        "contract": turn_contract(agent_enabled=False),
    }
    return build_role_context_pack(
        user_message="请用一句自然、简洁的中文向我问好。",
        request_purpose="conversation_turn",
        system_prompt=CONVERSATION_TURN_KERNEL,
        role_context=role_context,
        conversation=(),
        context_window_tokens=connection.context_window_tokens,
        max_output_tokens=connection.max_output_tokens,
    )
