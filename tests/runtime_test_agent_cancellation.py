from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

import lumina_lite.companion.action_executor as action_executor_module
import lumina_lite.companion.execution_lifecycle as execution_lifecycle_module
from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.companion.action_executor import ActionExecutor, ActionResult, AgentAction
from lumina_lite.companion.agent_models import AgentExecutionRequest
from lumina_lite.companion.agent_results import AgentArtifact, AgentTaskResult
from lumina_lite.companion.agent_runtime import AgentRuntimeService
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.companion.runtime_service_graph import RuntimeServiceGraph
from lumina_lite.config.models import (
    AgentSection,
    AiSection,
    AppConfig,
    AppSection,
    AudioSection,
    CliProviderConfig,
    CompanionSection,
    DesktopSection,
    MemorySection,
    ProvidersSection,
)
from lumina_lite.config.service import ConfigService
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry
from tests.runtime_test_support import (
    TurnEnvelopeLLMProvider,
    request_and_wait_for_runtime_shutdown,
)


def _memory(events: EventBus, root: Path) -> MemoryService:
    return MemoryService(
        store=MarkdownMemoryStore(root),
        event_bus=events,
        recent_turn_limit=20,
    )


def _task_decision_provider(goal: str, instructions: str) -> TurnEnvelopeLLMProvider:
    return TurnEnvelopeLLMProvider(
        {
            "route": "task",
            "task": {
                "goal": goal,
                "instructions": instructions,
                "relevant_context": [],
                "constraints": [],
                "expected_outputs": [],
                "missing_inputs": [],
            },
        },
        chat_reply="好，我去处理一下。",
    )


def _agent_runtime(
    tmp_path: Path,
    *,
    cli_id: str,
    allow_shell: bool,
) -> AgentRuntimeService:
    events = EventBus()
    return AgentRuntimeService(
        cli_id=cli_id,
        events=events,
        workspace_root=tmp_path / "workspace",
        state_root=tmp_path / "agent-state",
        allow_shell=allow_shell,
        command_timeout_seconds=10,
        permission_mode="accept_edits",
    )


def _override_test_cli_process(runtime: AgentRuntimeService, command: list[str]) -> None:
    runtime._backend._command = lambda: list(command)  # type: ignore[method-assign]
    if hasattr(runtime._backend, "_inspect_isolation"):
        runtime._backend._inspect_isolation = lambda _executable: {  # type: ignore[method-assign]
            "available": True,
            "reason_code": "",
            "detail": "",
        }


def test_action_executor_cancelled_command_token_cannot_spawn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executor = ActionExecutor(workspace_root=tmp_path, allow_shell=True)
    action = AgentAction("run_command", {"command": ["python", "-c", "print('ok')"]})
    token = executor.prepare_execution()
    executor.cancel()

    with monkeypatch.context() as scoped:
        scoped.setattr(
            action_executor_module.subprocess,
            "Popen",
            lambda *args, **kwargs: pytest.fail("cancelled execution spawned a process"),
        )
        cancelled = executor.execute(action, execution_token=token)

    assert cancelled.error_type == "interrupted"
    assert executor.execute(action).ok is True


def test_external_cancel_between_prepare_and_run_has_no_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = tmp_path / "success_cli.py"
    script.write_text(
        "import json, sys\nsys.stdin.read()\noutcome = {'status': 'completed', 'summary': 'ok', 'checks': []}\nprint(json.dumps({'type': 'result', 'subtype': 'success', 'result': json.dumps(outcome)}), flush=True)\n",
        encoding="utf-8",
    )
    runtime = _agent_runtime(
        tmp_path,
        cli_id="claude_code",
        allow_shell=False,
    )
    _override_test_cli_process(runtime, [sys.executable, str(script)])
    token = runtime.prepare_execution()
    runtime.cancel()

    with monkeypatch.context() as scoped:
        scoped.setattr(
            execution_lifecycle_module.subprocess,
            "Popen",
            lambda *args, **kwargs: pytest.fail("cancelled execution spawned a process"),
        )
        cancelled = runtime.run(
            AgentExecutionRequest(goal="cancel before run"),
            execution_token=token,
        )

    assert cancelled.interrupted is True
    assert not (tmp_path / "workspace").exists()
    (tmp_path / "workspace").mkdir()
    assert runtime.run(AgentExecutionRequest(goal="fresh run")).ok is True
    assert runtime.cancel() is False


