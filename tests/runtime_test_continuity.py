from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.companion.continuity import (
    ContinuityService,
    ContinuitySettings,
    ContinuityStore,
)
from lumina_lite.companion.continuity_runtime import ContinuityRuntimeController
from lumina_lite.companion.conversation_publisher import (
    COMMITMENT_WRITE_FAILURE_SPEECH,
)
from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.companion.runtime_service_graph import RuntimeServiceGraph
from lumina_lite.companion.workspace_profiles import (
    WorkspaceProfileService,
    WorkspaceProfileStore,
)
from lumina_lite.config.models import (
    AgentSection,
    AiSection,
    AppConfig,
    AppSection,
    CompanionSection,
    MemorySection,
    ProvidersSection,
)
from lumina_lite.config.service import ConfigService
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.events import EventBus, EventType
from lumina_lite.providers.registry import ProviderRegistry
from lumina_lite.shutdown import ShutdownDeadline
from tests.runtime_test_support import NoopLLMRequestLifecycle


def _moment(day: int = 24, hour: int = 12) -> datetime:
    return datetime(2026, 8, day, hour, tzinfo=timezone.utc)


def _enabled(service: ContinuityService, **changes: object) -> None:
    service.update_settings(
        proactive_enabled=True,
        quiet_start="23:00",
        quiet_end="07:00",
        **changes,
    )


def test_continuity_markdown_is_readable_and_round_trips(tmp_path: Path) -> None:
    store = ContinuityStore(tmp_path / "memory")
    service = ContinuityService(store)
    now = _moment()

    created = service.create_commitment(
        title="月底前续费",
        notes="先检查新价格",
        due_at=(now + timedelta(days=3)).isoformat(),
        source_turn_id="turn_renewal",
        now=now,
    )

    reloaded = ContinuityStore(tmp_path / "memory").read()
    assert reloaded.commitments == (created,)
    source = store.path.read_text(encoding="utf-8")
    assert source.startswith("<!-- lumina-continuity-v2\n")
    assert "- [ ] 月底前续费 · active" in source
    assert "## Delivery Outbox" in source


def test_continuity_settings_validate_clocks_and_limits() -> None:
    with pytest.raises(ValueError, match="invalid_quiet_start"):
        ContinuitySettings(quiet_start="25:00")
    with pytest.raises(ValueError, match="invalid_max_proactive_per_day"):
        ContinuitySettings(max_proactive_per_day=13)

    settings = ContinuitySettings(quiet_start="22:00", quiet_end="08:00")
    assert settings.is_quiet(datetime(2026, 8, 24, 23, tzinfo=timezone.utc))
    assert not settings.is_quiet(datetime(2026, 8, 24, 12, tzinfo=timezone.utc))


def test_due_commitment_stages_one_durable_delivery(tmp_path: Path) -> None:
    service = ContinuityService(ContinuityStore(tmp_path / "memory"))
    _enabled(service, weekly_review_enabled=False)
    now = _moment()
    commitment = service.create_commitment(
        title="交稿",
        remind_at=(now - timedelta(minutes=1)).isoformat(),
        now=now - timedelta(days=1),
    )

    deliveries = service.collect_due_deliveries(now=now)

    assert len(deliveries) == 1
    assert deliveries[0].kind == "reminder"
    assert deliveries[0].source_id == commitment.commitment_id
    assert deliveries[0].facts["title"] == "交稿"
    assert service.collect_due_deliveries(now=now + timedelta(minutes=5)) == ()
    assert service.pending_deliveries() == deliveries


def test_recurring_commitment_advances_and_can_remind_again(tmp_path: Path) -> None:
    service = ContinuityService(ContinuityStore(tmp_path / "memory"))
    _enabled(service, weekly_review_enabled=False, max_proactive_per_day=12)
    now = _moment()
    service.create_commitment(
        title="每日记录",
        remind_at=(now - timedelta(minutes=1)).isoformat(),
        recurrence="daily",
        now=now - timedelta(days=2),
    )

    first = service.collect_due_deliveries(now=now)
    second = service.collect_due_deliveries(now=now + timedelta(days=1, minutes=1))

    assert len(first) == 1
    assert len(second) == 1
    commitment = service.commitments()[0]
    assert commitment["remind_at"] > (now + timedelta(days=1)).isoformat()


