from __future__ import annotations

import json
import math
from collections.abc import Iterable
from typing import Any

JSON_DOCUMENT_MAX_DEPTH = 64
_JSON_ERROR_MESSAGES = {
    "duplicate_key": "duplicate JSON object key",
    "invalid_json": "malformed JSON",
    "nesting_too_deep": "JSON nesting exceeds the shared limit",
    "nonfinite_number": "non-finite JSON number",
}


class JsonDocumentError(ValueError):
    def __init__(self, reason_code: str) -> None:
        super().__init__(_JSON_ERROR_MESSAGES.get(reason_code, reason_code))
        self.reason_code = reason_code


def strict_json_loads(
    document: str,
    *,
    max_depth: int = JSON_DOCUMENT_MAX_DEPTH,
) -> object:
    """Decode one UTF-8 JSON document after enforcing the shared JSON boundary."""
    if not isinstance(document, str):
        raise TypeError("document must be text")
    if isinstance(max_depth, bool) or not isinstance(max_depth, int) or max_depth < 1:
        raise ValueError("max_depth must be a positive integer")
    _validate_json_nesting(document, max_depth=max_depth)
    try:
        return json.loads(
            document,
            parse_constant=_reject_nonfinite_number,
            parse_float=_finite_float,
            object_pairs_hook=_unique_object,
        )
    except JsonDocumentError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise JsonDocumentError("invalid_json") from exc


def _validate_json_nesting(document: str, *, max_depth: int) -> None:
    depth = 0
    in_string = False
    escaped = False
    for character in document:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > max_depth:
                raise JsonDocumentError("nesting_too_deep")
        elif character in "]}":
            if depth == 0:
                raise JsonDocumentError("invalid_json")
            depth -= 1


def _reject_nonfinite_number(value: str) -> Any:
    del value
    raise JsonDocumentError("nonfinite_number")


def _finite_float(value: str) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise JsonDocumentError("nonfinite_number")
    return result


def _unique_object(pairs: Iterable[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise JsonDocumentError("duplicate_key")
        result[key] = value
    return result
