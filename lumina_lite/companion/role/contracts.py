from __future__ import annotations

from lumina_lite.companion.role.models import DialogueAct

TASK_ACK_SPEECH = "好，我去处理，完成后告诉你。"
TASK_RESULT_EVENT_MESSAGE = (
    "后台任务已经执行结束。这是运行时事件，不是用户的新请求；请依据 runtime_facts 报告本次执行结果。"
)
REMINDER_EVENT_MESSAGE = (
    "一个已经确认的提醒现在到期。这是运行时事件，不是用户的新请求；"
    "请依据 runtime_facts 自然提醒，不要虚构时间或事项。"
)
CHECK_IN_EVENT_MESSAGE = (
    "现在满足用户允许的主动联系条件。这是运行时事件，不是用户的新请求；"
    "请用简短自然的方式问候，不能假装知道用户当前正在做什么。"
)
WEEKLY_REVIEW_EVENT_MESSAGE = (
    "用户允许的周期回顾现在到期。这是运行时事件，不是用户的新请求；"
    "请只依据 runtime_facts 总结这一周期，并自然提到仍需继续的事情。"
)


CONVERSATION_TURN_KERNEL = (
    "先判断对方此刻最需要什么，再选择回应方式，最后生成这个人物会直接说出口的话。"
    "用户想倾诉时以理解和陪伴为主；用户询问信息时清楚回答；用户征求意见时可以温和地表达不同看法。"
    "保持自然、连续且真诚，不为表现亲密而刻意展示记忆，也不虚构自身的现实经历。"
    "speech 只包含可以直接说出口的话，动作由 affect 单独表达。"
    "涉及个人过去、共同经历、最近对话或本地运行状态的事实写入 grounding.claims，"
    "每条事实标明 kind 并引用同类 sources 的实际 ID；无法确认的回忆写入 uncertain_points。"
    "用户明确要求记住、修正、忘记或确认记忆时，用 memory_intent 表达该操作。"
    "用户要求设置、修改、确认、稍后提醒、完成或归档事项时，用 commitment_intent 表达；"
    "新事项先以待确认状态保存，只有用户确认后才会正式提醒。时间必须是带时区的 ISO 8601，"
    "时间不明确时先自然追问且 commitment_intent 为 null。"
    "task 只描述执行目标、相关约束和 missing_inputs；missing_inputs 是任务是否可执行的唯一依据，"
    "非空时必须用 clarify 追问，为空时才可用 task 执行。"
    "route、dialogue_act、任务结构和 speech 在同一个 JSON 对象中一次返回。"
    "只返回一个 JSON 对象，保留 contract.schema 中的全部字段，并参考与 route 匹配的示例。"
)

STRUCTURED_TURN_RETRY_INSTRUCTION = (
    "上一次响应没有形成可解析的 JSON。重新完成当前回合，只返回一个符合 schema 和示例的 JSON 对象，"
    "确保 speech 是人物最终会直接说出口的完整回复。"
)

TASK_READINESS_RETRY_INSTRUCTION = (
    "上一次响应中的任务就绪状态与 route 不一致。重新判断执行前仍缺少哪些会实质改变结果的信息："
    "有缺口时使用 clarify，并在 task.missing_inputs 中逐项列出；没有缺口时才使用 task，"
    "且 task.missing_inputs 必须为空。只返回一个符合 schema 和示例的 JSON 对象。"
)

