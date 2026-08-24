from __future__ import annotations

import json

from typing import Protocol


class TranslationFunction(Protocol):
    def __call__(self, key: str, **values: object) -> str: ...


def readable_memory_text(text: str) -> str:
    blocks: list[str] = []
    current: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            if current:
                blocks.append("\n".join(current))
                current = []
            continue
        if line.startswith("## ") and "confidence:" in line:
            continue
        if line.startswith(("- id:", "- source:", "- status:", "- episode_type:")):
            continue
        current.append(line)
    if current:
        blocks.append("\n".join(current))
    return "\n\n".join(blocks).strip()


def memory_item_preview(text: str, *, limit: int = 120) -> str:
    preview = " ".join(part.strip() for part in text.splitlines() if part.strip())
    if len(preview) <= limit:
        return preview
    return preview[: max(0, limit - 1)].rstrip() + "…"


def format_memory_snapshot(snapshot: dict[str, str], tr: TranslationFunction) -> str:
    sections = [
        (tr("memory.user_profile"), snapshot.get("user_profile", "")),
        (tr("memory.character_state"), snapshot.get("character_state", "")),
        (tr("memory.relationship_state"), snapshot.get("relationship_state", "")),
        (tr("memory.relationship_summary"), snapshot.get("relationship_summary", "")),
        (tr("memory.relationship"), snapshot.get("relationship", "")),
        (tr("memory.session_resume_hint"), snapshot.get("session_resume_hint", "")),
        (tr("memory.open_loops"), snapshot.get("open_loops", "")),
        (tr("memory.recent_episodes"), snapshot.get("recent_episodes", "")),
        (tr("memory.episodes"), snapshot.get("episodes", "")),
    ]
    blocks = [
        f"## {title}\n\n{readable_text}"
        for title, text in sections
        if (readable_text := readable_memory_text(text))
    ]
    return "\n\n".join(blocks) if blocks else snapshot.get("context", "").strip() or tr("memory.empty")


def present_memory_snapshot(
    snapshot: dict[object, object],
    tr: TranslationFunction,
) -> dict[str, str]:
    presented = {
        str(key): readable_memory_text(str(value or ""))
        for key, value in snapshot.items()
        if str(key) != "role_state"
    }
    raw_role_state = snapshot.get("role_state")
    try:
        role_state = json.loads(str(raw_role_state or "{}"))
    except (TypeError, ValueError, json.JSONDecodeError):
        role_state = {}
    if not isinstance(role_state, dict):
        return presented
    character = role_state.get("character_axes")
    relationship = role_state.get("relationship")
    if isinstance(character, dict):
        presented["character_state"] = _axis_summary(
            character,
            (
                "assertiveness",
                "warmth",
                "playfulness",
                "candor",
                "initiative",
            ),
            tr,
        )
    if isinstance(relationship, dict):
        presented["relationship_state"] = _axis_summary(
            relationship,
            ("familiarity", "trust", "friction"),
            tr,
        )
    return presented


def _axis_summary(
    values: dict[object, object],
    axes: tuple[str, ...],
    tr: TranslationFunction,
) -> str:
    lines: list[str] = []
    for axis in axes:
        try:
            value = float(values.get(axis, 0.0))
        except (TypeError, ValueError, OverflowError):
            continue
        level = (
            "very_low"
            if value <= -0.55
            else "low"
            if value < -0.15
            else "neutral"
            if value <= 0.15
            else "high"
            if value < 0.55
            else "very_high"
        )
        lines.append(
            tr(
                "memory.axis.summary",
                axis=tr(f"memory.axis.{axis}"),
                level=tr(f"memory.axis.level.{level}"),
            )
        )
    return "\n".join(lines)


def format_memory_item_label(
    item: dict[str, str],
    *,
    pending_index: int | None = None,
    tr: TranslationFunction | None = None,
) -> str:
    category = str(item.get("category_label") or item.get("category") or "")
    status = str(item.get("status") or "")
    content = " ".join(part.strip() for part in str(item.get("content") or "").splitlines() if part.strip())
    status_text = memory_status_label(status, tr)
    if status == "pending" and pending_index is not None:
        status_text = tr("memory.pending_index", index=pending_index) if tr is not None else f"pending {pending_index}"
    return f"{category} · {status_text} | {content[:80]}"


