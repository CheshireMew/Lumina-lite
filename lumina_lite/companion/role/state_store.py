from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

from lumina_lite.companion.role.models import (
    CharacterState,
    RelationshipState,
    RoleState,
)

ROLE_STATE_HEADER_PREFIX = "<!-- lumina-role-state: "
ROLE_STATE_HEADER_SUFFIX = " -->"
CHARACTER_LEARNING_RATE = 0.06
RELATIONSHIP_LEARNING_RATE = 0.025
MAX_CHARACTER_STEP = 0.05
MAX_RELATIONSHIP_STEP = 0.02


class RoleStateStore:
    """Markdown-backed single source for slowly evolving role state."""

    def __init__(self, memory_root: Path) -> None:
        self._root = Path(memory_root) / "role"
        self._path = self._root / "state.md"
        self._audit_path = self._root / "state-audit.jsonl"
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._path

    def read(self) -> RoleState:
        with self._lock:
            try:
                text = self._path.read_text(encoding="utf-8")
            except OSError:
                return RoleState()
            first_line = text.partition("\n")[0]
            if not (
                first_line.startswith(ROLE_STATE_HEADER_PREFIX)
                and first_line.endswith(ROLE_STATE_HEADER_SUFFIX)
            ):
                return RoleState()
            try:
                payload = json.loads(
                    first_line[
                        len(ROLE_STATE_HEADER_PREFIX) : -len(ROLE_STATE_HEADER_SUFFIX)
                    ]
                )
            except (json.JSONDecodeError, TypeError):
                return RoleState()
            return RoleState.from_dict(payload)

    def observe(
        self,
        *,
        character: CharacterState,
        relationship: RelationshipState,
        turn_id: str,
        reply_kind: str,
        learn_character: bool = True,
        learn_relationship: bool = True,
    ) -> RoleState:
        with self._lock:
            before = self.read()
            after = RoleState(
                revision=before.revision + 1,
                character=(
                    _reduce_character(before.character, character)
                    if learn_character
                    else before.character
                ),
                relationship=(
                    _reduce_relationship(before.relationship, relationship)
                    if learn_relationship
                    else before.relationship
                ),
            )
            self._write(after)
            self._append_audit(
                {
                    "time": datetime.now(timezone.utc).isoformat(),
                    "turn_id": turn_id,
                    "reply_kind": reply_kind,
                    "before": before.to_dict(),
                    "observation": {
                        "character": character.to_dict(),
                        "relationship": relationship.to_dict(),
                    },
                    "learning": {
                        "character": learn_character,
                        "relationship": learn_relationship,
                    },
                    "after": after.to_dict(),
                }
            )
            return after

    def _write(self, state: RoleState) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        metadata = json.dumps(state.to_dict(), ensure_ascii=False, separators=(",", ":"))
        body = (
            "# Role State\n\n"
            "This file is the durable source for the character and relationship axes.\n"
            "The descriptive UI view is derived from these values.\n"
        )
        payload = f"{ROLE_STATE_HEADER_PREFIX}{metadata}{ROLE_STATE_HEADER_SUFFIX}\n\n{body}"
        temporary = self._path.with_suffix(".md.tmp")
        temporary.write_text(payload, encoding="utf-8", newline="\n")
        os.replace(temporary, self._path)

    def _append_audit(self, record: dict[str, object]) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        with self._audit_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())


def _reduce_character(current: CharacterState, observed: CharacterState) -> CharacterState:
    return CharacterState(
        **{
            key: _move_axis(
                getattr(current, key),
                getattr(observed, key),
                rate=CHARACTER_LEARNING_RATE,
                max_step=MAX_CHARACTER_STEP,
            )
            for key in CharacterState.__dataclass_fields__
        }
    )


def _reduce_relationship(
    current: RelationshipState,
    observed: RelationshipState,
) -> RelationshipState:
    return RelationshipState(
        **{
            key: _move_axis(
                getattr(current, key),
                getattr(observed, key),
                rate=RELATIONSHIP_LEARNING_RATE,
                max_step=MAX_RELATIONSHIP_STEP,
            )
            for key in RelationshipState.__dataclass_fields__
        }
    )


def _move_axis(current: float, observed: float, *, rate: float, max_step: float) -> float:
    delta = min(max_step, max(-max_step, (observed - current) * rate))
    return round(min(1.0, max(-1.0, current + delta)), 4)


def role_state_markdown(state: RoleState) -> str:
    return "\n".join(
        (
            "角色状态（派生视图）:",
            f"- 主见: {state.character.assertiveness:+.2f}",
            f"- 亲近表达: {state.character.warmth:+.2f}",
            f"- 玩笑倾向: {state.character.playfulness:+.2f}",
            f"- 直接程度: {state.character.candor:+.2f}",
            f"- 主动程度: {state.character.initiative:+.2f}",
            f"- 熟悉度: {state.relationship.familiarity:+.2f}",
            f"- 信任: {state.relationship.trust:+.2f}",
            f"- 摩擦: {state.relationship.friction:+.2f}",
        )
    )