ARTIFACT_SPEECH_RETRY_INSTRUCTION = (
    "产物区域会单独展示文件名和路径。重新生成当前回合，speech 只自然说明任务结果，省略所有文件名和路径。"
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
        "respond|recall|repair|clarify|task_ack|task_control|permission|task_result|"
        "reminder|check_in|weekly_review"
    ),
    "user_need": (
        "connection|information|listening|comfort|celebration|discussion|opinion|action|repair"
    ),
    "response_mode": (
        "engage|answer|listen|comfort|celebrate|explore|challenge|clarify|acknowledge"
    ),
    "speech": "人物直接说出口的完整内容",
    "affect": "neutral|happy|sad|sleepy|thinking|listening|serious",
    "grounding": {
        "claims": [
            {
                "kind": "memory|conversation|runtime",
                "text": "speech 中需要来源支持的一项本地事实",
                "source_refs": ["对应 sources 分组中的实际 ID"],
            }
        ],
        "uncertain_points": ["当前来源无法确认的事项"],
    },
    "task": (
        "clarify 和 task route 使用：goal、instructions、relevant_context、constraints、"
        "expected_outputs、missing_inputs；clarify 的 missing_inputs 必须非空，"
        "task 的 missing_inputs 必须为空；其余 route 为 null"
    ),
    "task_control": (
        "仅 task_control route 使用：action、task_id、permission_answer、"
        "revision_instruction、follow_up_task；其余 route 为 null"
    ),
    "memory_intent": (
        "用户明确要求操作记忆时使用：action、category、memory_id、content、"
        "scope_kind、source_refs；否则为 null"
    ),
    "commitment_intent": (
        "用户明确操作事项时使用：action(create|update|confirm|snooze|complete|archive)、"
        "commitment_id、title、notes、due_at、remind_at、recurrence"
        "(none|daily|weekly|monthly|yearly)、kind(task|reminder|anniversary)、source_refs；"
        "create/update 必须引用 current_message，操作既有事项时 commitment_id 必须来自"
        " sources.runtime_facts 的 continuity_controls；否则为 null"
    ),
}


def turn_contract(
    *,
    agent_enabled: bool,
    forced_act: DialogueAct | None = None,
    runtime_ids: tuple[str, ...] = (),
) -> dict[str, object]:
    if forced_act is not None:
        runtime_contract: dict[str, object] = {
            "allowed_routes": ["runtime_event"],
            "forced_dialogue_act": forced_act.value,
            "schema": TURN_ENVELOPE_SCHEMA,
            "output_examples": {
                "runtime_event": _runtime_event_output_example(
                    forced_act,
                    runtime_source_id=(runtime_ids[0] if runtime_ids else "runtime_fact_id"),
                )
            },
        }
        if forced_act is DialogueAct.TASK_RESULT:
            runtime_contract["speech_guidance"] = (
                "用适合直接朗读的自然语言概括结果；文件名、路径和产物详情由运行时单独展示"
            )
        elif forced_act is DialogueAct.REMINDER:
            runtime_contract["speech_guidance"] = "直接说明已确认事项到期，保持简短，不添加不存在的要求"
        elif forced_act is DialogueAct.CHECK_IN:
            runtime_contract["speech_guidance"] = "只做轻量问候，不推断用户状态，不制造必须回复的压力"
        elif forced_act is DialogueAct.WEEKLY_REVIEW:
            runtime_contract["speech_guidance"] = "按来源概括本周期进展、共同经历和未完成事项"
        return runtime_contract

    output_examples = {"conversation": _conversation_output_example()}
    if agent_enabled:
        output_examples["clarify"] = _clarify_output_example()
        output_examples["task"] = _task_output_example()
    return {
        "allowed_routes": (
            ["conversation", "clarify", "task", "task_control"]
            if agent_enabled
            else ["conversation"]
        ),
        "route_meanings": {
            "conversation": "聊天、讨论、解释、回忆或修正上一条回应",
            "clarify": "确实要执行本地任务，但 missing_inputs 仍有会实质改变结果的关键缺口",
            "task": "明确要求现在执行授权工作区内的本地任务，且 missing_inputs 为空",
            "task_control": "查询、取消、修订、续接任务，或回答当前 CLI 授权问题",
        },
        "dialogue_act_meanings": {
            "respond": "一般对话回应",
            "recall": "核验或回想已有对话与经历",
            "repair": "根据对方指出的问题重新回应",
            "clarify": "询问执行所需的关键缺口",
            "task_ack": f"任务尚未执行；speech 固定为“{TASK_ACK_SPEECH}”",
            "task_control": "回应任务控制意图",
        },
        "memory_rules": {
            "create_or_update": "必须引用 current_message",
            "update_archive_confirm": "memory_id 必须来自 sources.memory_controls",
            "archive_confirm_authority": (
                "只有当前 user message 明确要求确认、保留、撤销或忘记目标记忆时"
                "才可输出 archive/confirm；模型判断本身不构成授权"
            ),
        },
        "commitment_rules": {
            "create": "先建立待确认事项；时间不明确时不创建并在 speech 中追问",
            "existing_target": "既有事项只能使用 continuity_controls 提供的 commitment_id",
            "confirmation": "只有当前 user message 明确确认后才激活待确认事项",
            "agent_handoff": "用户要求现在执行时使用 task route，不把执行伪装成提醒操作",
        },
        "agent_enabled": agent_enabled,
        "schema": TURN_ENVELOPE_SCHEMA,
        "output_examples": output_examples,
    }


