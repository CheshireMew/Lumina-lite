from __future__ import annotations

from lumina_lite.desktop.i18n import Translator


def memory_capture_status_text(payload: dict[str, object], tr: Translator) -> str:
    categories = payload.get("categories")
    if not isinstance(categories, list) or not categories:
        updates = payload.get("memory_updates")
        if isinstance(updates, list):
            categories = [item.get("category") for item in updates if isinstance(item, dict) and item.get("category")]
    labels: list[str] = []
    seen: set[str] = set()
    for category in categories if isinstance(categories, list) else []:
        key = str(category or "").strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        labels.append(tr.t(f"main.memory.{key}"))
    if not labels:
        memory_ids = payload.get("memory_ids")
        labels.append(str(len(memory_ids) if isinstance(memory_ids, list) and memory_ids else 1))
    updates = payload.get("memory_updates")
    has_pending = isinstance(updates, list) and any(
        isinstance(item, dict) and item.get("status") == "pending" for item in updates
    )
    key = "main.memory_pending" if has_pending else "main.memory_captured"
    return tr.t(key, items="、".join(labels))


def turn_state_detail_text(
    assessment: dict[str, object],
    context_pack: dict[str, object],
    tr: Translator,
    agent_decisions: list[dict[str, object]] | None = None,
) -> str:
    if not assessment and not context_pack and not agent_decisions:
        return tr.t("main.turn_state.empty")

    lines: list[str] = []
    if assessment:
        lines.append(tr.t("main.turn_state.assessment"))
        for key, label_key in (
            ("intent", "main.turn_state.intent"),
            ("emotion", "main.turn_state.emotion"),
            ("intimacy", "main.turn_state.intimacy"),
            ("response_style", "main.turn_state.response_style"),
            ("relationship_role", "main.turn_state.relationship_role"),
            ("relationship_stage", "main.turn_state.relationship_stage"),
        ):
            value = str(assessment.get(key) or "").strip()
            if value:
                lines.append(f"{tr.t(label_key)}: {value}")
        strategy = assessment.get("response_strategy")
        if isinstance(strategy, dict):
            priority_label = response_strategy_status_label(strategy, tr)
            if priority_label:
                lines.append(f"{tr.t('main.turn_state.strategy')}: {priority_label}")
            for key, label_key in (
                ("opening", "main.turn_state.opening"),
                ("depth", "main.turn_state.depth"),
                ("avoid", "main.turn_state.avoid"),
            ):
                value = str(strategy.get(key) or "").strip()
                if value:
                    lines.append(f"{tr.t(label_key)}: {value}")
        signals = assessment.get("signals")
        if isinstance(signals, dict):
            signal_parts = [f"{key}={value}" for key, value in signals.items() if value not in ("", None, False)]
            if signal_parts:
                lines.append(f"{tr.t('main.turn_state.signals')}: {', '.join(signal_parts)}")

    if context_pack:
        if lines:
            lines.append("")
        _append_context_pack_detail_lines(lines, context_pack, tr)

    if agent_decisions:
        if lines:
            lines.append("")
        _append_agent_decision_lines(lines, agent_decisions, tr)

    return "\n".join(lines).strip()


def _append_context_pack_detail_lines(
    lines: list[str],
    context_pack: dict[str, object],
    tr: Translator,
    *,
    title: str = "",
) -> None:
    lines.append(title or tr.t("main.turn_state.context"))
    for key, label_key in (
        ("phase", "main.turn_state.phase"),
        ("intent", "main.turn_state.intent"),
        ("emotion", "main.turn_state.emotion"),
        ("response_style", "main.turn_state.response_style"),
    ):
        value = str(context_pack.get(key) or "").strip()
        if value:
            lines.append(f"{tr.t(label_key)}: {value}")
    user_message_chars = context_pack.get("user_message_chars")
    if isinstance(user_message_chars, int):
        lines.append(tr.t("main.turn_state.user_message_chars", count=user_message_chars))
    section_lengths = context_pack.get("section_lengths")
    section_present = context_pack.get("section_present")
    if isinstance(section_lengths, dict):
        lines.append(tr.t("main.turn_state.sections"))
        for key in sorted(section_lengths):
            try:
                length = int(section_lengths[key])
            except (TypeError, ValueError):
                continue
            present = bool(section_present.get(key)) if isinstance(section_present, dict) else length > 0
            state = tr.t("main.turn_state.present") if present else tr.t("main.turn_state.absent")
            lines.append(
                tr.t(
                    "main.turn_state.section_line",
                    name=key,
                    state=state,
                    count=length,
                )
            )
    previews = context_pack.get("previews")
    if isinstance(previews, dict) and previews:
        lines.append(tr.t("main.turn_state.previews"))
        for key in sorted(previews):
            preview = str(previews.get(key) or "").strip()
            if preview:
                lines.append(f"- {key}: {preview}")


