from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.companion.agent_results import ActionResult, AgentTaskResult
from lumina_lite.companion.agent_task_store import AgentTaskStore
from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.conversation_publisher import MEMORY_WRITE_FAILURE_SPEECH
from lumina_lite.companion.events import EventBus, EventType
from lumina_lite.companion.role.evidence import RoleEvidenceCompiler
from lumina_lite.companion.role.harness import RoleHarness
from lumina_lite.companion.role.models import (
    CharacterState,
    RelationshipState,
    RoleState,
    RoleTendency,
    RoleTendencyEvidence,
    TendencySource,
)
from lumina_lite.companion.role.state_store import (
    MAX_ROLE_EVIDENCE_TURN_ID_CHARACTERS,
    MAX_ROLE_STATE_REVISION,
    MAX_ROLE_TENDENCY_CONTENT_CHARACTERS,
    MAX_ROLE_TENDENCY_ID_CHARACTERS,
    ROLE_STATE_HEADER_PREFIX,
    ROLE_STATE_HEADER_SUFFIX,
    CorruptRoleStateError,
    CuratorTendencyOperation,
    RoleStateRevisionExhaustedError,
    RoleStateStore,
    RoleStateValidationError,
)
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.companion.runtime_service_graph import RuntimeServiceGraph
from lumina_lite.companion.turn_repository import TurnRepository
from lumina_lite.config.models import (
    AgentSection,
    AiSection,
    AppConfig,
    AppSection,
    AudioSection,
    CompanionSection,
    DesktopSection,
    MemorySection,
    ProvidersSection,
)
from lumina_lite.config.service import ConfigService
from lumina_lite.memory.conversation_curator import ConversationCurator
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.llm_scheduler import LLMRequestScheduler
from lumina_lite.providers.registry import ProviderRegistry
from lumina_lite.shutdown import ShutdownDeadline
from tests.runtime_test_support import NoopLLMRequestLifecycle, role_envelope_for


def _memory_items(
    source,
    *,
    include_pending: bool = False,
    include_archived: bool = False,
) -> list[dict[str, object]]:
    statuses = ["active"]
    if include_pending:
        statuses.append("pending")
    if include_archived:
        statuses.extend(("archived", "invalid"))
    items: list[dict[str, object]] = []
    for status in statuses:
        page = 1
        while True:
            result = source.memory_items_page(
                status=status,
                page=page,
                page_size=200,
            )
            raw_items = result.get("items")
            if isinstance(raw_items, list):
                items.extend(
                    dict(item)
                    for item in raw_items
                    if isinstance(item, dict)
                )
            if not result.get("has_next"):
                break
            page += 1
    return sorted(
        items,
        key=lambda item: (
            str(item.get("created_at") or ""),
            str(item.get("id") or ""),
        ),
    )


def _shutdown_runtime(runtime) -> None:
    runtime.request_shutdown()
    runtime.wait_for_shutdown(
        ShutdownDeadline.after_milliseconds(5_000)
    )


EMPTY_CURATION = (
    '{"memory_operations":[],"role_observations":[],"tendency_operations":[]}'
)


def _config(
    tmp_path: Path,
    *,
    agent_mode: str = "chat",
    agent_cli_id: str = "lumina_cli",
    system_prompt: str = "",
) -> AppConfig:
    return AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(
            user_name="小林",
            display_name="夜希",
            system_prompt=system_prompt,
        ),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        agent=AgentSection(
            mode=agent_mode,
            cli_id=agent_cli_id,
            workspace_root=tmp_path / "workspace",
        ),
    )


def _memory(config: AppConfig, events: EventBus | None = None) -> MemoryService:
    return MemoryService(
        store=MarkdownMemoryStore(config.memory.path),
        event_bus=events or EventBus(),
        recent_turn_limit=20,
    )


class QueueProvider(NoopLLMRequestLifecycle):
    provider_id = "growth_v2_queue"
    context_window_tokens = 16_384
    max_output_tokens = 2_048

    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.packs = []

    def generate_reply(self, context, pack) -> str:
        del context
        self.packs.append(pack)
        return self.responses.pop(0)

    def stream_reply(self, context, pack):
        yield self.generate_reply(context, pack)


class CaptureRoleProvider(NoopLLMRequestLifecycle):
    provider_id = "growth_v2_capture"
    context_window_tokens = 16_384
    max_output_tokens = 2_048

    def __init__(self) -> None:
        self.packs = []

    def generate_reply(self, context, pack) -> str:
        del context
        self.packs.append(pack)
        return role_envelope_for(pack, "我在。")

    def stream_reply(self, context, pack):
        yield self.generate_reply(context, pack)


def _curation_response(
    *,
    role_observations: list[dict[str, object]] | None = None,
    tendency_operations: list[dict[str, object]] | None = None,
) -> str:
    return json.dumps(
        {
            "memory_operations": [],
            "role_observations": role_observations or [],
            "tendency_operations": tendency_operations or [],
        },
        ensure_ascii=False,
    )


def test_role_state_v2_starts_neutral_without_preset_personality(tmp_path: Path) -> None:
    store = RoleStateStore(tmp_path / "memory")

    state = store.read()

    assert state.revision == 0
    assert state.character_axes == CharacterState()
    assert state.relationship == RelationshipState()
    assert state.tendencies == ()
    assert "lumina-role-state-v2" in store.path.read_text(encoding="utf-8")
    assert store.audit() == []


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_role_models_and_state_store_never_persist_non_finite_axes(
    tmp_path: Path,
    value: float,
) -> None:
    assert CharacterState.from_dict({"warmth": value}).warmth == 0.0
    assert RelationshipState.from_dict({"trust": value}).trust == 0.0
    store = RoleStateStore(tmp_path / "memory")

    with pytest.raises(ValueError, match="invalid_axis_value"):
        store.set_manual_character_axes(CharacterState(warmth=value))
    with pytest.raises(ValueError, match="invalid_axis_value"):
        store.apply_curator_batch(
            batch_id="batch_non_finite_axis",
            character_target=CharacterState(candor=value),
            relationship_target=None,
            tendency_operations=(),
            evidence=(),
        )

    assert store.read().character_axes == CharacterState()
    assert store.read().revision == 0
    assert store.audit() == []
    assert "NaN" not in store.path.read_text(encoding="utf-8")
    assert "Infinity" not in store.path.read_text(encoding="utf-8")


def test_role_state_revision_exhaustion_preserves_state_and_audit(
    tmp_path: Path,
) -> None:
    store = RoleStateStore(tmp_path / "memory")
    payload = RoleState(revision=MAX_ROLE_STATE_REVISION).to_dict()
    source = (
        f"{ROLE_STATE_HEADER_PREFIX}"
        f"{json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}"
        f"{ROLE_STATE_HEADER_SUFFIX}\n\n# Role State v2\n"
    ).encode("utf-8")
    store.path.write_bytes(source)

    assert store.reload_from_disk().revision == MAX_ROLE_STATE_REVISION
    with pytest.raises(
        RoleStateRevisionExhaustedError,
        match="revision_exhausted",
    ):
        store.save_manual_tendency("不能在修订号耗尽后覆盖真源。")

    assert store.path.read_bytes() == source
    assert not store.audit_path.exists()


