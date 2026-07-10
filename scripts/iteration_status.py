from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lumina_lite.companion.iteration_controller import build_iteration_status, write_iteration_status_report


def print_iteration_status_summary(status: dict[str, object]) -> None:
    print(f"last_iteration_ok={status['last_iteration_ok']}")
    print(f"latest_created_at={status['latest_created_at']}")
    print(f"mode={status['mode']}")
    print(f"status={status['status']}")
    print(f"dirty_path_count={status['dirty_path_count']}")
    print(f"stabilization_item_count={status['stabilization_item_count']}")
    print(f"verified_stabilization_item_count={status['verified_stabilization_item_count']}")
    print(f"stabilization_complete={status.get('stabilization_complete')}")
    print(f"can_start_next_scope={status.get('can_start_next_scope')}")
    failed_checks = status.get("failed_checks") or []
    print(f"failed_check_count={len(failed_checks)}")
    skipped_checks = status.get("skipped_checks") or []
    print(f"skipped_check_count={len(skipped_checks)}")
    print(f"next_action={status['next_action']}")
    issues = status.get("issues") or []
    if issues:
        print("issues:")
        for issue in issues:
            print(f"- {issue}")
    check_statuses = status.get("check_statuses") or []
    if check_statuses:
        print("check_statuses:")
        for check in check_statuses:
            exit_code = check.get("exit_code")
            suffix = f", exit_code={exit_code}" if exit_code is not None else ""
            print(f"- {check.get('name')}: ok={check.get('ok')}, skipped={check.get('skipped')}{suffix}")
    if skipped_checks:
        print("skipped_checks:")
        for check in skipped_checks:
            print(f"- {check}")
    next_scope_blockers = status.get("next_scope_blockers") or []
    if next_scope_blockers:
        print("next_scope_blockers:")
        for blocker in next_scope_blockers:
            print(f"- {blocker}")
    recommended = status.get("recommended_next_step") or {}
    if recommended:
        print("recommended_next_step:")
        print(f"- kind: {recommended.get('kind')}")
        command = recommended.get("command") or []
        if command:
            print(f"- command: {' '.join(str(part) for part in command)}")
        else:
            print("- command: none")
        print(f"- reason: {recommended.get('reason')}")
    candidates = status.get("next_scope_candidates") or []
    if candidates:
        print("next_scope_candidates:")
        for candidate in candidates:
            print(f"- {candidate.get('id')}: {candidate.get('title')}")
    next_item = status.get("next_stabilization_item") or {}
    if next_item:
        print("next_stabilization_item:")
        print(f"- group: {next_item.get('group')}")
        print(f"- status: {next_item.get('status')}")
        print(f"- path_count: {next_item.get('path_count')}")
        print(f"- focus: {next_item.get('focus')}")
        review_command = next_item.get("review_command") or []
        if review_command:
            print(f"- review_command: {' '.join(str(part) for part in review_command)}")
        paths = next_item.get("paths") or []
        if paths:
            print("next_stabilization_paths:")
            for path in paths:
                print(f"- {path}")
    groups = status.get("worktree_groups") or {}
    if groups:
        print("worktree_groups:")
        for name, count in groups.items():
            print(f"- {name}: {count}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect the current Lumina Lite iteration handoff state.")
    parser.add_argument("--output-dir", default="outputs/iteration_checks", help="Iteration artifact directory.")
    parser.add_argument("--allow-stale", action="store_true", help="Do not require next_task.json to match latest.json.")
    args = parser.parse_args()

    status = build_iteration_status(
        output_dir=args.output_dir,
        base_dir=ROOT,
        require_latest_match=not args.allow_stale,
    )
    status_json, status_markdown = write_iteration_status_report(status, output_dir=args.output_dir)
    print(f"iteration_status_ok={status['ok']}")
    print(f"artifact_chain_ok={status['artifact_chain_ok']}")
    print(f"iteration_status_json={status_json}")
    print(f"iteration_status_markdown={status_markdown}")
    print_iteration_status_summary(status)
    return 0 if status["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