def _append_agent_decision_lines(
    lines: list[str],
    agent_decisions: list[dict[str, object]],
    tr: Translator,
) -> None:
    lines.append(tr.t("main.turn_state.agent_decisions"))
    for index, decision in enumerate(agent_decisions, start=1):
        if not isinstance(decision, dict):
            continue
        lines.append(tr.t("main.turn_state.agent_decision_item", index=index))
        for key, label_key in (
            ("source", "main.turn_state.agent_source"),
            ("mode", "main.turn_state.agent_mode"),
            ("goal", "main.turn_state.agent_goal"),
            ("reason", "main.turn_state.agent_reason"),
            ("failure_type", "main.turn_state.agent_failure"),
            ("raw_preview", "main.turn_state.agent_raw_preview"),
            ("reply_preview", "main.turn_state.agent_reply_preview"),
        ):
            value = str(decision.get(key) or "").strip()
            if value:
                lines.append(f"{tr.t(label_key)}: {value}")
        tools = decision.get("tools")
        if isinstance(tools, list) and tools:
            tool_text = ", ".join(str(tool) for tool in tools if str(tool).strip())
            if tool_text:
                lines.append(f"{tr.t('main.turn_state.agent_tools')}: {tool_text}")
        action_count = decision.get("action_count")
        if isinstance(action_count, int):
            lines.append(tr.t("main.turn_state.agent_action_count", count=action_count))


def turn_state_history_detail_text(
    history: list[dict[str, object]],
    tr: Translator,
    *,
    limit: int = 8,
) -> str:
    indexed_entries = [(index, normalized_turn_state_entry(entry)) for index, entry in enumerate(history, start=1)]
    indexed_entries = [(index, entry) for index, entry in indexed_entries if entry][-limit:]
    if not indexed_entries:
        return tr.t("main.turn_state.empty")

    blocks: list[str] = []
    for turn_number, entry in reversed(indexed_entries):
        header = tr.t("main.turn_state.history_item", index=turn_number)
        user_message = _turn_state_preview(str(entry.get("user_message") or ""))
        assistant_message = _turn_state_preview(str(entry.get("assistant_message") or ""))
        context_packs = entry.get("context_packs")
        normalized_context_packs = (
            [item for item in context_packs if isinstance(item, dict)] if isinstance(context_packs, list) else []
        )
        context_pack = normalized_context_packs[-1] if normalized_context_packs else {}
        agent_decisions = entry.get("agent_decisions")
        assessment = entry.get("assessment")
        lines = [header]
        if user_message:
            lines.append(f"{tr.t('main.turn_state.user_message')}: {user_message}")
        if assistant_message:
            lines.append(f"{tr.t('main.turn_state.assistant_message')}: {assistant_message}")
        if len(normalized_context_packs) > 1:
            detail = _turn_state_detail_with_context_history_text(
                assessment if isinstance(assessment, dict) else {},
                normalized_context_packs,
                agent_decisions if isinstance(agent_decisions, list) else [],
                tr,
            )
        else:
            detail = turn_state_detail_text(
                assessment if isinstance(assessment, dict) else {},
                context_pack if isinstance(context_pack, dict) else {},
                tr,
                agent_decisions if isinstance(agent_decisions, list) else [],
            )
        if detail and detail != tr.t("main.turn_state.empty"):
            lines.append(detail)
        blocks.append("\n".join(lines).strip())
    return "\n\n---\n\n".join(block for block in blocks if block).strip()


