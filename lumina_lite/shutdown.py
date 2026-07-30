from __future__ import annotations

import math
import time
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ShutdownDeadline:
    """One monotonic deadline shared by every worker in a shutdown phase."""

    monotonic_deadline: float

    @classmethod
    def after_milliseconds(cls, timeout_ms: int) -> ShutdownDeadline:
        timeout_seconds = max(0, timeout_ms) / 1000
        return cls(time.monotonic() + timeout_seconds)

    def remaining_milliseconds(self) -> int:
        remaining_seconds = self.monotonic_deadline - time.monotonic()
        return max(0, math.ceil(remaining_seconds * 1000))


@dataclass(frozen=True, slots=True)
class ShutdownReport:
    lingering_workers: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.lingering_workers

    @classmethod
    def combine(cls, *reports: ShutdownReport) -> ShutdownReport:
        workers: list[str] = []
        for report in reports:
            for worker in report.lingering_workers:
                if worker not in workers:
                    workers.append(worker)
        return cls(tuple(workers))
