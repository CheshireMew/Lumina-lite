from __future__ import annotations

import base64
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from lumina_lite.companion.runtime import CompanionRuntime
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.events import EventBus, EventType, RuntimeEvent
from lumina_lite.desktop.app_shell import DesktopShell
from lumina_lite.desktop.qml_bridge import QmlBridge
from lumina_lite.desktop.qml_system_bridge import IncrementalLogTailReader
from lumina_lite.memory.conversation_history_store import ConversationHistoryStore
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService

_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def test_hidden_avatar_surfaces_stop_timeline_and_skip_python_decode() -> None:
    script = r'''
import time
from PySide6.QtCore import QObject
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication
from lumina_lite.avatar.frame_cache import shared_image_cache
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController

class View(QObject):
    def set_frame(self, *_args): pass
    def transition_to_frame(self, *_args, **_kwargs): pass

app = QApplication.instance() or QApplication([])
controller = AvatarPlaybackController()
projected = []
controller.frame_changed.connect(lambda path, *_anchor: projected.append(path))
controller.register_surface("avatar-window")
controller.register_surface("control-window")
view = View()
controller.bind_view(view, lambda *_args: QPixmap(2, 2), surface_id="avatar-window")
loads = []
original = shared_image_cache.load
def load(path):
    loads.append(str(path))
    image = QImage(4, 4, QImage.Format.Format_ARGB32)
    image.fill(0xff00ff00)
    return image
shared_image_cache.load = load
controller.set_frames(["a.webp", "b.webp", "c.webp"], fps=30, frame_duration_ms=0,
    display_name="Avatar", motion="idle", loop=True, anchor_x=0.5, anchor_y=1.0)
assert not controller.timer_is_active()
assert loads == []
controller.set_surface_active("control-window", True)
assert controller.timer_is_active()
deadline = time.monotonic() + 0.15
while time.monotonic() < deadline:
    app.processEvents()
    time.sleep(0.005)
assert len(projected) > 2
assert loads == []
assert controller.cache_metrics()["decoded_bytes"] == 0
controller.set_surface_active("avatar-window", True)
deadline = time.monotonic() + 1
while not loads and time.monotonic() < deadline:
    app.processEvents()
    time.sleep(0.005)
assert loads
controller.set_surface_active("avatar-window", False)
assert controller.timer_is_active()
assert controller.cache_metrics()["decoded_bytes"] == 0
assert shared_image_cache.metrics()["bytes"] == 0
controller.set_surface_active("control-window", False)
assert not controller.timer_is_active()
controller.stop()
shared_image_cache.load = original
print("avatar-lifecycle-performance-ok")
'''
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "avatar-lifecycle-performance-ok" in result.stdout


