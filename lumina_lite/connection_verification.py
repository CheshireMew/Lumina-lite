from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, replace

from lumina_lite.config.ai_connections import ResolvedChatConnection, valid_http_url
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.context_pack import ContextPack
from lumina_lite.contracts.providers import ProviderRequestError
from lumina_lite.contracts.token_budget import estimate_context_pack_tokens
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads
from lumina_lite.providers.llm.openai_compatible import OpenAICompatibleLLMProvider

logger = logging.getLogger("lumina_lite.connection_verification")


@dataclass(frozen=True)
class ConnectionTestResult:
    ok: bool
    endpoint: str
    reason: str = ""
    reason_code: str = ""
    status_code: int = 0


def test_openai_chat_connection(
    *,
    connection: ResolvedChatConnection,
    timeout_seconds: float = 30.0,
) -> ConnectionTestResult:
    endpoint = connection.endpoint
    if not connection.available:
        return ConnectionTestResult(
            False,
            endpoint=endpoint,
            reason=connection.reason,
            reason_code=connection.reason_code,
        )
    if connection.provider_id == "echo":
        return ConnectionTestResult(True, endpoint="local://echo")
    if not valid_http_url(endpoint):
        return ConnectionTestResult(
            False,
            endpoint=endpoint,
            reason="The chat endpoint must use HTTP or HTTPS.",
            reason_code="invalid_endpoint",
        )
    provider = OpenAICompatibleLLMProvider.from_connection(
        connection,
        timeout=timeout_seconds,
    )
    context = CompanionContext(
        user_id="connection-probe",
        user_name="测试用户",
        avatar_id="yexi",
        session_id="connection-probe",
        turn_id="connection-probe",
    )
    pack = _role_harness_probe_pack(connection)
    started_at = time.perf_counter()
    logger.info(
        "CONNECTION TEST REQUEST | profile_id=%s | endpoint=%s | model=%s "
        "| timeout=%.1fs | credential_source=%s | input_tokens=%s | max_output_tokens=%s",
        connection.profile_id,
        endpoint,
        connection.model,
        timeout_seconds,
        connection.credential_source,
        pack.input_token_estimate,
        connection.max_output_tokens,
    )
    try:
        provider.start()
        raw = provider.generate_reply(context, pack)
        _validate_probe_response(raw)
    except ProviderRequestError as exc:
        logger.warning(
            "CONNECTION TEST FAILED | profile_id=%s | endpoint=%s | reason_code=%s "
            "| status=%s | duration=%.3fs",
            connection.profile_id,
            endpoint,
            exc.kind,
            exc.status_code,
            time.perf_counter() - started_at,
        )
        return ConnectionTestResult(
            False,
            endpoint=endpoint,
            reason=exc.detail or exc.kind,
            reason_code=exc.kind,
            status_code=exc.status_code,
        )
    except (JsonDocumentError, TypeError, ValueError, KeyError) as exc:
        logger.warning(
            "CONNECTION TEST INCOMPATIBLE RESPONSE | profile_id=%s | endpoint=%s "
            "| duration=%.3fs | reason=%s",
            connection.profile_id,
            endpoint,
            time.perf_counter() - started_at,
            str(exc),
        )
        return ConnectionTestResult(
            False,
            endpoint=endpoint,
            reason=str(exc)
            or "The model did not return a valid Lumina conversation envelope.",
            reason_code="incompatible_response",
        )
    logger.info(
        "CONNECTION TEST PASSED | profile_id=%s | endpoint=%s | duration=%.3fs",
        connection.profile_id,
        endpoint,
        time.perf_counter() - started_at,
    )
    return ConnectionTestResult(True, endpoint=endpoint, status_code=200)


def _role_harness_probe_pack(connection: ResolvedChatConnection) -> ContextPack:
    contract = {
        "allowed_routes": ["conversation"],
        "required_fields": [
            "route",
            "dialogue_act",
            "user_need",
            "response_mode",
            "speech",
            "affect",
            "grounding",
            "task",
            "task_control",
            "memory_intent",
        ],
        "field_contract": {
            "route": "conversation",
            "dialogue_act": "respond|recall|repair",
            "user_need": (
                "connection|information|listening|comfort|celebration|discussion|opinion|repair"
            ),
            "response_mode": "engage|answer|listen|comfort|celebrate|explore|challenge",
            "speech": "人物可以直接说出口的完整中文内容，不能为空",
            "affect": "neutral|happy|sad|sleepy|thinking|listening|serious",
            "grounding": {"claims": [], "uncertain_points": []},
            "task": None,
            "task_control": None,
            "memory_intent": None,
        },
        "rules": [
            "只输出一个严格 JSON 对象，不要添加 Markdown 代码块或解释文字。",
            "必须保留 required_fields 中列出的全部字段。",
            "这是普通对话连接测试，不得返回 task、clarify、task_control 或 runtime_event。",
            "speech 只包含角色直接说出口的话，动作和情绪仅由 affect 表达。",
            "不得虚构本地记忆、共同经历、文件状态、运行状态或现实世界经历。",
            "grounding.claims 与 grounding.uncertain_points 必须是数组。",
            "task、task_control、memory_intent 在本次测试中必须为 null。",
            "请用一句自然、简洁的中文向测试用户问好。",
        ],
        "example": {
            "route": "conversation",
            "dialogue_act": "respond",
            "user_need": "connection",
            "response_mode": "engage",
            "speech": "你好，我在这里。",
            "affect": "neutral",
            "grounding": {"claims": [], "uncertain_points": []},
            "task": None,
            "task_control": None,
            "memory_intent": None,
        },
    }
    system_prompt = (
        "你正在接受 Lumina Lite 模型连接兼容性测试。"
        "先理解字段契约，再严格输出一次普通中文对话回合。\n\n"
        + json.dumps(contract, ensure_ascii=False, indent=2)
    )
    pack = ContextPack(
        user_message="请用一句自然、简洁的中文向我问好。",
        request_purpose="conversation_turn",
        system_prompt=system_prompt,
        input_token_budget=max(
            1,
            connection.context_window_tokens - connection.max_output_tokens,
        ),
    )
    return replace(pack, input_token_estimate=estimate_context_pack_tokens(pack))


def _validate_probe_response(raw: str) -> None:
    value = strict_json_loads(raw)
    if not isinstance(value, dict):
        raise ValueError("The model response is not a JSON object.")
    required = {
        "route",
        "dialogue_act",
        "user_need",
        "response_mode",
        "speech",
        "affect",
        "grounding",
        "task",
        "task_control",
        "memory_intent",
    }
    missing = required - value.keys()
    if missing:
        raise ValueError(
            f"The model response is missing fields: {', '.join(sorted(missing))}"
        )
    if value.get("route") != "conversation":
        raise ValueError("The connection probe must return the conversation route.")
    if not str(value.get("speech") or "").strip():
        raise ValueError("The model response contains no speakable text.")
    grounding = value.get("grounding")
    if not isinstance(grounding, dict):
        raise ValueError("The model response contains invalid grounding data.")
    if not isinstance(grounding.get("claims"), list) or not isinstance(
        grounding.get("uncertain_points"), list
    ):
        raise ValueError("The model response contains invalid grounding lists.")