def test_quiet_hours_and_daily_cap_prevent_proactive_delivery(tmp_path: Path) -> None:
    service = ContinuityService(ContinuityStore(tmp_path / "memory"))
    service.update_settings(
        proactive_enabled=True,
        quiet_start="00:00",
        quiet_end="23:59",
        weekly_review_enabled=False,
        max_proactive_per_day=1,
    )
    now = _moment(hour=12)
    service.create_commitment(
        title="第一件事",
        remind_at=(now - timedelta(minutes=1)).isoformat(),
        now=now - timedelta(days=1),
    )
    assert service.collect_due_deliveries(now=now) == ()

    service.update_settings(quiet_start="23:00", quiet_end="07:00")
    service.create_commitment(
        title="第二件事",
        remind_at=(now - timedelta(minutes=1)).isoformat(),
        now=now - timedelta(days=1),
    )
    assert len(service.collect_due_deliveries(now=now)) == 1
    assert service.collect_due_deliveries(now=now + timedelta(hours=1)) == ()


def test_delivery_progress_is_monotonic_and_survives_restart(tmp_path: Path) -> None:
    store = ContinuityStore(tmp_path / "memory")
    service = ContinuityService(store)
    _enabled(service, weekly_review_enabled=False)
    now = _moment()
    service.create_commitment(
        title="带回执的提醒",
        remind_at=(now - timedelta(minutes=1)).isoformat(),
        now=now - timedelta(days=1),
    )
    delivery = service.collect_due_deliveries(now=now)[0]

    enriched = service.enrich_delivery(
        delivery.delivery_id,
        speech="记得处理那件事。",
        affect="listening",
        now=now,
    )
    committed = service.advance_delivery(
        delivery.delivery_id,
        "history_committed",
        history_turn_id="turn_continuity",
        now=now,
    )
    unchanged = service.advance_delivery(delivery.delivery_id, "enriched", now=now)

    assert enriched.status == "enriched"
    assert committed.status == "history_committed"
    assert unchanged.status == "history_committed"
    restarted = ContinuityService(ContinuityStore(tmp_path / "memory"))
    assert restarted.pending_deliveries()[0].history_turn_id == "turn_continuity"


def test_welcome_back_is_staged_once_for_the_same_absence(tmp_path: Path) -> None:
    service = ContinuityService(ContinuityStore(tmp_path / "memory"))
    _enabled(service, welcome_back_after_hours=8)
    now = _moment()
    service.record_interaction(now=now - timedelta(hours=9))

    first = service.stage_welcome_back(now=now)
    second = service.stage_welcome_back(now=now + timedelta(minutes=1))

    assert first is not None
    assert first.kind == "welcome_back"
    assert first.facts["hours_since_interaction"] == 9
    assert second is None


def test_polling_does_not_stage_welcome_until_the_user_returns(
    tmp_path: Path,
) -> None:
    service = ContinuityService(ContinuityStore(tmp_path / "memory"))
    _enabled(service, welcome_back_after_hours=8, weekly_review_enabled=False)
    now = _moment()
    service.record_interaction(now=now - timedelta(hours=9))

    assert service.collect_due_deliveries(now=now) == ()
    assert service.pending_deliveries() == ()

    welcome = service.record_interaction(now=now)
    assert welcome is not None
    assert welcome.kind == "welcome_back"
    assert service.record_interaction(now=now + timedelta(minutes=1)) is None


def test_morning_and_evening_check_ins_are_opt_in_and_once_per_day(
    tmp_path: Path,
) -> None:
    service = ContinuityService(ContinuityStore(tmp_path / "memory"))
    _enabled(
        service,
        weekly_review_enabled=False,
        morning_enabled=True,
        morning_time="09:00",
        evening_enabled=True,
        evening_time="20:00",
        max_proactive_per_day=12,
    )
    local_timezone = datetime.now().astimezone().tzinfo
    morning = datetime(2026, 8, 24, 10, tzinfo=local_timezone)
    evening = datetime(2026, 8, 24, 21, tzinfo=local_timezone)

    assert [item.kind for item in service.collect_due_deliveries(now=morning)] == [
        "morning_check_in"
    ]
    assert service.collect_due_deliveries(now=morning + timedelta(hours=1)) == ()
    assert [item.kind for item in service.collect_due_deliveries(now=evening)] == [
        "evening_check_in"
    ]

    late_service = ContinuityService(ContinuityStore(tmp_path / "late-memory"))
    _enabled(
        late_service,
        weekly_review_enabled=False,
        morning_enabled=True,
        morning_time="09:00",
        evening_enabled=True,
        evening_time="20:00",
        max_proactive_per_day=12,
    )
    assert [
        item.kind for item in late_service.collect_due_deliveries(now=evening)
    ] == ["evening_check_in"]


