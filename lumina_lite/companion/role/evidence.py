from __future__ import annotations

from pathlib import Path

from lumina_lite.companion.role.models import RoleEvidence
from lumina_lite.contracts.context_pack import ContextMessage
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.memory.search_terms import extract_search_terms

ROLE_HISTORY_TURN_LIMIT = 12
ROLE_EVIDENCE_LIMIT = 16
ROLE_EVIDENCE_CHAR_LIMIT = 12_000


class RoleEvidenceCompiler:
    def __init__(
        self,
        memory: MemoryService,
        *,
        workspace_root: str | Path | None = None,
    ) -> None:
        self._memory = memory
        self._workspace_root = workspace_root

    def evidence_for(
        self,
        query: str,
        *,
        allowed_kinds: frozenset[str] | None = None,
    ) -> tuple[RoleEvidence, ...]:
        terms = extract_search_terms(query)
        buckets: list[list[tuple[int, dict[str, object]]]] = [
            [],  # global profile, preference, instruction
            [],  # relationship facts
            [],  # current-workspace instructions
            [],  # keyword-related episodes
            [],  # active open loops
        ]
        for item in self._memory.list_role_evidence_candidates(
            workspace_root=self._workspace_root,
            limit=ROLE_EVIDENCE_LIMIT * 4,
            char_limit=ROLE_EVIDENCE_CHAR_LIMIT * 2,
        ):
            kind = str(item.get("category") or "")
            if allowed_kinds is not None and kind not in allowed_kinds:
                continue
            if not _eligible_fact_source(item):
                continue
            content = " ".join(str(item.get("content") or "").split())
            evidence_id = str(item.get("id") or "")
            if not content or not evidence_id:
                continue
            overlap = len(terms & extract_search_terms(content))
            scope_kind = str(item.get("scope_kind") or "global")
            episode_type = str(item.get("episode_type") or "")
            if kind in {"profile", "preference", "instruction"} and scope_kind == "global":
                bucket_index = 0
            elif kind == "relationship":
                bucket_index = 1
            elif kind == "instruction" and scope_kind == "workspace":
                bucket_index = 2
            elif kind == "episode" and overlap:
                bucket_index = 3
            elif kind == "episode" and episode_type == "open_loop":
                bucket_index = 4
            else:
                continue
            buckets[bucket_index].append((overlap, item))

        selected: list[RoleEvidence] = []
        used_ids: set[str] = set()
        used_chars = 0
        for bucket_items in buckets:
            bucket_items.sort(
                key=lambda value: (
                    value[0],
                    str(value[1].get("updated_at") or value[1].get("created_at") or ""),
                ),
                reverse=True,
            )
            for _overlap, item in bucket_items:
                evidence_id = str(item.get("id") or "")
                content = " ".join(str(item.get("content") or "").split())
                if evidence_id in used_ids:
                    continue
                if selected and used_chars + len(content) > ROLE_EVIDENCE_CHAR_LIMIT:
                    continue
                selected.append(
                    RoleEvidence(
                        evidence_id=evidence_id,
                        kind=str(item.get("category") or ""),
                        content=content,
                        source="markdown_memory",
                    )
                )
                used_ids.add(evidence_id)
                used_chars += len(content)
                if len(selected) >= ROLE_EVIDENCE_LIMIT:
                    return tuple(selected)
        return tuple(selected)

    def conversation(self) -> tuple[ContextMessage, ...]:
        messages: list[ContextMessage] = []
        for turn in self._memory.list_recent_turns(ROLE_HISTORY_TURN_LIMIT):
            if str(turn.get("status") or "completed") != "completed":
                continue
            turn_id = str(turn.get("id") or "")
            created_at = str(turn.get("time") or "")
            user = str(turn.get("user_message") or "").strip()
            assistant = str(turn.get("assistant_message") or "").strip()
            if user:
                messages.append(ContextMessage("user", user, turn_id, created_at))
            if assistant:
                messages.append(ContextMessage("assistant", assistant, turn_id, created_at))
        return tuple(messages)


def _eligible_fact_source(item: dict[str, object]) -> bool:
    source = str(item.get("source") or "")
    if source in {"manual", "control_window", "role_memory_intent"}:
        return True
    raw_evidence = item.get("evidence")
    evidence = raw_evidence if isinstance(raw_evidence, list) else []
    roles = {
        str(value.get("role") or "")
        for value in evidence
        if isinstance(value, dict)
    }
    category = str(item.get("category") or "")
    if category in {"profile", "preference", "instruction"}:
        return bool(roles) and roles == {"user"}
    if category in {"relationship", "episode"}:
        return "user" in roles
    return False
