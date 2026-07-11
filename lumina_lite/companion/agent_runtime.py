from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Protocol
from uuid import uuid4

from lumina_lite.companion.action_executor import (
    ActionExecutor,
    ActionResult,
    AgentAction,
    _terminate_process_tree,
)
from lumina_lite.companion.agent_task_service import (
    AgentTaskResult,
    AgentTaskService,
    _summarize_task_result,
    interrupted_task_result,
)
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.companion.tool_registry import ToolRegistry
from lumina_lite.config.agent_policy import agent_cli_executable_matches_engine
from lumina_lite.config.models import AgentCliConfig
from lumina_lite.memory.memory_service import MemoryService

LOCAL_TOOLS_ENGINE = "local_tools"
CLAUDE_CODE_ENGINE = "claude_code"
CODEX_CLI_ENGINE = "codex_cli"
SUPPORTED_AGENT_ENGINES = {LOCAL_TOOLS_ENGINE, CLAUDE_CODE_ENGINE, CODEX_CLI_ENGINE}
CLI_OUTPUT_LIMIT = 30_000
CLI_LINE_TIMEOUT_SECONDS = 0.1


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
        "--print",
        "--safe-mode",
        "--no-session-persistence",
        "--disable-slash-commands",
        "--no-chrome",
    ),
    owned_options=frozenset(
        {
            "--output-format",
            "--input-format",
            "--print",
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
            "--settings",
        }
    ),
)

CODEX_CLI_ARGV_POLICY = _CliArgvPolicy(
    default_executable="codex",
    fixed_arguments=(
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "--skip-git-repo-check",
        "--json",
        "--color",
        "never",
        "-",
    ),
    owned_options=frozenset(
        {
            "--ask-for-approval",
            "--sandbox",
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--skip-git-repo-check",
            "--json",
            "--color",
            "--model",
            "-c",
        }
    ),
)


def default_agent_cli_argv(engine: str) -> tuple[str, ...]:
    normalized = normalize_agent_engine(engine)
    if normalized == CLAUDE_CODE_ENGINE:
        policy = CLAUDE_CLI_ARGV_POLICY
        return (policy.default_executable, *policy.fixed_arguments)
    if normalized == CODEX_CLI_ENGINE:
        policy = CODEX_CLI_ARGV_POLICY
        return (
            policy.default_executable,
            "--ask-for-approval",
            "never",
            "exec",
            "--sandbox",
            "read-only",
            *policy.fixed_arguments[1:],
        )
    return ()


@dataclass(frozen=True)
class AgentExecutionRequest:
    goal: str
    user_message: str = ""
    actions: list[AgentAction] | None = None
    context_prompt: str = ""


