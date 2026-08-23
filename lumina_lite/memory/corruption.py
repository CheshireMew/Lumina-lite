from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class StorageCorruption:
    path: str
    reason_code: str
    line: int
    observed_bytes: int = 0
    limit_bytes: int = 0

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "path": self.path,
            "reason_code": self.reason_code,
            "line": self.line,
        }
        if self.observed_bytes:
            result["observed_bytes"] = self.observed_bytes
        if self.limit_bytes:
            result["limit_bytes"] = self.limit_bytes
        return result
