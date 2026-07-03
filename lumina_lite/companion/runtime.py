from __future__ import annotations

from uuid import uuid4

from lumina_lite.avatar.avatar_director import AvatarDirector
from lumina_lite.companion.context import CompanionContext
from lumina_lite.companion.events import EventBus
from lumina_lite.companion.turn_service import TurnService
from lumina_lite.config.models import AppConfig
from lumina_lite.memory.memory_service import MemoryService
from lumina_lite.providers.registry import ProviderRegistry


class CompanionRuntime:
    def __init__(
        self,
        *,
        config: AppConfig,
        event_bus: EventBus,
        memory: MemoryService,
        providers: ProviderRegistry,
        avatar_director: AvatarDirector,
    ) -> None:
        self._config = config
        self._events = event_bus
        self._avatar = avatar_director
        self._memory = memory
        self._providers = providers
        self._turns = TurnService(memory=memory, providers=providers)
        self._session_id = f"session_{uuid4().hex[:12]}"

    def start(self) -> None:
        self._events.publish("runtime_ready", {"session_id": self._session_id})
        self._avatar.set_state("idle")

    def submit_user_text(self, text: str) -> None:
        message = text.strip()
        if not message:
            return

        context = self._context()
        self._events.publish("turn_started", {"session_id": context.session_id})
        self._events.publish("user_message_recorded", {"content": message})
        self._avatar.set_state("thinking")

        try:
            assistant_message = self._turns.run_turn(context, message)
            self._events.publish("assistant_message_started", {})
            self._events.publish("assistant_message_delta", {"content": assistant_message})
            self._events.publish("assistant_message_finished", {"content": assistant_message})
            self._speak_assistant_message(assistant_message)
        except Exception as exc:
            self._events.publish("runtime_error", {"message": str(exc)})
        finally:
            self._avatar.set_state("idle")
            self._events.publish("turn_finished", {"session_id": context.session_id})

    def _context(self) -> CompanionContext:
        companion = self._config.companion
        return CompanionContext(
            user_id=companion.user_id,
            user_name=companion.user_name,
            character_id=companion.character_id,
            session_id=self._session_id,
        )

    @property
    def config(self) -> AppConfig:
        return self._config

    @property
    def session_id(self) -> str:
        return self._session_id

    def memory_snapshot(self) -> dict[str, str]:
        return {
            "context": self._memory.build_context(""),
            "recent_turns": self._memory.get_recent_turns_text(),
        }

    def create_memory_item(self, *, category: str, content: str) -> str:
        return self._memory.create_memory_item(
            category=category,
            content=content,
            source="control_window",
        )

    def rebuild_memory_index(self) -> int:
        return self._memory.rebuild_index()

    def capability_snapshot(self) -> dict[str, dict[str, object]]:
        return self._providers.capability_status()

    def play_avatar_motion(self, motion: str, *, loop: bool | None = None) -> int:
        return self._avatar.set_state(motion, loop=loop)

    def return_avatar_idle(self) -> None:
        self._avatar.set_state("idle")

    def _speak_assistant_message(self, assistant_message: str) -> None:
        if not self._providers.tts.available:
            return

        self._events.publish("tts_started", {"provider": self._providers.tts.provider_id})
        self._avatar.set_state("speaking")
        try:
            self._providers.tts.speak(assistant_message)
        except Exception as exc:
            self._events.publish("runtime_error", {"message": f"TTS failed: {exc}"})
        finally:
            self._events.publish("tts_finished", {"provider": self._providers.tts.provider_id})
