from __future__ import annotations

import hashlib
import os
from pathlib import Path


def workspace_scope_key(workspace_root: str | Path | None) -> str:
    if workspace_root is None or not str(workspace_root).strip():
        return ""
    normalized = os.path.normcase(
        os.path.normpath(str(Path(workspace_root).expanduser().resolve(strict=False)))
    )
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]
    return f"workspace_{digest}"
