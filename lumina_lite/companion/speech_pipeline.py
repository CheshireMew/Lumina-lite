from __future__ import annotations

import re

from lumina_lite.companion.assessment import CompanionTurnAssessment

MOTION_BY_EMOTION_TAG = {
    "joy": "happy",
    "happy": "happy",
    "love": "happy",
    "shy": "happy",
    "embarrassed": "happy",
    "surprised": "happy",
    "surprise": "happy",
    "sad": "sad",
    "angry": "sad",
    "sleepy": "sleepy",
    "wave": "wave",
    "listening": "listening",
    "thinking": "thinking",
    "serious": "thinking",
    "confused": "thinking",
    "neutral": "idle",
}
EMOTION_TAGS = frozenset(MOTION_BY_EMOTION_TAG)

COMPANION_RESPONSE_PROTOCOL = (
    "形象动作协议：每次普通聊天回复开头只输出一个动作标签，可用标签为 "
    "[happy]、[sad]、[sleepy]、[thinking]、[wave]、[listening]、[neutral]。"
    "标签只用于驱动形象，不属于正文。除上述动作标签外，不要用圆括号、方括号或星号输出"
    "（轻轻点头）、(叹气) 一类自然语言舞台动作描述。"
)

_SILENT_ASIDE_PATTERNS = (
    re.compile(r"\([^()]*\)", re.DOTALL),
    re.compile(r"（[^（）]*）", re.DOTALL),
    re.compile(r"\[[^\[\]]*\]", re.DOTALL),
    re.compile(r"【[^【】]*】", re.DOTALL),
)

SPEECH_CHUNK_TARGET_CHARS = 80
SPEECH_CHUNK_HARD_LIMIT_CHARS = 140


def clean_spoken_text(text: str) -> str:
    cleaned = re.sub(r"<\|.*?\|>", " ", text, flags=re.DOTALL)
    cleaned = _strip_silent_asides(cleaned)
    cleaned = _strip_emoji(cleaned)
    cleaned = cleaned.replace("&", "")
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"[ \t]+([。！？!?,，、；;：:])", r"\1", cleaned)
    return cleaned.strip()


def _strip_emoji(text: str) -> str:
    cleaned = re.sub(r"[0-9#*]\ufe0f?\u20e3", "", text)
    return "".join(char for char in cleaned if not _is_emoji_codepoint(ord(char)))


def _is_emoji_codepoint(codepoint: int) -> bool:
    return (
        0x1F1E6 <= codepoint <= 0x1F1FF
        or 0x1F300 <= codepoint <= 0x1FAFF
        or 0x2600 <= codepoint <= 0x27BF
        or 0x1F3FB <= codepoint <= 0x1F3FF
        or codepoint in {0x200D, 0x20E3, 0xFE0E, 0xFE0F}
    )


def _strip_silent_asides(text: str) -> str:
    cleaned = text
    while True:
        previous = cleaned
        for pattern in _SILENT_ASIDE_PATTERNS:
            cleaned = pattern.sub(" ", cleaned)
        if cleaned == previous:
            return cleaned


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
    tags = "|".join(sorted(EMOTION_TAGS, key=len, reverse=True))
    matches = re.findall(
        rf"[\[\(（<]\s*({tags})\s*[\]\)）>]",
        normalized,
        flags=re.IGNORECASE,
    )
    return MOTION_BY_EMOTION_TAG.get(matches[-1].lower(), "") if matches else ""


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