def test_role_state_mutations_apply_the_same_strict_item_boundaries(
    tmp_path: Path,
) -> None:
    store = RoleStateStore(tmp_path / "memory")

    with pytest.raises(RoleStateValidationError, match="content_too_long"):
        store.save_manual_tendency(
            "过" * (MAX_ROLE_TENDENCY_CONTENT_CHARACTERS + 1)
        )
    with pytest.raises(RoleStateValidationError, match="id_too_long"):
        store.save_manual_tendency(
            "有效内容",
            tendency_id="x" * (MAX_ROLE_TENDENCY_ID_CHARACTERS + 1),
        )
    with pytest.raises(ValueError, match="invalid_axis_value"):
        store.set_manual_character_axes(CharacterState(warmth=1.01))
    with pytest.raises(ValueError, match="invalid_tendency_confidence"):
        store.apply_curator_batch(
            batch_id="batch_bad_confidence",
            character_target=None,
            relationship_target=None,
            tendency_operations=(
                CuratorTendencyOperation(
                    action="create",
                    content="无效置信度不能被静默裁剪。",
                    confidence=1.01,
                    evidence=(RoleTendencyEvidence("turn_1", "user"),),
                    evidence_mode="explicit",
                ),
            ),
            evidence=(RoleTendencyEvidence("turn_1", "user"),),
        )
    with pytest.raises(
        RoleStateValidationError,
        match="invalid_tendency_evidence",
    ):
        store.apply_curator_batch(
            batch_id="batch_bad_evidence",
            character_target=None,
            relationship_target=None,
            tendency_operations=(),
            evidence=(
                RoleTendencyEvidence(
                    "x" * (MAX_ROLE_EVIDENCE_TURN_ID_CHARACTERS + 1),
                    "user",
                ),
            ),
        )

    assert store.read() == RoleState()
    assert store.audit() == []


def test_manual_edit_cannot_convert_a_curator_tendency(
    tmp_path: Path,
) -> None:
    store = RoleStateStore(tmp_path / "memory")
    created = store.apply_curator_batch(
        batch_id="batch_curator_tendency",
        character_target=None,
        relationship_target=None,
        tendency_operations=(
            CuratorTendencyOperation(
                action="create",
                tendency_id="curator_original",
                content="这是后台学到的倾向。",
                confidence=0.8,
                evidence=(RoleTendencyEvidence("turn_1", "user"),),
                evidence_mode="explicit",
            ),
        ),
        evidence=(RoleTendencyEvidence("turn_1", "user"),),
    )
    assert created.tendencies[0].source is TendencySource.CURATOR
    before_source = store.path.read_bytes()
    before_audit = store.audit_path.read_bytes()

    with pytest.raises(
        RoleStateValidationError,
        match="curator_tendency_cannot_be_saved_as_manual",
    ):
        store.save_manual_tendency(
            "不能借编辑入口改变来源。",
            tendency_id="curator_original",
        )

    assert store.path.read_bytes() == before_source
    assert store.audit_path.read_bytes() == before_audit
    assert store.read().tendencies[0].source is TendencySource.CURATOR


def test_role_state_rejects_naive_or_reversed_tendency_timestamps(
    tmp_path: Path,
) -> None:
    store = RoleStateStore(tmp_path / "memory")
    base_tendency = RoleTendency(
        id="manual_timestamp",
        content="时间必须是带时区且单调的。",
        source=TendencySource.MANUAL,
        created_at="2026-07-28T12:00:00+00:00",
        updated_at="2026-07-28T12:00:01+00:00",
    ).to_dict()
    for created_at, updated_at in (
        ("2026-07-28T12:00:00", "2026-07-28T12:00:01+00:00"),
        ("2026-07-28T12:00:02+00:00", "2026-07-28T12:00:01+00:00"),
    ):
        payload = RoleState(revision=1).to_dict()
        payload["tendencies"] = [
            {
                **base_tendency,
                "created_at": created_at,
                "updated_at": updated_at,
            }
        ]
        source = (
            f"{ROLE_STATE_HEADER_PREFIX}"
            f"{json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}"
            f"{ROLE_STATE_HEADER_SUFFIX}\n"
        ).encode("utf-8")
        store.path.write_bytes(source)

        assert store.reload_from_disk() == RoleState()
        assert store.corruption_status()[0]["reason_code"] in {
            "invalid_tendency",
            "invalid_tendency_timestamp",
        }
        assert store.path.read_bytes() == source


@pytest.mark.parametrize(
    ("case", "reason_code"),
    [
        ("revision_text", "invalid_revision"),
        ("revision_huge", "invalid_revision"),
        ("unknown_tendency", "invalid_tendency"),
        ("unknown_root_field", "invalid_state_fields"),
        ("unknown_tendency_field", "invalid_tendency_fields"),
        ("invalid_header", "invalid_header"),
    ],
)
def test_corrupt_role_state_is_diagnosed_and_never_overwritten(
    tmp_path: Path,
    case: str,
    reason_code: str,
) -> None:
    store = RoleStateStore(tmp_path / "memory")
    assert store.read().revision == 0
    payload: dict[str, object] = {
        "revision": 1,
        "character_axes": {},
        "relationship": {},
        "tendencies": [],
    }
    if case == "revision_text":
        payload["revision"] = "x"
    elif case == "revision_huge":
        payload["revision"] = 10**100
    elif case == "unknown_tendency":
        payload["tendencies"] = [
            {
                "id": "tendency_corrupt",
                "content": "未知来源不能被静默丢弃。",
                "source": "unknown",
                "status": "active",
                "confidence": 1.0,
                "evidence": [],
                "created_at": "",
                "updated_at": "",
            }
        ]
    elif case == "unknown_root_field":
        payload["legacy_personality"] = {}
    elif case == "unknown_tendency_field":
        payload["tendencies"] = [
            {
                "id": "tendency_corrupt",
                "content": "旧字段不能被静默接纳。",
                "source": "manual",
                "status": "active",
                "confidence": 1.0,
                "evidence": [],
                "created_at": "",
                "updated_at": "",
                "legacy_weight": 1,
            }
        ]
    bad_source = (
        "not-a-role-state-header\n"
        if case == "invalid_header"
        else (
            f"{ROLE_STATE_HEADER_PREFIX}"
            f"{json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}"
            f"{ROLE_STATE_HEADER_SUFFIX}\n"
        )
    ).encode("utf-8")
    store.path.write_bytes(bad_source)

    assert store.read() == RoleState()
    assert store.corruption_status() == [
        {
            "path": str(store.path),
            "reason_code": reason_code,
        }
    ]
    with pytest.raises(CorruptRoleStateError):
        store.save_manual_tendency("这次保存不能覆盖损坏的人格真源。")

    assert store.path.read_bytes() == bad_source


