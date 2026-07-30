from __future__ import annotations

import pytest

from lumina_lite.json_boundary import (
    JSON_DOCUMENT_MAX_DEPTH,
    JsonDocumentError,
    strict_json_loads,
)


def test_strict_json_loads_accepts_the_shared_depth_limit_and_string_punctuation() -> None:
    nested = "[" * JSON_DOCUMENT_MAX_DEPTH + "0" + "]" * JSON_DOCUMENT_MAX_DEPTH
    assert strict_json_loads(nested) is not None
    assert strict_json_loads(r'{"text":"[{\\\"still text\\\"}]"}') == {
        "text": '[{\\"still text\\"}]'
    }


@pytest.mark.parametrize(
    ("document", "reason_code"),
    [
        (
            "[" * (JSON_DOCUMENT_MAX_DEPTH + 1)
            + "0"
            + "]" * (JSON_DOCUMENT_MAX_DEPTH + 1),
            "nesting_too_deep",
        ),
        ('{"value":NaN}', "nonfinite_number"),
        ('{"value":Infinity}', "nonfinite_number"),
        ('{"value":1e9999}', "nonfinite_number"),
        ('{"value":1,"value":2}', "duplicate_key"),
        ("]", "invalid_json"),
        ('{"value":', "invalid_json"),
    ],
)
def test_strict_json_loads_rejects_ambiguous_or_unsafe_documents(
    document: str,
    reason_code: str,
) -> None:
    with pytest.raises(JsonDocumentError) as captured:
        strict_json_loads(document)

    assert captured.value.reason_code == reason_code


def test_strict_json_loads_requires_text_and_a_positive_integer_depth() -> None:
    with pytest.raises(TypeError):
        strict_json_loads(b"{}")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        strict_json_loads("{}", max_depth=0)
    with pytest.raises(ValueError):
        strict_json_loads("{}", max_depth=True)  # type: ignore[arg-type]


def test_role_evaluation_script_uses_the_shared_strict_model_json_boundary() -> None:
    from scripts.eval_role_cli_abc import _extract_turn_envelope_json

    ambiguous = (
        'prefix ```json {"speech":"first","speech":"second"} ``` suffix'
    )
    assert _extract_turn_envelope_json(ambiguous) == ambiguous
    assert _extract_turn_envelope_json(
        'prefix ```json {"speech":"only"} ``` suffix'
    ) == '{"speech": "only"}'


def test_video_probe_uses_the_shared_strict_process_json_boundary(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    from scripts import yexi_split_combined_motion_video as splitter

    monkeypatch.setattr(
        splitter,
        "run_process",
        lambda _args: (
            '{"streams":[{"width":1}],"streams":[{"width":2}]}'
        ),
    )

    with pytest.raises(RuntimeError, match="ffprobe returned invalid JSON"):
        splitter.probe_video(tmp_path / "combined.mov")
