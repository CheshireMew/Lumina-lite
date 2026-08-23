from __future__ import annotations

import os
from pathlib import Path


def tools_root() -> Path:
    configured = os.environ.get("LUMINA_LITE_TOOLS_DIR", "").strip()
    if configured:
        return Path(configured).expanduser()
    anchor = Path(__file__).resolve().anchor
    return Path(anchor) / "Tools"


def npm_storage_paths() -> tuple[Path, Path]:
    root = tools_root()
    return root / "npm-global", root / "npm-cache"