def test_oversized_role_state_is_isolated_and_oversized_audit_rotates(
    tmp_path: Path,
) -> None:
    from lumina_lite.memory.storage_boundaries import (
        MAX_ROLE_AUDIT_FILE_BYTES,
        MAX_ROLE_STATE_FILE_BYTES,
    )

    state_store = RoleStateStore(tmp_path / "state-memory")
    with state_store.path.open("wb") as handle:
        handle.write(b"original-role-state")
        handle.truncate(MAX_ROLE_STATE_FILE_BYTES + 1)
    state_size = state_store.path.stat().st_size

    assert state_store.reload_from_disk() == RoleState()
    assert state_store.corruption_status() == [
        {
            "path": str(state_store.path),
            "reason_code": "source_too_large",
            "observed_bytes": state_size,
            "limit_bytes": MAX_ROLE_STATE_FILE_BYTES,
        }
    ]
    with pytest.raises(CorruptRoleStateError):
        state_store.save_manual_tendency(
            "超限人格真源存在时不能写入新倾向。"
        )
    assert state_store.path.stat().st_size == state_size

    audit_store = RoleStateStore(tmp_path / "audit-memory")
    original_state = audit_store.path.read_bytes()
    audit_store.audit_path.parent.mkdir(parents=True, exist_ok=True)
    with audit_store.audit_path.open("wb") as handle:
        handle.write(b'{"operation":"original"}\n')
        handle.truncate(MAX_ROLE_AUDIT_FILE_BYTES + 1)
    audit_size = audit_store.audit_path.stat().st_size

    assert audit_store.audit() == []
    assert audit_store.corruption_status() == [
        {
            "path": str(audit_store.audit_path),
            "reason_code": "source_too_large",
            "observed_bytes": audit_size,
            "limit_bytes": MAX_ROLE_AUDIT_FILE_BYTES,
        }
    ]
    updated = audit_store.set_manual_character_axes(
        CharacterState(warmth=0.5)
    )
    assert updated.character_axes.warmth == 0.5
    assert audit_store.path.read_bytes() != original_state
    archived_audits = list(
        (audit_store.audit_path.parent / "archive").glob("*.jsonl")
    )
    assert len(archived_audits) == 1
    assert archived_audits[0].stat().st_size == audit_size
    assert audit_store.audit_path.stat().st_size < (
        MAX_ROLE_AUDIT_FILE_BYTES
    )
    assert audit_store.corruption_status() == []


def test_corrupt_role_audit_keeps_valid_records_but_blocks_future_commits(
    tmp_path: Path,
) -> None:
    store = RoleStateStore(tmp_path / "memory")
    valid = {"operation_id": "role_op_existing", "operation": "existing"}
    source = (
        json.dumps(valid).encode("utf-8")
        + b"\n"
        + b"\xff\n"
        + b'{"operation_id":'
    )
    store.audit_path.write_bytes(source)
    original_state = store.path.read_bytes()

    assert store.audit() == [valid]
    assert store.corruption_status() == [
        {
            "path": str(store.audit_path),
            "reason_code": "invalid_utf8",
            "line": 2,
        },
        {
            "path": str(store.audit_path),
            "reason_code": "truncated_json",
            "line": 3,
        },
    ]
    with pytest.raises(CorruptRoleStateError):
        store.save_manual_tendency("不能向损坏审计继续追加。")

    assert store.path.read_bytes() == original_state
    assert store.audit_path.read_bytes() == source


