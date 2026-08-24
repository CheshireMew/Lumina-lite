from __future__ import annotations

import json
from collections.abc import Iterator

from lumina_lite.config.defaults import (
    DEFAULT_CONTEXT_WINDOW_TOKENS,
    DEFAULT_MAX_OUTPUT_TOKENS,
)
from lumina_lite.contracts.context import CompanionContext
from lumina_lite.contracts.context_pack import ContextPack
from lumina_lite.json_boundary import JsonDocumentError, strict_json_loads


class EchoLLMProvider:
    provider_id = "echo"
    context_window_tokens = DEFAULT_CONTEXT_WINDOW_TOKENS
    max_output_tokens = DEFAULT_MAX_OUTPUT_TOKENS

    def start(self) -> None:
        return None

    def generate_reply(self, context: CompanionContext, pack: ContextPack) -> str:
        prefix = f"{context.user_name}，"
        if pack.request_purpose in {"conversation_turn", "runtime_event_turn"}:
            try:
                role_context = strict_json_loads(pack.companion_state or "{}")
            except JsonDocumentError:
                role_context = {}
            if not isinstance(role_context, dict):
                role_context = {}
            contract = role_context.get("contract", {})
            if not isinstance(contract, dict):
                contract = {}
            forced_act = str(contract.get("forced_dialogue_act") or "")
            sources = role_context.get("sources", {})
            if not isinstance(sources, dict):
                sources = {}
            runtime_sources = sources.get("runtime_facts", [])
            if not isinstance(runtime_sources, list):
                runtime_sources = []
            runtime_refs = [
                str(item.get("id") or "")
                for item in runtime_sources
                if isinstance(item, dict) and item.get("id")
            ]
            dialogue_act = forced_act or "respond"
            route = "runtime_event" if forced_act else "conversation"
            user_need = "action" if forced_act else "connection"
            response_mode = (
                "answer"
                if forced_act == "task_result"
                else "clarify" if forced_act else "engage"
            )
            source_refs = runtime_refs[:1] if forced_act else ["current_message"]
            return json.dumps(
                {
                    "route": route,
                    "dialogue_act": dialogue_act,
                    "user_need": user_need,
                    "response_mode": response_mode,
                    "speech": f"{prefix}我已经收到：{pack.user_message}",
                    "affect": "neutral",
                    "grounding": {
                        "claims": [
                            {
                                "kind": "runtime" if forced_act else "conversation",
                                "text": "已收到当前信息",
                                "source_refs": source_refs,
                            }
                        ],
                        "uncertain_points": [],
                    },
                    "task": None,
                    "task_control": None,
                    "memory_intent": None,
                },
                ensure_ascii=False,
            )
        return f"{prefix}我已经收到：{pack.user_message}"

    def stream_reply(self, context: CompanionContext, pack: ContextPack) -> Iterator[str]:
        yield self.generate_reply(context, pack)

    def stop(self) -> None:
        return None
