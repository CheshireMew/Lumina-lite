from __future__ import annotations

from lumina_lite.avatar.sprite_player import SpritePlayer
from lumina_lite.companion.events import EventBus


class AvatarDirector:
    def __init__(self, event_bus: EventBus, sprite_player: SpritePlayer | None = None) -> None:
        self._events = event_bus
        self._player = sprite_player or SpritePlayer()
        self.state = "idle"

    def set_state(self, state: str, *, loop: bool | None = None) -> int:
        selected = self._player.set_motion(state)
        self.state = selected
        frame_paths = self._player.current_frame_paths()
        anchor = self._player.current_anchor()
        fps = self._player.current_fps()
        self._events.publish(
            "avatar_motion_requested",
            {
                "motion": selected,
                "display_name": self._player.display_name,
                "frame_path": str(frame_paths[0]) if frame_paths else "",
                "frame_paths": [str(path) for path in frame_paths],
                "fps": fps,
                "loop": self._player.current_loop() if loop is None else loop,
                "anchor": {
                    "x": anchor.x,
                    "y": anchor.y,
                    "space": anchor.space,
                },
            },
        )
        return self._player.current_duration_ms()
