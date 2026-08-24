from __future__ import annotations

import ast
import threading
import time
from dataclasses import fields, is_dataclass
from pathlib import Path

import pytest

from lumina_lite.companion.runtime_service_graph import (
    CONFIG_FIELD_RUNTIME_OWNERS,
    SERVICE_GRAPH_FINGERPRINT_FIELDS,
)
from lumina_lite.config.models import AppConfig
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.events import EventBus, EventType
from lumina_lite.providers.llm_scheduler import (
    LLMRequestCancelled,
    LLMRequestClass,
    LLMRequestScheduler,
)

ROOT = Path(__file__).resolve().parents[1]


def _module_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module)
        elif isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
    return imports


def test_low_level_packages_do_not_import_companion_implementations() -> None:
    violations: list[str] = []
    for package in ("avatar", "config", "memory", "providers"):
        for path in (ROOT / "lumina_lite" / package).rglob("*.py"):
            for imported in _module_imports(path):
                if imported == "lumina_lite.companion" or imported.startswith(
                    "lumina_lite.companion."
                ):
                    violations.append(f"{path.relative_to(ROOT)} -> {imported}")
    assert violations == []


def test_internal_modules_use_neutral_contracts_not_compatibility_paths() -> None:
    forbidden = {
        "lumina_lite.companion.context",
        "lumina_lite.companion.context_pack",
        "lumina_lite.companion.events",
        "lumina_lite.providers.types",
    }
    compatibility_files = {
        ROOT / "lumina_lite" / "companion" / "context.py",
        ROOT / "lumina_lite" / "companion" / "context_pack.py",
        ROOT / "lumina_lite" / "companion" / "events.py",
        ROOT / "lumina_lite" / "providers" / "types.py",
    }
    violations: list[str] = []
    for path in (ROOT / "lumina_lite").rglob("*.py"):
        if path in compatibility_files:
            continue
        for imported in _module_imports(path):
            if imported in forbidden:
                violations.append(f"{path.relative_to(ROOT)} -> {imported}")
    assert violations == []


def test_speech_and_connection_contracts_have_one_production_owner() -> None:
    forbidden = {
        "lumina_lite.config.connection_test",
        "lumina_lite.providers.stt.limits",
    }
    compatibility_files = {
        ROOT / "lumina_lite" / "config" / "connection_test.py",
        ROOT / "lumina_lite" / "providers" / "stt" / "limits.py",
    }
    violations: list[str] = []
    for root in (ROOT / "lumina_lite", ROOT / "tests"):
        for path in root.rglob("*.py"):
            if path in compatibility_files:
                continue
            for imported in _module_imports(path):
                if imported in forbidden:
                    violations.append(f"{path.relative_to(ROOT)} -> {imported}")
    assert violations == []

    config_imports: list[str] = []
    for path in (ROOT / "lumina_lite" / "config").rglob("*.py"):
        for imported in _module_imports(path):
            if imported == "lumina_lite.providers" or imported.startswith(
                "lumina_lite.providers."
            ):
                config_imports.append(f"{path.relative_to(ROOT)} -> {imported}")
    assert config_imports == []


def test_turn_status_uses_stable_codes_instead_of_display_copy() -> None:
    violations: list[str] = []
    publishers = 0
    for path in (ROOT / "lumina_lite").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                not isinstance(node, ast.Call)
                or not isinstance(node.func, ast.Attribute)
                or node.func.attr != "publish"
                or len(node.args) < 2
            ):
                continue
            event_type = node.args[0]
            if not (
                isinstance(event_type, ast.Attribute)
                and event_type.attr == "TURN_STATUS"
            ):
                continue
            publishers += 1
            payload = node.args[1]
            if not isinstance(payload, ast.Dict):
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno}:payload")
                continue
            keys = {
                key.value
                for key in payload.keys
                if isinstance(key, ast.Constant) and isinstance(key.value, str)
            }
            if "message_code" not in keys or "message" in keys:
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno}:{sorted(keys)}")
    assert publishers >= 5
    assert violations == []


