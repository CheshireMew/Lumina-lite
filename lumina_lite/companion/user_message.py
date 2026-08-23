from __future__ import annotations

USER_MESSAGE_CHARACTER_LIMIT = 8_000


def normalize_user_message(text: str) -> str:
    return text.strip()


def user_message_character_count(text: str) -> int:
    return len(text)


def bound_user_message_for_composer(text: str) -> str:
    return text[: USER_MESSAGE_CHARACTER_LIMIT + 1]
