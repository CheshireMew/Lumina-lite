from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path

from lumina_lite.atomic_io import atomic_write_bytes, atomic_write_json
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads

logger = logging.getLogger("lumina_lite.desktop.control_window_state")
CONTROL_WINDOW_STATE_SCHEMA_VERSION = 1
CONTROL_WINDOW_STATE_MAX_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class ControlWindowState:
    x: int
    y: int
    width: int
    height: int
    maximized: bool = False


class ControlWindowStateStore:
    """Persists the control window's one canonical restorable state."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()

    def load(self) -> ControlWindowState | None:
        try:
            if not self.path.exists():
                return None
            if self.path.stat().st_size > CONTROL_WINDOW_STATE_MAX_BYTES:
                payload = self.path.read_bytes()
                self._archive_invalid(payload, reason="too_large")
                return None
            payload = self.path.read_bytes()
            raw = strict_json_loads(payload.decode("utf-8"))
            return _parse_state(raw)
        except (OSError, UnicodeDecodeError, JsonDocumentError, ValueError, TypeError):
            logger.exception("CONTROL WINDOW STATE LOAD FAILED | path=%s", self.path)
            try:
                payload = self.path.read_bytes()
            except OSError:
                return None
            self._archive_invalid(payload, reason="invalid")
            return None

    def save(self, state: ControlWindowState) -> Path:
        normalized = _parse_state(
            {
                "schema_version": CONTROL_WINDOW_STATE_SCHEMA_VERSION,
                "normal_geometry": {
                    "x": state.x,
                    "y": state.y,
                    "width": state.width,
                    "height": state.height,
                },
                "maximized": state.maximized,
            }
        )
        return atomic_write_json(
            self.path,
            {
                "schema_version": CONTROL_WINDOW_STATE_SCHEMA_VERSION,
                "normal_geometry": {
                    "x": normalized.x,
                    "y": normalized.y,
                    "width": normalized.width,
                    "height": normalized.height,
                },
                "maximized": normalized.maximized,
            },
        )

    def _archive_invalid(self, payload: bytes, *, reason: str) -> Path | None:
        try:
            digest = hashlib.sha256(payload).hexdigest()[:16]
            archive = (
                self.path.parent
                / "archive"
                / "control-window-state"
                / f"control_window_state.{digest}.{reason}.json"
            )
            if not archive.exists():
                atomic_write_bytes(archive, payload)
            logger.warning(
                "CONTROL WINDOW STATE ARCHIVED | source=%s | archive=%s | reason=%s",
                self.path,
                archive,
                reason,
            )
            return archive
        except OSError:
            logger.exception(
                "CONTROL WINDOW STATE ARCHIVE FAILED | path=%s",
                self.path,
            )
            return None


def _parse_state(raw: object) -> ControlWindowState:
    if not isinstance(raw, dict):
        raise ValueError("window state root must be an object")
    if set(raw) != {"schema_version", "normal_geometry", "maximized"}:
        raise ValueError("window state fields do not match the current schema")
    if raw.get("schema_version") != CONTROL_WINDOW_STATE_SCHEMA_VERSION:
        raise ValueError("window state schema is unsupported")
    geometry = raw.get("normal_geometry")
    if not isinstance(geometry, dict) or set(geometry) != {
        "x",
        "y",
        "width",
        "height",
    }:
        raise ValueError("normal_geometry is invalid")
    maximized = raw.get("maximized")
    if not isinstance(maximized, bool):
        raise ValueError("maximized must be a boolean")
    x = _bounded_integer(geometry.get("x"), name="x", minimum=-1_000_000)
    y = _bounded_integer(geometry.get("y"), name="y", minimum=-1_000_000)
    width = _bounded_integer(geometry.get("width"), name="width", minimum=1)
    height = _bounded_integer(geometry.get("height"), name="height", minimum=1)
    return ControlWindowState(x, y, width, height, maximized)


def _bounded_integer(value: object, *, name: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if value < minimum or value > 1_000_000:
        raise ValueError(f"{name} is outside the supported range")
    return value
