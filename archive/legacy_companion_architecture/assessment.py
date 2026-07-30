from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class CompanionRelationshipState:
    role: str = "companion"
    stage: str = "new"
    focus: str = ""
    contract: str = ""

    def is_empty(self) -> bool:
        return (
            self.role == "companion"
            and self.stage == "new"
            and not self.focus
            and not self.contract
        )


@dataclass(frozen=True)
class EmotionCategory:
    emotion: str
    terms: tuple[str, ...]
    intent: str
    intimacy: str
    avatar_cue: str
    response_style: str
    memory_action: str = "append_raw"


@dataclass(frozen=True)
class CompanionTurnSignals:
    emotion_category: EmotionCategory | None
    has_planning: bool
    wants_direct_answer: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "emotion_category": self.emotion_category.emotion if self.emotion_category is not None else "",
            "has_planning": self.has_planning,
            "wants_direct_answer": self.wants_direct_answer,
        }


@dataclass(frozen=True)
class CompanionTurnAssessment:
    intent: str
    emotion: str
    intimacy: str
    memory_action: str
    avatar_cue: str
    response_style: str
    relationship_role: str = "companion"
    relationship_stage: str = "new"
    relationship_focus: str = ""
    relationship_contract: str = ""
    recent_user_state: str = ""
    session_context: str = ""
    turn_signals: CompanionTurnSignals | None = None

    def to_dict(self) -> dict[str, str]:
        return {
            "intent": self.intent,
            "emotion": self.emotion,
            "intimacy": self.intimacy,
            "memory_action": self.memory_action,
            "avatar_cue": self.avatar_cue,
            "response_style": self.response_style,
            "relationship_role": self.relationship_role,
            "relationship_stage": self.relationship_stage,
            "relationship_focus": self.relationship_focus,
            "relationship_contract": self.relationship_contract,
            "recent_user_state": self.recent_user_state,
            "session_context": self.session_context,
        }

    def to_event_payload(self) -> dict[str, object]:
        payload: dict[str, object] = dict(self.to_dict())
        if self.turn_signals is not None:
            payload["signals"] = self.turn_signals.to_dict()
        return payload

    def with_relationship_state(
        self,
        relationship_state: CompanionRelationshipState,
    ) -> CompanionTurnAssessment:
        return replace(
            self,
            relationship_role=relationship_state.role,
            relationship_stage=relationship_state.stage,
            relationship_focus=relationship_state.focus,
            relationship_contract=relationship_state.contract,
        )

def assess_companion_turn(
    message: str,
    *,
    relationship_context: str = "",
    user_profile_context: str = "",
    episodes_context: str = "",
    session_context: str = "",
) -> CompanionTurnAssessment:
    text = message.strip()
    signals = classify_companion_turn_signals(text)

    intent = "chat"
    emotion = "calm"
    intimacy = "warm"
    memory_action = "append_raw"
    avatar_cue = "soft_nod"
    response_style = "gentle"

    if signals.emotion_category is not None:
        intent = signals.emotion_category.intent
        emotion = signals.emotion_category.emotion
        intimacy = signals.emotion_category.intimacy
        memory_action = signals.emotion_category.memory_action
        avatar_cue = signals.emotion_category.avatar_cue
        response_style = signals.emotion_category.response_style
    elif signals.has_planning:
        intent = "planning"
        emotion = "focused"
        intimacy = "warm"
        avatar_cue = "thinking"
        response_style = "practical"
        memory_action = "consolidate_candidate"

    if signals.wants_direct_answer and intent == "emotional_support":
        intimacy = "needs_space"
        avatar_cue = "thinking"
        response_style = "practical"

    assessment = CompanionTurnAssessment(
        intent=intent,
        emotion=emotion,
        intimacy=intimacy,
        memory_action=memory_action,
        avatar_cue=avatar_cue,
        response_style=response_style,
        recent_user_state=_recent_user_state(episodes_context),
        session_context=session_context,
        turn_signals=signals,
    )
    relationship_state = derive_relationship_state(
        relationship_context=relationship_context,
        user_profile_context=user_profile_context,
    )
    if not relationship_state.is_empty():
        assessment = assessment.with_relationship_state(relationship_state)
    return assessment


def assessment_for_agent_task(
    assessment: CompanionTurnAssessment,
) -> CompanionTurnAssessment:
    updated = replace(
        assessment,
        intent="agent_request",
        emotion="focused" if assessment.emotion == "calm" else assessment.emotion,
        intimacy=(
            assessment.intimacy
            if assessment.intimacy in {"needs_comfort", "needs_space"}
            else "neutral"
        ),
        memory_action="consolidate_candidate",
        avatar_cue="thinking",
        response_style="practical",
    )
    return updated


def classify_companion_turn_signals(message: str) -> CompanionTurnSignals:
    text = message.strip()
    return CompanionTurnSignals(
        emotion_category=_classify_emotion(text),
        has_planning=_contains_any(text, _PLANNING_TERMS),
        wants_direct_answer=_contains_any(text, _DIRECT_RESPONSE_TERMS),
    )


