from __future__ import annotations

import heapq
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import IntEnum

from lumina_lite.contracts.providers import LLMProvider


class LLMRequestClass(IntEnum):
    FOREGROUND = 0
    TASK_RESULT = 1
    CONTINUITY = 2
    CURATION = 3


class LLMRequestCancelled(RuntimeError):
    pass


@dataclass(order=True)
class _Ticket:
    priority: int
    sequence: int
    request_class: LLMRequestClass = field(compare=False)
    cancelled: threading.Event = field(default_factory=threading.Event, compare=False)


class LLMRequestScheduler:
    """Priority admission and exact-owner cancellation for a serial LLM provider."""

    def __init__(self) -> None:
        self._condition = threading.Condition(threading.RLock())
        self._waiting: list[_Ticket] = []
        self._active: _Ticket | None = None
        self._active_provider: LLMProvider | None = None
        self._sequence = 0

    @contextmanager
    def request(
        self,
        request_class: LLMRequestClass,
        provider: LLMProvider,
        *,
        should_stop: Callable[[], bool] | None = None,
    ) -> Iterator[None]:
        stop = should_stop or (lambda: False)
        with self._condition:
            self._sequence += 1
            ticket = _Ticket(int(request_class), self._sequence, request_class)
            heapq.heappush(self._waiting, ticket)
            while True:
                if ticket.cancelled.is_set() or stop():
                    ticket.cancelled.set()
                    self._remove_waiting_locked(ticket)
                    raise LLMRequestCancelled(request_class.name.lower())
                if self._active is None and self._waiting and self._waiting[0] is ticket:
                    heapq.heappop(self._waiting)
                    self._active = ticket
                    self._active_provider = provider
                    break
                self._condition.wait(timeout=0.05)
        try:
            if ticket.cancelled.is_set() or stop():
                raise LLMRequestCancelled(request_class.name.lower())
            try:
                yield
            except Exception as exc:
                if ticket.cancelled.is_set() or stop():
                    raise LLMRequestCancelled(request_class.name.lower()) from exc
                raise
            if ticket.cancelled.is_set() or stop():
                raise LLMRequestCancelled(request_class.name.lower())
        finally:
            with self._condition:
                if self._active is ticket:
                    self._active = None
                    self._active_provider = None
                self._condition.notify_all()

    def cancel(self, request_class: LLMRequestClass) -> bool:
        provider: LLMProvider | None = None
        cancelled = False
        with self._condition:
            for ticket in self._waiting:
                if ticket.request_class is request_class:
                    ticket.cancelled.set()
                    cancelled = True
            active = self._active
            if active is not None and active.request_class is request_class:
                active.cancelled.set()
                provider = self._active_provider
                cancelled = True
            self._condition.notify_all()
        # The provider is serial by contract, so stop() now targets only the
        # exact active request class selected above, never an unrelated call.
        if provider is not None:
            provider.stop()
        return cancelled

    @property
    def waiting_count(self) -> int:
        with self._condition:
            return len(self._waiting)

    def _remove_waiting_locked(self, ticket: _Ticket) -> None:
        try:
            self._waiting.remove(ticket)
        except ValueError:
            return
        heapq.heapify(self._waiting)
        self._condition.notify_all()
