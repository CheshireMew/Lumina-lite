from __future__ import annotations

from lumina_lite.avatar.sprite_player import SpritePlayer
from lumina_lite.contracts.events import EventBus, EventType


class AvatarDirector:
    def __init__(self, event_bus: EventBus, sprite_player: SpritePlayer | None = None) -> None:
        self._events = event_bus
        self._player = sprite_player or SpritePlayer()
        self._display_name = ""
        self.state = "idle"

    @property
    def display_name(self) -> str:
        return self._display_name or self._player.display_name

    def set_display_name(self, display_name: str) -> None:
        self._display_name = display_name.strip()

    def set_sprite_player(self, sprite_player: SpritePlayer) -> None:
        self._player = sprite_player
        self.state = sprite_player.current_motion

    def set_state(
        self,
        state: str,
        *,
        loop: bool | None = None,
        duration_ms: int | None = None,
    ) -> int:
        requested = state
        selected = self._player.set_motion(state)
        self.state = selected
        frame_paths = self._player.current_frame_paths()
        anchor = self._player.current_anchor()
        fps = self._player.current_fps()
        resolved_loop = self._player.current_loop() if loop is None else loop
        frame_duration_ms = 0
        if duration_ms is not None and duration_ms > 0 and len(frame_paths) > 1:
            frame_steps = len(frame_paths) if resolved_loop else len(frame_paths) - 1
            frame_duration_ms = max(16, round(duration_ms / max(1, frame_steps)))
        self._events.publish(
            EventType.AVATAR_MOTION_REQUESTED,
            {
                "motion": selected,
                "requested_motion": requested,
                "resolved_from_fallback": selected != requested,
                "display_name": self.display_name,
                "frame_path": str(frame_paths[0]) if frame_paths else "",
                "frame_paths": [str(path) for path in frame_paths],
                "fps": fps,
                "frame_duration_ms": frame_duration_ms,
                "duration_ms": max(0, int(duration_ms or 0)),
                "loop": resolved_loop,
                "anchor": {
                    "x": anchor.x,
                    "y": anchor.y,
                    "space": anchor.space,
                },
            },
        )
        if duration_ms is not None and duration_ms > 0:
            return int(duration_ms)
        return self._player.current_duration_ms()

    def set_affect(self, affect: str, *, loop: bool | None = None) -> int:
        return self.set_state(
            self._player.motion_for_affect(affect),
            loop=loop,
        )
