from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from lumina_lite.desktop.config_recovery import format_config_recovery_text
from lumina_lite.desktop.i18n import Translator


def turn_state_detail_text(
    role_turn: dict[str, object],
    context_pack: dict[str, object],
    tr: Translator,
    agent_decisions: list[dict[str, object]] | None = None,
) -> str:
    if not role_turn and not context_pack and not agent_decisions:
        return tr.t("main.turn_state.empty")

    lines: list[str] = []
    if role_turn:
        lines.append(tr.t("main.turn_state.role_turn"))
        for key, label_key in (
            ("route", "main.turn_state.route"),
            ("dialogue_act", "main.turn_state.dialogue_act"),
            ("user_need", "main.turn_state.user_need"),
            ("response_mode", "main.turn_state.response_mode"),
            ("affect", "main.turn_state.emotion"),
        ):
            value = str(role_turn.get(key) or "").strip()
            if value:
                lines.append(f"{tr.t(label_key)}: {value}")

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
        ("request_purpose", "main.turn_state.request_purpose"),
    ):
        value = str(context_pack.get(key) or "").strip()
        if value:
            lines.append(f"{tr.t(label_key)}: {value}")
    user_message_chars = context_pack.get("user_message_chars")
    if isinstance(user_message_chars, int):
        lines.append(tr.t("main.turn_state.user_message_chars", count=user_message_chars))
    token_estimate = context_pack.get("input_token_estimate")
    token_budget = context_pack.get("input_token_budget")
    if isinstance(token_estimate, int) and isinstance(token_budget, int):
        lines.append(
            tr.t(
                "main.turn_state.token_budget",
                estimate=token_estimate,
                budget=token_budget,
            )
        )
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
        role_turn = entry.get("role_turn")
        lines = [header]
        if user_message:
            lines.append(f"{tr.t('main.turn_state.user_message')}: {user_message}")
        if assistant_message:
            lines.append(f"{tr.t('main.turn_state.assistant_message')}: {assistant_message}")
        if len(normalized_context_packs) > 1:
            detail = _turn_state_detail_with_context_history_text(
                role_turn if isinstance(role_turn, dict) else {},
                normalized_context_packs,
                agent_decisions if isinstance(agent_decisions, list) else [],
                tr,
            )
        else:
            detail = turn_state_detail_text(
                role_turn if isinstance(role_turn, dict) else {},
                context_pack if isinstance(context_pack, dict) else {},
                tr,
                agent_decisions if isinstance(agent_decisions, list) else [],
            )
        if detail and detail != tr.t("main.turn_state.empty"):
            lines.append(detail)
        blocks.append("\n".join(lines).strip())
    return "\n\n---\n\n".join(block for block in blocks if block).strip()


