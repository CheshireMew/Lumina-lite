from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Final, Protocol

ITERATION_SCHEMA_VERSION: Final = 2
REPOSITORY_STATE_VERSION: Final = 1


class RepositoryStateError(RuntimeError):
    pass


class _Digest(Protocol):
    def update(self, payload: bytes) -> None: ...


def capture_repository_state(base_dir: str | Path) -> dict[str, object]:
    """Capture the exact Git revision and dirty content represented by a report."""

    base = Path(base_dir).resolve()
    root = Path(_git_text(base, "rev-parse", "--show-toplevel")).resolve()
    head = _git_text(root, "rev-parse", "--verify", "HEAD")
    status = _git_bytes(
        root,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
    )
    tracked_diff = _git_bytes(
        root,
        "diff",
        "--binary",
        "--no-ext-diff",
        "HEAD",
        "--",
    )

    content = hashlib.sha256()
    content.update(b"lumina-iteration-repository-state-v1\0")
    content.update(head.encode("ascii"))
    content.update(b"\0status\0")
    content.update(status)
    content.update(b"\0tracked-diff\0")
    content.update(tracked_diff)
    for relative_path in _untracked_paths(status):
        content.update(b"\0untracked\0")
        content.update(relative_path.encode("utf-8", errors="surrogateescape"))
        content.update(b"\0")
        _hash_untracked_path(content, root, relative_path)

    return {
        "version": REPOSITORY_STATE_VERSION,
        "head": head,
        "dirty": bool(status),
        "status_digest": _sha256(status),
        "content_digest": f"sha256:{content.hexdigest()}",
    }


def _git_text(cwd: Path, *arguments: str) -> str:
    return _git_bytes(cwd, *arguments).decode("utf-8", errors="strict").strip()


def _git_bytes(cwd: Path, *arguments: str) -> bytes:
    try:
        completed = subprocess.run(
            ["git", *arguments],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RepositoryStateError(f"git_state_probe_failed:{type(exc).__name__}") from exc
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RepositoryStateError(detail or "git_state_probe_failed")
    return completed.stdout


def _untracked_paths(status: bytes) -> tuple[str, ...]:
    paths: list[str] = []
    for entry in status.split(b"\0"):
        if entry.startswith(b"?? "):
            paths.append(entry[3:].decode("utf-8", errors="surrogateescape"))
    return tuple(sorted(paths))


def _hash_untracked_path(digest: _Digest, root: Path, relative_path: str) -> None:
    path = root / relative_path
    try:
        path.resolve(strict=False).relative_to(root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise RepositoryStateError("untracked_path_outside_repository") from exc
    if path.is_symlink():
        digest.update(b"symlink\0")
        digest.update(os.readlink(path).encode("utf-8", errors="surrogateescape"))
        return
    if not path.is_file():
        raise RepositoryStateError(f"untracked_path_unreadable:{relative_path}")
    digest.update(b"file\0")
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
    except OSError as exc:
        raise RepositoryStateError(f"untracked_path_unreadable:{relative_path}") from exc


def _sha256(payload: bytes) -> str:
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"
