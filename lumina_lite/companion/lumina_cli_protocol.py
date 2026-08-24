from __future__ import annotations

from typing import Any

from lumina_lite.companion.task_brief import validate_task_brief_payload
from lumina_lite.contracts.lumina_cli import (
    LUMINA_CLI_RUNTIME_VERSION as LUMINA_CLI_RUNTIME_VERSION,
)

LUMINA_CLI_PROTOCOL_VERSION = "lumina.agent.v2"
LUMINA_CLI_RUNTIME_ID = "lumina-cli"


def task_brief_to_wire(value: dict[str, object]) -> dict[str, object]:
    brief = validate_task_brief_payload(value, allow_empty=False)
    raw_context = brief["relevant_context"]
    raw_constraints = brief["constraints"]
    raw_expected_outputs = brief["expected_outputs"]
    raw_missing_inputs = brief["missing_inputs"]
    assert isinstance(raw_context, list)
    assert isinstance(raw_constraints, list)
    assert isinstance(raw_expected_outputs, list)
    assert isinstance(raw_missing_inputs, list)
    return {
        "goal": brief["goal"],
        "instructions": brief["instructions"],
        "relevantContext": [
            {
                "source": str(item.get("source") or "context").strip(),
                "content": str(item.get("content") or "").strip(),
            }
            for item in raw_context
            if isinstance(item, dict)
            and str(item.get("content") or "").strip()
        ],
        "constraints": list(raw_constraints),
        "expectedOutputs": list(raw_expected_outputs),
        "missingInputs": list(raw_missing_inputs),
    }


def task_brief_from_wire(value: object) -> dict[str, object]:
    raw = value if isinstance(value, dict) else {}
    raw_context = raw.get("relevantContext")
    context = raw_context if isinstance(raw_context, list) else []
    return validate_task_brief_payload(
        {
            "goal": _text(raw.get("goal")),
            "instructions": _text(raw.get("instructions")),
            "relevant_context": [
                {
                    "source": _text(item.get("source")),
                    "content": _text(item.get("content")),
                }
                for item in context
                if isinstance(item, dict) and _text(item.get("content"))
            ],
            "constraints": _text_list(raw.get("constraints")),
            "expected_outputs": _text_list(raw.get("expectedOutputs")),
            "missing_inputs": _text_list(raw.get("missingInputs")),
        },
        allow_empty=False,
    )


def _text(value: Any) -> str:
    return str(value or "").strip()


def _text_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for item in value if (text := _text(item))]
