from __future__ import annotations

import hashlib
import os
import queue
import stat
import subprocess
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from lumina_lite.companion.action_executor import ActionResult
from lumina_lite.subprocess_environment import (
    start_external_process,
    terminate_external_process,
)

IGNORED_ARTIFACT_DIRECTORIES = frozenset(
    {
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        ".venv-lite",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
    }
)
_GIT_READ_CHUNK_BYTES = 64 * 1024
_GIT_READ_QUEUE_CHUNKS = 8


@dataclass(frozen=True)
class AgentTaskResult:
    goal: str
    results: list[ActionResult]
    artifacts: tuple["AgentArtifact", ...] = ()
    task_id: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.results) and all(result.ok for result in self.results)

    @property
    def interrupted(self) -> bool:
        return any(result.error_type == "interrupted" for result in self.results)


@dataclass(frozen=True)
class AgentArtifact:
    path: str
    relative_path: str
    change: str
    before_sha256: str = ""
    after_sha256: str = ""
    before_size: int | None = None
    after_size: int | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "path": self.path,
            "relative_path": self.relative_path,
            "change": self.change,
        }
        if self.before_sha256:
            payload["before_sha256"] = self.before_sha256
        if self.after_sha256:
            payload["after_sha256"] = self.after_sha256
        if self.before_size is not None:
            payload["before_size"] = self.before_size
        if self.after_size is not None:
            payload["after_size"] = self.after_size
        return payload


@dataclass(frozen=True)
class WorkspaceFileEvidence:
    mtime_ns: int
    ctime_ns: int
    size: int
    sha256: str = ""
    mode: int = 0


@dataclass(frozen=True)
class GitIndexEntry:
    mode: int
    object_id: str


@dataclass(frozen=True)
class WorkspaceSnapshot:
    root: Path
    strategy: str
    files: dict[str, WorkspaceFileEvidence]
    evidence_paths: tuple[str, ...] = ()
    git_dirty_paths: frozenset[str] = frozenset()
    git_index: dict[str, GitIndexEntry] | None = None


class WorkspaceEvidenceInterrupted(InterruptedError):
    pass


def capture_workspace_evidence(
    workspace_root: str | Path,
    *,
    evidence_paths: Iterable[str | Path] = (),
    should_stop: Callable[[], bool] | None = None,
) -> WorkspaceSnapshot:
    root = Path(workspace_root).resolve()
    stop_requested = should_stop or (lambda: False)
    _raise_if_stopped(stop_requested)
    normalized_evidence = _normalize_evidence_paths(root, evidence_paths)
    if not root.is_dir():
        return WorkspaceSnapshot(
            root=root,
            strategy="filesystem",
            files={},
            evidence_paths=normalized_evidence,
        )

    git_index = _git_index_snapshot(root, stop_requested)
    git_dirty_paths = (
        _git_dirty_paths(root, stop_requested)
        if git_index is not None
        else None
    )
    if git_index is not None and git_dirty_paths is not None:
        hash_paths = set(git_dirty_paths)
        hash_paths.update(
            _expand_evidence_files(root, normalized_evidence, stop_requested)
        )
        files: dict[str, WorkspaceFileEvidence] = {}
        for relative_path in sorted(hash_paths):
            _raise_if_stopped(stop_requested)
            evidence = _read_file_evidence(
                root / Path(relative_path),
                include_hash=True,
                should_stop=stop_requested,
            )
            if evidence is not None:
                files[relative_path] = evidence
        return WorkspaceSnapshot(
            root=root,
            strategy="git",
            files=files,
            evidence_paths=normalized_evidence,
            git_dirty_paths=frozenset(git_dirty_paths),
            git_index=git_index,
        )

    return WorkspaceSnapshot(
        root=root,
        strategy="filesystem",
        files=_filesystem_snapshot(
            root,
            evidence_paths=normalized_evidence,
            should_stop=stop_requested,
        ),
        evidence_paths=normalized_evidence,
    )


