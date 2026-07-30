from __future__ import annotations

import os
import sys
from pathlib import Path

from lumina_lite.companion.lumina_cli_protocol import (
    LUMINA_CLI_RUNTIME_VERSION,
)
from lumina_lite.subprocess_environment import find_external_executable

LUMINA_CLI_VERSION = LUMINA_CLI_RUNTIME_VERSION
LUMINA_CLI_BUNDLED_RELATIVE_PATH = Path("lumina-cli/lumina.exe")
LUMINA_CLI_BUNDLED_AGENT_HOST_RELATIVE_PATH = Path(
    "lumina-cli/lumina-agent.exe"
)
LUMINA_CLI_BUNDLED_SANDBOX_RELATIVE_PATH = Path(
    "lumina-cli/lumina-sandbox.ps1"
)
LUMINA_CLI_BUNDLED_JS_RELATIVE_PATH = Path(
    "lumina-cli/packages/cli/dist/cli.js"
)


def application_root() -> Path:
    if getattr(sys, "frozen", False):
        bundle_root = str(getattr(sys, "_MEIPASS", "") or "").strip()
        if bundle_root:
            return Path(bundle_root).resolve()
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def lumina_cli_command() -> tuple[str, ...]:
    override = str(
        os.environ.get("LUMINA_LITE_CLI_EXECUTABLE") or ""
    ).strip()
    if override:
        return _command_for_entry(Path(override).expanduser())

    development_root = str(
        os.environ.get("LUMINA_CLI_DEV_ROOT") or ""
    ).strip()
    if development_root:
        native_entry = (
            Path(development_root).expanduser()
            / "packages"
            / "cli"
            / "dist"
            / "lumina.exe"
        )
        return _command_for_entry(native_entry)

    root = application_root()
    native_entry = root / LUMINA_CLI_BUNDLED_RELATIVE_PATH
    if native_entry.is_file():
        return (str(native_entry.resolve()),)
    if not getattr(sys, "frozen", False):
        sibling_entry = (
            root.parent
            / "Lumina-CLI"
            / "packages"
            / "cli"
            / "dist"
            / "lumina.exe"
        )
        if sibling_entry.is_file():
            return (str(sibling_entry.resolve()),)
    return _command_for_entry(root / LUMINA_CLI_BUNDLED_JS_RELATIVE_PATH)


def lumina_cli_runtime_files() -> dict[str, str]:
    command = lumina_cli_command()
    development_root = str(
        os.environ.get("LUMINA_CLI_DEV_ROOT") or ""
    ).strip()
    if development_root:
        development_path = Path(development_root).expanduser()
        agent_host = (
            development_path
            / "packages"
            / "coding-agent"
            / "dist"
            / "lumina-agent.exe"
        )
        sandbox_helper = (
            development_path
            / "packages"
            / "cli"
            / "dist"
            / "lumina-sandbox.ps1"
        )
    else:
        root = application_root()
        agent_host = root / LUMINA_CLI_BUNDLED_AGENT_HOST_RELATIVE_PATH
        sandbox_helper = root / LUMINA_CLI_BUNDLED_SANDBOX_RELATIVE_PATH
        if not getattr(sys, "frozen", False) and not agent_host.is_file():
            sibling_dist = (
                root.parent
                / "Lumina-CLI"
                / "packages"
            )
            agent_host = (
                sibling_dist
                / "coding-agent"
                / "dist"
                / "lumina-agent.exe"
            )
            sandbox_helper = (
                sibling_dist
                / "cli"
                / "dist"
                / "lumina-sandbox.ps1"
            )
    return {
        "command": str(command[0]) if command else "",
        "cli_entry": str(command[1]) if len(command) > 1 else (
            str(command[0]) if command else ""
        ),
        "agent_host": (
            str(agent_host.resolve()) if agent_host.is_file() else ""
        ),
        "sandbox_helper": (
            str(sandbox_helper.resolve())
            if sandbox_helper.is_file()
            else ""
        ),
        "expected_version": LUMINA_CLI_VERSION,
    }


def lumina_cli_runtime_available() -> bool:
    files = lumina_cli_runtime_files()
    return bool(
        files["command"]
        and files["agent_host"]
        and files["sandbox_helper"]
    )


def _command_for_entry(entry: Path) -> tuple[str, ...]:
    try:
        resolved = entry.resolve()
    except OSError:
        return ()
    if not resolved.is_file():
        return ()
    if resolved.suffix.lower() in {".js", ".mjs", ".cjs"}:
        node = find_external_executable("node")
        return (node, str(resolved)) if node else ()
    return (str(resolved),)
