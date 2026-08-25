from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from lumina_lite.contracts.context import CompanionContext
from lumina_lite.memory.conversation_history_store import ConversationHistoryStore


def _append(
    store: ConversationHistoryStore,
    *,
    turn_id: str,
    day: int,
    workspace: Path,
    text: str,
    role_metadata: dict[str, object] | None = None,
) -> None:
    store.append_turn(
        context=CompanionContext(
            user_id="user",
            user_name="小林",
            avatar_id="yexi",
            session_id="session",
            turn_id=turn_id,
            workspace_root=str(workspace),
        ),
        user_message=text,
        assistant_message=f"回复：{text}",
        created_at=datetime(2026, 8, day, 12, tzinfo=timezone.utc),
        role_metadata=role_metadata,
    )


def test_history_search_combines_text_date_kind_and_workspace_filters(
    tmp_path: Path,
) -> None:
    store = ConversationHistoryStore(tmp_path / "memory")
    project_a = tmp_path / "project-a"
    project_b = tmp_path / "project-b"
    _append(
        store,
        turn_id="turn_conversation",
        day=20,
        workspace=project_a,
        text="项目进度",
    )
    _append(
        store,
        turn_id="turn_memory",
        day=21,
        workspace=project_a,
        text="记住项目偏好",
        role_metadata={"role_memory_intent": {"action": "create"}},
    )
    _append(
        store,
        turn_id="turn_task_a",
        day=22,
        workspace=project_a,
        text="执行项目测试",
        role_metadata={"role_turn_route": "task"},
    )
    _append(
        store,
        turn_id="turn_task_b",
        day=23,
        workspace=project_b,
        text="执行项目构建",
        role_metadata={"task_result": {"status": "completed"}},
    )

    assert [item["id"] for item in store.search("项目", 10)] == [
        "turn_conversation",
        "turn_memory",
        "turn_task_a",
        "turn_task_b",
    ]
    assert [
        item["id"]
        for item in store.search(
            "项目",
            10,
            date_from="2026-08-21",
            date_to="2026-08-22",
            kind="task",
            workspace_root=str(project_a),
        )
    ] == ["turn_task_a"]
    assert [
        item["id"]
        for item in store.search("", 10, kind="memory")
    ] == ["turn_memory"]
    assert [
        item["id"]
        for item in store.search("", 10, kind="conversation")
    ] == ["turn_conversation"]


def test_history_search_rejects_invalid_filter_ranges(tmp_path: Path) -> None:
    store = ConversationHistoryStore(tmp_path / "memory")

    with pytest.raises(ValueError, match="invalid_history_date_range"):
        store.search("", date_from="2026-08-24", date_to="2026-08-20")
    with pytest.raises(ValueError, match="invalid_history_kind"):
        store.search("", kind="unknown")
