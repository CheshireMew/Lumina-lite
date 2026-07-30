from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AgentAccountStatus:
    """Observable state for a Lumina-owned external CLI account session."""

    cli_id: str
    phase: str
    authenticated: bool = False
    active: bool = False
    verification_url: str = ""
    user_code: str = ""
    message: str = ""
    error: str = ""
    reason_code: str = ""
    dedicated_home: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "cli_id": self.cli_id,
            "phase": self.phase,
            "authenticated": self.authenticated,
            "active": self.active,
            "verification_url": self.verification_url,
            "user_code": self.user_code,
            "message": self.message,
            "error": self.error,
            "reason_code": self.reason_code,
            "dedicated_home": self.dedicated_home,
        }
