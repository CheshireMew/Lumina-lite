from __future__ import annotations

import json
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from lumina_lite.atomic_io import atomic_write_text
from lumina_lite.config.cli_catalog import get_cli_definition
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads
from lumina_lite.memory.storage_boundaries import (
    MIB,
    StorageBoundaryError,
    ensure_payload_within_boundary,
    read_bounded_bytes,
)

WORKSPACE_PROFILE_SCHEMA_VERSION = 1
WORKSPACE_PROFILE_HEADER_PREFIX = "<!-- lumina-workspace-profiles-v1\n"
WORKSPACE_PROFILE_HEADER_SUFFIX = "\n-->"
MAX_WORKSPACE_PROFILE_FILE_BYTES = 2 * MIB
MAX_WORKSPACE_PROFILES = 200
MAX_PROFILE_NAME_CHARACTERS = 120
MAX_PROFILE_DESCRIPTION_CHARACTERS = 8_000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: object, *, field: str, limit: int, required: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"invalid_{field}")
    result = value.strip()
    if required and not result:
        raise ValueError(f"{field}_required")
    if len(result) > limit:
        raise ValueError(f"{field}_too_long")
    return result


def _timestamp(value: str, *, field: str) -> str:
    text = _text(value, field=field, limit=64, required=True)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"invalid_{field}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"invalid_{field}")
    return parsed.astimezone(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class WorkspaceProfile:
    profile_id: str
    name: str
    workspace_root: str
    cli_id: str
    auth_mode: str
    permission_mode: str
    execution_profile_id: str = ""
    description: str = ""
    archived: bool = False
    created_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        _text(self.profile_id, field="workspace_profile_id", limit=96, required=True)
        object.__setattr__(
            self,
            "name",
            _text(
                self.name,
                field="workspace_profile_name",
                limit=MAX_PROFILE_NAME_CHARACTERS,
                required=True,
            ),
        )
        raw_root = _text(
            self.workspace_root,
            field="workspace_root",
            limit=4_096,
            required=True,
        )
        root = Path(raw_root).expanduser()
        if not root.is_absolute():
            raise ValueError("workspace_profile_root_must_be_absolute")
        object.__setattr__(self, "workspace_root", str(root.resolve()))
        definition = get_cli_definition(self.cli_id)
        if definition is None:
            raise ValueError("invalid_workspace_profile_cli")
        if self.auth_mode not in definition.auth_modes:
            raise ValueError("invalid_workspace_profile_auth_mode")
        if self.permission_mode not in {
            item.mode for item in definition.permission_modes
        }:
            raise ValueError("invalid_workspace_profile_permission_mode")
        _text(self.execution_profile_id, field="execution_profile_id", limit=160)
        object.__setattr__(
            self,
            "description",
            _text(
                self.description,
                field="workspace_profile_description",
                limit=MAX_PROFILE_DESCRIPTION_CHARACTERS,
            ),
        )
        if type(self.archived) is not bool:
            raise ValueError("invalid_workspace_profile_archived")
        object.__setattr__(self, "created_at", _timestamp(self.created_at, field="created_at"))
        object.__setattr__(self, "updated_at", _timestamp(self.updated_at, field="updated_at"))

    def to_dict(self) -> dict[str, object]:
        return {
            name: getattr(self, name)
            for name in self.__dataclass_fields__
        }

    @classmethod
    def from_dict(cls, value: object) -> WorkspaceProfile:
        if not isinstance(value, dict) or set(value) != set(cls.__dataclass_fields__):
            raise ValueError("invalid_workspace_profile")
        return cls(**value)

    def matches(
        self,
        *,
        workspace_root: str | Path,
        cli_id: str,
        auth_mode: str,
        permission_mode: str,
        execution_profile_id: str,
    ) -> bool:
        return (
            not self.archived
            and Path(self.workspace_root) == Path(workspace_root).expanduser().resolve()
            and self.cli_id == cli_id
            and self.auth_mode == auth_mode
            and self.permission_mode == permission_mode
            and self.execution_profile_id == execution_profile_id
        )


@dataclass(frozen=True, slots=True)
class WorkspaceProfileState:
    revision: int = 0
    profiles: tuple[WorkspaceProfile, ...] = ()

    def __post_init__(self) -> None:
        if type(self.revision) is not int or self.revision < 0:
            raise ValueError("invalid_workspace_profile_revision")
        if len(self.profiles) > MAX_WORKSPACE_PROFILES:
            raise ValueError("too_many_workspace_profiles")
        ids = [item.profile_id for item in self.profiles]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate_workspace_profile_id")

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": WORKSPACE_PROFILE_SCHEMA_VERSION,
            "revision": self.revision,
            "profiles": [item.to_dict() for item in self.profiles],
        }

    @classmethod
    def from_dict(cls, value: object) -> WorkspaceProfileState:
        if not isinstance(value, dict) or set(value) != {
            "schema_version",
            "revision",
            "profiles",
        }:
            raise ValueError("invalid_workspace_profile_state")
        if value.get("schema_version") != WORKSPACE_PROFILE_SCHEMA_VERSION:
            raise ValueError("unsupported_workspace_profile_schema")
        raw_profiles = value.get("profiles")
        if not isinstance(raw_profiles, list):
            raise ValueError("invalid_workspace_profile_collection")
        return cls(
            revision=value.get("revision"),
            profiles=tuple(
                WorkspaceProfile.from_dict(item) for item in raw_profiles
            ),
        )


