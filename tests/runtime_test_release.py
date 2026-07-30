from __future__ import annotations

import re
import string
from pathlib import Path

from lumina_lite.desktop.i18n import _TEXT, SUPPORTED_LANGUAGES

ROOT = Path(__file__).resolve().parents[1]


def test_all_locales_have_the_same_keys_and_format_placeholders() -> None:
    reference = _TEXT[SUPPORTED_LANGUAGES[0]]
    formatter = string.Formatter()
    for language in SUPPORTED_LANGUAGES[1:]:
        translated = _TEXT[language]
        assert translated.keys() == reference.keys(), language
        for key, text in reference.items():
            expected_fields = {
                name for _, name, _, _ in formatter.parse(text) if name is not None
            }
            actual_fields = {
                name
                for _, name, _, _ in formatter.parse(translated[key])
                if name is not None
            }
            assert actual_fields == expected_fields, (language, key)


def test_github_workflows_use_current_actions_with_read_only_contents() -> None:
    workflows = tuple((ROOT / ".github" / "workflows").glob("*.yml"))
    assert workflows
    for path in workflows:
        workflow = path.read_text(encoding="utf-8")
        assert "permissions:\n  contents: read" in workflow, path.name
        assert "actions/checkout@v6" in workflow, path.name
        assert "actions/checkout@v4" not in workflow, path.name
        assert "actions/setup-python@v5" not in workflow, path.name
    ci_workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    assert "actions/setup-python@v6" in ci_workflow
    assert "actions/setup-node" not in ci_workflow
    assert "npm ci" not in ci_workflow
    assert "setup-bun" not in ci_workflow
    assert "actions/upload-artifact@v7" in ci_workflow


def test_performance_workflow_only_references_live_paths_and_tests() -> None:
    workflow = (ROOT / ".github" / "workflows" / "performance.yml").read_text(
        encoding="utf-8"
    )
    assert "lumina_lite/companion/turn_service.py" not in workflow
    assert "lumina_lite/desktop/widgets/avatar_frame_view.py" not in workflow

    for raw_path in re.findall(r'- "(lumina_lite/[^"]+)"', workflow):
        local_path = raw_path.removesuffix("/**")
        assert (ROOT / local_path).exists(), raw_path

    test_sources = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (ROOT / "tests").glob("runtime_test_*.py")
    )
    node_names = re.findall(
        r"tests/test_lumina_lite_runtime\.py::([A-Za-z0-9_]+)",
        workflow,
    )
    assert node_names
    for node_name in node_names:
        assert re.search(rf"^def {re.escape(node_name)}\b", test_sources, re.MULTILINE)


def test_windows_package_keeps_gui_and_fixed_lumina_cli_boundaries() -> None:
    spec = (ROOT / "lumina_lite" / "packaging" / "lumina_lite.spec").read_text(
        encoding="utf-8"
    )
    agent_protocol = (
        ROOT / "lumina_lite" / "companion" / "agent_cli_protocol.py"
    ).read_text(encoding="utf-8")
    build = (ROOT / "scripts" / "build_lite.ps1").read_text(encoding="utf-8-sig")
    verifier = (ROOT / "scripts" / "verify_lumina_cli_runtime.ps1").read_text(
        encoding="utf-8-sig"
    )
    acquisition = (
        ROOT / "scripts" / "acquire_lumina_cli_bundle.ps1"
    ).read_text(encoding="utf-8-sig")
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    main_source = (ROOT / "lumina_lite" / "main.py").read_text(encoding="utf-8")

    assert "console=True" in spec
    assert 'hide_console="hide-early"' in spec
    assert '"lumina-cli"' in spec
    assert "LUMINA_CLI_BUNDLE_ROOT" in spec
    assert "--agent-cli" not in agent_protocol
    assert "--agent-cli" not in main_source
    assert "LUMINA_CLI_BUNDLE_ROOT" in build
    assert 'Join-Path $package "_internal/lumina-cli"' in build
    assert "Lumina CLI bundle version mismatch" in verifier
    assert '$expectedVersion = "0.2.0"' in verifier
    assert "LUMINA_CLI_BUNDLE_ROOT" in verifier
    assert "packages\\cli" not in verifier
    assert "package.json" not in verifier
    assert "lumina-agent.exe" in verifier
    assert "lumina-sandbox.ps1" in verifier
    assert "& $luminaCliVerifier -BundleRoot $luminaCliBundleRoot" in build
    assert "& $luminaCliVerifier -BundleRoot $packagedLuminaCliRoot" in build
    assert "Invoke-WebRequest" in acquisition
    assert "Get-FileHash -Algorithm SHA256" in acquisition
    assert "verify_lumina_cli_runtime.ps1" in acquisition
    assert "github.event_name == 'workflow_dispatch'" in workflow
    assert "lumina_cli_bundle_url" in workflow
    assert "lumina_cli_bundle_sha256" in workflow
    assert "acquire_lumina_cli_bundle.ps1" in workflow
    assert 'Join-Path $package "LuminaLite.exe"' in build
    assert '$env:LUMINA_LITE_SMOKE_MS = "500"' in build
    assert "$env:LUMINA_LITE_CONFIG_PATH = $smokeConfig" in build
    assert 'data_dir = "$smokeDataToml"' in build
    assert "Start-Process -FilePath $executable" in build
    assert "WaitForExit(30000)" in build
    assert "Packaged smoke test failed" in build


