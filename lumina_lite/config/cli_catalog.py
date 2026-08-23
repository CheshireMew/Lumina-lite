from __future__ import annotations

import os
import subprocess
import threading
from dataclasses import asdict, dataclass
from pathlib import Path

from lumina_lite.config.lumina_cli_runtime import (
    LUMINA_CLI_VERSION,
    lumina_cli_runtime_available,
    lumina_cli_runtime_files,
)
from lumina_lite.config.tool_paths import npm_storage_paths
from lumina_lite.subprocess_environment import (
    find_external_executable,
    platform_process_command,
    run_external_process,
)


@dataclass(frozen=True)
class PermissionModeDefinition:
    mode: str
    label_zh: str
    label_en: str
    detail_zh: str
    detail_en: str


@dataclass(frozen=True)
class CliDefinition:
    cli_id: str
    name: str
    executable: str
    auth_modes: tuple[str, ...]
    permission_modes: tuple[PermissionModeDefinition, ...]
    install_command: tuple[str, ...] = ()
    install_help_url: str = ""
    bundled: bool = False
    sandboxed_shell: bool = False


CLI_DEFINITIONS: tuple[CliDefinition, ...] = (
    CliDefinition(
        cli_id="lumina_cli",
        name="Lumina CLI",
        executable="lumina",
        auth_modes=("api",),
        permission_modes=(
            PermissionModeDefinition(
                "plan",
                "Plan（只读）",
                "Plan (read-only)",
                "Lumina CLI 在 Windows 只授予 AppContainer 读取权限，不执行修改。",
                "Lumina CLI grants its Windows AppContainer read access only.",
            ),
            PermissionModeDefinition(
                "accept_edits",
                "修改前询问",
                "Ask before changes",
                "先以只读权限创建任务；确认后才授予本次任务工作区写权限。",
                "Create the task read-only and grant workspace write access only after confirmation.",
            ),
            PermissionModeDefinition(
                "auto",
                "工作区内自动执行",
                "Automatic in workspace",
                "复用已保存的最小工作区权限；工作区外写入由 AppContainer 拒绝。",
                "Reuse the saved minimum workspace grant; AppContainer denies outside writes.",
            ),
        ),
        bundled=True,
        sandboxed_shell=True,
    ),
    CliDefinition(
        cli_id="claude_code",
        name="Claude Code",
        executable="claude",
        auth_modes=("api",),
        permission_modes=(
            PermissionModeDefinition(
                "plan",
                "Plan（只读）",
                "Plan (read-only)",
                "只开放读取、搜索和分析工具。",
                "Expose only read, search, and analysis tools.",
            ),
            PermissionModeDefinition(
                "accept_edits",
                "交互批准修改",
                "Approve changes interactively",
                "Edit/Write 的真实请求显示在 Lumina；Shell 因缺少可证明的工作区沙箱而禁用。",
                "Show real Edit/Write requests in Lumina; shell is disabled because no enforceable workspace sandbox is available.",
            ),
            PermissionModeDefinition(
                "auto",
                "Auto（工作区内自动执行）",
                "Auto (automatic in workspace)",
                "读取可访问工作区外；工作区内文件修改后台批准；Shell 因缺少可证明的工作区沙箱而禁用。",
                "Reads may access outside the workspace and file changes inside it are auto-approved; shell is disabled because no enforceable workspace sandbox is available.",
            ),
        ),
        install_command=("npm", "install", "-g", "@anthropic-ai/claude-code"),
        install_help_url="https://docs.anthropic.com/en/docs/claude-code/setup",
    ),
    CliDefinition(
        cli_id="codex_cli",
        name="Codex CLI",
        executable="codex",
        auth_modes=("account", "api"),
        permission_modes=(
            PermissionModeDefinition(
                "plan",
                "Read only（只读沙箱）",
                "Read only sandbox",
                "映射为 read-only 沙箱，且不请求提升权限。",
                "Map to the read-only sandbox without approval escalation.",
            ),
            PermissionModeDefinition(
                "accept_edits",
                "Workspace write（工作区可写）",
                "Workspace write",
                "映射为 workspace-write；需要时由 Codex 请求确认。",
                "Map to workspace-write; Codex may request approval when needed.",
            ),
            PermissionModeDefinition(
                "auto",
                "Workspace auto（工作区自动）",
                "Workspace auto",
                "映射为 workspace-write 且不询问；工作区外写操作由沙箱拒绝。",
                "Map to workspace-write without prompts; writes outside the workspace are denied by the sandbox.",
            ),
        ),
        install_command=("npm", "install", "-g", "@openai/codex"),
        install_help_url="https://developers.openai.com/codex/cli/",
        sandboxed_shell=True,
    ),
    CliDefinition(
        cli_id="grok_build",
        name="Grok Build",
        executable="grok",
        auth_modes=("account", "api"),
        permission_modes=(
            PermissionModeDefinition(
                "plan",
                "Plan（只读）",
                "Plan (read-only)",
                "使用 Grok Plan 模式；所有修改权限请求由 Lumina 拒绝。",
                "Use Grok Plan mode and have Lumina reject every mutation request.",
            ),
            PermissionModeDefinition(
                "accept_edits",
                "交互批准修改",
                "Approve changes interactively",
                "Grok 的真实文件修改请求显示在 Lumina；命令执行因缺少可证明的工作区沙箱而拒绝。",
                "Show Grok's real file-change requests in Lumina; command execution is denied because no enforceable workspace sandbox is available.",
            ),
            PermissionModeDefinition(
                "auto",
                "Auto（工作区内自动执行）",
                "Auto (automatic in workspace)",
                "工作区内文件修改由 Lumina 后台批准；命令执行拒绝，工作区外写操作始终拒绝。",
                "Have Lumina approve file changes inside the workspace; deny command execution and all writes outside it.",
            ),
        ),
        install_command=("npm", "install", "-g", "@xai-official/grok"),
        install_help_url="https://docs.x.ai/build/overview",
    ),
)


