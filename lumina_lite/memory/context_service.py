from __future__ import annotations

from pathlib import Path

from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.schemas import MemoryContextPack
from lumina_lite.memory.scope import workspace_scope_key
from lumina_lite.memory.views import (
    build_user_profile_view,
    is_artifact_preference,
    is_task_instruction,
    summarize_relationship_context,
    task_memory_source_is_eligible,
)

STABLE_SECTION_CHAR_LIMIT = 4_000
EPISODE_CONTEXT_CHAR_LIMIT = 6_000
RECENT_EPISODE_CONTEXT_CHAR_LIMIT = 4_000
ROLE_MEMORY_REFERENCE_LIMIT = 64
ROLE_MEMORY_REFERENCE_CHAR_LIMIT = 24_000
TASK_MEMORY_REFERENCE_LIMIT = 64
TASK_MEMORY_REFERENCE_CHAR_LIMIT = 16_000
CURATOR_MEMORY_REFERENCE_LIMIT = 64
CURATOR_MEMORY_REFERENCE_CHAR_LIMIT = 32_000


def _bounded_context(text: str, limit: int, *, keep_tail: bool = False) -> str:
    value = text.strip()
    if len(value) <= limit:
        return value
    marker = "\n\n…上下文已按预算截断…\n\n"
    available = max(0, limit - len(marker))
    if keep_tail:
        return marker + value[-available:].lstrip()
    return value[:available].rstrip() + marker


class MemoryContextService:
    """Builds bounded context and exposes provenance-preserving memory sources."""

    def __init__(self, store: MarkdownMemoryStore) -> None:
        self._store = store

    def build(
        self,
        query: str,
        *,
        workspace_root: str | Path | None = None,
    ) -> MemoryContextPack:
        scope_key = workspace_scope_key(workspace_root)
        sections = self._store.read_stable_sections(
            workspace_scope_key=scope_key,
            section_char_limits={
                "profile": 2_000,
                "preferences": 1_000,
                "instructions": 1_000,
                "relationship": STABLE_SECTION_CHAR_LIMIT,
            },
        )
        user_profile = _bounded_context(
            build_user_profile_view(
                facts=sections.get("profile", ""),
                preferences=sections.get("preferences", ""),
                instructions=sections.get("instructions", ""),
            ),
            STABLE_SECTION_CHAR_LIMIT,
        )
        relationship = _bounded_context(
            sections.get("relationship", ""),
            STABLE_SECTION_CHAR_LIMIT,
        )
        return MemoryContextPack(
            user_profile=user_profile,
            relationship=relationship,
            relationship_summary=summarize_relationship_context(relationship),
            episodes=_bounded_context(
                self._store.search_episodes(
                    query,
                    workspace_scope_key=scope_key,
                    char_limit=EPISODE_CONTEXT_CHAR_LIMIT,
                ),
                EPISODE_CONTEXT_CHAR_LIMIT,
            ),
            recent_episodes=_bounded_context(
                self._store.read_recent_episodes(
                    workspace_scope_key=scope_key,
                    char_limit=RECENT_EPISODE_CONTEXT_CHAR_LIMIT,
                ),
                RECENT_EPISODE_CONTEXT_CHAR_LIMIT,
                keep_tail=True,
            ),
            open_loops=_bounded_context(
                self._store.read_open_loops(
                    workspace_scope_key=scope_key,
                    char_limit=RECENT_EPISODE_CONTEXT_CHAR_LIMIT,
                ),
                RECENT_EPISODE_CONTEXT_CHAR_LIMIT,
                keep_tail=True,
            ),
        )

    def role_evidence_candidates(
        self,
        *,
        workspace_root: str | Path | None = None,
        limit: int,
        char_limit: int,
    ) -> list[dict[str, object]]:
        return self._store.select_recent_items(
            statuses=frozenset({"active"}),
            workspace_scope_key=workspace_scope_key(workspace_root),
            limit=limit,
            char_limit=char_limit,
        )

    def role_controls(
        self,
        *,
        workspace_root: str | Path | None = None,
    ) -> list[dict[str, object]]:
        return self._store.select_recent_items(
            statuses=frozenset({"active", "pending"}),
            workspace_scope_key=workspace_scope_key(workspace_root),
            limit=ROLE_MEMORY_REFERENCE_LIMIT,
            char_limit=ROLE_MEMORY_REFERENCE_CHAR_LIMIT,
        )

    def curator_references(self) -> list[dict[str, object]]:
        return self._store.select_recent_items(
            statuses=frozenset({"active", "pending", "archived", "invalid"}),
            limit=CURATOR_MEMORY_REFERENCE_LIMIT,
            char_limit=CURATOR_MEMORY_REFERENCE_CHAR_LIMIT,
        )

    def item_matches(
        self,
        *,
        category: str,
        content: str = "",
        scope_kind: str = "",
        scope_key: str = "",
        statuses: frozenset[str] = frozenset({"active", "pending"}),
        source: str = "",
    ) -> bool:
        return self._store.has_matching_item(
            category=category,
            content=content,
            scope_kind=scope_kind,
            scope_key=scope_key,
            statuses=statuses,
            source=source,
        )

    def item(self, memory_id: str) -> dict[str, object] | None:
        return self._store.find_memory_item(memory_id)

    def task_execution_sources(
        self,
        *,
        workspace_root: str | Path | None = None,
    ) -> dict[str, str]:
        return {
            str(item["id"]): str(item["content"])
            for item in self.role_evidence_candidates(
                workspace_root=workspace_root,
                limit=TASK_MEMORY_REFERENCE_LIMIT,
                char_limit=TASK_MEMORY_REFERENCE_CHAR_LIMIT,
            )
            if (
                (
                    item.get("category") == "instruction"
                    and (
                        item.get("scope_kind") == "workspace"
                        or is_task_instruction(str(item.get("content") or ""))
                    )
                )
                or (
                    item.get("category") == "preference"
                    and is_artifact_preference(str(item.get("content") or ""))
                )
            )
            and task_memory_source_is_eligible(item)
        }