@dataclass(frozen=True)
class CliPermissionQuestion:
    text: str
    question_id: str = field(default_factory=lambda: f"cli_perm_{uuid4().hex[:12]}")
    options: list[str] = field(default_factory=list)
    options_raw: list[Any] = field(default_factory=list)
    tool: str = ""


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
        parts = [part for part in (self.result_text.strip(), "\n".join(self.output_parts).strip()) if part]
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
        engine: str,
        events: EventBus,
        memory: MemoryService,
        workspace_root: str | Path,
        allow_shell: bool,
        command_timeout_seconds: float,
        cli_executable: str = "",
        cli_config: AgentCliConfig | None = None,
        permission_mode: str = "plan",
    ) -> None:
        self._events = events
        self._memory = memory
        self._backend = build_agent_backend(
            engine=engine,
            events=events,
            memory=memory,
            workspace_root=workspace_root,
            allow_shell=allow_shell,
            command_timeout_seconds=command_timeout_seconds,
            cli_executable=cli_executable,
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

    def run_actions(
        self,
        *,
        goal: str,
        actions: list[AgentAction],
        execution_token: int | None = None,
    ) -> AgentTaskResult:
        return self.run(
            AgentExecutionRequest(goal=goal.strip(), actions=actions),
            execution_token=execution_token,
        )

    def answer_permission(self, question_id: str, answer: str) -> bool:
        return self._backend.answer_permission(question_id, answer)

    def cancel(self) -> bool:
        return self._backend.cancel()

    def capability_status(self) -> dict[str, object]:
        return self._backend.capability_status()


def build_agent_backend(
    *,
    engine: str,
    events: EventBus,
    memory: MemoryService,
    workspace_root: str | Path,
    allow_shell: bool,
    command_timeout_seconds: float,
    cli_executable: str = "",
    cli_config: AgentCliConfig | None = None,
    permission_mode: str = "plan",
) -> AgentBackend:
    normalized = normalize_agent_engine(engine)
    if not agent_cli_executable_matches_engine(normalized, cli_executable):
        raise ValueError("Agent CLI executable does not match the selected engine")
    if normalized == LOCAL_TOOLS_ENGINE:
        return LocalToolsBackend(
            events=events,
            memory=memory,
            workspace_root=workspace_root,
            allow_shell=allow_shell,
            command_timeout_seconds=command_timeout_seconds,
        )
    if normalized == CLAUDE_CODE_ENGINE:
        return ClaudeCodeBackend(
            events=events,
            memory=memory,
            workspace_root=workspace_root,
            timeout_seconds=command_timeout_seconds,
            cli_executable=cli_executable,
            cli_config=cli_config,
            permission_mode=permission_mode,
        )
    return CodexCliBackend(
        events=events,
        memory=memory,
        workspace_root=workspace_root,
        timeout_seconds=command_timeout_seconds,
        cli_executable=cli_executable,
        cli_config=cli_config,
        permission_mode=permission_mode,
    )


def normalize_agent_engine(value: str) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_")
    if normalized in {"claude", "claude_cli", "claude_code_cli"}:
        return CLAUDE_CODE_ENGINE
    if normalized in {"codex", "codex_cli"}:
        return CODEX_CLI_ENGINE
    if normalized in {"local", "tools", "local_tool", "local_tools", "builtin"}:
        return LOCAL_TOOLS_ENGINE
    return normalized if normalized in SUPPORTED_AGENT_ENGINES else LOCAL_TOOLS_ENGINE


class LocalToolsBackend:
    def __init__(
        self,
        *,
        events: EventBus,
        memory: MemoryService,
        workspace_root: str | Path,
        allow_shell: bool,
        command_timeout_seconds: float,
    ) -> None:
        self._tools = ToolRegistry(allow_shell=allow_shell)
        self._executor = ActionExecutor(
            workspace_root=workspace_root,
            allow_shell=allow_shell,
            default_timeout_seconds=command_timeout_seconds,
        )
        self._tasks = AgentTaskService(
            events=events,
            memory=memory,
            tools=self._tools,
            executor=self._executor,
        )

    @property
    def engine(self) -> str:
        return LOCAL_TOOLS_ENGINE

    @property
    def workspace_root(self) -> Path:
        return self._executor.workspace_root

    def available_tools(self) -> list[str]:
        return [tool.name for tool in self._tools.list_tools()]

    def prepare_execution(self) -> int:
        return self._executor.prepare_execution()

    def is_execution_cancelled(self, execution_token: int) -> bool:
        return self._executor.is_execution_cancelled(execution_token)

    def run(
        self,
        request: AgentExecutionRequest,
        *,
        execution_token: int,
    ) -> AgentTaskResult:
        try:
            return self._tasks.run_actions(
                goal=request.goal.strip(),
                actions=request.actions or [],
                execution_token=execution_token,
            )
        finally:
            self._executor.finish_execution(execution_token)

    def answer_permission(self, question_id: str, answer: str) -> bool:
        return False

    def cancel(self) -> bool:
        return self._executor.cancel()

    def capability_status(self) -> dict[str, object]:
        return {
            "engine": LOCAL_TOOLS_ENGINE,
            "available": True,
            "reason": "",
            "command": "",
            "command_source": "internal",
            "workspace_root": str(self.workspace_root),
        }


class ExternalCliBackendBase:
    def __init__(
        self,
        *,
        engine: str,
        events: EventBus,
        memory: MemoryService,
        workspace_root: str | Path,
        timeout_seconds: float,
        cli_executable: str = "",
        cli_config: AgentCliConfig | None = None,
        permission_mode: str = "plan",
    ) -> None:
        self._engine = engine
        self._events = events
        self._memory = memory
        self._workspace_root = Path(workspace_root).resolve()
        self._timeout_seconds = timeout_seconds
        self._cli_executable = cli_executable.strip()
        self._cli_config = cli_config or AgentCliConfig()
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
        command = self._command()
        command_text = _command_display(command)
        status: dict[str, object] = {
            "engine": self._engine,
            "available": False,
            "reason": "",
            "command": command_text,
            "command_source": "custom_executable" if self._cli_executable else "default",
            "workspace_root": str(self._workspace_root),
        }
        if not command:
            status["reason"] = "invalid_command"
            return status
        executable = command[0]
        resolved = shutil.which(executable)
        status["executable"] = executable
        status["resolved_path"] = resolved or ""
        if not resolved:
            status["reason"] = "not_found"
            return status
        if self._cli_executable:
            status["available"] = True
            status["reason"] = "custom_executable_not_probed"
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
        task_id = f"task_{uuid4().hex[:12]}"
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
        task_result = AgentTaskResult(goal=request.goal, results=[result])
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
            },
        )
        if not task_result.interrupted:
            self._memory.record_task_result(
                goal=request.goal,
                result=_summarize_task_result(task_result),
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
        command = self._command()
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
            completed = self._run_process(command, prompt, execution_token=execution_token)
            if (
                not self.is_execution_cancelled(execution_token)
                and completed.return_code != 0
                and _looks_like_session_lock(completed.state.error)
            ):
                self._cli_session_id = str(uuid4())
                completed = self._run_process(
                    self._command(),
                    prompt,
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
        return ActionResult(
            tool=self._engine,
            ok=False,
            error=error_text,
            exit_code=completed.return_code,
            error_type=error_type,
            summary=summary,
        )

    def _run_process(
        self,
        command: list[str],
        prompt: str,
        *,
        execution_token: int,
    ) -> "CliProcessResult":
        state = CliRunState()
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
                command,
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

            payload = self._input_payload(prompt, command)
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
                        proc.stdin.write(self._permission_payload(answer, command))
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
        return CliProcessResult(
            return_code=proc.returncode if proc.returncode is not None else -1,
            state=state,
            permission_question=state.permission_question,
        )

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
                "engine": self._engine,
                "question_id": question.question_id,
                "text": question.text,
                "options": question.options,
                "options_raw": question.options_raw,
                "tool": question.tool,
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
                    {"engine": self._engine, "delta": _limit_cli_output(line, limit=4000)},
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
                {"engine": self._engine, "delta": _limit_cli_output(trimmed, limit=4000)},
            )
            return
        if not isinstance(message, dict):
            state.append_output(trimmed)
            self._events.publish(
                EventType.AGENT_CLI_OUTPUT_DELTA,
                {"engine": self._engine, "delta": _limit_cli_output(trimmed, limit=4000)},
            )
            return
        state.saw_json = True
        self._events.publish(EventType.AGENT_CLI_JSON, {"engine": self._engine, "message": message})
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
            self._events.publish(EventType.AGENT_CLI_OUTPUT_DELTA, {"engine": self._engine, "delta": text})

    def _command(self) -> list[str]:
        return [self._cli_executable] if self._cli_executable else []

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

    def _input_payload(self, prompt: str, command: list[str]) -> str:
        return prompt

    def _permission_payload(self, answer: str, command: list[str]) -> str:
        return answer.rstrip() + "\n"

    def _keep_stdin_open(self, command: list[str]) -> bool:
        return False


class ClaudeCodeBackend(ExternalCliBackendBase):
    def __init__(
        self,
        *,
        events: EventBus,
        memory: MemoryService,
        workspace_root: str | Path,
        timeout_seconds: float,
        cli_executable: str = "",
        cli_config: AgentCliConfig | None = None,
        permission_mode: str = "plan",
    ) -> None:
        super().__init__(
            engine=CLAUDE_CODE_ENGINE,
            events=events,
            memory=memory,
            workspace_root=workspace_root,
            timeout_seconds=timeout_seconds,
            cli_executable=cli_executable,
            cli_config=cli_config,
            permission_mode=permission_mode,
        )

    def _command(self) -> list[str]:
        command = [self._cli_executable or CLAUDE_CLI_ARGV_POLICY.default_executable]
        return _augment_claude_command(
            command,
            self._cli_config,
            self._claude_env_overrides(),
            permission_mode=self._permission_mode,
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

    def _input_payload(self, prompt: str, command: list[str]) -> str:
        if _uses_stream_json_input(command):
            message = {"type": "user", "message": {"role": "user", "content": prompt}}
            return json.dumps(message, ensure_ascii=False) + "\n"
        return prompt

    def _permission_payload(self, answer: str, command: list[str]) -> str:
        if _uses_stream_json_input(command):
            message = {"type": "user", "message": {"role": "user", "content": answer}}
            return json.dumps(message, ensure_ascii=False) + "\n"
        return answer.rstrip() + "\n"

    def _keep_stdin_open(self, command: list[str]) -> bool:
        return _uses_stream_json_input(command)

    def _handle_json_message(self, message: dict[str, Any], state: CliRunState) -> None:
        message_type = str(message.get("type") or "")
        if message_type == "assistant":
            question = _detect_cli_permission_question(message)
            if question is not None:
                state.permission_question = question
                return
            for text in _assistant_text_blocks(message):
                state.append_output(text)
                self._events.publish(EventType.AGENT_CLI_OUTPUT_DELTA, {"engine": self._engine, "delta": text})
            return
        if message_type == "system":
            question = _detect_cli_permission_question(message)
            if question is not None:
                state.permission_question = question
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
        timeout_seconds: float,
        cli_executable: str = "",
        cli_config: AgentCliConfig | None = None,
        permission_mode: str = "plan",
    ) -> None:
        super().__init__(
            engine=CODEX_CLI_ENGINE,
            events=events,
            memory=memory,
            workspace_root=workspace_root,
            timeout_seconds=timeout_seconds,
            cli_executable=cli_executable,
            cli_config=cli_config,
            permission_mode=permission_mode,
        )

    def _command(self) -> list[str]:
        command = [self._cli_executable or CODEX_CLI_ARGV_POLICY.default_executable]
        return _augment_codex_command(command, self._cli_config, permission_mode=self._permission_mode)

    def _process_env(self) -> dict[str, str]:
        env = super()._process_env()
        if self._cli_config.api_key:
            env["OPENAI_API_KEY"] = self._cli_config.api_key
        if self._cli_config.base_url:
            env["OPENAI_BASE_URL"] = self._cli_config.base_url
        return env

    def _handle_json_message(self, message: dict[str, Any], state: CliRunState) -> None:
        message_type = str(message.get("type") or message.get("event") or "")
        if _json_message_reports_error(message) or message_type in {"error", "failure", "failed"}:
            state.cli_reported_error = _message_error_text(message)
            return
        if message_type in {"agent_message", "assistant_message", "message", "delta", "output"}:
            for text in _generic_json_text(message):
                state.append_output(text)
                self._events.publish(EventType.AGENT_CLI_OUTPUT_DELTA, {"engine": self._engine, "delta": text})
            return
        if message_type in {"task_complete", "completed", "result", "done"}:
            state.saw_result = True
            result_text = _first_json_text(message, keys=("result", "summary", "message", "output", "text"))
            if result_text:
                state.set_result(result_text)
            return
        super()._handle_json_message(message, state)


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
    config: AgentCliConfig,
    env_overrides: dict[str, str],
    *,
    permission_mode: str,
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
    allowed_tools = _claude_allowed_tools(permission_mode)
    if allowed_tools:
        tool_list = ",".join(allowed_tools)
        _append_owned_option(augmented, policy, "--tools", tool_list)
        _append_owned_option(augmented, policy, "--allowedTools", tool_list)
    if env_overrides:
        _append_owned_option(
            augmented,
            policy,
            "--settings",
            json.dumps({"env": env_overrides}, ensure_ascii=False),
        )
    return augmented


def _augment_codex_command(command: list[str], config: AgentCliConfig, *, permission_mode: str = "plan") -> list[str]:
    policy = CODEX_CLI_ARGV_POLICY
    executable = _fixed_cli_executable(command, policy)
    if not executable:
        return []
    sandbox, approval = _codex_permission_options(permission_mode)
    augmented = [executable]
    if approval:
        _append_owned_option(augmented, policy, "--ask-for-approval", approval)
    augmented.append("exec")
    if sandbox:
        _append_owned_option(augmented, policy, "--sandbox", sandbox)
    if config.model:
        _append_owned_option(augmented, policy, "--model", config.model)
    if config.base_url:
        provider_id = "lumina_agent"
        for value in (
            f'model_provider="{provider_id}"',
            f'model_providers.{provider_id}.name="Lumina Agent"',
            f'model_providers.{provider_id}.base_url="{_toml_inline_string_value(config.base_url)}"',
            f'model_providers.{provider_id}.env_key="OPENAI_API_KEY"',
        ):
            _append_owned_option(augmented, policy, "-c", value)
    augmented.extend(policy.fixed_arguments[1:])
    return augmented


def _fixed_cli_argv(command: list[str], policy: _CliArgvPolicy) -> list[str]:
    executable = _fixed_cli_executable(command, policy)
    if not executable:
        return []
    return [executable, *policy.fixed_arguments]


def _fixed_cli_executable(command: list[str], policy: _CliArgvPolicy) -> str:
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
    if normalized in {"edit", "edits", "accept_edits", "acceptedits"}:
        return "accept_edits"
    return "plan"


def _claude_permission_mode(permission_mode: str) -> str:
    return "plan"


def _claude_allowed_tools(permission_mode: str) -> list[str]:
    return ["Read", "Grep", "Glob", "LS"]


def _codex_permission_options(permission_mode: str) -> tuple[str, str]:
    if permission_mode == "plan":
        return "read-only", "never"
    if permission_mode == "accept_edits":
        return "workspace-write", "on-request"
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


def _command_display(command: list[str]) -> str:
    return " ".join(_redact_command_display(command))


def _redact_command_display(command: list[str]) -> list[str]:
    redacted: list[str] = []
    redact_next = False
    for part in command:
        if redact_next:
            redacted.append(_redact_settings_argument(part))
            redact_next = False
            continue
        redacted_part = _redact_inline_secret(part)
        redacted.append(redacted_part)
        if part == "--settings":
            redact_next = True
    return redacted


def _redact_settings_argument(value: str) -> str:
    try:
        data = json.loads(value)
    except json.JSONDecodeError:
        return "[settings:redacted]"
    if isinstance(data, dict):
        env = data.get("env")
        if isinstance(env, dict):
            for key in list(env):
                if _is_secret_env_key(str(key)):
                    env[key] = "[redacted]"
    return json.dumps(data, ensure_ascii=False)


def _redact_inline_secret(value: str) -> str:
    markers = ("api_key=", "apikey=", "auth_token=", "token=", "key=")
    lower = value.lower()
    if any(marker in lower for marker in markers):
        return value.split("=", 1)[0] + "=[redacted]" if "=" in value else "[redacted]"
    return value


def _is_secret_env_key(key: str) -> bool:
    normalized = key.upper()
    return normalized.endswith("API_KEY") or normalized.endswith("AUTH_TOKEN") or normalized.endswith("_TOKEN")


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
        return CliPermissionQuestion(text=text, options=options, options_raw=raw_options)
    payload = message.get("message")
    if isinstance(payload, dict):
        if payload.get("type") == "tool_use":
            tool = str(payload.get("name") or "tool")
            return CliPermissionQuestion(
                text=f'是否允许使用 "{tool}" 工具？',
                options=["yes", "yes-always", "no"],
                options_raw=[
                    {"label": "允许", "value": "yes"},
                    {"label": "总是允许", "value": "yes-always"},
                    {"label": "拒绝", "value": "no"},
                ],
                tool=tool,
            )
        content = payload.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    tool = str(block.get("name") or "tool")
                    return CliPermissionQuestion(
                        text=f'是否允许使用 "{tool}" 工具？',
                        options=["yes", "yes-always", "no"],
                        options_raw=[
                            {"label": "允许", "value": "yes"},
                            {"label": "总是允许", "value": "yes-always"},
                            {"label": "拒绝", "value": "no"},
                        ],
                        tool=tool,
                    )
    return None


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


def _bounded_cli_part(value: str, *, used: int) -> tuple[str, int]:
    remaining = max(0, CLI_OUTPUT_LIMIT - used)
    kept = value[:remaining]
    return kept, len(value) - len(kept)


def _external_cli_prompt(request: AgentExecutionRequest, *, workspace_root: Path) -> str:
    lines = [
        "You are running inside Lumina Lite Agent mode.",
        f"Authorized workspace root: {workspace_root}",
        "Only inspect or modify files inside the authorized workspace.",
        "Return a concise summary of what you changed or why you could not complete the task.",
    ]
    if request.context_prompt.strip():
        lines.extend(["", "Lumina context:", request.context_prompt.strip()])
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
