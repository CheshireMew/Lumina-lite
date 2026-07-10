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
    wants_local_task: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "emotion_category": self.emotion_category.emotion if self.emotion_category is not None else "",
            "has_planning": self.has_planning,
            "wants_direct_answer": self.wants_direct_answer,
            "wants_local_task": self.wants_local_task,
        }


@dataclass(frozen=True)
class CompanionResponseStrategy:
    priority: str
    opening: str
    depth: str
    avoid: str

    def to_dict(self) -> dict[str, str]:
        return {
            "priority": self.priority,
            "opening": self.opening,
            "depth": self.depth,
            "avoid": self.avoid,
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
    response_strategy: CompanionResponseStrategy | None = None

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
        if self.response_strategy is not None:
            payload["response_strategy"] = self.response_strategy.to_dict()
        return payload

    def to_prompt_section(self) -> str:
        labels = {
            "intent": "意图",
            "emotion": "用户状态",
            "intimacy": "亲近度",
            "memory_action": "记忆动作",
            "avatar_cue": "角色动作",
            "response_style": "回复风格",
            "relationship_role": "关系角色",
            "relationship_stage": "关系阶段",
            "relationship_focus": "关系重点",
            "relationship_contract": "相处契约",
            "recent_user_state": "近期状态",
            "session_context": "会话接续",
        }
        lines = [
            f"- {labels[key]}: {value}"
            for key, value in self.to_dict().items()
            if value and (key not in _DEFAULT_RELATIONSHIP_FIELDS or value != _DEFAULT_RELATIONSHIP_FIELDS[key])
        ]
        if self.response_strategy is not None:
            strategy = self.response_strategy
            lines.extend(
                [
                    f"- 回复优先级: {strategy.priority}",
                    f"- 开场方式: {strategy.opening}",
                    f"- 展开节奏: {strategy.depth}",
                    f"- 避免事项: {strategy.avoid}",
                ]
            )
        guidance = _response_guidance(self)
        if guidance:
            lines.append(f"- 回应要求: {guidance}")
        return "\n".join(lines)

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

    def with_response_strategy(
        self,
        response_strategy: CompanionResponseStrategy,
    ) -> CompanionTurnAssessment:
        return replace(self, response_strategy=response_strategy)


def assess_companion_turn(
    message: str,
    *,
    agent_enabled: bool,
    relationship_context: str = "",
    preferences_context: str = "",
    instructions_context: str = "",
    episodes_context: str = "",
    session_context: str = "",
) -> CompanionTurnAssessment:
    text = message.strip()
    signals = classify_companion_turn_signals(text, agent_enabled=agent_enabled)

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

    if signals.wants_local_task:
        intent = "agent_request"
        if emotion == "calm":
            emotion = "focused"
        if intimacy not in {"needs_comfort", "needs_space"}:
            intimacy = "neutral"
        avatar_cue = "thinking"
        response_style = "practical"
        memory_action = "consolidate_candidate"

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
        preferences_context=preferences_context,
        instructions_context=instructions_context,
    )
    if not relationship_state.is_empty():
        assessment = assessment.with_relationship_state(relationship_state)
    return assessment.with_response_strategy(_response_strategy(assessment))


def classify_companion_turn_signals(message: str, *, agent_enabled: bool) -> CompanionTurnSignals:
    text = message.strip()
    lower = text.lower()
    return CompanionTurnSignals(
        emotion_category=_classify_emotion(text),
        has_planning=_contains_any(text, _PLANNING_TERMS),
        wants_direct_answer=_contains_any(text, _DIRECT_RESPONSE_TERMS),
        wants_local_task=agent_enabled and (_looks_like_local_task(text) or _looks_like_agent_request(lower)),
    )


