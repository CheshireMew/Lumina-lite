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
    assert source.startswith("<!-- lumina-continuity-v1\n")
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

    runtime.activate_workspace_profile(str(profile["profile_id"]))

    assert runtime.config.agent.workspace_root == next_root.resolve()
    assert runtime.workspace_profiles_snapshot()["active_profile_id"] == profile["profile_id"]
    assert config_path.is_file()
    runtime.request_shutdown()
    assert runtime.wait_for_shutdown(ShutdownDeadline.after_milliseconds(3_000)).ok
