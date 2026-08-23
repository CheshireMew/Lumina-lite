from __future__ import annotations

import json
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit

MAX_OLLAMA_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_OLLAMA_MODELS = 512


def discover_ollama_models(
    endpoint: str,
    *,
    timeout_seconds: float = 4.0,
) -> dict[str, object]:
    tags_endpoint = ollama_tags_endpoint(endpoint)
    if not tags_endpoint:
        return {
            "ok": False,
            "endpoint": "",
            "models": [],
            "reason": "invalid_ollama_endpoint",
        }
    request = urllib.request.Request(
        tags_endpoint,
        headers={"Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(
            request,
            timeout=max(0.5, float(timeout_seconds)),
        ) as response:
            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > MAX_OLLAMA_RESPONSE_BYTES:
                raise ValueError("ollama_response_too_large")
            payload = response.read(MAX_OLLAMA_RESPONSE_BYTES + 1)
            if len(payload) > MAX_OLLAMA_RESPONSE_BYTES:
                raise ValueError("ollama_response_too_large")
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return {
            "ok": False,
            "endpoint": tags_endpoint,
            "models": [],
            "reason": str(exc).strip() or type(exc).__name__,
        }
    try:
        decoded = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {
            "ok": False,
            "endpoint": tags_endpoint,
            "models": [],
            "reason": f"invalid_ollama_response:{type(exc).__name__}",
        }
    raw_models = decoded.get("models") if isinstance(decoded, dict) else None
    if not isinstance(raw_models, list):
        return {
            "ok": False,
            "endpoint": tags_endpoint,
            "models": [],
            "reason": "invalid_ollama_model_catalog",
        }
    models: list[str] = []
    for raw in raw_models[:MAX_OLLAMA_MODELS]:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or raw.get("model") or "").strip()
        if name and name not in models:
            models.append(name)
    return {
        "ok": True,
        "endpoint": tags_endpoint,
        "models": models,
        "reason": "",
    }


def ollama_tags_endpoint(endpoint: str) -> str:
    try:
        parsed = urlsplit(str(endpoint or "").strip())
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return urlunsplit((parsed.scheme, parsed.netloc, "/api/tags", "", ""))