def test_yearly_anniversary_advances_to_the_next_occurrence(tmp_path: Path) -> None:
    service = ContinuityService(ContinuityStore(tmp_path / "memory"))
    _enabled(service, weekly_review_enabled=False, max_proactive_per_day=12)
    now = _moment()
    service.create_commitment(
        title="相识纪念日",
        kind="anniversary",
        recurrence="yearly",
        remind_at=(now - timedelta(minutes=1)).isoformat(),
        now=now - timedelta(days=365),
    )

    first = service.collect_due_deliveries(now=now)
    next_year = now.replace(year=now.year + 1)
    second = service.collect_due_deliveries(now=next_year)

    assert first[0].facts["kind"] == "anniversary"
    assert second[0].facts["kind"] == "anniversary"
    assert service.commitments()[0]["remind_at"] > next_year.isoformat()


def test_weekly_review_delivery_becomes_review_draft(tmp_path: Path) -> None:
    service = ContinuityService(ContinuityStore(tmp_path / "memory"))
    _enabled(
        service,
        weekly_review_enabled=True,
        weekly_review_day=0,
        weekly_review_hour=8,
    )
    monday = datetime(2026, 8, 24, 9, tzinfo=timezone.utc)

    delivery = service.collect_due_deliveries(
        now=monday,
        weekly_facts={"turns": [{"id": "turn_1", "summary": "完成了测试"}]},
    )[0]
    review = service.create_review_from_delivery(
        delivery.delivery_id,
        content="这一周完成了测试。",
        source_turn_ids=("turn_1",),
        now=monday,
    )

    assert delivery.kind == "weekly_review"
    assert review.status == "pending"
    assert review.source_turn_ids == ("turn_1",)
    assert service.create_review_from_delivery(
        delivery.delivery_id,
        content="不能覆盖已有草稿",
        source_turn_ids=(),
        now=monday,
    ) == review

    service.set_review_status(review.review_id, "confirmed")
    service.set_review_status(review.review_id, "confirmed")
    state = service.store.read()
    assert state.reviews[0].status == "confirmed"
    assert len(state.timeline) == 1
    assert state.timeline[0].source_id == review.review_id


def test_legacy_continuity_source_migrates_without_losing_records(
    tmp_path: Path,
) -> None:
    store = ContinuityStore(tmp_path / "memory")
    service = ContinuityService(store)
    created = service.create_commitment(title="旧事项", now=_moment())
    payload = store.read().to_dict()
    payload["schema_version"] = 1
    for field_name in ("timeline", "last_morning_day", "last_evening_day"):
        payload.pop(field_name)
    settings = dict(payload["settings"])
    for field_name in (
        "morning_enabled",
        "morning_time",
        "evening_enabled",
        "evening_time",
    ):
        settings.pop(field_name)
    payload["settings"] = settings
    payload["commitments"][0].pop("kind")
    store.path.write_bytes(
        (
            "<!-- lumina-continuity-v1\n"
            + json.dumps(payload, ensure_ascii=False, indent=2)
            + "\n-->\n\n# Continuity\n"
        ).encode("utf-8")
    )

    migrated = store.read()
    assert migrated.commitments[0].commitment_id == created.commitment_id
    assert migrated.commitments[0].kind == "task"
    assert migrated.timeline == ()

    service.update_settings(morning_enabled=True)
    assert store.path.read_text(encoding="utf-8").startswith(
        "<!-- lumina-continuity-v2\n"
    )


def test_corrupt_continuity_source_is_not_silently_replaced(tmp_path: Path) -> None:
    store = ContinuityStore(tmp_path / "memory")
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text("用户手工留下但已损坏的内容", encoding="utf-8")
    before = store.path.read_bytes()

    with pytest.raises(ValueError, match="continuity_header_missing"):
        store.read()

    assert store.path.read_bytes() == before


