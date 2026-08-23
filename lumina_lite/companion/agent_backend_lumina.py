from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lumina_lite.companion.action_executor import ActionResult
from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.companion.agent_models import AgentExecutionRequest
from lumina_lite.companion.agent_results import AgentArtifact, AgentTaskResult
from lumina_lite.companion.agent_verification import expected_file_output_paths
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.companion.lumina_cli_client import (
    LuminaCliClient,
    LuminaCliRpcError,
)
from lumina_lite.companion.lumina_cli_protocol import task_brief_to_wire
from lumina_lite.config.lumina_cli_runtime import (
    LUMINA_CLI_VERSION,
    lumina_cli_command,
    lumina_cli_runtime_files,
)
from lumina_lite.config.models import CliProviderConfig

LUMINA_CLI_ENGINE = "lumina_cli"


class LuminaCliBackend:
    """Lite client adapter; the Lumina CLI daemon owns every task record."""

    owns_task_truth = True

    def __init__(
        self,
        *,
        events: EventBus,
        workspace_root: str | Path,
        state_root: str | Path,
        allow_shell: bool = False,
        timeout_seconds: float,
        cli_config: CliProviderConfig | None = None,
        auth_mode: str = "api",
        permission_mode: str = "plan",
        client: LuminaCliClient | None = None,
    ) -> None:
        self._events = events
        self._workspace_root = Path(workspace_root).resolve()
        self._state_root = Path(state_root).resolve()
        self._allow_shell = bool(allow_shell)
        self._timeout_seconds = max(1.0, float(timeout_seconds))
        self._cli_config = cli_config or CliProviderConfig()
        self._auth_mode = str(auth_mode or "").strip().lower()
        self._permission_mode = _permission_mode(permission_mode)
        stable_client_id = "lite_" + hashlib.sha256(
            str(self._state_root).lower().encode("utf-8")
        ).hexdigest()[:16]
        self._client = client or LuminaCliClient(
            client_id=stable_client_id,
        )
        self._lock = threading.RLock()
        self._execution_generation = 0
        self._active_task_ids: dict[int, str] = {}
        self._pending_permissions: dict[str, tuple[str, dict[str, Any]]] = {}
        self._owned_task_ids: set[str] = set()
        self._client.add_notification_listener(self._handle_notification)

    @property
    def engine(self) -> str:
        return LUMINA_CLI_ENGINE

    @property
    def workspace_root(self) -> Path:
        return self._workspace_root

    @property
    def state_root(self) -> Path:
        return self._state_root

    @property
    def client(self) -> LuminaCliClient:
        return self._client

    @property
    def permission_mode(self) -> str:
        return self._permission_mode

    def available_tools(self) -> list[str]:
        return [self.engine]

    def prepare_execution(self) -> int:
        with self._lock:
            self._execution_generation += 1
            return self._execution_generation

    def is_execution_cancelled(self, execution_token: int) -> bool:
        with self._lock:
            return execution_token != self._execution_generation

    def run(
        self,
        request: AgentExecutionRequest,
        *,
        execution_token: int,
    ) -> AgentTaskResult:
        if self.is_execution_cancelled(execution_token):
            return _interrupted_result(request, self.engine)
        configuration_error = self._configuration_error()
        if configuration_error:
            return _failed_result(
                request,
                self.engine,
                configuration_error,
                "config_missing",
            )
        task_id = request.task_id.strip()
        if not task_id:
            return _failed_result(
                request,
                self.engine,
                "Lumina CLI tasks require a stable task id.",
                "protocol_error",
            )
        grant = self._grant(task_id)
        spec = {
            "kind": "agent",
            "source": "lite",
            "workspaceRoots": [str(self._workspace_root)],
            "cwd": str(self._workspace_root),
            "taskBrief": task_brief_to_wire(request.task_brief),
            "executionPolicy": {
                "permissionMode": self._permission_mode,
                "allowShell": self._allow_shell,
            },
            "requiresClient": True,
            "clientId": self._client.client_id,
            "permissionGrantId": grant["id"],
            "verification": [
                {"kind": "process_exit"},
                *(
                    {"kind": "path_changed", "path": path}
                    for path in expected_file_output_paths(request)
                ),
            ],
            "metadata": {
                "originTurnId": request.origin_turn_id,
                "parentTraceId": request.parent_trace_id,
                "owner": "lumina_cli",
            },
        }
        try:
            self._client.request("workspace.grant", {"grant": grant})
            created = self._client.request(
                "task.create",
                {
                    "taskId": task_id,
                    "spec": spec,
                    "providerSession": self._provider_session(),
                },
            )
            if not isinstance(created, dict) or created.get("taskId") != task_id:
                raise LuminaCliRpcError("lumina_cli_task_identity_mismatch")
            with self._lock:
                self._active_task_ids[execution_token] = task_id
                self._owned_task_ids.add(task_id)
            return self._wait_for_result(
                request,
                task_id=task_id,
                execution_token=execution_token,
            )
        except LuminaCliRpcError as exc:
            return _failed_result(
                request,
                self.engine,
                str(exc),
                "cli_error",
            )
        finally:
            with self._lock:
                self._active_task_ids.pop(execution_token, None)

    def cancel(self) -> bool:
        with self._lock:
            self._execution_generation += 1
            task_ids = tuple(self._active_task_ids.values())
        cancelled = False
        for task_id in task_ids:
            try:
                self._client.request("task.cancel", {"id": task_id})
                cancelled = True
            except LuminaCliRpcError:
                continue
        return cancelled

    def cancel_task(self, task_id: str) -> bool:
        try:
            result = self._client.request("task.cancel", {"id": task_id})
        except LuminaCliRpcError:
            return False
        return isinstance(result, dict)

    def steer_task(self, task_id: str, instruction: str) -> dict[str, Any] | None:
        normalized = str(instruction or "").strip()
        if not normalized:
            return None
        try:
            result = self._client.request(
                "task.steer",
                {"id": task_id, "instruction": normalized},
            )
        except LuminaCliRpcError:
            return None
        return result if isinstance(result, dict) else None

    def answer_permission(self, question_id: str, answer: str) -> bool:
        normalized = str(answer or "").strip().lower()
        with self._lock:
            pending = self._pending_permissions.get(question_id)
        if pending is None:
            return False
        task_id, request = pending
        try:
            if normalized not in {"yes", "allow", "允许", "允许一次"}:
                self._client.request("task.cancel", {"id": task_id})
            else:
                grant = self._grant(task_id, approved=True)
                workspace_roots = _string_list(request.get("workspaceRoots"))
                commands = _string_list(request.get("commands"))
                grant.update(
                    {
                        "workspaceRoots": workspace_roots
                        or [str(self._workspace_root)],
                        "commands": commands,
                        "network": bool(request.get("network")),
                        "access": str(request.get("access") or "write"),
                    }
                )
                self._client.request(
                    "task.approve",
                    {"id": task_id, "grant": grant},
                )
        except LuminaCliRpcError:
            return False
        with self._lock:
            self._pending_permissions.pop(question_id, None)
        return True

    def task(self, task_id: str) -> dict[str, Any] | None:
        try:
            value = self._client.request("task.get", {"id": task_id})
        except LuminaCliRpcError:
            return None
        return value if isinstance(value, dict) else None

    def resume_waiting_tasks(
        self,
        records: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        resumed: list[dict[str, Any]] = []
        for record in self.all_tasks() if records is None else records:
            spec = record.get("spec")
            if (
                record.get("status") != "waiting_client"
                or not isinstance(spec, dict)
                or spec.get("source") != "lite"
                or spec.get("clientId") != self._client.client_id
            ):
                continue
            try:
                value = self._client.request(
                    "task.provide_credentials",
                    {
                        "id": str(record.get("id") or ""),
                        "providerSession": self._provider_session(),
                    },
                )
            except LuminaCliRpcError:
                continue
            if isinstance(value, dict):
                resumed.append(value)
                with self._lock:
                    self._owned_task_ids.add(str(value.get("id") or ""))
        return resumed

    def wait_existing(
        self,
        request: AgentExecutionRequest,
        *,
        execution_token: int,
    ) -> AgentTaskResult:
        task_id = request.task_id.strip()
        with self._lock:
            self._active_task_ids[execution_token] = task_id
            self._owned_task_ids.add(task_id)
        try:
            return self._wait_for_result(
                request,
                task_id=task_id,
                execution_token=execution_token,
            )
        finally:
            with self._lock:
                self._active_task_ids.pop(execution_token, None)

    def tasks(self, *, limit: int = 500) -> list[dict[str, Any]]:
        try:
            value = self._client.request("task.list", {"limit": limit})
        except LuminaCliRpcError:
            return []
        return [item for item in value if isinstance(item, dict)] if isinstance(
            value, list
        ) else []

    def all_tasks(self) -> list[dict[str, Any]]:
        """Read the complete legacy task list without a fixed record cap.

        Newer daemons can push a complete projection through task events.  The
        v2 compatibility RPC only accepts a limit, so increase it until the
        daemon proves that the result is complete.
        """

        limit = 512
        while True:
            records = self.tasks(limit=limit)
            if len(records) < limit:
                return records
            limit *= 2

    def capability_status(self) -> dict[str, object]:
        files = lumina_cli_runtime_files()
        status: dict[str, object] = {
            "engine": self.engine,
            "available": False,
            "reason": "",
            "command": " ".join(lumina_cli_command()),
            "command_source": "bundled_fixed_version",
            "workspace_root": str(self._workspace_root),
            "resolved_path": files["command"],
            "runtime_entry": files["cli_entry"],
            "expected_version": LUMINA_CLI_VERSION,
            "task_owner": "lumina_cli_daemon",
        }
        if not lumina_cli_command():
            status["reason"] = "not_found"
            return status
        missing_runtime_files = [
            name
            for name in ("agent_host", "sandbox_helper")
            if not files.get(name)
        ]
        if missing_runtime_files:
            status.update(
                {
                    "reason": "dependency_missing",
                    "detail": (
                        "Lumina CLI 原生运行时不完整，缺少："
                        + ", ".join(missing_runtime_files)
                    ),
                }
            )
            return status
        configuration_error = self._configuration_error()
        if configuration_error:
            status.update(
                {
                    "reason": "config_missing",
                    "detail": configuration_error,
                }
            )
            return status
        try:
            capabilities = self._client.request("capabilities.get")
        except LuminaCliRpcError as exc:
            status.update({"reason": "execution_error", "detail": str(exc)})
            return status
        features = (
            capabilities.get("features", {})
            if isinstance(capabilities, dict)
            else {}
        )
        if (
            isinstance(features, dict)
            and features.get("agentHost") not in {"native", "not_required"}
        ):
            status.update(
                {
                    "reason": "dependency_missing",
                    "detail": (
                        "Lumina CLI 的安全 Agent 执行需要原生 "
                        "lumina-agent.exe；当前只有源码入口。"
                    ),
                    "capabilities": capabilities,
                }
            )
            return status
        if (
            isinstance(features, dict)
            and features.get("windowsIsolation")
            not in {"appcontainer", "not_required"}
        ):
            status.update(
                {
                    "reason": "dependency_missing",
                    "detail": "Lumina CLI 的 AppContainer 隔离不可用。",
                    "capabilities": capabilities,
                }
            )
            return status
        status.update(
            {
                "available": True,
                "version": str(
                    capabilities.get("runtimeVersion")
                    if isinstance(capabilities, dict)
                    else LUMINA_CLI_VERSION
                ),
                "capabilities": capabilities,
                "extensions": self.extension_catalog(),
            }
        )
        return status

    def extension_catalog(self) -> dict[str, object]:
        try:
            raw_records = self._client.request("extension.list")
            raw_runtime = self._client.request("extension.runtime")
        except LuminaCliRpcError as exc:
            return {
                "supported": False,
                "verified": False,
                "reason": str(exc),
                "items": [],
            }
        records = raw_records if isinstance(raw_records, list) else []
        runtime = raw_runtime if isinstance(raw_runtime, dict) else {}
        items: list[dict[str, object]] = []
        for raw in records:
            if not isinstance(raw, dict):
                continue
            manifest = raw.get("manifest")
            data = manifest if isinstance(manifest, dict) else {}
            capabilities = _string_list(data.get("capabilities"))
            resources = data.get("resources")
            resource_map = resources if isinstance(resources, dict) else {}
            valid = bool(
                data.get("apiVersion") == "lumina.extension.v1"
                and str(data.get("id") or "").strip()
                and str(data.get("name") or "").strip()
                and str(data.get("version") or "").strip()
                and str(data.get("entry") or "").strip()
            )
            items.append(
                {
                    "id": str(raw.get("id") or ""),
                    "extension_id": str(data.get("id") or ""),
                    "name": str(data.get("name") or data.get("id") or ""),
                    "version": str(data.get("version") or ""),
                    "status": str(raw.get("status") or ""),
                    "source": str(raw.get("source") or ""),
                    "api_version": str(data.get("apiVersion") or ""),
                    "capabilities": capabilities,
                    "resources": {
                        name: _string_list(resource_map.get(name))
                        for name in ("skills", "prompts", "themes")
                    },
                    "manifest_valid": valid,
                }
            )
        entries = _string_list(runtime.get("entries"))
        runtime_resources = runtime.get("resources")
        runtime_resource_map = (
            runtime_resources if isinstance(runtime_resources, dict) else {}
        )
        enabled_count = sum(item.get("status") == "enabled" for item in items)
        verified = bool(
            all(bool(item.get("manifest_valid")) for item in items)
            and enabled_count == len(entries)
        )
        return {
            "supported": True,
            "verified": verified,
            "items": items,
            "total": len(items),
            "enabled": enabled_count,
            "staged": sum(item.get("status") == "staged" for item in items),
            "runtime_entries": len(entries),
            "runtime_resources": {
                name: len(_string_list(runtime_resource_map.get(name)))
                for name in ("skills", "prompts", "themes")
            },
        }

    def account_status(self) -> AgentAccountStatus:
        return AgentAccountStatus(
            cli_id=self.engine,
            phase="not_required",
            message=(
                "Lumina Lite only passes the active connection for the current "
                "client session."
            ),
        )

    def login_account(
        self,
        on_status: Callable[[AgentAccountStatus], None] | None = None,
    ) -> AgentAccountStatus:
        status = self.account_status()
        if on_status is not None:
            on_status(status)
        return status

    def cancel_account_login(self) -> None:
        return

    def close(self) -> None:
        self._client.close()

    def _wait_for_result(
        self,
        request: AgentExecutionRequest,
        *,
        task_id: str,
        execution_token: int,
    ) -> AgentTaskResult:
        deadline = time.monotonic() + self._timeout_seconds
        last_version = -1
        while time.monotonic() < deadline:
            if self.is_execution_cancelled(execution_token):
                self.cancel_task(task_id)
                return _interrupted_result(request, self.engine)
            record = self.task(task_id)
            if record is None:
                return _failed_result(
                    request,
                    self.engine,
                    "Lumina CLI task record is unavailable.",
                    "cli_error",
                )
            version = int(record.get("version") or 0)
            if version != last_version:
                last_version = version
                self._publish_record(record)
            status = str(record.get("status") or "")
            if status == "completed":
                return _task_result(request, record, self.engine)
            if status in {"failed", "blocked"}:
                return _task_result(request, record, self.engine)
            if status == "waiting_client":
                try:
                    self._client.request(
                        "task.provide_credentials",
                        {
                            "id": task_id,
                            "providerSession": self._provider_session(),
                        },
                    )
                except LuminaCliRpcError:
                    pass
            time.sleep(0.15)
        self.cancel_task(task_id)
        return _failed_result(
            request,
            self.engine,
            "Lumina CLI task timed out.",
            "timeout",
        )

    def _grant(
        self,
        task_id: str,
        *,
        approved: bool = False,
    ) -> dict[str, object]:
        digest = hashlib.sha256(
            (
                f"{self._workspace_root}\0{self._permission_mode}\0"
                f"{self._allow_shell}"
            ).encode("utf-8")
        ).hexdigest()[:20]
        return {
            "id": f"grant_lite_{digest}",
            "workspaceRoots": [str(self._workspace_root)],
            "commands": [],
            "network": True,
            "unattended": False,
            "access": (
                "read"
                if self._permission_mode == "plan"
                or (
                    self._permission_mode == "accept_edits"
                    and not approved
                )
                else "write"
            ),
            "createdAt": "",
            "updatedAt": "",
        }

    def _provider_session(self) -> dict[str, object]:
        return {
            "provider": "lumina-session",
            "api": self._cli_config.api,
            "model": self._cli_config.model,
            "apiKey": self._cli_config.api_key,
            "baseUrl": self._cli_config.base_url,
        }

    def _configuration_error(self) -> str:
        if not self._workspace_root.is_dir():
            return f"Authorized workspace does not exist: {self._workspace_root}"
        if self._auth_mode != "api":
            return (
                "Lumina Lite only passes temporary API credentials to "
                "Lumina CLI; saved accounts belong to the standalone CLI."
            )
        if (
            not self._cli_config.api_key
            or not self._cli_config.base_url
            or not self._cli_config.model
        ):
            return "Lumina CLI execution connection is incomplete."
        return ""

    def _handle_notification(self, message: dict[str, Any]) -> None:
        if message.get("method") != "task.event":
            return
        params = message.get("params")
        if not isinstance(params, dict):
            return
        task = params.get("task")
        if not isinstance(task, dict):
            return
        task_id = str(task.get("id") or "")
        with self._lock:
            if task_id not in self._owned_task_ids:
                return
        self._publish_record(task)

    def _publish_record(self, record: dict[str, Any]) -> None:
        task_id = str(record.get("id") or "")
        status = str(record.get("status") or "")
        payload = {
            "task_id": task_id,
            "engine": self.engine,
            "status": status,
            "progress": str(record.get("progress") or ""),
        }
        if status == "running":
            self._events.publish(EventType.AGENT_TASK_STARTED, payload)
        elif status == "waiting_approval":
            request = record.get("permissionRequest")
            if not isinstance(request, dict):
                return
            question_id = str(request.get("id") or "")
            with self._lock:
                self._pending_permissions[question_id] = (task_id, request)
            self._events.publish(
                EventType.AGENT_CLI_PERMISSION_REQUIRED,
                {
                    **payload,
                    "question_id": question_id,
                    "text": str(request.get("reason") or "任务需要授权。"),
                    "options": ["允许一次", "拒绝"],
                    "options_raw": ["yes", "no"],
                    "detail": ", ".join(
                        str(value)
                        for value in _string_list(
                            request.get("workspaceRoots")
                        )
                    ),
                },
            )
        elif status == "completed":
            self._events.publish(EventType.AGENT_TASK_FINISHED, payload)
        elif status in {"failed", "blocked"}:
            self._events.publish(EventType.AGENT_CLI_ERROR_DELTA, payload)


def _permission_mode(value: str) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_")
    if normalized in {"auto", "accept_edits"}:
        return normalized
    return "plan"


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item.strip()]


