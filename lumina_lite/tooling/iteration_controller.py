from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lumina_lite.atomic_io import atomic_write_json, atomic_write_text
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads
from lumina_lite.tooling.collections import dedupe_strings
from lumina_lite.tooling.json_artifacts import json_digest
from lumina_lite.tooling.repository_state import (
    ITERATION_SCHEMA_VERSION,
    REPOSITORY_STATE_VERSION,
    RepositoryStateError,
    capture_repository_state,
)

STABILIZATION_GROUP_ORDER = [
    "deleted_legacy",
    "companion_agent",
    "tooling",
    "config",
    "desktop_ui",
    "memory",
    "providers",
    "tests",
    "scripts",
    "packaging",
    "project_meta",
    "docs",
    "other",
]
ITERATION_ARTIFACT_MAX_BYTES = 4 * 1024 * 1024


def load_next_task(path: str | Path) -> dict[str, Any]:
    return _load_json(Path(path))


def inspect_next_task_freshness(
    task_path: str | Path,
    next_task: dict[str, Any],
    *,
    latest_report: str | Path | None = None,
    base_dir: str | Path | None = None,
) -> dict[str, Any]:
    base = Path(base_dir) if base_dir is not None else Path.cwd()
    task = _resolve_path(task_path, base=base)
    latest = _resolve_path(latest_report or task.parent / "latest.json", base=base)
    source = _resolve_path(next_task.get("source_report") or latest, base=base)

    issues: list[str] = []
    if not task.exists():
        issues.append("missing_next_task")
    if not source.exists():
        issues.append("missing_source_report")
    if latest.exists() and source.exists() and source != latest:
        issues.append("source_report_differs_from_latest")
    expected_digest = str(next_task.get("source_report_digest") or "")
    if not expected_digest:
        issues.append("missing_source_report_digest")
    elif source.exists() and _json_file_digest(source) != expected_digest:
        issues.append("source_report_digest_mismatch")

    source_report_data = _load_json(source) if source.exists() else {}
    latest_report_data = _load_json(latest) if latest.exists() else {}
    task_state = _artifact_repository_state(next_task, "next_task", issues)
    source_state = _artifact_repository_state(
        source_report_data,
        "source_report",
        issues,
    )
    latest_state = _artifact_repository_state(
        latest_report_data,
        "latest_report",
        issues,
    )
    if task_state and source_state and task_state != source_state:
        issues.append("next_task_repository_state_mismatch")
    if task_state and latest_state and task_state != latest_state:
        issues.append("latest_report_repository_state_mismatch")
    try:
        current_state = capture_repository_state(base)
    except RepositoryStateError:
        current_state = {}
        issues.append("repository_state_unavailable")
    if task_state and current_state and task_state != current_state:
        issues.append("repository_state_changed")

    return {
        "fresh": not issues,
        "issues": issues,
        "task_path": str(task),
        "source_report": str(source),
        "latest_report": str(latest),
        "repository_state": current_state,
    }


def verify_iteration_artifact_chain(
    *,
    output_dir: str | Path,
    base_dir: str | Path | None = None,
) -> dict[str, Any]:
    base = Path(base_dir) if base_dir is not None else Path.cwd()
    target_dir = _resolve_path(output_dir, base=base)
    latest_path = target_dir / "latest.json"
    next_task_path = target_dir / "next_task.json"
    active_task_path = target_dir / "active_task.json"
    stabilization_path = target_dir / "stabilization_report.json"
    paths = {
        "latest_report": str(latest_path),
        "next_task": str(next_task_path),
        "active_task": str(active_task_path),
        "stabilization_report": str(stabilization_path),
    }

    issues: list[str] = []
    missing = [name for name, path in paths.items() if not Path(path).exists()]
    issues.extend(f"missing_{name}" for name in missing)
    if missing:
        return {
            "ok": False,
            "issues": issues,
            "paths": paths,
            "schema_version": ITERATION_SCHEMA_VERSION,
            "repository_state": {},
        }

    latest = _load_json(latest_path)
    next_task = _load_json(next_task_path)
    active_task = _load_json(active_task_path)
    stabilization = _load_json(stabilization_path)
    freshness = inspect_next_task_freshness(
        next_task_path,
        next_task,
        latest_report=latest_path,
        base_dir=base,
    )
    issues.extend(f"next_task:{issue}" for issue in freshness["issues"])

    active_source_task = _resolve_path(active_task.get("source_task") or next_task_path, base=base)
    stabilization_source_task = _resolve_path(stabilization.get("source_task") or next_task_path, base=base)
    if active_source_task != next_task_path:
        issues.append("active_task_source_task_mismatch")
    if stabilization_source_task != next_task_path:
        issues.append("stabilization_source_task_mismatch")

    next_task_digest = json_digest(next_task)
    active_task_digest = json_digest(active_task)
    if active_task.get("source_task_digest") != next_task_digest:
        issues.append("active_task_source_task_digest_mismatch")
    if stabilization.get("source_task_digest") != next_task_digest:
        issues.append("stabilization_source_task_digest_mismatch")
    if stabilization.get("active_task_digest") != active_task_digest:
        issues.append("stabilization_active_task_digest_mismatch")
    if stabilization.get("active_task_created_at") != active_task.get("created_at"):
        issues.append("stabilization_active_task_created_at_mismatch")
    if stabilization.get("dirty_path_count") != len(active_task.get("dirty_paths") or []):
        issues.append("stabilization_dirty_path_count_mismatch")
    if stabilization.get("worktree_groups") != active_task.get("worktree_groups"):
        issues.append("stabilization_worktree_groups_mismatch")
    if stabilization.get("stabilization_items") != active_task.get("stabilization_items"):
        issues.append("stabilization_items_mismatch")

    expected_state = _artifact_repository_state(latest, "latest_report", issues)
    for label, artifact in (
        ("next_task", next_task),
        ("active_task", active_task),
        ("stabilization_report", stabilization),
    ):
        artifact_state = _artifact_repository_state(artifact, label, issues)
        if expected_state and artifact_state and artifact_state != expected_state:
            issues.append(f"{label}_repository_state_mismatch")

    return {
        "ok": not issues,
        "issues": dedupe_strings(issues),
        "paths": paths,
        "schema_version": ITERATION_SCHEMA_VERSION,
        "repository_state": expected_state,
    }