def workspace_artifacts_since(
    workspace_root: str | Path,
    before: WorkspaceSnapshot,
    *,
    should_stop: Callable[[], bool] | None = None,
) -> tuple[AgentArtifact, ...]:
    root = Path(workspace_root).resolve()
    stop_requested = should_stop or (lambda: False)
    _raise_if_stopped(stop_requested)
    if root != before.root:
        raise ValueError("Workspace evidence belongs to a different workspace root.")
    if before.strategy == "git":
        return _git_workspace_artifacts(root, before, stop_requested)
    return _filesystem_workspace_artifacts(root, before, stop_requested)


def _git_workspace_artifacts(
    root: Path,
    before: WorkspaceSnapshot,
    should_stop: Callable[[], bool],
) -> tuple[AgentArtifact, ...]:
    before_index = before.git_index or {}
    after_index = _git_index_snapshot(root, should_stop)
    after_dirty = (
        _git_dirty_paths(root, should_stop)
        if after_index is not None
        else None
    )
    if after_index is None or after_dirty is None:
        after_files = _filesystem_snapshot(
            root,
            evidence_paths=before.evidence_paths,
            should_stop=should_stop,
        )
        candidates = set(before_index) | set(before.files) | set(after_files)
    else:
        after_files = {}
        candidates = (
            set(before.git_dirty_paths)
            | set(after_dirty)
            | {
                path
                for path in set(before_index) | set(after_index)
                if before_index.get(path) != after_index.get(path)
            }
        )
        candidates.update(
            _expand_evidence_files(root, before.evidence_paths, should_stop)
        )
        candidates.update(before.files)

    artifacts: list[AgentArtifact] = []
    for relative_path in sorted(candidates):
        _raise_if_stopped(should_stop)
        if _ignored_relative_path(relative_path):
            continue
        previous = _git_before_evidence(
            root,
            before,
            relative_path,
            should_stop,
        )
        current = (
            after_files.get(relative_path)
            if after_index is None
            else _read_file_evidence(
                root / Path(relative_path),
                include_hash=True,
                should_stop=should_stop,
            )
        )
        artifact = _artifact_for_states(
            root,
            relative_path,
            previous,
            current,
        )
        if artifact is not None:
            artifacts.append(artifact)
    return _sorted_artifacts(artifacts)


def _filesystem_workspace_artifacts(
    root: Path,
    before: WorkspaceSnapshot,
    should_stop: Callable[[], bool],
) -> tuple[AgentArtifact, ...]:
    after = _filesystem_snapshot(
        root,
        evidence_paths=before.evidence_paths,
        should_stop=should_stop,
    )
    candidates: set[str] = set()
    for relative_path in set(before.files) | set(after):
        previous = before.files.get(relative_path)
        current = after.get(relative_path)
        if previous is None or current is None:
            candidates.add(relative_path)
            continue
        metadata_changed = (
            previous.mtime_ns,
            previous.ctime_ns,
            previous.size,
            previous.mode,
        ) != (
            current.mtime_ns,
            current.ctime_ns,
            current.size,
            current.mode,
        )
        explicitly_observed = _path_matches_evidence(
            relative_path,
            before.evidence_paths,
        )
        if metadata_changed or explicitly_observed:
            candidates.add(relative_path)

    artifacts: list[AgentArtifact] = []
    for relative_path in sorted(candidates):
        _raise_if_stopped(should_stop)
        previous = before.files.get(relative_path)
        current = after.get(relative_path)
        if current is not None and not current.sha256:
            current = _read_file_evidence(
                root / Path(relative_path),
                include_hash=True,
                should_stop=should_stop,
            )
        artifact = _artifact_for_states(
            root,
            relative_path,
            previous,
            current,
        )
        if artifact is not None:
            artifacts.append(artifact)
    return _sorted_artifacts(artifacts)