class _ContinuityProvider(NoopLLMRequestLifecycle):
    provider_id = "continuity-test"

    def generate_reply(self, _context, pack) -> str:
        role = json.loads(pack.companion_state)
        contract = role["contract"]
        act = contract["forced_dialogue_act"]
        runtime_id = role["sources"]["runtime_facts"][0]["id"]
        combinations = {
            "reminder": ("action", "acknowledge", "到时间了，记得处理交稿。"),
            "check_in": ("connection", "engage", "有阵子没聊了，你最近还好吗？"),
            "weekly_review": ("discussion", "answer", "这周完成了测试，还有交稿需要继续。"),
        }
        need, mode, speech = combinations[act]
        return json.dumps(
            {
                "route": "runtime_event",
                "dialogue_act": act,
                "user_need": need,
                "response_mode": mode,
                "speech": speech,
                "affect": "listening",
                "grounding": {
                    "claims": [
                        {
                            "kind": "runtime",
                            "text": "已确认的连续性事件",
                            "source_refs": [runtime_id],
                        }
                    ],
                    "uncertain_points": [],
                },
                "task": None,
                "task_control": None,
                "memory_intent": None,
            },
            ensure_ascii=False,
        )

    def stream_reply(self, context, pack):
        yield self.generate_reply(context, pack)


class _CommitmentConversationProvider(NoopLLMRequestLifecycle):
    provider_id = "commitment-conversation-test"

    def __init__(self) -> None:
        self.continuity: ContinuityService | None = None
        self.call_count = 0

    def generate_reply(self, _context, _pack) -> str:
        self.call_count += 1
        if self.call_count == 1:
            speech = "我先记下来，确认后会按时提醒你。"
            intent = {
                "action": "create",
                "commitment_id": "",
                "title": "周五交稿",
                "notes": "",
                "due_at": "2026-08-28T18:00:00+08:00",
                "remind_at": "2026-08-28T17:00:00+08:00",
                "recurrence": "none",
                "kind": "reminder",
                "source_refs": ["current_message"],
            }
        else:
            assert self.continuity is not None
            commitment_id = str(
                self.continuity.commitments(include_archived=True)[0][
                    "commitment_id"
                ]
            )
            speech = "已经确认，我会按这个时间提醒你。"
            intent = {
                "action": "confirm",
                "commitment_id": commitment_id,
                "title": "",
                "notes": "",
                "due_at": "",
                "remind_at": "",
                "recurrence": "",
                "kind": "",
                "source_refs": ["current_message"],
            }
        return json.dumps(
            {
                "route": "conversation",
                "dialogue_act": "respond",
                "user_need": "action",
                "response_mode": "acknowledge",
                "speech": speech,
                "affect": "listening",
                "grounding": {"claims": [], "uncertain_points": []},
                "task": None,
                "task_control": None,
                "memory_intent": None,
                "commitment_intent": intent,
            },
            ensure_ascii=False,
        )

    def stream_reply(self, context, pack):
        yield self.generate_reply(context, pack)


def test_continuity_runtime_persists_and_presents_role_event(tmp_path: Path) -> None:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(display_name="夜希", user_name="小林"),
        memory=MemorySection(path=tmp_path / "memory"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path / "workspace"),
    )
    events = EventBus()
    providers = ProviderRegistry(config)
    providers.llm = _ContinuityProvider()
    services = RuntimeServiceGraph.create(
        config=config,
        events=events,
        providers=providers,
    )
    services.continuity.update_settings(
        proactive_enabled=True,
        quiet_start="23:00",
        quiet_end="07:00",
        weekly_review_enabled=False,
    )
    now = _moment()
    services.continuity.create_commitment(
        title="交稿",
        remind_at=(now - timedelta(minutes=1)).isoformat(),
        now=now - timedelta(days=1),
    )
    received = []
    events.subscribe(received.append)
    shutdown = threading.Event()
    controller = ContinuityRuntimeController(
        services=lambda: services,
        events=events,
        avatar=AvatarDirector(events),
        context_factory=lambda: CompanionContext(
            user_id="user",
            user_name="小林",
            avatar_id="yexi",
            session_id="session_test",
            workspace_root=str(tmp_path / "workspace"),
        ),
        queue_speech=lambda _text, _style: None,
        turn_active=lambda: False,
        shutdown_event=shutdown,
        session_id="session_test",
    )

    assert controller.run_once(now=now) == 1

    state = services.continuity.store.read()
    assert state.deliveries[0].status == "presented"
    assert state.deliveries[0].speech == "到时间了，记得处理交稿。"
    assert services.memory.search_history_turns("交稿", 10)[0]["assistant_message"] == state.deliveries[0].speech
    presented = [event for event in received if event.type is EventType.CONTINUITY_DELIVERY_PRESENTED]
    assert presented[0].payload["kind"] == "reminder"
    assert presented[0].payload["speech"] == state.deliveries[0].speech
    controller.request_shutdown()
    assert controller.wait_for_shutdown(ShutdownDeadline.after_milliseconds(100)).ok


