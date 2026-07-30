from __future__ import annotations

import logging
import queue
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from lumina_lite.companion.agent_cli_protocol import CLI_LINE_TIMEOUT_SECONDS
from lumina_lite.companion.agent_models import CliPermissionQuestion, CliRunState
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.companion.workspace_policy import evaluate_tool_request
from lumina_lite.observability import current_observability_context

logger = logging.getLogger("lumina_lite.agent.permissions")


class CliPermissionCoordinator:
    """Owns permission-policy decisions and pending CLI question correlation."""

    def __init__(
        self,
        *,
        engine: str,
        events: EventBus,
        workspace_root: Path,
        allow_shell: bool,
        permission_mode: str,
    ) -> None:
        self._engine = engine
        self._events = events
        self._workspace_root = workspace_root
        self._allow_shell = allow_shell
        self._permission_mode = permission_mode
        self._lock = threading.Lock()
        self._answers: dict[str, queue.Queue[str]] = {}

    @property
    def mode(self) -> str:
        return self._permission_mode

    def answer(self, question_id: str, answer: str) -> bool:
        normalized_id = str(question_id or "").strip()
        normalized_answer = str(answer or "").strip()
        if not normalized_id or not normalized_answer:
            return False
        with self._lock:
            answer_queue = self._answers.get(normalized_id)
        if answer_queue is None:
            return False
        answer_queue.put(normalized_answer)
        return True

    def automatic_answer(self, question: CliPermissionQuestion) -> str | None:
        normalized_tool = question.tool.strip().lower().replace("_", "").replace("-", "")
        if not self._allow_shell and normalized_tool in {
            "bash",
            "powershell",
            "runcommand",
            "commandexecution",
            "shell",
            "terminal",
        }:
            question.tool_input["lumina_denial_reason"] = (
                "Agent shell execution is disabled."
            )
            return "no"
        if self._permission_mode == "auto" and normalized_tool in {
            "bash",
            "powershell",
            "runcommand",
            "commandexecution",
            "shell",
            "terminal",
        }:
            question.tool_input["lumina_denial_reason"] = (
                "命令执行不能在 Auto 模式下后台批准。"
            )
            return "no"
        decision = evaluate_tool_request(
            question.tool,
            question.tool_input,
            self._workspace_root,
        )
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

    def resolve_answer(
        self,
        *,
        question: CliPermissionQuestion,
        deadline: float,
        stdout_queue: "queue.Queue[tuple[str, str | None]]",
        stderr_queue: "queue.Queue[tuple[str, str | None]]",
        state: CliRunState,
        proc: subprocess.Popen,
        execution_cancelled: Callable[[], bool],
        drain_stream: Callable[["queue.Queue[tuple[str, str | None]]", CliRunState], None],
    ) -> str:
        automatic = self.automatic_answer(question)
        if automatic is not None:
            return automatic
        return self._wait_for_answer(
            question=question,
            deadline=deadline,
            stdout_queue=stdout_queue,
            stderr_queue=stderr_queue,
            state=state,
            proc=proc,
            execution_cancelled=execution_cancelled,
            drain_stream=drain_stream,
        )

    def _wait_for_answer(
        self,
        *,
        question: CliPermissionQuestion,
        deadline: float,
        stdout_queue: "queue.Queue[tuple[str, str | None]]",
        stderr_queue: "queue.Queue[tuple[str, str | None]]",
        state: CliRunState,
        proc: subprocess.Popen,
        execution_cancelled: Callable[[], bool],
        drain_stream: Callable[["queue.Queue[tuple[str, str | None]]", CliRunState], None],
    ) -> str:
        answer_queue: queue.Queue[str] = queue.Queue(maxsize=1)
        with self._lock:
            self._answers[question.question_id] = answer_queue
        self._events.publish(
            EventType.AGENT_CLI_PERMISSION_REQUIRED,
            {
                "task_id": current_observability_context().task_id,
                "engine": self._engine,
                "question_id": question.question_id,
                "text": question.text,
                "options": question.options,
                "options_raw": question.options_raw,
                "protocol": question.protocol,
                "tool": question.tool,
                "tool_input": question.tool_input,
                "detail": question.detail,
                "workspace_root": str(self._workspace_root),
            },
        )
        try:
            while time.monotonic() <= deadline:
                drain_stream(stdout_queue, state)
                drain_stream(stderr_queue, state)
                if execution_cancelled() or proc.poll() is not None:
                    return ""
                try:
                    return answer_queue.get(timeout=CLI_LINE_TIMEOUT_SECONDS)
                except queue.Empty:
                    continue
            return ""
        finally:
            with self._lock:
                self._answers.pop(question.question_id, None)
