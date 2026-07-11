from __future__ import annotations

import re

from lumina_lite.companion.assessment import CompanionTurnAssessment

EMOTION_TAGS = {
    "joy",
    "happy",
    "sad",
    "angry",
    "surprised",
    "surprise",
    "neutral",
    "thinking",
    "shy",
    "love",
    "sleepy",
    "confused",
    "serious",
    "embarrassed",
    "wave",
    "listening",
}

SPEECH_CHUNK_TARGET_CHARS = 80
SPEECH_CHUNK_HARD_LIMIT_CHARS = 140


def clean_spoken_text(text: str) -> str:
    return strip_emotion_tags(text).replace("&", "").strip()


def speech_chunks(text: str) -> list[str]:
    message = re.sub(r"[ \t]+", " ", text.strip())
    if not message:
        return []
    paragraphs = [
        paragraph.strip()
        for paragraph in re.split(r"\n\s*\n+", message)
        if paragraph.strip()
    ]
    if len(paragraphs) <= 1 and len(message) <= SPEECH_CHUNK_TARGET_CHARS:
        return [message]

    chunks: list[str] = []
    for paragraph in paragraphs or [message]:
        chunks.extend(_speech_chunks_for_paragraph(paragraph))
    return chunks or [message]


def _speech_chunks_for_paragraph(paragraph: str) -> list[str]:
    normalized = re.sub(r"\s*\n\s*", " ", paragraph.strip())
    if not normalized:
        return []
    if len(normalized) <= SPEECH_CHUNK_TARGET_CHARS:
        return [normalized]

    chunks: list[str] = []
    current = ""
    for sentence in _speech_sentences(normalized):
        if len(sentence) > SPEECH_CHUNK_HARD_LIMIT_CHARS:
            if current:
                chunks.append(current.strip())
                current = ""
            chunks.extend(_hard_wrap_speech(sentence))
            continue
        proposed = f"{current}{sentence}" if not current else f"{current} {sentence}"
        if current and len(proposed) > SPEECH_CHUNK_TARGET_CHARS:
            chunks.append(current.strip())
            current = sentence
        else:
            current = proposed
    if current:
        chunks.append(current.strip())
    return chunks


def _speech_sentences(text: str) -> list[str]:
    matches = re.findall(r"[^。！？!?；;]+[。！？!?；;]?", text)
    sentences = [match.strip() for match in matches if match.strip()]
    return sentences or [text.strip()]


def _hard_wrap_speech(text: str) -> list[str]:
    parts: list[str] = []
    remaining = text.strip()
    while len(remaining) > SPEECH_CHUNK_HARD_LIMIT_CHARS:
        split_at = _speech_hard_split_index(remaining)
        parts.append(remaining[:split_at].strip(" ，,、"))
        remaining = remaining[split_at:].strip(" ，,、")
    if remaining:
        parts.append(remaining)
    return parts


def _speech_hard_split_index(text: str) -> int:
    window = text[:SPEECH_CHUNK_HARD_LIMIT_CHARS]
    for marker in ("，", ",", "、", "：", ":"):
        index = window.rfind(marker)
        if index >= SPEECH_CHUNK_TARGET_CHARS // 2:
            return index + 1
    return SPEECH_CHUNK_TARGET_CHARS


def tts_style_for_assessment(assessment: CompanionTurnAssessment) -> str:
    if assessment.response_style == "practical" and assessment.intimacy == "needs_space":
        return "clear"
    if assessment.emotion in {"low", "frustrated"} or assessment.intimacy == "needs_comfort":
        return "soft"
    if assessment.emotion == "happy":
        return "bright"
    if assessment.recent_user_state and assessment.response_style == "practical":
        return "soft"
    if assessment.response_style == "practical":
        return "clear"
    if assessment.response_style == "quiet":
        return "quiet"
    return "natural"


def should_ignore_stt_text(text: str) -> bool:
    normalized = re.sub(r"[\s，。！？!?、,.…~～啊哈]+", "", text.strip().lower())
    if not normalized:
        return True
    filler_tokens = {
        "嗯",
        "嗯嗯",
        "呃",
        "呃呃",
        "额",
        "额额",
        "啊",
        "啊啊",
        "哦",
        "喔",
        "噢",
        "唔",
        "哼",
        "em",
        "emm",
        "um",
        "uh",
        "hmm",
    }
    hallucinated_silence = {
        "谢谢观看",
        "感谢观看",
        "字幕由ai生成",
        "字幕由aigenerated",
    }
    return normalized in filler_tokens or normalized in hallucinated_silence


def strip_emotion_tags(text: str) -> str:
    cleaned = re.sub(r"<\|[A-Z_]+\|>", "", text, flags=re.IGNORECASE)
    tags = "|".join(sorted(EMOTION_TAGS))
    cleaned = re.sub(
        rf"\s*[\[\(（<]({tags})[\]\)）>]\s*",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    return re.sub(r"[ \t]+", " ", cleaned).strip()


def motion_hint_from_text(text: str) -> str:
    normalized = re.sub(r"<\|([A-Z_]+)\|>", r"[\1]", text, flags=re.IGNORECASE).lower()
    for tags, motion in (
        (("joy", "happy", "love", "shy", "embarrassed"), "happy"),
        (("sad", "angry"), "sad"),
        (("sleepy",), "sleepy"),
        (("wave",), "wave"),
        (("listening",), "listening"),
        (("thinking", "serious", "confused", "neutral"), "thinking"),
        (("surprised", "surprise"), "happy"),
    ):
        if any(
            f"[{tag}]" in normalized
            or f"({tag})" in normalized
            or f"（{tag}）" in normalized
            or f"<{tag}>" in normalized
            for tag in tags
        ):
            return motion
    return ""


def estimate_speech_duration_ms(text: str) -> int:
    message = text.strip()
    if not message:
        return 0

    cjk_chars = sum(1 for char in message if "\u4e00" <= char <= "\u9fff")
    latin_words = len(re.findall(r"[A-Za-z0-9]+(?:'[A-Za-z0-9]+)?", message))
    sentence_breaks = sum(1 for char in message if char in "。！？!?;；\n")
    soft_breaks = sum(1 for char in message if char in "，、,:：")

    seconds = 0.0
    seconds += cjk_chars / 4.6
    seconds += latin_words / 2.6
    seconds += min(5.0, sentence_breaks * 0.35 + soft_breaks * 0.12)
    if cjk_chars == 0 and latin_words == 0:
        seconds = len(message) / 8.0

    return max(900, min(90_000, round(seconds * 1000)))
