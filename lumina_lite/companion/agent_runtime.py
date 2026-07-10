from __future__ import annotations

import json
import os
import queue
import shutil
import shlex
import subprocess
import threading
import time
from uuid import uuid4
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from lumina_lite.companion.action_executor import ActionResult, AgentAction, ActionExecutor
from lumina_lite.companion.agent_task_service import AgentTaskResult, AgentTaskService, _summarize_task_result
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.tool_registry import ToolRegistry
from lumina_lite.config.models import AgentCliConfig
from lumina_lite.memory.memory_service import MemoryService


LOCAL_TOOLS_ENGINE = "local_tools"
CLAUDE_CODE_ENGINE = "claude_code"
CODEX_CLI_ENGINE = "codex_cli"
SUPPORTED_AGENT_ENGINES = {LOCAL_TOOLS_ENGINE, CLAUDE_CODE_ENGINE, CODEX_CLI_ENGINE}
CLI_OUTPUT_LIMIT = 30_000
CLI_LINE_TIMEOUT_SECONDS = 0.1


def default_agent_cli_command(engine: str) -> str:
    normalized = normalize_agent_engine(engine)
    if normalized == CLAUDE_CODE_ENGINE:
        return "claude --output-format stream-json --input-format stream-json --print"
    if normalized == CODEX_CLI_ENGINE:
        return "codex exec -"
    return ""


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

    @property
    def output(self) -> str:
        parts = [part for part in (self.result_text.strip(), "\n".join(self.output_parts).strip()) if part]
        return _limit_cli_output("\n".join(parts))

    @property
    def error(self) -> str:
        parts = [part for part in (self.cli_reported_error.strip(), "\n".join(self.error_parts).strip()) if part]
        return _limit_cli_output("\n".join(parts))