def _artifact_for_states(
    root: Path,
    relative_path: str,
    previous: WorkspaceFileEvidence | None,
    current: WorkspaceFileEvidence | None,
) -> AgentArtifact | None:
    if previous is None and current is None:
        return None
    if (
        previous is not None
        and current is not None
        and previous.sha256
        and current.sha256
        and previous.sha256 == current.sha256
        and previous.mode == current.mode
    ):
        return None
    if (
        previous is not None
        and current is not None
        and not previous.sha256
        and (
            previous.mtime_ns,
            previous.ctime_ns,
            previous.size,
            previous.mode,
        )
        == (
            current.mtime_ns,
            current.ctime_ns,
            current.size,
            current.mode,
        )
    ):
        return None
    path = (root / Path(relative_path)).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        return None
    return AgentArtifact(
        path=str(path),
        relative_path=relative_path,
        change=(
            "created"
            if previous is None
            else "deleted" if current is None else "modified"
        ),
        before_sha256=previous.sha256 if previous is not None else "",
        after_sha256=current.sha256 if current is not None else "",
        before_size=previous.size if previous is not None else None,
        after_size=current.size if current is not None else None,
    )


def _git_before_evidence(
    root: Path,
    before: WorkspaceSnapshot,
    relative_path: str,
    should_stop: Callable[[], bool],
) -> WorkspaceFileEvidence | None:
    if (
        relative_path in before.git_dirty_paths
        or _path_matches_evidence(relative_path, before.evidence_paths)
    ):
        return before.files.get(relative_path)
    entry = (before.git_index or {}).get(relative_path)
    if entry is None:
        return None
    digest = hashlib.sha256()
    size = 0

    def consume(chunk: bytes) -> None:
        nonlocal size
        size += len(chunk)
        digest.update(chunk)

    if not _consume_git_output(
        root,
        ["cat-file", "blob", entry.object_id],
        should_stop,
        consume,
    ):
        return WorkspaceFileEvidence(
            mtime_ns=0,
            ctime_ns=0,
            size=0,
            mode=entry.mode,
        )
    return WorkspaceFileEvidence(
        mtime_ns=0,
        ctime_ns=0,
        size=size,
        sha256=digest.hexdigest(),
        mode=entry.mode,
    )


def _filesystem_snapshot(
    root: Path,
    *,
    evidence_paths: tuple[str, ...],
    should_stop: Callable[[], bool],
) -> dict[str, WorkspaceFileEvidence]:
    files: dict[str, WorkspaceFileEvidence] = {}
    for path in _iter_workspace_files(root, should_stop):
        _raise_if_stopped(should_stop)
        try:
            relative_path = path.relative_to(root).as_posix()
        except ValueError:
            continue
        evidence = _read_file_evidence(
            path,
            include_hash=_path_matches_evidence(relative_path, evidence_paths),
            should_stop=should_stop,
        )
        if evidence is not None:
            files[relative_path] = evidence
    return files


