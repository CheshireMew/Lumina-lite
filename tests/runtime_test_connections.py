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


def test_connection_check_runs_without_blocking_the_dialog() -> None:
    result = _run_qt_script(
        r'''
import time

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication, QMessageBox

import lumina_lite.desktop.widgets.ai_connections_dialog as dialog_module
from lumina_lite.config.connection_test import ConnectionTestResult
from lumina_lite.config.models import AppConfig


def slow_connection_test(**kwargs):
    time.sleep(0.35)
    return ConnectionTestResult(True, endpoint=kwargs["endpoint"], status_code=200)


app = QApplication.instance() or QApplication([])
dialog_module.test_openai_chat_connection = slow_connection_test
messages = []
dialog_module.QMessageBox.information = lambda *args, **kwargs: messages.append(args[2]) or QMessageBox.Ok
dialog = dialog_module.AiConnectionsDialog(config=AppConfig())
dialog.profile_chat_endpoint.setText("https://example.test/v1/chat/completions")
dialog.profile_chat_model.setText("test-model")

started = time.perf_counter()
dialog._test_chat_connection()
elapsed = time.perf_counter() - started
assert elapsed < 0.15, elapsed
assert not dialog.test_chat_button.isEnabled()

deadline = time.time() + 3
while not dialog.test_chat_button.isEnabled() and time.time() < deadline:
    app.processEvents()
    time.sleep(0.01)

assert dialog.test_chat_button.isEnabled()
assert "https://example.test/v1/chat/completions" in dialog.connection_test_status.text()
assert messages
dialog.reject()

def failing_connection_test(**kwargs):
    raise RuntimeError("unexpected probe failure")

dialog_module.test_openai_chat_connection = failing_connection_test
failed_dialog = dialog_module.AiConnectionsDialog(config=AppConfig())
failed_dialog.profile_chat_endpoint.setText("https://failed.example/v1/chat/completions")
failed_dialog.profile_chat_model.setText("test-model")
failed_dialog._test_chat_connection()
deadline = time.time() + 3
while not failed_dialog.test_chat_button.isEnabled() and time.time() < deadline:
    app.processEvents()
    time.sleep(0.01)
assert failed_dialog.test_chat_button.isEnabled()
assert "unexpected probe failure" in failed_dialog.connection_test_status.text()
failed_dialog.reject()
QThreadPool.globalInstance().waitForDone(3000)
print("async-connection-test-ok")
'''
    )

    assert result.returncode == 0, result.stderr
    assert "async-connection-test-ok" in result.stdout


def test_agent_settings_show_only_fields_used_by_the_selected_engine() -> None:
    result = _run_qt_script(
        r'''
from PySide6.QtWidgets import QApplication

from lumina_lite.config.models import AgentSection, AppConfig
from lumina_lite.desktop.widgets.settings_dialog import SettingsDialog

app = QApplication.instance() or QApplication([])
dialog = SettingsDialog(config=AppConfig(agent=AgentSection(engine="local_tools")))
assert dialog.agent_cli_executable.isHidden()
assert dialog.agent_cli_hint.isHidden()
assert dialog.agent_permission_mode.isHidden()
assert dialog.agent_connection_value.isHidden()

dialog.agent_engine.setCurrentIndex(dialog.agent_engine.findData("codex_cli"))
app.processEvents()
assert not dialog.agent_cli_executable.isHidden()
assert not dialog.agent_cli_hint.isHidden()
assert not dialog.agent_permission_mode.isHidden()
assert not dialog.agent_connection_value.isHidden()
assert dialog.agent_permission_mode.isEnabled()

dialog.agent_permission_mode.setCurrentIndex(dialog.agent_permission_mode.findData("accept_edits"))
dialog.agent_engine.setCurrentIndex(dialog.agent_engine.findData("claude_code"))
app.processEvents()
assert not dialog.agent_permission_mode.isEnabled()
assert dialog.agent_permission_mode.currentData() == "plan"

dialog.agent_engine.setCurrentIndex(dialog.agent_engine.findData("local_tools"))
dialog.agent_cli_executable.setText('ignored-for-local-tools')
patches = []
dialog.settings_saved.connect(patches.append)
dialog._save()
assert patches[-1]["agent"]["cli_executable"] == ""
print("engine-fields-ok")
'''
    )

    assert result.returncode == 0, result.stderr
    assert "engine-fields-ok" in result.stdout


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


def test_claude_code_cannot_enable_unbounded_edit_permissions() -> None:
    from lumina_lite.config.models import AgentSection, AppConfig
    from lumina_lite.config.service import ConfigService

    service = ConfigService.in_memory(AppConfig(agent=AgentSection(engine="claude_code")))

    try:
        service.update({"agent": {"permission_mode": "accept_edits"}}, persist=False)
    except ValueError as exc:
        assert "read-only plan mode" in str(exc)
    else:
        raise AssertionError("Claude Code edit mode bypassed the workspace boundary")

    try:
        service.update(
            {
                "agent": {
                    "engine": "codex_cli",
                    "cli_executable": "python",
                }
            },
            persist=False,
        )
    except ValueError as exc:
        assert "does not match" in str(exc)
    else:
        raise AssertionError("an arbitrary executable entered the Codex sandbox boundary")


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

    spec_text = (root / "lumina_lite" / "packaging" / "lumina_lite.spec").read_text(encoding="utf-8")
    build_text = (root / "scripts" / "build_lite.ps1").read_text(encoding="utf-8-sig")
    assert "qt_runtime_allowlist.json" in spec_text
    assert "qt_runtime_allowlist.json" in build_text
    assert "in ALLOWED_QT_PLUGIN_FILES" in spec_text
    assert "$allowedQtPlugins -notcontains $_" in build_text
    assert "UNUSED_QT_RUNTIME_FILES" not in spec_text
    assert "$unexpectedQtFiles" not in build_text
