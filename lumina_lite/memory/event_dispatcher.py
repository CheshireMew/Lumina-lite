from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from lumina_lite.contracts.events import EventBus, EventType


class MemoryEventDispatcher:
    """Publishes memory events and preserves transaction-local ordering."""

    def __init__(self, event_bus: EventBus) -> None:
        self._events = event_bus
        self._local = threading.local()

    @contextmanager
    def defer(self) -> Iterator[None]:
        previous = getattr(self._local, "buffer", None)
        buffer: list[tuple[EventType, dict[str, object]]] = []
        self._local.buffer = buffer
        committed = False
        try:
            yield
            committed = True
        finally:
            self._local.buffer = previous
            if committed:
                ordered = sorted(
                    buffer,
                    key=lambda item: (
                        item[0] is not EventType.MEMORY_TURN_RECORDED
                    ),
                )
                if previous is not None:
                    previous.extend(ordered)
                else:
                    for event_type, payload in ordered:
                        self._events.publish(event_type, payload)

    def publish(
        self,
        event_type: EventType,
        payload: dict[str, object],
    ) -> None:
        buffer = getattr(self._local, "buffer", None)
        if buffer is not None:
            buffer.append((event_type, payload))
            return
        self._events.publish(event_type, payload)
