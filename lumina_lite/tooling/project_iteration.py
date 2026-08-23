from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lumina_lite.atomic_io import atomic_write_json, atomic_write_text
from lumina_lite.companion.action_executor import ActionExecutor, ActionResult, AgentAction
from lumina_lite.companion.agent_results import AgentTaskResult
from lumina_lite.tooling.collections import dedupe_strings
from lumina_lite.tooling.iteration_controller import (
    build_active_task,
    build_iteration_status,
    load_next_task,
    verify_iteration_artifact_chain,
    write_active_task_artifact,
    write_artifact_chain_report,
    write_iteration_status_report,
    write_stabilization_report,
)
from lumina_lite.tooling.json_artifacts import json_digest
from lumina_lite.tooling.quality_gate import QUALITY_STEPS, quality_step_command
from lumina_lite.tooling.repository_state import (
    ITERATION_SCHEMA_VERSION,
    capture_repository_state,
)

RUNTIME_TEST_TIMEOUT_SECONDS = 600


@dataclass(frozen=True)
class IterationCheck:
    name: str
    action: AgentAction


@dataclass(frozen=True)
class ProjectIterationResult:
    goal: str
    checks: list[IterationCheck]
    task_result: AgentTaskResult

    @property
    def ok(self) -> bool:
        return self.task_result.ok

    @property
    def results(self) -> list[ActionResult]:
        return self.task_result.results

    def steps(self) -> list[tuple[IterationCheck, ActionResult]]:
        steps: list[tuple[IterationCheck, ActionResult]] = []
        for index, check in enumerate(self.checks):
            if index < len(self.results):
                steps.append((check, self.results[index]))
            else:
                steps.append(
                    (
                        check,
                        ActionResult(
                            tool=check.action.tool,
                            ok=False,
                            error="Skipped because an earlier iteration check failed.",
                        ),
                    )
                )
        return steps


class ProjectIterationService:
    """Run product-owned verification commands without entering the user Agent lifecycle."""

    def __init__(
        self,
        *,
        workspace_root: str | Path,
        command_timeout_seconds: float,
    ) -> None:
        self._executor = ActionExecutor(
            workspace_root=workspace_root,
            allow_shell=True,
            default_timeout_seconds=command_timeout_seconds,
        )

    def run_checks(self, checks: list[IterationCheck] | None = None) -> ProjectIterationResult:
        selected = checks or default_lite_checks()
        goal = "Run Lumina Lite automated iteration checks"
        results: list[ActionResult] = []
        for check in selected:
            result = self._executor.execute(check.action)
            results.append(result)
            if not result.ok:
                break
        return ProjectIterationResult(
            goal=goal,
            checks=selected,
            task_result=AgentTaskResult(goal=goal, results=results),
        )


