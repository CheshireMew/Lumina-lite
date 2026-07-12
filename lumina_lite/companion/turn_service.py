from __future__ import annotations

from collections.abc import Callable, Iterator

from lumina_lite.companion.assessment import CompanionTurnAssessment
from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.context_assembler import CONTINUITY_TURN_LIMIT, assemble_context_pack
from lumina_lite.companion.context_pack import ContextPack
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry

DEFAULT_CAPABILITY_BOUNDARY = (
    "默认作为普通陪伴聊天回应。"
    "不要声称自己已经读取、写入、删除、移动或运行了本地文件/命令；"
    "只有 CompanionRuntime 已经进入 Agent 执行路径并返回结果时，才汇报本地操作结果。"
)


class TurnService:
    def __init__(
        self,
        memory: MemoryService,
        providers: ProviderRegistry,
        *,
        system_prompt: str = "",
    ) -> None:
        self._memory = memory
        self._providers = providers
        self._system_prompt = system_prompt

    def stream_turn(
        self,
        context: CompanionContext,
        user_message: str,
        *,
        assessment: CompanionTurnAssessment | None = None,
        runtime_context: str = "",
        should_stop: Callable[[], bool] | None = None,
        on_context_pack: Callable[[ContextPack], None] | None = None,
    ) -> Iterator[str]:
        pack = self.build_context_pack(
            user_message,
            assessment=assessment,
            runtime_context=runtime_context,
        )
        if on_context_pack is not None:
            on_context_pack(pack)
        provider = self._providers.llm
        if _stopped(should_stop):
            return
        with self._providers.llm_lock:
            provider.start()
            if _stopped(should_stop):
                provider.stop()
                return
            source = provider.stream_reply(context, pack)

            for chunk in source:
                if _stopped(should_stop):
                    provider.stop()
                    return
                if chunk:
                    yield str(chunk)

    def generate_reply(
        self,
        context: CompanionContext,
        pack: ContextPack,
        *,
        should_stop: Callable[[], bool] | None = None,
    ) -> str:
        provider = self._providers.llm
        if _stopped(should_stop):
            return ""
        with self._providers.llm_lock:
            provider.start()
            if _stopped(should_stop):
                provider.stop()
                return ""
            reply = provider.generate_reply(context, pack)
            if _stopped(should_stop):
                provider.stop()
                return ""
            return reply

    def build_context_pack(
        self,
        user_message: str,
        *,
        assessment: CompanionTurnAssessment | None = None,
        system_prompt: str | None = None,
        runtime_context: str = "",
    ) -> ContextPack:
        memory_pack = self._memory.build_memory_context_pack(user_message)
        provider = self._providers.llm
        companion_sections = []
        if assessment is not None:
            companion_sections.append(assessment.to_prompt_section())
        if runtime_context.strip():
            companion_sections.append(runtime_context.strip())
        return assemble_context_pack(
            memory=memory_pack,
            history=self._memory.list_recent_turns(
                self._memory.recent_turn_limit + CONTINUITY_TURN_LIMIT
            ),
            relevant_history=self._memory.search_history_turns(user_message, limit=5),
            user_message=user_message,
            system_prompt=self._system_prompt if system_prompt is None else system_prompt,
            companion_state="\n\n".join(companion_sections),
            capability_boundary=DEFAULT_CAPABILITY_BOUNDARY,
            context_window_tokens=int(getattr(provider, "context_window_tokens", 16_384)),
            max_output_tokens=int(getattr(provider, "max_output_tokens", 2_048)),
        )

    def record_turn(
        self,
        context: CompanionContext,
        user_message: str,
        assistant_message: str,
    ) -> str:
        return self._memory.record_turn(
            context=context,
            user_message=user_message,
            assistant_message=assistant_message,
        )


def _stopped(should_stop: Callable[[], bool] | None) -> bool:
    return should_stop is not None and should_stop()
