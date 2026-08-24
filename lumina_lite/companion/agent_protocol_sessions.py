from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lumina_lite.companion.agent_cli_protocol import (
    _codex_permission_options,
    _message_error_text,
)

JsonRpcRequest = Callable[[str, dict[str, object]], dict[str, Any]]
JsonRpcNotify = Callable[[str, dict[str, object] | None], None]

CAPABILITY_PROBE_SUCCESS_TTL_SECONDS = 300.0
CAPABILITY_PROBE_FAILURE_TTL_SECONDS = 15.0


def protocol_client_info() -> dict[str, str]:
    return {
        "name": "lumina-lite",
        "title": "Lumina Lite",
        "version": "1",
    }


class CapabilityProbeCache:
    """Owns the common success/failure freshness policy for CLI probes."""

    def __init__(self) -> None:
        self._entry: tuple[float, dict[str, object]] | None = None

    def get_or_probe(
        self,
        probe: Callable[[], dict[str, object]],
    ) -> dict[str, object]:
        now = time.monotonic()
        if self._entry is not None and now < self._entry[0]:
            return dict(self._entry[1])
        result = probe()
        ttl = (
            CAPABILITY_PROBE_SUCCESS_TTL_SECONDS
            if result.get("available")
            else CAPABILITY_PROBE_FAILURE_TTL_SECONDS
        )
        self._entry = (now + ttl, dict(result))
        return result


class CodexAppServerBootstrap:
    def __init__(
        self,
        *,
        request: JsonRpcRequest,
        notify: JsonRpcNotify,
        workspace_root: Path,
        permission_mode: str,
        model: str = "",
        developer_instructions: str = "",
    ) -> None:
        self._request = request
        self._notify = notify
        self._workspace_root = workspace_root
        self._permission_mode = permission_mode
        self._model = model
        self._developer_instructions = developer_instructions

    def open(self) -> str:
        require_rpc_result(
            self._request(
                "initialize",
                {
                    "clientInfo": protocol_client_info(),
                    "capabilities": {"experimentalApi": True},
                },
            ),
            "Codex",
            "initialize",
        )
        self._notify("initialized", None)
        sandbox, approval = _codex_permission_options(self._permission_mode)
        params: dict[str, object] = {
            "cwd": str(self._workspace_root),
            "approvalPolicy": approval,
            "approvalsReviewer": "user",
            "sandbox": sandbox,
            "runtimeWorkspaceRoots": [str(self._workspace_root)],
            "ephemeral": True,
        }
        if self._model:
            params["model"] = self._model
        if self._developer_instructions:
            params["developerInstructions"] = self._developer_instructions
        result = require_rpc_result(
            self._request("thread/start", params),
            "Codex",
            "thread/start",
        )
        thread = result.get("thread")
        thread_id = str(thread.get("id") or "") if isinstance(thread, dict) else ""
        if not thread_id:
            raise RuntimeError("Codex thread/start did not return a thread id.")
        return thread_id


class GrokAcpBootstrap:
    def __init__(
        self,
        *,
        request: JsonRpcRequest,
        workspace_root: Path,
        api_key_configured: bool,
    ) -> None:
        self._request = request
        self._workspace_root = workspace_root
        self._api_key_configured = api_key_configured

    def open(self) -> str:
        initialized = require_rpc_result(
            self._request(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": protocol_client_info(),
                },
            ),
            "Grok ACP",
            "initialize",
        )
        auth_methods = initialized.get("authMethods")
        method_ids = {
            str(item.get("id") or "")
            for item in auth_methods
            if isinstance(item, dict)
        } if isinstance(auth_methods, list) else set()
        preferred_auth = "xai.api_key" if self._api_key_configured else "grok.com"
        if preferred_auth not in method_ids:
            raise RuntimeError(f"Grok ACP auth method is unavailable: {preferred_auth}")
        require_rpc_result(
            self._request(
                "authenticate",
                {"methodId": preferred_auth, "_meta": {"headless": True}},
            ),
            "Grok ACP",
            "authenticate",
        )
        session = require_rpc_result(
            self._request(
                "session/new",
                {"cwd": str(self._workspace_root), "mcpServers": []},
            ),
            "Grok ACP",
            "session/new",
        )
        session_id = str(session.get("sessionId") or "")
        if not session_id:
            raise RuntimeError("Grok ACP session/new did not return a session id.")
        return session_id


def require_rpc_result(
    response: dict[str, Any],
    protocol: str,
    method: str,
) -> dict[str, Any]:
    if response.get("error"):
        raise RuntimeError(
            f"{protocol} {method} failed: {_message_error_text(response)}"
        )
    result = response.get("result")
    return result if isinstance(result, dict) else {}