def _turn_state_detail_with_context_history_text(
    assessment: dict[str, object],
    context_packs: list[dict[str, object]],
    agent_decisions: list[dict[str, object]],
    tr: Translator,
) -> str:
    lines: list[str] = []
    assessment_text = turn_state_detail_text(assessment, {}, tr, [])
    if assessment_text and assessment_text != tr.t("main.turn_state.empty"):
        lines.extend(assessment_text.splitlines())
    for index, context_pack in enumerate(context_packs, start=1):
        if lines:
            lines.append("")
        _append_context_pack_detail_lines(
            lines,
            context_pack,
            tr,
            title=tr.t("main.turn_state.context_item", index=index),
        )
    if agent_decisions:
        if lines:
            lines.append("")
        _append_agent_decision_lines(lines, agent_decisions, tr)
    return "\n".join(lines).strip()


def normalized_turn_state_entry(entry: dict[str, object]) -> dict[str, object]:
    if not isinstance(entry, dict):
        return {}
    assessment = entry.get("assessment")
    context_packs = entry.get("context_packs")
    if not isinstance(context_packs, list):
        context_pack = entry.get("context_pack")
        context_packs = [context_pack] if isinstance(context_pack, dict) else []
    normalized_contexts = [dict(item) for item in context_packs if isinstance(item, dict)]
    normalized: dict[str, object] = {
        "assessment": dict(assessment) if isinstance(assessment, dict) else {},
        "context_packs": normalized_contexts,
    }
    agent_decisions = entry.get("agent_decisions")
    normalized_agent_decisions = (
        [dict(item) for item in agent_decisions if isinstance(item, dict)] if isinstance(agent_decisions, list) else []
    )
    if normalized_agent_decisions:
        normalized["agent_decisions"] = normalized_agent_decisions
    user_message = str(entry.get("user_message") or "").strip()
    assistant_message = str(entry.get("assistant_message") or "").strip()
    if user_message:
        normalized["user_message"] = user_message
    if assistant_message:
        normalized["assistant_message"] = assistant_message
    if (
        not normalized["assessment"]
        and not normalized_contexts
        and not normalized_agent_decisions
        and not user_message
        and not assistant_message
    ):
        return {}
    return normalized


def _turn_state_preview(text: str, limit: int = 90) -> str:
    value = " ".join(text.split())
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def memory_item_status_text(payload: dict[str, object], tr: Translator, action: str) -> str:
    memory_id = str(payload.get("memory_id") or "").strip()
    suffix = memory_id[-8:] if len(memory_id) > 8 else memory_id
    item = suffix or "1"
    keys = {
        "updated": "main.memory_updated",
        "archived": "main.memory_archived",
        "pending": "main.memory_pending_item",
        "confirmed": "main.memory_confirmed",
    }
    key = keys.get(action, "main.memory_updated")
    return tr.t(key, item=item)


def config_recovery_notice_text(payload: dict[str, object], tr: Translator) -> str:
    reason = str(payload.get("reason") or "").strip()
    source_path = str(payload.get("source_path") or "").strip()
    invalid_fields = payload.get("invalid_fields")
    section_text = ""
    if isinstance(invalid_fields, list):
        names = [str(item).strip() for item in invalid_fields if str(item).strip()]
        if names:
            section_text = tr.t("main.config_recovery.sections", sections=", ".join(names))
    reason_text = tr.t(
        {
            "damaged_toml": "main.config_recovery.reason.damaged_toml",
            "read_error": "main.config_recovery.reason.read_error",
            "invalid_root": "main.config_recovery.reason.invalid_root",
            "invalid_fields": "main.config_recovery.reason.invalid_fields",
        }.get(reason, "main.config_recovery.reason.unknown")
    )
    lines = [
        tr.t("main.config_recovery.title"),
        tr.t("main.config_recovery.detail", reason=reason_text),
    ]
    if source_path:
        lines.append(tr.t("main.config_recovery.path", path=source_path))
    if section_text:
        lines.append(section_text)
    return "\n".join(lines)


