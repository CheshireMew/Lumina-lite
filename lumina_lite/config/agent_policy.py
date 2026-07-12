from __future__ import annotations


def effective_permission_mode(cli_id: str, requested: str) -> str:
    del cli_id
    normalized = str(requested or "").strip().lower().replace("-", "_")
    if normalized in {"auto", "automatic", "full_auto", "workspace_auto"}:
        return "auto"
    return "accept_edits" if normalized == "accept_edits" else "plan"
