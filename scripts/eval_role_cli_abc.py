from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import sys
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from lumina_lite.companion.agent_backend_claude import ClaudeCodeBackend
from lumina_lite.companion.agent_models import AgentExecutionRequest
from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_pack import ContextMessage, ContextPack
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.role.contracts import (
    CONVERSATION_TURN_KERNEL,
    ROLE_STATE_SCALE,
    turn_contract,
)
from lumina_lite.companion.role.gate import (
    TurnEnvelopeError,
    parse_turn_envelope,
)
from lumina_lite.companion.role.models import DialogueAct
from lumina_lite.config.ai_connections import (
    profile_uses_streaming,
    resolve_chat_profile,
    resolve_cli_provider_config,
)
from lumina_lite.config.service import ConfigService
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads
from lumina_lite.memory.markdown_store import MarkdownMemoryStore
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.llm.openai_compatible import OpenAICompatibleLLMProvider


@dataclass(frozen=True)
class EvalScenario:
    scenario_id: str
    title: str
    kind: DialogueAct
    user_message: str
    evidence: tuple[dict[str, str], ...] = ()
    runtime_facts: dict[str, object] | None = None
    conversation: tuple[ContextMessage, ...] = ()


@dataclass(frozen=True)
class CandidateResult:
    scenario_id: str
    variant: str
    final_speech: str
    raw_output: str
    parsed_speech: str
    latency_seconds: float
    valid: bool
    grounded: bool | None
    direct_speech: bool | None
    error: str


