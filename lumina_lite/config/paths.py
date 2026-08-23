from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from lumina_lite.config.models import AppConfig

DEFAULT_CONFIG_PATH = "config/lumina-lite.toml"
CONFIG_PATH_ENV = "LUMINA_LITE_CONFIG_PATH"


def application_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class AppPaths:
    application_root: Path
    config_path: Path | None

    @classmethod
    def discover(
        cls,
        config_path: str | Path | None = None,
        *,
        root: str | Path | None = None,
        environment: Mapping[str, str] | None = None,
    ) -> AppPaths:
        app_root = Path(root).expanduser().resolve() if root is not None else application_root()
        values = os.environ if environment is None else environment
        selected_path = (
            config_path
            if config_path is not None
            else str(values.get(CONFIG_PATH_ENV) or "").strip() or DEFAULT_CONFIG_PATH
        )
        raw_config = Path(selected_path).expanduser()
        resolved_config = raw_config.resolve() if raw_config.is_absolute() else (app_root / raw_config).resolve()
        return cls(application_root=app_root, config_path=resolved_config)

    @classmethod
    def in_memory(cls, *, root: str | Path | None = None) -> AppPaths:
        app_root = Path(root).expanduser().resolve() if root is not None else application_root()
        return cls(application_root=app_root, config_path=None)

    def normalize_config(self, config: AppConfig) -> AppConfig:
        data_dir = self._resolve(config.app.data_dir, base=self.application_root)
        background_image = config.desktop.background_image.strip()
        return replace(
            config,
            app=replace(config.app, data_dir=data_dir),
            desktop=replace(
                config.desktop,
                background_image=(
                    str(self._resolve(background_image, base=self.application_root)) if background_image else ""
                ),
            ),
            agent=replace(
                config.agent,
                workspace_root=self._resolve(config.agent.workspace_root, base=data_dir),
            ),
            memory=replace(
                config.memory,
                path=self._resolve(config.memory.path, base=data_dir),
            ),
            providers=replace(
                config.providers,
                stt_model_dir=str(self._resolve(config.providers.stt_model_dir, base=data_dir)),
            ),
        )

    def normalize_update(
        self,
        config: AppConfig,
        *,
        previous: AppConfig,
        patch: dict[str, object],
    ) -> AppConfig:
        normalized = self.normalize_config(config)
        old_data_dir = previous.app.data_dir
        new_data_dir = normalized.app.data_dir
        if old_data_dir == new_data_dir:
            return normalized
        agent = normalized.agent
        memory = normalized.memory
        providers = normalized.providers
        if not _field_is_patched(patch, "agent", "workspace_root"):
            agent = replace(
                agent,
                workspace_root=_rebase_derived_path(agent.workspace_root, old_data_dir, new_data_dir),
            )
        if not _field_is_patched(patch, "memory", "path"):
            memory = replace(
                memory,
                path=_rebase_derived_path(memory.path, old_data_dir, new_data_dir),
            )
        if not _field_is_patched(patch, "providers", "stt_model_dir"):
            providers = replace(
                providers,
                stt_model_dir=str(
                    _rebase_derived_path(providers.stt_model_dir, old_data_dir, new_data_dir)
                ),
            )
        return replace(normalized, agent=agent, memory=memory, providers=providers)

    @staticmethod
    def _resolve(value: str | Path, *, base: Path) -> Path:
        path = Path(value).expanduser()
        return path.resolve() if path.is_absolute() else (base / path).resolve()


@dataclass(frozen=True)
class WorkspaceBoundaryConflict:
    boundary: str
    path: Path


def workspace_boundary_conflict(
    config: AppConfig,
    *,
    config_path: str | Path | None,
) -> WorkspaceBoundaryConflict | None:
    """Return the internal truth boundary overlapped by the Agent workspace."""

    workspace = _canonical(config.agent.workspace_root)
    if workspace.exists() and not workspace.is_dir():
        return WorkspaceBoundaryConflict("workspace file", workspace)

    data_dir = _canonical(config.app.data_dir)
    if _contains(workspace, data_dir):
        return WorkspaceBoundaryConflict("data directory", data_dir)

    protected: list[tuple[str, Path]] = [
        ("memory directory", _canonical(config.memory.path)),
        ("Agent state and account directory", _canonical(data_dir / "agent-cli")),
        ("task state directory", _canonical(data_dir / "tasks")),
        ("configuration audit directory", _canonical(data_dir / "audit")),
        ("log directory", _canonical(data_dir / "logs")),
        ("diagnostics directory", _canonical(data_dir / "diagnostics")),
        ("avatar state file", _canonical(data_dir / "avatar_view_state.json")),
        (
            "control window state file",
            _canonical(data_dir / "control_window_state.json"),
        ),
        (
            "speech recognition model directory",
            _canonical(config.providers.stt_model_dir),
        ),
    ]
    if config_path is not None:
        protected.append(("configuration file", _canonical(config_path)))

    for boundary, path in protected:
        if _contains(workspace, path) or _contains(path, workspace):
            return WorkspaceBoundaryConflict(boundary, path)
    return None


def _canonical(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


def _contains(container: Path, target: Path) -> bool:
    return target == container or container in target.parents


def _field_is_patched(patch: dict[str, object], section: str, field: str) -> bool:
    raw_section = patch.get(section)
    return isinstance(raw_section, dict) and field in raw_section


def _rebase_derived_path(value: str | Path, old_root: Path, new_root: Path) -> Path:
    path = Path(value)
    try:
        relative = path.relative_to(old_root)
    except ValueError:
        return path
    return (new_root / relative).resolve()