def agent_boundary_text(payload: dict[str, object], tr: Translator) -> str:
    if str(payload.get("source") or "") != "agent_boundary":
        return ""
    reason = str(payload.get("reason") or "")
    intent = str(payload.get("intent") or "chat")
    reason_key = {
        "ordinary_chat_not_sent_to_execution_cli": "main.agent_boundary.reason.ordinary_chat",
    }.get(reason, "main.agent_boundary.reason.unknown")
    return "\n".join(
        [
            tr.t("main.agent_boundary.title"),
            tr.t(reason_key, intent=intent),
        ]
    )


def setup_check_text(payload: dict[str, object], tr: Translator) -> str:
    missing: list[str] = []
    tools = payload.get("tools")
    if isinstance(tools, dict):
        for name, status in tools.items():
            if isinstance(status, dict) and bool(status.get("required", True)) and not status.get("available"):
                missing.append(str(name))
    chat_connection = payload.get("chat_connection")
    chat_connection_missing = (
        isinstance(chat_connection, dict)
        and bool(chat_connection.get("required", True))
        and not bool(chat_connection.get("configured"))
    )
    agent_connection = payload.get("agent_connection")
    agent_connection_missing = (
        isinstance(agent_connection, dict)
        and bool(agent_connection.get("required", True))
        and not bool(agent_connection.get("configured"))
    )
    workspace_missing = bool(payload.get("workspace_required")) and not bool(payload.get("workspace_exists", True))
    if not missing and not chat_connection_missing and not agent_connection_missing and not workspace_missing:
        return ""
    lines = [tr.t("main.setup_check.title")]
    if missing:
        lines.append(tr.t("main.setup_check.missing_tools", tools=", ".join(missing)))
    if chat_connection_missing:
        lines.append(tr.t("main.setup_check.chat_connection_missing"))
    if agent_connection_missing:
        lines.append(tr.t("main.setup_check.agent_connection_missing"))
    if workspace_missing:
        lines.append(tr.t("main.setup_check.workspace_missing"))
    lines.append(tr.t("main.setup_check.next_step"))
    return "\n".join(lines)


def agent_task_plan_text(payload: dict[str, object], tr: Translator) -> str:
    goal = str(payload.get("goal") or "").strip()
    lines = [tr.t("main.agent_plan.title", goal=goal or "Agent task")]
    steps = payload.get("steps")
    if not isinstance(steps, list) or not steps:
        lines.append(tr.t("main.agent_plan.empty"))
        return "\n".join(lines)
    for fallback_index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            continue
        try:
            index = int(step.get("index") or fallback_index)
        except (TypeError, ValueError):
            index = fallback_index
        summary = str(step.get("summary") or step.get("tool") or "").strip()
        if not summary:
            continue
        risk = str(step.get("risk") or "").strip()
        suffix = f" · {risk}" if risk and risk != "low" else ""
        lines.append(tr.t("main.agent_plan.step", index=index, summary=f"{summary}{suffix}"))
    if len(lines) == 1:
        lines.append(tr.t("main.agent_plan.empty"))
    return "\n".join(lines)


def agent_step_status_text(payload: dict[str, object], tr: Translator) -> str:
    summary = str(payload.get("summary") or payload.get("tool") or "").strip()
    return tr.t("main.agent_step.running", summary=summary or "Agent")


def agent_cli_permission_options(payload: dict[str, object]) -> list[tuple[str, str]]:
    labels = payload.get("options")
    raw_options = payload.get("options_raw")
    options: list[tuple[str, str]] = []
    if isinstance(labels, list):
        for index, label_item in enumerate(labels):
            label = str(label_item or "").strip()
            value = label
            if isinstance(raw_options, list) and index < len(raw_options):
                raw = raw_options[index]
                if isinstance(raw, dict):
                    value = str(raw.get("value") or raw.get("label") or label).strip()
                    label = str(raw.get("label") or label or value).strip()
                elif isinstance(raw, str):
                    value = raw.strip()
            if label and value:
                options.append((label, value))
    if options:
        return options
    return [("yes", "yes"), ("no", "no")]


