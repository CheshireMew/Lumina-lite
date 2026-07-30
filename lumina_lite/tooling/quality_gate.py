from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

QUALITY_STEPS = ("compile", "ruff", "mypy")
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_STEP_ARGUMENTS: dict[str, tuple[str, ...]] = {
    "compile": (
        "-m",
        "compileall",
        "-q",
        "lumina_lite",
        "scripts",
        "tests",
    ),
    "ruff": (
        "-m",
        "ruff",
        "check",
        "lumina_lite",
        "scripts",
        "tests",
    ),
    "mypy": ("-m", "mypy", "lumina_lite"),
}


def quality_step_command(
    step: str,
    *,
    python_executable: str | Path | None = None,
) -> list[str]:
    normalized = str(step or "").strip().lower()
    try:
        arguments = _STEP_ARGUMENTS[normalized]
    except KeyError as exc:
        raise ValueError(f"unknown_quality_step:{normalized}") from exc
    return [str(python_executable or sys.executable), *arguments]


def run_quality_gate(steps: Sequence[str] = QUALITY_STEPS) -> int:
    for step in steps:
        command = quality_step_command(step)
        print(f"[quality] {step}", flush=True)
        result = subprocess.run(
            command,
            cwd=_PROJECT_ROOT,
            check=False,
        )
        if result.returncode != 0:
            return result.returncode
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the canonical Lumina Lite static quality gate.",
    )
    parser.add_argument(
        "steps",
        nargs="*",
        metavar="STEP",
        help="Optional subset: compile, ruff, mypy",
    )
    arguments = parser.parse_args(argv)
    steps = arguments.steps or QUALITY_STEPS
    unknown_steps = [step for step in steps if step not in QUALITY_STEPS]
    if unknown_steps:
        parser.error("unknown quality step: " + ", ".join(unknown_steps))
    return run_quality_gate(steps)


if __name__ == "__main__":
    raise SystemExit(main())