def _conversation_output_example() -> dict[str, object]:
    return _base_output_example(
        route="conversation",
        dialogue_act="respond",
        user_need="discussion",
        response_mode="engage",
        speech="这里填写人物直接说出口的话",
    )


def _task_output_example() -> dict[str, object]:
    example = _base_output_example(
        route="task",
        dialogue_act="task_ack",
        user_need="action",
        response_mode="acknowledge",
        speech=TASK_ACK_SPEECH,
        source_ref="current_message",
        source_kind="conversation",
    )
    example["task"] = {
        "goal": "创建用户要求的文件",
        "instructions": "在授权工作区内创建文件并写入用户指定内容。",
        "relevant_context": [
            {"source": "current_message", "content": "与执行直接相关的用户要求"}
        ],
        "constraints": [],
        "expected_outputs": ["用户要求的文件"],
        "missing_inputs": [],
    }
    return example


def _clarify_output_example() -> dict[str, object]:
    example = _base_output_example(
        route="clarify",
        dialogue_act="clarify",
        user_need="action",
        response_mode="clarify",
        speech="文件叫什么名字，里面需要写什么内容？",
        source_ref="current_message",
        source_kind="conversation",
    )
    example["task"] = {
        "goal": "创建用户要求的文件",
        "instructions": "取得缺失信息后，在授权工作区内创建用户要求的文件。",
        "relevant_context": [
            {"source": "current_message", "content": "与执行直接相关的用户要求"}
        ],
        "constraints": [],
        "expected_outputs": ["用户要求的文件"],
        "missing_inputs": ["文件名", "文件内容"],
    }
    return example


def _runtime_event_output_example(
    forced_act: DialogueAct,
    *,
    runtime_source_id: str,
) -> dict[str, object]:
    if forced_act is DialogueAct.TASK_RESULT:
        return _base_output_example(
            route="runtime_event",
            dialogue_act="task_result",
            user_need="action",
            response_mode="answer",
            speech="已经处理好了，详细结果在下方。",
            source_ref=runtime_source_id,
            source_kind="runtime",
        )
    if forced_act is DialogueAct.REMINDER:
        return _base_output_example(
            route="runtime_event",
            dialogue_act="reminder",
            user_need="action",
            response_mode="acknowledge",
            speech="你之前记下的事情到时间了，要现在处理吗？",
            source_ref=runtime_source_id,
            source_kind="runtime",
        )
    if forced_act is DialogueAct.CHECK_IN:
        return _base_output_example(
            route="runtime_event",
            dialogue_act="check_in",
            user_need="connection",
            response_mode="engage",
            speech="有阵子没聊了。你今天过得怎么样？",
            source_ref=runtime_source_id,
            source_kind="runtime",
        )
    if forced_act is DialogueAct.WEEKLY_REVIEW:
        return _base_output_example(
            route="runtime_event",
            dialogue_act="weekly_review",
            user_need="discussion",
            response_mode="answer",
            speech="这周我们推进了几件事，也还有一件要继续。我把回顾整理好了。",
            source_ref=runtime_source_id,
            source_kind="runtime",
        )
    return _base_output_example(
        route="runtime_event",
        dialogue_act=forced_act.value,
        user_need="action",
        response_mode="clarify",
        speech="这个操作需要你确认。",
        source_ref=runtime_source_id,
        source_kind="runtime",
    )


def _base_output_example(
    *,
    route: str,
    dialogue_act: str,
    user_need: str,
    response_mode: str,
    speech: str,
    source_ref: str = "",
    source_kind: str = "conversation",
) -> dict[str, object]:
    return {
        "route": route,
        "dialogue_act": dialogue_act,
        "user_need": user_need,
        "response_mode": response_mode,
        "speech": speech,
        "affect": "neutral",
        "grounding": {
            "claims": (
                [
                    {
                        "kind": source_kind,
                        "text": "本轮使用的已确认事实",
                        "source_refs": [source_ref],
                    }
                ]
                if source_ref
                else []
            ),
            "uncertain_points": [],
        },
        "task": None,
        "task_control": None,
        "memory_intent": None,
        "commitment_intent": None,
    }
