from __future__ import annotations

from dataclasses import asdict

from lumina_lite.companion.agent_account import AgentAccountStatus
from lumina_lite.config.cli_catalog import (
    CliDefinition,
    cli_definitions,
    cli_snapshot,
    permission_mode_options,
)


class CliCatalogService:
    """Caches slow CLI and account probes outside the Qt-facing bridge."""

    def __init__(self) -> None:
        self._snapshots: dict[str, dict[str, object]] = {}
        self._auth_snapshots: dict[str, dict[str, object]] = {}

    def snapshots(self) -> list[dict[str, object]]:
        return [
            dict(self._snapshots.get(item.cli_id) or _unprobed_snapshot(item))
            for item in cli_definitions()
        ]

    def account_auth(self, cli_id: str) -> dict[str, object]:
        return dict(
            self._auth_snapshots.get(cli_id)
            or {
                "cli_id": cli_id,
                "phase": "checking",
                "authenticated": False,
                "active": True,
                "verification_url": "",
                "user_code": "",
                "message": "",
                "error": "",
                "reason_code": "",
                "dedicated_home": "",
            }
        )

    def begin_probe(self, cli_id: str) -> None:
        for snapshot in self._snapshots.values():
            if not bool(snapshot.get("bundled")):
                snapshot["probing"] = True
                snapshot["probe_error"] = ""
        previous = self._auth_snapshots.get(cli_id, {})
        self._auth_snapshots[cli_id] = {
            "cli_id": cli_id,
            "phase": "checking",
            "authenticated": False,
            "active": True,
            "verification_url": "",
            "user_code": "",
            "message": "",
            "error": "",
            "reason_code": "",
            "dedicated_home": str(previous.get("dedicated_home") or ""),
        }

    @staticmethod
    def probe() -> dict[str, object]:
        return {
            "snapshots": [cli_snapshot(item) for item in cli_definitions()],
        }

    def apply_probe(self, result: dict[str, object]) -> None:
        snapshots = result.get("snapshots")
        if isinstance(snapshots, list):
            self._snapshots = {
                str(item.get("cli_id") or ""): dict(item)
                for item in snapshots
                if isinstance(item, dict) and str(item.get("cli_id") or "")
            }

    def apply_account_status(
        self,
        status: AgentAccountStatus,
    ) -> dict[str, object]:
        snapshot = status.to_dict()
        self._auth_snapshots[status.cli_id] = snapshot
        return dict(snapshot)


def _unprobed_snapshot(definition: CliDefinition) -> dict[str, object]:
    if definition.cli_id == "lumina_cli":
        return cli_snapshot(definition)
    data = asdict(definition)
    cli_id = str(data.get("cli_id") or "")
    permission_modes = data.get("permission_modes")
    data["auth_modes"] = list(data.get("auth_modes") or [])
    data["permission_modes"] = [
        str(item.get("mode") or "")
        for item in permission_modes
        if isinstance(item, dict)
    ] if isinstance(permission_modes, (list, tuple)) else []
    data["permission_options"] = permission_mode_options(cli_id)
    data["install_command"] = list(data.get("install_command") or [])
    bundled = bool(data.get("bundled"))
    data.update(
        {
            "installed": bundled,
            "resolved_path": str(data.get("executable") or "") if bundled else "",
            "version": "",
            "probe_error": "",
            "probing": not bundled,
            "install_available": bool(data["install_command"]),
        }
    )
    return data