def default_lite_checks() -> list[IterationCheck]:
    old_multimodal_pattern = "|".join(
        [
            rf"\b{'vis' + 'ion'}\b",
            rf"\b{'Vis' + 'ion'}\b",
            rf"\b{'embed' + 'ding'}\b",
            rf"\b{'enable_' + 'embed' + 'ding'}\b",
            rf"\b{'Vis' + 'ionProvider'}\b",
            rf"\b{'None' + 'Vis' + 'ionProvider'}\b",
        ]
    )
    misleading_docs_pattern = "|".join(
        [
            "本阶段不删除旧 Electron",
            "可选 STT/TTS/" + "Vis" + "ion",
            "STT、TTS、" + "Vis" + "ion",
            "enable_" + "embed" + "ding_index",
            "vis" + 'ion = "none"',
        ]
    )
    return [
        IterationCheck(
            name="worktree_status",
            action=AgentAction(
                "run_command",
                {
                    "command": ["git", "status", "--short"],
                    "timeout_seconds": 30,
                },
            ),
        ),
        *(
            IterationCheck(
                name=step,
                action=AgentAction(
                    "run_command",
                    {
                        "command": quality_step_command(
                            step,
                            python_executable=sys.executable,
                        ),
                        "timeout_seconds": 120,
                    },
                ),
            )
            for step in QUALITY_STEPS
        ),
        IterationCheck(
            name="runtime_tests",
            action=AgentAction(
                "run_command",
                {
                    "command": [
                        sys.executable,
                        "-m",
                        "pytest",
                        "tests/test_lumina_lite_runtime.py",
                        "-q",
                    ],
                    "timeout_seconds": RUNTIME_TEST_TIMEOUT_SECONDS,
                },
            ),
        ),
        IterationCheck(
            name="desktop_smoke",
            action=AgentAction(
                "run_command",
                {
                    "command": [sys.executable, "-m", "lumina_lite.smoke"],
                    "timeout_seconds": 30,
                },
            ),
        ),
        IterationCheck(
            name="no_old_multimodal_runtime",
            action=AgentAction(
                "run_command",
                {
                    "command": [
                        "rg",
                        "-n",
                        old_multimodal_pattern,
                        "lumina_lite",
                        "tests",
                        "config/lumina-lite.example.toml",
                    ],
                    "timeout_seconds": 30,
                    "success_exit_codes": [1],
                },
            ),
        ),
        IterationCheck(
            name="documentation_boundaries",
            action=AgentAction(
                "run_command",
                {
                    "command": [
                        "rg",
                        "-n",
                        misleading_docs_pattern,
                        "AGENTS.md",
                        "README.md",
                        "docs/companion-runtime-refactor.md",
                    ],
                    "timeout_seconds": 30,
                    "success_exit_codes": [1],
                },
            ),
        ),
    ]


def iteration_result_to_dict(result: ProjectIterationResult) -> dict[str, Any]:
    data = {
        "goal": result.goal,
        "ok": result.ok,
        "checks": [
            {
                "name": check.name,
                "tool": action_result.tool,
                "ok": action_result.ok,
                "exit_code": action_result.exit_code,
                "output": action_result.output,
                "error": action_result.error,
                "command": check.action.arguments.get("command"),
                "skipped": is_skipped_action_result(action_result),
            }
            for check, action_result in result.steps()
        ],
    }
    data["diagnosis"] = diagnose_iteration_result(data)
    return data


def action_result_status(result: ActionResult) -> str:
    if is_skipped_action_result(result):
        return "skipped"
    return "ok" if result.ok else "failed"


def is_skipped_action_result(result: ActionResult) -> bool:
    return (
        result.exit_code is None
        and not result.output
        and result.error == "Skipped because an earlier iteration check failed."
    )


def diagnose_iteration_result(data: dict[str, Any]) -> dict[str, Any]:
    checks = data.get("checks", [])
    failed = [check for check in checks if not check.get("ok") and not check.get("skipped")]
    skipped = [check for check in checks if check.get("skipped")]
    worktree = next((check for check in checks if check.get("name") == "worktree_status"), None)
    dirty_files = _parse_dirty_files(str((worktree or {}).get("output") or ""))

    next_actions: list[str] = []
    if dirty_files:
        next_actions.append(
            f"Review current worktree changes before the next iteration ({len(dirty_files)} changed paths)."
        )

    for check in failed:
        next_actions.extend(_next_actions_for_failed_check(check))

    if not failed and dirty_files:
        next_actions.append("Stabilize the current worktree before starting a new implementation scope.")
    elif not failed:
        next_actions.append("Proceed to the next scoped implementation task.")

    return {
        "status": "ok" if not failed else "failed",
        "failed_checks": [str(check.get("name") or "") for check in failed],
        "skipped_checks": [str(check.get("name") or "") for check in skipped],
        "dirty_paths": dirty_files,
        "next_actions": dedupe_strings(next_actions),
    }


def write_iteration_reports(
    result: ProjectIterationResult,
    *,
    output_dir: str | Path,
    base_dir: str | Path | None = None,
) -> tuple[Path, Path]:
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    data = iteration_result_to_dict(result)
    data["created_at"] = datetime.now(timezone.utc).isoformat()
    data["schema_version"] = ITERATION_SCHEMA_VERSION
    data["repository_state"] = capture_repository_state(base_dir or Path.cwd())

    json_path = target_dir / "latest.json"
    markdown_path = target_dir / "latest.md"
    atomic_write_json(json_path, data)
    atomic_write_text(markdown_path, _format_markdown_report(data))
    return json_path, markdown_path


