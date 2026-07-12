from __future__ import annotations

import logging
import sys

from lumina_lite.desktop.app_shell import DesktopShell
from lumina_lite.diagnostics import configure_console_logging


def main() -> int:
    if "--agent-cli" in sys.argv:
        from lumina_lite.agent_cli import main as agent_cli_main

        return agent_cli_main()
    configure_console_logging()
    try:
        shell = DesktopShell()
    except Exception:
        logging.getLogger("lumina_lite.crash").exception("APPLICATION STARTUP FAILED")
        raise
    return shell.run()


if __name__ == "__main__":
    raise SystemExit(main())