def test_config_construction_has_no_second_layer_of_literal_defaults() -> None:
    tree = ast.parse(
        (ROOT / "lumina_lite" / "config" / "loader.py").read_text(
            encoding="utf-8"
        )
    )
    for function_name in ("_build_config", "_build_providers"):
        function = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == function_name
        )
        assert not any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            for node in ast.walk(function)
        )


def test_sensevoice_recognition_installation_and_archive_storage_are_separate() -> None:
    provider_path = ROOT / "lumina_lite" / "providers" / "stt" / "sensevoice.py"
    installer_path = (
        ROOT / "lumina_lite" / "providers" / "stt" / "sensevoice_model.py"
    )
    archive_path = (
        ROOT
        / "lumina_lite"
        / "providers"
        / "stt"
        / "sensevoice_model_archive.py"
    )
    provider_tree = ast.parse(provider_path.read_text(encoding="utf-8"))
    provider = next(
        node
        for node in provider_tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SenseVoiceSTTProvider"
    )
    provider_methods = {
        node.name for node in provider.body if isinstance(node, ast.FunctionDef)
    }
    assert provider_methods.isdisjoint(
        {
            "_download_model_archive",
            "_verify_model_archive",
            "_extract_archive",
            "_archive_sha256",
            "_require_storage_capacity",
        }
    )
    assert (
        "lumina_lite.providers.stt.sensevoice_model"
        in _module_imports(provider_path)
    )

    installer_tree = ast.parse(installer_path.read_text(encoding="utf-8"))
    installer = next(
        node
        for node in installer_tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SenseVoiceModelInstaller"
    )
    installer_methods = {
        node.name for node in installer.body if isinstance(node, ast.FunctionDef)
    }
    assert installer_methods.isdisjoint(
        {"_verify_model_archive", "_extract_archive", "_archive_sha256"}
    )
    assert (
        "lumina_lite.providers.stt.sensevoice_model_archive"
        in _module_imports(installer_path)
    )
    assert archive_path.is_file()


def test_agent_backends_share_probe_cache_and_live_session_bootstrap() -> None:
    expectations = {
        "agent_backend_codex.py": "CodexAppServerBootstrap",
        "agent_backend_grok.py": "GrokAcpBootstrap",
    }
    for filename, bootstrap in expectations.items():
        path = ROOT / "lumina_lite" / "companion" / filename
        source = path.read_text(encoding="utf-8")
        imports = _module_imports(path)
        assert "lumina_lite.companion.agent_protocol_sessions" in imports
        assert source.count(f"{bootstrap}(") == 2
        assert "CapabilityProbeCache()" in source
        assert "clientInfo" not in source
        assert "300.0" not in source
        assert "15.0" not in source