class AgentBackend(Protocol):
    @property
    def engine(self) -> str:
        ...

    @property
    def workspace_root(self) -> Path:
        ...

    def available_tools(self) -> list[str]:
        ...

    def run(self, request: AgentExecutionRequest) -> AgentTaskResult:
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
        cli_command: str = "",
        cli_config: AgentCliConfig | None = None,
        permission_mode: str = "default",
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
            cli_command=cli_command,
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

    def run(self, request: AgentExecutionRequest) -> AgentTaskResult:
        return self._backend.run(request)

    def run_actions(self, *, goal: str, actions: list[AgentAction]) -> AgentTaskResult:
        return self.run(AgentExecutionRequest(goal=goal.strip(), actions=actions))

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
    cli_command: str = "",
    cli_config: AgentCliConfig | None = None,
    permission_mode: str = "default",
) -> AgentBackend:
    normalized = normalize_agent_engine(engine)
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
            cli_command=cli_command,
            cli_config=cli_config,
            permission_mode=permission_mode,
        )
    return CodexCliBackend(
        events=events,
        memory=memory,
        workspace_root=workspace_root,
        timeout_seconds=command_timeout_seconds,
        cli_command=cli_command,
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

    def run(self, request: AgentExecutionRequest) -> AgentTaskResult:
        return self._tasks.run_actions(goal=request.goal.strip(), actions=request.actions or [])

    def answer_permission(self, question_id: str, answer: str) -> bool:
        return False

    def cancel(self) -> bool:
        return False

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
        cli_command: str = "",
        cli_config: AgentCliConfig | None = None,
        permission_mode: str = "default",
    ) -> None:
        self._engine = engine
        self._events = events
        self._memory = memory
        self._workspace_root = Path(workspace_root).resolve()
        self._timeout_seconds = timeout_seconds
        self._cli_command = cli_command.strip()
        self._cli_config = cli_config or AgentCliConfig()
        self._permission_mode = _normalize_permission_mode(permission_mode)
        self._cli_session_id = f"lumina_{uuid4().hex[:12]}"
        self._permission_lock = threading.Lock()
        self._permission_answers: dict[str, queue.Queue[str]] = {}
        self._process_lock = threading.Lock()
        self._active_process: subprocess.Popen | None = None
        self._cancel_requested = threading.Event()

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

    def cancel(self) -> bool:
        self._cancel_requested.set()
        with self._process_lock:
            proc = self._active_process
        if proc is None or proc.poll() is not None:
            return False
        _terminate_process(proc)
        return True

    def capability_status(self) -> dict[str, object]:
        command = self._command()
        command_text = _command_display(command)
        status: dict[str, object] = {
            "engine": self._engine,
            "available": False,
            "reason": "",
            "command": command_text,
            "command_source": "custom" if self._cli_command else "default",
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
        if self._cli_command:
            status["available"] = True
            status["reason"] = "custom_command_not_probed"
            return status
        probe = self._probe_command(resolved)
        status.update(probe)
        return status

    def run(self, request: AgentExecutionRequest) -> AgentTaskResult:
        summary = self._summary()
        task_id = f"task_{uuid4().hex[:12]}"
        self._events.publish(
            "agent_task_started",
            {"task_id": task_id, "goal": request.goal, "step_count": 1, "status": "running"},
        )
        self._events.publish("agent_task_plan_created", self._plan_payload(request, summary, task_id))
        self._events.publish(
            "agent_step_started",
            {
                "task_id": task_id,
                "goal": request.goal,
                "index": 1,
                "tool": self._engine,
                "risk": "medium",
                "summary": summary,
            },
        )
        result = self._run_cli(request)
        self._events.publish(
            "agent_step_finished",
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
            "agent_task_finished",
            {
                "task_id": task_id,
                "goal": request.goal,
                "ok": task_result.ok,
                "status": "completed" if task_result.ok else "failed",
                "completed_steps": 1 if task_result.ok else 0,
                "failed_steps": 0 if task_result.ok else 1,
            },
        )
        self._memory.record_task_result(goal=request.goal, result=_summarize_task_result(task_result))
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

    def _run_cli(self, request: AgentExecutionRequest) -> ActionResult:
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
        self._workspace_root.mkdir(parents=True, exist_ok=True)
        prompt = _external_cli_prompt(request, workspace_root=self._workspace_root)
        try:
            completed = self._run_process(command, prompt)
            if completed.return_code != 0 and _looks_like_session_lock(completed.state.error):
                self._cli_session_id = f"lumina_{uuid4().hex[:12]}"
                completed = self._run_process(self._command(), prompt)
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

    def _run_process(self, command: list[str], prompt: str) -> "CliProcessResult":
        state = CliRunState()
        self._cancel_requested.clear()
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
        )
        with self._process_lock:
            self._active_process = proc
        stdout_queue: queue.Queue[tuple[str, str | None]] = queue.Queue()
        stderr_queue: queue.Queue[tuple[str, str | None]] = queue.Queue()
        stdout_thread = _start_stream_reader(proc.stdout, stdout_queue, "stdout")
        stderr_thread = _start_stream_reader(proc.stderr, stderr_queue, "stderr")
        stdin_open = True
        payload = self._input_payload(prompt, command)
        if proc.stdin is not None:
            try:
                proc.stdin.write(payload)
                proc.stdin.flush()
            except OSError as exc:
                _terminate_process(proc)
                raise exc
            if not self._keep_stdin_open(command):
                _safe_close_stdin(proc)
                stdin_open = False
        deadline = time.monotonic() + self._timeout_seconds
        try:
            while True:
                self._drain_stream_queue(stdout_queue, state)
                self._drain_stream_queue(stderr_queue, state)
                if self._cancel_requested.is_set():
                    _terminate_process(proc)
                    state.cancelled = True
                    state.cli_reported_error = f"{self._engine} was interrupted."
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
                    )
                    if self._cancel_requested.is_set():
                        _terminate_process(proc)
                        state.cancelled = True
                        state.cli_reported_error = f"{self._engine} was interrupted."
                        break
                    if not answer:
                        _terminate_process(proc)
                        state.permission_timeout = True
                        state.cli_reported_error = f"Permission answer timed out: {question.text}"
                        break
                    if proc.stdin is None or proc.stdin.closed:
                        _terminate_process(proc)
                        state.cli_reported_error = f"CLI stdin closed before permission answer: {question.text}"
                        break
                    proc.stdin.write(self._permission_payload(answer, command))
                    proc.stdin.flush()
                    continue
                if state.saw_result and stdin_open and proc.stdin is not None:
                    _safe_close_stdin(proc)
                    stdin_open = False
                if proc.poll() is not None:
                    break
                if time.monotonic() > deadline:
                    _terminate_process(proc)
                    raise subprocess.TimeoutExpired(command, self._timeout_seconds)
                time.sleep(CLI_LINE_TIMEOUT_SECONDS)
            stdout_thread.join(timeout=1)
            stderr_thread.join(timeout=1)
            self._drain_stream_queue(stdout_queue, state)
            self._drain_stream_queue(stderr_queue, state)
            return CliProcessResult(
                return_code=proc.returncode if proc.returncode is not None else -1,
                state=state,
                permission_question=state.permission_question,
            )
        finally:
            with self._process_lock:
                if self._active_process is proc:
                    self._active_process = None

    def _wait_for_permission_answer(
        self,
        *,
        question: CliPermissionQuestion,
        deadline: float,
        stdout_queue: "queue.Queue[tuple[str, str | None]]",
        stderr_queue: "queue.Queue[tuple[str, str | None]]",
        state: CliRunState,
        proc: subprocess.Popen,
    ) -> str:
        answer_queue: queue.Queue[str] = queue.Queue(maxsize=1)
        with self._permission_lock:
            self._permission_answers[question.question_id] = answer_queue
        self._events.publish(
            "agent_cli_permission_required",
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
                if self._cancel_requested.is_set() or proc.poll() is not None:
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
                state.error_parts.append(line)
                self._events.publish("agent_cli_error_delta", {"engine": self._engine, "delta": line})
                continue
            self._handle_stdout_line(line, state)

    def _handle_stdout_line(self, line: str, state: CliRunState) -> None:
        trimmed = line.strip()
        if not trimmed:
            return
        try:
            message = json.loads(trimmed)
        except json.JSONDecodeError:
            state.output_parts.append(trimmed)
            self._events.publish("agent_cli_output_delta", {"engine": self._engine, "delta": trimmed})
            return
        if not isinstance(message, dict):
            state.output_parts.append(trimmed)
            self._events.publish("agent_cli_output_delta", {"engine": self._engine, "delta": trimmed})
            return
        state.saw_json = True
        self._events.publish("agent_cli_json", {"engine": self._engine, "message": message})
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
            state.output_parts.append(text)
            self._events.publish("agent_cli_output_delta", {"engine": self._engine, "delta": text})

    def _command(self) -> list[str]:
        if self._cli_command:
            try:
                return shlex.split(self._cli_command)
            except ValueError:
                return []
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
        cli_command: str = "",
        cli_config: AgentCliConfig | None = None,
        permission_mode: str = "default",
    ) -> None:
        super().__init__(
            engine=CLAUDE_CODE_ENGINE,
            events=events,
            memory=memory,
            workspace_root=workspace_root,
            timeout_seconds=timeout_seconds,
            cli_command=cli_command,
            cli_config=cli_config,
            permission_mode=permission_mode,
        )

    def _command(self) -> list[str]:
        if self._cli_command:
            try:
                command = shlex.split(self._cli_command)
            except ValueError:
                return []
        else:
            command = shlex.split(default_agent_cli_command(CLAUDE_CODE_ENGINE))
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
                state.output_parts.append(text)
                self._events.publish("agent_cli_output_delta", {"engine": self._engine, "delta": text})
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
                    state.result_text = result_text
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
        cli_command: str = "",
        cli_config: AgentCliConfig | None = None,
        permission_mode: str = "default",
    ) -> None:
        super().__init__(
            engine=CODEX_CLI_ENGINE,
            events=events,
            memory=memory,
            workspace_root=workspace_root,
            timeout_seconds=timeout_seconds,
            cli_command=cli_command,
            cli_config=cli_config,
            permission_mode=permission_mode,
        )

    def _command(self) -> list[str]:
        if self._cli_command:
            try:
                command = shlex.split(self._cli_command)
            except ValueError:
                return []
        else:
            command = shlex.split(default_agent_cli_command(CODEX_CLI_ENGINE))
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
                state.output_parts.append(text)
                self._events.publish("agent_cli_output_delta", {"engine": self._engine, "delta": text})
            return
        if message_type in {"task_complete", "completed", "result", "done"}:
            state.saw_result = True
            result_text = _first_json_text(message, keys=("result", "summary", "message", "output", "text"))
            if result_text:
                state.result_text = result_text
            return
        super()._handle_json_message(message, state)


