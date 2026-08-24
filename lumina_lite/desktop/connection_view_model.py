from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy


class ConnectionViewModel:
    """Authoritative connection catalog and unsaved routing selection state."""

    def __init__(
        self,
        *,
        snapshot: Callable[[], dict[str, object]],
        translate: Callable[[str], str],
    ) -> None:
        self._snapshot = snapshot
        self._translate = translate
        self._state: dict[str, object] = {}
        self.reload(preserve_draft=False)

    @property
    def state(self) -> dict[str, object]:
        return deepcopy(self._state)

    def reload(self, *, preserve_draft: bool = True) -> dict[str, object]:
        previous = self._state if preserve_draft else {}
        self._state = build_connection_view_state(
            self._snapshot(),
            translate=self._translate,
            chat_profile_id=str(previous.get("chatProfileId") or ""),
            cli_id=str(previous.get("cliId") or ""),
            auth_mode=str(previous.get("authMode") or ""),
            execution_profile_id=str(previous.get("executionProfileId") or ""),
        )
        return self.state

    def update_routing(self, values: dict[str, object]) -> dict[str, object]:
        current = self._state
        self._state = build_connection_view_state(
            self._snapshot(),
            translate=self._translate,
            chat_profile_id=str(
                values.get("chat_profile_id", current.get("chatProfileId") or "")
            ),
            cli_id=str(values.get("cli_id", current.get("cliId") or "")),
            auth_mode=str(values.get("auth_mode", current.get("authMode") or "")),
            execution_profile_id=str(
                values.get(
                    "execution_profile_id",
                    current.get("executionProfileId") or "",
                )
            ),
        )
        return self.state

    def routing_patch(self) -> dict[str, object]:
        state = self._state
        auth_mode = str(state.get("authMode") or "")
        return {
            "agent": {
                "cli_id": str(state.get("cliId") or ""),
                "auth_mode": auth_mode,
                "permission_mode": str(state.get("permissionMode") or "plan"),
            },
            "ai": {
                "chat_profile_id": str(state.get("chatProfileId") or ""),
                "execution_profile_id": (
                    str(state.get("executionProfileId") or "")
                    if auth_mode == "api"
                    else ""
                ),
            },
        }


def build_connection_view_state(
    snapshot: dict[str, object],
    *,
    translate: Callable[[str], str],
    chat_profile_id: str = "",
    cli_id: str = "",
    auth_mode: str = "",
    execution_profile_id: str = "",
) -> dict[str, object]:
    profiles = _dict_items(snapshot.get("profiles"))
    definitions = _dict_items(snapshot.get("definitions"))
    clis = _dict_items(snapshot.get("clis"))
    selected_cli_id = cli_id.strip() or str(snapshot.get("cliId") or "lumina_cli")
    selected_cli = next(
        (item for item in clis if str(item.get("cli_id") or "") == selected_cli_id),
        {
            "cli_id": selected_cli_id,
            "name": translate("connections.execution_cli"),
            "installed": False,
            "probing": True,
            "install_available": False,
            "resolved_path": "",
            "auth_modes": [],
            "permission_modes": ["plan"],
        },
    )
    chat_choices: list[dict[str, object]] = [
        {"label": translate("connections.not_selected"), "value": ""}
    ]
    chat_choices.extend(
        {"label": str(item.get("name") or ""), "value": str(item.get("profile_id") or "")}
        for item in definitions
        if item.get("provider_id") == "echo"
    )
    chat_choices.extend(
        {"label": str(item.get("name") or ""), "value": str(item.get("profile_id") or "")}
        for item in profiles
        if bool(item.get("chat_supported"))
    )
    chat_values = [str(item["value"]) for item in chat_choices]
    requested_chat = chat_profile_id.strip() or str(snapshot.get("chatProfileId") or "")
    selected_chat = requested_chat if requested_chat in chat_values else ""
    cli_choices = [
        {
            "label": str(item.get("name") or ""),
            "value": str(item.get("cli_id") or ""),
            "installed": bool(item.get("installed")),
        }
        for item in clis
    ]
    raw_auth_modes = selected_cli.get("auth_modes")
    auth_modes = raw_auth_modes if isinstance(raw_auth_modes, list) else []
    auth_choices = [
        {
            "label": translate(
                "connections.auth.account" if mode == "account" else "connections.auth.api"
            ),
            "value": str(mode),
        }
        for mode in auth_modes
    ]
    requested_auth = auth_mode.strip() or str(snapshot.get("authMode") or "api")
    auth_values = [str(item["value"]) for item in auth_choices]
    selected_auth = (
        requested_auth
        if requested_auth in auth_values
        else (auth_values[0] if auth_values else "")
    )
    execution_choices: list[dict[str, object]] = [
        {"label": translate("connections.not_selected"), "value": ""}
    ]
    execution_choices.extend(
        {"label": str(item.get("name") or ""), "value": str(item.get("profile_id") or "")}
        for item in profiles
        if selected_cli_id in _text_items(item.get("supported_cli_ids"))
    )
    requested_execution = execution_profile_id.strip() or str(
        snapshot.get("executionProfileId") or ""
    )
    execution_values = [str(item["value"]) for item in execution_choices]
    selected_execution = requested_execution if requested_execution in execution_values else ""
    raw_permissions = selected_cli.get("permission_modes")
    permission_modes = _text_items(raw_permissions) or ["plan"]
    configured_permission = str(snapshot.get("permissionMode") or "plan")
    selected_permission = (
        configured_permission
        if configured_permission in permission_modes
        else permission_modes[0]
    )
    raw_items = snapshot.get("connectionItems")
    connection_items = list(raw_items) if isinstance(raw_items, list) else []
    return {
        "snapshot": snapshot,
        "items": connection_items,
        "chatChoices": chat_choices,
        "cliChoices": cli_choices,
        "authChoices": auth_choices,
        "executionChoices": execution_choices,
        "chatProfileId": selected_chat,
        "cliId": selected_cli_id,
        "authMode": selected_auth,
        "executionProfileId": selected_execution,
        "permissionMode": selected_permission,
        "selectedCli": dict(selected_cli),
    }


def validate_provider_profile(
    profile: dict[str, object],
    *,
    numeric_boundary: Callable[[str], tuple[int, int]],
    required_name_message: str,
    range_message: Callable[[str, int, int], str],
) -> dict[str, str]:
    errors: dict[str, str] = {}
    if not str(profile.get("name") or "").strip():
        errors["profileName"] = required_name_message
    for error_key, field, label in (
        ("contextTokens", "context_window_tokens", "context_window_tokens"),
        ("outputTokens", "max_output_tokens", "max_output_tokens"),
    ):
        minimum, maximum = numeric_boundary(field)
        raw = profile.get(field)
        try:
            value = int(str(raw))
        except (TypeError, ValueError):
            value = minimum - 1
        if isinstance(raw, bool) or value < minimum or value > maximum:
            errors[error_key] = range_message(label, minimum, maximum)
    return errors


def _dict_items(value: object) -> list[dict[str, object]]:
    return [dict(item) for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text_items(value: object) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else []
