from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.companion.agent_results import AgentTaskResult
from lumina_lite.companion.task_brief import (
    MAX_TASK_GOAL_CHARS,
    validate_task_brief_payload,
)
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads

CLI_OUTPUT_LIMIT = 30_000
CLI_MODEL_RECORD_LIMIT = 16
CLI_USAGE_RECORD_LIMIT = 32
CLI_USAGE_FIELD_LIMIT = 32
CLI_METADATA_TEXT_LIMIT = 512
CLI_TOOL_ERROR_LIMIT = 32
CLI_RPC_PENDING_LIMIT = 16
MAX_AGENT_TASK_ID_CHARS = 128
MAX_AGENT_USER_MESSAGE_CHARS = 32_000


@dataclass(frozen=True)
class AgentExecutionRequest:
    goal: str
    task_id: str = ""
    user_message: str = ""
    task_brief: dict[str, object] = field(default_factory=dict)
    origin_turn_id: str = ""
    parent_trace_id: str = ""

    def __post_init__(self) -> None:
        goal = _bounded_request_text(
            self.goal,
            name="goal",
            limit=MAX_TASK_GOAL_CHARS,
            required=True,
        )
        task_id = _bounded_request_text(
            self.task_id,
            name="task_id",
            limit=MAX_AGENT_TASK_ID_CHARS,
        )
        if task_id and (
            not task_id.startswith("task_")
            or any(
                character
                not in (
                    "abcdefghijklmnopqrstuvwxyz"
                    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                    "0123456789_-"
                )
                for character in task_id
            )
        ):
            raise ValueError("invalid_task_id")
        user_message = _bounded_request_text(
            self.user_message,
            name="user_message",
            limit=MAX_AGENT_USER_MESSAGE_CHARS,
        )
        task_brief = validate_task_brief_payload(self.task_brief)
        origin_turn_id = _bounded_request_text(
            self.origin_turn_id,
            name="origin_turn_id",
            limit=MAX_AGENT_TASK_ID_CHARS,
        )
        parent_trace_id = _bounded_request_text(
            self.parent_trace_id,
            name="parent_trace_id",
            limit=MAX_AGENT_TASK_ID_CHARS,
        )
        object.__setattr__(self, "goal", goal)
        object.__setattr__(self, "task_id", task_id)
        object.__setattr__(self, "user_message", user_message)
        object.__setattr__(self, "task_brief", task_brief)
        object.__setattr__(self, "origin_turn_id", origin_turn_id)
        object.__setattr__(self, "parent_trace_id", parent_trace_id)


def _bounded_request_text(
    value: object,
    *,
    name: str,
    limit: int,
    required: bool = False,
) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name}_must_be_string")
    text = value.strip()
    if required and not text:
        raise ValueError(f"{name}_required")
    if len(text) > limit:
        raise ValueError(f"{name}_exceeds_{limit}_characters")
    return text


@dataclass(frozen=True)
class CliPermissionQuestion:
    text: str
    question_id: str = field(default_factory=lambda: f"cli_perm_{uuid4().hex[:12]}")
    options: list[str] = field(default_factory=list)
    options_raw: list[Any] = field(default_factory=list)
    tool: str = ""
    tool_input: dict[str, Any] = field(default_factory=dict)
    protocol: str = "line_answer"
    protocol_request_id: Any = ""
    permission_suggestions: list[Any] = field(default_factory=list)
    detail: str = ""