def test_external_cancel_after_popen_terminates_and_next_run_starts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = tmp_path / "barrier_cli.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import sys",
                "import time",
                "prompt = sys.stdin.read()",
                "if 'Goal: fresh run' in prompt:",
                "    outcome = {'status': 'completed', 'summary': 'fresh ok', 'checks': []}",
                "    print(json.dumps({'type': 'result', 'subtype': 'success', 'result': json.dumps(outcome)}), flush=True)",
                "else:",
                "    time.sleep(30)",
            ]
        ),
        encoding="utf-8",
    )
    runtime = _agent_runtime(
        tmp_path,
        cli_id="claude_code",
        allow_shell=False,
    )
    (tmp_path / "workspace").mkdir()
    _override_test_cli_process(runtime, [sys.executable, str(script)])
    real_popen = subprocess.Popen
    spawned = threading.Event()

    def barrier_popen(*args: Any, **kwargs: Any) -> subprocess.Popen[str]:
        process = real_popen(*args, **kwargs)
        spawned.set()
        return process

    monkeypatch.setattr(execution_lifecycle_module.subprocess, "Popen", barrier_popen)
    results: list[AgentTaskResult] = []
    thread = threading.Thread(
        target=lambda: results.append(runtime.run(AgentExecutionRequest(goal="long run"))),
        daemon=True,
    )
    thread.start()
    try:
        assert spawned.wait(timeout=5), "CLI process did not reach the Popen barrier"
        assert runtime.cancel() is True
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert results and results[0].interrupted is True

        fresh = runtime.run(AgentExecutionRequest(goal="fresh run"))
        assert fresh.ok is True
        assert "fresh ok" in fresh.results[0].output
    finally:
        runtime.cancel()
        thread.join(timeout=2)


def test_background_agent_cancel_between_prepare_and_run_keeps_ack_without_completion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="agent", cli_id="codex_cli", workspace_root=workspace, permission_mode="accept_edits"),
    )
    events = EventBus()
    seen: list[EventType] = []
    turn_statuses: list[str] = []
    task_statuses: list[str] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type == EventType.TURN_STATUS:
            turn_statuses.append(str(event.payload.get("message") or ""))
        if event.type == EventType.AGENT_TASK_STATUS_CHANGED:
            task_statuses.append(str(event.payload.get("status") or ""))

    events.subscribe(capture)
    providers = ProviderRegistry(config)
    providers.llm = _task_decision_provider("写入 cancelled.txt", "创建 cancelled.txt，内容为 no。")
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=_memory(events, config.memory.path),
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )
    prepared = threading.Event()
    release = threading.Event()
    original_prepare = runtime._services.agent_runtime.prepare_execution

    def barrier_prepare() -> int:
        token = original_prepare()
        prepared.set()
        assert release.wait(timeout=5), "test did not release prepared Agent execution"
        return token

    monkeypatch.setattr(runtime._services.agent_runtime, "prepare_execution", barrier_prepare)
    try:
        runtime.submit_user_text("/write cancelled.txt:no")
        assert prepared.wait(timeout=5), "turn did not reach Agent prepare barrier"
        assert runtime.cancel_agent_task()
        release.set()
        assert runtime.wait_for_agent_tasks(timeout=5)

        assert not (workspace / "cancelled.txt").exists()
        assert EventType.ASSISTANT_MESSAGE_FINISHED in seen
        assert EventType.AGENT_TASK_FINISHED not in seen
        assert "cancelled" in task_statuses
        assert runtime.recent_history()[-1]["assistant_message"] == "好，我去处理，完成后告诉你。"
    finally:
        release.set()
        request_and_wait_for_runtime_shutdown(runtime)


def test_chat_interrupt_does_not_cancel_background_result_after_agent_return(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="Tester"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(mode="agent", cli_id="codex_cli", workspace_root=workspace, permission_mode="accept_edits"),
    )
    events = EventBus()
    seen: list[EventType] = []
    finished_phases: list[str] = []
    turn_statuses: list[str] = []

    def capture(event) -> None:
        seen.append(event.type)
        if event.type == EventType.ASSISTANT_MESSAGE_FINISHED:
            finished_phases.append(str(event.payload.get("phase") or ""))
        if event.type == EventType.TURN_STATUS:
            turn_statuses.append(str(event.payload.get("message") or ""))

    events.subscribe(capture)
    providers = ProviderRegistry(config)
    providers.llm = _task_decision_provider(
        "写入 action-finished.txt",
        "创建 action-finished.txt，内容为 yes。",
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=_memory(events, config.memory.path),
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )

    def interrupt_after_run(
        request: AgentExecutionRequest,
        *,
        execution_token: int | None = None,
    ) -> AgentTaskResult:
        del execution_token
        target = workspace / "action-finished.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("yes", encoding="utf-8")
        result = AgentTaskResult(
            goal=request.goal,
            results=[ActionResult(tool="lumina_cli", ok=True, output="done")],
            artifacts=(
                AgentArtifact(
                    path=str(target),
                    relative_path=target.name,
                    change="created",
                ),
            ),
        )
        events.publish(
            EventType.AGENT_TASK_FINISHED,
            {"goal": request.goal, "ok": True, "status": "completed"},
        )
        runtime.interrupt()
        return result

    monkeypatch.setattr(runtime._services.agent_runtime, "run", interrupt_after_run)
    try:
        runtime.submit_user_text("/write action-finished.txt:yes")
        assert runtime.wait_for_agent_tasks(timeout=5)

        assert (workspace / "action-finished.txt").read_text(encoding="utf-8") == "yes"
        assert EventType.AGENT_TASK_FINISHED in seen
        assert finished_phases == ["task_ack", "task_result"]
        assert runtime.recent_history()[-1]["assistant_message"].startswith("任务处理好了。")
    finally:
        request_and_wait_for_runtime_shutdown(runtime)
