from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path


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


CLI_DEFINITIONS: tuple[CliDefinition, ...] = (
    CliDefinition(
        cli_id="lumina_agent",
        name="Lumina Agent",
        executable="lumina-agent",
        auth_modes=("api",),
        permission_modes=(
            PermissionModeDefinition(
                "plan",
                "Plan（只读）",
                "Plan (read-only)",
                "只开放读取、搜索和分析工具，不执行修改。",
                "Expose only read, search, and analysis tools; do not modify files.",
            ),
            PermissionModeDefinition(
                "accept_edits",
                "自动允许修改",
                "Allow changes",
                "自动允许授权工作区内的写入和移动；删除仍询问。",
                "Allow writes and moves in the workspace; still ask before deletes.",
            ),
            PermissionModeDefinition(
                "auto",
                "工作区内自动执行",
                "Automatic in workspace",
                "授权工作区内的创建、修改、移动和删除全部后台批准；工作区外写操作始终拒绝。",
                "Automatically approve creates, edits, moves, and deletes inside the workspace; writes outside it are always denied.",
            ),
        ),
        bundled=True,
    ),
    CliDefinition(
        cli_id="claude_code",
        name="Claude Code",
        executable="claude",
        auth_modes=("account", "api"),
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
                "Edit/Write/Bash 的真实请求显示在 Lumina；每次允许前先检查工作区边界。",
                "Show real Edit/Write/Bash requests in Lumina and check the workspace boundary before each approval.",
            ),
            PermissionModeDefinition(
                "auto",
                "Auto（工作区内自动执行）",
                "Auto (automatic in workspace)",
                "读取可访问工作区外；工作区内写入和命令后台批准，工作区外写操作由 Lumina 拒绝。",
                "Reads may access outside the workspace; writes and commands inside it are auto-approved, while writes outside are denied by Lumina.",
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
                "Grok 的真实工具请求显示在 Lumina；每次允许前先检查工作区边界。",
                "Show Grok's real tool requests in Lumina and check the workspace boundary before approval.",
            ),
            PermissionModeDefinition(
                "auto",
                "Auto（工作区内自动执行）",
                "Auto (automatic in workspace)",
                "工作区内请求由 Lumina 后台批准，工作区外写操作始终拒绝。",
                "Have Lumina approve requests inside the workspace and always deny writes outside it.",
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
    resolved = shutil.which(definition.executable)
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


def install_cli(cli_id: str, *, timeout_seconds: float = 300.0) -> dict[str, object]:
    definition = get_cli_definition(cli_id)
    if definition is None:
        raise ValueError(f"unknown CLI: {cli_id}")
    if definition.bundled:
        return {"ok": True, "cli_id": cli_id, "message": "CLI is bundled with Lumina."}
    existing = resolve_cli_executable(definition)
    if existing:
        return {"ok": True, "cli_id": cli_id, "path": existing, "message": "CLI is already installed."}
    if not definition.install_command:
        return {"ok": False, "cli_id": cli_id, "message": "No automatic installer is available."}
    install_env = dict(os.environ)
    if os.name == "nt" and definition.install_command[0].lower() in {"npm", "npm.cmd"}:
        npm_prefix = Path("D:/Tools/npm-global")
        npm_cache = Path("D:/Tools/npm-cache")
        npm_prefix.mkdir(parents=True, exist_ok=True)
        npm_cache.mkdir(parents=True, exist_ok=True)
        install_env["NPM_CONFIG_PREFIX"] = str(npm_prefix)
        install_env["NPM_CONFIG_CACHE"] = str(npm_cache)
    completed = subprocess.run(
        list(definition.install_command),
        text=True,
        capture_output=True,
        timeout=timeout_seconds,
        check=False,
        env=install_env,
    )
    resolved = resolve_cli_executable(definition)
    output = "\n".join(part for part in (completed.stdout.strip(), completed.stderr.strip()) if part)
    return {
        "ok": completed.returncode == 0 and bool(resolved),
        "cli_id": cli_id,
        "path": resolved or "",
        "exit_code": completed.returncode,
        "message": output[-2000:] or ("Installed." if resolved else "Installation failed."),
    }


def cli_auth_snapshot(cli_id: str) -> dict[str, object]:
    definition = get_cli_definition(cli_id)
    if definition is None:
        return {"authenticated": False, "reason": "unknown_cli", "detail": ""}
    if definition.bundled:
        return {"authenticated": False, "reason": "api_configuration_required", "detail": ""}
    resolved = resolve_cli_executable(definition)
    if not resolved:
        return {"authenticated": False, "reason": "not_installed", "detail": ""}
    arguments: tuple[str, ...]
    if cli_id == "claude_code":
        arguments = ("auth", "status", "--json")
    elif cli_id == "grok_build":
        arguments = ("models",)
    else:
        arguments = ("login", "status")
    try:
        completed = subprocess.run(
            _platform_cli_command(resolved, *arguments),
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"authenticated": False, "reason": "probe_failed", "detail": str(exc)}
    output = "\n".join(part for part in (completed.stdout.strip(), completed.stderr.strip()) if part)
    if cli_id == "claude_code":
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError:
            payload = {}
        authenticated = completed.returncode == 0 and bool(payload.get("loggedIn"))
        method = str(payload.get("authMethod") or "")
    elif cli_id == "grok_build":
        authenticated = completed.returncode == 0 and "not authenticated" not in output.lower()
        method = "account" if authenticated else ""
    else:
        authenticated = completed.returncode == 0 and "logged in" in output.lower()
        method = "account" if authenticated else ""
    return {
        "authenticated": authenticated,
        "reason": "" if authenticated else "not_logged_in",
        "method": method,
        "detail": output[-600:],
    }


def _cli_candidate_paths(executable: str) -> tuple[Path, ...]:
    names = _platform_executable_names(executable)
    roots: list[Path] = []
    for value in (
        os.environ.get("NPM_CONFIG_PREFIX", ""),
        os.environ.get("npm_config_prefix", ""),
        str(Path(os.environ.get("APPDATA", "")) / "npm") if os.environ.get("APPDATA") else "",
        str(Path.home() / ".local" / "bin"),
        str(Path.home() / ".grok" / "bin"),
        "D:/Tools/npm-global",
    ):
        if value:
            roots.append(Path(value).expanduser())
    npm = shutil.which("npm")
    if npm:
        try:
            completed = subprocess.run(
                [npm, "prefix", "-g"],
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
    command = _platform_cli_command(resolved, "--version")
    try:
        completed = subprocess.run(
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


def _platform_cli_command(resolved: str, *arguments: str) -> list[str]:
    path = Path(resolved)
    if os.name == "nt" and path.suffix.lower() in {".cmd", ".bat"}:
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", resolved, *arguments]
    if os.name == "nt" and path.suffix.lower() == ".ps1":
        return [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            resolved,
            *arguments,
        ]
    return [resolved, *arguments]
