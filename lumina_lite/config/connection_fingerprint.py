from __future__ import annotations

import hashlib
import json

from lumina_lite.config.ai_connections import ResolvedChatConnection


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