def filter_memory_items(items: list[dict[str, str]], *, category: str = "") -> list[dict[str, str]]:
    target = category.strip()
    return items if not target else [item for item in items if str(item.get("category") or "") == target]


def memory_status_label(status: str, tr: TranslationFunction | None = None) -> str:
    key = {
        "active": "memory.status_active",
        "pending": "memory.status_pending",
        "archived": "memory.status_archived",
    }.get(status)
    return tr(key) if key and tr is not None else status


def format_memory_item_detail(item: dict[str, object] | None, tr: TranslationFunction) -> str:
    if not item:
        return tr("memory.empty")
    content = str(item.get("content") or "").strip()
    episode_type = str(item.get("episode_type") or "").strip()
    category = str(item.get("category") or "")
    status = str(item.get("status") or "")
    source = str(item.get("source") or "")
    scope = str(item.get("scope_kind") or "global")
    category_label = str(item.get("category_label") or "") or (
        tr(f"main.memory.{category}")
        if category in {"profile", "preference", "relationship", "instruction", "episode"}
        else tr("memory.category.other")
    )
    status_label = str(item.get("status_label") or "") or {
        "active": tr("memory.status_active"),
        "pending": tr("memory.status_pending"),
        "archived": tr("memory.status_archived"),
        "invalid": tr("memory.status_invalid"),
    }.get(status, tr("memory.status_other"))
    source_label = str(item.get("source_label") or "") or {
        "manual": tr("memory.source.manual"),
        "curator": tr("memory.source.curator"),
        "conversation": tr("memory.source.conversation"),
    }.get(source, tr("memory.source.other"))
    scope_label = str(item.get("scope_label") or "") or {
        "global": tr("memory.scope.global"),
        "workspace": tr("memory.scope.workspace"),
    }.get(scope, tr("memory.scope.other"))
    lines = [
        f"{tr('memory.item_id')}：{item.get('id', '')}",
        f"{tr('memory.item_category')}：{category_label}",
        f"{tr('memory.item_status')}：{status_label}",
        f"{tr('memory.item_source')}：{source_label}",
        f"{tr('memory.item_scope')}：{scope_label}",
        f"{tr('memory.item_created_at')}：{item.get('created_at', '')}",
        f"{tr('memory.item_updated_at')}：{item.get('updated_at', '')}",
    ]
    evidence = item.get("evidence")
    if isinstance(evidence, list) and evidence:
        lines.append(
            f"{tr('memory.item_evidence')}："
            + ", ".join(
                f"{value.get('turn_id', '')}:{value.get('role', '')}"
                for value in evidence
                if isinstance(value, dict)
            )
        )
    if episode_type:
        lines.append(f"{tr('memory.item_episode_type')}：{episode_type_label(episode_type, tr)}")
    explanation = str(item.get("explanation") or "").strip()
    related_active = str(item.get("related_active") or "").strip()
    current_relationship = str(item.get("current_relationship") or "").strip()
    pending_relationship = str(item.get("pending_relationship") or "").strip()
    if explanation:
        lines.extend(["", f"{tr('memory.item_explanation')}：", explanation])
    if current_relationship or pending_relationship:
        lines.extend(["", f"{tr('memory.item_relationship_diff')}："])
        if current_relationship:
            lines.extend([f"{tr('memory.item_current_relationship')}：", current_relationship])
        if pending_relationship:
            lines.extend([f"{tr('memory.item_pending_relationship')}：", pending_relationship])
    if related_active:
        lines.extend(["", f"{tr('memory.item_related_active')}：", related_active])
    lines.extend(["", f"{tr('memory.item_content')}：", content or tr("memory.empty")])
    return "\n".join(lines).strip()


def episode_type_label(episode_type: str, tr: TranslationFunction) -> str:
    key = {
        "shared_experience": "memory.episode_type.shared_experience",
        "milestone": "memory.episode_type.milestone",
        "open_loop": "memory.episode_type.open_loop",
    }.get(episode_type)
    return tr(key) if key else episode_type