def derive_relationship_state(
    *,
    relationship_context: str = "",
    user_profile_context: str = "",
) -> CompanionRelationshipState:
    relationship_text = relationship_context.strip()
    combined = "\n".join(
        part.strip()
        for part in (relationship_context, user_profile_context)
        if part.strip()
    )
    if not combined:
        return CompanionRelationshipState()

    role = "long_term_companion" if _contains_any(combined, _LONG_TERM_COMPANION_TERMS) else "companion"
    stage = "established" if relationship_text else "new"

    focus_parts: list[str] = []
    if _contains_any(combined, _PROJECT_COMPANION_TERMS):
        focus_parts.append("用户正在把 Lumina Lite 建成有记忆、有温度的 AI 虚拟伴侣")
    elif _contains_any(combined, _COMPANION_GOAL_TERMS):
        focus_parts.append("用户重视有记忆、有温度的长期陪伴")
    if role == "long_term_companion":
        focus_parts.append("以长期伙伴身份承接上下文")

    contract_parts: list[str] = []
    if _contains_any(combined, _DIRECT_STYLE_TERMS):
        contract_parts.append("默认中文、直接说重点")
    if _contains_any(combined, _BOUNDARY_TERMS):
        contract_parts.append("重要任务先解释边界")
    if role == "long_term_companion":
        contract_parts.append("功能服务于长期陪伴，不把用户当成工单")
    if _contains_any(combined, _MEMORY_TERMS):
        contract_parts.append("主动利用已记录记忆，但不要编造未记录事实")
    if _contains_any(combined, _WORK_ORDER_FEEDBACK_TERMS):
        contract_parts.append("避免工单口吻，先确认用户状态再推进")
    if _contains_any(combined, _EMOTIONAL_MISS_FEEDBACK_TERMS):
        contract_parts.append("先接住用户状态，再给建议或步骤")
    if _contains_any(combined, _COLD_TONE_FEEDBACK_TERMS):
        contract_parts.append("语气保持温和，不要显得冷")

    return CompanionRelationshipState(
        role=role,
        stage=stage,
        focus="；".join(_dedupe_parts(focus_parts)),
        contract="；".join(_dedupe_parts(contract_parts)),
    )


def _recent_user_state(text: str) -> str:
    states: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("用户状态："):
            states.append(line.removeprefix("用户状态：").strip())
    return "；".join(_dedupe_parts(states[-2:]))


def _contains_any(text: str, terms: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(term in text or term in lowered for term in terms)


def _classify_emotion(text: str) -> EmotionCategory | None:
    for category in EMOTION_CATEGORIES:
        if _contains_any(text, category.terms):
            return category
    return None


def _dedupe_parts(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        key = value.strip()
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(key)
    return result


EMOTION_CATEGORIES = (
    EmotionCategory(
        emotion="frustrated",
        terms=(
            "烦",
            "生气",
            "崩溃",
            "卡住",
            "糟糕",
        ),
        intent="emotional_support",
        intimacy="needs_comfort",
        avatar_cue="concerned",
        response_style="practical",
    ),
    EmotionCategory(
        emotion="low",
        terms=(
            "难受",
            "低落",
            "焦虑",
            "不安",
            "心慌",
            "压力大",
            "压力好大",
            "压力很大",
            "压力有点大",
            "害怕",
            "有点累",
            "很累",
            "好累",
            "太累",
            "累到",
            "累了",
            "撑不住",
            "睡不着",
            "不开心",
            "失眠",
            "tired",
            "anxious",
            "stressed",
            "overwhelmed",
        ),
        intent="emotional_support",
        intimacy="needs_comfort",
        memory_action="consolidate_candidate",
        avatar_cue="concerned",
        response_style="gentle",
    ),
    EmotionCategory(
        emotion="happy",
        terms=(
            "开心",
            "高兴",
            "太好了",
            "成功了",
        ),
        intent="chat",
        intimacy="warm",
        avatar_cue="smile",
        response_style="gentle",
    ),
)

_PLANNING_TERMS = (
    "怎么做",
    "计划",
    "方案",
    "架构",
    "路线",
    "具体",
    "下一步",
)

_DIRECT_RESPONSE_TERMS = (
    "别安慰",
    "不用安慰",
    "不要安慰",
    "别铺垫",
    "不用铺垫",
    "直接说",
    "直接给",
    "直接告诉",
    "直接做",
    "少废话",
)

_DEFAULT_RELATIONSHIP_FIELDS = {
    "relationship_role": "companion",
    "relationship_stage": "new",
    "relationship_focus": "",
    "relationship_contract": "",
}

_LONG_TERM_COMPANION_TERMS = (
    "长期伙伴",
    "虚拟伴侣",
    "长期陪伴",
    "陪伴用户",
    "陪伴我",
)

_PROJECT_COMPANION_TERMS = (
    "lumina lite",
    "lumina-lite",
    "我们这个项目",
    "这个项目",
    "ai 虚拟伴侣",
    "AI 虚拟伴侣",
)

_COMPANION_GOAL_TERMS = (
    "有记忆",
    "有温度",
    "虚拟伴侣",
    "长期陪伴",
    "长期伙伴",
)

_DIRECT_STYLE_TERMS = (
    "中文",
    "直接说重点",
    "直接",
    "少废话",
)

_BOUNDARY_TERMS = (
    "边界",
    "授权",
    "先解释",
)

_MEMORY_TERMS = (
    "有记忆",
    "记忆",
    "记得",
)

_WORK_ORDER_FEEDBACK_TERMS = (
    "太像工单",
    "像工单",
    "工单口吻",
    "命令式",
)

_EMOTIONAL_MISS_FEEDBACK_TERMS = (
    "没有接住",
    "没接住",
    "先接住",
    "先听我",
)

_COLD_TONE_FEEDBACK_TERMS = (
    "太冷",
    "有点冷",
    "冷冰冰",
)