def test_frozen_lumina_cli_resolves_from_pyinstaller_resource_root(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import lumina_lite.config.lumina_cli_runtime as cli_runtime

    bundle = tmp_path / "_internal"
    runtime_root = bundle / "lumina-cli"
    executable = runtime_root / "lumina.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"standalone")
    (runtime_root / "lumina-agent.exe").write_bytes(b"agent")
    (runtime_root / "lumina-sandbox.ps1").write_text(
        "# packaged sandbox host\n",
        encoding="utf-8",
    )

    monkeypatch.delenv("LUMINA_LITE_CLI_EXECUTABLE", raising=False)
    monkeypatch.delenv("LUMINA_CLI_DEV_ROOT", raising=False)
    monkeypatch.setattr(cli_runtime.sys, "frozen", True, raising=False)
    monkeypatch.setattr(cli_runtime.sys, "_MEIPASS", str(bundle), raising=False)

    assert cli_runtime.application_root() == bundle.resolve()
    assert cli_runtime.lumina_cli_command() == (str(executable.resolve()),)
    assert cli_runtime.lumina_cli_runtime_available() is True


def test_local_commands_require_the_project_virtual_environment() -> None:
    start = (ROOT / "scripts" / "start_lite.ps1").read_text(encoding="utf-8-sig")
    test = (ROOT / "scripts" / "test_lite.ps1").read_text(encoding="utf-8-sig")
    package = (ROOT / "package.json").read_text(encoding="utf-8")
    setup = (ROOT / "scripts" / "setup_lite_env.ps1").read_text(
        encoding="utf-8-sig"
    )
    cli_verify = (ROOT / "scripts" / "verify_lumina_cli_runtime.ps1").read_text(
        encoding="utf-8-sig"
    )
    iteration_scripts = [
        (ROOT / "scripts" / script_name).read_text(encoding="utf-8-sig")
        for script_name in (
            "run_lite_iteration_checks.ps1",
            "continue_lite_iteration.ps1",
            "iteration_status.ps1",
        )
    ]

    assert '$python = "python"' not in start
    assert "environment is missing" in start
    assert "environment is missing" in test
    assert "scripts/test_lite.ps1" in package
    assert "@earendil-works/pi-coding-agent" not in package
    assert "setup_pi_agent.ps1" not in setup
    assert "LUMINA_CLI_BUNDLE_ROOT" in cli_verify
    assert '$expectedVersion = "0.2.0"' in cli_verify
    for script in iteration_scripts:
        assert ".venv-lite" in script
        assert '$Python = "python"' not in script
        assert "environment is missing" in script


def test_smoke_entrypoint_isolates_config_and_disables_external_providers() -> None:
    smoke = (ROOT / "lumina_lite" / "smoke.py").read_text(encoding="utf-8")
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    assert '"outputs" / "smoke"' in smoke
    assert "os.environ[CONFIG_PATH_ENV] = str(config_path)" in smoke
    assert 'os.environ["QT_QPA_PLATFORM"] = "offscreen"' in smoke
    assert 'mode = "chat"' in smoke
    assert 'tts = "none"' in smoke
    assert 'stt = "none"' in smoke
    assert "QmlSmokeErrorHandler" in smoke
    main_source = (ROOT / "lumina_lite" / "main.py").read_text(
        encoding="utf-8"
    )
    assert "install_qml_smoke_error_handler" in main_source
    assert "finish_qml_smoke" in main_source
    qml_window = (ROOT / "lumina_lite" / "desktop" / "qml_window.py").read_text(
        encoding="utf-8"
    )
    assert "_SMOKE_OVERLAYS" in qml_window
    assert '"connections"' in qml_window
    assert '"memory"' in qml_window
    assert '"setup"' in qml_window
    assert "python -m lumina_lite.smoke" in workflow


def test_smoke_qml_error_handler_rejects_runtime_errors_but_not_plain_warnings() -> None:
    import logging

    from lumina_lite.smoke import QmlSmokeErrorHandler

    handler = QmlSmokeErrorHandler()
    handler.handle(
        logging.LogRecord(
            "lumina_lite.qt",
            logging.WARNING,
            "",
            0,
            (
                "QT MESSAGE\n"
                '{"message":"ReferenceError: missingCard is not defined",'
                '"file":"file:///AvatarStage.qml"}'
            ),
            (),
            None,
        )
    )
    handler.handle(
        logging.LogRecord(
            "lumina_lite.qt",
            logging.WARNING,
            "",
            0,
            "QT MESSAGE: This plugin does not support raise()",
            (),
            None,
        )
    )
    handler.handle(
        logging.LogRecord(
            "lumina_lite.qt",
            logging.WARNING,
            "",
            0,
            "Too many arguments, ignoring 1",
            (),
            None,
        )
    )

    assert len(handler.messages) == 2
    assert "missingCard" in handler.messages[0]
    assert "Too many arguments" in handler.messages[1]