def _commitment_runtime(
    tmp_path: Path,
) -> tuple[CompanionRuntime, RuntimeServiceGraph, EventBus]:
    config = AppConfig(
        app=AppSection(data_dir=tmp_path),
        companion=CompanionSection(display_name="夜希", user_name="小林"),
        memory=MemorySection(path=tmp_path / "memory"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(workspace_root=tmp_path / "workspace"),
    )
    events = EventBus()
    providers = ProviderRegistry(config)
    provider = _CommitmentConversationProvider()
    providers.llm = provider
    services = RuntimeServiceGraph.create(
        config=config,
        events=events,
        providers=providers,
    )
    provider.continuity = services.continuity
    runtime = CompanionRuntime(
        config_service=ConfigService.in_memory(config),
        event_bus=events,
        service_graph=services,
        avatar_director=AvatarDirector(events),
    )
    return runtime, services, events


def test_natural_conversation_creates_pending_reminder_then_confirms_it(
    tmp_path: Path,
) -> None:
    runtime, services, events = _commitment_runtime(tmp_path)
    changed: list[str] = []
    events.subscribe(
        lambda event: changed.append(str(event.payload.get("kind") or ""))
        if event.type is EventType.CONTINUITY_CHANGED
        else None
    )
    try:
        runtime.submit_user_text("提醒我周五下午五点准备交稿")
        pending = services.continuity.commitments()[0]
        assert pending["status"] == "pending"
        assert pending["kind"] == "reminder"

        runtime.submit_user_text("确认这个提醒")
        active = services.continuity.commitments()[0]
        assert active["commitment_id"] == pending["commitment_id"]
        assert active["status"] == "active"
        history = services.memory.list_recent_turns(2)
        assert [
            item["role_commitment_intent"]["action"] for item in history
        ] == ["create", "confirm"]
        assert changed == [
            "commitment_created_from_conversation",
            "commitment_confirmed",
        ]
    finally:
        runtime.request_shutdown()
        assert runtime.wait_for_shutdown(
            ShutdownDeadline.after_milliseconds(3_000)
        ).ok


def test_commitment_and_history_roll_back_together_on_turn_write_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, services, events = _commitment_runtime(tmp_path)
    original_complete = services.turns.complete
    calls = 0

    def fail_first_complete(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return False
        return original_complete(*args, **kwargs)

    monkeypatch.setattr(services.turns, "complete", fail_first_complete)
    changed: list[str] = []
    events.subscribe(
        lambda event: changed.append(str(event.payload.get("kind") or ""))
        if event.type is EventType.CONTINUITY_CHANGED
        else None
    )
    try:
        runtime.submit_user_text("提醒我周五下午五点准备交稿")

        assert services.continuity.commitments() == []
        assert services.memory.list_recent_turns(1)[0][
            "assistant_message"
        ] == COMMITMENT_WRITE_FAILURE_SPEECH
        assert changed == []
    finally:
        runtime.request_shutdown()
        assert runtime.wait_for_shutdown(
            ShutdownDeadline.after_milliseconds(3_000)
        ).ok


def test_workspace_profiles_are_readable_validated_and_archived(tmp_path: Path) -> None:
    store = WorkspaceProfileStore(tmp_path / "data")
    service = WorkspaceProfileService(store)
    workspace = tmp_path / "project-a"

    created = service.create(
        name="项目 A",
        workspace_root=workspace,
        cli_id="lumina_cli",
        auth_mode="api",
        permission_mode="plan",
        execution_profile_id="deepseek-main",
        description="这是项目 A 的背景和稳定约束。",
    )
    updated = service.update(created.profile_id, permission_mode="accept_edits")

    assert updated.workspace_root == str(workspace.resolve())
    assert service.find_matching(
        workspace_root=workspace,
        cli_id="lumina_cli",
        auth_mode="api",
        permission_mode="accept_edits",
        execution_profile_id="deepseek-main",
    ) == updated
    assert "这是项目 A 的背景和稳定约束" in store.path.read_text(encoding="utf-8")
    assert service.archive(created.profile_id).archived
    assert service.list_profiles() == ()
    assert len(service.list_profiles(include_archived=True)) == 1


def test_workspace_profile_rejects_duplicate_root_and_invalid_cli(tmp_path: Path) -> None:
    service = WorkspaceProfileService(WorkspaceProfileStore(tmp_path / "data"))
    workspace = tmp_path / "project"
    service.create(
        name="第一个",
        workspace_root=workspace,
        cli_id="lumina_cli",
        auth_mode="api",
        permission_mode="plan",
    )

    with pytest.raises(ValueError, match="root_already_exists"):
        service.create(
            name="重复",
            workspace_root=workspace,
            cli_id="lumina_cli",
            auth_mode="api",
            permission_mode="plan",
        )
    with pytest.raises(ValueError, match="invalid_workspace_profile_cli"):
        service.create(
            name="无效 CLI",
            workspace_root=tmp_path / "other",
            cli_id="unknown",
            auth_mode="api",
            permission_mode="plan",
        )


def test_runtime_activates_one_workspace_profile_through_existing_config_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current_root = tmp_path / "current"
    next_root = tmp_path / "next"
    config = AppConfig(
        app=AppSection(data_dir=tmp_path / "data"),
        companion=CompanionSection(display_name="夜希", user_name="小林"),
        memory=MemorySection(path=tmp_path / "data" / "memory"),
        ai=AiSection(chat_profile_id="builtin:echo"),
        providers=ProvidersSection(stt="none", tts="none"),
        agent=AgentSection(
            workspace_root=current_root,
            cli_id="lumina_cli",
            auth_mode="api",
            permission_mode="plan",
        ),
    )
    events = EventBus()
    config_path = tmp_path / "lumina-lite.toml"
    runtime = CompanionRuntime(
        config_service=ConfigService(config=config, path=config_path),
        event_bus=events,
        service_graph=RuntimeServiceGraph.create(config=config, events=events),
        avatar_director=AvatarDirector(events),
    )
    profile = runtime.create_workspace_profile(
        {
            "name": "下一项目",
            "workspace_root": str(next_root),
            "description": "在这个项目里优先保持现有 QML 架构。",
        }
    )

    def task_history(*, workspace_root="", page=1, page_size=50):
        del page, page_size
        return {
            "items": [
                {
                    "task_id": "task_recent",
                    "goal": "检查下一项目",
                    "status": "completed",
                    "workspace_root": str(next_root),
                    "updated_at": "2026-08-25T12:00:00+00:00",
                }
            ]
            if Path(workspace_root) == next_root
            else [],
            "page": 1,
            "page_size": 3,
            "total": 1,
            "has_previous": False,
            "has_next": False,
            "owner": "local",
            "loading": False,
        }

    monkeypatch.setattr(runtime._background_agent, "task_history", task_history)
    before_activation = runtime.workspace_profiles_snapshot()
    listed = before_activation["profiles"][0]
    assert listed["recent_tasks"][0]["task_id"] == "task_recent"
    assert {item["value"] for item in before_activation["cli_options"]} == {
        "lumina_cli",
        "claude_code",
        "codex_cli",
        "grok_build",
    }
    assert before_activation["defaults"]["permission_mode"] == "plan"

    runtime.activate_workspace_profile(str(profile["profile_id"]))

    assert runtime.config.agent.workspace_root == next_root.resolve()
    assert runtime.workspace_profiles_snapshot()["active_profile_id"] == profile["profile_id"]
    assert config_path.is_file()
    runtime.request_shutdown()
    assert runtime.wait_for_shutdown(ShutdownDeadline.after_milliseconds(3_000)).ok