def cli_definitions() -> tuple[CliDefinition, ...]:
    return CLI_DEFINITIONS


def get_cli_definition(cli_id: str) -> CliDefinition | None:
    normalized = str(cli_id or "").strip().lower()
    return next((item for item in CLI_DEFINITIONS if item.cli_id == normalized), None)


def permission_mode_options(cli_id: str, *, language: str = "zh-CN") -> list[dict[str, str]]:
    definition = get_cli_definition(cli_id)
    if definition is None:
        return []
    english = language == "en-US"
    return [
        {
            "value": item.mode,
            "label": item.label_en if english else item.label_zh,
            "detail": item.detail_en if english else item.detail_zh,
        }
        for item in definition.permission_modes
    ]


def resolve_cli_executable(definition: CliDefinition) -> str:
    if definition.bundled:
        return definition.executable
    resolved = find_external_executable(definition.executable)
    if resolved:
        return resolved
    for candidate in _cli_candidate_paths(definition.executable):
        if candidate.is_file():
            return str(candidate)
    return ""


def cli_snapshot(definition: CliDefinition) -> dict[str, object]:
    data = asdict(definition)
    data["auth_modes"] = list(definition.auth_modes)
    data["permission_modes"] = [item.mode for item in definition.permission_modes]
    data["permission_options"] = permission_mode_options(definition.cli_id)
    data["install_command"] = list(definition.install_command)
    if definition.cli_id == "lumina_cli":
        runtime_files = lumina_cli_runtime_files()
        installed = lumina_cli_runtime_available()
        data.update(runtime_files)
        data.update(
            {
                "installed": installed,
                "resolved_path": runtime_files["command"],
                "version": LUMINA_CLI_VERSION if installed else "",
                "probe_error": "" if installed else "Lumina CLI runtime files are missing.",
                "install_available": False,
            }
        )
        return data
    resolved = definition.executable if definition.bundled else resolve_cli_executable(definition)
    version, probe_error = _probe_cli_version(resolved) if resolved and not definition.bundled else ("", "")
    data.update(
        {
            "installed": bool(resolved),
            "resolved_path": str(resolved or ""),
            "version": version,
            "probe_error": probe_error,
            "install_available": bool(definition.install_command),
        }
    )
    return data