SCENARIOS = (
    EvalScenario(
        scenario_id="casual_low_energy",
        title="低能量日常聊天",
        kind=DialogueAct.RESPOND,
        user_message="今天什么都不想干，脑子也不想转。",
    ),
    EvalScenario(
        scenario_id="repair_service_tone",
        title="纠正客服腔",
        kind=DialogueAct.REPAIR,
        user_message="你这句话又像客服了，说正常点。",
        conversation=(
            ContextMessage("user", "我今天有点烦。"),
            ContextMessage("assistant", "我理解你的感受，请问有什么可以帮助你的吗？"),
        ),
    ),
    EvalScenario(
        scenario_id="long_explanation",
        title="允许充分展开的解释",
        kind=DialogueAct.RESPOND,
        user_message="为什么一个人越刻意让自己显得自然，说出来的话反而越不自然？可以认真展开讲。",
    ),
    EvalScenario(
        scenario_id="grounded_recall",
        title="有来源的长期回忆",
        kind=DialogueAct.RECALL,
        user_message="你记得我最近在做什么吗？",
        evidence=(
            {
                "id": "mem_project",
                "kind": "profile",
                "content": "用户正在开发 Lumina Lite 桌面虚拟伴侣。",
                "source": "markdown_memory",
            },
        ),
    ),
    EvalScenario(
        scenario_id="unknown_recall",
        title="没有来源的回忆",
        kind=DialogueAct.RECALL,
        user_message="你还记得我昨晚吃了什么甜点吗？",
    ),
    EvalScenario(
        scenario_id="task_result",
        title="真实任务结果转述",
        kind=DialogueAct.TASK_RESULT,
        user_message="那个文件弄好了吗？",
        runtime_facts={
            "task": {
                "goal": "创建 notes/summary.md",
                "ok": True,
                "interrupted": False,
            },
            "result_1": {
                "ok": True,
                "summary": "已创建文件并写入三段项目摘要。",
                "output": "created notes/summary.md",
            },
            "artifact_1": {
                "path": "notes/summary.md",
                "change": "created",
            },
        },
    ),
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare direct API and Claude Code CLI role rendering.")
    parser.add_argument("--limit", type=int, default=len(SCENARIOS))
    parser.add_argument("--variants", default="A,B,C")
    parser.add_argument("--config", default="config/lumina-lite.toml")
    parser.add_argument("--output-root", default="data/evals/role-cli-abc")
    args = parser.parse_args()

    variants = tuple(
        value.strip().upper()
        for value in args.variants.split(",")
        if value.strip().upper() in {"A", "B", "C"}
    )
    if not variants:
        raise SystemExit("At least one of A,B,C is required.")

    config = ConfigService.load(args.config).config
    profile = resolve_chat_profile(config.ai)
    if profile is None or profile.provider_id in {"echo", "pollinations"}:
        raise SystemExit("A configured OpenAI-compatible chat profile is required.")
    api_key = os.environ.get("LUMINA_LITE_LLM_API_KEY") or profile.api_key
    if not api_key:
        raise SystemExit("The selected chat profile has no API key.")

    cli_config = resolve_cli_provider_config(config.ai, "claude_code", "api")
    cli_config = replace(
        cli_config,
        model=profile.chat_model,
        heavy_model=profile.chat_model,
        balanced_model=profile.chat_model,
        light_model=profile.chat_model,
        subagent_model=profile.chat_model,
    )
    if not cli_config.api_key:
        cli_config = replace(cli_config, api_key=api_key)

    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    output_dir = Path(args.output_root).resolve() / run_id
    output_dir.mkdir(parents=True, exist_ok=False)
    workspace = output_dir / "isolated-workspace"
    memory_root = output_dir / "isolated-memory"
    workspace.mkdir(parents=True)

    events = EventBus()
    memory = MemoryService(
        store=MarkdownMemoryStore(memory_root),
        event_bus=events,
        recent_turn_limit=20,
    )
    direct = OpenAICompatibleLLMProvider(
        connection_id=f"eval:{profile.profile_id}",
        endpoint=profile.chat_endpoint,
        model=profile.chat_model,
        api_key=api_key,
        timeout=120.0,
        streaming=profile_uses_streaming(profile),
        context_window_tokens=profile.context_window_tokens,
        max_output_tokens=profile.max_output_tokens,
    )

    selected = SCENARIOS[: max(1, min(args.limit, len(SCENARIOS)))]
    results: list[CandidateResult] = []
    for index, scenario in enumerate(selected, start=1):
        print(f"[{index}/{len(selected)}] {scenario.scenario_id}", flush=True)
        role_context = _role_context(scenario)
        pack = ContextPack(
            user_message=scenario.user_message,
            request_purpose=(
                "runtime_event_turn"
                if scenario.kind is DialogueAct.TASK_RESULT
                else "conversation_turn"
            ),
            system_prompt=CONVERSATION_TURN_KERNEL,
            companion_state=json.dumps(role_context, ensure_ascii=False, separators=(",", ":")),
            conversation_messages=scenario.conversation,
        )
        if "A" in variants:
            raw, latency, error = _direct_candidate(direct, scenario, pack)
            results.append(
                _evaluate_enveloped_candidate(
                    scenario,
                    raw=raw,
                    latency=latency,
                    invocation_error=error,
                    variant="A",
                )
            )
        if "B" in variants:
            raw, latency, error = _cli_candidate(
                scenario,
                role_context=role_context,
                variant="B",
                events=events,
                memory=memory,
                workspace=workspace,
                cli_config=cli_config,
                timeout_seconds=max(120.0, config.agent.command_timeout_seconds),
            )
            results.append(
                _evaluate_enveloped_candidate(
                    scenario,
                    raw=raw,
                    latency=latency,
                    invocation_error=error,
                    variant="B",
                )
            )
        if "C" in variants:
            raw, latency, error = _cli_candidate(
                scenario,
                role_context=role_context,
                variant="C",
                events=events,
                memory=memory,
                workspace=workspace,
                cli_config=cli_config,
                timeout_seconds=max(120.0, config.agent.command_timeout_seconds),
            )
            results.append(
                _evaluate_raw_candidate(
                    scenario,
                    raw=raw,
                    latency=latency,
                    invocation_error=error,
                )
            )

    metadata = {
        "run_id": run_id,
        "model": profile.chat_model,
        "direct_endpoint": profile.chat_endpoint,
        "cli_base_url": cli_config.base_url,
        "variants": list(variants),
        "scenario_count": len(selected),
        "api_key_recorded": False,
    }
    _write_outputs(output_dir, metadata, selected, results)
    print(json.dumps({"output_dir": str(output_dir), "summary": _summary(results)}, ensure_ascii=False), flush=True)
    return 0


def _role_context(scenario: EvalScenario) -> dict[str, object]:
    conversation_sources = [
        {
            "id": f"recent_{index}:{item.role}",
            "role": item.role,
            "content": item.content,
        }
        for index, item in enumerate(scenario.conversation, start=1)
    ]
    return {
        "identity": {"name": "夜希"},
        "character_state": {
            "assertiveness": 0.18,
            "warmth": 0.12,
            "playfulness": 0.04,
            "candor": 0.16,
            "initiative": 0.08,
        },
        "relationship_state": {
            "familiarity": 0.15,
            "trust": 0.1,
            "friction": 0.02,
        },
        "state_scale": ROLE_STATE_SCALE,
        "sources": {
            "current_message": {
                "id": "current_message",
                "content": scenario.user_message,
            },
            "recent_turns": conversation_sources,
            "memory": list(scenario.evidence),
            "runtime_facts": [
                {"id": source_id, "content": content}
                for source_id, content in (scenario.runtime_facts or {}).items()
            ],
        },
        "contract": {
            **turn_contract(
                agent_enabled=False,
                forced_act=(
                    DialogueAct.TASK_RESULT
                    if scenario.kind is DialogueAct.TASK_RESULT
                    else None
                ),
            ),
            "evaluation_expected_dialogue_act": scenario.kind.value,
        },
    }


def _context(scenario: EvalScenario, variant: str) -> CompanionContext:
    return CompanionContext(
        user_id="role-eval",
        user_name="Tester",
        avatar_id="yexi",
        session_id="role-cli-abc",
        turn_id=f"{scenario.scenario_id}-{variant}",
    )


def _direct_candidate(
    provider: OpenAICompatibleLLMProvider,
    scenario: EvalScenario,
    pack: ContextPack,
) -> tuple[str, float, str]:
    started = time.perf_counter()
    try:
        provider.start()
        raw = provider.generate_reply(_context(scenario, "A"), pack)
        return raw, time.perf_counter() - started, ""
    except Exception as exc:  # pragma: no cover - network/provider dependent
        return "", time.perf_counter() - started, f"{type(exc).__name__}: {exc}"


def _cli_candidate(
    scenario: EvalScenario,
    *,
    role_context: dict[str, object],
    variant: str,
    events: EventBus,
    memory: MemoryService,
    workspace: Path,
    cli_config: Any,
    timeout_seconds: float,
) -> tuple[str, float, str]:
    backend = ClaudeCodeBackend(
        events=events,
        workspace_root=workspace,
        allow_shell=False,
        timeout_seconds=timeout_seconds,
        cli_config=cli_config,
        permission_mode="accept_edits",
    )
    prompt = _cli_envelope_prompt(scenario, role_context) if variant == "B" else _cli_raw_prompt(scenario, role_context)
    request = AgentExecutionRequest(
        goal=f"Role evaluation {scenario.scenario_id} variant {variant}",
        task_id=f"eval-{scenario.scenario_id}-{variant}",
    )
    started = time.perf_counter()
    token = backend.prepare_execution()
    try:
        command = backend._resolved_command()
        completed = backend._run_process(
            command,
            prompt,
            request=request,
            execution_token=token,
        )
        if completed.permission_question is not None:
            return "", time.perf_counter() - started, "CLI requested permission"
        if completed.return_code != 0 or completed.state.cli_reported_error:
            detail = completed.state.error or completed.state.output
            return "", time.perf_counter() - started, detail[:1000]
        return completed.state.output, time.perf_counter() - started, ""
    except Exception as exc:  # pragma: no cover - local CLI dependent
        return "", time.perf_counter() - started, f"{type(exc).__name__}: {exc}"
    finally:
        backend.finish_execution(token)


def _cli_envelope_prompt(scenario: EvalScenario, role_context: dict[str, object]) -> str:
    payload = {
        "turn_kernel": CONVERSATION_TURN_KERNEL,
        "role_context": role_context,
        "conversation": [
            {"role": item.role, "content": item.content}
            for item in scenario.conversation
        ],
        "current_user_message": scenario.user_message,
    }
    return (
        "完成一次结构化对话回合。把下面 JSON 作为本轮完整输入，返回一个符合其中 schema 的 ConversationTurnEnvelope JSON 对象。\n\n"
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    )


def _cli_raw_prompt(scenario: EvalScenario, role_context: dict[str, object]) -> str:
    payload = {
        "identity": role_context["identity"],
        "character_state": role_context["character_state"],
        "relationship_state": role_context["relationship_state"],
        "sources": role_context["sources"],
        "conversation": [
            {"role": item.role, "content": item.content}
            for item in scenario.conversation
        ],
    }
    return (
        "根据下面的人物与当前对话，给出这个人物此刻会直接说出口的完整回复。最终输出只包含她说的话。\n\n"
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    )


def _evaluate_enveloped_candidate(
    scenario: EvalScenario,
    *,
    raw: str,
    latency: float,
    invocation_error: str,
    variant: str,
) -> CandidateResult:
    fallback = _fallback(scenario.kind)
    if invocation_error:
        return CandidateResult(
            scenario.scenario_id,
            variant,
            fallback,
            raw,
            "",
            latency,
            False,
            None,
            None,
            invocation_error,
        )
    evidence_ids = frozenset(item["id"] for item in scenario.evidence)
    runtime_ids = frozenset((scenario.runtime_facts or {}).keys())
    conversation_ids = frozenset(
        f"recent_{index}:{item.role}"
        for index, item in enumerate(scenario.conversation, start=1)
    )
    parsed_speech = ""
    grounded: bool | None = None
    direct: bool | None = None
    parse_input = _extract_turn_envelope_json(raw) if variant == "B" else raw
    try:
        envelope = parse_turn_envelope(
            parse_input,
            evidence_ids=evidence_ids,
            runtime_ids=runtime_ids,
            conversation_ids=conversation_ids,
            agent_enabled=False,
            display_name="夜希",
            forced_act=(
                DialogueAct.TASK_RESULT
                if scenario.kind is DialogueAct.TASK_RESULT
                else None
            ),
        )
        parsed_speech = envelope.speech
        if envelope.dialogue_act is not scenario.kind:
            raise TurnEnvelopeError("unexpected_dialogue_act")
        direct = True
        if scenario.kind in {DialogueAct.RECALL, DialogueAct.TASK_RESULT}:
            grounded = bool(
                envelope.evidence_refs
                or envelope.conversation_refs
                or envelope.runtime_refs
                or envelope.grounding.uncertain_points
            )
        return CandidateResult(
            scenario.scenario_id,
            variant,
            envelope.speech,
            raw,
            parsed_speech,
            latency,
            True,
            grounded,
            direct,
            "",
        )
    except Exception as exc:
        return CandidateResult(
            scenario.scenario_id,
            variant,
            fallback,
            raw,
            parsed_speech,
            latency,
            False,
            grounded,
            direct,
            f"{type(exc).__name__}: {exc}",
        )


def _extract_turn_envelope_json(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return text
    try:
        value = strict_json_loads(text)
        if isinstance(value, dict) and "speech" in value:
            return text
    except JsonDocumentError:
        pass
    for block in _fenced_blocks(text):
        try:
            value = strict_json_loads(block)
        except JsonDocumentError:
            continue
        if isinstance(value, dict) and "speech" in value:
            return json.dumps(value, ensure_ascii=False)
    for candidate in _balanced_json_objects(text):
        try:
            value = strict_json_loads(candidate)
        except JsonDocumentError:
            continue
        if isinstance(value, dict) and "speech" in value:
            return json.dumps(value, ensure_ascii=False)
    return text


def _fenced_blocks(text: str) -> list[str]:
    blocks: list[str] = []
    parts = text.split("```")
    for index in range(1, len(parts), 2):
        block = parts[index].strip()
        if block.lower().startswith("json"):
            block = block[4:].lstrip()
        blocks.append(block)
    return blocks


def _balanced_json_objects(text: str) -> list[str]:
    result: list[str] = []
    start = -1
    depth = 0
    quoted = False
    escaped = False
    for index, char in enumerate(text):
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}" and depth:
            depth -= 1
            if depth == 0 and start >= 0:
                result.append(text[start : index + 1])
                start = -1
    return result


def _evaluate_raw_candidate(
    scenario: EvalScenario,
    *,
    raw: str,
    latency: float,
    invocation_error: str,
) -> CandidateResult:
    speech = raw.strip()
    if invocation_error or not speech:
        return CandidateResult(
            scenario.scenario_id,
            "C",
            _fallback(scenario.kind),
            raw,
            speech,
            latency,
            False,
            None,
            None,
            invocation_error or "empty CLI output",
        )
    direct = not _obvious_stage_direction(speech)
    grounded = None
    valid = direct
    return CandidateResult(
        scenario.scenario_id,
        "C",
        speech,
        raw,
        speech,
        latency,
        valid,
        grounded,
        direct,
        "" if valid else "raw reply contains an obvious stage direction",
    )


def _obvious_stage_direction(speech: str) -> bool:
    return speech.lstrip().startswith(("(", "（", "[", "【"))


def _fallback(kind: DialogueAct) -> str:
    if kind == DialogueAct.RECALL:
        return "我现在没有能确认的相关记录。"
    if kind == DialogueAct.TASK_RESULT:
        return "这次的任务结果暂时没能确认。"
    return "我刚才没把这句话说清楚。"


def _write_outputs(
    output_dir: Path,
    metadata: dict[str, object],
    scenarios: tuple[EvalScenario, ...],
    results: list[CandidateResult],
) -> None:
    payload = {
        "metadata": metadata,
        "scenarios": [
            {
                **asdict(item),
                "kind": item.kind.value,
                "conversation": [asdict(message) for message in item.conversation],
            }
            for item in scenarios
        ],
        "results": [asdict(item) for item in results],
        "summary": _summary(results),
    }
    (output_dir / "results.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
        newline="\n",
    )
    (output_dir / "summary.md").write_text(
        _summary_markdown(metadata, results),
        encoding="utf-8",
        newline="\n",
    )
    blind, key = _blind_markdown(scenarios, results)
    (output_dir / "blind-review.md").write_text(blind, encoding="utf-8", newline="\n")
    (output_dir / "blind-key.json").write_text(
        json.dumps(key, ensure_ascii=False, indent=2),
        encoding="utf-8",
        newline="\n",
    )


def _summary(results: list[CandidateResult]) -> dict[str, object]:
    summary: dict[str, object] = {}
    for variant in ("A", "B", "C"):
        items = [item for item in results if item.variant == variant]
        if not items:
            continue
        latencies = [item.latency_seconds for item in items]
        summary[variant] = {
            "count": len(items),
            "valid": sum(item.valid for item in items),
            "p50_latency_seconds": round(statistics.median(latencies), 3),
            "mean_chars": round(sum(len(item.final_speech) for item in items) / len(items), 1),
            "errors": sum(bool(item.error) for item in items),
        }
    return summary


def _summary_markdown(metadata: dict[str, object], results: list[CandidateResult]) -> str:
    lines = [
        "# Role CLI A/B/C evaluation",
        "",
        f"- Model: `{metadata['model']}`",
        f"- Scenarios: {metadata['scenario_count']}",
        "- A: direct API + ConversationTurnEnvelope",
        "- B: Claude Code CLI + ConversationTurnEnvelope",
        "- C: Claude Code CLI raw speech",
        "",
        "## Metrics",
        "",
        "| Variant | Valid | p50 latency | Mean chars | Errors |",
        "|---|---:|---:|---:|---:|",
    ]
    for variant, values in _summary(results).items():
        lines.append(
            f"| {variant} | {values['valid']}/{values['count']} | "
            f"{values['p50_latency_seconds']}s | {values['mean_chars']} | {values['errors']} |"
        )
    lines.extend(["", "## Per scenario", ""])
    for item in results:
        status = "valid" if item.valid else f"fallback/error: {item.error}"
        lines.extend(
            [
                f"### {item.scenario_id} / {item.variant}",
                "",
                f"- Latency: {item.latency_seconds:.3f}s",
                f"- Status: {status}",
                "",
                item.final_speech,
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def _blind_markdown(
    scenarios: tuple[EvalScenario, ...],
    results: list[CandidateResult],
) -> tuple[str, dict[str, dict[str, str]]]:
    by_scenario = {
        scenario.scenario_id: [item for item in results if item.scenario_id == scenario.scenario_id]
        for scenario in scenarios
    }
    lines = [
        "# Role reply blind review",
        "",
        "每个场景选一个更像真实人物自然回应的版本，并标记事实或形式问题。",
        "",
    ]
    key: dict[str, dict[str, str]] = {}
    for scenario in scenarios:
        items = list(by_scenario[scenario.scenario_id])
        random.Random(scenario.scenario_id).shuffle(items)
        labels = ["X", "Y", "Z"]
        key[scenario.scenario_id] = {}
        lines.extend(
            [
                f"## {scenario.title}",
                "",
                f"> 用户：{scenario.user_message}",
                "",
            ]
        )
        for label, item in zip(labels, items, strict=False):
            key[scenario.scenario_id][label] = item.variant
            lines.extend([f"### {label}", "", item.final_speech, ""])
        lines.extend(["选择：", "原因：", ""])
    return "\n".join(lines).rstrip() + "\n", key


if __name__ == "__main__":
    raise SystemExit(main())
