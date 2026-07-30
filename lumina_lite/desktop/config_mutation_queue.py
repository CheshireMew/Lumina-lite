from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4


@dataclass(frozen=True, slots=True)
class ConfigMutationOutcome:
    value: object = None
    error: str = ""
    exception_type: str = ""
    retry_when_idle: bool = False
    reason_code: str = ""

    @property
    def ok(self) -> bool:
        return not self.error


@dataclass(slots=True)
class _ConfigMutation:
    key: str
    work: Callable[[], object]
    complete: Callable[[ConfigMutationOutcome], None]
    waiting_for_idle: bool = False


class ConfigMutationQueue:
    """Serializes runtime configuration mutations outside the Qt GUI thread."""

    def __init__(
        self,
        *,
        start_task: Callable[
            [str, Callable[[], object], Callable[[object], None]],
            None,
        ],
        busy_changed: Callable[[bool], None],
        idle_ready: Callable[[], bool] | None = None,
        deferred_changed: Callable[[bool], None] | None = None,
    ) -> None:
        self._start_task = start_task
        self._busy_changed = busy_changed
        self._idle_ready = idle_ready or (lambda: True)
        self._deferred_changed = deferred_changed or (lambda _deferred: None)
        self._active: _ConfigMutation | None = None
        self._pending: list[_ConfigMutation] = []
        self._deferred = False
        self._reported_busy = False
        self._shutdown_requested = False

    @property
    def busy(self) -> bool:
        return self._active is not None or bool(self._pending)

    @property
    def deferred(self) -> bool:
        return self._deferred

    def contains(self, key: str) -> bool:
        return bool(
            (self._active is not None and self._active.key == key)
            or any(item.key == key for item in self._pending)
        )

    def enqueue(
        self,
        key: str,
        work: Callable[[], object],
        complete: Callable[[ConfigMutationOutcome], None],
        *,
        replace_pending: bool = False,
    ) -> None:
        if self._shutdown_requested:
            return
        mutation = _ConfigMutation(key=key, work=work, complete=complete)
        was_busy = self.busy
        if replace_pending:
            self._pending = [item for item in self._pending if item.key != key]
        self._pending.append(mutation)
        if not was_busy:
            self._set_busy(True)
        self._start_next()

    def resume(self) -> None:
        self._start_next()

    def request_shutdown(self) -> None:
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        self._pending.clear()
        self._set_deferred(False)
        if self._active is None:
            self._set_busy(False)

    def _start_next(self) -> None:
        if self._active is not None:
            return
        if self._shutdown_requested:
            self._pending.clear()
            self._set_deferred(False)
            self._set_busy(False)
            return
        if not self._pending:
            self._set_deferred(False)
            return
        mutation = self._pending[0]
        if mutation.waiting_for_idle and not self._can_retry_now():
            self._set_deferred(True)
            return
        self._active = self._pending.pop(0)
        self._set_deferred(False)
        mutation = self._active

        def run() -> ConfigMutationOutcome:
            try:
                return ConfigMutationOutcome(value=mutation.work())
            except Exception as exc:  # the GUI callback presents the concrete failure
                return _exception_outcome(
                    exc,
                    retry_when_idle=bool(
                        getattr(exc, "retry_when_idle", False)
                    ),
                )

        try:
            self._start_task(
                f"config-mutation:{uuid4().hex}",
                run,
                self._finish_active,
            )
        except Exception as exc:
            if self._active is not mutation:
                raise
            self._finish_active(_exception_outcome(exc))

    def _finish_active(self, result: object) -> None:
        mutation = self._active
        self._active = None
        outcome = (
            result
            if isinstance(result, ConfigMutationOutcome)
            else ConfigMutationOutcome(error="Configuration mutation returned an invalid result.")
        )
        if mutation is not None and outcome.retry_when_idle:
            mutation.waiting_for_idle = True
            self._pending.insert(0, mutation)
            self._start_next()
            return
        try:
            if mutation is not None:
                mutation.complete(outcome)
        finally:
            try:
                self._start_next()
            finally:
                if not self.busy:
                    self._set_busy(False)

    def _can_retry_now(self) -> bool:
        try:
            return bool(self._idle_ready())
        except Exception:
            return False

    def _set_deferred(self, deferred: bool) -> None:
        if self._deferred == deferred:
            return
        self._deferred = deferred
        self._deferred_changed(deferred)

    def _set_busy(self, busy: bool) -> None:
        if self._reported_busy == busy:
            return
        self._reported_busy = busy
        self._busy_changed(busy)


def _exception_outcome(
    exc: Exception,
    *,
    retry_when_idle: bool = False,
) -> ConfigMutationOutcome:
    return ConfigMutationOutcome(
        error=str(exc).strip() or type(exc).__name__,
        exception_type=type(exc).__name__,
        retry_when_idle=retry_when_idle,
        reason_code=str(getattr(exc, "reason_code", "") or ""),
    )