def write_project_iteration_artifacts(
    result: ProjectIterationResult,
    *,
    output_dir: str | Path,
    base_dir: str | Path | None = None,
) -> dict[str, Any]:
    base = Path(base_dir) if base_dir is not None else Path.cwd()
    json_path, markdown_path = write_iteration_reports(
        result,
        output_dir=output_dir,
        base_dir=base,
    )
    report_data = load_next_task(json_path)
    next_task_json, next_task_markdown = write_next_task(
        report_data,
        output_dir=output_dir,
        source_report=json_path,
    )
    next_task = load_next_task(next_task_json)
    active_task = build_active_task(next_task, source_task=next_task_json)
    active_task_json, active_task_markdown = write_active_task_artifact(
        active_task,
        output_dir=output_dir,
    )
    stabilization_json, stabilization_markdown = write_stabilization_report(
        active_task,
        output_dir=output_dir,
    )
    artifact_chain = verify_iteration_artifact_chain(output_dir=output_dir, base_dir=base)
    artifact_chain_json, artifact_chain_markdown = write_artifact_chain_report(
        artifact_chain,
        output_dir=output_dir,
    )
    iteration_status = build_iteration_status(output_dir=output_dir, base_dir=base)
    iteration_status_json, iteration_status_markdown = write_iteration_status_report(
        iteration_status,
        output_dir=output_dir,
    )
    return {
        "json_report": json_path,
        "markdown_report": markdown_path,
        "next_task_json": next_task_json,
        "next_task_markdown": next_task_markdown,
        "active_task_json": active_task_json,
        "active_task_markdown": active_task_markdown,
        "stabilization_report_json": stabilization_json,
        "stabilization_report_markdown": stabilization_markdown,
        "artifact_chain_json": artifact_chain_json,
        "artifact_chain_markdown": artifact_chain_markdown,
        "iteration_status_json": iteration_status_json,
        "iteration_status_markdown": iteration_status_markdown,
        "iteration_status": iteration_status,
        "artifact_chain": artifact_chain,
    }


def write_next_task(
    report_data: dict[str, Any],
    *,
    output_dir: str | Path,
    source_report: str | Path | None = None,
) -> tuple[Path, Path]:
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    task = build_next_task(report_data, source_report=source_report or target_dir / "latest.json")
    return write_next_task_artifact(task, output_dir=target_dir)


def write_next_task_artifact(
    task: dict[str, Any],
    *,
    output_dir: str | Path,
) -> tuple[Path, Path]:
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    json_path = target_dir / "next_task.json"
    markdown_path = target_dir / "next_task.md"
    atomic_write_json(json_path, task)
    atomic_write_text(markdown_path, _format_next_task_markdown(task))
    return json_path, markdown_path


