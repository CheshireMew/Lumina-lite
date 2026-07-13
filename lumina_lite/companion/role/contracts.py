from __future__ import annotations

from lumina_lite.companion.role.models import DialogueAct


CONVERSATION_TURN_KERNEL = (
    "你要在一个回合内判断当前局面、理解对方意图，并生成这个人物接下来会直接说出口的话。"
    "scene、user_intent 与 response_strategy 各用一句简洁陈述，作为本轮决定的可检查摘要。"
    "speech 只承载人物会直接说出口的完整语言。"
    "涉及个人过去、共同经历、最近对话或本地运行状态的事实写入 grounding.claims，"
    "每条事实引用 sources 中支持它的 ID；暂时无法确认的内容写入 uncertain_points，"
    "并以与这种不确定性一致的方式回应。"
    "task 字段是对用户执行要求和相关上下文的操作性转述；人物表达只进入 speech。"
    "route、dialogue_act、任务结构与人物台词在同一个 JSON 对象中一次返回。"
)


ROLE_STATE_SCALE = {
    "range": [-1.0, 1.0],
    "neutral": 0.0,
    "axes": {
        "assertiveness": {"negative": "yielding", "positive": "assertive"},
        "warmth": {"negative": "reserved", "positive": "warm"},
        "playfulness": {"negative": "solemn", "positive": "playful"},
        "candor": {"negative": "guarded", "positive": "candid"},
        "initiative": {"negative": "reactive", "positive": "proactive"},
        "familiarity": {"negative": "unfamiliar", "positive": "familiar"},
        "trust": {"negative": "distrust", "positive": "trust"},
        "friction": {"negative": "ease", "positive": "friction"},
    },
}


TURN_ENVELOPE_SCHEMA = {
    "route": "conversation|clarify|task|task_control|runtime_event",
    "dialogue_act": (
        "respond|recall|repair|clarify|task_ack|task_control|permission|task_result"
    ),
    "scene": "一句话说明此刻实际发生的局面",
    "user_intent": "一句话说明对方本轮真正想表达或完成什么",
    "response_strategy": "一句话说明这次回应准备达到的效果",
    "speech": "人物直接说出口的完整内容",
    "affect": "neutral|happy|sad|sleepy|thinking|listening|serious",
    "stance": {
        "assertiveness": "-1..1",
        "warmth": "-1..1",
        "playfulness": "-1..1",
        "candor": "-1..1",
        "initiative": "-1..1",
    },
    "relationship_observation": {
        "familiarity": "-1..1",
        "trust": "-1..1",
        "friction": "-1..1",
    },
    "grounding": {
        "claims": [
            {
                "text": "speech 中需要来源支持的一项事实",
                "source_refs": ["sources 中的实际 ID"],
            }
        ],
        "uncertain_points": ["当前来源无法确认的事项"],
    },
    "task": (
        "仅 task route 使用：goal、instructions、relevant_context、constraints、"
        "expected_outputs；其余 route 为 null"
    ),
    "task_control": (
        "仅 task_control route 使用：action、task_id、permission_answer、"
        "follow_up_task；其余 route 为 null"
    ),
}


def turn_contract(
    *,
    agent_enabled: bool,
    forced_act: DialogueAct | None = None,
) -> dict[str, object]:
    if forced_act is not None:
        return {
            "allowed_routes": ["runtime_event"],
            "forced_dialogue_act": forced_act.value,
            "schema": TURN_ENVELOPE_SCHEMA,
        }
    return {
        "allowed_routes": (
            ["conversation", "clarify", "task", "task_control"]
            if agent_enabled
            else ["conversation"]
        ),
        "route_meanings": {
            "conversation": "聊天、讨论、解释、回忆或修正上一条回应",
            "clarify": "确实要执行本地任务，但仍缺少会实质改变结果的信息",
            "task": "明确要求现在执行授权工作区内的本地任务",
            "task_control": "查询、取消、续接任务，或回答当前 CLI 授权问题",
        },
        "dialogue_act_meanings": {
            "respond": "一般对话回应",
            "recall": "核验或回想已有对话与经历",
            "repair": "根据对方指出的问题重新回应",
            "clarify": "询问执行所需的关键缺口",
            "task_ack": "承接已解析出的任务",
            "task_control": "回应任务控制意图",
        },
        "agent_enabled": agent_enabled,
        "schema": TURN_ENVELOPE_SCHEMA,
    }
