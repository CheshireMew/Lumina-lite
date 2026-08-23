from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

logger = logging.getLogger("lumina_lite.desktop.config_mutation_queue")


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
    completions: list[Callable[[ConfigMutationOutcome], None]]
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
    ) -> bool:
        if self._shutdown_requested:
            complete(
                ConfigMutationOutcome(
                    error="Configuration is shutting down and cannot accept new changes.",
                    exception_type="ConfigMutationQueueShuttingDown",
                    reason_code="configuration_shutting_down",
                )
            )
            return False
        mutation = _ConfigMutation(
            key=key,
            work=work,
            completions=[complete],
        )
        was_busy = self.busy
        if replace_pending:
            retained: list[_ConfigMutation] = []
            for item in self._pending:
                if item.key == key:
                    mutation.completions[:0] = item.completions
                else:
                    retained.append(item)
            self._pending = retained
        self._pending.append(mutation)
        if not was_busy:
            self._set_busy(True)
        self._start_next()
        return True

    def resume(self) -> None:
        self._start_next()

    def request_shutdown(self) -> None:
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        self._start_next()
        if not self.busy:
            self._set_deferred(False)
            self._set_busy(False)

    def _start_next(self) -> None:
        if self._active is not None:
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
            callback_error: Exception | None = None
            if mutation is not None:
                for complete in tuple(mutation.completions):
                    try:
                        complete(outcome)
                    except Exception as exc:
                        logger.exception(
                            "CONFIGURATION MUTATION COMPLETION CALLBACK FAILED | key=%s",
                            mutation.key,
                        )
                        callback_error = callback_error or exc
            if callback_error is not None:
                raise callback_error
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
