from __future__ import annotations

import html
import re
from collections.abc import Callable
from datetime import datetime

_MARKDOWN_IMAGE_MARKER = re.compile(r"(?<!\\)!+\[")
_HTML_IMAGE_TAG = re.compile(r"<\s*img\b[^>]*>", re.IGNORECASE | re.DOTALL)


class ConversationTranscriptStore:
    """Reduce persisted history and live events into one ordered transcript."""

    def __init__(self, on_changed: Callable[[], None]) -> None:
        self._latest_history: list[dict[str, str]] = []
        self._archive_history: list[dict[str, str]] = []
        self._live_items: list[dict[str, str]] = []
        self._viewing_archive = False
        self._on_changed = on_changed

    def snapshot(self) -> list[dict[str, str]]:
        if self._viewing_archive:
            return [dict(item) for item in self._archive_history]
        live_turn_ids = {
            item["turn_id"]
            for item in self._live_items
            if item.get("turn_id")
        }
        persisted = [
            item
            for item in self._latest_history
            if not item.get("turn_id") or item.get("turn_id") not in live_turn_ids
        ]
        return [dict(item) for item in (*persisted, *self._live_items)]

    def replace_latest_history(self, items: list[dict[str, str]]) -> None:
        self._latest_history = [_present_item(item) for item in items]
        if not self._viewing_archive:
            self._on_changed()

    def reconcile_latest_history(
        self,
        items: list[dict[str, str]],
        *,
        terminal_turn_ids: set[str],
    ) -> None:
        self._latest_history = [_present_item(item) for item in items]
        if terminal_turn_ids:
            self._live_items = [
                item
                for item in self._live_items
                if item.get("turn_id") not in terminal_turn_ids
            ]
        if not self._viewing_archive:
            self._on_changed()

    def prepend_latest_history(self, items: list[dict[str, str]]) -> None:
        if not items:
            return
        self._latest_history[0:0] = [_present_item(item) for item in items]
        if not self._viewing_archive:
            self._on_changed()

    def show_archive(self, items: list[dict[str, str]]) -> None:
        self._archive_history = [_present_item(item) for item in items]
        self._viewing_archive = True
        self._on_changed()

    def prepend_archive_history(self, items: list[dict[str, str]]) -> None:
        if not items or not self._viewing_archive:
            return
        self._archive_history[0:0] = [_present_item(item) for item in items]
        self._on_changed()

    def show_latest(self) -> None:
        if not self._viewing_archive:
            return
        self._viewing_archive = False
        self._on_changed()

    def clear(self) -> None:
        self._latest_history = []
        self._archive_history = []
        self._live_items = []
        self._viewing_archive = False
        self._on_changed()

    def append(
        self,
        *,
        speaker: str,
        content: str,
        role: str,
        state: str = "",
        message_id: str = "",
        turn_id: str = "",
    ) -> None:
        if not content and role != "assistant":
            return
        message = {
            "speaker": speaker,
            "content": present_chat_markdown(content),
            "role": role,
            "time": datetime.now().isoformat(),
        }
        if message_id:
            message["message_id"] = message_id
        if turn_id:
            message["turn_id"] = turn_id
        if state:
            message["state"] = state
        self._live_items.append(message)
        self._on_changed()

    def update_assistant(self, message_id: str, content: str) -> bool:
        if not message_id or not content:
            return False
        for message in self._live_items:
            if message.get("message_id") == message_id:
                message["content"] = present_chat_markdown(content)
                message.pop("state", None)
                self._on_changed()
                return True
        return False

    def remove_pending_assistant(self, turn_id: str) -> bool:
        if not turn_id:
            return False
        for index in range(len(self._live_items) - 1, -1, -1):
            message = self._live_items[index]
            if (
                message.get("role") == "assistant"
                and message.get("state") == "typing"
                and message.get("turn_id") == turn_id
            ):
                self._live_items.pop(index)
                self._on_changed()
                return True
        return False


def present_chat_markdown(text: str) -> str:
    """Keep Markdown text/links while preventing automatic image resources."""

    without_markdown_images = _MARKDOWN_IMAGE_MARKER.sub("[", str(text))
    return _HTML_IMAGE_TAG.sub(
        lambda match: html.escape(match.group(0)),
        without_markdown_images,
    )


def _present_item(item: dict[str, str]) -> dict[str, str]:
    presented = dict(item)
    presented["content"] = present_chat_markdown(str(presented.get("content") or ""))
    return presented