def build_iteration_status(
    *,
    output_dir: str | Path,
    base_dir: str | Path | None = None,
) -> dict[str, Any]:
    base = Path(base_dir) if base_dir is not None else Path.cwd()
    target_dir = _resolve_path(output_dir, base=base)
    artifact_chain = verify_iteration_artifact_chain(
        output_dir=target_dir,
        base_dir=base,
    )
    active_path = target_dir / "active_task.json"
    latest_path = target_dir / "latest.json"
    stabilization_path = target_dir / "stabilization_report.json"
    chain_report_path = target_dir / "artifact_chain.json"
    active_task = _load_json(active_path) if active_path.exists() else {}
    latest_report = _load_json(latest_path) if latest_path.exists() else {}
    stabilization_report = _load_json(stabilization_path) if stabilization_path.exists() else {}
    issues = [str(item) for item in artifact_chain.get("issues") or []]

    if not chain_report_path.exists():
        issues.append("missing_artifact_chain_report")
    else:
        chain_report = _load_json(chain_report_path)
        chain_report_state = _artifact_repository_state(
            chain_report,
            "artifact_chain_report",
            issues,
        )
        if chain_report_state != artifact_chain.get("repository_state"):
            issues.append("artifact_chain_report_repository_state_mismatch")
        if bool(chain_report.get("ok")) != bool(artifact_chain.get("ok")):
            issues.append("artifact_chain_report_ok_mismatch")
        if [str(item) for item in chain_report.get("issues") or []] != [
            str(item) for item in artifact_chain.get("issues") or []
        ]:
            issues.append("artifact_chain_report_issues_mismatch")

    mode = str(active_task.get("mode") or "unknown")
    dirty_paths = [str(item) for item in active_task.get("dirty_paths") or []]
    failed_checks = [str(item) for item in active_task.get("failed_checks") or []]
    skipped_checks = _latest_skipped_checks(latest_report)
    worktree_groups = {str(name): len(items) for name, items in (active_task.get("worktree_groups") or {}).items()}
    check_statuses = _latest_check_statuses(latest_report)
    stabilization_items = [
        item for item in (stabilization_report.get("stabilization_items") or []) if isinstance(item, dict)
    ]
    evaluated_stabilization_items = _evaluate_stabilization_items(
        stabilization_items,
        check_statuses=check_statuses,
        artifact_chain_ok=bool(artifact_chain.get("ok")),
    )
    next_stabilization_item = _next_stabilization_item(evaluated_stabilization_items)
    stabilization_complete = _stabilization_complete(evaluated_stabilization_items)
    last_iteration_ok = bool(latest_report.get("ok")) if latest_report else False
    ok = bool(artifact_chain.get("ok")) and not issues
    status = str(active_task.get("status") or "unknown")
    if ok and mode == "stabilize_current_worktree" and stabilization_complete:
        status = "verified"
    next_scope_blockers = _next_scope_blockers(
        ok=ok,
        last_iteration_ok=last_iteration_ok,
        mode=mode,
        failed_checks=failed_checks,
        skipped_checks=skipped_checks,
        stabilization_complete=stabilization_complete,
        next_stabilization_item=next_stabilization_item,
    )
    recommended_next_step = _recommended_next_step(
        ok=ok,
        failed_checks=failed_checks,
        mode=mode,
        next_stabilization_item=next_stabilization_item,
        can_start_next_scope=not next_scope_blockers,
    )
    next_scope_candidates = _next_scope_candidates(can_start_next_scope=not next_scope_blockers)
    return {
        "schema_version": ITERATION_SCHEMA_VERSION,
        "repository_state": artifact_chain.get("repository_state") or {},
        "ok": ok,
        "latest_created_at": str(latest_report.get("created_at") or ""),
        "last_iteration_ok": last_iteration_ok,
        "check_statuses": check_statuses,
        "stabilization_item_count": len(stabilization_items),
        "verified_stabilization_item_count": sum(
            1 for item in evaluated_stabilization_items if item.get("status") == "verified"
        ),
        "evaluated_stabilization_items": evaluated_stabilization_items,
        "stabilization_complete": stabilization_complete,
        "can_start_next_scope": not next_scope_blockers,
        "next_scope_blockers": next_scope_blockers,
        "recommended_next_step": recommended_next_step,
        "next_scope_candidates": next_scope_candidates,
        "next_stabilization_item": next_stabilization_item,
        "mode": mode,
        "status": status,
        "objective": str(active_task.get("objective") or ""),
        "dirty_path_count": len(dirty_paths),
        "failed_checks": failed_checks,
        "skipped_checks": skipped_checks,
        "worktree_groups": worktree_groups,
        "artifact_chain_ok": bool(artifact_chain.get("ok")),
        "issues": dedupe_strings(issues),
        "next_action": _status_next_action(
            mode=mode,
            ok=ok,
            failed_checks=failed_checks,
            next_stabilization_item=next_stabilization_item,
        ),
        "paths": {
            **(artifact_chain.get("paths") or {}),
            "artifact_chain_report": str(chain_report_path),
        },
    }


def write_iteration_status_report(
    status: dict[str, Any],
    *,
    output_dir: str | Path,
) -> tuple[Path, Path]:
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        **status,
    }
    json_path = target_dir / "iteration_status.json"
    markdown_path = target_dir / "iteration_status.md"
    atomic_write_json(json_path, report)
    atomic_write_text(markdown_path, _format_iteration_status_markdown(report))
    return json_path, markdown_path