def build_next_task(
    report_data: dict[str, Any],
    *,
    source_report: str | Path = "outputs/iteration_checks/latest.json",
) -> dict[str, Any]:
    diagnosis = report_data.get("diagnosis") or diagnose_iteration_result(report_data)
    failed_checks = [str(item) for item in diagnosis.get("failed_checks") or []]
    next_actions = [str(item) for item in diagnosis.get("next_actions") or []]
    dirty_paths = [str(item) for item in diagnosis.get("dirty_paths") or []]
    checks = report_data.get("checks") or []
    failed = [check for check in checks if not check.get("ok") and not check.get("skipped")]

    if failed_checks:
        title = "Fix failing Lumina Lite iteration checks"
        objective = "Make `npm run iterate` pass again without weakening the checks."
        steps = _repair_steps_for_failed_checks(failed)
    elif dirty_paths:
        title = "Stabilize current Lumina Lite worktree"
        objective = (
            "Review, verify, and document the current dirty worktree before starting a new implementation scope."
        )
        steps = [
            "Review the current worktree snapshot and avoid overwriting unrelated changes.",
            "Group dirty paths by architecture boundary and confirm each change serves the Lite Agent companion target.",
            "Remove accidental or obsolete leftovers before broadening scope.",
            "Read `outputs/iteration_checks/active_task.md` and `outputs/iteration_checks/stabilization_report.md` before changing scope.",
            "Run `npm run iterate` again after stabilization and use the generated report as evidence.",
        ]
    else:
        title = "Continue the next scoped Lumina Lite iteration"
        objective = (
            "Choose the next small implementation task that moves Lumina Lite toward the Agent companion target."
        )
        steps = [
            "Review the current worktree snapshot and avoid overwriting unrelated changes.",
            "Pick one scoped task from the current project direction.",
            "Implement through the existing CompanionRuntime, Agent, memory, provider, or desktop boundaries.",
            "Run `npm run iterate` and use the generated report as evidence.",
        ]

    return {
        "schema_version": ITERATION_SCHEMA_VERSION,
        "repository_state": report_data.get("repository_state") or {},
        "title": title,
        "objective": objective,
        "source_report": str(source_report),
        "source_report_created_at": str(report_data.get("created_at") or ""),
        "source_report_digest": json_digest(report_data),
        "status": "ready",
        "failed_checks": failed_checks,
        "dirty_paths": dirty_paths,
        "evidence": _task_evidence(checks or failed),
        "suggested_steps": dedupe_strings(steps + next_actions),
        "verification_commands": [
            "npm run lint",
            "npm test",
            "npm run iterate",
        ],
    }


def _format_markdown_report(data: dict[str, Any]) -> str:
    repository_state = data.get("repository_state") or {}
    lines = [
        "# Lumina Lite Iteration Check",
        "",
        f"- created_at: {data.get('created_at', '')}",
        f"- status: {'ok' if data.get('ok') else 'failed'}",
        f"- goal: {data.get('goal', '')}",
        f"- schema_version: {data.get('schema_version', '')}",
        f"- git_head: {repository_state.get('head', '')}",
        f"- repository_content_digest: {repository_state.get('content_digest', '')}",
        "",
        "## Next Actions",
        "",
    ]
    diagnosis = data.get("diagnosis") or {}
    for action in diagnosis.get("next_actions") or []:
        lines.append(f"- {action}")
    dirty_paths = diagnosis.get("dirty_paths") or []
    if dirty_paths:
        lines.append("")
        lines.append("## Worktree Snapshot")
        lines.append("")
        for path in dirty_paths[:80]:
            lines.append(f"- `{path}`")
        if len(dirty_paths) > 80:
            lines.append(f"- ... {len(dirty_paths) - 80} more")
    lines.extend(
        [
            "",
            "## Checks",
            "",
        ]
    )
    for check in data.get("checks", []):
        lines.append(f"### {check.get('name', '')}")
        lines.append("")
        lines.append(f"- status: {_check_status_label(check)}")
        lines.append(f"- tool: {check.get('tool', '')}")
        lines.append(f"- exit_code: {check.get('exit_code')}")
        if check.get("skipped"):
            lines.append("- skipped: true")
        command = check.get("command")
        if command:
            lines.append(f"- command: `{' '.join(str(part) for part in command)}`")
        detail = str(check.get("error") or check.get("output") or "").strip()
        if detail:
            lines.append("")
            lines.append("```text")
            lines.append(detail[-4000:])
            lines.append("```")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _format_next_task_markdown(task: dict[str, Any]) -> str:
    repository_state = task.get("repository_state") or {}
    lines = [
        "# Next Lumina Lite Iteration Task",
        "",
        f"- status: {task.get('status', '')}",
        f"- source_report: {task.get('source_report', '')}",
        f"- source_report_created_at: {task.get('source_report_created_at', '')}",
        f"- source_report_digest: {task.get('source_report_digest', '')}",
        f"- schema_version: {task.get('schema_version', '')}",
        f"- git_head: {repository_state.get('head', '')}",
        f"- repository_content_digest: {repository_state.get('content_digest', '')}",
        "",
        "## Objective",
        "",
        str(task.get("objective") or ""),
        "",
        "## Suggested Steps",
        "",
    ]
    for step in task.get("suggested_steps") or []:
        lines.append(f"- {step}")
    lines.extend(["", "## Evidence", ""])
    for item in task.get("evidence") or []:
        lines.append(f"- {item}")
    dirty_paths = task.get("dirty_paths") or []
    if dirty_paths:
        lines.extend(["", "## Dirty Paths", ""])
        for path in dirty_paths[:80]:
            lines.append(f"- `{path}`")
        if len(dirty_paths) > 80:
            lines.append(f"- ... {len(dirty_paths) - 80} more")
    lines.extend(["", "## Verification", ""])
    for command in task.get("verification_commands") or []:
        lines.append(f"- `{command}`")
    return "\n".join(lines).rstrip() + "\n"


