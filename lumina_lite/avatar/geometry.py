from __future__ import annotations

from math import isfinite


def float_or_default(raw: object, default: float) -> float:
    if not isinstance(raw, (int, float, str)):
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return value if isfinite(value) else default


def clamp_unit(value: float) -> float:
    finite = float_or_default(value, 0.0)
    return min(1.0, max(0.0, finite))
