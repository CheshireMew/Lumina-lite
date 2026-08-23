from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from lumina_lite.config.models import AppConfig, AppSection
from lumina_lite.desktop.single_instance import instance_server_names


def _run_isolated_startup(
    tmp_path: Path,
    script: str,
) -> dict[str, object]:
    completed = subprocess.run(
        [sys.executable, "-", str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1],
        env={
            **os.environ,
            "QT_QPA_PLATFORM": "offscreen",
            "QML_DISABLE_DISK_CACHE": "1",
        },
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    result_line = next(
        (
            line
            for line in reversed(completed.stdout.splitlines())
            if line.startswith("LUMINA_RESULT=")
        ),
        "",
    )
    assert result_line, completed.stdout
    value = json.loads(result_line.removeprefix("LUMINA_RESULT="))
    assert isinstance(value, dict)
    return value


def test_single_instance_names_cover_config_and_data_truth_boundaries(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config" / ".." / "config" / "lumina-lite.toml"
    data = tmp_path / "data"

    names = instance_server_names(config_path=config, data_dir=data)
    same_names = instance_server_names(
        config_path=config.resolve(strict=False),
        data_dir=data.resolve(strict=False),
    )
    changed_config = instance_server_names(
        config_path=tmp_path / "other.toml",
        data_dir=data,
    )
    changed_data = instance_server_names(
        config_path=config,
        data_dir=tmp_path / "other-data",
    )

    assert names == same_names
    assert len(set(names)) == 2
    assert changed_config[0] != names[0]
    assert changed_config[1] == names[1]
    assert changed_data[0] == names[0]
    assert changed_data[1] != names[1]


def test_desktop_main_creates_qapplication_before_loading_config_and_reports_failure(
    tmp_path: Path,
) -> None:
    result = _run_isolated_startup(
        tmp_path,
        r'''
import json
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

import lumina_lite.main as main_module
from lumina_lite.config.service import ConfigService

root = Path(sys.argv[1])
observed = {}

def fail_load(_cls):
    observed["app_created"] = isinstance(
        QApplication.instance(),
        QApplication,
    )
    raise RuntimeError("broken startup config")

main_module._configure_bootstrap_logging = lambda: root / "bootstrap.log"
ConfigService.load = classmethod(fail_load)
main_module._show_startup_failure = (
    lambda app, error, *, log_path: observed.update(
        {
            "reported_app_same": app is QApplication.instance(),
            "error": str(error),
            "log_path": str(log_path),
        }
    )
)
sys.argv = ["lumina-lite"]
observed["return_code"] = main_module.main()
print("LUMINA_RESULT=" + json.dumps(observed), flush=True)
''',
    )

    assert result == {
        "app_created": True,
        "reported_app_same": True,
        "error": "broken startup config",
        "log_path": str(tmp_path / "bootstrap.log"),
        "return_code": 1,
    }


def test_desktop_main_closes_single_instance_guard_when_shell_startup_fails(
    tmp_path: Path,
) -> None:
    result = _run_isolated_startup(
        tmp_path,
        r'''
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import lumina_lite.desktop.app_shell as shell_module
import lumina_lite.desktop.single_instance as single_instance_module
import lumina_lite.main as main_module
from lumina_lite.config.models import AppConfig, AppSection
from lumina_lite.config.service import ConfigService

root = Path(sys.argv[1])
service = SimpleNamespace(
    path=root / "lumina-lite.toml",
    config=AppConfig(app=AppSection(data_dir=root / "data")),
)
observed = {"closed": 0}

class FakeGuard:
    def __init__(self, **_kwargs):
        self.activation_requested = SimpleNamespace(
            connect=lambda _callback: None
        )

    def acquire_or_notify(self):
        return True

    def close(self):
        observed["closed"] += 1

class FailingShell:
    def __init__(self, **_kwargs):
        raise RuntimeError("shell construction failed")

main_module._configure_bootstrap_logging = lambda: root / "bootstrap.log"
main_module._configure_runtime_logging = (
    lambda _data_dir, *, fallback: root / "runtime.log"
)
ConfigService.load = classmethod(lambda _cls: service)
single_instance_module.SingleInstanceGuard = FakeGuard
shell_module.DesktopShell = FailingShell
main_module._show_startup_failure = (
    lambda app, error, *, log_path: observed.update(
        {"error": str(error), "log_path": str(log_path)}
    )
)
sys.argv = ["lumina-lite"]
observed["return_code"] = main_module.main()
print("LUMINA_RESULT=" + json.dumps(observed), flush=True)
''',
    )

    assert result == {
        "closed": 1,
        "error": "shell construction failed",
        "log_path": str(tmp_path / "runtime.log"),
        "return_code": 1,
    }


def test_startup_failure_dialog_is_bounded_and_redacts_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PySide6.QtWidgets import QMessageBox

    import lumina_lite.main as main_module

    shown: dict[str, str] = {}
    monkeypatch.setenv("QT_QPA_PLATFORM", "windows")
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda _parent, title, message: shown.update(
            {"title": title, "message": message}
        ),
    )

    main_module._show_startup_failure(
        object(),
        RuntimeError("api_key=super-secret " + "x" * 4_000),
        log_path=tmp_path / "lumina-lite.log",
    )

    assert shown["title"] == "Lumina Lite 启动失败"
    assert "super-secret" not in shown["message"]
    assert str(tmp_path / "lumina-lite.log") in shown["message"]
    assert len(shown["message"]) < 2_300


def test_second_desktop_process_notifies_primary_before_shell_construction(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "lumina-lite.toml"
    data_dir = tmp_path / "data"
    config_path.write_text(
        "\n".join(
            (
                "[app]",
                f'data_dir = "{data_dir.as_posix()}"',
                "",
                "[providers]",
                'stt = "none"',
                'tts = "none"',
            )
        )
        + "\n",
        encoding="utf-8",
    )
    secondary_config_path = tmp_path / "secondary-lumina-lite.toml"
    secondary_config_path.write_text(
        config_path.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    probe = tmp_path / "single_instance_probe.py"
    probe.write_text(
        "\n".join(
            (
                "import os",
                "import time",
                "from pathlib import Path",
                "from PySide6.QtCore import QTimer",
                "import lumina_lite.desktop.app_shell as shell_module",
                "root = Path(os.environ['LUMINA_TEST_PROBE_ROOT'])",
                "role = os.environ['LUMINA_TEST_PROBE_ROLE']",
                "class ProbeShell:",
                "    def __init__(self, *, config_service, app):",
                "        self.app = app",
                "        self.config_service = config_service",
                "        (root / f'{role}-constructing').write_text('yes', encoding='utf-8')",
                "        if role == 'primary':",
                "            time.sleep(1.0)",
                "        (root / f'{role}-constructed').write_text('yes', encoding='utf-8')",
                "    def show_control_window(self):",
                "        (root / 'primary-activated').write_text('yes', encoding='utf-8')",
                "        self.app.quit()",
                "    def run(self):",
                "        (root / f'{role}-ready').write_text('yes', encoding='utf-8')",
                "        QTimer.singleShot(10000, self.app.quit)",
                "        return self.app.exec()",
                "shell_module.DesktopShell = ProbeShell",
                "from lumina_lite.main import main",
                "raise SystemExit(main())",
            )
        )
        + "\n",
        encoding="utf-8",
    )
    environment = dict(os.environ)
    environment.update(
        {
            "LUMINA_LITE_CONFIG_PATH": str(config_path),
            "LUMINA_TEST_PROBE_ROOT": str(tmp_path),
            "QT_QPA_PLATFORM": "offscreen",
        }
    )
    project_root = Path(__file__).resolve().parents[1]
    environment["PYTHONPATH"] = os.pathsep.join(
        value
        for value in (
            str(project_root),
            environment.get("PYTHONPATH", ""),
        )
        if value
    )
    primary_environment = {
        **environment,
        "LUMINA_TEST_PROBE_ROLE": "primary",
    }
    primary = subprocess.Popen(
        [sys.executable, str(probe)],
        cwd=project_root,
        env=primary_environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10
        while (
            not (tmp_path / "primary-constructing").exists()
            and time.monotonic() < deadline
            and primary.poll() is None
        ):
            time.sleep(0.02)
        assert (tmp_path / "primary-constructing").is_file(), primary.communicate(
            timeout=1
        )

        secondary = subprocess.run(
            [sys.executable, str(probe)],
            cwd=project_root,
            env={
                **environment,
                "LUMINA_LITE_CONFIG_PATH": str(secondary_config_path),
                "LUMINA_TEST_PROBE_ROLE": "secondary",
            },
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

        assert secondary.returncode == 0, secondary.stderr
        assert not (tmp_path / "secondary-constructing").exists()
        assert not (tmp_path / "secondary-constructed").exists()
        assert not (tmp_path / "secondary-ready").exists()
        assert primary.wait(timeout=10) == 0
        assert (tmp_path / "primary-activated").is_file()
        assert (tmp_path / "primary-constructed").is_file()
    finally:
        if primary.poll() is None:
            primary.terminate()
            try:
                primary.wait(timeout=3)
            except subprocess.TimeoutExpired:
                primary.kill()
                primary.wait(timeout=3)
