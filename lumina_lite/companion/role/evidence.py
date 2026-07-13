from __future__ import annotations

import re

from lumina_lite.companion.context_pack import ContextMessage
from lumina_lite.companion.role.models import RoleEvidence
from lumina_lite.memory.memory_service import MemoryService

ROLE_HISTORY_TURN_LIMIT = 12
ROLE_EVIDENCE_LIMIT = 16
STABLE_EVIDENCE_KINDS = frozenset(
    {"profile", "preference", "instruction", "relationship", "character"}
)


class RoleEvidenceCompiler:
    def __init__(self, memory: MemoryService) -> None:
        self._memory = memory

    def evidence_for(
        self,
        query: str,
        *,
        allowed_kinds: frozenset[str] | None = None,
    ) -> tuple[RoleEvidence, ...]:
        terms = _search_terms(query)
        ranked: list[tuple[int, RoleEvidence]] = []
        for item in self._memory.list_role_evidence_candidates():
            content = " ".join(str(item.get("content") or "").split())
            kind = str(item.get("category") or "")
            if allowed_kinds is not None and kind not in allowed_kinds:
                continue
            evidence_id = str(item.get("id") or "")
            if not content or not evidence_id:
                continue
            if not _eligible_fact_source(item):
                continue
            overlap = len(terms & _search_terms(content))
            if kind not in STABLE_EVIDENCE_KINDS and kind != "episode" and overlap == 0:
                continue
            priority = 100 if kind in STABLE_EVIDENCE_KINDS else 10 if kind == "episode" else 0
            ranked.append(
                (
                    priority + overlap,
                    RoleEvidence(
                        evidence_id=evidence_id,
                        kind=kind,
                        content=content,
                        source="markdown_memory",
                    ),
                )
            )
        ranked.sort(key=lambda item: (item[0], item[1].evidence_id), reverse=True)
        return tuple(item for _score, item in ranked[:ROLE_EVIDENCE_LIMIT])

    def conversation(self) -> tuple[ContextMessage, ...]:
        messages: list[ContextMessage] = []
        for turn in self._memory.list_recent_turns(ROLE_HISTORY_TURN_LIMIT):
            turn_id = str(turn.get("id") or "")
            created_at = str(turn.get("time") or "")
            user = str(turn.get("user_message") or "").strip()
            assistant = str(turn.get("assistant_message") or "").strip()
            if user:
                messages.append(ContextMessage("user", user, turn_id, created_at))
            if assistant:
                messages.append(ContextMessage("assistant", assistant, turn_id, created_at))
        return tuple(messages)


def _search_terms(text: str) -> set[str]:
    normalized = text.casefold()
    terms = set(re.findall(r"[a-z0-9_][a-z0-9_.-]+", normalized))
    for run in re.findall(r"[\u3400-\u9fff]+", normalized):
        terms.add(run)
        terms.update(run[index : index + 2] for index in range(max(0, len(run) - 1)))
    return terms


def _eligible_fact_source(item: dict[str, object]) -> bool:
    source = str(item.get("source") or "")
    if source in {"manual", "control_window"}:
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