def _iter_workspace_files(
    root: Path,
    should_stop: Callable[[], bool],
) -> Iterable[Path]:
    pending = [root]
    while pending:
        _raise_if_stopped(should_stop)
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    _raise_if_stopped(should_stop)
                    if entry.name in IGNORED_ARTIFACT_DIRECTORIES:
                        continue
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            yield Path(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue


def _read_file_evidence(
    path: Path,
    *,
    include_hash: bool,
    should_stop: Callable[[], bool],
) -> WorkspaceFileEvidence | None:
    _raise_if_stopped(should_stop)
    try:
        if path.is_symlink():
            return None
        signature = path.stat()
        if not stat.S_ISREG(signature.st_mode):
            return None
        digest = (
            file_sha256(path, should_stop=should_stop)
            if include_hash
            else ""
        )
        return WorkspaceFileEvidence(
            mtime_ns=signature.st_mtime_ns,
            ctime_ns=signature.st_ctime_ns,
            size=signature.st_size,
            sha256=digest,
            mode=stat.S_IMODE(signature.st_mode),
        )
    except OSError:
        return None


def _normalize_evidence_paths(
    root: Path,
    values: Iterable[str | Path],
) -> tuple[str, ...]:
    normalized: list[str] = []
    for value in values:
        raw = str(value or "").strip()
        if not raw:
            continue
        candidate = Path(raw).expanduser()
        target = (
            candidate.resolve(strict=False)
            if candidate.is_absolute()
            else (root / candidate).resolve(strict=False)
        )
        try:
            relative = target.relative_to(root).as_posix()
        except ValueError:
            continue
        if not _ignored_relative_path(relative) and relative not in normalized:
            normalized.append(relative)
    return tuple(normalized)


def _expand_evidence_files(
    root: Path,
    evidence_paths: tuple[str, ...],
    should_stop: Callable[[], bool],
) -> set[str]:
    files: set[str] = set()
    for relative_path in evidence_paths:
        _raise_if_stopped(should_stop)
        path = root / Path(relative_path)
        if path.is_file() and not path.is_symlink():
            files.add(relative_path)
            continue
        if not path.is_dir():
            continue
        for child in _iter_workspace_files(path, should_stop):
            _raise_if_stopped(should_stop)
            try:
                child_relative = child.relative_to(root).as_posix()
            except ValueError:
                continue
            if not _ignored_relative_path(child_relative):
                files.add(child_relative)
    return files


def _path_matches_evidence(
    relative_path: str,
    evidence_paths: tuple[str, ...],
) -> bool:
    return any(
        relative_path == evidence
        or relative_path.startswith(evidence.rstrip("/") + "/")
        for evidence in evidence_paths
    )


def _ignored_relative_path(relative_path: str) -> bool:
    return any(
        part in IGNORED_ARTIFACT_DIRECTORIES
        for part in Path(relative_path).parts
    )


def _git_index_snapshot(
    root: Path,
    should_stop: Callable[[], bool],
) -> dict[str, GitIndexEntry] | None:
    entries: dict[str, GitIndexEntry] = {}

    def consume_record(record: bytes) -> None:
        _raise_if_stopped(should_stop)
        if not record or b"\t" not in record:
            return
        metadata, raw_path = record.split(b"\t", 1)
        fields = metadata.split()
        if len(fields) != 3 or fields[2] != b"0":
            return
        relative_path = os.fsdecode(raw_path)
        if _ignored_relative_path(relative_path):
            return
        try:
            mode = int(fields[0], 8) & 0o777
        except ValueError:
            return
        entries[relative_path] = GitIndexEntry(
            mode=mode,
            object_id=fields[1].decode("ascii", errors="ignore"),
        )

    records = _NulRecordConsumer(consume_record)
    if not _consume_git_output(
        root,
        [
            "-c",
            "status.relativePaths=true",
            "ls-files",
            "--stage",
            "-z",
            "--",
            ".",
        ],
        should_stop,
        records.feed,
    ):
        return None
    records.finish()
    return entries


def _git_dirty_paths(
    root: Path,
    should_stop: Callable[[], bool],
) -> set[str] | None:
    paths: set[str] = set()
    awaiting_original_path = False

    def consume_record(record: bytes) -> None:
        nonlocal awaiting_original_path
        _raise_if_stopped(should_stop)
        if awaiting_original_path:
            awaiting_original_path = False
            original_path = os.fsdecode(record)
            if original_path and not _ignored_relative_path(original_path):
                paths.add(original_path)
            return
        if len(record) < 4:
            return
        status_code = record[:2]
        relative_path = os.fsdecode(record[3:])
        if relative_path and not _ignored_relative_path(relative_path):
            paths.add(relative_path)
        awaiting_original_path = b"R" in status_code or b"C" in status_code

    records = _NulRecordConsumer(consume_record)
    if not _consume_git_output(
        root,
        [
            "-c",
            "status.relativePaths=true",
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--",
            ".",
        ],
        should_stop,
        records.feed,
    ):
        return None
    records.finish()
    return paths


class _NulRecordConsumer:
    """Incrementally parse Git's ``-z`` protocol without retaining its output."""

    def __init__(self, consume: Callable[[bytes], None]) -> None:
        self._consume = consume
        self._pending = bytearray()

    def feed(self, chunk: bytes) -> None:
        start = 0
        while True:
            separator = chunk.find(b"\0", start)
            if separator < 0:
                self._pending.extend(chunk[start:])
                return
            self._pending.extend(chunk[start:separator])
            self._consume(bytes(self._pending))
            self._pending.clear()
            start = separator + 1

    def finish(self) -> None:
        if self._pending:
            self._consume(bytes(self._pending))
            self._pending.clear()


def _consume_git_output(
    root: Path,
    arguments: list[str],
    should_stop: Callable[[], bool],
    consume: Callable[[bytes], None],
) -> bool:
    _raise_if_stopped(should_stop)
    try:
        if os.name == "nt":
            process = start_external_process(
                ["git", "-C", str(root), *arguments],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            process = start_external_process(
                ["git", "-C", str(root), *arguments],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
    except OSError:
        return False
    if process.stdout is None:
        terminate_external_process(process)
        return False

    stream = process.stdout
    chunks: queue.Queue[bytes | object] = queue.Queue(
        maxsize=_GIT_READ_QUEUE_CHUNKS,
    )
    finished = object()
    reader_error: list[BaseException] = []
    reader_stop = threading.Event()

    def enqueue(value: bytes | object) -> bool:
        while not reader_stop.is_set():
            try:
                chunks.put(value, timeout=0.05)
                return True
            except queue.Full:
                continue
        return False

    def read_stdout() -> None:
        try:
            while not reader_stop.is_set():
                chunk = stream.read(_GIT_READ_CHUNK_BYTES)
                if not chunk:
                    break
                if not enqueue(chunk):
                    return
        except BaseException as exc:
            reader_error.append(exc)
        finally:
            enqueue(finished)

    reader = threading.Thread(
        target=read_stdout,
        name="lumina-git-evidence-reader",
        daemon=True,
    )
    reader.start()
    try:
        while True:
            if should_stop():
                reader_stop.set()
                terminate_external_process(process)
                reader.join(timeout=2)
                raise WorkspaceEvidenceInterrupted(
                    "Workspace evidence collection was interrupted."
                )
            try:
                item = chunks.get(timeout=0.05)
            except queue.Empty:
                if not reader.is_alive():
                    break
                continue
            if item is finished:
                break
            if not isinstance(item, bytes):
                raise RuntimeError("Git output reader returned an invalid chunk.")
            consume(item)
        reader.join(timeout=2)
        if reader.is_alive():
            raise RuntimeError("Git output reader did not stop.")
        if reader_error:
            error = reader_error[0]
            if isinstance(error, Exception):
                raise error
            raise RuntimeError("Git output reader failed.")
        process.wait()
        return process.returncode == 0
    except BaseException:
        reader_stop.set()
        if process.poll() is None:
            terminate_external_process(process)
        reader.join(timeout=2)
        raise
    finally:
        reader_stop.set()
        try:
            stream.close()
        except OSError:
            pass


def _sorted_artifacts(
    artifacts: list[AgentArtifact],
) -> tuple[AgentArtifact, ...]:
    return tuple(
        sorted(
            artifacts,
            key=lambda item: (
                item.change != "created",
                item.relative_path,
            ),
        )
    )


def file_sha256(
    path: Path,
    *,
    should_stop: Callable[[], bool] | None = None,
) -> str:
    stop_requested = should_stop or (lambda: False)
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while True:
                _raise_if_stopped(stop_requested)
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _raise_if_stopped(should_stop: Callable[[], bool]) -> None:
    if should_stop():
        raise WorkspaceEvidenceInterrupted(
            "Workspace evidence collection was interrupted."
        )


def interrupted_task_result(goal: str, *, tool: str = "agent_task", summary: str = "") -> AgentTaskResult:
    return AgentTaskResult(
        goal=goal,
        results=[
            ActionResult(
                tool=tool,
                ok=False,
                error="Agent task was interrupted.",
                error_type="interrupted",
                summary=summary,
            )
        ],
    )


def agent_failure_next_step(result: ActionResult | None) -> str:
    if result is None:
        return "先补充至少一个明确动作，再继续推进。"
    label = agent_failure_label(result.error_type)
    cli_name = _cli_tool_label(result.tool)
    if result.error_type == "workspace_boundary":
        return "先把目标限制在授权文件夹内，或重新选择授权 workspace。"
    if result.error_type == "permission_denied":
        return "先确认相关权限或开启必要的 Agent 设置，再继续执行。"
    if result.error_type == "invalid_arguments":
        return f"先补齐 {result.tool} 需要的参数，再继续推进。"
    if result.error_type == "not_found":
        return "先确认目标路径存在，或重新指定要处理的文件。"
    if result.error_type == "command_failed":
        if cli_name:
            return f"先查看 {cli_name} 输出中的失败点，修正后再重新执行这个 Agent 任务。"
        return "先查看命令输出中的具体失败点，修正后再重新运行。"
    if result.error_type == "test_failed":
        return "先看失败测试和断言位置，修正行为后再重新跑测试。"
    if result.error_type == "dependency_missing":
        if cli_name:
            return f"先安装或修复 {cli_name} CLI，并确认它能从当前环境启动。"
        return "先安装或配置缺失依赖，再重新执行这个步骤。"
    if result.error_type == "packaging_failed":
        return "先查看打包输出里的缺失资源、hook 或 spec 配置，再重新打包。"
    if result.error_type == "config_missing":
        if cli_name:
            return f"先完成 {cli_name} 的登录、API Key 或配置，再重新执行这个 Agent 任务。"
        return "先补齐或修复缺失配置，再重新执行这个步骤。"
    if result.error_type == "provider_unavailable":
        return "先确认 provider 是否启用、凭据是否配置，再重新执行。"
    if result.error_type == "permission_required":
        return "先在 Lumina 的 Agent 权限提示里确认或拒绝这一步，确认后任务会继续写回 CLI。"
    if result.error_type == "cli_error":
        if cli_name:
            return f"先查看 {cli_name} 返回的错误内容，修正配置或任务输入后再重新执行。"
        return "先查看 CLI 返回的错误内容，修正后再重新执行。"
    if result.error_type == "task_failed":
        return "根据 Agent 返回的失败原因调整任务或环境后，再重新执行。"
    if result.error_type == "verification_failed":
        return "先核对实际文件状态；只有结果满足要求后才能判定任务完成。"
    if result.error_type == "protocol_error":
        return "先修复 Agent CLI 的结构化结果协议，再重新执行。"
    if result.error_type == "timeout":
        if cli_name:
            return f"先缩小任务范围或提高 Agent 超时时间，再重新运行 {cli_name}。"
        return "先缩小命令范围或提高超时时间，再重新执行。"
    if result.error_type == "interrupted":
        return "任务已中断，后台 CLI 进程已停止；需要时可以重新发起。"
    if result.error_type == "unknown_tool":
        return "先改用当前 Agent 注册表里已有的工具。"
    return f"先处理{label}，再继续推进。"


def _cli_tool_label(tool: str) -> str:
    return {
        "claude_code": "Claude Code",
        "codex_cli": "Codex",
        "grok_build": "Grok Build",
    }.get(tool, "")


def agent_failure_label(error_type: str) -> str:
    return {
        "workspace_boundary": "超出授权文件夹",
        "permission_denied": "权限不足",
        "invalid_arguments": "参数不完整",
        "not_found": "路径不存在",
        "command_failed": "命令执行失败",
        "timeout": "执行超时",
        "unknown_tool": "未知工具",
        "filesystem_error": "文件系统错误",
        "execution_error": "执行异常",
        "test_failed": "测试失败",
        "dependency_missing": "依赖缺失",
        "packaging_failed": "打包失败",
        "config_missing": "配置缺失",
        "provider_unavailable": "Provider 不可用",
        "cli_error": "CLI 返回错误",
        "task_failed": "任务未完成",
        "verification_failed": "结果验证失败",
        "protocol_error": "结果协议错误",
        "permission_required": "等待权限确认",
        "interrupted": "已中断",
    }.get(error_type, "未分类错误")
