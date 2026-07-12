from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass


logger = logging.getLogger("lumina_lite.connection_test")


@dataclass(frozen=True)
class ConnectionTestResult:
    ok: bool
    endpoint: str
    reason: str = ""
    status_code: int = 0


def test_openai_chat_connection(
    *,
    endpoint: str,
    api_key: str,
    model: str,
    timeout_seconds: float = 12.0,
) -> ConnectionTestResult:
    endpoint = str(endpoint or "").strip()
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
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 LuminaLite/0.1",
    }
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"
    request = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
    started_at = time.perf_counter()
    logger.info(
        "CONNECTION TEST REQUEST | endpoint=%s | model=%s | timeout=%.1fs | auth_configured=%s\n"
        "----- CONNECTION TEST PAYLOAD BEGIN -----\n%s\n----- CONNECTION TEST PAYLOAD END -----",
        endpoint,
        model.strip(),
        timeout_seconds,
        bool(api_key.strip()),
        payload.decode("utf-8"),
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            status = int(getattr(response, "status", 0) or response.getcode())
            body = response.read().decode("utf-8", errors="replace")
            logger.info(
                "CONNECTION TEST RESPONSE | endpoint=%s | status=%s | duration=%.3fs\n"
                "----- CONNECTION TEST RESPONSE BEGIN -----\n%s\n----- CONNECTION TEST RESPONSE END -----",
                endpoint,
                status,
                time.perf_counter() - started_at,
                body,
            )
            return ConnectionTestResult(200 <= status < 300, endpoint=endpoint, status_code=status)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        logger.warning(
            "CONNECTION TEST HTTP ERROR | endpoint=%s | status=%s | duration=%.3fs\n"
            "----- CONNECTION TEST RESPONSE BEGIN -----\n%s\n----- CONNECTION TEST RESPONSE END -----",
            endpoint,
            exc.code,
            time.perf_counter() - started_at,
            body,
        )
        return ConnectionTestResult(False, endpoint=endpoint, reason=f"http_{exc.code}", status_code=exc.code)
    except urllib.error.URLError as exc:
        reason = str(exc.reason)
        if isinstance(exc.reason, TimeoutError) or "timed out" in reason.lower():
            reason = "timeout"
        logger.warning(
            "CONNECTION TEST URL ERROR | endpoint=%s | duration=%.3fs | reason=%s",
            endpoint,
            time.perf_counter() - started_at,
            reason,
        )
        return ConnectionTestResult(False, endpoint=endpoint, reason=reason)
    except TimeoutError:
        logger.warning(
            "CONNECTION TEST TIMEOUT | endpoint=%s | duration=%.3fs",
            endpoint,
            time.perf_counter() - started_at,
        )
        return ConnectionTestResult(False, endpoint=endpoint, reason="timeout")
    except OSError as exc:
        logger.exception("CONNECTION TEST FAILED | endpoint=%s", endpoint)
        return ConnectionTestResult(False, endpoint=endpoint, reason=str(exc))
