from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

KIB = 1024
MIB = 1024 * KIB

# Every durable record has its own boundary. The collection itself is
# intentionally unbounded: pagination and streaming are responsible for keeping
# process memory bounded as the user's history grows.
MAX_MEMORY_ITEM_FILE_BYTES = 256 * KIB
MAX_MEMORY_ITEM_CONTENT_CHARACTERS = 64 * KIB
MAX_MEMORY_ITEM_CONTENT_UTF8_BYTES = 240 * KIB
MAX_HISTORY_FILE_BYTES = 8 * MIB
MAX_MEMORY_AUDIT_FILE_BYTES = 16 * MIB
MAX_MEMORY_INDEX_ENTRY_FILE_BYTES = 512 * KIB
MAX_CONVERSATION_CURATION_STATE_FILE_BYTES = 64 * KIB
MAX_ROLE_STATE_FILE_BYTES = 2 * MIB
MAX_ROLE_AUDIT_FILE_BYTES = 16 * MIB


@dataclass(frozen=True)
class StorageBoundaryIssue:
    path: Path
    reason_code: str
    observed_bytes: int
    limit_bytes: int

    def to_dict(self) -> dict[str, object]:
        return {
            "path": str(self.path),
            "reason_code": self.reason_code,
            "observed_bytes": self.observed_bytes,
            "limit_bytes": self.limit_bytes,
        }


class StorageBoundaryError(RuntimeError):
    def __init__(self, issue: StorageBoundaryIssue) -> None:
        self.issue = issue
        super().__init__(
            f"{issue.path} exceeds {issue.reason_code} byte boundary "
            f"({issue.observed_bytes} > {issue.limit_bytes})"
        )

def read_bounded_bytes(path: Path, *, max_bytes: int) -> bytes:
    target = Path(path)
    with target.open("rb") as handle:
        observed_size = os.fstat(handle.fileno()).st_size
        if observed_size > max_bytes:
            raise StorageBoundaryError(
                StorageBoundaryIssue(
                    path=target,
                    reason_code="source_too_large",
                    observed_bytes=observed_size,
                    limit_bytes=max_bytes,
                )
            )
        content = handle.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise StorageBoundaryError(
            StorageBoundaryIssue(
                path=target,
                reason_code="source_too_large",
                observed_bytes=len(content),
                limit_bytes=max_bytes,
            )
        )
    return content


def ensure_payload_within_boundary(
    path: Path,
    payload: bytes,
    *,
    max_bytes: int,
) -> None:
    ensure_size_within_boundary(
        path,
        observed_bytes=len(payload),
        max_bytes=max_bytes,
    )


def ensure_size_within_boundary(
    path: Path,
    *,
    observed_bytes: int,
    max_bytes: int,
) -> None:
    if observed_bytes <= max_bytes:
        return
    raise StorageBoundaryError(
        StorageBoundaryIssue(
            path=Path(path),
            reason_code="write_too_large",
            observed_bytes=observed_bytes,
            limit_bytes=max_bytes,
        )
    )