def agent_capability_status_text(payload: dict[str, object], tr: Translator) -> str:
    engine = str(payload.get("engine") or "Agent CLI")
    command = str(payload.get("command") or "").strip()
    reason = str(payload.get("reason") or "unknown")
    reason_key = {
        "not_found": "main.agent_capability.reason.not_found",
        "invalid_command": "main.agent_capability.reason.invalid_command",
        "permission_denied": "main.agent_capability.reason.permission_denied",
        "timeout": "main.agent_capability.reason.timeout",
        "config_missing": "main.agent_capability.reason.config_missing",
        "dependency_missing": "main.agent_capability.reason.dependency_missing",
        "execution_error": "main.agent_capability.reason.execution_error",
        "command_failed": "main.agent_capability.reason.command_failed",
    }.get(reason, "main.agent_capability.reason.unknown")
    lines = [
        tr.t("main.agent_capability.title", engine=engine),
        tr.t(reason_key),
    ]
    if command:
        lines.append(tr.t("main.agent_capability.command", command=command))
    return "\n".join(lines)


def assistant_finished_status_text(payload: dict[str, object], tr: Translator) -> str:
    assessment = payload.get("assessment")
    if not isinstance(assessment, dict):
        return ""
    intent = str(assessment.get("intent") or "").strip()
    relationship_role = str(assessment.get("relationship_role") or "").strip()
    strategy = assessment.get("response_strategy")
    mode_key = {
        "emotional_support": "main.companion_mode.support",
        "planning": "main.companion_mode.planning",
        "agent_request": "main.companion_mode.agent",
    }.get(intent, "main.companion_mode.chat")
    mode = tr.t(mode_key)
    strategy_label = response_strategy_status_label(strategy, tr)
    if strategy_label:
        mode = tr.t("main.companion_state.with_strategy", mode=mode, strategy=strategy_label)
    if relationship_role == "long_term_companion":
        return tr.t("main.companion_state.long_term", mode=mode)
    return tr.t("main.companion_state.basic", mode=mode)


def turn_failure_text(payload: dict[str, object], tr: Translator) -> str:
    kind = str(payload.get("kind") or "unexpected")
    key = {
        "timeout": "main.turn_failed.timeout",
        "authentication": "main.turn_failed.authentication",
        "rate_limit": "main.turn_failed.rate_limit",
        "unavailable": "main.turn_failed.unavailable",
        "network": "main.turn_failed.network",
        "invalid_response": "main.turn_failed.invalid_response",
        "request": "main.turn_failed.request",
    }.get(kind, "main.turn_failed.unexpected")
    return tr.t(key)


def turn_failure_status_text(payload: dict[str, object], tr: Translator) -> str:
    kind = str(payload.get("kind") or "unexpected")
    key = {
        "timeout": "main.turn_failed.status.timeout",
        "authentication": "main.turn_failed.status.authentication",
        "rate_limit": "main.turn_failed.status.rate_limit",
        "unavailable": "main.turn_failed.status.unavailable",
        "network": "main.turn_failed.status.network",
    }.get(kind, "main.turn_failed.status.default")
    return tr.t(key)


def response_strategy_status_label(value: object, tr: Translator) -> str:
    if not isinstance(value, dict):
        return ""
    priority = str(value.get("priority") or "").strip()
    if not priority:
        return ""
    key = {
        "comfort_first": "main.response_strategy.comfort_first",
        "direct_but_warm": "main.response_strategy.direct_but_warm",
        "shared_progress": "main.response_strategy.shared_progress",
        "authorized_task_with_state": "main.response_strategy.authorized_task_with_state",
        "authorized_task": "main.response_strategy.authorized_task",
        "share_positive_state": "main.response_strategy.share_positive_state",
        "present_chat": "main.response_strategy.present_chat",
    }.get(priority, "")
    if not key:
        return priority
    return tr.t(key)