def _task_result(
    request: AgentExecutionRequest,
    record: dict[str, Any],
    engine: str,
) -> AgentTaskResult:
    result = record.get("result")
    payload = result if isinstance(result, dict) else {}
    status = str(record.get("status") or "")
    ok = status == "completed" and bool(payload.get("ok"))
    summary = str(
        payload.get("summary")
        or record.get("blockedReason")
        or record.get("progress")
        or ("任务已完成。" if ok else "任务未能完成。")
    )
    evidence = payload.get("evidence")
    checks = tuple(
        {
            "kind": str(item.get("kind") or ""),
            "status": str(item.get("status") or ""),
            "summary": str(item.get("summary") or ""),
            "path": str(item.get("path") or ""),
        }
        for item in evidence
        if isinstance(item, dict)
    ) if isinstance(evidence, list) else ()
    action = ActionResult(
        tool=engine,
        ok=ok,
        output=str(payload.get("output") or ""),
        error=str(payload.get("error") or record.get("blockedReason") or ""),
        exit_code=(
            int(payload["exitCode"])
            if isinstance(payload.get("exitCode"), int)
            else None
        ),
        error_type="" if ok else (
            "interrupted"
            if str(payload.get("error") or "") == "cancelled"
            else "execution_error"
        ),
        summary=summary,
        verification_checks=checks,
    )
    artifacts = payload.get("artifacts")
    converted = tuple(
        AgentArtifact(
            path=str(item.get("path") or ""),
            relative_path=_relative_path(
                str(item.get("path") or ""),
                request.task_brief.get("workspace_root"),
            ),
            change=str(item.get("kind") or "file"),
        )
        for item in artifacts
        if isinstance(item, dict) and str(item.get("path") or "")
    ) if isinstance(artifacts, list) else ()
    return AgentTaskResult(
        goal=request.goal,
        results=[action],
        artifacts=converted,
        task_id=str(record.get("id") or request.task_id),
    )


def _relative_path(path: str, workspace: object) -> str:
    try:
        return str(Path(path).resolve().relative_to(Path(str(workspace)).resolve()))
    except (OSError, ValueError):
        return Path(path).name


def _failed_result(
    request: AgentExecutionRequest,
    engine: str,
    error: str,
    error_type: str,
) -> AgentTaskResult:
    return AgentTaskResult(
        goal=request.goal,
        results=[
            ActionResult(
                tool=engine,
                ok=False,
                error=error,
                error_type=error_type,
                summary="Lumina CLI 未能完成任务。",
            )
        ],
        task_id=request.task_id,
    )


def _interrupted_result(
    request: AgentExecutionRequest,
    engine: str,
) -> AgentTaskResult:
    return _failed_result(request, engine, "cancelled", "interrupted")