def test_background_agent_delegates_manager_lifecycle_and_result_projection() -> None:
    path = ROOT / "lumina_lite" / "companion" / "background_agent.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    coordinator = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "BackgroundAgentCoordinator"
    )
    methods = {
        node.name for node in coordinator.body if isinstance(node, ast.FunctionDef)
    }
    assert methods.isdisjoint(
        {"_fallback_result_envelope", "_companion_reply", "_prepare_result_publication"}
    )
    initializer = next(
        node
        for node in coordinator.body
        if isinstance(node, ast.FunctionDef) and node.name == "__init__"
    )
    constructors = {
        node.func.id
        for node in ast.walk(initializer)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "BackgroundTaskResultPresenter" in constructors
    assert "BackgroundTaskManagerLifecycle" in constructors


def test_shared_read_and_serialization_helpers_do_not_regress_to_copies() -> None:
    manager = (
        ROOT / "lumina_lite" / "companion" / "agent_task_manager.py"
    ).read_text(encoding="utf-8")
    cli_manager = (
        ROOT / "lumina_lite" / "companion" / "lumina_cli_task_manager.py"
    ).read_text(encoding="utf-8")
    assert "format_task_prompt_context(" in manager
    assert "format_task_prompt_context(" in cli_manager
    assert "format_session_resume_hint(" in manager
    assert "format_session_resume_hint(" in cli_manager
    assert "wait_until_idle(" in manager
    assert "wait_until_idle(" in cli_manager

    file_size_definitions: list[str] = []
    for path in (ROOT / "lumina_lite").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_file_size":
                file_size_definitions.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert file_size_definitions == []
    assert "lumina_lite.toml_values" in _module_imports(
        ROOT / "lumina_lite" / "companion" / "agent_cli_protocol.py"
    )
    assert "lumina_lite.toml_values" in _module_imports(
        ROOT / "lumina_lite" / "config" / "writer.py"
    )


def test_every_config_leaf_declares_its_runtime_owner() -> None:
    config = AppConfig()
    leaves: set[str] = set()
    for section_field in fields(config):
        section = getattr(config, section_field.name)
        assert is_dataclass(section)
        leaves.update(
            f"{section_field.name}.{item.name}"
            for item in fields(section)
        )
    assert set(CONFIG_FIELD_RUNTIME_OWNERS) == leaves
    assert all(CONFIG_FIELD_RUNTIME_OWNERS[field] for field in leaves)


def test_every_service_owned_config_leaf_participates_in_its_fingerprint() -> None:
    fingerprint_names = set(SERVICE_GRAPH_FINGERPRINT_FIELDS)
    missing: list[str] = []
    for field, owners in CONFIG_FIELD_RUNTIME_OWNERS.items():
        for owner in set(owners) & fingerprint_names:
            if field not in SERVICE_GRAPH_FINGERPRINT_FIELDS[owner]:
                missing.append(f"{field} -> {owner}")
    assert missing == []


def test_runtime_events_are_recursive_immutable_and_shared_once() -> None:
    events = EventBus()
    seen: list[object] = []
    events.subscribe(seen.append)
    events.subscribe(seen.append)
    caller_payload = {"nested": {"items": ["before"]}}

    event = events.publish(EventType.SYSTEM_NOTIFICATION, caller_payload)
    caller_payload["nested"] = {"items": ["after"]}

    assert seen == [event, event]
    assert event.payload["nested"] == {"items": ["before"]}
    with pytest.raises(TypeError, match="immutable"):
        event.payload["new"] = "value"
    nested = event.payload["nested"]
    assert isinstance(nested, dict)
    items = nested["items"]
    assert isinstance(items, list)
    with pytest.raises(TypeError, match="immutable"):
        items.append("mutation")


def test_runtime_error_publishers_use_the_normalized_helper() -> None:
    violations: list[str] = []
    for path in (ROOT / "lumina_lite").rglob("*.py"):
        if path == ROOT / "lumina_lite" / "contracts" / "events.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr != "publish" or not node.args:
                continue
            event_type = node.args[0]
            if isinstance(event_type, ast.Attribute) and event_type.attr == "RUNTIME_ERROR":
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert violations == []


def test_agent_event_callback_only_enqueues_projection_work() -> None:
    path = ROOT / "lumina_lite" / "companion" / "agent_task_manager.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    method = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "observe_runtime_event"
    )
    attributes = {
        node.attr for node in ast.walk(method) if isinstance(node, ast.Attribute)
    }
    assert "_store" not in attributes
    assert "_publish" not in attributes
    assert attributes == {"_projection", "submit"}


def test_qml_adapters_delegate_authoritative_state_to_python_models() -> None:
    expectations = {
        "qml_agent_bridge.py": ("_view", "AgentViewModel"),
        "qml_connections_bridge.py": ("_view", "ConnectionViewModel"),
        "qml_conversation_bridge.py": ("_session", "ConversationSessionModel"),
    }
    for filename, (attribute, constructor) in expectations.items():
        tree = ast.parse(
            (ROOT / "lumina_lite" / "desktop" / filename).read_text(
                encoding="utf-8"
            )
        )
        initializers = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "__init__"
        ]
        assert len(initializers) == 1
        assignments = [
            node
            for node in ast.walk(initializers[0])
            if isinstance(node, ast.Assign)
        ]
        assert any(
            any(
                isinstance(target, ast.Attribute) and target.attr == attribute
                for target in assignment.targets
            )
            and isinstance(assignment.value, ast.Call)
            and isinstance(assignment.value.func, ast.Name)
            and assignment.value.func.id == constructor
            for assignment in assignments
        )
    connections_qml = (
        ROOT / "lumina_lite" / "desktop" / "qml" / "views" / "ConnectionsView.qml"
    ).read_text(encoding="utf-8")
    for field in (
        "routingChatProfileId",
        "routingCliId",
        "routingAuthMode",
        "routingExecutionProfileId",
    ):
        assert f"{field} =" not in connections_qml
    assert "bridge.connections.routingViewState" in connections_qml
    assert "bridge.connections.saveRoutingDraft()" in connections_qml