@dataclass
class CliRunState:
    output_parts: list[str] = field(default_factory=list)
    error_parts: list[str] = field(default_factory=list)
    result_text: str = ""
    saw_json: bool = False
    saw_result: bool = False
    cli_reported_error: str = ""
    permission_timeout: bool = False
    cancelled: bool = False
    permission_question: CliPermissionQuestion | None = None
    output_chars: int = 0
    error_chars: int = 0
    output_omitted: int = 0
    error_omitted: int = 0
    json_rpc_responses: dict[str, dict[str, Any]] = field(default_factory=dict)
    reported_models: list[str] = field(default_factory=list)
    usage_records: list[dict[str, Any]] = field(default_factory=list)
    tool_errors: list[str] = field(default_factory=list)
    tool_errors_omitted: int = 0
    task_status: str = ""
    task_summary: str = ""
    task_checks: tuple[dict[str, str], ...] = ()
    result_source_text: str = ""
    json_rpc_pending_ids: set[str] = field(default_factory=set)

    def append_output(self, value: str) -> None:
        kept, omitted = bounded_cli_part(value, used=self.output_chars)
        if kept:
            self.output_parts.append(kept)
            self.output_chars += len(kept)
        self.output_omitted += omitted

    def append_error(self, value: str) -> None:
        kept, omitted = bounded_cli_part(value, used=self.error_chars)
        if kept:
            self.error_parts.append(kept)
            self.error_chars += len(kept)
        self.error_omitted += omitted

    def set_cli_error(self, value: str) -> None:
        self.cli_reported_error = limit_cli_output(value, limit=4_000)

    def append_tool_error(self, value: str) -> None:
        text = limit_cli_output(value, limit=4_000)
        if text:
            if len(self.tool_errors) >= CLI_TOOL_ERROR_LIMIT:
                self.tool_errors.pop(0)
                self.tool_errors_omitted += 1
            self.tool_errors.append(text)

    def record_model(self, value: str) -> None:
        model = value.strip()[:CLI_METADATA_TEXT_LIMIT]
        if (
            model
            and model not in self.reported_models
            and len(self.reported_models) < CLI_MODEL_RECORD_LIMIT
        ):
            self.reported_models.append(model)

    def record_usage(self, value: dict[str, Any]) -> None:
        record: dict[str, Any] = {}
        for key, item in value.items():
            if len(record) >= CLI_USAGE_FIELD_LIMIT:
                break
            normalized_key = str(key)[:CLI_METADATA_TEXT_LIMIT]
            if isinstance(item, str):
                record[normalized_key] = item[:CLI_METADATA_TEXT_LIMIT]
            elif item is None or isinstance(item, (bool, int, float)):
                record[normalized_key] = item
        if (
            record
            and record not in self.usage_records
            and len(self.usage_records) < CLI_USAGE_RECORD_LIMIT
        ):
            self.usage_records.append(record)

    def expect_json_rpc_response(self, request_id: str) -> None:
        if len(self.json_rpc_pending_ids) >= CLI_RPC_PENDING_LIMIT:
            raise RuntimeError("Too many pending CLI JSON-RPC requests.")
        self.json_rpc_pending_ids.add(request_id)

    def record_json_rpc_response(
        self,
        request_id: object,
        message: dict[str, Any],
    ) -> None:
        normalized = str(request_id)
        if normalized in self.json_rpc_pending_ids:
            self.json_rpc_responses[normalized] = message

    def take_json_rpc_response(self, request_id: str) -> dict[str, Any] | None:
        response = self.json_rpc_responses.pop(request_id, None)
        if response is not None:
            self.json_rpc_pending_ids.discard(request_id)
        return response

    def set_result(self, value: str) -> None:
        text = limit_cli_output(value)
        self.result_source_text = text
        outcome = parse_cli_task_result(text)
        if outcome is None:
            self.result_text = text
            return
        self.task_status, self.task_summary, self.task_checks = outcome
        self.result_text = self.task_summary

    @property
    def output(self) -> str:
        result_text = self.result_text.strip()
        streamed_text = "".join(self.output_parts).strip()
        if (
            self.task_status
            and self.result_source_text
            and equivalent_cli_text(self.result_source_text, streamed_text)
        ):
            streamed_parts: list[str] = []
        else:
            streamed_parts = [
                part.strip()
                for part in self.output_parts
                if part.strip()
                and not (result_text and equivalent_cli_text(result_text, part))
            ]
        parts = [*streamed_parts, *([result_text] if result_text else [])]
        text = limit_cli_output("\n".join(parts))
        if self.output_omitted and "[cli output truncated" not in text:
            text += f"\n...[cli output truncated {self.output_omitted} chars]"
        return text

    @property
    def error(self) -> str:
        streamed_error = "\n".join(self.error_parts).strip()
        parts = [part for part in (self.cli_reported_error.strip(), streamed_error) if part]
        text = limit_cli_output("\n".join(parts))
        if self.error_omitted and "[cli output truncated" not in text:
            text += f"\n...[cli output truncated {self.error_omitted} chars]"
        return text


@dataclass(frozen=True)
class CliProcessResult:
    return_code: int
    state: CliRunState
    permission_question: CliPermissionQuestion | None = None


class AgentBackend(Protocol):
    @property
    def owns_task_truth(self) -> bool:
        ...

    @property
    def engine(self) -> str:
        ...

    @property
    def workspace_root(self) -> Path:
        ...

    @property
    def state_root(self) -> Path:
        ...

    def available_tools(self) -> list[str]:
        ...

    def prepare_execution(self) -> int:
        ...

    def is_execution_cancelled(self, execution_token: int) -> bool:
        ...

    def run(
        self,
        request: AgentExecutionRequest,
        *,
        execution_token: int,
    ) -> AgentTaskResult:
        ...

    def answer_permission(self, question_id: str, answer: str) -> bool:
        ...

    def cancel(self) -> bool:
        ...

    def capability_status(self) -> dict[str, object]:
        ...

    def extension_catalog(self) -> dict[str, object]:
        ...

    def account_status(self) -> AgentAccountStatus:
        ...

    def login_account(
        self,
        on_status: Any = None,
    ) -> AgentAccountStatus:
        ...

    def cancel_account_login(self) -> None:
        ...


def limit_cli_output(value: str, limit: int = CLI_OUTPUT_LIMIT) -> str:
    text = value.strip()
    if len(text) <= limit:
        return text
    omitted = len(text) - limit
    return text[:limit].rstrip() + f"\n...[cli output truncated {omitted} chars]"


def equivalent_cli_text(left: str, right: str) -> bool:
    return " ".join(left.split()) == " ".join(right.split())


def parse_cli_task_result(
    value: str,
) -> tuple[str, str, tuple[dict[str, str], ...]] | None:
    text = str(value or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        payload = strict_json_loads(text)
    except (JsonDocumentError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    status = str(payload.get("status") or "").strip().lower()
    if status not in {"completed", "failed"}:
        return None
    if not isinstance(payload.get("summary"), str):
        return None
    summary = limit_cli_output(str(payload.get("summary") or ""), limit=4_000)
    if not summary:
        return None
    raw_checks = payload.get("checks")
    if not isinstance(raw_checks, list) or len(raw_checks) > 64:
        return None
    checks: list[dict[str, str]] = []
    for item in raw_checks:
        if not isinstance(item, dict):
            return None
        kind = str(item.get("kind") or "").strip()
        path = str(item.get("path") or "").strip()
        if kind not in {"path_exists", "path_absent"} or not path:
            return None
        checks.append({"kind": kind, "path": path})
    return status, summary, tuple(checks)


def bounded_cli_part(value: str, *, used: int) -> tuple[str, int]:
    remaining = max(0, CLI_OUTPUT_LIMIT - used)
    kept = value[:remaining]
    return kept, len(value) - len(kept)
