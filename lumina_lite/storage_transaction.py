from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from lumina_lite.atomic_io import atomic_write_bytes


@dataclass(frozen=True)
class _RestoreBytes:
    path: Path
    content: bytes | None

    def rollback(self) -> None:
        if self.content is None:
            self.path.unlink(missing_ok=True)
            return
        atomic_write_bytes(self.path, self.content)


@dataclass(frozen=True)
class _RestoreLength:
    path: Path
    existed: bool
    size: int

    def rollback(self) -> None:
        if not self.existed:
            self.path.unlink(missing_ok=True)
            return
        with self.path.open("r+b") as handle:
            handle.truncate(self.size)
            handle.flush()
            os.fsync(handle.fileno())


@dataclass(frozen=True)
class _UndoMove:
    source: Path
    destination: Path

    def rollback(self) -> None:
        if not self.destination.exists():
            # The attempted move failed before changing the source.
            return
        self.source.unlink(missing_ok=True)
        self.source.parent.mkdir(parents=True, exist_ok=True)
        os.replace(self.destination, self.source)


_RollbackOperation = _RestoreBytes | _RestoreLength | _UndoMove


class StorageTransaction:
    """Lazy rollback journal for only the paths touched by one mutation."""

    def __init__(self) -> None:
        self._operations: list[_RollbackOperation] = []
        self._captured_paths: dict[Path, int] = {}
        self._rollback_callbacks: list[Callable[[], None]] = []
        self._rollback_callback_ids: set[tuple[int, int]] = set()
        self._closed = False

    def journal_replace(
        self,
        path: Path,
        *,
        reader: Callable[[Path], bytes],
    ) -> None:
        target = Path(path).resolve(strict=False)
        existing_index = self._captured_paths.get(target)
        if existing_index is not None:
            existing = self._operations[existing_index]
            if isinstance(existing, _RestoreLength):
                if existing.existed:
                    current = reader(target)
                    original = current[: existing.size]
                else:
                    original = None
                self._operations[existing_index] = _RestoreBytes(
                    target,
                    original,
                )
            return
        content = reader(target) if target.is_file() else None
        self._captured_paths[target] = len(self._operations)
        self._operations.append(_RestoreBytes(target, content))

    def journal_append(self, path: Path) -> None:
        target = Path(path).resolve(strict=False)
        if target in self._captured_paths:
            return
        try:
            size = target.stat().st_size
            existed = target.is_file()
        except OSError:
            size = 0
            existed = False
        self._captured_paths[target] = len(self._operations)
        self._operations.append(
            _RestoreLength(target, existed=existed, size=size)
        )

    def journal_move(self, source: Path, destination: Path) -> None:
        self._operations.append(
            _UndoMove(
                Path(source).resolve(strict=False),
                Path(destination).resolve(strict=False),
            )
        )

    def on_rollback(self, callback: Callable[[], None]) -> None:
        identity = (
            id(getattr(callback, "__self__", None)),
            id(getattr(callback, "__func__", callback)),
        )
        if identity in self._rollback_callback_ids:
            return
        self._rollback_callback_ids.add(identity)
        self._rollback_callbacks.append(callback)

    def rollback(self) -> None:
        if self._closed:
            return
        errors: list[Exception] = []
        for operation in reversed(self._operations):
            try:
                operation.rollback()
            except Exception as exc:
                errors.append(exc)
        for callback in self._rollback_callbacks:
            try:
                callback()
            except Exception as exc:
                errors.append(exc)
        self._closed = True
        self._operations.clear()
        self._captured_paths.clear()
        self._rollback_callbacks.clear()
        self._rollback_callback_ids.clear()
        if errors:
            raise RuntimeError(
                "Storage transaction rollback could not restore every touched "
                f"path: {errors[0]}"
            ) from errors[0]

    def commit(self) -> None:
        self._closed = True
        self._operations.clear()
        self._captured_paths.clear()
        self._rollback_callbacks.clear()
        self._rollback_callback_ids.clear()


_CURRENT_TRANSACTION: ContextVar[StorageTransaction | None] = ContextVar(
    "lumina_storage_transaction",
    default=None,
)


@contextmanager
def storage_transaction() -> Iterator[StorageTransaction]:
    current = _CURRENT_TRANSACTION.get()
    if current is not None:
        yield current
        return
    transaction = StorageTransaction()
    token = _CURRENT_TRANSACTION.set(transaction)
    try:
        yield transaction
    except Exception:
        transaction.rollback()
        raise
    else:
        transaction.commit()
    finally:
        _CURRENT_TRANSACTION.reset(token)


def journal_replace(
    path: Path,
    *,
    reader: Callable[[Path], bytes],
) -> None:
    transaction = _CURRENT_TRANSACTION.get()
    if transaction is not None:
        transaction.journal_replace(path, reader=reader)


def journal_append(path: Path) -> None:
    transaction = _CURRENT_TRANSACTION.get()
    if transaction is not None:
        transaction.journal_append(path)


def journal_move(source: Path, destination: Path) -> None:
    transaction = _CURRENT_TRANSACTION.get()
    if transaction is not None:
        transaction.journal_move(source, destination)


def on_rollback(callback: Callable[[], None]) -> None:
    transaction = _CURRENT_TRANSACTION.get()
    if transaction is not None:
        transaction.on_rollback(callback)
