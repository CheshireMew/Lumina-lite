from __future__ import annotations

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
        (tr("memory.profile"), snapshot.get("profile", "")),
        (tr("memory.relationship_card"), snapshot.get("relationship_card", "")),
        (tr("memory.relationship_summary"), snapshot.get("relationship_summary", "")),
        (tr("memory.relationship"), snapshot.get("relationship", "")),
        (tr("memory.preferences"), snapshot.get("preferences", "")),
        (tr("memory.instructions"), snapshot.get("instructions", "")),
        (tr("memory.session_resume_hint"), snapshot.get("session_resume_hint", "")),
        (tr("memory.recent_episodes"), snapshot.get("recent_episodes", "")),
        (tr("memory.episodes"), snapshot.get("episodes", "")),
    ]
    blocks = [
        f"## {title}\n\n{readable_text}"
        for title, text in sections
        if (readable_text := readable_memory_text(text))
    ]
    return "\n\n".join(blocks) if blocks else snapshot.get("context", "").strip() or tr("memory.empty")


def format_memory_item_label(
    item: dict[str, str],
    *,
    pending_index: int | None = None,
    tr: TranslationFunction | None = None,
) -> str:
    category = str(item.get("category") or "")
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


def format_memory_item_detail(item: dict[str, str] | None, tr: TranslationFunction) -> str:
    if not item:
        return tr("memory.empty")
    content = str(item.get("content") or "").strip()
    episode_type = str(item.get("episode_type") or "").strip()
    lines = [
        f"{tr('memory.item_id')}：{item.get('id', '')}",
        f"{tr('memory.item_category')}：{item.get('category', '')}",
        f"{tr('memory.item_status')}：{item.get('status', '')}",
        f"{tr('memory.item_source')}：{item.get('source', '')}",
    ]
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
        "common_experience": "memory.episode_type.common_experience",
    }.get(episode_type)
    return tr(key) if key else episode_type
