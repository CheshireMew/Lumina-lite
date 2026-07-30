from __future__ import annotations


class ConfigMutationBlockedError(RuntimeError):
    """A configuration mutation that is safe to retry once runtime work is idle."""

    retry_when_idle = True

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code
