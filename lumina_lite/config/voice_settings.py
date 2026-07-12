from __future__ import annotations


def valid_tts_rate(value: str) -> bool:
    parsed = _parse_signed_adjustment(value, "%")
    return parsed is not None and -100 <= parsed <= 100


def valid_tts_pitch(value: str) -> bool:
    parsed = _parse_signed_adjustment(value, "Hz")
    return parsed is not None and -100 <= parsed <= 100


def combine_tts_adjustment(base: str, delta: int, suffix: str) -> str:
    parsed = _parse_signed_adjustment(base, suffix)
    value = (parsed if parsed is not None else 0) + int(delta)
    value = max(-100, min(100, value))
    return f"{value:+d}{suffix}"


def _parse_signed_adjustment(value: str, suffix: str) -> int | None:
    text = str(value or "").strip()
    if not text.endswith(suffix):
        return None
    number = text[: -len(suffix)]
    if not number or number[0] not in {"+", "-"}:
        return None
    try:
        return int(number)
    except ValueError:
        return None