def test_qml_drafts_and_language_are_not_lifecycle_timer_owned() -> None:
    settings = (
        ROOT / "lumina_lite" / "desktop" / "qml" / "views" / "SettingsView.qml"
    ).read_text(encoding="utf-8")
    provider = (
        ROOT
        / "lumina_lite"
        / "desktop"
        / "qml"
        / "views"
        / "ConnectionsProfileEditor.qml"
    ).read_text(encoding="utf-8")
    window = (
        ROOT / "lumina_lite" / "desktop" / "qml_window.py"
    ).read_text(encoding="utf-8")
    i18n = (
        ROOT
        / "lumina_lite"
        / "desktop"
        / "qml"
        / "components"
        / "I18n.qml"
    ).read_text(encoding="utf-8")
    assert "onDestruction" not in settings
    assert "draftSaveTimer" not in settings
    assert "onDestruction" not in provider
    assert "providerSaveTimer" not in provider
    assert "setSource(" not in window
    assert "_reload_qml" not in window
    assert "return bridge.system.tr(key)" in i18n
    assert "return bridge.system.trv(key, values)" in i18n
    assert "return I18n.tr(" not in i18n

    bridge = ast.parse(
        (ROOT / "lumina_lite" / "desktop" / "qml_bridge.py").read_text(
            encoding="utf-8"
        )
    )
    shutdown = next(
        node
        for node in ast.walk(bridge)
        if isinstance(node, ast.FunctionDef) and node.name == "request_shutdown"
    )
    calls = [
        node.func.attr
        for node in ast.walk(shutdown)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]
    assert calls.index("flush_pending_draft") < calls.index("request_shutdown")
    assert calls.index("flush_provider_draft") < calls.index("request_shutdown")


def test_pytest_discovers_modules_directly_without_wildcard_aggregator() -> None:
    from _pytest.config import get_config

    config = get_config()
    try:
        config.parse([])
        patterns = set(config.getini("python_files"))
    finally:
        config._ensure_unconfigure()
    assert "runtime_test_*.py" in patterns
    aggregator = ast.parse(
        (ROOT / "tests" / "test_lumina_lite_runtime.py").read_text(encoding="utf-8")
    )
    assert not any(
        isinstance(node, ast.ImportFrom)
        and any(alias.name == "*" for alias in node.names)
        for node in ast.walk(aggregator)
    )
    public_test_runner = (ROOT / "scripts" / "test_lite.ps1").read_text(
        encoding="utf-8"
    )
    assert "pytest -q" in public_test_runner
    assert "tests/test_lumina_lite_runtime.py" not in public_test_runner


class _ScheduledProvider:
    provider_id = "scheduled"
    context_window_tokens = 4096
    max_output_tokens = 512

    def __init__(self) -> None:
        self.stop_calls = 0

    def start(self) -> None: ...

    def generate_reply(self, context: object, pack: object) -> str:
        del context, pack
        return ""

    def stream_reply(self, context: object, pack: object):
        del context, pack
        return iter(())

    def stop(self) -> None:
        self.stop_calls += 1


