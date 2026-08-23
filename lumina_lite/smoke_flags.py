from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping

SMOKE_DURATION_ENV = "LUMINA_LITE_SMOKE_MS"
SMOKE_DURATION_MS = "300"
MAX_SMOKE_DURATION_MS = 2_147_483_647
logger = logging.getLogger("lumina_lite.smoke")


def smoke_duration_ms(
    environment: Mapping[str, str] | None = None,
) -> int:
    values = os.environ if environment is None else environment
    raw_value = str(values.get(SMOKE_DURATION_ENV) or "")
    value = raw_value.strip()
    if not value:
        return 0
    if re.fullmatch(r"[0-9]+", value) is None:
        logger.warning(
            "Ignoring invalid %s value; expected a finite non-negative "
            "integer, got %r",
            SMOKE_DURATION_ENV,
            raw_value,
        )
        return 0
    try:
        duration = int(value)
    except ValueError:
        logger.warning(
            "Ignoring invalid %s value; integer conversion failed",
            SMOKE_DURATION_ENV,
        )
        return 0
    if duration > MAX_SMOKE_DURATION_MS:
        logger.warning(
            "Ignoring invalid %s value; maximum is %s milliseconds",
            SMOKE_DURATION_ENV,
            MAX_SMOKE_DURATION_MS,
        )
        return 0
    return duration
