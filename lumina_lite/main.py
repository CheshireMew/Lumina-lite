from __future__ import annotations

import sys

from lumina_lite.desktop.app_shell import DesktopShell


def main() -> int:
    shell = DesktopShell()
    return shell.run()


if __name__ == "__main__":
    raise SystemExit(main())