@dataclass(frozen=True)
class CliProcessResult:
    return_code: int
    state: CliRunState
    permission_question: CliPermissionQuestion | None = None


def _start_stream_reader(
    stream,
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


def _terminate_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2)


def _augment_claude_command(
    command: list[str],
    config: AgentCliConfig,
    env_overrides: dict[str, str],
    *,
    permission_mode: str,
    session_id: str,
) -> list[str]:
    augmented = list(command)
    if session_id and not _has_cli_option(augmented, "--session-id"):
        augmented.extend(["--session-id", session_id])
    if config.model and not _has_cli_option(augmented, "--model"):
        augmented.extend(["--model", config.model])
    if config.effort_level and not _has_cli_option(augmented, "--effort"):
        augmented.extend(["--effort", config.effort_level])
    claude_permission = _claude_permission_mode(permission_mode)
    if claude_permission and not _has_cli_option(augmented, "--permission-mode"):
        augmented.extend(["--permission-mode", claude_permission])
    allowed_tools = _claude_allowed_tools(permission_mode)
    if allowed_tools and not _has_cli_option(augmented, "--allowedTools", "--allowed-tools"):
        augmented.extend(["--allowedTools", ",".join(allowed_tools)])
    if env_overrides and not _has_cli_option(augmented, "--settings"):
        augmented.extend(["--settings", json.dumps({"env": env_overrides}, ensure_ascii=False)])
    return augmented


