from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Protocol
from uuid import uuid4

from lumina_lite.companion.action_executor import (
    ActionResult,
    AgentAction,
    _terminate_process_tree,
)
from lumina_lite.companion.agent_results import (
    AgentTaskResult,
    interrupted_task_result,
    snapshot_workspace_files,
    workspace_artifacts_since,
)
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.companion.workspace_policy import evaluate_tool_request
from lumina_lite.config.cli_catalog import get_cli_definition, resolve_cli_executable
from lumina_lite.config.models import CliProviderConfig
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.observability import (
    current_observability_context,
    new_trace_id,
    observability_scope,
)

LUMINA_AGENT_CLI = "lumina_agent"
CLAUDE_CODE_ENGINE = "claude_code"
CODEX_CLI_ENGINE = "codex_cli"
GROK_BUILD_ENGINE = "grok_build"
SUPPORTED_AGENT_CLIS = {
    LUMINA_AGENT_CLI,
    CLAUDE_CODE_ENGINE,
    CODEX_CLI_ENGINE,
    GROK_BUILD_ENGINE,
}
CLI_OUTPUT_LIMIT = 30_000
CLI_LINE_TIMEOUT_SECONDS = 0.1

logger = logging.getLogger("lumina_lite.agent")


@dataclass(frozen=True)
class _CliArgvPolicy:
    """Product-owned argv shape; a custom setting may replace only argv[0]."""

    default_executable: str
    fixed_arguments: tuple[str, ...]
    owned_options: frozenset[str]


CLAUDE_CLI_ARGV_POLICY = _CliArgvPolicy(
    default_executable="claude",
    fixed_arguments=(
        "--output-format",
        "stream-json",
        "--input-format",
        "stream-json",
        "--permission-prompt-tool",
        "stdio",
        "--print",
        "--verbose",
        "--safe-mode",
        "--no-session-persistence",
        "--disable-slash-commands",
        "--no-chrome",
    ),
    owned_options=frozenset(
        {
            "--output-format",
            "--input-format",
            "--permission-prompt-tool",
            "--print",
            "--verbose",
            "--safe-mode",
            "--no-session-persistence",
            "--disable-slash-commands",
            "--no-chrome",
            "--permission-mode",
            "--tools",
            "--allowedTools",
            "--model",
            "--effort",
            "--session-id",
        }
    ),
)

CODEX_CLI_ARGV_POLICY = _CliArgvPolicy(
    default_executable="codex",
    fixed_arguments=("app-server", "--stdio"),
    owned_options=frozenset(
        {
            "-c",
        }
    ),
)

GROK_CLI_ARGV_POLICY = _CliArgvPolicy(
    default_executable="grok",
    fixed_arguments=("agent", "stdio"),
    owned_options=frozenset(
        {
            "--no-auto-update",
            "--permission-mode",
            "--model",
            "--reasoning-effort",
        }
    ),
)


def default_agent_cli_argv(cli_id: str) -> tuple[str, ...]:
    normalized = normalize_cli_id(cli_id)
    if normalized == LUMINA_AGENT_CLI:
        if getattr(sys, "frozen", False):
            return (sys.executable, "--agent-cli")
        return (sys.executable, "-m", "lumina_lite.agent_cli")
    if normalized == CLAUDE_CODE_ENGINE:
        policy = CLAUDE_CLI_ARGV_POLICY
        return (policy.default_executable, *policy.fixed_arguments)
    if normalized == CODEX_CLI_ENGINE:
        policy = CODEX_CLI_ARGV_POLICY
        return (policy.default_executable, *policy.fixed_arguments)
    if normalized == GROK_BUILD_ENGINE:
        policy = GROK_CLI_ARGV_POLICY
        return (policy.default_executable, *policy.fixed_arguments)
    return ()


@dataclass(frozen=True)
class AgentExecutionRequest:
    goal: str
    task_id: str = ""
    user_message: str = ""
    actions: list[AgentAction] | None = None
    task_brief: dict[str, object] = field(default_factory=dict)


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

    def append_output(self, value: str) -> None:
        kept, omitted = _bounded_cli_part(value, used=self.output_chars)
        if kept:
            self.output_parts.append(kept)
            self.output_chars += len(kept)
        self.output_omitted += omitted

    def append_error(self, value: str) -> None:
        kept, omitted = _bounded_cli_part(value, used=self.error_chars)
        if kept:
            self.error_parts.append(kept)
            self.error_chars += len(kept)
        self.error_omitted += omitted

    def set_result(self, value: str) -> None:
        self.result_text = _limit_cli_output(value)

    @property
    def output(self) -> str:
        result_text = self.result_text.strip()
        streamed_text = "\n".join(self.output_parts).strip()
        if result_text and streamed_text and _equivalent_cli_text(result_text, streamed_text):
            parts = [result_text]
        else:
            parts = [part for part in (result_text, streamed_text) if part]
        text = _limit_cli_output("\n".join(parts))
        if self.output_omitted and "[cli output truncated" not in text:
            text += f"\n...[cli output truncated {self.output_omitted} chars]"
        return text

    @property
    def error(self) -> str:
        parts = [part for part in (self.cli_reported_error.strip(), "\n".join(self.error_parts).strip()) if part]
        text = _limit_cli_output("\n".join(parts))
        if self.error_omitted and "[cli output truncated" not in text:
            text += f"\n...[cli output truncated {self.error_omitted} chars]"
        return text


class AgentBackend(Protocol):
    @property
    def engine(self) -> str:
        ...

    @property
    def workspace_root(self) -> Path:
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


class AgentRuntimeService:
    def __init__(
        self,
        *,
        cli_id: str,
        events: EventBus,
        memory: MemoryService,
        workspace_root: str | Path,
        allow_shell: bool,
        command_timeout_seconds: float,
        cli_config: CliProviderConfig | None = None,
        permission_mode: str = "plan",
    ) -> None:
        self._events = events
        self._memory = memory
        self._backend = build_agent_backend(
            cli_id=cli_id,
            events=events,
            memory=memory,
            workspace_root=workspace_root,
            allow_shell=allow_shell,
            command_timeout_seconds=command_timeout_seconds,
            cli_config=cli_config,
            permission_mode=permission_mode,
        )

    @property
    def engine(self) -> str:
        return self._backend.engine

    @property
    def workspace_root(self) -> Path:
        return self._backend.workspace_root

    def available_tools(self) -> list[str]:
        return self._backend.available_tools()

    def prepare_execution(self) -> int:
        return self._backend.prepare_execution()

    def is_execution_cancelled(self, execution_token: int) -> bool:
        return self._backend.is_execution_cancelled(execution_token)

    def run(
        self,
        request: AgentExecutionRequest,
        *,
        execution_token: int | None = None,
    ) -> AgentTaskResult:
        token = self.prepare_execution() if execution_token is None else execution_token
        return self._backend.run(request, execution_token=token)

    def answer_permission(self, question_id: str, answer: str) -> bool:
        return self._backend.answer_permission(question_id, answer)

    def cancel(self) -> bool:
        return self._backend.cancel()

    def capability_status(self) -> dict[str, object]:
        return self._backend.capability_status()


def build_agent_backend(
    *,
    cli_id: str,
    events: EventBus,
    memory: MemoryService,
    workspace_root: str | Path,
    allow_shell: bool,
    command_timeout_seconds: float,
    cli_config: CliProviderConfig | None = None,
    permission_mode: str = "plan",
) -> AgentBackend:
    normalized = normalize_cli_id(cli_id)
    if normalized == LUMINA_AGENT_CLI:
        return LuminaAgentBackend(
            events=events,
            memory=memory,
            workspace_root=workspace_root,
            allow_shell=allow_shell,
            timeout_seconds=command_timeout_seconds,
            cli_config=cli_config,
            permission_mode=permission_mode,
        )
    if normalized == CLAUDE_CODE_ENGINE:
        return ClaudeCodeBackend(
            events=events,
            memory=memory,
            workspace_root=workspace_root,
            allow_shell=allow_shell,
            timeout_seconds=command_timeout_seconds,
            cli_config=cli_config,
            permission_mode=permission_mode,
        )
    if normalized == CODEX_CLI_ENGINE:
        return CodexCliBackend(
            events=events,
            memory=memory,
            workspace_root=workspace_root,
            allow_shell=allow_shell,
            timeout_seconds=command_timeout_seconds,
            cli_config=cli_config,
            permission_mode=permission_mode,
        )
    return GrokBuildBackend(
        events=events,
        memory=memory,
        workspace_root=workspace_root,
        allow_shell=allow_shell,
        timeout_seconds=command_timeout_seconds,
        cli_config=cli_config,
        permission_mode=permission_mode,
    )


def normalize_cli_id(value: str) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_")
    if normalized in {"claude", "claude_cli", "claude_code_cli"}:
        return CLAUDE_CODE_ENGINE
    if normalized in {"codex", "codex_cli"}:
        return CODEX_CLI_ENGINE
    if normalized in {"grok", "grok_cli", "grok_build", "grok_build_cli"}:
        return GROK_BUILD_ENGINE
    if normalized in {"lumina", "lumina_cli", "builtin"}:
        return LUMINA_AGENT_CLI
    return normalized if normalized in SUPPORTED_AGENT_CLIS else LUMINA_AGENT_CLI