def test_avatar_registry_reuses_validated_assets_and_invalidates_on_directory_change(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import lumina_lite.avatar.registry as registry_module
    from lumina_lite.avatar.registry import (
        clear_avatar_resolution_cache,
        list_avatar_options,
        resolve_registered_avatar,
    )
    from lumina_lite.avatar.sprite_player import clear_motion_frame_cache

    avatar = tmp_path / "sample"
    frames = avatar / "idle"
    frames.mkdir(parents=True)
    (avatar / "avatar.json").write_text(
        '{"avatar_id":"sample","display_name":"Sample","default_motion":"idle",'
        '"motions":{"idle":{"path":"idle","fps":8,"loop":true}}}',
        encoding="utf-8",
    )
    for index in range(5):
        (frames / f"{index:04d}.png").write_bytes(_PNG_1X1)
    clear_avatar_resolution_cache()
    clear_motion_frame_cache()
    validations = 0
    original = registry_module.validate_avatar_image_header

    def counted(path, *args, **kwargs):
        nonlocal validations
        validations += 1
        return original(path, *args, **kwargs)

    monkeypatch.setattr(registry_module, "validate_avatar_image_header", counted)
    assert [item.avatar_id for item in list_avatar_options(tmp_path)] == ["sample"]
    assert validations == 0
    resolve_registered_avatar("sample", tmp_path)
    assert validations == 5
    resolve_registered_avatar("sample", tmp_path)
    assert validations == 5
    (frames / "0005.png").write_bytes(_PNG_1X1)
    resolve_registered_avatar("sample", tmp_path)
    assert validations == 11


def test_provider_registry_import_and_construction_leave_optional_voice_stacks_lazy(
    tmp_path: Path,
) -> None:
    script = r'''
import sys
from pathlib import Path
from lumina_lite.config.models import AppConfig, AppSection, ProvidersSection
from lumina_lite.providers.registry import ProviderRegistry
config = AppConfig(
    app=AppSection(data_dir=Path(sys.argv[1])),
    providers=ProvidersSection(stt="sensevoice", tts="edge"),
)
registry = ProviderRegistry(config)
assert not registry.stt.is_loaded
assert not registry.tts.is_loaded
registry.capability_status()
assert not registry.stt.is_loaded
assert not registry.tts.is_loaded
assert "numpy" not in sys.modules
assert "sherpa_onnx" not in sys.modules
assert "edge_tts" not in sys.modules
assert "PySide6.QtMultimedia" not in sys.modules
print("provider-lazy-import-ok")
'''
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "provider-lazy-import-ok" in result.stdout


def test_cli_capability_and_claude_help_probes_are_cached_per_backend(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import lumina_lite.companion.agent_backend_claude as claude_module
    import lumina_lite.companion.agent_capability_probe as probe_module
    from lumina_lite.companion.agent_backend_claude import ClaudeCodeBackend
    from lumina_lite.companion.agent_cli_protocol import CLAUDE_CLI_ARGV_POLICY

    calls = {"version": 0, "help": 0}
    monkeypatch.setattr(
        probe_module,
        "find_external_executable",
        lambda *_args, **_kwargs: "claude.exe",
    )

    def fake_run(command, **_kwargs):
        option = command[-1]
        calls["help" if option == "--help" else "version"] += 1
        output = (
            " ".join(sorted(CLAUDE_CLI_ARGV_POLICY.owned_options))
            if option == "--help"
            else "1.2.3"
        )
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(probe_module, "run_external_process", fake_run)
    monkeypatch.setattr(claude_module, "run_external_process", fake_run)
    backend = ClaudeCodeBackend(
        events=EventBus(),
        workspace_root=tmp_path,
        state_root=tmp_path / "state",
        timeout_seconds=5,
    )
    assert backend.capability_status()["available"] is True
    assert backend.capability_status()["available"] is True
    assert calls == {"version": 1, "help": 1}


def test_capability_snapshot_does_not_hold_service_graph_lock_during_probe() -> None:
    lock = threading.RLock()
    entered = threading.Event()
    release = threading.Event()

    class Providers:
        def capability_status(self):
            entered.set()
            assert release.wait(2)
            return {"llm": {"available": True}}

    services = SimpleNamespace(
        providers=Providers(),
        agent_runtime=SimpleNamespace(
            capability_status=lambda: {"available": True}
        ),
    )
    runtime = SimpleNamespace(_service_graph_lock=lock, _services=services)
    results: list[dict[str, object]] = []
    worker = threading.Thread(
        target=lambda: results.append(CompanionRuntime.capability_snapshot(runtime))
    )
    worker.start()
    assert entered.wait(1)
    assert lock.acquire(timeout=0.2)
    lock.release()
    release.set()
    worker.join(2)
    assert results[0]["agent"] == {"available": True}


def test_incremental_log_tail_returns_append_and_trim_operations(tmp_path: Path) -> None:
    path = tmp_path / "runtime.log"
    path.write_text("abcdefghij", encoding="utf-8")
    reader = IncrementalLogTailReader(max_bytes=10)
    first = reader.read(path, omitted_notice="older")
    assert first is not None and first.reset
    display = first.payload
    with path.open("a", encoding="utf-8") as handle:
        handle.write("klm")
    second = reader.read(path, omitted_notice="older")
    assert second is not None and second.reset
    display = second.payload
    with path.open("a", encoding="utf-8") as handle:
        handle.write("nop")
    third = reader.read(path, omitted_notice="older")
    assert third is not None and not third.reset
    display = (
        display[: third.trim_start]
        + display[third.trim_start + third.trim_count :]
        + third.payload
    )
    assert display == third.text
    assert third.payload == "nop"
    assert reader.read(path, omitted_notice="older") is None


def test_history_catalog_parsing_and_search_index_are_reused_incrementally(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import lumina_lite.memory.conversation_history_store as history_module

    root = tmp_path / "memory"
    writer = ConversationHistoryStore(root)
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index in range(100):
        writer.append_turn(
            context=CompanionContext(
                user_id="user",
                user_name="User",
                avatar_id="avatar",
                turn_id=f"turn_{index:04d}",
            ),
            user_message=f"message needle-{index % 7}",
            assistant_message=f"reply {index}",
            created_at=base + timedelta(seconds=index),
        )
    store = ConversationHistoryStore(root)
    reads = 0
    original = history_module._read_history_file

    def counted(path):
        nonlocal reads
        reads += 1
        return original(path)

    monkeypatch.setattr(history_module, "_read_history_file", counted)
    assert len(store.list_turns(10)) == 10
    assert reads == 10
    assert len(store.list_turns(10)) == 10
    assert reads == 10
    assert store.search("needle-3", limit=5)
    assert reads == 100
    assert store.search("needle-3", limit=5)
    assert reads == 100
    store.append_turn(
        context=CompanionContext(
            user_id="user",
            user_name="User",
            avatar_id="avatar",
            turn_id="turn_new",
        ),
        user_message="latest needle-3",
        assistant_message="new reply",
        created_at=base + timedelta(seconds=200),
    )
    assert any(item["id"] == "turn_new" for item in store.search("needle-3", 5))
    assert reads == 100


def test_role_memory_reads_share_one_markdown_source_snapshot(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store = MarkdownMemoryStore(tmp_path / "memory")
    memory = MemoryService(store=store, event_bus=EventBus(), recent_turn_limit=20)
    for index in range(30):
        memory.create_memory_item(
            category="preference",
            content=f"preference {index}",
            source="manual",
        )
    scans = 0
    original = store._iter_memory_paths_locked

    def counted():
        nonlocal scans
        scans += 1
        yield from original()

    monkeypatch.setattr(store, "_iter_memory_paths_locked", counted)
    with memory.read_snapshot():
        memory.list_role_evidence_candidates(limit=64, char_limit=24_000)
        memory.role_memory_controls()
        memory.task_execution_context_sources()
    assert scans == 1


def test_raw_agent_telemetry_stays_out_of_desktop_qt_event_queues() -> None:
    posted: list[RuntimeEvent] = []
    receiver = SimpleNamespace(
        _event_bridge=SimpleNamespace(post=posted.append),
        _shell_event_bridge=SimpleNamespace(post=posted.append),
    )
    raw = RuntimeEvent(EventType.AGENT_CLI_OUTPUT_DELTA, {"task_id": "task", "delta": "x"})
    status = RuntimeEvent(EventType.AGENT_TASK_STATUS_CHANGED, {"task_id": "task"})
    config = RuntimeEvent(EventType.CONFIG_CHANGED, {"sections": []})
    QmlBridge.post_event(receiver, raw)
    QmlBridge.post_event(receiver, status)
    DesktopShell._post_shell_event(receiver, raw)
    DesktopShell._post_shell_event(receiver, config)
    assert posted == [status, config]
