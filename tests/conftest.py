from __future__ import annotations

import os

# Echo is a local test double and is deliberately unavailable in normal builds.
os.environ.setdefault("LUMINA_LITE_ALLOW_TEST_PROVIDER", "1")