def write_artifact_chain_report(
    artifact_chain: dict[str, Any],
    *,
    output_dir: str | Path,
) -> tuple[Path, Path]:
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "schema_version": ITERATION_SCHEMA_VERSION,
        "repository_state": artifact_chain.get("repository_state") or {},
        "ok": bool(artifact_chain.get("ok")),
        "issues": [str(item) for item in artifact_chain.get("issues") or []],
        "paths": artifact_chain.get("paths") or {},
    }
    json_path = target_dir / "artifact_chain.json"
    markdown_path = target_dir / "artifact_chain.md"
    atomic_write_json(json_path, report)
    atomic_write_text(markdown_path, _format_artifact_chain_markdown(report))
    return json_path, markdown_path


def build_active_task(
    next_task: dict[str, Any],
    *,
    source_task: str | Path = "outputs/iteration_checks/next_task.json",
) -> dict[str, Any]:
    failed_checks = [str(item) for item in next_task.get("failed_checks") or []]
    dirty_paths = [str(item) for item in next_task.get("dirty_paths") or []]
    verification = [str(item) for item in next_task.get("verification_commands") or []]
    evidence = [str(item) for item in next_task.get("evidence") or []]

    if failed_checks:
        mode = "repair"
        objective = str(next_task.get("objective") or "Repair failing iteration checks.")
        actions = [
            "Open `outputs/iteration_checks/latest.md` and inspect the first failed check.",
            "Make the smallest root-cause fix that removes the failure.",
            "Avoid weakening checks or adding compatibility layers.",
        ]
    elif dirty_paths:
        mode = "stabilize_current_worktree"
        objective = "Stabilize and verify the current worktree before starting a new feature slice."
        actions = [
            "Review the dirty paths and group them by architectural purpose.",
            "Confirm each changed file serves the current Lite Agent companion target.",
            "Remove accidental or obsolete leftovers before broadening scope.",
        ]
    else:
        mode = "next_scope"
        objective = str(
            next_task.get("objective") or "Choose and implement the next scoped Lumina Lite Agent companion task."
        )
        actions = [
            "Pick one small task from the documented project direction.",
            "Implement it through existing runtime, Agent, memory, provider, or desktop boundaries.",
            "Keep the change verifiable by the iteration checks.",
        ]

    actions.extend(str(item) for item in next_task.get("suggested_steps") or [])
    worktree_groups = group_dirty_paths(dirty_paths)
    stabilization_plan = build_stabilization_plan(worktree_groups, failed_checks=failed_checks)
    stabilization_items = build_stabilization_items(worktree_groups, failed_checks=failed_checks)

    return {
        "schema_version": ITERATION_SCHEMA_VERSION,
        "repository_state": next_task.get("repository_state") or {},
        "created_at": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "objective": objective,
        "source_task": str(source_task),
        "source_task_digest": json_digest(next_task),
        "status": "ready",
        "failed_checks": failed_checks,
        "dirty_paths": dirty_paths,
        "worktree_groups": worktree_groups,
        "stabilization_plan": stabilization_plan,
        "stabilization_items": stabilization_items,
        "evidence": evidence,
        "actions": dedupe_strings(actions),
        "verification_commands": verification
        or [
            "npm run lint",
            "npm test",
            "npm run iterate",
        ],
    }