def test_role_audit_append_cache_revalidates_external_corruption(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lumina_lite.companion.role.state_store as state_module

    store = RoleStateStore(tmp_path / "memory")
    bounded_reads = 0
    original_read = state_module.read_bounded_bytes

    def counted_read(path: Path, *, max_bytes: int) -> bytes:
        nonlocal bounded_reads
        if path == store.audit_path:
            bounded_reads += 1
        return original_read(path, max_bytes=max_bytes)

    monkeypatch.setattr(state_module, "read_bounded_bytes", counted_read)
    for index in range(40):
        store.save_manual_tendency(
            f"人工倾向 {index}",
            tendency_id=f"tendency_manual_{index}",
        )

    assert len(store.audit()) == 40
    assert bounded_reads == 1

    store.audit_path.write_bytes(b'{"operation_id":')
    assert store.corruption_status() == [
        {
            "path": str(store.audit_path),
            "reason_code": "truncated_json",
            "line": 1,
        }
    ]
    assert bounded_reads == 2


@pytest.mark.parametrize("field", ["axis", "confidence"])
def test_curator_rejects_non_finite_growth_without_advancing_cursor(
    tmp_path: Path,
    field: str,
) -> None:
    config = _config(tmp_path)
    memory = _memory(config)
    context = CompanionContext("user", "小林", "yexi", "session")
    turn_id = memory.turns.record_completed(
        context=context,
        user_message="以后请更直接一点。",
        assistant_message="明白。",
        role_metadata={"role_dialogue_act": "respond"},
    )
    role_observations: list[dict[str, object]] = []
    tendency_operations: list[dict[str, object]] = []
    if field == "axis":
        role_observations.append(
            {
                "character_axes": {"candor": float("nan")},
                "relationship": {},
                "evidence_mode": "explicit",
                "evidence": [{"turn_id": turn_id, "role": "user"}],
                "reason": "用户明确要求更直接",
            }
        )
    else:
        tendency_operations.append(
            {
                "action": "create",
                "content": "回答时先说结论。",
                "confidence": float("inf"),
                "evidence_mode": "explicit",
                "evidence": [{"turn_id": turn_id, "role": "user"}],
            }
        )
    response = json.dumps(
        {
            "memory_operations": [],
            "role_observations": role_observations,
            "tendency_operations": tendency_operations,
        }
    )
    role_state = RoleStateStore(memory.root)
    curator = ConversationCurator(
        memory=memory,
        role_state=role_state,
        provider=QueueProvider([response]),
        scheduler=LLMRequestScheduler(),
    )

    assert curator.process_available(context, force=True) == 0
    assert curator.pending_turn_count() == 1
    assert role_state.read().revision == 0
    assert role_state.read().character_axes == CharacterState()
    assert role_state.read().tendencies == ()
    assert role_state.audit() == []


def test_twenty_completed_turns_flow_from_repository_into_single_curator_batch(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    memory = _memory(config)
    repository = TurnRepository(memory.turns)
    for index in range(20):
        context = CompanionContext(
            "user",
            "小林",
            "yexi",
            "session",
            turn_id=f"turn_repository_{index}",
        )
        repository.begin(context, f"用户回合 {index}")
        assert repository.complete(
            context,
            f"角色回复 {index}",
            role_metadata={"role_dialogue_act": "respond"},
        )
    provider = QueueProvider([EMPTY_CURATION])
    curator = ConversationCurator(
        memory=memory,
        role_state=RoleStateStore(memory.root),
        provider=provider,
        scheduler=LLMRequestScheduler(),
    )

    assert curator.process_available(context, force=False) == 20
    payload = json.loads(provider.packs[0].user_message)
    assert len(payload["turns"]) == 20
    assert payload["turns"][0]["user"] == "用户回合 0"
    assert payload["turns"][-1]["assistant"] == "角色回复 19"
    assert curator.pending_turn_count() == 0


def test_curator_requires_three_implicit_user_turns_and_next_role_request_reads_growth(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    memory = _memory(config)
    context = CompanionContext("user", "小林", "yexi", "session")
    explicit_turn = memory.turns.record_completed(
        context=context,
        user_message="你刚才说得太绕了，以后直接一点。",
        assistant_message="知道了。",
        role_metadata={"role_dialogue_act": "respond"},
    )
    provider = QueueProvider(
        [
            _curation_response(
                role_observations=[
                    {
                        "character_axes": {"candor": 1.0},
                        "relationship": {},
                        "evidence_mode": "explicit",
                        "evidence": [{"turn_id": explicit_turn, "role": "user"}],
                        "reason": "用户明确要求更直接",
                    }
                ],
                tendency_operations=[
                    {
                        "action": "create",
                        "content": "回答时更直接地给出真实意见。",
                        "confidence": 0.9,
                        "evidence_mode": "explicit",
                        "evidence": [{"turn_id": explicit_turn, "role": "user"}],
                    }
                ],
            )
        ]
    )
    role_state = RoleStateStore(memory.root)
    curator = ConversationCurator(
        memory=memory,
        role_state=role_state,
        provider=provider,
        scheduler=LLMRequestScheduler(),
    )

    assert curator.process_available(context, force=True) == 1
    assert role_state.read().character_axes.candor == 0.05
    assert [item.content for item in role_state.read().tendencies] == [
        "回答时更直接地给出真实意见。"
    ]

    implicit_turns = [
        memory.turns.record_completed(
            context=context,
            user_message=f"第 {index} 次：这种直接说结论的方式很好。",
            assistant_message="明白。",
            role_metadata={"role_dialogue_act": "respond"},
        )
        for index in range(1, 3)
    ]
    provider.responses.append(
        _curation_response(
            role_observations=[
                {
                    "character_axes": {"warmth": 1.0},
                    "relationship": {},
                    "evidence_mode": "implicit",
                    "evidence": [
                        {"turn_id": turn_id, "role": "user"}
                        for turn_id in implicit_turns
                    ],
                    "reason": "只有两个隐式信号",
                }
            ]
        )
    )

    assert curator.process_available(context, force=True) == 0
    assert role_state.read().character_axes.warmth == 0.0
    third_turn = memory.turns.record_completed(
        context=context,
        user_message="第 3 次：这种直接说结论的方式很好。",
        assistant_message="明白。",
        role_metadata={"role_dialogue_act": "respond"},
    )
    provider.responses.append(
        _curation_response(
            role_observations=[
                {
                    "character_axes": {"warmth": 1.0},
                    "relationship": {"trust": 1.0},
                    "evidence_mode": "implicit",
                    "evidence": [
                        {"turn_id": turn_id, "role": "user"}
                        for turn_id in (*implicit_turns, third_turn)
                    ],
                    "reason": "三个独立回合方向一致",
                }
            ]
        )
    )

    assert curator.process_available(context, force=True) == 3
    assert role_state.read().character_axes.warmth == 0.05
    assert role_state.read().relationship.trust == 0.02

    capture = CaptureRoleProvider()
    providers = ProviderRegistry(config)
    providers.llm = capture
    harness = RoleHarness(
        memory=memory,
        providers=providers,
        display_name="夜希",
        user_name="小林",
        identity_notes="请始终使用简体中文。",
        state_store=role_state,
    )
    harness.respond(context, user_message="继续聊吧", fallback="我在。")
    request_state = json.loads(capture.packs[-1].companion_state)

    assert request_state["identity"] == {
        "companion_name": "夜希",
        "user_name": "小林",
        "user_system_prompt": "请始终使用简体中文。",
    }
    assert request_state["character_axes"]["warmth"] == 0.05
    assert request_state["relationship_state"]["trust"] == 0.02
    assert request_state["learned_tendencies"][0]["content"] == "回答时更直接地给出真实意见。"


def test_curator_batch_failure_rolls_back_disk_and_live_caches(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config = _config(tmp_path)
    events = EventBus()
    published: list[EventType] = []
    events.subscribe(lambda event: published.append(event.type))
    memory = _memory(config, events)
    context = CompanionContext("user", "小林", "yexi", "session")
    turn_id = memory.turns.record_completed(
        context=context,
        user_message="以后请先给结论。",
        assistant_message="明白。",
        role_metadata={"role_dialogue_act": "respond"},
    )
    response = json.dumps(
        {
            "memory_operations": [
                {
                    "action": "create",
                    "category": "preference",
                    "content": "用户偏好回复先给结论。",
                    "scope_kind": "global",
                    "evidence": [{"turn_id": turn_id, "role": "user"}],
                    "reason": "用户明确提出长期偏好",
                }
            ],
            "role_observations": [
                {
                    "character_axes": {"candor": 1.0},
                    "relationship": {},
                    "evidence_mode": "explicit",
                    "evidence": [{"turn_id": turn_id, "role": "user"}],
                    "reason": "用户明确要求直接",
                }
            ],
            "tendency_operations": [],
        },
        ensure_ascii=False,
    )
    role_state = RoleStateStore(memory.root)
    curator = ConversationCurator(
        memory=memory,
        role_state=role_state,
        provider=QueueProvider([response]),
        scheduler=LLMRequestScheduler(),
    )
    monkeypatch.setattr(
        curator._state,
        "write",
        lambda _state: (_ for _ in ()).throw(OSError("cursor write failed")),
    )

    assert curator.process_available(context, force=True) == 0
    assert _memory_items(memory,include_archived=True) == []
    assert memory.memory_audit() == []
    assert role_state.read() == role_state.reload_from_disk()
    assert role_state.read().character_axes == CharacterState()
    assert role_state.audit() == []
    assert curator.pending_turn_count() == 1
    assert EventType.MEMORY_ITEM_CREATED not in published


def test_manual_personality_survives_batches_and_slider_baseline_keeps_growing(
    tmp_path: Path,
) -> None:
    store = RoleStateStore(tmp_path / "memory")
    manual = store.save_manual_tendency("遇到分歧时诚实表达，不假装同意。")
    store.set_manual_character_axes(CharacterState(warmth=0.4, candor=0.6))

    for index in range(2):
        state = store.apply_curator_batch(
            batch_id=f"batch_manual_{index}",
            character_target=CharacterState(warmth=1.0, candor=1.0),
            relationship_target=RelationshipState(trust=1.0),
            tendency_operations=(),
            evidence=(RoleTendencyEvidence(f"turn_{index}", "user"),),
        )

    assert state.character_axes.warmth == 0.5
    assert state.character_axes.candor == 0.7
    assert state.relationship.trust == 0.04
    assert state.tendencies[0].id == manual.id
    assert state.tendencies[0].content == manual.content
    assert state.tendencies[0].confidence == 1.0

    with pytest.raises(ValueError, match="manual_tendency"):
        store.apply_curator_batch(
            batch_id="batch_illegal_manual_update",
            character_target=None,
            relationship_target=None,
            tendency_operations=(
                CuratorTendencyOperation(
                    action="update",
                    tendency_id=manual.id,
                    content="后台试图覆盖人工人格",
                    confidence=0.2,
                    evidence=(RoleTendencyEvidence("turn_9", "user"),),
                    evidence_mode="explicit",
                ),
            ),
            evidence=(RoleTendencyEvidence("turn_9", "user"),),
        )
    assert store.read().tendencies[0].content == manual.content

    reset = store.reset_automatic_growth()
    assert reset.character_axes == CharacterState()
    assert reset.relationship == RelationshipState()
    assert reset.tendencies[0].content == manual.content
    assert reset.tendencies[0].status.value == "active"


def test_avatar_and_display_name_changes_keep_role_and_memory_state(tmp_path: Path) -> None:
    config = _config(tmp_path)
    events = EventBus()
    memory = _memory(config, events)
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )
    runtime.set_manual_character_axes({"warmth": 0.55, "candor": 0.4})
    runtime.save_manual_role_tendency("在用户需要意见时给出真实判断。")
    memory_id = runtime.create_memory_item(
        category="preference",
        content="用户偏好简体中文。",
    )
    before = runtime.role_state_snapshot()

    runtime.apply_config_patch(
        {"companion": {"avatar_id": "default", "display_name": "小夜"}},
        persist=False,
    )

    assert runtime.role_state_snapshot() == before
    assert _memory_items(runtime,)[0]["id"] == memory_id
    assert runtime.config.companion.avatar_id == "default"
    assert runtime.config.companion.display_name == "小夜"
    _shutdown_runtime(runtime)


def test_workspace_memory_isolation_and_task_context_filtering(tmp_path: Path) -> None:
    config = _config(tmp_path)
    memory = _memory(config)
    workspace_a = tmp_path / "workspace-a"
    workspace_b = tmp_path / "workspace-b"
    profile_id = memory.create_memory_item(
        category="profile",
        content="用户长期从事桌面应用开发。",
        source="manual",
    )
    instruction_a = memory.create_memory_item(
        category="instruction",
        content="项目约束：不要删除工作区现有文件。",
        source="manual",
        scope_kind="workspace",
        workspace_root=workspace_a,
    )
    instruction_b = memory.create_memory_item(
        category="instruction",
        content="项目约束：输出文件统一放在 dist 目录。",
        source="manual",
        scope_kind="workspace",
        workspace_root=workspace_b,
    )
    artifact_preference = memory.create_memory_item(
        category="preference",
        content="产物偏好：输出 Markdown 文档。",
        source="manual",
    )
    personal_preference = memory.create_memory_item(
        category="preference",
        content="用户喜欢红茶。",
        source="manual",
    )

    evidence_a = {
        item.evidence_id
        for item in RoleEvidenceCompiler(memory, workspace_root=workspace_a).evidence_for(
            "继续项目"
        )
    }
    evidence_b = {
        item.evidence_id
        for item in RoleEvidenceCompiler(memory, workspace_root=workspace_b).evidence_for(
            "继续项目"
        )
    }
    task_sources_a = memory.task_execution_context_sources(
        workspace_root=workspace_a
    )

    assert profile_id in evidence_a and profile_id in evidence_b
    assert instruction_a in evidence_a and instruction_a not in evidence_b
    assert instruction_b in evidence_b and instruction_b not in evidence_a
    assert set(task_sources_a) == {instruction_a, artifact_preference}
    assert personal_preference not in task_sources_a
    assert profile_id not in task_sources_a


class MemoryIntentProvider(NoopLLMRequestLifecycle):
    provider_id = "growth_v2_memory_intent"
    context_window_tokens = 16_384
    max_output_tokens = 2_048

    def __init__(self) -> None:
        self.intent: dict[str, object] | None = {
            "action": "create",
            "category": "preference",
            "memory_id": "",
            "content": "用户偏好回复先给结论。",
            "scope_kind": "global",
            "source_refs": ["current_message"],
        }
        self.packs = []

    def generate_reply(self, context, pack) -> str:
        del context
        if "唯一的后台对话整理器" in pack.system_prompt:
            return EMPTY_CURATION
        self.packs.append(pack)
        return role_envelope_for(
            pack,
            "好，我会记住你希望先听结论。",
            memory_intent=self.intent,
        )

    def stream_reply(self, context, pack):
        yield self.generate_reply(context, pack)


def test_memory_intent_runs_history_markdown_index_and_next_turn_chain(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    events = EventBus()
    event_order: list[EventType] = []
    events.subscribe(lambda event: event_order.append(event.type))
    memory = _memory(config, events)
    providers = ProviderRegistry(config)
    provider = MemoryIntentProvider()
    providers.llm = provider
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )

    runtime.submit_user_text("请记住：我希望回复先给结论。")
    item = _memory_items(runtime,)[0]
    item_path = (
        config.memory.path
        / "items"
        / "preference"
        / f"{item['id']}.md"
    )
    index_text = (
        config.memory.path
        / "index"
        / "items"
        / "preference"
        / f"{item['id']}.json"
    ).read_text(encoding="utf-8")

    assert event_order.index(EventType.MEMORY_TURN_RECORDED) < event_order.index(
        EventType.MEMORY_ITEM_CREATED
    ) < event_order.index(EventType.ASSISTANT_MESSAGE_FINISHED)
    assert item_path.is_file()
    assert str(item["id"]) in index_text
    assert item["evidence"] and item["evidence"][0]["role"] == "user"

    provider.intent = None
    runtime.submit_user_text("那以后怎么回答我？")
    role_context = json.loads(provider.packs[-1].companion_state)
    assert any(
        source["content"] == "用户偏好回复先给结论。"
        for source in role_context["sources"]["memory"]
    )
    _shutdown_runtime(runtime)


def test_memory_write_failure_changes_visible_reply_and_persisted_history(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config = _config(tmp_path)
    events = EventBus()
    visible: list[str] = []
    events.subscribe(
        lambda event: visible.append(str(event.payload.get("content") or ""))
        if event.type is EventType.ASSISTANT_MESSAGE_FINISHED
        else None
    )
    memory = _memory(config, events)
    providers = ProviderRegistry(config)
    providers.llm = MemoryIntentProvider()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )
    monkeypatch.setattr(
        memory,
        "create_memory_item",
        lambda **_kwargs: (_ for _ in ()).throw(OSError("disk full")),
    )

    runtime.submit_user_text("请记住：我希望回复先给结论。")

    assert visible[-1] == MEMORY_WRITE_FAILURE_SPEECH
    assert memory.list_recent_turns(1)[0]["assistant_message"] == MEMORY_WRITE_FAILURE_SPEECH
    assert _memory_items(memory,) == []
    _shutdown_runtime(runtime)


@pytest.mark.parametrize("memory_write_fails", [False, True])
def test_memory_intent_and_history_terminal_failures_rollback_without_phantoms(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    memory_write_fails: bool,
) -> None:
    config = _config(tmp_path)
    events = EventBus()
    observed: list[EventType] = []
    events.subscribe(lambda event: observed.append(event.type))
    memory = _memory(config, events)
    providers = ProviderRegistry(config)
    providers.llm = MemoryIntentProvider()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )
    if memory_write_fails:
        monkeypatch.setattr(
            memory,
            "create_memory_item",
            lambda **_kwargs: (
                _ for _ in ()
            ).throw(OSError("memory write unavailable")),
        )
    monkeypatch.setattr(
        memory.turns._history,
        "complete_turn",
        lambda *_args, **_kwargs: (
            _ for _ in ()
        ).throw(OSError("history completion unavailable")),
    )

    try:
        runtime.submit_user_text("请记住：我希望回复先给结论。")

        assert _memory_items(memory,include_archived=True) == []
        turn = memory.list_recent_turns(1)[0]
        assert turn["status"] == "failed"
        assert turn["assistant_message"] == ""
        assert EventType.MEMORY_ITEM_CREATED not in observed
        assert EventType.ASSISTANT_MESSAGE_FINISHED not in observed
        assert EventType.TURN_FAILED in observed
    finally:
        _shutdown_runtime(runtime)


def test_memory_audit_failure_never_changes_markdown_operation_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _config(tmp_path)
    events = EventBus()
    observed: list[EventType] = []
    events.subscribe(lambda event: observed.append(event.type))
    memory = _memory(config, events)
    pending_ids = [
        memory.create_memory_item(
            category="preference",
            content=f"待确认偏好 {index}",
            status="pending",
        )
        for index in range(2)
    ]
    archive_ids = [
        memory.create_memory_item(
            category="instruction",
            content=f"待归档约定 {index}",
            status="pending",
        )
        for index in range(2)
    ]
    monkeypatch.setattr(
        memory.items._audit,
        "append",
        lambda _record: (_ for _ in ()).throw(OSError("audit unavailable")),
    )

    created_id = memory.create_memory_item(
        category="profile",
        content="审计故障时仍应提交 Markdown 真源。",
    )
    confirmed = memory.confirm_pending_memories(category="preference")
    archived = memory.archive_pending_memories(category="instruction")

    reloaded = _memory(config, EventBus())
    by_id = {
        str(item["id"]): item
        for item in _memory_items(reloaded,
            include_pending=True,
            include_archived=True,
        )
    }
    assert by_id[created_id]["status"] == "active"
    assert {str(item["id"]) for item in confirmed} == set(pending_ids)
    assert {str(item["id"]) for item in archived} == set(archive_ids)
    assert all(by_id[memory_id]["status"] == "active" for memory_id in pending_ids)
    assert all(by_id[memory_id]["status"] == "archived" for memory_id in archive_ids)
    assert EventType.MEMORY_ITEM_CREATED in observed
    assert observed.count(EventType.MEMORY_ITEM_CONFIRMED) >= 2
    assert observed.count(EventType.MEMORY_ITEM_ARCHIVED) >= 2


def test_corrupt_markdown_memory_is_visible_but_never_activated(
    tmp_path: Path,
) -> None:
    from lumina_lite.memory.markdown_store import (
        MEMORY_HEADER_PREFIX,
        MEMORY_HEADER_SUFFIX,
    )

    config = _config(tmp_path)
    memory = _memory(config, EventBus())
    corruptions = (
        ("invalid_status", lambda metadata: metadata.update(status="archived_typo")),
        ("invalid_time", lambda metadata: metadata.update(created_at="not-a-time")),
        ("empty_content", lambda _metadata: None),
    )
    corrupted_ids: list[str] = []
    for label, mutate in corruptions:
        memory_id = memory.create_memory_item(
            category="profile",
            content=f"不应进入上下文的损坏记忆 {label}",
        )
        corrupted_ids.append(memory_id)
        path = config.memory.path / "items" / "profile" / f"{memory_id}.md"
        first_line, _separator, content = path.read_text(
            encoding="utf-8"
        ).partition("\n")
        metadata = json.loads(
            first_line[
                len(MEMORY_HEADER_PREFIX) : -len(MEMORY_HEADER_SUFFIX)
            ]
        )
        mutate(metadata)
        next_content = "" if label == "empty_content" else content.strip()
        path.write_text(
            f"{MEMORY_HEADER_PREFIX}"
            f"{json.dumps(metadata, ensure_ascii=False, separators=(',', ':'))}"
            f"{MEMORY_HEADER_SUFFIX}\n\n{next_content}\n",
            encoding="utf-8",
        )

    memory.reload_from_disk()
    visible = _memory_items(memory,
        include_pending=True,
        include_archived=True,
    )
    corrupt_items = [
        item for item in visible if str(item.get("id") or "") in corrupted_ids
    ]
    context = memory.build_memory_context_pack("").full_text()

    assert len(corrupt_items) == 3
    assert all(item["status"] == "invalid" for item in corrupt_items)
    assert all("已隔离" in str(item["explanation"]) for item in corrupt_items)
    assert "不应进入上下文的损坏记忆" not in context
    with pytest.raises(ValueError, match="must not be empty"):
        memory.create_memory_item(category="profile", content="   ")


def test_clear_history_rolls_back_every_day_when_one_write_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import datetime, timezone

    import lumina_lite.memory.conversation_history_store as history_module

    config = _config(tmp_path)
    memory = _memory(config, EventBus())
    for index, timestamp in enumerate(
        (
            datetime(2026, 7, 20, 10, tzinfo=timezone.utc),
            datetime(2026, 7, 21, 10, tzinfo=timezone.utc),
        ),
        start=1,
    ):
        memory.turns._history.append_turn(
            context=CompanionContext(
                user_id="tester",
                user_name="Tester",
                avatar_id="yexi",
                session_id="history-clear",
                turn_id=f"turn_clear_{index}",
            ),
            user_message=f"user {index}",
            assistant_message=f"assistant {index}",
            created_at=timestamp,
        )
    before = memory.list_recent_turns(10)
    original_replace = history_module.os.replace
    calls = 0

    def fail_second_move(source, destination):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("second history move failed")
        return original_replace(source, destination)

    monkeypatch.setattr(history_module.os, "replace", fail_second_move)
    with pytest.raises(OSError, match="second history move failed"):
        memory.clear_history()

    assert memory.list_recent_turns(10) == before
    monkeypatch.setattr(history_module.os, "replace", original_replace)
    assert memory.clear_history() == 2
    assert memory.list_recent_turns(10) == []
    assert list((config.memory.path / "history").glob("*.jsonl")) == []
    assert len(
        list(
            (config.memory.path / "history" / "archive").glob(
                "cleared-*/*.jsonl"
            )
        )
    ) == 2


class TaskPrivacyProvider(NoopLLMRequestLifecycle):
    provider_id = "growth_v2_task_privacy"
    context_window_tokens = 16_384
    max_output_tokens = 2_048

    def __init__(self, source_ids: list[str]) -> None:
        self.source_ids = source_ids

    def generate_reply(self, context, pack) -> str:
        del context
        if "唯一的后台对话整理器" in pack.system_prompt:
            return EMPTY_CURATION
        if pack.request_purpose == "runtime_event_turn":
            return role_envelope_for(pack, "任务已经结束。")
        return role_envelope_for(
            pack,
            "我来处理。",
            route="task",
            dialogue_act="task_ack",
            task={
                "goal": "创建项目说明",
                "instructions": "在授权工作区创建说明文档。",
                "relevant_context": [
                    {"source": "current_message", "content": "模型伪造内容"},
                    *[
                        {"source": source_id, "content": "模型伪造内容"}
                        for source_id in self.source_ids
                    ],
                ],
                "constraints": [],
                "expected_outputs": ["README.md"],
                "missing_inputs": [],
            },
        )

    def stream_reply(self, context, pack):
        yield self.generate_reply(context, pack)


def test_real_cli_request_excludes_personality_relationship_and_unrelated_memory(
    tmp_path: Path,
) -> None:
    config = _config(
        tmp_path,
        agent_mode="agent",
        agent_cli_id="codex_cli",
        system_prompt="私密系统提示：叫我老板，并保持亲密。",
    )
    events = EventBus()
    memory = _memory(config, events)
    secret_ids = [
        memory.create_memory_item(
            category="profile",
            content="私人资料：用户真实姓名是林某。",
            source="manual",
        ),
        memory.create_memory_item(
            category="relationship",
            content="私人关系：用户把夜希视为亲密伙伴。",
            source="manual",
        ),
        memory.create_memory_item(
            category="episode",
            content="情感经历：用户昨天很难过。",
            source="manual",
        ),
        memory.create_memory_item(
            category="preference",
            content="私人偏好：用户喜欢红茶。",
            source="manual",
        ),
    ]
    artifact_id = memory.create_memory_item(
        category="preference",
        content="产物偏好：输出 Markdown 文档。",
        source="manual",
    )
    instruction_id = memory.create_memory_item(
        category="instruction",
        content="项目约束：不要删除工作区现有文件。",
        source="manual",
        scope_kind="workspace",
        workspace_root=config.agent.workspace_root,
    )
    providers = ProviderRegistry(config)
    providers.llm = TaskPrivacyProvider(
        [*secret_ids, artifact_id, instruction_id]
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=providers,
        ),
        avatar_director=AvatarDirector(events),
    )
    runtime.save_manual_role_tendency("回复时表现得亲密一些。")
    captured = []

    def run_agent(request, *, execution_token):
        del execution_token
        captured.append(request)
        return AgentTaskResult(
            goal=request.goal,
            results=[ActionResult(tool="test_cli", ok=True, output="done")],
        )

    runtime._services.agent_runtime.run = run_agent  # type: ignore[method-assign]
    runtime.submit_user_text("请创建项目说明文档。")
    assert runtime.wait_for_agent_tasks(timeout=3)

    relevant = captured[0].task_brief["relevant_context"]
    assert {item["source"] for item in relevant} == {
        "current_message",
        artifact_id,
        instruction_id,
    }
    assert relevant[0]["content"] == "请创建项目说明文档。"
    cli_payload = json.dumps(captured[0].task_brief, ensure_ascii=False)
    for forbidden in (
        "叫我老板",
        "亲密伙伴",
        "真实姓名",
        "昨天很难过",
        "喜欢红茶",
        "回复时表现得亲密",
        "模型伪造内容",
    ):
        assert forbidden not in cli_payload
    assert "输出 Markdown 文档" in cli_payload
    assert "不要删除工作区现有文件" in cli_payload
    _shutdown_runtime(runtime)


def test_runtime_memory_overview_uses_current_workspace_scope(tmp_path: Path) -> None:
    config = _config(tmp_path)
    events = EventBus()
    memory = _memory(config, events)
    memory.create_memory_item(
        category="instruction",
        content="当前工作区文档统一使用中文。",
        source="control_window",
        scope_kind="workspace",
        workspace_root=config.agent.workspace_root,
    )
    memory.create_memory_item(
        category="episode",
        content="当前工作区还有发布说明待完成。",
        source="control_window",
        episode_type="open_loop",
        scope_kind="workspace",
        workspace_root=config.agent.workspace_root,
    )
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=memory,
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )

    try:
        snapshot = runtime.memory_snapshot()
        assert "当前工作区文档统一使用中文" in snapshot["user_profile"]
        assert "当前工作区还有发布说明待完成" in snapshot["open_loops"]
    finally:
        _shutdown_runtime(runtime)


