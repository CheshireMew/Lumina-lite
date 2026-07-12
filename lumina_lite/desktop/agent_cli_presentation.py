from __future__ import annotations

from lumina_lite.config.cli_catalog import get_cli_definition


def cli_display_name(cli_id: str) -> str:
    definition = get_cli_definition(cli_id)
    return definition.name if definition is not None else cli_id
