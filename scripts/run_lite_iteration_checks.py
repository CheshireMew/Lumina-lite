from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.project_iteration import (
    action_result_status,
    iteration_result_to_dict,
    write_project_iteration_artifacts,
)
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.config.loader import load_config
from lumina_lite.config.service import ConfigService
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Lumina Lite automated iteration checks.")
    parser.add_argument("--config", default="config/lumina-lite.toml", help="Path to local Lite config.")
    parser.add_argument("--output-dir", default="outputs/iteration_checks", help="Report output directory.")
    args = parser.parse_args()

    config = load_config(args.config if Path(args.config).exists() else None)
    config = replace(
        config,
        agent=replace(config.agent, workspace_root=ROOT),
    )
    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events,
        recent_turn_limit=config.memory.recent_turn_limit,
        overflow_strategy=config.memory.overflow_strategy,
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        memory=memory,
        providers=ProviderRegistry(config),
        avatar_director=AvatarDirector(events),
    )
    result = runtime.run_project_iteration_checks()
    artifacts = write_project_iteration_artifacts(result, output_dir=args.output_dir, base_dir=ROOT)
    artifact_chain = artifacts["artifact_chain"]
    report_data = iteration_result_to_dict(result)
    print(f"iteration_ok={result.ok}")
    print(f"artifact_chain_ok={artifact_chain['ok']}")
    print(f"json_report={artifacts['json_report']}")
    print(f"markdown_report={artifacts['markdown_report']}")
    print(f"next_task_json={artifacts['next_task_json']}")
    print(f"next_task_markdown={artifacts['next_task_markdown']}")
    print(f"active_task_json={artifacts['active_task_json']}")
    print(f"active_task_markdown={artifacts['active_task_markdown']}")
    print(f"stabilization_report_json={artifacts['stabilization_report_json']}")
    print(f"stabilization_report_markdown={artifacts['stabilization_report_markdown']}")
    print(f"artifact_chain_json={artifacts['artifact_chain_json']}")
    print(f"artifact_chain_markdown={artifacts['artifact_chain_markdown']}")
    print(f"iteration_status_json={artifacts['iteration_status_json']}")
    print(f"iteration_status_markdown={artifacts['iteration_status_markdown']}")
    for check, action_result in result.steps():
        print(f"{check.name}: {action_result_status(action_result)} exit={action_result.exit_code}")
    diagnosis = report_data.get("diagnosis", {})
    next_actions = diagnosis.get("next_actions") or []
    if next_actions:
        print("next_actions:")
        for action in next_actions:
            print(f"- {action}")
    if artifact_chain["issues"]:
        print("artifact_chain_issues:")
        for issue in artifact_chain["issues"]:
            print(f"- {issue}")
    return 0 if result.ok and artifact_chain["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
