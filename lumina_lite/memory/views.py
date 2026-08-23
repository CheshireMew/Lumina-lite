from __future__ import annotations

from collections.abc import Iterable

from lumina_lite.memory.constants import MEMORY_ENTRY_SEPARATOR


def annotate_memory_items(
    items: list[dict[str, object]],
    *,
    active_relationships: list[dict[str, object]],
) -> list[dict[str, object]]:
    annotated: list[dict[str, object]] = []
    for item in items:
        next_item = dict(item)
        if item.get("status") == "invalid":
            next_item["explanation"] = (
                "该 Markdown 记忆的状态、时间或内容损坏，已隔离且不会进入对话上下文。"
            )
        if (
            item.get("category") == "relationship"
            and item.get("status") == "pending"
            and active_relationships
        ):
            next_item["explanation"] = pending_relationship_explanation()
            related = latest_memory_content(active_relationships)
            if related:
                next_item["related_active"] = f"当前已启用关系：{related}"
                next_item["current_relationship"] = related
            pending = truncate_memory_content(str(item.get("content") or ""))
            if pending:
                next_item["pending_relationship"] = pending
        annotated.append(next_item)
    return annotated


def task_memory_source_is_eligible(item: dict[str, object]) -> bool:
    source = str(item.get("source") or "")
    if source in {"manual", "control_window", "role_memory_intent"}:
        return True
    evidence = item.get("evidence")
    values = evidence if isinstance(evidence, list) else []
    return bool(values) and all(
        isinstance(value, dict) and value.get("role") == "user"
        for value in values
    )


def is_artifact_preference(content: str) -> bool:
    normalized = content.casefold()
    return any(
        marker in normalized
        for marker in (
            "产物",
            "输出",
            "文件",
            "文档",
            "代码",
            "格式",
            "命名",
            "目录",
            "扩展名",
            "编码",
            "测试",
            "artifact",
            "output",
            "file",
            "document",
            "code",
            "format",
            "naming",
            "encoding",
        )
    )


def is_task_instruction(content: str) -> bool:
    normalized = content.casefold()
    return is_artifact_preference(content) or any(
        marker in normalized
        for marker in (
            "工作区",
            "项目",
            "删除",
            "修改",
            "依赖",
            "构建",
            "打包",
            "命令",
            "路径",
            "权限",
            "只读",
            "workspace",
            "project",
            "delete",
            "modify",
            "dependency",
            "build",
            "package",
            "command",
            "path",
            "permission",
            "read-only",
        )
    )


def pending_relationship_explanation() -> str:
    return "这看起来会调整已有关系记忆；确认后才进入上下文，不确认就不会影响后续回应。"


def latest_memory_content(
    items: list[dict[str, object]],
    *,
    limit: int = 120,
) -> str:
    if not items:
        return ""
    return truncate_memory_content(
        str(items[-1].get("content") or ""),
        limit=limit,
    )


def truncate_memory_content(text: str, *, limit: int = 120) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def summarize_relationship_context(
    text: str,
    *,
    max_items: int = 6,
    max_chars: int = 700,
) -> str:
    items = _readable_memory_items(text)
    if not items:
        return ""
    grouped = _group_relationship_summary_items(items[-max_items:])
    lines: list[str] = []
    used = 0
    for title, group_items in grouped:
        if not group_items:
            continue
        section_lines = [f"{title}:"]
        section_lines.extend(
            item if item.startswith("- ") else f"- {item}"
            for item in group_items
        )
        for line in section_lines:
            if used and used + len(line) + 1 > max_chars:
                return "\n".join(lines).strip()
            if not used and len(line) > max_chars:
                line = line[: max_chars - 1].rstrip() + "…"
            lines.append(line)
            used += len(line) + 1
    return "\n".join(lines).strip()


def build_user_profile_view(
    *,
    facts: str,
    preferences: str,
    instructions: str,
) -> str:
    return _build_derived_view(
        (
            ("用户事实", facts),
            ("互动偏好", preferences),
            ("长期约定", instructions),
        )
    )


def _build_derived_view(sections: Iterable[tuple[str, str]]) -> str:
    blocks: list[str] = []
    for title, source in sections:
        items = _readable_memory_items(source)
        if not items:
            continue
        blocks.append("\n".join((f"{title}：", *(f"- {item}" for item in items))))
    return "\n\n".join(blocks)


def _group_relationship_summary_items(
    items: list[str],
) -> list[tuple[str, list[str]]]:
    grouped: dict[str, list[str]] = {
        "关系事实": [],
        "用户偏好": [],
        "相处约定": [],
        "共同目标": [],
    }
    for item in items:
        group = _relationship_summary_group(item)
        if item not in grouped[group]:
            grouped[group].append(item)
    return [(title, grouped[title]) for title in grouped]


def _relationship_summary_group(item: str) -> str:
    if _contains_any(item, _RELATIONSHIP_SUMMARY_GOAL_MARKERS):
        return "共同目标"
    if _contains_any(item, _RELATIONSHIP_SUMMARY_PREFERENCE_MARKERS):
        return "用户偏好"
    if _contains_any(item, _RELATIONSHIP_SUMMARY_AGREEMENT_MARKERS):
        return "相处约定"
    return "关系事实"


def _readable_memory_items(text: str) -> list[str]:
    items = [
        _normalize_memory_item(entry.splitlines())
        for entry in text.split(MEMORY_ENTRY_SEPARATOR)
        if entry.strip()
    ]
    return _dedupe_texts([item for item in items if item])


def _normalize_memory_item(lines: list[str]) -> str:
    return " ".join(line.strip() for line in lines if line.strip())


def _dedupe_texts(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        key = value.strip()
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(key)
    return result


def _contains_any(text: str, markers: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(marker in text or marker in lowered for marker in markers)


_RELATIONSHIP_SUMMARY_GOAL_MARKERS = (
    "共同目标",
    "产品北极星",
    "最终目标",
    "目标是",
    "方向是",
    "追求",
    "有记忆",
    "有温度",
    "虚拟伴侣",
)

_RELATIONSHIP_SUMMARY_PREFERENCE_MARKERS = (
    "用户偏好",
    "偏好",
    "喜欢",
    "不喜欢",
    "默认",
    "用中文",
    "直接",
)

_RELATIONSHIP_SUMMARY_AGREEMENT_MARKERS = (
    "相处约定",
    "相处反馈",
    "关系定位",
    "希望夜希",
    "我希望你",
    "你要",
    "长期伙伴",
    "陪伴",
    "不要",
    "先接住",
    "保持温和",
)
