from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import asdict, is_dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from lumina_lite.atomic_io import durable_append_text
from lumina_lite.diagnostic_redaction import redact_sensitive
from lumina_lite.observability import current_observability_context

CONFIG_AUDIT_VALUE_MAX_CHARACTERS = 4_096
CONFIG_AUDIT_FIELD_MAX_CHARACTERS = 512
CONFIG_AUDIT_MAX_CHANGES = 256
CONFIG_AUDIT_RECORD_MAX_BYTES = 4 * 1024 * 1024
CONFIG_AUDIT_FILE_MAX_BYTES = 16 * 1024 * 1024
_config_audit_lock = threading.RLock()


def config_revision(value: object) -> str:
    normalized = redact_sensitive(plain_value(value))
    payload = json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def config_change_audit(before: object, after: object) -> list[dict[str, object]]:
    previous = _flatten_value(plain_value(before))
    current = _flatten_value(plain_value(after))
    changed_fields = [
        field
        for field in sorted(set(previous) | set(current))
        if previous.get(field) != current.get(field)
    ]
    changes: list[dict[str, object]] = []
    for field in changed_fields[:CONFIG_AUDIT_MAX_CHANGES]:
        key = field.rsplit(".", 1)[-1]
        changes.append(
            {
                "field": _bounded_field(field),
                "before": _bounded_value(
                    redact_sensitive(previous.get(field), parent_key=key)
                ),
                "after": _bounded_value(
                    redact_sensitive(current.get(field), parent_key=key)
                ),
            }
        )
    omitted = len(changed_fields) - len(changes)
    if omitted:
        changes.append(
            {"field": "<omitted>", "omitted_change_count": omitted}
        )
    return changes


def append_config_audit(
    *,
    data_dir: str | Path,
    config_path: str | Path | None,
    before: object,
    after: object,
    persisted: bool,
) -> dict[str, object]:
    context = current_observability_context()
    record = {
        "time": datetime.now().astimezone().isoformat(),
        "trace_id": context.trace_id,
        "session_id": context.session_id,
        "turn_id": context.turn_id,
        "operation": context.operation,
        "config_path": str(config_path or ""),
        "persisted": persisted,
        "before_revision": config_revision(before),
        "after_revision": config_revision(after),
        "changes": config_change_audit(before, after),
    }
    path = Path(data_dir).resolve() / "audit" / "config_changes.jsonl"
    line = json.dumps(
        record,
        ensure_ascii=False,
        default=str,
        separators=(",", ":"),
    ) + "\n"
    encoded = line.encode("utf-8")
    if len(encoded) > CONFIG_AUDIT_RECORD_MAX_BYTES:
        raise ConfigAuditBoundaryError(
            "config_audit_record_too_large:"
            f"{len(encoded)}>{CONFIG_AUDIT_RECORD_MAX_BYTES}"
        )
    with _config_audit_lock:
        current_size = path.stat().st_size if path.is_file() else 0
        if current_size + len(encoded) > CONFIG_AUDIT_FILE_MAX_BYTES:
            _archive(path)
        durable_append_text(path, line)
    return {**record, "audit_path": str(path), "audit_written": True}


class ConfigAuditBoundaryError(OSError):
    pass


def plain_value(value: object) -> object:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    return value


def _archive(path: Path) -> Path | None:
    if not path.is_file():
        return None
    archive_directory = path.parent / "archive"
    archive_directory.mkdir(parents=True, exist_ok=True)
    archive = archive_directory / (
        f"{path.stem}."
        f"{datetime.now().astimezone().strftime('%Y%m%dT%H%M%S%f%z')}."
        f"{uuid4().hex[:8]}{path.suffix}"
    )
    os.replace(path, archive)
    return archive


def _bounded_field(value: str) -> str:
    if len(value) <= CONFIG_AUDIT_FIELD_MAX_CHARACTERS:
        return value
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    suffix = f"…#sha256:{digest}"
    preview = value[
        : max(0, CONFIG_AUDIT_FIELD_MAX_CHARACTERS - len(suffix))
    ].rstrip()
    return f"{preview}{suffix}"


def _bounded_value(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = value if isinstance(value, str) else str(value)
    if len(text) <= CONFIG_AUDIT_VALUE_MAX_CHARACTERS:
        return text
    return {
        "preview": (
            text[: max(0, CONFIG_AUDIT_VALUE_MAX_CHARACTERS - 1)].rstrip()
            + "…"
        ),
        "characters": len(text),
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "truncated": True,
    }


def _flatten_value(value: object, prefix: str = "") -> dict[str, object]:
    if isinstance(value, Mapping):
        flattened: dict[str, object] = {}
        for key, item in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            flattened.update(_flatten_value(item, path))
        return flattened
    if isinstance(value, Sequence) and not isinstance(
        value,
        (str, bytes, bytearray),
    ):
        flattened = {}
        for index, item in enumerate(value):
            path = f"{prefix}[{index}]"
            flattened.update(_flatten_value(item, path))
        return flattened or {prefix: []}
    return {prefix: value}