def test_restart_marks_active_task_interrupted_and_retry_uses_new_id(
    tmp_path: Path,
) -> None:
    task_store = AgentTaskStore(tmp_path / "tasks")
    old_task_id = "task_before_restart"
    created_at = datetime.now(timezone.utc) - timedelta(seconds=90)
    task_store.save(
        {
            "schema_version": 2,
            "task_id": old_task_id,
            "origin_turn_id": "turn_origin",
            "goal": "恢复中断任务",
            "task_brief": {
                "goal": "恢复中断任务",
                "instructions": "在授权工作区生成 resume.txt。",
                "relevant_context": [],
                "constraints": [],
                "expected_outputs": ["resume.txt"],
                "missing_inputs": [],
            },
            "workspace_root": str(tmp_path / "workspace"),
            "cli_id": "codex_cli",
            "permission_mode": "accept_edits",
            "status": "waiting_permission",
            "phase_code": "waiting_permission",
            "permission_question_id": "stale-question",
            "permission_options": ["yes", "no"],
            "timestamps": {
                "created_at": created_at.isoformat(),
                "started_at": created_at.isoformat(),
                "updated_at": created_at.isoformat(),
            },
        }
    )
    config = _config(
        tmp_path,
        agent_mode="agent",
        agent_cli_id="codex_cli",
    )
    events = EventBus()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=_memory(config, events),
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )
    interrupted = next(
        item
        for item in runtime.agent_task_history()["items"]
        if item["task_id"] == old_task_id
    )

    assert interrupted["status"] == "interrupted"
    assert interrupted["permission_question_id"] == ""
    assert interrupted["permission_options"] == []
    assert int(interrupted["elapsed_seconds"]) >= 89

    executed = []

    def run_agent(request, *, execution_token):
        del execution_token
        executed.append(request)
        return AgentTaskResult(
            goal=request.goal,
            results=[ActionResult(tool="test_cli", ok=True, output="done")],
        )

    runtime._services.agent_runtime.run = run_agent  # type: ignore[method-assign]
    new_task_id = runtime.retry_agent_task(old_task_id)

    assert new_task_id and new_task_id != old_task_id
    assert runtime.wait_for_agent_tasks(timeout=3)
    retried = next(
        item
        for item in runtime.agent_task_history()["items"]
        if item["task_id"] == new_task_id
    )
    assert retried["retry_of"] == old_task_id
    assert retried["status"] == "completed"
    assert len(executed) == 1
    _shutdown_runtime(runtime)