def _repair_steps_for_failed_checks(failed_checks: list[dict[str, Any]]) -> list[str]:
    steps = ["Open `outputs/iteration_checks/latest.md` and start from the first failed check."]
    for check in failed_checks:
        name = str(check.get("name") or "")
        if name == "compile":
            steps.append("Fix syntax/import errors before changing behavior.")
        elif name == "runtime_tests":
            steps.append("Fix the first failing pytest case and add or adjust focused coverage.")
        elif name == "no_old_multimodal_runtime":
            steps.append("Remove old multimodal runtime references from implementation and tests.")
        elif name == "worktree_status":
            steps.append("Restore the ability to inspect git status before continuing automation.")
        else:
            steps.append(f"Investigate `{name}` and address its first concrete error.")
    return steps


def _task_evidence(checks: list[dict[str, Any]]) -> list[str]:
    evidence: list[str] = []
    for check in checks:
        name = str(check.get("name") or "")
        status = _check_status_label(check)
        exit_code = check.get("exit_code")
        evidence.append(f"{name}: {status}, exit={exit_code}")
    return evidence


def _check_status_label(check: dict[str, Any]) -> str:
    if check.get("skipped"):
        return "skipped"
    return "ok" if check.get("ok") else "failed"


def _next_actions_for_failed_check(check: dict[str, Any]) -> list[str]:
    name = str(check.get("name") or "")
    detail = str(check.get("error") or check.get("output") or "")
    if name == "compile":
        return [
            "Fix the Python compile error shown in the compile check output.",
            *_file_references_from_detail(detail),
        ]
    if name == "runtime_tests":
        return [
            "Fix the first failing runtime test before broadening implementation.",
            *_pytest_failures_from_detail(detail),
        ]
    if name == "no_old_multimodal_runtime":
        return [
            "Remove the listed old "
            + "Vis"
            + "ion/"
            + "embed"
            + "ding runtime references instead of adding compatibility shims.",
            *_file_references_from_detail(detail),
        ]
    if name == "worktree_status":
        return ["Inspect git status; the worktree status command itself failed."]
    command = check.get("command")
    command_text = " ".join(str(part) for part in command) if isinstance(command, list) else name
    return [f"Inspect failed iteration check `{command_text}` and address its first concrete error."]


def _parse_dirty_files(output: str) -> list[str]:
    paths: list[str] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        if len(line) > 3 and line[2] == " ":
            path = line[3:].strip()
        elif len(line) > 2 and line[1] == " ":
            path = line[2:].strip()
        else:
            path = line.strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1].strip()
        paths.append(path)
    return paths


def _file_references_from_detail(detail: str) -> list[str]:
    refs: list[str] = []
    for line in detail.splitlines():
        if ":" not in line:
            continue
        head = line.split(":", 1)[0].strip()
        if head.endswith(".py") or head.endswith(".toml") or head.endswith(".md"):
            refs.append(f"Inspect `{head}`.")
    return dedupe_strings(refs[:5])


def _pytest_failures_from_detail(detail: str) -> list[str]:
    actions: list[str] = []
    for line in detail.splitlines():
        stripped = line.strip()
        if stripped.startswith("FAILED "):
            actions.append(f"Start with `{stripped.removeprefix('FAILED ').split(' - ', 1)[0]}`.")
    return dedupe_strings(actions[:5])