class WorkspaceProfileStore:
    def __init__(self, data_root: str | Path) -> None:
        self.path = Path(data_root) / "workspace-profiles.md"
        self._lock = threading.RLock()

    def read(self) -> WorkspaceProfileState:
        with self._lock:
            if not self.path.exists():
                state = WorkspaceProfileState()
                self._write_exact(state)
                return state
            try:
                source = read_bounded_bytes(
                    self.path,
                    max_bytes=MAX_WORKSPACE_PROFILE_FILE_BYTES,
                ).decode("utf-8")
            except (OSError, UnicodeDecodeError, StorageBoundaryError) as exc:
                raise ValueError("workspace_profile_source_unreadable") from exc
            if not source.startswith(WORKSPACE_PROFILE_HEADER_PREFIX):
                raise ValueError("workspace_profile_header_missing")
            end = source.find(
                WORKSPACE_PROFILE_HEADER_SUFFIX,
                len(WORKSPACE_PROFILE_HEADER_PREFIX),
            )
            if end < 0:
                raise ValueError("workspace_profile_header_missing")
            raw = source[len(WORKSPACE_PROFILE_HEADER_PREFIX) : end]
            try:
                value = strict_json_loads(raw)
            except JsonDocumentError as exc:
                raise ValueError("workspace_profile_header_invalid") from exc
            return WorkspaceProfileState.from_dict(value)

    def save(
        self,
        state: WorkspaceProfileState,
        *,
        expected_revision: int,
    ) -> WorkspaceProfileState:
        with self._lock:
            current = self.read()
            if current.revision != expected_revision:
                raise ValueError("workspace_profile_revision_conflict")
            saved = replace(state, revision=current.revision + 1)
            self._write_exact(saved)
            return saved

    def _write_exact(self, state: WorkspaceProfileState) -> None:
        source = _render(state)
        ensure_payload_within_boundary(
            self.path,
            source.encode("utf-8"),
            max_bytes=MAX_WORKSPACE_PROFILE_FILE_BYTES,
        )
        atomic_write_text(self.path, source)