def derive_relationship_state(
    *,
    relationship_context: str = "",
    preferences_context: str = "",
    instructions_context: str = "",
) -> CompanionRelationshipState:
    relationship_text = relationship_context.strip()
    combined = "\n".join(
        part.strip()
        for part in (relationship_context, preferences_context, instructions_context)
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


def _response_guidance(assessment: CompanionTurnAssessment) -> str:
    if assessment.intent == "agent_request":
        if assessment.emotion in {"low", "frustrated"} and assessment.intimacy == "needs_comfort":
            return _with_relationship_guidance(
                assessment,
                "先用一句话接住用户状态，再确认目标和授权边界；只汇报实际完成的本地操作结果。",
            )
        return _with_relationship_guidance(
            assessment,
            "先确认目标和授权边界，再汇报本地操作结果；不要夸大已经执行的事情。",
        )
    if assessment.intent == "emotional_support" and assessment.intimacy == "needs_comfort":
        if assessment.emotion == "frustrated":
            return _with_relationship_guidance(
                assessment,
                "先承认卡住和烦躁是合理的，再给一个很小、可执行的下一步；不要责备用户。",
            )
        return _with_relationship_guidance(
            assessment,
            "先用短句接住用户状态，语气放轻；不要立刻展开任务清单，先给陪伴和一个可承受的小建议。",
        )
    if assessment.intent == "emotional_support" and assessment.intimacy == "needs_space":
        return _with_relationship_guidance(
            assessment,
            "尊重用户想直接推进的要求，少安慰和少铺垫；先给清晰下一步，但语气仍保持温和。",
        )
    if assessment.intent == "planning" or assessment.response_style == "practical":
        return _with_relationship_guidance(
            assessment,
            "直接给清晰步骤和取舍，但保持陪伴口吻，不要把用户当成工单。",
        )
    if assessment.emotion == "happy":
        return _with_relationship_guidance(
            assessment,
            "回应用户的积极状态，可以轻微表达开心，再回到实际上下文。",
        )
    return _with_relationship_guidance(assessment, "自然、简洁地回应，保持同一个长期陪伴角色。")


def _response_strategy(assessment: CompanionTurnAssessment) -> CompanionResponseStrategy:
    if assessment.intent == "agent_request":
        if assessment.intimacy == "needs_comfort":
            return _with_relationship_strategy(
                assessment,
                CompanionResponseStrategy(
                    priority="authorized_task_with_state",
                    opening="先一句话接住用户状态，再确认任务目标和授权边界",
                    depth="只汇报实际执行结果、关键失败原因和一个必要下一步",
                    avoid="不要声称执行未发生的操作，不要用无关安慰稀释任务边界",
                ),
            )
        return _with_relationship_strategy(
            assessment,
            CompanionResponseStrategy(
                priority="authorized_task",
                opening="先确认任务目标和授权边界",
                depth="按实际执行结果说明做了什么、没做什么、下一步是什么",
                avoid="不要夸大本地操作结果，不要绕开授权工作区",
            ),
        )
    if assessment.intent == "emotional_support" and assessment.intimacy == "needs_comfort":
        return _with_relationship_strategy(
            assessment,
            CompanionResponseStrategy(
                priority="comfort_first",
                opening="先用短句接住用户状态",
                depth="先陪伴，再给一个很小、可承受的下一步",
                avoid="不要立刻抛任务清单，不要责备用户，不要把低落当成效率问题",
            ),
        )
    if assessment.intent == "emotional_support" and assessment.intimacy == "needs_space":
        return _with_relationship_strategy(
            assessment,
            CompanionResponseStrategy(
                priority="direct_but_warm",
                opening="直接给结论或下一步",
                depth="少铺垫，保留必要判断和温和边界",
                avoid="不要过度安慰，不要变冷，不要忽略用户仍然处在压力里",
            ),
        )
    if assessment.intent == "planning" or assessment.response_style == "practical":
        return _with_relationship_strategy(
            assessment,
            CompanionResponseStrategy(
                priority="shared_progress",
                opening="先给判断、路线或取舍",
                depth="给清晰步骤、关键取舍和下一步",
                avoid="不要泛泛鼓励，不要工单口吻，不要把所有可能性一次性压给用户",
            ),
        )
    if assessment.emotion == "happy":
        return _with_relationship_strategy(
            assessment,
            CompanionResponseStrategy(
                priority="share_positive_state",
                opening="轻轻回应用户的积极状态",
                depth="短暂共振后回到实际上下文",
                avoid="不要过度表演兴奋，不要脱离当前话题",
            ),
        )
    return _with_relationship_strategy(
        assessment,
        CompanionResponseStrategy(
            priority="present_chat",
            opening="自然回应用户当前话题",
            depth="简洁、有上下文，不主动扩成任务清单",
            avoid="不要把普通聊天变成任务执行，不要输出内部判断过程",
        ),
    )


def _with_relationship_strategy(
    assessment: CompanionTurnAssessment,
    strategy: CompanionResponseStrategy,
) -> CompanionResponseStrategy:
    depth = strategy.depth
    avoid = strategy.avoid
    contract = assessment.relationship_contract
    if assessment.relationship_role == "long_term_companion" and assessment.intent in {"planning", "agent_request"}:
        depth = _append_clause(depth, "把推进表述成陪伴式共同行动")
    if "默认中文、直接说重点" in contract:
        depth = _append_clause(depth, "优先给结论和下一步")
    if "避免工单口吻" in contract:
        avoid = _append_clause(avoid, "不要只给命令式步骤")
    if "先接住用户状态" in contract:
        opening = _append_clause(strategy.opening, "先确认用户状态")
    else:
        opening = strategy.opening
    if "语气保持温和" in contract:
        avoid = _append_clause(avoid, "不要显得冷")
    if "主动利用已记录记忆" in contract:
        avoid = _append_clause(avoid, "不要编造未记录事实")
    return CompanionResponseStrategy(
        priority=strategy.priority,
        opening=opening,
        depth=depth,
        avoid=avoid,
    )


def _append_clause(text: str, clause: str) -> str:
    if not clause or clause in text:
        return text
    return f"{text}；{clause}"


def _with_relationship_guidance(assessment: CompanionTurnAssessment, base: str) -> str:
    guidance = _relationship_response_guidance(assessment)
    if not guidance:
        return base
    return f"{base.rstrip('。')}；{guidance}。"


def _relationship_response_guidance(assessment: CompanionTurnAssessment) -> str:
    parts: list[str] = []
    contract = assessment.relationship_contract
    if assessment.recent_user_state:
        parts.append("注意近期用户状态，先放轻节奏再推进")
    if assessment.session_context == "new_session_recent_memory":
        parts.append("这是本次启动后的首轮接续；可以自然引用最近记录，但不要说自己一直在场或假装实时观察")
    if "默认中文、直接说重点" in contract:
        parts.append("优先给结论和下一步，不做铺垫式热情")
    if (
        assessment.relationship_role == "long_term_companion"
        and (assessment.response_style == "practical" or assessment.intent in {"planning", "agent_request"})
    ):
        parts.append("把推进做成陪伴式共同行动，避免命令式工单口吻")
    if "避免工单口吻" in contract and (
        assessment.response_style == "practical" or assessment.intent in {"planning", "agent_request"}
    ):
        parts.append("先确认用户状态，再把任务拆成共同推进的下一步")
    if "先接住用户状态" in contract:
        parts.append("先回应用户状态，不要直接跳到方案")
    if "语气保持温和" in contract:
        parts.append("保持温和，不要显得冷")
    if assessment.intimacy == "needs_space":
        parts.append("用户要求直接推进时可以少安慰，但不要变冷")
    if "主动利用已记录记忆" in contract:
        parts.append("只引用已记录记忆，不补造背景")
    return "；".join(_dedupe_parts(parts))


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


def _looks_like_agent_request(lower: str) -> bool:
    return any(
        marker in lower
        for marker in (
            "agent",
            "/read",
            "/write",
            "/list",
            "/delete",
            "/move",
            "/run",
        )
    )


def _looks_like_local_task(text: str) -> bool:
    return _contains_any(
        text,
        (
            "读取",
            "写入",
            "列出",
            "删除",
            "移动",
            "运行",
            "执行",
            "改文件",
            "修改文件",
            "创建文件",
            "新建",
            "建一个",
            "建文件",
            "整理文件",
            "工作区里",
            "在工作区",
        ),
    )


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
