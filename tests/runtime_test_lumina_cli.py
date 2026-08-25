from __future__ import annotations

import os
import time
from pathlib import Path
from uuid import uuid4

import pytest

from lumina_lite.companion.lumina_cli_client import LuminaCliClient
from lumina_lite.subprocess_environment import find_external_executable


def _lumina_cli_root() -> Path:
    configured = str(os.environ.get("LUMINA_CLI_DEV_ROOT") or "").strip()
    return (
        Path(configured)
        if configured
        else Path(__file__).resolve().parents[2] / "Lumina-CLI"
    )


def _require_lumina_cli(monkeypatch: pytest.MonkeyPatch) -> Path:
    root = _lumina_cli_root().resolve()
    required_files = (
        root / "packages" / "cli" / "dist" / "lumina.exe",
        root / "packages" / "coding-agent" / "dist" / "lumina-agent.exe",
        root / "packages" / "cli" / "dist" / "lumina-sandbox.ps1",
    )
    if not all(path.is_file() for path in required_files):
        pytest.skip("complete native Lumina CLI build is not available")
    monkeypatch.setenv("LUMINA_CLI_DEV_ROOT", str(root))
    return root


def _grant(task_id: str, workspace: Path, command: str) -> dict[str, object]:
    return {
        "id": f"grant_{task_id}",
        "workspaceRoots": [str(workspace)],
        "commands": [command],
        "network": False,
        "unattended": False,
        "access": "write",
    }


def _wait_task(
    client: LuminaCliClient,
    task_id: str,
    statuses: set[str],
    *,
    timeout: float = 20.0,
) -> dict[str, object]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        record = client.request("task.get", {"id": task_id})
        if isinstance(record, dict) and record.get("status") in statuses:
            return record
        time.sleep(0.1)
    raise AssertionError(f"task {task_id} did not reach {sorted(statuses)}")


def test_lite_client_observes_real_daemon_execution_and_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _require_lumina_cli(monkeypatch)
    node = find_external_executable("node")
    if not node:
        pytest.skip("Node.js is not available")
    client = LuminaCliClient(client_id=f"lite_test_{uuid4().hex[:12]}")
    workspace = tmp_path.resolve()
    target = workspace / "observable.txt"
    task_id = f"task_lite_{uuid4().hex[:16]}"
    client.request(
        "workspace.grant",
        {"grant": _grant(task_id, workspace, node)},
    )
    created = client.request(
        "task.create",
        {
            "taskId": task_id,
            "spec": {
                "goal": "Create a result visible to Lite",
                "kind": "command",
                "source": "lite",
                "workspaceRoots": [str(workspace)],
                "cwd": str(workspace),
                "command": node,
                "args": [
                    "-e",
                    (
                        "require('node:fs').writeFileSync("
                        f"{str(target)!r}, 'visible')"
                    ),
                ],
                "requiresClient": True,
                "clientId": client.client_id,
                "permissionGrantId": f"grant_{task_id}",
                "verification": [
                    {"kind": "file_exists", "path": target.name}
                ],
            },
        },
    )
    assert created == {"taskId": task_id}
    record = _wait_task(client, task_id, {"completed"})
    assert target.read_text(encoding="utf-8") == "visible"
    assert [
        item["kind"] for item in record["result"]["evidence"]
    ] == ["process_exit", "file_exists"]
    assert any(
        item["path"] == str(target) and item["change"] == "created"
        for item in record["result"]["artifacts"]
    )
    client.request("task.acknowledge", {"id": task_id})
    client.close()


def test_lite_disconnect_waits_for_same_client_and_resumes_without_second_truth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _require_lumina_cli(monkeypatch)
    node = find_external_executable("node")
    if not node:
        pytest.skip("Node.js is not available")
    client_id = f"lite_resume_{uuid4().hex[:12]}"
    first = LuminaCliClient(client_id=client_id)
    task_id = f"task_lite_{uuid4().hex[:16]}"
    target = tmp_path / "resumed.txt"
    first.request(
        "workspace.grant",
        {"grant": _grant(task_id, tmp_path, node)},
    )
    first.request(
        "task.create",
        {
            "taskId": task_id,
            "spec": {
                "goal": "Resume after the Lite client disconnects",
                "kind": "command",
                "source": "lite",
                "workspaceRoots": [str(tmp_path)],
                "cwd": str(tmp_path),
                "command": node,
                "args": [
                    "-e",
                    (
                        "setTimeout(()=>require('node:fs').writeFileSync("
                        f"{str(target)!r}, 'resumed'), 1200)"
                    ),
                ],
                "requiresClient": True,
                "clientId": client_id,
                "permissionGrantId": f"grant_{task_id}",
            },
        },
    )
    _wait_task(first, task_id, {"running"})
    first.close()

    observer = LuminaCliClient(
        client_id=f"lite_observer_{uuid4().hex[:12]}"
    )
    waiting = _wait_task(observer, task_id, {"waiting_client"})
    assert waiting["id"] == task_id
    observer.close()

    # Command tasks need no model secret, so reconnecting the same client
    # resumes from the daemon record directly.
    second = LuminaCliClient(client_id=client_id)
    record = _wait_task(second, task_id, {"completed"})
    assert record["id"] == task_id
    assert target.read_text(encoding="utf-8") == "resumed"
    second.close()