class WorkspaceProfileService:
    def __init__(self, store: WorkspaceProfileStore) -> None:
        self.store = store

    def list_profiles(self, *, include_archived: bool = False) -> tuple[WorkspaceProfile, ...]:
        return tuple(
            item
            for item in self.store.read().profiles
            if include_archived or not item.archived
        )

    def get(self, profile_id: str) -> WorkspaceProfile:
        item = next(
            (
                profile
                for profile in self.store.read().profiles
                if profile.profile_id == profile_id
            ),
            None,
        )
        if item is None:
            raise ValueError("unknown_workspace_profile")
        return item

    def create(
        self,
        *,
        name: str,
        workspace_root: str | Path,
        cli_id: str,
        auth_mode: str,
        permission_mode: str,
        execution_profile_id: str = "",
        description: str = "",
    ) -> WorkspaceProfile:
        state = self.store.read()
        normalized_root = str(Path(workspace_root).expanduser().resolve())
        if any(
            not item.archived and Path(item.workspace_root) == Path(normalized_root)
            for item in state.profiles
        ):
            raise ValueError("workspace_profile_root_already_exists")
        timestamp = _now()
        profile = WorkspaceProfile(
            profile_id=f"workspace_{uuid4().hex[:16]}",
            name=name,
            workspace_root=normalized_root,
            cli_id=cli_id,
            auth_mode=auth_mode,
            permission_mode=permission_mode,
            execution_profile_id=execution_profile_id,
            description=description,
            created_at=timestamp,
            updated_at=timestamp,
        )
        self.store.save(
            replace(state, profiles=(*state.profiles, profile)),
            expected_revision=state.revision,
        )
        return profile

    def update(self, profile_id: str, **changes: object) -> WorkspaceProfile:
        allowed = {
            "name",
            "workspace_root",
            "cli_id",
            "auth_mode",
            "permission_mode",
            "execution_profile_id",
            "description",
        }
        if set(changes) - allowed:
            raise ValueError("unknown_workspace_profile_field")
        state = self.store.read()
        current = self.get(profile_id)
        candidate = replace(current, **changes, updated_at=_now())
        if any(
            item.profile_id != profile_id
            and not item.archived
            and Path(item.workspace_root) == Path(candidate.workspace_root)
            for item in state.profiles
        ):
            raise ValueError("workspace_profile_root_already_exists")
        self._replace(state, candidate)
        return candidate

    def archive(self, profile_id: str) -> WorkspaceProfile:
        state = self.store.read()
        current = self.get(profile_id)
        archived = replace(current, archived=True, updated_at=_now())
        self._replace(state, archived)
        return archived

    def find_matching(
        self,
        *,
        workspace_root: str | Path,
        cli_id: str,
        auth_mode: str,
        permission_mode: str,
        execution_profile_id: str,
    ) -> WorkspaceProfile | None:
        return next(
            (
                item
                for item in self.list_profiles()
                if item.matches(
                    workspace_root=workspace_root,
                    cli_id=cli_id,
                    auth_mode=auth_mode,
                    permission_mode=permission_mode,
                    execution_profile_id=execution_profile_id,
                )
            ),
            None,
        )

    def _replace(
        self,
        state: WorkspaceProfileState,
        profile: WorkspaceProfile,
    ) -> None:
        profiles = tuple(
            profile if item.profile_id == profile.profile_id else item
            for item in state.profiles
        )
        self.store.save(
            replace(state, profiles=profiles),
            expected_revision=state.revision,
        )


def _render(state: WorkspaceProfileState) -> str:
    payload = json.dumps(
        state.to_dict(),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    lines = [
        f"{WORKSPACE_PROFILE_HEADER_PREFIX}{payload}{WORKSPACE_PROFILE_HEADER_SUFFIX}",
        "",
        "# Workspace Profiles",
        "",
        "工作区档案只保存授权根目录和执行偏好，不保存 API Key。任一时刻仍只有当前配置中的一个授权工作区生效。",
        "",
    ]
    if not state.profiles:
        lines.append("- 暂无")
    for item in state.profiles:
        status = "已归档" if item.archived else "可用"
        lines.extend(
            (
                f"## {item.name}",
                "",
                f"- 状态: {status}",
                f"- 路径: `{item.workspace_root}`",
                f"- CLI: `{item.cli_id}` / `{item.auth_mode}` / `{item.permission_mode}`",
                f"- 执行连接: `{item.execution_profile_id or '账号或未绑定'}`",
                f"- ID: `{item.profile_id}`",
                "",
                item.description or "_无项目说明_",
                "",
            )
        )
    return "\n".join(lines).rstrip() + "\n"