def test_llm_scheduler_orders_waiters_by_request_class() -> None:
    scheduler = LLMRequestScheduler()
    provider = _ScheduledProvider()
    active = threading.Event()
    release = threading.Event()
    order: list[LLMRequestClass] = []

    def blocker() -> None:
        with scheduler.request(LLMRequestClass.CURATION, provider):
            active.set()
            release.wait(2)

    first = threading.Thread(target=blocker)
    first.start()
    assert active.wait(1)
    workers: list[threading.Thread] = []
    for request_class in (
        LLMRequestClass.CURATION,
        LLMRequestClass.TASK_RESULT,
        LLMRequestClass.FOREGROUND,
    ):
        worker = threading.Thread(
            target=lambda value=request_class: _record_scheduled_request(
                scheduler,
                provider,
                value,
                order,
            )
        )
        worker.start()
        workers.append(worker)
    deadline = time.monotonic() + 2
    while scheduler.waiting_count < 3 and time.monotonic() < deadline:
        threading.Event().wait(0.005)
    assert scheduler.waiting_count == 3
    release.set()
    first.join(2)
    for worker in workers:
        worker.join(2)
    assert order == [
        LLMRequestClass.FOREGROUND,
        LLMRequestClass.TASK_RESULT,
        LLMRequestClass.CURATION,
    ]


def _record_scheduled_request(
    scheduler: LLMRequestScheduler,
    provider: _ScheduledProvider,
    request_class: LLMRequestClass,
    order: list[LLMRequestClass],
) -> None:
    with scheduler.request(request_class, provider):
        order.append(request_class)


def test_llm_scheduler_cancels_only_the_requested_class() -> None:
    scheduler = LLMRequestScheduler()
    provider = _ScheduledProvider()
    active = threading.Event()
    release = threading.Event()
    results: list[str] = []

    def curator() -> None:
        try:
            with scheduler.request(LLMRequestClass.CURATION, provider):
                active.set()
                release.wait(2)
        except LLMRequestCancelled:
            results.append("curation_cancelled")

    curator_thread = threading.Thread(target=curator)
    curator_thread.start()
    assert active.wait(1)
    foreground = threading.Thread(
        target=lambda: _record_scheduled_request(
            scheduler,
            provider,
            LLMRequestClass.FOREGROUND,
            [],
        )
    )
    foreground.start()
    deadline = time.monotonic() + 2
    while scheduler.waiting_count < 1 and time.monotonic() < deadline:
        threading.Event().wait(0.005)
    assert scheduler.waiting_count == 1
    assert scheduler.cancel(LLMRequestClass.CURATION)
    release.set()
    curator_thread.join(2)
    foreground.join(2)
    assert not curator_thread.is_alive()
    assert not foreground.is_alive()
    assert results == ["curation_cancelled"]
    assert provider.stop_calls == 1


def test_runtime_interrupts_use_request_scoped_scheduler_cancellation() -> None:
    runtime_tree = ast.parse(
        (ROOT / "lumina_lite" / "companion" / "runtime.py").read_text(
            encoding="utf-8"
        )
    )
    interrupt = next(
        node
        for node in ast.walk(runtime_tree)
        if isinstance(node, ast.FunctionDef) and node.name == "interrupt"
    )
    called = {
        node.func.attr
        for node in ast.walk(interrupt)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "_cancel_foreground_llm" in called
    assert "_stop_all_llm" not in called

    background_tree = ast.parse(
        (ROOT / "lumina_lite" / "companion" / "background_agent.py").read_text(
            encoding="utf-8"
        )
    )
    cancel_execution = next(
        node
        for node in ast.walk(background_tree)
        if isinstance(node, ast.FunctionDef)
        and node.name == "_cancel_active_execution"
    )
    assert any(
        isinstance(node, ast.Attribute) and node.attr == "llm_scheduler"
        for node in ast.walk(cancel_execution)
    )
    assert not any(
        isinstance(node, ast.Attribute) and node.attr == "stop"
        for node in ast.walk(cancel_execution)
    )


def test_desktop_task_deadline_includes_queue_time() -> None:
    from PySide6.QtCore import QCoreApplication

    from lumina_lite.desktop.task_runner import DesktopTaskRunner, DesktopWorkLane

    app = QCoreApplication.instance() or QCoreApplication([])
    runner = DesktopTaskRunner(lambda _error: None)
    blocker_started = threading.Event()
    release = threading.Event()
    second_ran = threading.Event()
    failures: list[str] = []
    runner.start(
        "config-blocker",
        lambda: blocker_started.set() or release.wait(2),
        lambda _result: None,
        lane=DesktopWorkLane.CONFIG,
    )
    assert blocker_started.wait(1)
    runner.start(
        "config-expiring",
        lambda: second_ran.set(),
        lambda _result: None,
        lane=DesktopWorkLane.CONFIG,
        deadline_seconds=0.02,
        failed=failures.append,
    )
    time.sleep(0.05)
    release.set()
    assert runner.wait_for_done(2_000)
    deadline = time.monotonic() + 1
    while runner.is_running("config-expiring") and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert failures == ["desktop_task_deadline_expired"]
    assert not second_ran.is_set()


def test_every_desktop_task_submission_declares_its_lane() -> None:
    violations: list[str] = []
    for path in (ROOT / "lumina_lite" / "desktop").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                not isinstance(node, ast.Call)
                or not isinstance(node.func, ast.Attribute)
                or node.func.attr != "start"
            ):
                continue
            owner = ast.unparse(node.func.value)
            if "task_runner" not in owner:
                continue
            if not any(keyword.arg == "lane" for keyword in node.keywords):
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert violations == []


