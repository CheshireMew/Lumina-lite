from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def _run_qt_script(script: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


def test_sensevoice_cancellation_is_reset_only_when_a_new_session_starts(monkeypatch, tmp_path: Path) -> None:
    from lumina_lite.providers.stt.sensevoice import SenseVoiceSTTProvider

    monkeypatch.setattr(SenseVoiceSTTProvider, "available", property(lambda self: True))
    provider = SenseVoiceSTTProvider(model_dir=tmp_path)
    provider.start()
    provider.stop()

    try:
        provider.transcribe_audio(object())
    except InterruptedError:
        pass
    else:
        raise AssertionError("a cancelled STT session silently restarted itself")

    provider.start()
    assert not provider._stop_event.is_set()


def test_claude_code_accepts_workspace_scoped_edit_permissions() -> None:
    from lumina_lite.config.models import AgentSection, AppConfig
    from lumina_lite.config.service import ConfigService

    service = ConfigService.in_memory(AppConfig(agent=AgentSection(cli_id="claude_code", auth_mode="account")))

    updated = service.update({"agent": {"permission_mode": "accept_edits"}}, persist=False)
    assert updated.agent.permission_mode == "accept_edits"

    try:
        service.update(
            {
                "agent": {
                    "cli_id": "lumina_agent",
                    "auth_mode": "account",
                }
            },
            persist=False,
        )
    except ValueError as exc:
        assert "does not support" in str(exc)
    else:
        raise AssertionError("an unsupported CLI model source entered the execution boundary")


def test_changing_data_dir_rebases_only_paths_derived_from_the_old_data_dir(tmp_path: Path) -> None:
    from lumina_lite.config.models import (
        AgentSection,
        AppConfig,
        AppSection,
        MemorySection,
        ProvidersSection,
    )
    from lumina_lite.config.paths import AppPaths
    from lumina_lite.config.service import ConfigService

    old_data = tmp_path / "old-data"
    service = ConfigService(
        config=AppConfig(
            app=AppSection(data_dir=old_data),
            agent=AgentSection(workspace_root=old_data / "workspace"),
            memory=MemorySection(path=old_data / "memory"),
            providers=ProvidersSection(stt_model_dir=str(old_data / "models")),
        ),
        path=None,
        paths=AppPaths.in_memory(root=tmp_path),
    )

    updated = service.update({"app": {"data_dir": "new-data"}}, persist=False)

    assert updated.app.data_dir == (tmp_path / "new-data").resolve()
    assert updated.agent.workspace_root == (tmp_path / "new-data/workspace").resolve()
    assert updated.memory.path == (tmp_path / "new-data/memory").resolve()
    assert Path(updated.providers.stt_model_dir) == (tmp_path / "new-data/models").resolve()

    external = tmp_path / "external-memory"
    updated = service.update(
        {
            "app": {"data_dir": "third-data"},
            "memory": {"path": str(external)},
        },
        persist=False,
    )
    assert updated.memory.path == external.resolve()


def _resolve_lite_environment_paths(*, venv_path: str, cache_path: str) -> subprocess.CompletedProcess[str]:
    shell = shutil.which("pwsh") or shutil.which("powershell")
    assert shell is not None, "PowerShell is required to validate the Lite environment scripts"
    setup = Path(__file__).resolve().parents[1] / "scripts" / "setup_lite_env.ps1"
    return subprocess.run(
        [
            shell,
            "-NoLogo",
            "-NoProfile",
            "-File",
            str(setup),
            "-VenvPath",
            venv_path,
            "-CachePath",
            cache_path,
            "-ResolvePathsOnly",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def test_lite_environment_paths_resolve_without_installing_dependencies(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    relative_venv = ".venv-path-regression"
    relative_cache = ".cache-path-regression"
    relative_result = _resolve_lite_environment_paths(venv_path=relative_venv, cache_path=relative_cache)

    assert relative_result.returncode == 0, relative_result.stderr
    relative_paths = json.loads(relative_result.stdout)
    assert os.path.normcase(relative_paths["venv_path"]) == os.path.normcase(str((root / relative_venv).resolve()))
    assert os.path.normcase(relative_paths["cache_path"]) == os.path.normcase(str((root / relative_cache).resolve()))
    assert not (root / relative_venv).exists()
    assert not (root / relative_cache).exists()

    if os.name == "nt":
        absolute_venv = rf"D:\Tools\lumina-lite-path-regression\{tmp_path.name}\venv"
        absolute_cache = rf"D:\Tools\lumina-lite-path-regression\{tmp_path.name}\cache"
    else:
        absolute_venv = f"/tmp/lumina-lite-path-regression/{tmp_path.name}/venv"
        absolute_cache = f"/tmp/lumina-lite-path-regression/{tmp_path.name}/cache"
    absolute_result = _resolve_lite_environment_paths(venv_path=absolute_venv, cache_path=absolute_cache)

    assert absolute_result.returncode == 0, absolute_result.stderr
    absolute_paths = json.loads(absolute_result.stdout)
    assert os.path.normcase(os.path.normpath(absolute_paths["venv_path"])) == os.path.normcase(
        os.path.normpath(absolute_venv)
    )
    assert os.path.normcase(os.path.normpath(absolute_paths["cache_path"])) == os.path.normcase(
        os.path.normpath(absolute_cache)
    )
    assert not Path(absolute_venv).exists()
    assert not Path(absolute_cache).exists()

    setup_text = (root / "scripts" / "setup_lite_env.ps1").read_text(encoding="utf-8-sig")
    assert '. $pathHelpers' in setup_text
    assert setup_text.count("Resolve-WorkspaceOrAbsolutePath") == 2


def test_qt_packaging_uses_one_closed_runtime_allowlist() -> None:
    root = Path(__file__).resolve().parents[1]
    allowlist_path = root / "lumina_lite" / "packaging" / "qt_runtime_allowlist.json"
    allowlist = json.loads(allowlist_path.read_text(encoding="utf-8"))
    plugins = set(allowlist["plugin_files"])
    modules = set(allowlist["module_files"])

    assert {
        "platforms/qwindows.dll",
        "platforms/qoffscreen.dll",
        "imageformats/qjpeg.dll",
        "imageformats/qwebp.dll",
        "multimedia/ffmpegmediaplugin.dll",
        "multimedia/windowsmediaplugin.dll",
        "styles/qmodernwindowsstyle.dll",
        "tls/qschannelbackend.dll",
    } <= plugins
    assert not any(plugin.startswith("generic/") for plugin in plugins)
    assert {
        "Qt6Qml.dll",
        "Qt6Quick.dll",
        "Qt6QuickControls2.dll",
        "Qt6QuickLayouts.dll",
        "QtQml.pyd",
        "QtQuick.pyd",
        "QtQuickControls2.pyd",
    } <= modules

    spec_text = (root / "lumina_lite" / "packaging" / "lumina_lite.spec").read_text(encoding="utf-8")
    build_text = (root / "scripts" / "build_lite.ps1").read_text(encoding="utf-8-sig")
    assert "qt_runtime_allowlist.json" in spec_text
    assert '"PySide6.QtQuick"' in spec_text
    assert '"lumina_lite" / "desktop" / "qml"' in spec_text
    assert "qt_runtime_allowlist.json" in build_text
    assert "in ALLOWED_QT_PLUGIN_FILES" in spec_text
    assert "$allowedQtPlugins -notcontains $_" in build_text
    assert "UNUSED_QT_RUNTIME_FILES" not in spec_text
    assert "$unexpectedQtFiles" not in build_text


# Qt Quick replacements for the retired dialog-specific tests above.
def test_connection_check_runs_without_blocking_the_dialog() -> None:
    result = _run_qt_script(
        r'''
import time
from pathlib import Path
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication
import lumina_lite.desktop.qml_bridge as bridge_module
from lumina_lite.config.connection_test import ConnectionTestResult
from lumina_lite.config.models import AppConfig,AppSection
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController

class FakeRuntime:
    def __init__(self): self.config=AppConfig(app=AppSection(data_dir=Path.cwd()/".tmp-qml-connection"))
    def recent_history(self,limit,*,before=None): return []
    def memory_snapshot(self): return {}
    def memory_items(self,**kwargs): return []
    def cancel_audio(self): pass

def slow_work(**kwargs):
    def run(): time.sleep(.35); return ConnectionTestResult(True,endpoint=kwargs["endpoint"],status_code=200)
    return run

bridge_module.connection_test_work=slow_work
app=QApplication.instance() or QApplication([]);runtime=FakeRuntime();playback=AvatarPlaybackController();bridge=bridge_module.QmlBridge(runtime=runtime,playback=playback)
results=[];bridge.connectionTestFinished.connect(lambda ok,msg:results.append((ok,msg)))
start=time.perf_counter();bridge.testProvider({"chat_endpoint":"https://example.test/v1/chat/completions","chat_model":"test"});assert time.perf_counter()-start<.15
deadline=time.time()+3
while not results and time.time()<deadline: app.processEvents();time.sleep(.01)
assert results and results[0][0] and "https://example.test/v1/chat/completions" in results[0][1]
QThreadPool.globalInstance().waitForDone(3000);bridge.shutdown();playback.stop();print("async-qml-connection-test-ok")
'''
    )
    assert result.returncode == 0, result.stderr
    assert "async-qml-connection-test-ok" in result.stdout


def test_agent_settings_show_only_fields_used_by_the_selected_engine() -> None:
    root = Path(__file__).resolve().parents[1]
    qml = (root / "lumina_lite/desktop/qml/views/SettingsView.qml").read_text(encoding="utf-8")
    routing = (root / "lumina_lite/desktop/qml/views/ConnectionsView.qml").read_text(encoding="utf-8")
    assert "agentEngine" not in qml
    assert "cliExecutable" not in qml
    assert "model: snapshot.agent.permission_options || []" in qml
    assert 'objectName: "agentPermissionExplanation"' in qml
    assert "root.selectedPermissionOption().detail" in qml
    assert 'snapshot.agent.cli_id === "claude_code"' not in qml
    assert "id: executionCli" in routing
    assert "id: authMode" in routing
    assert "id: executionAssignment" in routing
    assert "id: installDialog" in routing
    assert "bridge.installCli(root.pendingInstallCli)" in routing


def test_connection_editor_uses_the_scroll_view_as_its_layout_boundary() -> None:
    root = Path(__file__).resolve().parents[1]
    qml = (root / "lumina_lite/desktop/qml/views/ConnectionsView.qml").read_text(encoding="utf-8")
    assert "id: editorScroll" in qml
    assert "width: editorScroll.availableWidth" in qml
    assert "id: chatAssignment" in qml
    assert "id: executionAssignment" in qml
