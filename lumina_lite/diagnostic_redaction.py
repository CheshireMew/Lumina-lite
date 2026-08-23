from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence

_SENSITIVE_KEYS = {
    "api_key",
    "apikey",
    "authorization",
    "password",
    "secret",
    "token",
}


def redact_text_secrets(text: str) -> str:
    redacted = re.sub(
        r"(?i)\b(Bearer|Basic)\s+(?!\[redacted\])[A-Za-z0-9._~+\-/=]+",
        lambda match: f"{match.group(1)} [redacted]",
        text,
    )
    redacted = re.sub(r"\bsk-[A-Za-z0-9_-]{12,}\b", "[redacted]", redacted)
    redacted = re.sub(
        r"(?i)(authorization)(\s*[\"']?\s*[:=]\s*[\"']?)"
        r"(?!Bearer\b|Basic\b|\[redacted\])([^\"'\s,}\]]+)",
        lambda match: f"{match.group(1)}{match.group(2)}[redacted]",
        redacted,
    )
    redacted = re.sub(
        r"(?i)(api[_-]?key|auth[_-]?token|password|secret)"
        r"(\s*[\"']?\s*[:=]\s*[\"']?)(?!\[redacted\])([^\"'\s,}\]]+)",
        lambda match: f"{match.group(1)}{match.group(2)}[redacted]",
        redacted,
    )
    return redacted


def redact_sensitive(value: object, *, parent_key: str = "") -> object:
    if _is_sensitive_key(parent_key):
        return "<redacted>"
    if isinstance(value, str):
        return redact_text_secrets(value)
    if isinstance(value, Mapping):
        return {
            str(key): redact_sensitive(item, parent_key=str(key))
            for key, item in value.items()
        }
    if isinstance(value, Sequence) and not isinstance(
        value,
        (str, bytes, bytearray),
    ):
        return [redact_sensitive(item) for item in value]
    return value


def developer_json(value: object) -> str:
    return json.dumps(
        redact_sensitive(value),
        ensure_ascii=False,
        indent=2,
        default=str,
    )


def _is_sensitive_key(key: str) -> bool:
    normalized = key.strip().lower().replace("-", "_")
    return normalized in _SENSITIVE_KEYS or normalized.endswith(
        ("_api_key", "_password", "_secret", "_token")
    )