def test_desktop_task_cancellation_and_settlement_are_exactly_once() -> None:
    from PySide6.QtCore import QCoreApplication

    from lumina_lite.desktop.task_runner import DesktopTaskRunner, DesktopWorkLane

    app = QCoreApplication.instance() or QCoreApplication([])
    runner = DesktopTaskRunner(lambda _error: None)
    started = threading.Event()
    release = threading.Event()
    cancellation_calls: list[bool] = []
    settlements: list[bool] = []
    completions: list[object] = []
    runner.start(
        "cancel-once",
        lambda: started.set() or release.wait(2),
        completions.append,
        lane=DesktopWorkLane.IO,
        cancel=lambda: cancellation_calls.append(True) or release.set(),
        settled=lambda: settlements.append(True),
    )
    assert started.wait(1)
    assert runner.cancel("cancel-once")
    assert runner.cancel("cancel-once")
    assert runner.wait_for_done(2_000)
    deadline = time.monotonic() + 1
    while runner.is_running("cancel-once") and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert cancellation_calls == [True]
    assert settlements == [True]
    assert completions == []


class _PublicationTurns:
    def __init__(self) -> None:
        self.records: dict[str, dict[str, object]] = {}
        self.calls = 0

    def record_completed_idempotent(
        self,
        context: CompanionContext,
        *,
        user_message: str,
        assistant_message: str,
        role_metadata: dict[str, object],
        delivery_id: str,
    ) -> tuple[str, dict[str, object], bool]:
        del user_message, role_metadata
        self.calls += 1
        existing = self.records.get(delivery_id)
        if existing is not None:
            return context.turn_id, existing, False
        persisted = {"assistant_message": assistant_message}
        self.records[delivery_id] = persisted
        return context.turn_id, persisted, True