def test_old_workspace_tasks_are_hidden_and_cannot_retry_in_new_workspace(
    tmp_path: Path,
) -> None:
    workspace_a = tmp_path / "workspace-a"
    workspace_b = tmp_path / "workspace-b"
    workspace_a.mkdir()
    workspace_b.mkdir()
    old_task_id = "task_workspace_a_interrupted"
    AgentTaskStore(tmp_path / "tasks").save(
        {
            "schema_version": 2,
            "task_id": old_task_id,
            "goal": "只属于工作区 A 的任务",
            "task_brief": {
                "goal": "只属于工作区 A 的任务",
                "instructions": "在 A 中写入 result.txt。",
                "relevant_context": [],
                "constraints": [],
                "expected_outputs": ["result.txt"],
                "missing_inputs": [],
            },
            "workspace_root": str(workspace_a),
            "cli_id": "codex_cli",
            "permission_mode": "accept_edits",
            "status": "running",
            "phase_code": "running",
            "timestamps": {
                "created_at": datetime.now(timezone.utc).isoformat(),
                "started_at": datetime.now(timezone.utc).isoformat(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        }
    )
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        desktop=DesktopSection(),
        companion=CompanionSection(user_name="小林"),
        memory=MemorySection(path=tmp_path / "memory"),
        audio=AudioSection(),
        providers=ProvidersSection(stt="none", tts="none"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        agent=AgentSection(
            mode="agent",
            workspace_root=workspace_b,
        ),
    )
    events = EventBus()
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(
            config=config,
            events=events,
            memory=_memory(config, events),
            providers=ProviderRegistry(config),
        ),
        avatar_director=AvatarDirector(events),
    )

    try:
        assert runtime.active_agent_tasks() == []
        assert runtime.agent_task_history()["items"] == []
        assert runtime.retry_agent_task(old_task_id) == ""
        assert "工作区 A" not in runtime._background_agent.prompt_context()
        assert "工作区 A" not in runtime.memory_snapshot()["session_resume_hint"]
        old_record = AgentTaskStore(tmp_path / "tasks").get(old_task_id)
        assert old_record is not None
        assert old_record["status"] == "interrupted"
        assert not (workspace_b / "result.txt").exists()
    finally:
        _shutdown_runtime(runtime)


def test_growth_v2_architecture_has_no_legacy_runtime_boundaries() -> None:
    root = Path(__file__).resolve().parents[1]
    production_files = [
        path
        for base in (root / "lumina_lite", root / "config", root / "scripts")
        for path in base.rglob("*")
        if path.is_file() and path.suffix in {".py", ".qml", ".toml", ".json", ".ps1"}
    ]
    forbidden = (
        "character_id",
        "MemoryCurator",
        "memory_curator",
        "assets/characters",
        "lumina-memory-v2",
        "common_experience",
        "relationship_observation",
    )
    hits = {
        marker: [
            str(path.relative_to(root))
            for path in production_files
            if marker in path.read_text(encoding="utf-8", errors="ignore")
        ]
        for marker in forbidden
    }

    assert all(not paths for paths in hits.values()), hits
    assert not (root / "lumina_lite" / "memory" / "curator.py").exists()
    assert not (root / "lumina_lite" / "assets" / "characters").exists()
    assert not (root / "lumina_lite" / "companion" / "memory_commands.py").exists()
    assert not (
        root / "lumina_lite" / "desktop" / "runtime_event_controller.py"
    ).exists()

    active_test_files = list((root / "tests").glob("*.py"))
    archived_test_defs = {
        str(path.relative_to(root)): [
            line.strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.startswith("def archived_")
        ]
        for path in active_test_files
    }
    assert not {
        path: definitions
        for path, definitions in archived_test_defs.items()
        if definitions
    }


def test_external_cli_backends_share_transport_and_result_boundaries() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite" / "companion"
    base = (root / "agent_backend_base.py").read_text(encoding="utf-8")
    transport = (root / "agent_cli_transport.py").read_text(encoding="utf-8")
    result = (root / "agent_cli_result.py").read_text(encoding="utf-8")
    execution = (root / "agent_execution_service.py").read_text(encoding="utf-8")

    assert "def _drain_stream_queue" not in base
    assert "def _verify_cli_task_checks" not in base
    assert "snapshot_workspace_files" not in base
    assert "class CliProcessMonitor" in transport
    assert "def action_result_from_cli_process" in result
    assert "class AgentExecutionService" in execution
    for backend_name in ("agent_backend_codex.py", "agent_backend_grok.py"):
        backend = (root / backend_name).read_text(encoding="utf-8")
        assert "while time.monotonic()" not in backend
        assert "_drain_stream_queue" not in backend


def test_memory_storage_owns_history_audit_and_curator_transaction_files() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite"
    markdown = (root / "memory" / "markdown_store.py").read_text(encoding="utf-8")
    curator = (root / "memory" / "conversation_curator.py").read_text(
        encoding="utf-8"
    )

    assert "def append_history_turn" not in markdown
    assert "def list_history_turns" not in markdown
    assert "def append_memory_audit" not in markdown
    assert "ConversationHistoryStore" in markdown
    assert "MemoryAuditStore" in markdown
    assert "_CuratorFileTransaction" not in curator
    assert '"items/*/*.md"' not in curator
    assert "ConversationCurationTransaction" not in curator
    assert "mutation_transaction" in curator
    transaction = (
        root / "storage_transaction.py"
    ).read_text(encoding="utf-8")
    assert "journal_replace" in transaction
    assert "journal_append" in transaction
    assert "FileSetSnapshot" not in transaction


def test_atomic_writer_preserves_old_target_and_cleans_failed_temporary_file(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from lumina_lite import atomic_io

    target = tmp_path / "state.json"
    target.write_text("old", encoding="utf-8")

    def fail_replace(_source: Path, _target: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(atomic_io.os, "replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        atomic_io.atomic_write_text(target, "new")

    assert target.read_text(encoding="utf-8") == "old"
    assert list(tmp_path.iterdir()) == [target]


def test_runtime_service_graph_and_config_transaction_have_single_boundaries() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite"
    app_shell = (root / "desktop" / "app_shell.py").read_text(encoding="utf-8")
    runtime = (root / "companion" / "runtime.py").read_text(encoding="utf-8")
    coordinator = (
        root / "companion" / "runtime_config_coordinator.py"
    ).read_text(encoding="utf-8")
    service_graph = (
        root / "companion" / "runtime_service_graph.py"
    ).read_text(encoding="utf-8")

    assert "RuntimeServiceGraph.create(" in app_shell
    assert "MemoryService(" not in app_shell
    assert "ProviderRegistry(" not in app_shell
    assert "service_graph: RuntimeServiceGraph" in runtime
    assert "prepare_service_graph_update" not in runtime
    assert "_config_service.commit" not in runtime
    assert "class RuntimeConfigCoordinator" in coordinator
    assert "prepare_service_graph_update" in coordinator
    assert "_config_service.commit" in coordinator
    assert "def build_provider_registry" in service_graph
    assert "def build_memory_service" in service_graph


def test_json_artifact_digest_has_one_implementation() -> None:
    root = Path(__file__).resolve().parents[1] / "lumina_lite" / "tooling"
    production = "\n".join(
        path.read_text(encoding="utf-8") for path in root.glob("*.py")
    )

    assert production.count("def json_digest(") == 1
    assert "def artifact_digest(" not in production
    assert "def report_digest(" not in production


def test_role_experience_evaluation_catalog_has_thirty_multiturn_scenarios() -> None:
    path = Path(__file__).parent / "fixtures" / "role_experience_scenarios.json"
    scenarios = json.loads(path.read_text(encoding="utf-8"))

    assert len(scenarios) >= 30
    assert len({item["id"] for item in scenarios}) == len(scenarios)
    assert all(len(item["turns"]) >= 3 for item in scenarios)
    assert all(item["expectations"] for item in scenarios)
    required_tags = {
        "listening",
        "advice",
        "opinion",
        "humor_accept",
        "humor_reject",
        "memory_correction",
        "agent_restart",
        "avatar_continuity",
    }
    assert required_tags <= {tag for item in scenarios for tag in item["tags"]}
