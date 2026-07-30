from __future__ import annotations

MEMORY_ENTRY_SEPARATOR = "\n\n---\n\n"
MEMORY_CATEGORIES = frozenset(
    {"profile", "relationship", "preference", "instruction", "episode"}
)
MEMORY_STATUSES = frozenset({"active", "pending", "archived", "invalid"})
EPISODE_TYPES = frozenset({"shared_experience", "milestone", "open_loop"})
MEMORY_SCOPE_KINDS = frozenset({"global", "workspace"})
