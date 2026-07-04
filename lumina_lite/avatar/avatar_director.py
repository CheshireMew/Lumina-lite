from __future__ import annotations

from lumina_lite.avatar.sprite_player import SpritePlayer
from lumina_lite.companion.events import EventBus


class AvatarDirector:
    def __init__(self, event_bus: EventBus, sprite_player: SpritePlayer | None = None) -> None:
        self._events = event_bus
        self._player = sprite_player or SpritePlayer()
        self.state = "idle"

    def set_state(
        self,
        state: str,
        *,
        loop: bool | None = None,
        duration_ms: int | None = None,
    ) -> int:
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
            "avatar_motion_requested",
            {
                "motion": selected,
                "display_name": self._player.display_name,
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