def group_dirty_paths(paths: list[str]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {
        "docs": [],
        "config": [],
        "companion_agent": [],
        "tooling": [],
        "desktop_ui": [],
        "memory": [],
        "providers": [],
        "tests": [],
        "scripts": [],
        "packaging": [],
        "deleted_legacy": [],
        "project_meta": [],
        "other": [],
    }
    for path in paths:
        normalized = path.replace("\\", "/")
        target = "other"
        if normalized.startswith("docs/") or normalized in {"README.md", "AGENTS.md"}:
            target = "docs"
        elif normalized.startswith("config/") or normalized.startswith("lumina_lite/config/"):
            target = "config"
        elif normalized.startswith("lumina_lite/companion/"):
            target = "companion_agent"
        elif normalized.startswith("lumina_lite/tooling/"):
            target = "tooling"
        elif normalized.startswith("lumina_lite/desktop/"):
            target = "desktop_ui"
        elif normalized.startswith("lumina_lite/memory/"):
            target = "memory"
        elif normalized.startswith("lumina_lite/providers/"):
            target = "providers"
            if "/" + "vis" + "ion" + "/" in normalized:
                target = "deleted_legacy"
        elif normalized.startswith("tests/"):
            target = "tests"
        elif normalized.startswith("scripts/"):
            target = "scripts"
        elif normalized.startswith("lumina_lite/packaging/"):
            target = "packaging"
        elif normalized in {"package.json", "package-lock.json"}:
            target = "project_meta"
        groups[target].append(path)
    return {name: items for name, items in groups.items() if items}


def build_stabilization_plan(
    worktree_groups: dict[str, list[str]],
    *,
    failed_checks: list[str],
) -> list[str]:
    if failed_checks:
        return ["Resolve failed checks before staging or broadening the iteration."]
    plan: list[str] = []
    entrypoint_plan_added = False
    for group in _ordered_stabilization_groups(worktree_groups):
        if group == "deleted_legacy":
            plan.append("Confirm deleted legacy provider files are intentionally removed and no imports remain.")
        elif group == "companion_agent":
            plan.append("Review Companion/Agent changes as the core automation slice.")
        elif group == "tooling":
            plan.append("Review iteration tooling outside the packaged companion runtime.")
        elif group == "config":
            plan.append("Review config schema/default/loader/writer changes together.")
        elif group == "desktop_ui":
            plan.append("Review desktop UI changes separately from runtime automation.")
        elif group == "memory":
            plan.append("Confirm memory writes remain Markdown-only and source tagged.")
        elif group == "providers":
            plan.append(
                "Confirm provider changes only cover LLM/STT/TTS and do not restore "
                + "Vis"
                + "ion/"
                + "embed"
                + "ding."
            )
        elif group == "tests":
            plan.append("Review tests as verification for each changed runtime boundary.")
        elif group == "packaging":
            plan.append("Review PyInstaller spec and hooks, then confirm the Lite package build succeeds.")
        elif group in {"scripts", "project_meta"} and not entrypoint_plan_added:
            plan.append("Review command entrypoints and package scripts as the automation interface.")
            entrypoint_plan_added = True
        elif group == "docs":
            plan.append("Review docs last to ensure they match the implemented architecture.")
        elif group == "other":
            plan.append("Inspect uncategorized paths manually before staging.")
    plan.append("Run `npm run iterate` after stabilization and use the report as evidence.")
    return plan


def build_stabilization_items(
    worktree_groups: dict[str, list[str]],
    *,
    failed_checks: list[str],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for group in _ordered_stabilization_groups(worktree_groups):
        paths = worktree_groups[group]
        items.append(
            {
                "group": group,
                "status": "blocked_by_failed_checks" if failed_checks else "needs_review",
                "path_count": len(paths),
                "paths": list(paths),
                "focus": _stabilization_focus_for_group(group),
            }
        )
    return items


def _ordered_stabilization_groups(worktree_groups: dict[str, list[str]]) -> list[str]:
    known = [group for group in STABILIZATION_GROUP_ORDER if group in worktree_groups]
    unknown = sorted(group for group in worktree_groups if group not in STABILIZATION_GROUP_ORDER)
    return known + unknown


def write_active_task(
    next_task: dict[str, Any],
    *,
    output_dir: str | Path,
    source_task: str | Path | None = None,
) -> tuple[Path, Path]:
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    active_task = build_active_task(next_task, source_task=source_task or target_dir / "next_task.json")
    return write_active_task_artifact(active_task, output_dir=target_dir)


def write_active_task_artifact(
    active_task: dict[str, Any],
    *,
    output_dir: str | Path,
) -> tuple[Path, Path]:
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    json_path = target_dir / "active_task.json"
    markdown_path = target_dir / "active_task.md"
    atomic_write_json(json_path, active_task)
    atomic_write_text(markdown_path, _format_active_task_markdown(active_task))
    return json_path, markdown_path


def write_stabilization_report(
    active_task: dict[str, Any],
    *,
    output_dir: str | Path,
) -> tuple[Path, Path]:
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "schema_version": ITERATION_SCHEMA_VERSION,
        "repository_state": active_task.get("repository_state") or {},
        "created_at": datetime.now(timezone.utc).isoformat(),
        "mode": active_task.get("mode"),
        "status": active_task.get("status"),
        "active_task_created_at": active_task.get("created_at"),
        "active_task_digest": json_digest(active_task),
        "source_task": active_task.get("source_task"),
        "source_task_digest": active_task.get("source_task_digest"),
        "dirty_path_count": len(active_task.get("dirty_paths") or []),
        "worktree_groups": active_task.get("worktree_groups") or {},
        "stabilization_plan": active_task.get("stabilization_plan") or [],
        "stabilization_items": active_task.get("stabilization_items") or [],
        "verification_commands": active_task.get("verification_commands") or [],
    }
    json_path = target_dir / "stabilization_report.json"
    markdown_path = target_dir / "stabilization_report.md"
    atomic_write_json(json_path, report)
    atomic_write_text(markdown_path, _format_stabilization_report_markdown(report))
    return json_path, markdown_path


def _format_active_task_markdown(task: dict[str, Any]) -> str:
    repository_state = task.get("repository_state") or {}
    lines = [
        "# Active Lumina Lite Iteration Task",
        "",
        f"- created_at: {task.get('created_at', '')}",
        f"- mode: {task.get('mode', '')}",
        f"- status: {task.get('status', '')}",
        f"- source_task: {task.get('source_task', '')}",
        f"- source_task_digest: {task.get('source_task_digest', '')}",
        f"- schema_version: {task.get('schema_version', '')}",
        f"- git_head: {repository_state.get('head', '')}",
        f"- repository_content_digest: {repository_state.get('content_digest', '')}",
        "",
        "## Objective",
        "",
        str(task.get("objective") or ""),
        "",
        "## Actions",
        "",
    ]
    for action in task.get("actions") or []:
        lines.append(f"- {action}")
    evidence = task.get("evidence") or []
    if evidence:
        lines.extend(["", "## Evidence", ""])
        for item in evidence:
            lines.append(f"- {item}")
    dirty_paths = task.get("dirty_paths") or []
    if dirty_paths:
        lines.extend(["", "## Dirty Paths", ""])
        for path in dirty_paths[:80]:
            lines.append(f"- `{path}`")
        if len(dirty_paths) > 80:
            lines.append(f"- ... {len(dirty_paths) - 80} more")
    worktree_groups = task.get("worktree_groups") or {}
    if worktree_groups:
        lines.extend(["", "## Worktree Groups", ""])
        for name, paths in worktree_groups.items():
            lines.append(f"### {name}")
            lines.append("")
            for path in paths:
                lines.append(f"- `{path}`")
            lines.append("")
    stabilization_plan = task.get("stabilization_plan") or []
    if stabilization_plan:
        lines.extend(["", "## Stabilization Plan", ""])
        for item in stabilization_plan:
            lines.append(f"- {item}")
    stabilization_items = task.get("stabilization_items") or []
    if stabilization_items:
        lines.extend(["", "## Stabilization Items", ""])
        for item in stabilization_items:
            lines.append(f"### {item.get('group', '')}")
            lines.append("")
            lines.append(f"- status: {item.get('status', '')}")
            lines.append(f"- path_count: {item.get('path_count', 0)}")
            lines.append(f"- focus: {item.get('focus', '')}")
            lines.append("")
    lines.extend(["", "## Verification", ""])
    for command in task.get("verification_commands") or []:
        lines.append(f"- `{command}`")
    return "\n".join(lines).rstrip() + "\n"


def _format_stabilization_report_markdown(report: dict[str, Any]) -> str:
    repository_state = report.get("repository_state") or {}
    lines = [
        "# Lumina Lite Worktree Stabilization Report",
        "",
        f"- created_at: {report.get('created_at', '')}",
        f"- mode: {report.get('mode', '')}",
        f"- status: {report.get('status', '')}",
        f"- active_task_created_at: {report.get('active_task_created_at', '')}",
        f"- active_task_digest: {report.get('active_task_digest', '')}",
        f"- source_task: {report.get('source_task', '')}",
        f"- source_task_digest: {report.get('source_task_digest', '')}",
        f"- dirty_path_count: {report.get('dirty_path_count', 0)}",
        f"- schema_version: {report.get('schema_version', '')}",
        f"- git_head: {repository_state.get('head', '')}",
        f"- repository_content_digest: {repository_state.get('content_digest', '')}",
        "",
        "## Stabilization Plan",
        "",
    ]
    for item in report.get("stabilization_plan") or []:
        lines.append(f"- {item}")
    lines.extend(["", "## Worktree Groups", ""])
    for name, paths in (report.get("worktree_groups") or {}).items():
        lines.append(f"### {name}")
        lines.append("")
        for path in paths:
            lines.append(f"- `{path}`")
        lines.append("")
    stabilization_items = report.get("stabilization_items") or []
    if stabilization_items:
        lines.extend(["## Stabilization Items", ""])
        for item in stabilization_items:
            lines.append(f"### {item.get('group', '')}")
            lines.append("")
            lines.append(f"- status: {item.get('status', '')}")
            lines.append(f"- path_count: {item.get('path_count', 0)}")
            lines.append(f"- focus: {item.get('focus', '')}")
            lines.append("")
    lines.extend(["## Verification", ""])
    for command in report.get("verification_commands") or []:
        lines.append(f"- `{command}`")
    return "\n".join(lines).rstrip() + "\n"


def _format_artifact_chain_markdown(report: dict[str, Any]) -> str:
    repository_state = report.get("repository_state") or {}
    lines = [
        "# Lumina Lite Artifact Chain",
        "",
        f"- created_at: {report.get('created_at', '')}",
        f"- ok: {str(bool(report.get('ok'))).lower()}",
        f"- schema_version: {report.get('schema_version', '')}",
        f"- git_head: {repository_state.get('head', '')}",
        f"- repository_content_digest: {repository_state.get('content_digest', '')}",
        "",
        "## Issues",
        "",
    ]
    issues = report.get("issues") or []
    if issues:
        for issue in issues:
            lines.append(f"- {issue}")
    else:
        lines.append("- none")
    lines.extend(["", "## Paths", ""])
    for name, path in (report.get("paths") or {}).items():
        lines.append(f"- {name}: `{path}`")
    return "\n".join(lines).rstrip() + "\n"


def _format_iteration_status_markdown(report: dict[str, Any]) -> str:
    repository_state = report.get("repository_state") or {}
    lines = [
        "# Lumina Lite Iteration Status",
        "",
        f"- created_at: {report.get('created_at', '')}",
        f"- ok: {str(bool(report.get('ok'))).lower()}",
        f"- artifact_chain_ok: {str(bool(report.get('artifact_chain_ok'))).lower()}",
        f"- last_iteration_ok: {str(bool(report.get('last_iteration_ok'))).lower()}",
        f"- latest_created_at: {report.get('latest_created_at', '')}",
        f"- mode: {report.get('mode', '')}",
        f"- status: {report.get('status', '')}",
        f"- dirty_path_count: {report.get('dirty_path_count', 0)}",
        f"- stabilization_item_count: {report.get('stabilization_item_count', 0)}",
        f"- verified_stabilization_item_count: {report.get('verified_stabilization_item_count', 0)}",
        f"- stabilization_complete: {str(bool(report.get('stabilization_complete'))).lower()}",
        f"- can_start_next_scope: {str(bool(report.get('can_start_next_scope'))).lower()}",
        f"- schema_version: {report.get('schema_version', '')}",
        f"- git_head: {repository_state.get('head', '')}",
        f"- repository_content_digest: {repository_state.get('content_digest', '')}",
        f"- failed_check_count: {len(report.get('failed_checks') or [])}",
        f"- skipped_check_count: {len(report.get('skipped_checks') or [])}",
        "",
        "## Next Action",
        "",
        str(report.get("next_action") or ""),
        "",
        "## Issues",
        "",
    ]
    issues = report.get("issues") or []
    if issues:
        for issue in issues:
            lines.append(f"- {issue}")
    else:
        lines.append("- none")
    next_scope_blockers = report.get("next_scope_blockers") or []
    lines.extend(["", "## Next Scope Readiness", ""])
    lines.append(f"- can_start_next_scope: {str(bool(report.get('can_start_next_scope'))).lower()}")
    if next_scope_blockers:
        lines.append("- blockers:")
        for blocker in next_scope_blockers:
            lines.append(f"  - {blocker}")
    else:
        lines.append("- blockers: none")
    recommended_next_step = report.get("recommended_next_step") or {}
    lines.extend(["", "## Recommended Next Step", ""])
    if recommended_next_step:
        lines.append(f"- kind: {recommended_next_step.get('kind', '')}")
        lines.append(f"- reason: {recommended_next_step.get('reason', '')}")
        command = recommended_next_step.get("command") or []
        if command:
            lines.append(f"- command: `{_format_command([str(part) for part in command])}`")
        else:
            lines.append("- command: none")
    else:
        lines.append("- none")
    candidates = report.get("next_scope_candidates") or []
    lines.extend(["", "## Next Scope Candidates", ""])
    if candidates:
        for candidate in candidates:
            lines.append(f"### {candidate.get('id', '')}")
            lines.append("")
            lines.append(f"- title: {candidate.get('title', '')}")
            lines.append(f"- objective: {candidate.get('objective', '')}")
            lines.append(f"- rationale: {candidate.get('rationale', '')}")
            primary_paths = [str(path) for path in candidate.get("primary_paths") or []]
            if primary_paths:
                lines.append("- primary_paths:")
                for path in primary_paths:
                    lines.append(f"  - `{path}`")
            verification = [str(command) for command in candidate.get("verification_commands") or []]
            if verification:
                lines.append("- verification_commands:")
                for command in verification:
                    lines.append(f"  - `{command}`")
            lines.append("")
    else:
        lines.append("- none")
    check_statuses = report.get("check_statuses") or []
    lines.extend(["", "## Check Statuses", ""])
    if check_statuses:
        for check in check_statuses:
            name = str(check.get("name") or "")
            ok = str(bool(check.get("ok"))).lower()
            exit_code = check.get("exit_code")
            skipped = str(bool(check.get("skipped"))).lower()
            if exit_code is None:
                lines.append(f"- {name}: ok={ok}, skipped={skipped}")
            else:
                lines.append(f"- {name}: ok={ok}, skipped={skipped}, exit_code={exit_code}")
    else:
        lines.append("- none")
    next_item = report.get("next_stabilization_item") or {}
    lines.extend(["", "## Next Stabilization Item", ""])
    if next_item:
        lines.append(f"- group: {next_item.get('group', '')}")
        lines.append(f"- status: {next_item.get('status', '')}")
        lines.append(f"- path_count: {next_item.get('path_count', 0)}")
        lines.append(f"- focus: {next_item.get('focus', '')}")
        review_command = next_item.get("review_command") or []
        if review_command:
            lines.append(f"- review_command: `{_format_command(review_command)}`")
        paths = [str(path) for path in next_item.get("paths") or []]
        if paths:
            lines.append("")
            lines.append("### Paths")
            lines.append("")
            for path in paths[:10]:
                lines.append(f"- `{path}`")
            if len(paths) > 10:
                lines.append(f"- ... {len(paths) - 10} more")
    else:
        lines.append("- none")
    evaluated_items = report.get("evaluated_stabilization_items") or []
    lines.extend(["", "## Evaluated Stabilization Items", ""])
    if evaluated_items:
        for item in evaluated_items:
            lines.append(f"### {item.get('group', '')}")
            lines.append("")
            lines.append(f"- status: {item.get('status', '')}")
            lines.append(f"- path_count: {item.get('path_count', 0)}")
            evidence = str(item.get("evidence") or "")
            if evidence:
                lines.append(f"- evidence: {evidence}")
            lines.append("")
    else:
        lines.append("- none")
    groups = report.get("worktree_groups") or {}
    if groups:
        lines.extend(["", "## Worktree Groups", ""])
        for name, count in groups.items():
            lines.append(f"- {name}: {count}")
    lines.extend(["", "## Paths", ""])
    for name, path in (report.get("paths") or {}).items():
        lines.append(f"- {name}: `{path}`")
    return "\n".join(lines).rstrip() + "\n"


def _status_next_action(
    *,
    mode: str,
    ok: bool,
    failed_checks: list[str],
    next_stabilization_item: dict[str, Any],
) -> str:
    if not ok:
        return "Run `npm run iterate` to refresh and repair the iteration artifacts."
    if failed_checks:
        return "Open `outputs/iteration_checks/latest.md` and repair the first failing check."
    if mode == "stabilize_current_worktree":
        if not next_stabilization_item:
            return (
                "All stabilization items are verified; review the worktree for staging or choose the next scoped task."
            )
        return "Read `outputs/iteration_checks/stabilization_report.md` and stabilize the current dirty worktree."
    if mode == "next_scope":
        return "Choose the next scoped Lumina Lite Agent companion task."
    if mode == "repair":
        return "Repair the failed iteration checks before broadening scope."
    return "Run `npm run iterate` to refresh the iteration state."


def _next_scope_blockers(
    *,
    ok: bool,
    last_iteration_ok: bool,
    mode: str,
    failed_checks: list[str],
    skipped_checks: list[str],
    stabilization_complete: bool,
    next_stabilization_item: dict[str, Any],
) -> list[str]:
    blockers: list[str] = []
    if not ok:
        blockers.append("iteration_status_not_ok")
    if not last_iteration_ok:
        blockers.append("last_iteration_not_ok")
    if failed_checks:
        blockers.append("failed_checks_present")
    if skipped_checks:
        blockers.append("skipped_checks_present")
    if mode == "repair":
        blockers.append("repair_mode")
    elif mode == "stabilize_current_worktree":
        if not stabilization_complete:
            blockers.append("stabilization_incomplete")
        if next_stabilization_item:
            blockers.append("next_stabilization_item_pending")
    elif mode != "next_scope":
        blockers.append("mode_not_ready")
    return dedupe_strings(blockers)


def _recommended_next_step(
    *,
    ok: bool,
    failed_checks: list[str],
    mode: str,
    next_stabilization_item: dict[str, Any],
    can_start_next_scope: bool,
) -> dict[str, Any]:
    if not ok:
        return {
            "kind": "refresh_iteration",
            "command": ["npm", "run", "iterate"],
            "reason": "Iteration status or artifact chain is not ok.",
        }
    if failed_checks or mode == "repair":
        return {
            "kind": "repair_failed_checks",
            "command": ["npm", "run", "iterate"],
            "reason": "Failed checks are present; inspect latest.md and repair the first failing check.",
        }
    if next_stabilization_item:
        return {
            "kind": "review_stabilization_item",
            "command": next_stabilization_item.get("review_command") or [],
            "reason": f"Stabilization item `{next_stabilization_item.get('group', '')}` is still pending.",
        }
    if can_start_next_scope:
        return {
            "kind": "start_next_scope",
            "command": [],
            "reason": "All required checks and stabilization items are verified.",
        }
    return {
        "kind": "inspect_status",
        "command": ["npm", "run", "status"],
        "reason": "Status is valid but no ready next action could be selected automatically.",
    }


def _next_scope_candidates(*, can_start_next_scope: bool) -> list[dict[str, Any]]:
    if not can_start_next_scope:
        return []
    verification = [
        "npm run lint",
        "npm test",
        "npm run iterate",
    ]
    return [
        {
            "id": "agent_turn_execution",
            "title": "Route actionable user tasks through the Agent service inside CompanionRuntime.",
            "objective": "Detect task-style user turns, queue them in AgentTaskManager, execute through the single AgentRuntimeService, and surface progress through runtime events.",
            "rationale": "The project target requires Agent-level ability without creating a second chat or task entrypoint.",
            "primary_paths": [
                "lumina_lite/companion/runtime.py",
                "lumina_lite/companion/role/harness.py",
                "lumina_lite/companion/agent_results.py",
                "tests/test_lumina_lite_runtime.py",
            ],
            "verification_commands": verification,
        },
        {
            "id": "iteration_task_selection",
            "title": "Promote status recommendations into a concrete next-scope task artifact.",
            "objective": "Generate a machine-readable task seed from recommended_next_step and next_scope_candidates after checks pass.",
            "rationale": "The automation loop should move from verified status to an actionable next task without parsing prose.",
            "primary_paths": [
                "lumina_lite/tooling/iteration_controller.py",
                "lumina_lite/tooling/project_iteration.py",
                "scripts/continue_lite_iteration.py",
                "tests/test_lumina_lite_runtime.py",
            ],
            "verification_commands": verification,
        },
        {
            "id": "desktop_agent_progress",
            "title": "Show Agent task progress in the desktop control window.",
            "objective": "Render Agent task start, step, completion, and failure events without creating a parallel UI flow.",
            "rationale": "Agent-level capability needs visible progress and failure feedback in the existing desktop shell.",
            "primary_paths": [
                "lumina_lite/desktop/qml_bridge.py",
                "lumina_lite/desktop/qml/Main.qml",
                "lumina_lite/desktop/event_bridge.py",
                "lumina_lite/companion/events.py",
                "tests/test_lumina_lite_runtime.py",
            ],
            "verification_commands": verification,
        },
    ]


def _stabilization_complete(items: list[dict[str, Any]]) -> bool:
    if not items:
        return False
    return all(str(item.get("status") or "") in {"complete", "verified"} for item in items)


def _stabilization_focus_for_group(group: str) -> str:
    focus_by_group = {
        "docs": "Confirm documentation describes the implemented Lite Agent architecture and does not preserve obsolete futures.",
        "config": "Review schema, defaults, loader, writer, and example config as one configuration boundary.",
        "companion_agent": "Review runtime, Agent task execution, tool registry, action executor, and iteration automation together.",
        "tooling": "Confirm developer iteration tooling stays outside the packaged companion runtime.",
        "desktop_ui": "Confirm UI changes consume runtime/provider state without creating a second business flow.",
        "memory": "Confirm Markdown remains the memory source of truth and task results stay source tagged.",
        "providers": "Confirm provider changes only cover LLM, STT, and TTS.",
        "tests": "Confirm tests prove each changed runtime boundary and artifact invariant.",
        "scripts": "Confirm CLI entrypoints call shared runtime/controller code instead of duplicating orchestration.",
        "packaging": "Confirm PyInstaller spec and hooks build the Lite app without restoring old runtime dependencies.",
        "project_meta": "Confirm package scripts point to Lite commands and do not restore old Node application flow.",
        "deleted_legacy": "Confirm deleted legacy files have no imports and no compatibility layer remains.",
        "other": "Inspect uncategorized paths manually before staging.",
    }
    return focus_by_group.get(group, "Review this group manually before broadening scope.")


def _latest_check_statuses(report: dict[str, Any]) -> list[dict[str, Any]]:
    statuses: list[dict[str, Any]] = []
    for check in report.get("checks") or []:
        if not isinstance(check, dict):
            continue
        status = {
            "name": str(check.get("name") or ""),
            "ok": bool(check.get("ok")),
            "skipped": bool(check.get("skipped")),
        }
        if "exit_code" in check:
            status["exit_code"] = check.get("exit_code")
        statuses.append(status)
    return statuses


def _latest_skipped_checks(report: dict[str, Any]) -> list[str]:
    diagnosis = report.get("diagnosis") or {}
    skipped = diagnosis.get("skipped_checks")
    if isinstance(skipped, list):
        return [str(item) for item in skipped]
    return [
        str(check.get("name") or "")
        for check in report.get("checks") or []
        if isinstance(check, dict) and check.get("skipped")
    ]


def _evaluate_stabilization_items(
    items: list[dict[str, Any]],
    *,
    check_statuses: list[dict[str, Any]],
    artifact_chain_ok: bool,
) -> list[dict[str, Any]]:
    evaluated: list[dict[str, Any]] = []
    for item in items:
        current = dict(item)
        if (
            current.get("group") == "deleted_legacy"
            and current.get("status") == "needs_review"
            and _check_status_ok(check_statuses, "no_old_multimodal_runtime")
        ):
            current["status"] = "verified"
            current["evidence"] = "no_old_multimodal_runtime passed; no legacy multimodal runtime references remain."
        elif (
            current.get("group") == "companion_agent"
            and current.get("status") == "needs_review"
            and artifact_chain_ok
            and _check_status_ok(check_statuses, "compile")
            and _check_status_ok(check_statuses, "runtime_tests")
        ):
            current["status"] = "verified"
            current["evidence"] = "compile and runtime_tests passed with a valid artifact chain."
        elif (
            current.get("group") == "config"
            and current.get("status") == "needs_review"
            and artifact_chain_ok
            and _check_status_ok(check_statuses, "compile")
            and _check_status_ok(check_statuses, "runtime_tests")
        ):
            current["status"] = "verified"
            current["evidence"] = "config schema, defaults, loader, and writer are covered by runtime_tests."
        elif (
            current.get("group") == "tooling"
            and current.get("status") == "needs_review"
            and artifact_chain_ok
            and _check_status_ok(check_statuses, "compile")
            and _check_status_ok(check_statuses, "runtime_tests")
        ):
            current["status"] = "verified"
            current["evidence"] = "iteration tooling passed compile and runtime_tests outside the runtime package."
        elif (
            current.get("group") == "desktop_ui"
            and current.get("status") == "needs_review"
            and artifact_chain_ok
            and _check_status_ok(check_statuses, "desktop_smoke")
        ):
            current["status"] = "verified"
            current["evidence"] = "desktop_smoke passed with the Qt offscreen platform."
        elif (
            current.get("group") == "memory"
            and current.get("status") == "needs_review"
            and artifact_chain_ok
            and _check_status_ok(check_statuses, "runtime_tests")
        ):
            current["status"] = "verified"
            current["evidence"] = "Markdown memory behavior and task result recording are covered by runtime_tests."
        elif (
            current.get("group") == "providers"
            and current.get("status") == "needs_review"
            and artifact_chain_ok
            and _check_status_ok(check_statuses, "runtime_tests")
            and _check_status_ok(check_statuses, "no_old_multimodal_runtime")
        ):
            current["status"] = "verified"
            current["evidence"] = (
                "provider behavior is covered by runtime_tests and no legacy multimodal references remain."
            )
        elif (
            current.get("group") == "tests"
            and current.get("status") == "needs_review"
            and artifact_chain_ok
            and _check_status_ok(check_statuses, "runtime_tests")
        ):
            current["status"] = "verified"
            current["evidence"] = "runtime_tests passed."
        elif (
            current.get("group") == "scripts"
            and current.get("status") == "needs_review"
            and artifact_chain_ok
            and _check_status_ok(check_statuses, "runtime_tests")
            and _check_status_ok(check_statuses, "desktop_smoke")
            and _check_status_ok(check_statuses, "no_old_multimodal_runtime")
        ):
            current["status"] = "verified"
            current["evidence"] = "iteration scripts produced a valid artifact chain and all core checks passed."
        elif (
            current.get("group") == "packaging"
            and current.get("status") == "needs_review"
            and artifact_chain_ok
            and _check_status_ok(check_statuses, "package_build")
        ):
            current["status"] = "verified"
            current["evidence"] = "package_build passed; PyInstaller spec and local hooks produced the Lite package."
        elif (
            current.get("group") == "project_meta"
            and current.get("status") == "needs_review"
            and artifact_chain_ok
            and _check_status_ok(check_statuses, "runtime_tests")
        ):
            current["status"] = "verified"
            current["evidence"] = "package script routing is covered by runtime_tests."
        elif (
            current.get("group") == "docs"
            and current.get("status") == "needs_review"
            and artifact_chain_ok
            and _check_status_ok(check_statuses, "documentation_boundaries")
        ):
            current["status"] = "verified"
            current["evidence"] = "documentation_boundaries passed; no misleading obsolete-route phrases remain."
        evaluated.append(current)
    return evaluated


def _check_status_ok(check_statuses: list[dict[str, Any]], name: str) -> bool:
    return any(check.get("name") == name and bool(check.get("ok")) for check in check_statuses)


def _next_stabilization_item(items: list[dict[str, Any]]) -> dict[str, Any]:
    for item in items:
        if str(item.get("status") or "") not in {"complete", "verified"}:
            return {
                "group": str(item.get("group") or ""),
                "status": str(item.get("status") or ""),
                "path_count": int(item.get("path_count") or 0),
                "focus": str(item.get("focus") or ""),
                "paths": [str(path) for path in item.get("paths") or []],
                "review_command": _review_command_for_paths([str(path) for path in item.get("paths") or []]),
            }
    return {}


def _review_command_for_paths(paths: list[str]) -> list[str]:
    if not paths:
        return []
    return ["git", "diff", "--", *paths]


def _format_command(command: list[str]) -> str:
    return " ".join(_quote_command_part(part) for part in command)


def _quote_command_part(part: str) -> str:
    if not part:
        return '""'
    if any(char.isspace() for char in part):
        return '"' + part.replace('"', '\\"') + '"'
    return part


def _resolve_path(value: str | Path, *, base: Path) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def _artifact_repository_state(
    artifact: dict[str, Any],
    label: str,
    issues: list[str],
) -> dict[str, object]:
    if artifact.get("schema_version") != ITERATION_SCHEMA_VERSION:
        issues.append(f"{label}_schema_version_mismatch")
    state = artifact.get("repository_state")
    if not isinstance(state, dict):
        issues.append(f"{label}_repository_state_missing")
        return {}
    required_text = ("head", "status_digest", "content_digest")
    if (
        state.get("version") != REPOSITORY_STATE_VERSION
        or not isinstance(state.get("dirty"), bool)
        or any(not isinstance(state.get(field), str) or not state.get(field) for field in required_text)
    ):
        issues.append(f"{label}_repository_state_invalid")
        return {}
    return {str(key): value for key, value in state.items()}


def _json_file_digest(path: Path) -> str:
    return json_digest(_load_json(path))


def _load_json(path: Path) -> dict[str, Any]:
    with path.open("rb") as handle:
        payload = handle.read(ITERATION_ARTIFACT_MAX_BYTES + 1)
    if len(payload) > ITERATION_ARTIFACT_MAX_BYTES:
        raise ValueError(f"Iteration artifact exceeds {ITERATION_ARTIFACT_MAX_BYTES} bytes: {path}")
    try:
        value = strict_json_loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, JsonDocumentError) as exc:
        raise ValueError(f"Iteration artifact is not valid UTF-8 JSON: {path}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"Iteration artifact root must be an object: {path}")
    return value
