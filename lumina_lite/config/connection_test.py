from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass


@dataclass(frozen=True)
class ConnectionTestResult:
    ok: bool
    endpoint: str
    reason: str = ""
    status_code: int = 0


def chat_completions_endpoint(base_url: str) -> str:
    normalized = str(base_url or "").strip().rstrip("/")
    if normalized.endswith("/anthropic"):
        normalized = normalized[: -len("/anthropic")]
    if normalized.endswith("/api"):
        return f"{normalized}/v1/chat/completions"
    if normalized.endswith("/v1"):
        return f"{normalized}/chat/completions"
    if normalized.endswith("/openai"):
        return normalized
    return f"{normalized}/v1/chat/completions"


def test_chat_completion_connection(
    *,
    base_url: str,
    api_key: str,
    model: str,
    timeout_seconds: float = 12.0,
) -> ConnectionTestResult:
    endpoint = chat_completions_endpoint(base_url)
    if not endpoint.startswith(("http://", "https://")):
        return ConnectionTestResult(False, endpoint=endpoint, reason="invalid_endpoint")
    if not model.strip():
        return ConnectionTestResult(False, endpoint=endpoint, reason="missing_model")
    payload = json.dumps(
        {
            "model": model.strip(),
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 5,
        }
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"
    request = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            status = int(getattr(response, "status", 0) or response.getcode())
            return ConnectionTestResult(200 <= status < 300, endpoint=endpoint, status_code=status)
    except urllib.error.HTTPError as exc:
        return ConnectionTestResult(False, endpoint=endpoint, reason=f"http_{exc.code}", status_code=exc.code)
    except urllib.error.URLError as exc:
        return ConnectionTestResult(False, endpoint=endpoint, reason=str(exc.reason))
    except TimeoutError:
        return ConnectionTestResult(False, endpoint=endpoint, reason="timeout")
    except OSError as exc:
        return ConnectionTestResult(False, endpoint=endpoint, reason=str(exc))