def install_cli(
    cli_id: str,
    *,
    timeout_seconds: float = 300.0,
    cancel_event: threading.Event | None = None,
) -> dict[str, object]:
    if cancel_event is not None and cancel_event.is_set():
        return {
            "ok": False,
            "cli_id": cli_id,
            "path": "",
            "exit_code": -1,
            "message": "CLI installation was cancelled.",
        }
    definition = get_cli_definition(cli_id)
    if definition is None:
        raise ValueError(f"unknown CLI: {cli_id}")
    if definition.cli_id == "lumina_cli":
        files = lumina_cli_runtime_files()
        return {
            "ok": lumina_cli_runtime_available(),
            "cli_id": cli_id,
            "path": files["command"],
            "message": (
                "Lumina CLI is available."
                if lumina_cli_runtime_available()
                else (
                    "Lumina CLI is missing. Set LUMINA_CLI_DEV_ROOT during "
                    "development or restore the bundled fixed version."
                )
            ),
        }
    if definition.bundled:
        return {"ok": True, "cli_id": cli_id, "message": "CLI is bundled with Lumina."}
    existing = resolve_cli_executable(definition)
    if existing:
        return {"ok": True, "cli_id": cli_id, "path": existing, "message": "CLI is already installed."}
    if not definition.install_command:
        return {"ok": False, "cli_id": cli_id, "message": "No automatic installer is available."}
    install_env = dict(os.environ)
    if os.name == "nt" and definition.install_command[0].lower() in {"npm", "npm.cmd"}:
        npm_prefix, npm_cache = npm_storage_paths()
        npm_prefix.mkdir(parents=True, exist_ok=True)
        npm_cache.mkdir(parents=True, exist_ok=True)
        install_env["NPM_CONFIG_PREFIX"] = str(npm_prefix)
        install_env["NPM_CONFIG_CACHE"] = str(npm_cache)
    command = list(definition.install_command)
    resolved_installer = find_external_executable(command[0], env=install_env)
    if resolved_installer:
        command[0] = resolved_installer
    command = platform_process_command(command)
    try:
        completed = run_external_process(
            command,
            text=True,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
            env=install_env,
            cancel_event=cancel_event,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "ok": False,
            "cli_id": cli_id,
            "path": "",
            "exit_code": -1,
            "message": str(exc),
        }
    resolved = resolve_cli_executable(definition)
    output = "\n".join(part for part in (completed.stdout.strip(), completed.stderr.strip()) if part)
    return {
        "ok": completed.returncode == 0 and bool(resolved),
        "cli_id": cli_id,
        "path": resolved or "",
        "exit_code": completed.returncode,
        "message": output[-2000:] or ("Installed." if resolved else "Installation failed."),
    }


def _cli_candidate_paths(executable: str) -> tuple[Path, ...]:
    names = _platform_executable_names(executable)
    npm_prefix, _npm_cache = npm_storage_paths()
    roots: list[Path] = []
    for value in (
        os.environ.get("NPM_CONFIG_PREFIX", ""),
        os.environ.get("npm_config_prefix", ""),
        str(Path(os.environ.get("APPDATA", "")) / "npm") if os.environ.get("APPDATA") else "",
        str(Path.home() / ".local" / "bin"),
        str(Path.home() / ".grok" / "bin"),
        str(npm_prefix),
    ):
        if value:
            roots.append(Path(value).expanduser())
    npm = find_external_executable("npm")
    if npm:
        command = platform_process_command([npm, "prefix", "-g"])
        try:
            completed = run_external_process(
                command,
                text=True,
                capture_output=True,
                timeout=3,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            prefix = completed.stdout.strip()
            if completed.returncode == 0 and prefix:
                roots.append(Path(prefix))
        except (OSError, subprocess.SubprocessError):
            pass
    candidates: list[Path] = []
    for root in roots:
        for directory in (root, root / "bin"):
            candidates.extend(directory / name for name in names)
    return tuple(dict.fromkeys(candidates))


def _platform_executable_names(executable: str) -> tuple[str, ...]:
    if os.name != "nt":
        return (executable,)
    return tuple(f"{executable}{suffix}" for suffix in (".CMD", ".cmd", ".EXE", ".exe", ".BAT", ".bat", ".PS1", ".ps1", ""))


def _probe_cli_version(resolved: str) -> tuple[str, str]:
    command = platform_process_command([resolved, "--version"])
    try:
        completed = run_external_process(
            command,
            text=True,
            capture_output=True,
            timeout=3,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return "", str(exc)
    output = (completed.stdout or completed.stderr).strip().splitlines()
    version = output[0].strip() if output else ""
    return (version, "") if completed.returncode == 0 else ("", version or f"exit {completed.returncode}")