def test_task_result_outbox_retries_without_duplicate_history_or_live_events(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.task_result_publication import (
        TaskResultPublication,
        TaskResultPublicationService,
        TaskResultPublicationStore,
        result_delivery_id,
    )

    delivery_id = result_delivery_id("task-outbox", 1)
    store = TaskResultPublicationStore(tmp_path / "tasks")
    store.stage(
        TaskResultPublication(
            delivery_id=delivery_id,
            task_id="task-outbox",
            revision=1,
            context=CompanionContext("user", "User", "yexi", session_id="session"),
            assistant_message="任务完成。",
            speech_message="任务完成。",
            tts_style="natural",
            role_metadata={},
            task_result_summary={"artifacts": [], "omitted_count": {}},
        )
    )
    turns = _PublicationTurns()
    events = EventBus()
    live: list[EventType] = []
    speech: list[str] = []
    events.subscribe(lambda event: live.append(event.type))
    service = TaskResultPublicationService(
        store=store,
        turns=lambda: turns,  # type: ignore[arg-type,return-value]
        events=events,
        schedule_curation=lambda: None,
        queue_speech=lambda message, _style: speech.append(message),
    )

    service.publish(delivery_id)
    service.publish(delivery_id)

    assert turns.calls == 1
    assert len(turns.records) == 1
    assert live == [
        EventType.ASSISTANT_MESSAGE_STARTED,
        EventType.ASSISTANT_MESSAGE_DELTA,
        EventType.ASSISTANT_MESSAGE_FINISHED,
    ]
    assert speech == ["任务完成。"]
    assert store.get(delivery_id).status == "presented"  # type: ignore[union-attr]
    store.advance(delivery_id, "acknowledged")
    assert store.pending() == []


def test_task_result_outbox_recovers_crash_after_history_commit(
    tmp_path: Path,
) -> None:
    from lumina_lite.companion.task_result_publication import (
        TaskResultPublication,
        TaskResultPublicationService,
        TaskResultPublicationStore,
        result_delivery_id,
    )

    class CrashAfterHistoryStore(TaskResultPublicationStore):
        crash_once = True

        def advance(self, delivery_id, status, *, last_error=""):
            if status == "history_committed" and self.crash_once:
                self.crash_once = False
                raise RuntimeError("injected_crash_after_history_commit")
            return super().advance(delivery_id, status, last_error=last_error)

    delivery_id = result_delivery_id("task-crash-window", 1)
    store = CrashAfterHistoryStore(tmp_path / "tasks")
    store.stage(
        TaskResultPublication(
            delivery_id=delivery_id,
            task_id="task-crash-window",
            revision=1,
            context=CompanionContext("user", "User", "yexi", session_id="session"),
            assistant_message="任务完成。",
            speech_message="任务完成。",
            tts_style="natural",
            role_metadata={},
            task_result_summary={"artifacts": [], "omitted_count": {}},
        )
    )
    turns = _PublicationTurns()
    events = EventBus()
    live: list[EventType] = []
    events.subscribe(lambda event: live.append(event.type))
    service = TaskResultPublicationService(
        store=store,
        turns=lambda: turns,  # type: ignore[arg-type,return-value]
        events=events,
        schedule_curation=lambda: None,
        queue_speech=lambda _message, _style: None,
    )

    with pytest.raises(RuntimeError, match="injected_crash"):
        service.publish(delivery_id)
    assert len(turns.records) == 1
    assert store.get(delivery_id).status == "staged"  # type: ignore[union-attr]

    service.publish(delivery_id)

    assert len(turns.records) == 1
    assert turns.calls == 2
    assert live == [
        EventType.ASSISTANT_MESSAGE_STARTED,
        EventType.ASSISTANT_MESSAGE_DELTA,
        EventType.ASSISTANT_MESSAGE_FINISHED,
    ]
    assert store.get(delivery_id).status == "presented"  # type: ignore[union-attr]


def test_lumina_ack_failure_releases_claim_for_reconnect_retry() -> None:
    from lumina_lite.companion.lumina_cli_task_manager import LuminaCliTaskManager

    class Client:
        client_id = "client-test"

        def __init__(self) -> None:
            self.ack_attempts = 0

        def add_notification_listener(self, _listener):
            return lambda: None

        def request(self, method: str, params: dict[str, object]):
            assert method == "task.acknowledge"
            assert params == {"id": "task-lumina-retry"}
            self.ack_attempts += 1
            if self.ack_attempts == 1:
                raise ConnectionError("injected_disconnect")
            return {"ok": True}

    class Backend:
        engine = "Lumina CLI"
        permission_mode = "plan"

        def __init__(self) -> None:
            self.client = Client()

        def close(self) -> None:
            return

    backend = Backend()
    manager = LuminaCliTaskManager(
        events=EventBus(),
        backend=backend,  # type: ignore[arg-type]
    )
    durable_publications: list[str] = []

    assert not manager.commit_finalization(
        "task-lumina-retry",
        lambda: durable_publications.append("published"),
    )
    assert manager.commit_finalization(
        "task-lumina-retry",
        lambda: durable_publications.append("published"),
    )

    assert durable_publications == ["published", "published"]
    assert backend.client.ack_attempts == 2
    assert manager._presentation_claimed == set()