class ExternalCliBackendBase:
    def __init__(
        self,
        *,
        engine: str,
        events: EventBus,
        memory: MemoryService,
        workspace_root: str | Path,
        allow_shell: bool = True,
        timeout_seconds: float,
        cli_config: CliProviderConfig | None = None,
        permission_mode: str = "plan",
    ) -> None:
        self._engine = engine
        self._events = events
        self._memory = memory
        self._workspace_root = Path(workspace_root).resolve()
        self._allow_shell = allow_shell
        self._timeout_seconds = timeout_seconds
        self._cli_config = cli_config or CliProviderConfig()
        self._permission_mode = _normalize_permission_mode(permission_mode)
        self._cli_session_id = str(uuid4())
        self._permission_lock = threading.Lock()
        self._permission_answers: dict[str, queue.Queue[str]] = {}
        self._process_lock = threading.RLock()
        self._active_process: subprocess.Popen | None = None
        self._execution_generation = 0
        self._prepared_execution_token: int | None = None

    @property
    def engine(self) -> str:
        return self._engine

    @property
    def workspace_root(self) -> Path:
        return self._workspace_root

    def available_tools(self) -> list[str]:
        return [self._engine]

    def answer_permission(self, question_id: str, answer: str) -> bool:
        normalized_id = str(question_id or "").strip()
        normalized_answer = str(answer or "").strip()
        if not normalized_id or not normalized_answer:
            return False
        with self._permission_lock:
            answer_queue = self._permission_answers.get(normalized_id)
        if answer_queue is None:
            return False
        answer_queue.put(normalized_answer)
        return True

    def prepare_execution(self) -> int:
        with self._process_lock:
            self._execution_generation += 1
            self._prepared_execution_token = self._execution_generation
            return self._execution_generation

    def finish_execution(self, execution_token: int) -> None:
        with self._process_lock:
            if self._prepared_execution_token == execution_token:
                self._prepared_execution_token = None

    def is_execution_cancelled(self, execution_token: int) -> bool:
        with self._process_lock:
            return execution_token != self._execution_generation

    def cancel(self) -> bool:
        with self._process_lock:
            had_prepared_execution = self._prepared_execution_token is not None
            self._execution_generation += 1
            self._prepared_execution_token = None
            proc = self._active_process
        if proc is None or proc.poll() is not None:
            return had_prepared_execution
        _terminate_process_tree(proc)
        return True

    def capability_status(self) -> dict[str, object]:
        command = self._resolved_command()
        command_text = _command_display(command)
        status: dict[str, object] = {
            "engine": self._engine,
            "available": False,
            "reason": "",
            "command": command_text,
            "command_source": "registry",
            "workspace_root": str(self._workspace_root),
        }
        if not command:
            status["reason"] = "invalid_command"
            return status
        executable = command[0]
        resolved = executable if Path(executable).is_file() else (shutil.which(executable) or "")
        status["executable"] = executable
        status["resolved_path"] = resolved or ""
        if not resolved:
            status["reason"] = "not_found"
            return status
        probe = self._probe_command(resolved)
        status.update(probe)
        return status

    def run(
        self,
        request: AgentExecutionRequest,
        *,
        execution_token: int,
    ) -> AgentTaskResult:
        try:
            return self._run_prepared_execution(
                request,
                execution_token=execution_token,
            )
        finally:
            self.finish_execution(execution_token)

    def _run_prepared_execution(
        self,
        request: AgentExecutionRequest,
        *,
        execution_token: int,
    ) -> AgentTaskResult:
        summary = self._summary()
        if self.is_execution_cancelled(execution_token):
            return interrupted_task_result(request.goal, tool=self._engine, summary=summary)
        task_id = request.task_id or f"task_{uuid4().hex[:12]}"
        current_trace = current_observability_context()
        with observability_scope(
            trace_id=current_trace.trace_id or new_trace_id("trace_agent"),
            task_id=task_id,
            operation="agent_task",
        ):
            return self._run_traced_execution(
                request,
                summary=summary,
                task_id=task_id,
                execution_token=execution_token,
            )

    def _run_traced_execution(
        self,
        request: AgentExecutionRequest,
        *,
        summary: str,
        task_id: str,
        execution_token: int,
    ) -> AgentTaskResult:
        self._events.publish(
            EventType.AGENT_TASK_STARTED,
            {"task_id": task_id, "goal": request.goal, "step_count": 1, "status": "running"},
        )
        self._events.publish(EventType.AGENT_TASK_PLAN_CREATED, self._plan_payload(request, summary, task_id))
        self._events.publish(
            EventType.AGENT_STEP_STARTED,
            {
                "task_id": task_id,
                "goal": request.goal,
                "index": 1,
                "tool": self._engine,
                "risk": "medium",
                "summary": summary,
            },
        )
        workspace_before = snapshot_workspace_files(self._workspace_root)
        result = self._run_cli(request, execution_token=execution_token)
        self._events.publish(
            EventType.AGENT_STEP_FINISHED,
            {
                "task_id": task_id,
                "goal": request.goal,
                "index": 1,
                "tool": result.tool,
                "summary": result.summary,
                "ok": result.ok,
                "exit_code": result.exit_code,
                "error_type": result.error_type,
            },
        )
        task_result = AgentTaskResult(
            goal=request.goal,
            results=[result],
            artifacts=workspace_artifacts_since(self._workspace_root, workspace_before),
            task_id=task_id,
        )
        self._events.publish(
            EventType.AGENT_TASK_FINISHED,
            {
                "task_id": task_id,
                "goal": request.goal,
                "ok": task_result.ok,
                "status": (
                    "interrupted"
                    if task_result.interrupted
                    else "completed" if task_result.ok else "failed"
                ),
                "completed_steps": 1 if task_result.ok else 0,
                "failed_steps": 0 if task_result.ok else 1,
                "artifacts": [artifact.to_dict() for artifact in task_result.artifacts],
            },
        )
        return task_result

    def _summary(self) -> str:
        return f"通过 {self._engine} 执行 Agent 任务"

    def _plan_payload(self, request: AgentExecutionRequest, summary: str, task_id: str = "") -> dict[str, object]:
        command = self._command()
        return {
            "task_id": task_id,
            "goal": request.goal,
            "step_count": 1,
            "steps": [
                {
                    "index": 1,
                    "tool": self._engine,
                    "risk": "medium",
                    "known": True,
                    "summary": summary,
                    "argument_keys": ["workspace_root", "command"],
                    "arguments": {
                        "workspace_root": str(self._workspace_root),
                        "command": _command_display(command),
                    },
                }
            ],
        }

    def _run_cli(
        self,
        request: AgentExecutionRequest,
        *,
        execution_token: int,
    ) -> ActionResult:
        command = self._resolved_command()
        summary = self._summary()
        if not command:
            return ActionResult(
                tool=self._engine,
                ok=False,
                error=f"No CLI command configured for agent engine: {self._engine}",
                error_type="config_missing",
                summary=summary,
            )
        with self._process_lock:
            if execution_token != self._execution_generation:
                return ActionResult(
                    tool=self._engine,
                    ok=False,
                    error="Agent task was interrupted.",
                    error_type="interrupted",
                    summary=summary,
                )
            self._workspace_root.mkdir(parents=True, exist_ok=True)
        prompt = _external_cli_prompt(request, workspace_root=self._workspace_root)
        try:
            completed = self._run_process(command, prompt, request=request, execution_token=execution_token)
            if (
                not self.is_execution_cancelled(execution_token)
                and completed.return_code != 0
                and _looks_like_session_lock(completed.state.error)
            ):
                self._cli_session_id = str(uuid4())
                completed = self._run_process(
                    self._resolved_command(),
                    prompt,
                    request=request,
                    execution_token=execution_token,
                )
        except FileNotFoundError as exc:
            return ActionResult(
                tool=self._engine,
                ok=False,
                error=str(exc),
                error_type="dependency_missing",
                summary=summary,
            )
        except subprocess.TimeoutExpired as exc:
            return ActionResult(
                tool=self._engine,
                ok=False,
                error=str(exc),
                error_type="timeout",
                summary=summary,
            )
        except OSError as exc:
            return ActionResult(
                tool=self._engine,
                ok=False,
                error=str(exc),
                error_type="execution_error",
                summary=summary,
            )
        except RuntimeError as exc:
            return ActionResult(
                tool=self._engine,
                ok=False,
                error=str(exc),
                error_type="cli_error",
                summary=summary,
            )
        if completed.permission_question is not None:
            question = completed.permission_question
            return ActionResult(
                tool=self._engine,
                ok=False,
                error=f"CLI requires permission: {question.text}",
                error_type="permission_required",
                summary=summary,
            )
        output = completed.state.output
        error = completed.state.error
        if completed.return_code == 0 and not completed.state.cli_reported_error:
            return ActionResult(
                tool=self._engine,
                ok=True,
                output=output,
                exit_code=completed.return_code,
                summary=summary,
            )
        error_text = error or output or f"{self._engine} exited with code {completed.return_code}"
        error_type = "command_failed"
        if completed.state.cli_reported_error:
            error_type = "cli_error"
        if completed.state.permission_timeout:
            error_type = "timeout"
        if completed.state.cancelled:
            error_type = "interrupted"
        if _looks_like_dependency_failure(error_text):
            error_type = "dependency_missing"
        if _looks_like_config_failure(error_text):
            error_type = "config_missing"
        if "escapes agent workspace" in error_text.lower():
            error_type = "workspace_boundary"
        return ActionResult(
            tool=self._engine,
            ok=False,
            error=error_text,
            exit_code=completed.return_code,
            error_type=error_type,
            summary=summary,
        )

    def _resolved_command(self) -> list[str]:
        command = self._command()
        if not command:
            return []
        definition = get_cli_definition(self._engine)
        if definition is None or definition.bundled:
            return command
        command_name = Path(command[0]).stem.lower()
        if command_name != definition.executable.lower():
            return command
        resolved = resolve_cli_executable(definition)
        if resolved:
            command[0] = resolved
        return command

    def _run_process(
        self,
        command: list[str],
        prompt: str,
        *,
        request: AgentExecutionRequest,
        execution_token: int,
    ) -> "CliProcessResult":
        state = CliRunState()
        started_at = time.perf_counter()
        process_env = self._process_env()
        logger.info(
            "AGENT CLI REQUEST | engine=%s | workspace=%s\n"
            "----- AGENT CLI COMMAND BEGIN -----\n%s\n----- AGENT CLI COMMAND END -----\n"
            "----- AGENT CLI ENVIRONMENT BEGIN -----\n%s\n----- AGENT CLI ENVIRONMENT END -----\n"
            "----- AGENT CLI PROMPT BEGIN -----\n%s\n----- AGENT CLI PROMPT END -----",
            self._engine,
            self._workspace_root,
            json.dumps(_redact_command_display(command), ensure_ascii=False, indent=2),
            json.dumps(_diagnostic_process_environment(process_env), ensure_ascii=False, indent=2),
            prompt,
        )
        popen_options: dict[str, Any] = {}
        if os.name == "nt":
            popen_options["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_options["start_new_session"] = True

        # The token check, process creation and active-process registration share
        # one lock with cancel(). Therefore cancel-before-start cannot spawn, while
        # cancel-after-spawn always observes a registered process to terminate.
        with self._process_lock:
            if execution_token != self._execution_generation:
                self._mark_cli_cancelled(state)
                return CliProcessResult(return_code=-1, state=state)
            proc = subprocess.Popen(
                _platform_process_command(command),
                cwd=self._workspace_root,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=process_env,
                **popen_options,
            )
            self._active_process = proc
        stdout_queue: queue.Queue[tuple[str, str | None]] = queue.Queue()
        stderr_queue: queue.Queue[tuple[str, str | None]] = queue.Queue()
        stdout_thread: threading.Thread | None = None
        stderr_thread: threading.Thread | None = None
        stdin_open = True
        deadline = time.monotonic() + self._timeout_seconds
        try:
            stdout_thread = _start_stream_reader(proc.stdout, stdout_queue, "stdout")
            stderr_thread = _start_stream_reader(proc.stderr, stderr_queue, "stderr")
            if self.is_execution_cancelled(execution_token):
                _terminate_process_tree(proc)
                self._mark_cli_cancelled(state)

            payload = self._input_payload(prompt, command, request)
            if not state.cancelled and proc.stdin is not None:
                try:
                    proc.stdin.write(payload)
                    proc.stdin.flush()
                except OSError:
                    if not self.is_execution_cancelled(execution_token):
                        raise
                    _terminate_process_tree(proc)
                    self._mark_cli_cancelled(state)
                if not state.cancelled and not self._keep_stdin_open(command):
                    _safe_close_stdin(proc)
                    stdin_open = False

            while not state.cancelled:
                self._drain_stream_queue(stdout_queue, state)
                self._drain_stream_queue(stderr_queue, state)
                if self.is_execution_cancelled(execution_token):
                    _terminate_process_tree(proc)
                    self._mark_cli_cancelled(state)
                    break
                if state.permission_question is not None:
                    question = state.permission_question
                    state.permission_question = None
                    answer = self._automatic_permission_answer(question)
                    if answer is None:
                        answer = self._wait_for_permission_answer(
                            question=question,
                            deadline=deadline,
                            stdout_queue=stdout_queue,
                            stderr_queue=stderr_queue,
                            state=state,
                            proc=proc,
                            execution_token=execution_token,
                        )
                    if self.is_execution_cancelled(execution_token):
                        _terminate_process_tree(proc)
                        self._mark_cli_cancelled(state)
                        break
                    if not answer:
                        _terminate_process_tree(proc)
                        state.permission_timeout = True
                        state.cli_reported_error = f"Permission answer timed out: {question.text}"
                        break
                    if proc.stdin is None or proc.stdin.closed:
                        _terminate_process_tree(proc)
                        state.cli_reported_error = (
                            f"CLI stdin closed before permission answer: {question.text}"
                        )
                        break
                    try:
                        proc.stdin.write(self._permission_payload(answer, command, question))
                        proc.stdin.flush()
                    except OSError:
                        if not self.is_execution_cancelled(execution_token):
                            raise
                        _terminate_process_tree(proc)
                        self._mark_cli_cancelled(state)
                        break
                    continue
                if state.saw_result and stdin_open and proc.stdin is not None:
                    _safe_close_stdin(proc)
                    stdin_open = False
                if proc.poll() is not None:
                    break
                if time.monotonic() > deadline:
                    _terminate_process_tree(proc)
                    raise subprocess.TimeoutExpired(command, self._timeout_seconds)
                time.sleep(CLI_LINE_TIMEOUT_SECONDS)
        except Exception:
            if proc.poll() is None:
                _terminate_process_tree(proc)
            logger.exception(
                "AGENT CLI FAILED | engine=%s | duration=%.3fs",
                self._engine,
                time.perf_counter() - started_at,
            )
            raise
        finally:
            if stdout_thread is not None:
                stdout_thread.join(timeout=1)
            if stderr_thread is not None:
                stderr_thread.join(timeout=1)
            with self._process_lock:
                if self._active_process is proc:
                    self._active_process = None

        self._drain_stream_queue(stdout_queue, state)
        self._drain_stream_queue(stderr_queue, state)
        result = CliProcessResult(
            return_code=proc.returncode if proc.returncode is not None else -1,
            state=state,
            permission_question=state.permission_question,
        )
        logger.info(
            "AGENT CLI RESPONSE | engine=%s | exit_code=%s | cancelled=%s | duration=%.3fs "
            "| reported_models=%s | usage=%s\n"
            "----- AGENT CLI OUTPUT BEGIN -----\n%s\n----- AGENT CLI OUTPUT END -----\n"
            "----- AGENT CLI ERROR BEGIN -----\n%s\n----- AGENT CLI ERROR END -----",
            self._engine,
            result.return_code,
            state.cancelled,
            time.perf_counter() - started_at,
            ",".join(state.reported_models) or "unknown",
            json.dumps(state.usage_records, ensure_ascii=False, default=str),
            state.output,
            state.error,
        )
        return result

    def _mark_cli_cancelled(self, state: CliRunState) -> None:
        state.cancelled = True
        state.cli_reported_error = f"{self._engine} was interrupted."

    def _wait_for_permission_answer(
        self,
        *,
        question: CliPermissionQuestion,
        deadline: float,
        stdout_queue: "queue.Queue[tuple[str, str | None]]",
        stderr_queue: "queue.Queue[tuple[str, str | None]]",
        state: CliRunState,
        proc: subprocess.Popen,
        execution_token: int,
    ) -> str:
        answer_queue: queue.Queue[str] = queue.Queue(maxsize=1)
        with self._permission_lock:
            self._permission_answers[question.question_id] = answer_queue
        self._events.publish(
            EventType.AGENT_CLI_PERMISSION_REQUIRED,
            {
                "task_id": current_observability_context().task_id,
                "engine": self._engine,
                "question_id": question.question_id,
                "text": question.text,
                "options": question.options,
                "options_raw": question.options_raw,
                "tool": question.tool,
                "tool_input": question.tool_input,
                "detail": question.detail,
                "workspace_root": str(self._workspace_root),
            },
        )
        try:
            while time.monotonic() <= deadline:
                self._drain_stream_queue(stdout_queue, state)
                self._drain_stream_queue(stderr_queue, state)
                if self.is_execution_cancelled(execution_token) or proc.poll() is not None:
                    return ""
                try:
                    return answer_queue.get(timeout=CLI_LINE_TIMEOUT_SECONDS)
                except queue.Empty:
                    continue
            return ""
        finally:
            with self._permission_lock:
                self._permission_answers.pop(question.question_id, None)

    def _automatic_permission_answer(self, question: CliPermissionQuestion) -> str | None:
        normalized_tool = question.tool.strip().lower().replace("_", "").replace("-", "")
        if not self._allow_shell and normalized_tool in {
            "bash",
            "powershell",
            "runcommand",
            "commandexecution",
            "shell",
            "terminal",
        }:
            question.tool_input["lumina_denial_reason"] = "Agent shell execution is disabled."
            return "no"
        if question.tool:
            decision = evaluate_tool_request(question.tool, question.tool_input, self._workspace_root)
            if not decision.allowed:
                question.tool_input["lumina_denial_reason"] = decision.reason
                logger.warning(
                    "AGENT CLI PERMISSION DENIED BY WORKSPACE POLICY | engine=%s | tool=%s | path=%s",
                    self._engine,
                    question.tool,
                    decision.outside_path,
                )
                return "no"
        if self._permission_mode == "auto":
            return "yes"
        if self._permission_mode == "plan" and question.protocol != "line_answer":
            return "no"
        return None

    def _drain_stream_queue(self, lines: "queue.Queue[tuple[str, str | None]]", state: CliRunState) -> None:
        while True:
            try:
                stream, line = lines.get_nowait()
            except queue.Empty:
                return
            if line is None:
                continue
            if stream == "stderr":
                state.append_error(line)
                self._events.publish(
                    EventType.AGENT_CLI_ERROR_DELTA,
                    self._event_payload(delta=_limit_cli_output(line, limit=4000)),
                )
                continue
            self._handle_stdout_line(line, state)

    def _handle_stdout_line(self, line: str, state: CliRunState) -> None:
        trimmed = line.strip()
        if not trimmed:
            return
        try:
            message = json.loads(trimmed)
        except json.JSONDecodeError:
            state.append_output(trimmed)
            self._events.publish(
                EventType.AGENT_CLI_OUTPUT_DELTA,
                self._event_payload(delta=_limit_cli_output(trimmed, limit=4000)),
            )
            return
        if not isinstance(message, dict):
            state.append_output(trimmed)
            self._events.publish(
                EventType.AGENT_CLI_OUTPUT_DELTA,
                self._event_payload(delta=_limit_cli_output(trimmed, limit=4000)),
            )
            return
        state.saw_json = True
        _collect_cli_metadata(message, state)
        self._events.publish(EventType.AGENT_CLI_JSON, self._event_payload(message=message))
        self._handle_json_message(message, state)

    def _handle_json_message(self, message: dict[str, Any], state: CliRunState) -> None:
        question = _detect_cli_permission_question(message)
        if question is not None:
            state.permission_question = question
            return
        if _json_message_reports_error(message):
            state.cli_reported_error = _message_error_text(message)
            return
        for text in _generic_json_text(message):
            state.append_output(text)
            self._events.publish(EventType.AGENT_CLI_OUTPUT_DELTA, self._event_payload(delta=text))

    def _event_payload(self, **payload: Any) -> dict[str, Any]:
        return {
            "task_id": current_observability_context().task_id,
            "engine": self._engine,
            **payload,
        }

    def _command(self) -> list[str]:
        return []

    def _process_env(self) -> dict[str, str]:
        return {**os.environ, "LUMINA_AGENT_WORKSPACE": str(self._workspace_root)}

    def _probe_command(self, executable: str) -> dict[str, object]:
        try:
            completed = subprocess.run(
                [executable, "--version"],
                text=True,
                capture_output=True,
                timeout=3,
                check=False,
            )
        except FileNotFoundError:
            return {"available": False, "reason": "not_found"}
        except PermissionError as exc:
            return {"available": False, "reason": "permission_denied", "detail": str(exc)}
        except subprocess.TimeoutExpired:
            return {"available": False, "reason": "timeout"}
        except OSError as exc:
            return {"available": False, "reason": "execution_error", "detail": str(exc)}
        output = "\n".join(
            part for part in (completed.stdout.strip(), completed.stderr.strip()) if part
        )
        if completed.returncode == 0:
            return {"available": True, "reason": "", "version": _limit_cli_output(output, limit=400)}
        return {
            "available": False,
            "reason": _cli_probe_failure_reason(output),
            "detail": _limit_cli_output(output, limit=400),
            "exit_code": completed.returncode,
        }

    def _input_payload(
        self,
        prompt: str,
        command: list[str],
        request: AgentExecutionRequest,
    ) -> str:
        del request
        return prompt

    def _permission_payload(
        self,
        answer: str,
        command: list[str],
        question: CliPermissionQuestion,
    ) -> str:
        del command, question
        return answer.rstrip() + "\n"

    def _keep_stdin_open(self, command: list[str]) -> bool:
        return False


class LuminaAgentBackend(ExternalCliBackendBase):
    def __init__(
        self,
        *,
        events: EventBus,
        memory: MemoryService,
        workspace_root: str | Path,
        allow_shell: bool = True,
        timeout_seconds: float,
        cli_config: CliProviderConfig | None = None,
        permission_mode: str = "plan",
    ) -> None:
        super().__init__(
            engine=LUMINA_AGENT_CLI,
            events=events,
            memory=memory,
            workspace_root=workspace_root,
            allow_shell=allow_shell,
            timeout_seconds=timeout_seconds,
            cli_config=cli_config,
            permission_mode=permission_mode,
        )

    def _command(self) -> list[str]:
        return list(default_agent_cli_argv(LUMINA_AGENT_CLI))

    def _process_env(self) -> dict[str, str]:
        env = super()._process_env()
        if not getattr(sys, "frozen", False):
            project_root = str(Path(__file__).resolve().parents[2])
            existing = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = project_root + (os.pathsep + existing if existing else "")
        return env

    def capability_status(self) -> dict[str, object]:
        status = super().capability_status()
        if not self._cli_config.api_key or not self._cli_config.base_url or not self._cli_config.model:
            status.update({"available": False, "reason": "config_missing"})
        return status

    def _input_payload(
        self,
        prompt: str,
        command: list[str],
        request: AgentExecutionRequest,
    ) -> str:
        del command
        return json.dumps(
            {
                "type": "task",
                "prompt": prompt,
                "task_brief": dict(request.task_brief),
                "actions": [
                    {"tool": action.tool, "arguments": action.arguments}
                    for action in (request.actions or [])
                ],
                "workspace": str(self._workspace_root),
                "allow_shell": self._allow_shell,
                "permission_mode": self._permission_mode,
                "timeout_seconds": self._timeout_seconds,
                "provider": {
                    "base_url": self._cli_config.base_url,
                    "api_key": self._cli_config.api_key,
                    "model": self._cli_config.model,
                },
            },
            ensure_ascii=False,
        ) + "\n"

    def _keep_stdin_open(self, command: list[str]) -> bool:
        del command
        return True

    def _handle_json_message(self, message: dict[str, Any], state: CliRunState) -> None:
        message_type = str(message.get("type") or "")
        if message_type == "result":
            state.saw_result = True
            if not bool(message.get("ok", True)):
                state.cli_reported_error = _message_error_text(message)
                return
            result_text = _first_json_text(message, keys=("summary", "result", "message", "output"))
            if result_text:
                state.set_result(result_text)
            return
        if message_type == "error":
            state.cli_reported_error = _message_error_text(message)
            return
        super()._handle_json_message(message, state)


class ClaudeCodeBackend(ExternalCliBackendBase):
    def __init__(
        self,
        *,
        events: EventBus,
        memory: MemoryService,
        workspace_root: str | Path,
        allow_shell: bool = True,
        timeout_seconds: float,
        cli_config: CliProviderConfig | None = None,
        permission_mode: str = "plan",
    ) -> None:
        super().__init__(
            engine=CLAUDE_CODE_ENGINE,
            events=events,
            memory=memory,
            workspace_root=workspace_root,
            allow_shell=allow_shell,
            timeout_seconds=timeout_seconds,
            cli_config=cli_config,
            permission_mode=permission_mode,
        )

    def _command(self) -> list[str]:
        command = [CLAUDE_CLI_ARGV_POLICY.default_executable]
        return _augment_claude_command(
            command,
            self._cli_config,
            permission_mode=self._permission_mode,
            allow_shell=self._allow_shell,
            session_id=self._cli_session_id,
        )

    def _process_env(self) -> dict[str, str]:
        env = super()._process_env()
        env.update(self._claude_env_overrides())
        env["NO_COLOR"] = "1"
        env["NODE_NO_WARNINGS"] = "1"
        return env

    def _claude_env_overrides(self) -> dict[str, str]:
        config = self._cli_config
        values: dict[str, str] = {}
        if config.base_url:
            values["ANTHROPIC_BASE_URL"] = config.base_url
        if config.api_key:
            values["ANTHROPIC_AUTH_TOKEN"] = config.api_key
            values["ANTHROPIC_API_KEY"] = config.api_key
        if config.model:
            values["ANTHROPIC_MODEL"] = config.model
        if config.heavy_model:
            values["ANTHROPIC_DEFAULT_OPUS_MODEL"] = config.heavy_model
        if config.balanced_model:
            values["ANTHROPIC_DEFAULT_SONNET_MODEL"] = config.balanced_model
        if config.light_model:
            values["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = config.light_model
        if config.subagent_model:
            values["CLAUDE_CODE_SUBAGENT_MODEL"] = config.subagent_model
        if config.effort_level:
            values["CLAUDE_CODE_EFFORT_LEVEL"] = config.effort_level
        return values

    def _input_payload(
        self,
        prompt: str,
        command: list[str],
        request: AgentExecutionRequest,
    ) -> str:
        del request
        if _uses_stream_json_input(command):
            message = {"type": "user", "message": {"role": "user", "content": prompt}}
            return json.dumps(message, ensure_ascii=False) + "\n"
        return prompt

    def _permission_payload(
        self,
        answer: str,
        command: list[str],
        question: CliPermissionQuestion,
    ) -> str:
        if question.protocol == "claude_control":
            normalized = answer.strip().lower()
            if normalized in {"yes", "allow", "accept"}:
                permission_response: dict[str, Any] = {
                    "behavior": "allow",
                    "updatedInput": question.tool_input,
                }
            else:
                permission_response = {
                    "behavior": "deny",
                    "message": str(
                        question.tool_input.get("lumina_denial_reason")
                        or "用户拒绝了这次操作。请不要重试同一工作区外写操作。"
                    ),
                }
            message = {
                "type": "control_response",
                "response": {
                    "subtype": "success",
                    "request_id": question.protocol_request_id,
                    "response": permission_response,
                },
            }
            return json.dumps(message, ensure_ascii=False) + "\n"
        return super()._permission_payload(answer, command, question)

    def _keep_stdin_open(self, command: list[str]) -> bool:
        return _uses_stream_json_input(command)

    def _handle_json_message(self, message: dict[str, Any], state: CliRunState) -> None:
        message_type = str(message.get("type") or "")
        if message_type == "control_request":
            question = _detect_cli_permission_question(message)
            if question is not None:
                state.permission_question = question
            return
        if message_type == "assistant":
            for text in _assistant_text_blocks(message):
                state.append_output(text)
                self._events.publish(
                    EventType.AGENT_CLI_OUTPUT_DELTA,
                    self._event_payload(delta=text),
                )
            return
        if message_type == "system":
            return
        if message_type == "result":
            state.saw_result = True
            if message.get("is_error") or str(message.get("subtype") or "").startswith("error"):
                state.cli_reported_error = _message_error_text(message)
            else:
                result_text = _first_json_text(message, keys=("result", "summary", "message", "output", "text"))
                if result_text:
                    state.set_result(result_text)
            return
        if message_type in {"error", "failure"}:
            state.cli_reported_error = _message_error_text(message)
            return
        super()._handle_json_message(message, state)


class CodexCliBackend(ExternalCliBackendBase):
    def __init__(
        self,
        *,
        events: EventBus,
        memory: MemoryService,
        workspace_root: str | Path,
        allow_shell: bool = True,
        timeout_seconds: float,
        cli_config: CliProviderConfig | None = None,
        permission_mode: str = "plan",
    ) -> None:
        super().__init__(
            engine=CODEX_CLI_ENGINE,
            events=events,
            memory=memory,
            workspace_root=workspace_root,
            allow_shell=allow_shell,
            timeout_seconds=timeout_seconds,
            cli_config=cli_config,
            permission_mode=permission_mode,
        )

    def _command(self) -> list[str]:
        command = [CODEX_CLI_ARGV_POLICY.default_executable]
        return _codex_app_server_command(command, self._cli_config)

    def _process_env(self) -> dict[str, str]:
        env = super()._process_env()
        if self._cli_config.api_key:
            env["OPENAI_API_KEY"] = self._cli_config.api_key
        if self._cli_config.base_url:
            env["OPENAI_BASE_URL"] = self._cli_config.base_url
        return env

    def _handle_json_message(self, message: dict[str, Any], state: CliRunState) -> None:
        if "id" in message and ("result" in message or "error" in message) and "method" not in message:
            state.json_rpc_responses[str(message.get("id"))] = message
            return
        method = str(message.get("method") or "")
        params = message.get("params")
        if not isinstance(params, dict):
            params = {}
        if method in {
            "item/commandExecution/requestApproval",
            "item/fileChange/requestApproval",
            "item/permissions/requestApproval",
        }:
            state.permission_question = self._codex_permission_question(
                method,
                message.get("id"),
                params,
            )
            return
        if method == "item/agentMessage/delta":
            delta = str(params.get("delta") or "")
            if delta:
                state.append_output(delta)
                self._events.publish(
                    EventType.AGENT_CLI_OUTPUT_DELTA,
                    self._event_payload(delta=delta),
                )
            return
        if method == "turn/completed":
            state.saw_result = True
            turn = params.get("turn")
            if isinstance(turn, dict):
                status = str(turn.get("status") or "")
                error = turn.get("error")
                if status in {"failed", "interrupted"} or error:
                    state.cli_reported_error = _message_error_text(turn)
            return
        if method == "error":
            state.cli_reported_error = _message_error_text(params or message)

    def _permission_payload(
        self,
        answer: str,
        command: list[str],
        question: CliPermissionQuestion,
    ) -> str:
        del command
        normalized = answer.strip().lower()
        if normalized in {"yes", "allow", "accept", "yes-always", "always"}:
            decision = "accept"
        else:
            decision = "decline"
        return json.dumps(
            {"id": question.protocol_request_id, "result": {"decision": decision}},
            ensure_ascii=False,
        ) + "\n"

    def _codex_permission_question(
        self,
        method: str,
        request_id: Any,
        params: dict[str, Any],
    ) -> CliPermissionQuestion:
        if method == "item/commandExecution/requestApproval":
            tool = "CommandExecution"
            tool_input = {
                "command": params.get("command") or [],
                "cwd": params.get("cwd") or str(self._workspace_root),
            }
            title = "Codex 请求执行命令。"
        elif method == "item/fileChange/requestApproval":
            tool = "FileChange"
            tool_input = {"path": params.get("grantRoot") or str(self._workspace_root)}
            title = "Codex 请求修改文件。"
        else:
            tool = "Permissions"
            tool_input = dict(params)
            title = "Codex 请求扩展权限。"
        reason = str(params.get("reason") or "").strip()
        return CliPermissionQuestion(
            text=title,
            options=["允许一次", "拒绝"],
            options_raw=[
                {"label": "允许一次", "value": "yes"},
                {"label": "拒绝", "value": "no"},
            ],
            tool=tool,
            tool_input=tool_input,
            protocol="codex_json_rpc",
            protocol_request_id=request_id,
            detail=reason or _permission_tool_detail(tool, tool_input),
        )

    def _run_process(
        self,
        command: list[str],
        prompt: str,
        *,
        request: AgentExecutionRequest,
        execution_token: int,
    ) -> "CliProcessResult":
        del request
        state = CliRunState()
        popen_options: dict[str, Any] = {}
        if os.name == "nt":
            popen_options["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_options["start_new_session"] = True
        with self._process_lock:
            if execution_token != self._execution_generation:
                self._mark_cli_cancelled(state)
                return CliProcessResult(return_code=-1, state=state)
            proc = subprocess.Popen(
                _platform_process_command(command),
                cwd=self._workspace_root,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._process_env(),
                **popen_options,
            )
            self._active_process = proc
        stdout_queue: queue.Queue[tuple[str, str | None]] = queue.Queue()
        stderr_queue: queue.Queue[tuple[str, str | None]] = queue.Queue()
        stdout_thread = _start_stream_reader(proc.stdout, stdout_queue, "stdout")
        stderr_thread = _start_stream_reader(proc.stderr, stderr_queue, "stderr")
        deadline = time.monotonic() + self._timeout_seconds
        try:
            init_id = f"init-{uuid4().hex}"
            self._write_rpc(
                proc,
                {
                    "id": init_id,
                    "method": "initialize",
                    "params": {
                        "clientInfo": {"name": "lumina-lite", "title": "Lumina Lite", "version": "1"},
                        "capabilities": {"experimentalApi": True},
                    },
                },
            )
            init_response = self._wait_for_rpc_response(
                init_id, proc, stdout_queue, stderr_queue, state, deadline, execution_token
            )
            self._raise_rpc_error(init_response, "initialize")
            self._write_rpc(proc, {"method": "initialized"})

            thread_id_request = f"thread-{uuid4().hex}"
            sandbox, approval = _codex_permission_options(self._permission_mode)
            thread_params: dict[str, Any] = {
                "cwd": str(self._workspace_root),
                "approvalPolicy": approval,
                "approvalsReviewer": "user",
                "sandbox": sandbox,
                "runtimeWorkspaceRoots": [str(self._workspace_root)],
                "ephemeral": True,
                "developerInstructions": (
                    f"You may read files outside {self._workspace_root}, but all creation, modification, "
                    "moves, deletions, and command working directories must remain inside that workspace."
                ),
            }
            if self._cli_config.model:
                thread_params["model"] = self._cli_config.model
            self._write_rpc(
                proc,
                {"id": thread_id_request, "method": "thread/start", "params": thread_params},
            )
            thread_response = self._wait_for_rpc_response(
                thread_id_request, proc, stdout_queue, stderr_queue, state, deadline, execution_token
            )
            self._raise_rpc_error(thread_response, "thread/start")
            result = thread_response.get("result")
            thread = result.get("thread") if isinstance(result, dict) else None
            thread_id = str(thread.get("id") or "") if isinstance(thread, dict) else ""
            if not thread_id:
                raise RuntimeError("Codex app-server did not return a thread id.")

            turn_request = f"turn-{uuid4().hex}"
            self._write_rpc(
                proc,
                {
                    "id": turn_request,
                    "method": "turn/start",
                    "params": {
                        "threadId": thread_id,
                        "input": [{"type": "text", "text": prompt}],
                    },
                },
            )
            self._wait_for_rpc_response(
                turn_request, proc, stdout_queue, stderr_queue, state, deadline, execution_token
            )
            while not state.saw_result and not state.cancelled:
                self._drain_stream_queue(stdout_queue, state)
                self._drain_stream_queue(stderr_queue, state)
                if state.permission_question is not None:
                    question = state.permission_question
                    state.permission_question = None
                    answer = self._automatic_permission_answer(question)
                    if answer is None:
                        answer = self._wait_for_permission_answer(
                            question=question,
                            deadline=deadline,
                            stdout_queue=stdout_queue,
                            stderr_queue=stderr_queue,
                            state=state,
                            proc=proc,
                            execution_token=execution_token,
                        )
                    if not answer:
                        state.permission_timeout = True
                        state.cli_reported_error = f"Permission answer timed out: {question.text}"
                        break
                    self._write_raw(proc, self._permission_payload(answer, command, question))
                if self.is_execution_cancelled(execution_token):
                    self._mark_cli_cancelled(state)
                    break
                if proc.poll() is not None:
                    break
                if time.monotonic() > deadline:
                    raise subprocess.TimeoutExpired(command, self._timeout_seconds)
                time.sleep(CLI_LINE_TIMEOUT_SECONDS)
        finally:
            _safe_close_stdin(proc)
            if proc.poll() is None:
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    _terminate_process_tree(proc)
            stdout_thread.join(timeout=1)
            stderr_thread.join(timeout=1)
            with self._process_lock:
                if self._active_process is proc:
                    self._active_process = None
        self._drain_stream_queue(stdout_queue, state)
        self._drain_stream_queue(stderr_queue, state)
        return CliProcessResult(
            return_code=0 if state.saw_result and not state.cli_reported_error else (proc.returncode or -1),
            state=state,
            permission_question=state.permission_question,
        )

    def _wait_for_rpc_response(
        self,
        request_id: str,
        proc: subprocess.Popen,
        stdout_queue: "queue.Queue[tuple[str, str | None]]",
        stderr_queue: "queue.Queue[tuple[str, str | None]]",
        state: CliRunState,
        deadline: float,
        execution_token: int,
    ) -> dict[str, Any]:
        while time.monotonic() <= deadline:
            self._drain_stream_queue(stdout_queue, state)
            self._drain_stream_queue(stderr_queue, state)
            response = state.json_rpc_responses.pop(str(request_id), None)
            if response is not None:
                return response
            if proc.poll() is not None:
                raise RuntimeError(state.error or "Codex app-server exited before responding.")
            if self.is_execution_cancelled(execution_token):
                self._mark_cli_cancelled(state)
                raise RuntimeError("Codex app-server was interrupted.")
            time.sleep(CLI_LINE_TIMEOUT_SECONDS)
        raise subprocess.TimeoutExpired(["codex", "app-server"], self._timeout_seconds)

    @staticmethod
    def _raise_rpc_error(response: dict[str, Any], method: str) -> None:
        if response.get("error"):
            raise RuntimeError(f"Codex {method} failed: {_message_error_text(response)}")

    @staticmethod
    def _write_rpc(proc: subprocess.Popen, message: dict[str, Any]) -> None:
        CodexCliBackend._write_raw(proc, json.dumps(message, ensure_ascii=False) + "\n")

    @staticmethod
    def _write_raw(proc: subprocess.Popen, payload: str) -> None:
        if proc.stdin is None or proc.stdin.closed:
            raise RuntimeError("Codex app-server stdin is closed.")
        proc.stdin.write(payload)
        proc.stdin.flush()


class GrokBuildBackend(ExternalCliBackendBase):
    """Grok Build adapter using the official bidirectional ACP stdio protocol."""

    def __init__(
        self,
        *,
        events: EventBus,
        memory: MemoryService,
        workspace_root: str | Path,
        allow_shell: bool = True,
        timeout_seconds: float,
        cli_config: CliProviderConfig | None = None,
        permission_mode: str = "plan",
    ) -> None:
        super().__init__(
            engine=GROK_BUILD_ENGINE,
            events=events,
            memory=memory,
            workspace_root=workspace_root,
            allow_shell=allow_shell,
            timeout_seconds=timeout_seconds,
            cli_config=cli_config,
            permission_mode=permission_mode,
        )

    def _command(self) -> list[str]:
        return _grok_acp_command(
            [GROK_CLI_ARGV_POLICY.default_executable],
            self._cli_config,
            permission_mode=self._permission_mode,
        )

    def _process_env(self) -> dict[str, str]:
        env = super()._process_env()
        if self._cli_config.api_key:
            env["XAI_API_KEY"] = self._cli_config.api_key
        return env

    def _handle_json_message(self, message: dict[str, Any], state: CliRunState) -> None:
        if "id" in message and ("result" in message or "error" in message) and "method" not in message:
            state.json_rpc_responses[str(message.get("id"))] = message
            return
        method = str(message.get("method") or "")
        params = message.get("params")
        if not isinstance(params, dict):
            params = {}
        if method == "session/request_permission" and "id" in message:
            state.permission_question = self._grok_permission_question(message.get("id"), params)
            return
        if method != "session/update":
            return
        update = params.get("update")
        if not isinstance(update, dict):
            return
        update_type = str(update.get("sessionUpdate") or "")
        if update_type == "agent_message_chunk":
            content = update.get("content")
            delta = str(content.get("text") or "") if isinstance(content, dict) else ""
            if delta:
                state.append_output(delta)
                self._events.publish(
                    EventType.AGENT_CLI_OUTPUT_DELTA,
                    self._event_payload(delta=delta),
                )
        elif update_type == "usage_update":
            state.usage_records.append(dict(update))

    def _grok_permission_question(
        self,
        request_id: Any,
        params: dict[str, Any],
    ) -> CliPermissionQuestion:
        tool_call = params.get("toolCall")
        if not isinstance(tool_call, dict):
            tool_call = {}
        kind = str(tool_call.get("kind") or "").strip().lower()
        title = str(tool_call.get("title") or "Grok Build 请求使用工具。").strip()
        raw_input = tool_call.get("rawInput")
        tool_input = dict(raw_input) if isinstance(raw_input, dict) else {}
        locations = tool_call.get("locations")
        location_paths = [
            str(item.get("path") or "")
            for item in locations
            if isinstance(item, dict) and item.get("path")
        ] if isinstance(locations, list) else []
        if location_paths:
            tool_input["file_path"] = location_paths
        if kind == "execute":
            tool = "CommandExecution"
        elif kind in {"edit", "delete", "move"}:
            tool = "FileChange"
        elif kind in {"read", "search", "fetch"}:
            tool = "Read"
        else:
            tool = title
        raw_options = params.get("options")
        options = [item for item in raw_options if isinstance(item, dict)] if isinstance(raw_options, list) else []
        labels = [str(item.get("name") or item.get("optionId") or "") for item in options]
        return CliPermissionQuestion(
            text=f"Grok Build 请求：{title}",
            options=[label for label in labels if label],
            options_raw=options,
            tool=tool,
            tool_input=tool_input,
            protocol="grok_acp",
            protocol_request_id=request_id,
            detail=_permission_tool_detail(tool, tool_input),
        )

    def _permission_payload(
        self,
        answer: str,
        command: list[str],
        question: CliPermissionQuestion,
    ) -> str:
        del command
        normalized = answer.strip().lower()
        allow = normalized in {"yes", "allow", "accept", "yes-always", "always"}
        options = [item for item in question.options_raw if isinstance(item, dict)]
        desired_kind = "allow_once" if allow else "reject_once"
        selected = next(
            (item for item in options if str(item.get("kind") or "") == desired_kind),
            None,
        )
        if selected is None and not allow:
            selected = next(
                (item for item in options if str(item.get("kind") or "").startswith("reject")),
                None,
            )
        if selected is None and allow:
            selected = next(
                (item for item in options if str(item.get("kind") or "").startswith("allow")),
                None,
            )
        option_id = str(selected.get("optionId") or "") if selected is not None else ""
        outcome: dict[str, Any]
        if option_id:
            outcome = {"outcome": "selected", "optionId": option_id}
        else:
            outcome = {"outcome": "cancelled"}
        return json.dumps(
            {
                "jsonrpc": "2.0",
                "id": question.protocol_request_id,
                "result": {"outcome": outcome},
            },
            ensure_ascii=False,
        ) + "\n"

    def _run_process(
        self,
        command: list[str],
        prompt: str,
        *,
        request: AgentExecutionRequest,
        execution_token: int,
    ) -> "CliProcessResult":
        del request
        state = CliRunState()
        popen_options: dict[str, Any] = {}
        if os.name == "nt":
            popen_options["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_options["start_new_session"] = True
        with self._process_lock:
            if execution_token != self._execution_generation:
                self._mark_cli_cancelled(state)
                return CliProcessResult(return_code=-1, state=state)
            proc = subprocess.Popen(
                _platform_process_command(command),
                cwd=self._workspace_root,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self._process_env(),
                **popen_options,
            )
            self._active_process = proc
        stdout_queue: queue.Queue[tuple[str, str | None]] = queue.Queue()
        stderr_queue: queue.Queue[tuple[str, str | None]] = queue.Queue()
        stdout_thread = _start_stream_reader(proc.stdout, stdout_queue, "stdout")
        stderr_thread = _start_stream_reader(proc.stderr, stderr_queue, "stderr")
        deadline = time.monotonic() + self._timeout_seconds
        try:
            init_response = self._acp_request(
                proc,
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "lumina-lite", "title": "Lumina Lite", "version": "1"},
                },
                stdout_queue,
                stderr_queue,
                state,
                deadline,
                execution_token,
            )
            init_result = self._acp_result(init_response, "initialize")
            auth_methods = init_result.get("authMethods")
            method_ids = {
                str(item.get("id") or "")
                for item in auth_methods
                if isinstance(item, dict)
            } if isinstance(auth_methods, list) else set()
            preferred_auth = "xai.api_key" if self._cli_config.api_key else "cached_token"
            if preferred_auth not in method_ids:
                raise RuntimeError("Run `grok login` first, or configure an xAI API key.")
            self._acp_result(
                self._acp_request(
                    proc,
                    "authenticate",
                    {"methodId": preferred_auth, "_meta": {"headless": True}},
                    stdout_queue,
                    stderr_queue,
                    state,
                    deadline,
                    execution_token,
                ),
                "authenticate",
            )
            session_result = self._acp_result(
                self._acp_request(
                    proc,
                    "session/new",
                    {"cwd": str(self._workspace_root), "mcpServers": []},
                    stdout_queue,
                    stderr_queue,
                    state,
                    deadline,
                    execution_token,
                ),
                "session/new",
            )
            session_id = str(session_result.get("sessionId") or "")
            if not session_id:
                raise RuntimeError("Grok ACP did not return a session id.")
            prompt_result = self._acp_result(
                self._acp_request(
                    proc,
                    "session/prompt",
                    {"sessionId": session_id, "prompt": [{"type": "text", "text": prompt}]},
                    stdout_queue,
                    stderr_queue,
                    state,
                    deadline,
                    execution_token,
                ),
                "session/prompt",
            )
            stop_reason = str(prompt_result.get("stopReason") or "")
            if stop_reason in {"cancelled", "refusal"}:
                state.cli_reported_error = f"Grok ACP stopped: {stop_reason}"
            state.saw_result = True
        finally:
            _safe_close_stdin(proc)
            if proc.poll() is None:
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    _terminate_process_tree(proc)
            stdout_thread.join(timeout=1)
            stderr_thread.join(timeout=1)
            with self._process_lock:
                if self._active_process is proc:
                    self._active_process = None
        self._drain_stream_queue(stdout_queue, state)
        self._drain_stream_queue(stderr_queue, state)
        return CliProcessResult(
            return_code=0 if state.saw_result and not state.cli_reported_error else (proc.returncode or -1),
            state=state,
            permission_question=state.permission_question,
        )

    def _acp_request(
        self,
        proc: subprocess.Popen,
        method: str,
        params: dict[str, Any],
        stdout_queue: "queue.Queue[tuple[str, str | None]]",
        stderr_queue: "queue.Queue[tuple[str, str | None]]",
        state: CliRunState,
        deadline: float,
        execution_token: int,
    ) -> dict[str, Any]:
        request_id = f"grok-{uuid4().hex}"
        self._write_rpc(proc, {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        while time.monotonic() <= deadline:
            self._drain_stream_queue(stdout_queue, state)
            self._drain_stream_queue(stderr_queue, state)
            response = state.json_rpc_responses.pop(request_id, None)
            if response is not None:
                return response
            if state.permission_question is not None:
                question = state.permission_question
                state.permission_question = None
                answer = self._automatic_permission_answer(question)
                if answer is None:
                    answer = self._wait_for_permission_answer(
                        question=question,
                        deadline=deadline,
                        stdout_queue=stdout_queue,
                        stderr_queue=stderr_queue,
                        state=state,
                        proc=proc,
                        execution_token=execution_token,
                    )
                if not answer:
                    state.permission_timeout = True
                    raise RuntimeError(f"Permission answer timed out: {question.text}")
                self._write_raw(proc, self._permission_payload(answer, [], question))
            if proc.poll() is not None:
                raise RuntimeError(state.error or f"Grok ACP exited during {method}.")
            if self.is_execution_cancelled(execution_token):
                self._mark_cli_cancelled(state)
                raise RuntimeError("Grok ACP was interrupted.")
            time.sleep(CLI_LINE_TIMEOUT_SECONDS)
        raise subprocess.TimeoutExpired(["grok", "agent", "stdio"], self._timeout_seconds)

    @staticmethod
    def _acp_result(response: dict[str, Any], method: str) -> dict[str, Any]:
        if response.get("error"):
            raise RuntimeError(f"Grok ACP {method} failed: {_message_error_text(response)}")
        result = response.get("result")
        return result if isinstance(result, dict) else {}

    @staticmethod
    def _write_rpc(proc: subprocess.Popen, message: dict[str, Any]) -> None:
        GrokBuildBackend._write_raw(proc, json.dumps(message, ensure_ascii=False) + "\n")

    @staticmethod
    def _write_raw(proc: subprocess.Popen, payload: str) -> None:
        if proc.stdin is None or proc.stdin.closed:
            raise RuntimeError("Grok ACP stdin is closed.")
        proc.stdin.write(payload)
        proc.stdin.flush()


@dataclass(frozen=True)
class CliProcessResult:
    return_code: int
    state: CliRunState
    permission_question: CliPermissionQuestion | None = None


def _start_stream_reader(
    stream: IO[Any] | None,
    line_queue: "queue.Queue[tuple[str, str | None]]",
    name: str,
) -> threading.Thread:
    def read_stream() -> None:
        if stream is None:
            line_queue.put((name, None))
            return
        try:
            for line in stream:
                line_queue.put((name, line.rstrip("\r\n")))
        finally:
            line_queue.put((name, None))

    thread = threading.Thread(target=read_stream, daemon=True)
    thread.start()
    return thread


def _augment_claude_command(
    command: list[str],
    config: CliProviderConfig,
    *,
    permission_mode: str,
    allow_shell: bool = True,
    session_id: str,
) -> list[str]:
    policy = CLAUDE_CLI_ARGV_POLICY
    augmented = _fixed_cli_argv(command, policy)
    if not augmented:
        return []
    if session_id:
        _append_owned_option(augmented, policy, "--session-id", session_id)
    if config.model:
        _append_owned_option(augmented, policy, "--model", config.model)
    if config.effort_level:
        _append_owned_option(augmented, policy, "--effort", config.effort_level)
    claude_permission = _claude_permission_mode(permission_mode)
    if claude_permission:
        _append_owned_option(augmented, policy, "--permission-mode", claude_permission)
    tools = _claude_tools(permission_mode, allow_shell=allow_shell)
    if tools:
        _append_owned_option(augmented, policy, "--tools", ",".join(tools))
    allowed_tools = _claude_allowed_tools(permission_mode)
    if allowed_tools:
        _append_owned_option(augmented, policy, "--allowedTools", ",".join(allowed_tools))
    return augmented


def _codex_app_server_command(command: list[str], config: CliProviderConfig) -> list[str]:
    policy = CODEX_CLI_ARGV_POLICY
    executable = _registry_executable(command, policy)
    if not executable:
        return []
    augmented = [executable, *policy.fixed_arguments]
    if config.base_url:
        provider_id = "lumina_agent"
        for value in (
            f'model_provider="{provider_id}"',
            f'model_providers.{provider_id}.name="Lumina Agent"',
            f'model_providers.{provider_id}.base_url="{_toml_inline_string_value(config.base_url)}"',
            f'model_providers.{provider_id}.env_key="OPENAI_API_KEY"',
            f'model_providers.{provider_id}.wire_api="chat"',
        ):
            _append_owned_option(augmented, policy, "-c", value)
    return augmented


def _grok_acp_command(
    command: list[str],
    config: CliProviderConfig,
    *,
    permission_mode: str,
) -> list[str]:
    policy = GROK_CLI_ARGV_POLICY
    executable = _registry_executable(command, policy)
    if not executable:
        return []
    augmented = [executable, "--no-auto-update"]
    _append_owned_option(
        augmented,
        policy,
        "--permission-mode",
        "plan" if permission_mode == "plan" else "default",
    )
    if config.model:
        _append_owned_option(augmented, policy, "--model", config.model)
    if config.effort_level:
        _append_owned_option(augmented, policy, "--reasoning-effort", config.effort_level)
    augmented.extend(policy.fixed_arguments)
    return augmented


def _fixed_cli_argv(command: list[str], policy: _CliArgvPolicy) -> list[str]:
    executable = _registry_executable(command, policy)
    if not executable:
        return []
    return [executable, *policy.fixed_arguments]


def _registry_executable(command: list[str], policy: _CliArgvPolicy) -> str:
    if not command:
        return ""
    # The executable is the only user-selectable part. Discarding every later
    # token also rejects future CLI flags that could add roots, load hooks/MCP,
    # override tool permissions, or write output outside the authorized root.
    return str(command[0]).strip()


def _append_owned_option(
    command: list[str],
    policy: _CliArgvPolicy,
    option: str,
    value: str,
) -> None:
    if option not in policy.owned_options:
        raise ValueError(f"CLI option is not product-owned for this engine: {option}")
    command.extend((option, value))


def _normalize_permission_mode(value: str) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_")
    if normalized in {"auto", "automatic", "full_auto", "workspace_auto"}:
        return "auto"
    if normalized in {"edit", "edits", "accept_edits", "acceptedits"}:
        return "accept_edits"
    return "plan"


def _claude_permission_mode(permission_mode: str) -> str:
    if permission_mode in {"accept_edits", "auto"}:
        return "manual"
    return "plan"


def _claude_tools(permission_mode: str, *, allow_shell: bool = True) -> list[str]:
    tools = ["Read", "Grep", "Glob", "LS"]
    if permission_mode in {"accept_edits", "auto"}:
        tools.extend(("Edit", "Write"))
        if allow_shell:
            tools.append("Bash")
    return tools


def _claude_allowed_tools(permission_mode: str) -> list[str]:
    del permission_mode
    return ["Read", "Grep", "Glob", "LS"]


def _codex_permission_options(permission_mode: str) -> tuple[str, str]:
    if permission_mode == "plan":
        return "read-only", "never"
    if permission_mode == "accept_edits":
        return "workspace-write", "on-request"
    if permission_mode == "auto":
        return "workspace-write", "never"
    return "read-only", "never"


def _toml_inline_string_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _safe_close_stdin(proc: subprocess.Popen) -> None:
    if proc.stdin is None or proc.stdin.closed:
        return
    try:
        proc.stdin.close()
    except OSError:
        return


def _platform_process_command(command: list[str]) -> list[str]:
    if os.name != "nt" or not command:
        return command
    executable = Path(command[0])
    suffix = executable.suffix.lower()
    if suffix in {".cmd", ".bat"}:
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", *command]
    if suffix == ".ps1":
        return [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            *command,
        ]
    return command


def _command_display(command: list[str]) -> str:
    return " ".join(_redact_command_display(command))


def _redact_command_display(command: list[str]) -> list[str]:
    return [_redact_inline_secret(part) for part in command]


def _redact_inline_secret(value: str) -> str:
    markers = ("api_key=", "apikey=", "auth_token=", "token=", "key=")
    lower = value.lower()
    if any(marker in lower for marker in markers):
        return value.split("=", 1)[0] + "=[redacted]" if "=" in value else "[redacted]"
    return value


def _diagnostic_process_environment(environment: dict[str, str]) -> dict[str, str]:
    prefixes = (
        "ANTHROPIC_",
        "CLAUDE_",
        "OPENAI_",
        "XAI_",
        "LUMINA_",
        "NO_COLOR",
        "NODE_NO_WARNINGS",
    )
    result: dict[str, str] = {}
    for key, value in sorted(environment.items()):
        if not key.upper().startswith(prefixes):
            continue
        normalized = key.upper()
        if normalized.endswith(("API_KEY", "AUTH_TOKEN", "ACCESS_TOKEN", "_TOKEN", "PASSWORD", "SECRET")):
            result[key] = "[redacted]"
        else:
            result[key] = value
    return result


def _uses_stream_json_input(command: list[str]) -> bool:
    lowered = [part.lower() for part in command]
    for index, part in enumerate(lowered):
        if part == "--input-format" and index + 1 < len(lowered):
            return lowered[index + 1] == "stream-json"
        if part.startswith("--input-format="):
            return part.split("=", 1)[1] == "stream-json"
    return False


def _assistant_text_blocks(message: dict[str, Any]) -> list[str]:
    payload = message.get("message")
    if isinstance(payload, dict):
        content = payload.get("content")
    else:
        content = message.get("content")
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    texts: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = str(block.get("text") or "").strip()
            if text:
                texts.append(text)
    return texts


def _generic_json_text(message: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    for key in ("delta", "text", "output", "content", "message"):
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            texts.append(value.strip())
    return texts


def _collect_cli_metadata(message: dict[str, Any], state: CliRunState) -> None:
    def visit(value: Any) -> None:
        if isinstance(value, dict):
            model = value.get("model")
            if isinstance(model, str) and model.strip() and model not in state.reported_models:
                state.reported_models.append(model.strip())
            usage = value.get("usage")
            if isinstance(usage, dict) and usage not in state.usage_records:
                state.usage_records.append(dict(usage))
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(message)


def _first_json_text(message: dict[str, Any], *, keys: tuple[str, ...]) -> str:
    for key in keys:
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            text = _first_json_text(value, keys=keys)
            if text:
                return text
    return ""


def _json_message_reports_error(message: dict[str, Any]) -> bool:
    if bool(message.get("is_error")) or bool(message.get("error")):
        return True
    status = str(message.get("status") or message.get("subtype") or "").lower()
    return status in {"error", "failed", "failure", "error_during_execution"}


def _detect_cli_permission_question(message: dict[str, Any]) -> CliPermissionQuestion | None:
    if str(message.get("type") or "") == "control_request":
        request = message.get("request")
        if isinstance(request, dict) and str(request.get("subtype") or "") == "can_use_tool":
            tool = str(request.get("tool_name") or request.get("tool") or "tool")
            tool_input = request.get("input")
            if not isinstance(tool_input, dict):
                tool_input = {}
            suggestions = request.get("permission_suggestions")
            if not isinstance(suggestions, list):
                suggestions = []
            detail = _permission_tool_detail(tool, tool_input)
            return CliPermissionQuestion(
                text=f'Claude Code 请求使用“{tool}”工具。',
            options=["允许一次", "拒绝"],
            options_raw=[
                {"label": "允许一次", "value": "yes"},
                {"label": "拒绝", "value": "no"},
                ],
                tool=tool,
                tool_input=dict(tool_input),
                protocol="claude_control",
                protocol_request_id=str(message.get("request_id") or ""),
                permission_suggestions=list(suggestions),
                detail=detail,
            )
    text = str(
        message.get("text")
        or message.get("prompt")
        or message.get("question")
        or message.get("message")
        or ""
    ).strip()
    raw_options = message.get("options")
    if text and isinstance(raw_options, list) and raw_options:
        options = [_option_label(option) for option in raw_options]
        tool = str(message.get("tool") or "")
        tool_input = message.get("tool_input")
        return CliPermissionQuestion(
            text=text,
            options=options,
            options_raw=raw_options,
            tool=tool,
            tool_input=dict(tool_input) if isinstance(tool_input, dict) else {},
        )
    return None


def _permission_tool_detail(tool: str, tool_input: dict[str, Any]) -> str:
    for key in ("file_path", "path", "cwd", "command", "source", "target"):
        value = tool_input.get(key)
        if isinstance(value, list):
            value = " ".join(str(part) for part in value)
        text = str(value or "").strip()
        if text:
            return f"{key}: {text}"
    return tool


def _option_label(option: Any) -> str:
    if isinstance(option, str):
        return option
    if isinstance(option, dict):
        return str(option.get("label") or option.get("value") or option)
    return str(option)


def _message_error_text(message: dict[str, Any]) -> str:
    for key in ("error", "message", "result", "summary"):
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return json.dumps(message, ensure_ascii=False)


def _looks_like_dependency_failure(output_text: str) -> bool:
    text = output_text.lower()
    return any(
        marker in text
        for marker in (
            "command not found",
            "is not recognized as an internal or external command",
            "no such file or directory",
            "enoent",
            "cannot find module",
        )
    )


def _looks_like_config_failure(output_text: str) -> bool:
    text = output_text.lower()
    return any(
        marker in text
        for marker in (
            "api key",
            "not logged in",
            "login required",
            "authentication",
            "missing config",
            "configuration is incomplete",
            "permission denied",
        )
    )


def _cli_probe_failure_reason(output_text: str) -> str:
    text = output_text.lower()
    if not text:
        return "command_failed"
    if _looks_like_dependency_failure(text):
        return "dependency_missing"
    if _looks_like_config_failure(text):
        return "config_missing"
    if "access is denied" in text or "permission denied" in text or "拒绝访问" in text:
        return "permission_denied"
    return "command_failed"


def _limit_cli_output(value: str, limit: int = CLI_OUTPUT_LIMIT) -> str:
    text = value.strip()
    if len(text) <= limit:
        return text
    omitted = len(text) - limit
    return text[:limit].rstrip() + f"\n...[cli output truncated {omitted} chars]"


def _equivalent_cli_text(left: str, right: str) -> bool:
    return " ".join(left.split()) == " ".join(right.split())


def _bounded_cli_part(value: str, *, used: int) -> tuple[str, int]:
    remaining = max(0, CLI_OUTPUT_LIMIT - used)
    kept = value[:remaining]
    return kept, len(value) - len(kept)


def _external_cli_prompt(request: AgentExecutionRequest, *, workspace_root: Path) -> str:
    lines = [
        "You are running inside Lumina Lite Agent mode.",
        f"Authorized workspace root: {workspace_root}",
        "You may inspect and read files outside the authorized workspace when needed.",
        "Create, modify, move, and delete files only inside the authorized workspace.",
        "Run commands from the authorized workspace and do not use a command to mutate paths outside it.",
        "Return a concise summary of what you changed or why you could not complete the task.",
    ]
    if request.task_brief:
        lines.extend(
            [
                "",
                "Structured task brief:",
                json.dumps(request.task_brief, ensure_ascii=False, indent=2),
            ]
        )
    else:
        lines.extend(["", f"Goal: {request.goal}"])
    if request.user_message:
        lines.extend(["", "User message:", request.user_message])
    if request.actions:
        lines.extend(["", "Suggested structured actions:"])
        for index, action in enumerate(request.actions, start=1):
            lines.append(f"{index}. {action.tool}: {action.arguments}")
    return "\n".join(lines).rstrip() + "\n"


def _looks_like_session_lock(text: str) -> bool:
    lowered = text.lower()
    return "session" in lowered and ("in use" in lowered or "locked" in lowered or "already active" in lowered)