def _augment_codex_command(command: list[str], config: AgentCliConfig, *, permission_mode: str = "default") -> list[str]:
    augmented = list(command)
    additions: list[str] = []
    if config.model and not _has_cli_option(augmented, "--model", "-m"):
        additions.extend(["--model", config.model])
    sandbox, approval = _codex_permission_options(permission_mode)
    if sandbox and not _has_cli_option(augmented, "--sandbox", "-s"):
        additions.extend(["--sandbox", sandbox])
    if approval and not _has_cli_option(augmented, "--ask-for-approval", "-a"):
        additions.extend(["--ask-for-approval", approval])
    if config.base_url and not _has_codex_provider_override(augmented):
        provider_id = "lumina_agent"
        additions.extend(
            [
                "-c",
                f'model_provider="{provider_id}"',
                "-c",
                f'model_providers.{provider_id}.name="Lumina Agent"',
                "-c",
                f'model_providers.{provider_id}.base_url="{_toml_inline_string_value(config.base_url)}"',
                "-c",
                f'model_providers.{provider_id}.env_key="OPENAI_API_KEY"',
            ]
        )
    insert_at = _codex_option_insert_index(augmented)
    return augmented[:insert_at] + additions + augmented[insert_at:]


def _normalize_permission_mode(value: str) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_")
    if normalized in {"plan", "readonly", "read_only"}:
        return "plan"
    if normalized in {"edit", "edits", "accept_edits", "acceptedits"}:
        return "accept_edits"
    if normalized in {"auto", "bypass", "autonomous"}:
        return "bypass"
    return "default"


def _claude_permission_mode(permission_mode: str) -> str:
    return {"plan": "plan", "accept_edits": "acceptEdits", "bypass": "bypassPermissions"}.get(permission_mode, "")


def _claude_allowed_tools(permission_mode: str) -> list[str]:
    if permission_mode == "plan":
        return ["Read", "Grep", "Glob", "LS"]
    if permission_mode == "accept_edits":
        return ["Read", "Grep", "Glob", "LS", "Write", "Edit", "MultiEdit"]
    return []


def _codex_permission_options(permission_mode: str) -> tuple[str, str]:
    if permission_mode == "plan":
        return "read-only", "never"
    if permission_mode == "accept_edits":
        return "workspace-write", "on-request"
    if permission_mode == "bypass":
        return "danger-full-access", "never"
    return "", ""


def _codex_option_insert_index(command: list[str]) -> int:
    if len(command) >= 3 and command[0].lower().endswith("codex") and command[1] == "exec":
        last = command[-1]
        if last == "-" or not last.startswith("-"):
            return len(command) - 1
    return len(command)


def _has_cli_option(command: list[str], *names: str) -> bool:
    prefixes = tuple(f"{name}=" for name in names)
    return any(part in names or part.startswith(prefixes) for part in command)


def _has_codex_provider_override(command: list[str]) -> bool:
    return any("model_provider" in part or "model_providers." in part for part in command)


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