def _turn_state_detail_with_context_history_text(
    role_turn: dict[str, object],
    context_packs: list[dict[str, object]],
    agent_decisions: list[dict[str, object]],
    tr: Translator,
) -> str:
    lines: list[str] = []
    role_turn_text = turn_state_detail_text(role_turn, {}, tr, [])
    if role_turn_text and role_turn_text != tr.t("main.turn_state.empty"):
        lines.extend(role_turn_text.splitlines())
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
    role_turn = entry.get("role_turn")
    context_packs = entry.get("context_packs")
    if not isinstance(context_packs, list):
        context_pack = entry.get("context_pack")
        context_packs = [context_pack] if isinstance(context_pack, dict) else []
    normalized_contexts = [dict(item) for item in context_packs if isinstance(item, dict)]
    normalized: dict[str, object] = {
        "role_turn": dict(role_turn) if isinstance(role_turn, dict) else {},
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
        not normalized["role_turn"]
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
    names = (
        [str(item).strip() for item in invalid_fields if str(item).strip()]
        if isinstance(invalid_fields, list)
        else []
    )
    return format_config_recovery_text(
        reason=reason,
        source_path=source_path,
        invalid_fields=names,
        tr=tr,
        include_title=True,
    )


def setup_check_text(payload: dict[str, object], tr: Translator) -> str:
    missing: list[str] = []
    tools = payload.get("tools")
    if isinstance(tools, dict):
        for name, status in tools.items():
            if isinstance(status, dict) and bool(status.get("required", True)) and not status.get("available"):
                missing.append(str(name))
    chat_provider = payload.get("chat_provider")
    chat_provider_missing = (
        isinstance(chat_provider, dict)
        and bool(chat_provider.get("required", True))
        and not bool(chat_provider.get("configured"))
    )
    execution = payload.get("execution")
    execution_missing = (
        isinstance(execution, dict)
        and bool(execution.get("required", False))
        and not bool(execution.get("configured"))
    )
    workspace_missing = bool(payload.get("workspace_required")) and not bool(payload.get("workspace_exists", True))
    if not missing and not chat_provider_missing and not execution_missing and not workspace_missing:
        return ""
    lines = [tr.t("main.setup_check.title")]
    if missing:
        lines.append(tr.t("main.setup_check.missing_tools", tools=", ".join(missing)))
    if chat_provider_missing:
        lines.append(tr.t("main.setup_check.chat_connection_missing"))
    if execution_missing:
        lines.append(tr.t("main.setup_check.agent_connection_missing"))
    if workspace_missing:
        lines.append(tr.t("main.setup_check.workspace_missing"))
    if chat_provider_missing:
        lines.append(tr.t("main.setup_check.next_step.connections"))
    if missing or execution_missing or workspace_missing:
        lines.append(tr.t("main.setup_check.next_step.agent"))
    return "\n".join(lines)


def agent_task_detail_text(payload: dict[str, object], tr: Translator) -> str:
    none = tr.t("main.agent_task.details_none")
    raw_status = str(payload.get("status") or "")
    status_label = str(payload.get("status_label") or "")
    if not status_label and raw_status in {"pending", "running", "completed", "failed"}:
        status_label = tr.t(f"main.agent_task.plan_step.{raw_status}")
    raw_cli_id = str(payload.get("cli_id") or "")
    cli_label = {
        "lumina_cli": "Lumina CLI",
        "claude_code": "Claude Code",
        "codex_cli": "Codex CLI",
        "grok_build": "Grok Build",
    }.get(raw_cli_id, raw_cli_id or none)
    raw_permission_mode = str(payload.get("permission_mode") or "")
    permission_label = (
        tr.t(f"main.agent_task.permission_mode.{raw_permission_mode}")
        if raw_permission_mode in {"plan", "accept_edits", "auto"}
        else none
    )
    lines = [
        str(payload.get("goal") or tr.t("main.agent_task.title")),
        " · ".join(
            value
            for value in (
                status_label,
                str(payload.get("stage_label") or ""),
                str(payload.get("elapsed_text") or ""),
            )
            if value
        ),
        "",
        tr.t("main.agent_task.details_permissions"),
        tr.t(
            "main.agent_task.details_workspace",
            value=str(payload.get("workspace_root") or none),
        ),
        tr.t(
            "main.agent_task.details_cli",
            value=cli_label,
        ),
        tr.t(
            "main.agent_task.details_permission_mode",
            value=permission_label,
        ),
    ]

    raw_plan = payload.get("plan")
    plan = raw_plan if isinstance(raw_plan, dict) else {}
    lines.extend(
        (
            "",
            tr.t(
                "main.agent_task.details_plan",
                revision=str(plan.get("revision") or 1),
            ),
        )
    )
    raw_steps = plan.get("steps")
    steps = raw_steps if isinstance(raw_steps, list) else []
    if not steps:
        lines.append(none)
    for fallback_index, raw_step in enumerate(steps, start=1):
        if not isinstance(raw_step, dict):
            continue
        status = str(raw_step.get("status") or "pending")
        status_label = tr.t(f"main.agent_task.plan_step.{status}")
        summary = str(raw_step.get("summary") or "").strip()
        lines.append(
            f"{raw_step.get('index') or fallback_index}. [{status_label}] {summary}"
        )
        detail = str(raw_step.get("detail") or "").strip()
        if detail:
            lines.append(f"   {detail}")

    _append_receipt_section(
        lines,
        title=tr.t("main.agent_task.details_verification"),
        raw_items=payload.get("verification"),
        none=none,
        formatter=lambda item: " · ".join(
            value
            for value in (
                str(item.get("status") or ""),
                str(item.get("kind") or ""),
                str(item.get("summary") or ""),
                str(item.get("path") or ""),
            )
            if value
        ),
    )
    _append_receipt_section(
        lines,
        title=tr.t("main.agent_task.details_sources"),
        raw_items=payload.get("sources"),
        none=none,
        formatter=lambda item: " · ".join(
            value
            for value in (
                str(item.get("label") or item.get("kind") or ""),
                str(item.get("reference") or ""),
                str(item.get("excerpt") or ""),
            )
            if value
        ),
    )
    _append_receipt_section(
        lines,
        title=tr.t("main.agent_task.details_artifacts"),
        raw_items=payload.get("artifacts"),
        none=none,
        formatter=lambda item: " · ".join(
            value
            for value in (
                str(item.get("change") or ""),
                str(item.get("relative_path") or item.get("path") or ""),
            )
            if value
        ),
    )
    return "\n".join(lines).strip()


def agent_task_workbench(
    payload: dict[str, object],
    tr: Translator,
) -> dict[str, object]:
    """Build a structured workbench without inventing task evidence."""

    raw_workspace_root = str(payload.get("workspace_root") or "").strip()
    workspace_root = Path(raw_workspace_root).expanduser()
    raw_artifacts = payload.get("artifacts")
    artifacts: list[dict[str, object]] = []
    for raw in raw_artifacts if isinstance(raw_artifacts, list) else []:
        if not isinstance(raw, dict):
            continue
        relative = str(raw.get("relative_path") or raw.get("path") or "").strip()
        absolute = ""
        exists = False
        if relative and raw_workspace_root:
            root = workspace_root.resolve()
            candidate: Path | None = (root / relative).resolve()
            try:
                candidate.relative_to(root)
            except ValueError:
                candidate = None
            if candidate is not None:
                absolute = str(candidate)
                exists = candidate.exists()
        change = str(raw.get("change") or "modified")
        change_key = (
            change if change in {"created", "modified", "deleted"} else "modified"
        )
        artifacts.append(
            {
                **dict(raw),
                "relative_path": relative,
                "absolute_path": absolute,
                "exists_now": exists,
                "can_open": bool(absolute and exists),
                "can_reveal": bool(
                    absolute and (exists or Path(absolute).parent.is_dir())
                ),
                "change_label": tr.t(
                    f"main.agent_task.artifact.{change_key}"
                ),
            }
        )
    raw_verification = payload.get("verification")
    verification: list[dict[str, object]] = []
    for raw in raw_verification if isinstance(raw_verification, list) else []:
        if not isinstance(raw, dict):
            continue
        status_value = str(raw.get("status") or "").strip().lower()
        passed = status_value in {
            "ok",
            "passed",
            "success",
            "completed",
            "verified",
        }
        verification.append({**dict(raw), "passed": passed})
    raw_plan = payload.get("plan")
    plan = raw_plan if isinstance(raw_plan, dict) else {}
    raw_steps = plan.get("steps")
    steps = (
        [dict(item) for item in raw_steps if isinstance(item, dict)]
        if isinstance(raw_steps, list)
        else []
    )
    status_value = str(payload.get("status") or "")
    return {
        "task_id": str(payload.get("task_id") or ""),
        "goal": str(payload.get("goal") or tr.t("main.agent_task.title")),
        "status": status_value,
        "status_label": str(payload.get("status_label") or status_value),
        "stage_label": str(payload.get("stage_label") or ""),
        "workspace_root": str(payload.get("workspace_root") or ""),
        "steps": steps,
        "artifacts": artifacts,
        "verification": verification,
        "artifact_count": len(artifacts),
        "failed_check_count": sum(
            1 for item in verification if not bool(item["passed"])
        ),
        "can_cancel": status_value
        in {
            "queued",
            "running",
            "waiting_approval",
            "waiting_client",
            "canceling",
        },
        "can_retry": status_value in {"interrupted", "failed", "blocked"},
        "result_summary": str(
            payload.get("result_summary")
            or payload.get("display_summary")
            or payload.get("detail")
            or ""
        ),
        "error": str(payload.get("error") or ""),
    }


def _append_receipt_section(
    lines: list[str],
    *,
    title: str,
    raw_items: object,
    none: str,
    formatter: Callable[[dict[str, object]], str],
) -> None:
    lines.extend(("", title))
    items = raw_items if isinstance(raw_items, list) else []
    appended = False
    for raw_item in items:
        if not isinstance(raw_item, dict):
            continue
        text = formatter(raw_item)
        if text:
            lines.append(f"- {text}")
            appended = True
    if not appended:
        lines.append(none)


def agent_permission_prompt(
    payload: dict[str, object],
    tr: Translator,
) -> dict[str, object]:
    raw_engine = str(payload.get("engine") or "Agent CLI").strip()
    engine = {
        "lumina_cli": "Lumina CLI",
        "claude_code": "Claude Code",
        "codex_cli": "Codex CLI",
        "grok_build": "Grok Build",
    }.get(raw_engine, raw_engine)
    tool = str(payload.get("tool") or "").strip()
    normalized_tool = tool.lower().replace("_", "").replace("-", "")
    if normalized_tool in {
        "bash",
        "commandexecution",
        "powershell",
        "runcommand",
        "shell",
        "terminal",
    }:
        question_key = "main.agent_permission.question.command"
    elif normalized_tool in {
        "delete",
        "deletepath",
        "edit",
        "filechange",
        "move",
        "movepath",
        "patch",
        "write",
        "writetext",
    }:
        question_key = "main.agent_permission.question.file_change"
    elif normalized_tool in {
        "fetch",
        "glob",
        "grep",
        "read",
        "readfile",
        "search",
    }:
        question_key = "main.agent_permission.question.read"
    elif normalized_tool in {"permission", "permissions"} or str(
        payload.get("protocol") or ""
    ).strip() == "codex_permissions_json_rpc":
        question_key = "main.agent_permission.question.permissions"
    elif tool:
        question_key = "main.agent_permission.question.tool"
    else:
        question_key = "main.agent_permission.default_question"

    if question_key == "main.agent_permission.default_question":
        message = tr.t(question_key)
    else:
        message = tr.t(question_key, engine=engine, tool=tool or "tool")

    detail_parts: list[str] = []
    action_detail = str(payload.get("detail") or "").strip()
    if action_detail:
        detail_parts.append(action_detail)
    raw_prompt = str(payload.get("text") or "").strip()
    if raw_prompt:
        detail_parts.append(
            tr.t("main.agent_permission.cli_prompt", text=raw_prompt)
        )
    return {
        "task_id": str(payload.get("task_id") or ""),
        "question_id": str(payload.get("question_id") or ""),
        "title": tr.t("main.agent_permission.title"),
        "message": message,
        "engine": engine,
        "detail": "\n".join(detail_parts),
        "workspace_root": str(payload.get("workspace_root") or ""),
        "options": [
            {"label": label, "value": value}
            for label, value in agent_cli_permission_options(payload, tr)
        ],
    }


def agent_cli_permission_options(
    payload: dict[str, object],
    tr: Translator,
) -> list[tuple[str, str]]:
    del payload
    return [
        (tr.t("main.agent_permission.allow_once"), "yes"),
        (tr.t("main.agent_permission.deny"), "no"),
    ]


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


def runtime_error_text(payload: dict[str, object], tr: Translator) -> str:
    kind = str(payload.get("kind") or "").strip()
    known_kinds = {
        "agent_task_storage_corrupt",
        "agent_result_presentation",
        "agent_task_persistence",
        "conversation_curation_state_corrupt",
    }
    key = kind if kind in known_kinds else "default"
    return tr.t(f"main.runtime_error.{key}")
