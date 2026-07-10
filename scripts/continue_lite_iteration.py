from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lumina_lite.companion.iteration_controller import (
    build_active_task,
    build_iteration_status,
    inspect_next_task_freshness,
    load_next_task,
    verify_iteration_artifact_chain,
    write_active_task_artifact,
    write_artifact_chain_report,
    write_iteration_status_report,
    write_stabilization_report,
)
from scripts.iteration_status import print_iteration_status_summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare the active Lumina Lite iteration task.")
    parser.add_argument("--task", default="outputs/iteration_checks/next_task.json", help="Path to next_task.json.")
    parser.add_argument("--output-dir", default="outputs/iteration_checks", help="Output directory.")
    parser.add_argument("--latest-report", default=None, help="Path to latest.json for stale-task validation.")
    parser.add_argument("--allow-stale", action="store_true", help="Allow rebuilding from a stale next_task.json.")
    args = parser.parse_args()

    next_task = load_next_task(args.task)
    freshness = inspect_next_task_freshness(
        args.task,
        next_task,
        latest_report=args.latest_report,
        base_dir=ROOT,
        require_latest_match=not args.allow_stale,
    )
    print(f"task_fresh={freshness['fresh']}")
    if freshness["issues"]:
        print("freshness_issues:")
        for issue in freshness["issues"]:
            print(f"- {issue}")
    if not freshness["fresh"] and not args.allow_stale:
        print("Refusing to continue from a stale next_task.json. Run `npm run iterate` first or pass --allow-stale.")
        return 2

    active_task = build_active_task(next_task, source_task=args.task)
    json_path, markdown_path = write_active_task_artifact(active_task, output_dir=args.output_dir)
    report_json, report_markdown = write_stabilization_report(active_task, output_dir=args.output_dir)
    artifact_chain = verify_iteration_artifact_chain(
        output_dir=args.output_dir,
        base_dir=ROOT,
        require_latest_match=not args.allow_stale,
    )
    artifact_chain_json, artifact_chain_markdown = write_artifact_chain_report(
        artifact_chain,
        output_dir=args.output_dir,
    )
    iteration_status = build_iteration_status(
        output_dir=args.output_dir,
        base_dir=ROOT,
        require_latest_match=not args.allow_stale,
    )
    iteration_status_json, iteration_status_markdown = write_iteration_status_report(
        iteration_status,
        output_dir=args.output_dir,
    )
    print(f"artifact_chain_ok={artifact_chain['ok']}")
    print(f"active_task_json={json_path}")
    print(f"active_task_markdown={markdown_path}")
    print(f"stabilization_report_json={report_json}")
    print(f"stabilization_report_markdown={report_markdown}")
    print(f"artifact_chain_json={artifact_chain_json}")
    print(f"artifact_chain_markdown={artifact_chain_markdown}")
    print(f"iteration_status_json={iteration_status_json}")
    print(f"iteration_status_markdown={iteration_status_markdown}")
    print_iteration_status_summary(iteration_status)
    if artifact_chain["issues"]:
        print("artifact_chain_issues:")
        for issue in artifact_chain["issues"]:
            print(f"- {issue}")
    return 0 if artifact_chain["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
