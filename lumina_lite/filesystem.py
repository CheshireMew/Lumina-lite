from __future__ import annotations

from pathlib import Path


def file_size_or_zero(path: Path) -> int:
    """Return a best-effort file size for progress and cleanup decisions."""

    try:
        return path.stat().st_size
    except OSError:
        return 0
