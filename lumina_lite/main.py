from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from lumina_lite.diagnostics import configure_console_logging


def main() -> int:
    if "--agent-cli" in sys.argv:
        from lumina_lite.agent_cli import main as agent_cli_main

        return agent_cli_main()
    _configure_qt_environment()
    from lumina_lite.desktop.app_shell import DesktopShell

    configure_console_logging()
    try:
        shell = DesktopShell()
    except Exception:
        logging.getLogger("lumina_lite.crash").exception("APPLICATION STARTUP FAILED")
        raise
    return shell.run()


def _configure_qt_environment() -> None:
    if os.name != "nt" or os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
        return
    windows_fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    if windows_fonts.is_dir():
        os.environ.setdefault("QT_QPA_FONTDIR", str(windows_fonts))


if __name__ == "__main__":
    raise SystemExit(main())
