from __future__ import annotations

import json
import os
import re
import string
import subprocess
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
    assert "scripts/build_lite.ps1" not in ci_workflow
    assert "runs-on: windows-latest" in ci_workflow
    assert "ubuntu-latest" not in ci_workflow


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
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(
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
    assert "LUMINA_CLI_RUNTIME_VERSION" in verifier
    assert "LUMINA_CLI_BUNDLE_ROOT" in verifier
    assert "packages\\cli" not in verifier
    assert "package.json" not in verifier
    assert "lumina-agent.exe" in verifier
    assert "lumina-sandbox.ps1" in verifier
    assert "& $luminaCliVerifier -BundleRoot $luminaCliBundleRoot" in build
    assert "& $luminaCliVerifier -BundleRoot $packagedLuminaCliRoot" in build
    for notice in (
        "LICENSE",
        "LICENSING.md",
        "ASSET-LICENSE.md",
        "THIRD_PARTY_NOTICES.md",
    ):
        assert notice in build
    assert "lumina_lite.tooling.third_party_notices" in build
    assert "THIRD_PARTY_INVENTORY.json" in (
        ROOT / "THIRD_PARTY_NOTICES.md"
    ).read_text(encoding="utf-8")
    assert '"LICENSE"' in verifier
    assert '"THIRD_PARTY_NOTICES.md"' in verifier
    assert "Invoke-WebRequest" in acquisition
    assert "Get-FileHash -Algorithm SHA256" in acquisition
    assert "verify_lumina_cli_runtime.ps1" in acquisition
    assert 'tags: ["v*"]' in workflow
    assert "contents: write" in workflow
    assert "lumina_cli_bundle_url" in workflow
    assert "lumina_cli_bundle_sha256" in workflow
    assert "git merge-base --is-ancestor" in workflow
    assert "from lumina_lite import __version__" in workflow
    assert "lumina_lite.tooling.quality_gate" in workflow
    assert "tests/test_lumina_lite_runtime.py -q" in workflow
    assert "acquire_lumina_cli_bundle.ps1" in workflow
    assert "scripts/build_lite.ps1" in workflow
    assert "Compress-Archive" in workflow
    assert "Get-FileHash -Algorithm SHA256" in workflow
    assert "gh @arguments" in workflow
    assert 'Join-Path $package "LuminaLite.exe"' in build
    assert '$env:LUMINA_LITE_SMOKE_MS = "500"' in build
    assert "$env:LUMINA_LITE_CONFIG_PATH = $smokeConfig" in build
    assert 'data_dir = "$smokeDataToml"' in build
    assert "Start-Process -FilePath $executable" in build
    assert "WaitForExit(30000)" in build
    assert "Packaged smoke test failed" in build


def test_build_storage_preflight_blocks_before_archiving_and_reports_candidates(
    tmp_path: Path,
) -> None:
    from lumina_lite.tooling.build_storage import (
        BuildStoragePolicy,
        preflight_build_storage,
    )

    archive_root = tmp_path / "archive" / "builds"
    for index in range(3):
        build = archive_root / f"build-{index}"
        build.mkdir(parents=True)
        (build / "payload.bin").write_bytes(bytes(32 + index))
    active_output = tmp_path / "dist_lite"
    active_output.mkdir()
    (active_output / "LuminaLite.exe").write_bytes(b"candidate")

    result = preflight_build_storage(
        tmp_path,
        run_id="retention-test",
        policy=BuildStoragePolicy(
            maximum_managed_bytes=1024 * 1024,
            minimum_free_bytes=0,
            expected_new_bytes=1024,
            archive_keep_count=2,
        ),
    )

    assert result["status"] == "blocked"
    assert result["preflight"]["projected_archive_count"] == 4
    assert {reason["code"] for reason in result["preflight"]["reasons"]} == {
        "archive_retention_exceeded"
    }
    assert len(result["cleanup"]["candidates"]) == 2
    assert result["cleanup"]["mode"] == "report-only"
    assert result["cleanup"]["authorized"] is False
    assert active_output.is_dir()
    assert len(tuple(archive_root.iterdir())) == 3
    manifest = tmp_path / "outputs" / "storage" / "build-runs" / "retention-test.json"
    assert json.loads(manifest.read_text(encoding="utf-8"))["status"] == "blocked"


def test_build_storage_finalization_records_the_real_owned_inventory(
    tmp_path: Path,
) -> None:
    from lumina_lite.tooling.build_storage import (
        BuildStoragePolicy,
        finalize_build_storage,
        preflight_build_storage,
    )

    policy = BuildStoragePolicy(
        maximum_managed_bytes=1024 * 1024,
        minimum_free_bytes=0,
        expected_new_bytes=1024,
        archive_keep_count=3,
    )
    preflight = preflight_build_storage(
        tmp_path,
        run_id="completed-test",
        policy=policy,
    )
    assert preflight["status"] == "passed"

    package = tmp_path / "dist_lite" / "LuminaLite"
    package.mkdir(parents=True)
    (package / "LuminaLite.exe").write_bytes(b"packaged")
    finalized = finalize_build_storage(
        tmp_path,
        run_id="completed-test",
        status="completed",
    )

    assert finalized["status"] == "completed"
    assert finalized["schema"] == "lumina-lite-build-storage-run/v2"
    inventory = {
        entry["path"]: entry for entry in finalized["owned_inventory"]
    }
    assert set(inventory) == {
        "archive/builds",
        "dist_lite",
        "build_lite",
        ".pyinstaller-cache",
        "outputs/storage/build-runs",
    }
    assert inventory["dist_lite"]["logical_bytes"] == len(b"packaged")
    assert inventory["dist_lite"]["managed_unique_bytes"] == len(b"packaged")
    assert inventory["dist_lite"]["managed_object_count"] == 1
    assert finalized["managed_allocated_bytes"] >= 0
    assert finalized["storage_totals"]["managed_object_count"] >= 2
    assert finalized["artifact_class_totals"]["deliverable"][
        "managed_object_count"
    ] == 1
    assert finalized["object_changes"]["added"]["object_count"] >= 1
    manifest = tmp_path / "outputs" / "storage" / "build-runs" / "completed-test.json"
    assert json.loads(manifest.read_text(encoding="utf-8"))["status"] == "completed"


def test_build_storage_deduplicates_hardlinks_and_reports_reclaimability(
    tmp_path: Path,
) -> None:
    from lumina_lite.tooling.build_storage import (
        BuildStoragePolicy,
        filesystem_allocated_bytes,
        preflight_build_storage,
    )

    archive = tmp_path / "archive" / "builds" / "old-build"
    archive.mkdir(parents=True)
    source = archive / "payload.bin"
    source.write_bytes(b"x" * 17)
    active = tmp_path / "dist_lite"
    active.mkdir()
    os.link(source, active / "payload.bin")
    os.link(source, tmp_path / "unregistered-link.bin")

    result = preflight_build_storage(
        tmp_path,
        run_id="hardlink-test",
        policy=BuildStoragePolicy(
            maximum_managed_bytes=1024 * 1024,
            minimum_free_bytes=0,
            expected_new_bytes=1024,
            archive_keep_count=1,
        ),
    )

    assert result["status"] == "blocked"
    assert result["preflight"]["logical_path_bytes"] == 34
    assert result["preflight"]["managed_unique_bytes"] == 17
    assert result["preflight"]["managed_object_count"] == 1
    allocated_bytes = filesystem_allocated_bytes(source)
    assert allocated_bytes > 17
    assert result["preflight"]["filesystem_allocated_bytes"] == allocated_bytes
    assert result["cleanup"]["candidate_owned_bytes"] == 17
    assert result["cleanup"]["exclusive_reclaimable_bytes"] == 0
    assert result["cleanup"]["reclaimability_status"] == "measured"
    assert source.is_file()
    assert (active / "payload.bin").is_file()
    assert (tmp_path / "unregistered-link.bin").is_file()


def test_build_storage_blocks_unknown_allocation_before_large_write(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import lumina_lite.tooling.build_storage as build_storage

    active = tmp_path / "dist_lite"
    active.mkdir()
    existing = active / "existing.bin"
    existing.write_bytes(b"existing")

    def unavailable(_path: Path) -> int:
        raise build_storage.BuildStorageError("allocation_probe_unavailable")

    monkeypatch.setattr(
        build_storage,
        "filesystem_allocated_bytes",
        unavailable,
    )
    result = build_storage.preflight_build_storage(
        tmp_path,
        run_id="unknown-allocation-test",
    )

    assert result["status"] == "blocked"
    assert result["measurement"]["status"] == "unknown"
    assert result["preflight"]["reasons"] == [
        {
            "code": "storage_measurement_unavailable",
            "detail": "allocation_probe_unavailable",
        }
    ]
    assert existing.read_bytes() == b"existing"
    manifest = (
        tmp_path
        / "outputs/storage/build-runs/unknown-allocation-test.json"
    )
    assert json.loads(manifest.read_text(encoding="utf-8"))["status"] == "blocked"


def test_build_storage_records_interrupted_run_inventory(
    tmp_path: Path,
) -> None:
    from lumina_lite.tooling.build_storage import preflight_build_storage

    first = preflight_build_storage(tmp_path, run_id="interrupted-first")
    assert first["status"] == "passed"
    residual = tmp_path / "build_lite" / "residual.bin"
    residual.parent.mkdir()
    residual.write_bytes(b"residual")

    second = preflight_build_storage(tmp_path, run_id="interrupted-second")
    assert second["status"] == "passed"
    first_manifest = json.loads(
        (
            tmp_path
            / "outputs/storage/build-runs/interrupted-first.json"
        ).read_text(encoding="utf-8")
    )
    assert first_manifest["status"] == "interrupted"
    assert first_manifest["storage_totals"]["managed_object_count"] >= 2
    assert any(
        entry["path"] == "build_lite" and entry["logical_bytes"] == len(b"residual")
        for entry in first_manifest["owned_inventory"]
    )


def test_build_entrypoint_owns_storage_preflight_and_terminal_inventory() -> None:
    build = (ROOT / "scripts" / "build_lite.ps1").read_text(encoding="utf-8-sig")
    contract = json.loads(
        (ROOT / ".project-steward" / "storage-contract.json").read_text(
            encoding="utf-8"
        )
    )

    assert "lumina_lite.tooling.build_storage preflight" in build
    assert build.index("lumina_lite.tooling.build_storage preflight") < build.index(
        "Move-Item"
    )
    assert "lumina_lite.tooling.build_storage finalize" in build
    assert contract["policy"]["cleanup_without_authorization"] == "report-only"
    assert contract["version"] == 2
    assert contract["producers"][0]["id"] == "windows-package-build"
    budget = contract["producers"][0]["budget"]
    assert budget["registered_roots_inventory_source"].endswith(
        ":registered_roots_inventory"
    )
    assert budget["filesystem_allocated_bytes_source"].endswith(
        ":filesystem_allocated_bytes"
    )
    assert budget["managed_object_identity_source"].endswith(
        ":managed_object_identity"
    )


def test_third_party_inventory_uses_the_installed_runtime_graph(
    tmp_path: Path,
) -> None:
    from importlib import metadata

    from lumina_lite.tooling.third_party_notices import (
        generate_third_party_inventory,
    )

    output = tmp_path / "release"
    output.mkdir()
    requirements = tmp_path / "runtime-requirements.txt"
    direct_names = (
        "PySide6",
        "edge-tts",
        "numpy",
        "sounddevice",
        "soundfile",
        "webrtcvad-wheels",
        "sherpa-onnx",
    )
    requirements.write_text(
        "".join(
            f"{name}=={metadata.version(name)}\n" for name in direct_names
        ),
        encoding="utf-8",
    )
    inventory = generate_third_party_inventory(
        requirements,
        output,
        notice_path=ROOT / "THIRD_PARTY_NOTICES.md",
    )

    distributions = {
        record["canonical_name"]: record for record in inventory["distributions"]
    }
    assert distributions["pyside6"]["direct"] is True
    assert distributions["edge-tts"]["direct"] is True
    assert distributions["aiohttp"]["direct"] is False
    assert distributions["sherpa-onnx-core"]["direct"] is False
    assert all(record["license_evidence"] for record in distributions.values())
    assert inventory["bundled_runtimes"][0]["name"] == "CPython"
    assert (output / "THIRD_PARTY_INVENTORY.json").is_file()
    assert (output / "third-party-licenses" / "python" / "LICENSE.txt").is_file()


def test_task_truth_documentation_matches_the_selected_backend() -> None:
    role_harness = (ROOT / "docs" / "role-harness.md").read_text(encoding="utf-8")
    architecture = (ROOT / "docs" / "agent-cli-architecture.md").read_text(
        encoding="utf-8"
    )

    for document in (role_harness, architecture):
        assert "Lumina CLI" in document
        assert "SQLite" in document
        assert "AgentTaskStore" in document
        assert "同一个任务" in document


def test_repository_guard_rejects_generated_and_oversized_new_history(
    tmp_path: Path,
) -> None:
    from lumina_lite.tooling.repository_guard import review_repository

    def git(*arguments: str) -> str:
        result = subprocess.run(
            ["git", *arguments],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        return result.stdout.strip()

    git("init", "-q")
    git("config", "user.name", "Lumina Test")
    git("config", "user.email", "lumina@example.invalid")
    (tmp_path / "README.md").write_text("baseline\n", encoding="utf-8")
    git("add", "README.md")
    git("commit", "-qm", "baseline")
    base = git("rev-parse", "HEAD")

    generated = tmp_path / "archive" / "builds" / "run"
    generated.mkdir(parents=True)
    (generated / "artifact.bin").write_bytes(b"generated")
    retired = tmp_path / "python_backend"
    retired.mkdir()
    (retired / "legacy.py").write_text("retired\n", encoding="utf-8")
    (tmp_path / "oversized.bin").write_bytes(b"x" * 65)
    git("add", ".")
    git("commit", "-qm", "add invalid artifacts")

    result = review_repository(
        tmp_path,
        base=base,
        maximum_blob_bytes=64,
    )

    assert result["status"] == "failed"
    assert {
        (violation["code"], violation["path"])
        for violation in result["violations"]
    } == {
        ("generated_artifact_in_history", "archive/builds/run/artifact.bin"),
        ("oversized_blob_in_history", "oversized.bin"),
        ("retired_path_in_history", "python_backend/legacy.py"),
    }

    git("rm", "-qr", "archive", "oversized.bin", "python_backend")
    git("commit", "-qm", "remove invalid artifacts")

    head_only = review_repository(tmp_path, maximum_blob_bytes=64)
    assert head_only["status"] == "passed"
    assert head_only["mode"] == "head-tree"

    all_history = review_repository(
        tmp_path,
        maximum_blob_bytes=64,
        all_history=True,
    )
    assert all_history["status"] == "failed"
    assert all_history["mode"] == "all-history"
    assert {
        (violation["code"], violation["path"])
        for violation in all_history["violations"]
    } == {
        ("generated_artifact_in_history", "archive/builds/run/artifact.bin"),
        ("oversized_blob_in_history", "oversized.bin"),
    }


def test_release_versions_have_one_executable_source_each() -> None:
    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    package_lock = json.loads(
        (ROOT / "package-lock.json").read_text(encoding="utf-8")
    )
    verifier = (ROOT / "scripts" / "verify_lumina_cli_runtime.ps1").read_text(
        encoding="utf-8-sig"
    )
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8"
    )

    assert "version" not in package
    assert "version" not in package_lock
    assert "version" not in package_lock["packages"][""]
    assert '$expectedVersion = "0.2.0"' not in verifier
    assert "LUMINA_CLI_RUNTIME_VERSION" in verifier
    assert "from lumina_lite import __version__" in release
    assert "LUMINA_CLI_RUNTIME_VERSION" in release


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


def test_lumina_cli_does_not_fall_back_to_legacy_javascript_entry(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import lumina_lite.config.lumina_cli_runtime as cli_runtime

    application_root = tmp_path / "app"
    legacy_entry = (
        application_root
        / "lumina-cli"
        / "packages"
        / "cli"
        / "dist"
        / "cli.js"
    )
    legacy_entry.parent.mkdir(parents=True)
    legacy_entry.write_text("// obsolete runtime entry\n", encoding="utf-8")

    monkeypatch.delenv("LUMINA_LITE_CLI_EXECUTABLE", raising=False)
    monkeypatch.delenv("LUMINA_CLI_DEV_ROOT", raising=False)
    monkeypatch.setattr(cli_runtime.sys, "frozen", False, raising=False)
    monkeypatch.setattr(cli_runtime, "application_root", lambda: application_root)

    assert cli_runtime.lumina_cli_command() == ()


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
    assert "LUMINA_CLI_RUNTIME_VERSION" in cli_verify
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
    smoke_monitor = (ROOT / "lumina_lite" / "smoke_monitor.py").read_text(
        encoding="utf-8"
    )
    assert "QmlSmokeErrorHandler" in smoke_monitor
    main_source = (ROOT / "lumina_lite" / "main.py").read_text(
        encoding="utf-8"
    )
    assert "from lumina_lite.smoke_monitor import" in main_source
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

    from lumina_lite.smoke_monitor import QmlSmokeErrorHandler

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


def test_smoke_duration_has_one_bounded_parser() -> None:
    from lumina_lite.smoke_flags import SMOKE_DURATION_ENV, smoke_duration_ms

    cases = {
        "": 0,
        " 300 ": 300,
        "-1": 0,
        "1.5": 0,
        "nan": 0,
        "2147483648": 0,
    }
    for raw_value, expected in cases.items():
        assert smoke_duration_ms({SMOKE_DURATION_ENV: raw_value}) == expected
