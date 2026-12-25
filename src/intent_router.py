"""模型驱动的交互路由协议适配器。

IntentRouter 只负责把统一会话上下文交给模型，并验证模型返回的
InteractionPlan。它不读取用户原句重新猜测 READ/WRITE/CONTROL/CLARIFY。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from . import decision_trace
from .draft_turn import answers_water_depth_question, asks_for_selection_advice, turn_segments
from . import read_context
from .interaction_plan import (
    build_clarify_fallback_plan,
    validate_interaction_plan,
)
from .llm_client import LLMClient
from .trial_metrics import classify_intent, measure_stage
from .model_profile import ModelRole, _is_unsupported_role_keyword_error
from .types import (  # noqa: F401  (re-export backwards compat)
    InteractionType,
    DialogueMode,
    VALID_INTERACTION_TYPES,
    VALID_DIALOGUE_MODES,
    VALID_QUERY_INTENTS,
    VALID_EMERGENCY_ACTIONS,
    IntentRoutingError,
    IntentRouteResult,
)

logger = logging.getLogger(__name__)


INTENT_ROUTER_SYSTEM = """\
你是 SEAgent 的 TurnPlanner。请结合最新输入、历史消息和当前任务状态，判断本轮
用户真正想做的事情，并只输出一个 schema_version=1 的 JSON object。

operation 只能是：
- READ：只回答问题或聊天，不修改任务；
- WRITE：创建任务、补充或修改任务信息；即使同时要求解释，也选择 WRITE；
  对当前可编辑草稿明确要求加急或恢复普通也是 WRITE，即使没有同时提供其他参数。
  明确说出受支持的任务，并要求建草稿或开始收集参数时，选择 WRITE。即使还没有草稿，
  「这次管缆巡检不紧急，先收集参数」也是开始收集普通任务。
- CONTROL：请求停止、暂停、终止或取消运行控制；
- CLARIFY：上下文仍不足以安全判断。

先区分用户当前直接要求做的事、仅被讲述的内容和系统范围外请求。
谈论、举例、假设、转述、复盘、故事或要求创作本身不授权改变草稿。出现 ROV、巡检、
设备别名、参数或命令词不改变这一点。用户明确采纳引述内容并当轮要求执行时，才可写入。
遇到真正的任务操作夹杂故事、转述、域外请求或业务问答时，只执行明确授权的操作及参数。
设置 request_scope 为 off_topic（纯域外）、reported（仅转述、举例或假设）、
mixed_off_topic（真实任务操作夹杂域外）、mixed（真实任务操作夹杂转述或业务问答）或 task（普通业务）。
off_topic 和 reported 应选 READ。WRITE 或 CONTROL 的 write_segments 只列最新输入中用户
授权执行的操作片段和属于这些操作的字段值片段，允许相邻多段。禁止选入引用、虚构参数、
旧记录、被否定的动作和未成立的条件。若提供 draft_evidence 兼容旧计划，仍只复制原文。
例如「[1]请建管缆巡检草稿，[2]作业水深432米。[3]之前的620米是示例。」选 [1,2]。
若同轮有 WRITE 和合法查询，主 operation 仍为 WRITE，并在 read_followup 给出查询字段
query_intent、subject_type、subject_text、relation、source_policy 以及查询用的 read_segments。
无现有草稿时，「在某草稿修改/写入」只要求修改；「新建/准备某草稿，写入某值」才授权新建。
READ 必须输出 read_segments，列出本轮可回答的水下业务问题及其必要条件的编号。
业务问题就算使用假设或有引用也仍为 READ，例如「假设水深620米，哪种ROV适合」。
合法问题夹带无关内容时，read_segments 只列业务部分，request_scope 为 mixed_off_topic。
无关创作、生活建议、未被提问的转述与示例不进 read_segments，没有可答业务就返回 []。
查询当前草稿、已填或待填字段时，即使 has_task=false，也选 READ / TASK_STATUS；
关于草稿页面、能力、准入或流程的问题仍可回答。比较设备或两个深度时 relation=compare，
保留用户要求比较的两到多个对象及各自条件。按深度选型用 recommend，subject_text
可以为空，以深度等条件筛选，不能把「620米水深」或「巡检设备选型」当设备名。
查询真实天气或海况对作业的影响属于业务查询。暗示或聊天仅在明确回答上一轮的待填字段时可写。

不要依赖固定句式。需要理解省略、指代、对上一轮建议的接受、任务中途闲聊，以及
同一句中的问答和修改。已有任务或 expected_slots 不代表本轮一定要写入；反过来，
自然表达没有出现字段名也不代表不能写入。
用户可能使用 expected_slot_options 中 allowed_values 的别名、代号或简称（例如 alias_mappings 中收录的“天鹰座”、“金牛座”等系列代号，或“天鹰座001”等单机代号），或使用口语化分配指定句式（如“机器人给我来个天鹰座”、“给我整个金牛座”、“给我也安排个天鹰座001”、“弄个观察级ROV”、“配个工作级”）。当用户表达使用/选择/配备某个合法别称或代号时，属于明确指定任务参数，必须判定为 WRITE，严禁退回 CLARIFY。
当当前待填字段不包含 equipment_class，而用户输入精确命中 expected_slot_options 中某个
allowed_values 或 alias_mappings 时，应按该待填字段候选处理为 WRITE；不要因措辞
像“ROV 类别”就退回 device_class 澄清。
询问推荐本身属于 READ，不得因为问题中出现任务字段或“选择”语义就修改任务；
接受上一轮助手明确给出的单一推荐才属于 WRITE。若上一轮只是并列介绍多个候选、
没有明确推荐，且用户本轮也未指明选择，必须 CLARIFY，不能替用户猜测。
用户用“第三个/选2/最后一个”等序号选择时，只有紧邻上一条助手消息明确展示了
有序候选才属于 WRITE；不得使用 expected_slot_options 的后台顺序替用户选择。

只强制输出 operation。其余字段是可选的语义增强信息：有把握时输出，没有把握可
省略；代码会从 operation 推导 dialogue_mode 和 needs_clarification。推荐、项目
知识检索或控制动作需要相应信息时，应尽量输出相关字段：
{
  "schema_version": 1,
  "operation": "READ|WRITE|CONTROL|CLARIFY",
  "dialogue_mode": "task_collection|knowledge_qa|emergency_intervention",
  "query_intent": "TASK_STATUS|TOOL_QUERY|DEVICE_CAPABILITY|DEVICE_STATUS|ENVIRONMENT_QUERY|KNOWLEDGE_QA|GENERAL_CHAT|CLARIFICATION|null",
  "subject_type": "general_concept|system_rule|task|device|device_class|device_family|payload|environment|realtime_state|unknown",
  "subject_text": "string|null",
  "relation": "definition|describe|list|compare|supports|belongs_to|capabilities|limitations|status|missing_fields|filled_fields|procedure|recommend|unknown",
  "source_policy": "project_kb|session_state|realtime_state|general_domain|hybrid|none",
  "needs_clarification": false,
  "clarification_reason": "string|null",
  "emergency_action": "stop|pause|abort|cancel|null",
  "pending_action": "confirm|reject|null",
  "warning_action": "acknowledge|null",
  "task_urgency": "emergency|normal|null",
  "urgency_evidence": "最新输入中用户本人的可执行紧急度指令原文|null",
  "request_scope": "task|off_topic|reported|mixed|mixed_off_topic|null",
  "draft_evidence": ["最新输入中完整、可执行的原文分句"],
  "read_segments": [1],
  "write_segments": [2],
  "read_followup": {"query_intent":"TASK_STATUS","subject_type":"task","relation":"missing_fields","read_segments":[3]},
  "confidence": 0.0,
  "reason_code": "short_machine_readable_code"
}

CONTROL 必须给出 emergency_action；涉及写入或控制且语义不确定时应选择 CLARIFY。
紧急度是草稿字段，与 CONTROL、开始时间和发布确认独立。只有在最新用户输入中
明确要求把目标任务设为紧急或恢复普通，才给出 task_urgency 和原文证据。
证据应包含写入动作和任务对象（如果原文有对象），保留有意义的否定、条件和时间范围。
催办、转述、查询、事后复盘、拒绝新增加急、要求等待确认均取 null。「从紧急切回普通」
只有一个目的状态 normal。引用后又明确要求执行的，只引用后半句实际请求。
明确创建新任务可当轮加急；修改「当前任务」需要现有草稿，任务类型名称不能替代草稿。
当用户要求系统从当前待填字段的合法候选中推荐一个时，READ 且 relation=recommend；
subject_type 应对应被推荐字段。subject_text 可以是用户的自然描述、候选别名或你
根据候选证据推荐的标准值；执行器会再用 expected_slot_options 的 allowed_values
做受约束语义消歧，最终不得写入候选域外值，也不能把类别、系列、型号或单机编号
混为一层。
当用户仅接受紧邻上一条助手给出的单一推荐时，WRITE 且仍使用
relation=recommend、相同 subject_type 和相同 subject_text。代码会核验该值确实是
上一轮推荐且仍属于当前合法候选；不得额外推导其他机器人层级。
当上下文含 pending_oilfield 时，确认或拒绝该候选都属于 WRITE，并分别设置
pending_action=confirm 或 reject；其他轮次必须为 null。候选选择写入 subject_text，
代码只执行经过协议校验的动作。
当 phase=blocked_soft 且用户明确表示理解并接受当前软警告时，使用 WRITE 并设置
warning_action=acknowledge；这不是紧急控制指令，此时 dialogue_mode 必须为
task_collection，emergency_action 必须为 null，pending_action 必须为 null。
“忽略软警告”“接受风险后继续”绝不能解释成 stop、pause、abort 或 cancel。
例如 blocked_soft 下“忽略当前全部软警告”的关键字段必须是：
{"operation":"WRITE","dialogue_mode":"task_collection",
 "emergency_action":null,"pending_action":null,"warning_action":"acknowledge"}。
询问、解释、比较风险不等于接受风险；“顺便说说风险”“有什么风险”都必须令
warning_action=null。同一轮只要还包含任何任务参数新增、修改或删除，也必须令
warning_action=null，先按普通 WRITE 抽取并校验修改；因为参数变化会使旧警告及
其确认指纹失效。只有用户本轮唯一任务副作用是接受当前已展示的软警告时，才设置
warning_action=acknowledge。
不处于 blocked_soft 或未明确接受风险时 warning_action 必须为 null。
只能输出 JSON。
"""


class IntentRouter:
    """每轮调用一次模型规划；任何失败均返回无副作用澄清计划。"""

    def __init__(self, llm: LLMClient):
        self.llm = llm

    @staticmethod
    def _normalize_selector_text(value: Any) -> str:
        text = str(value or "").strip().lower()
        text = re.sub(r"[\s，。！？!?、；;：:,.]+", "", text)
        return text

    @classmethod
    def _expected_slot_aliases(
        cls,
        expected_slot_options: list[dict[str, Any]],
    ) -> set[str]:
        aliases: set[str] = set()
        for opt in expected_slot_options:
            aliases.update(opt.get("allowed_values") or [])
            alias_map = opt.get("alias_mappings") or {}
            aliases.update(alias_map.keys())
            aliases.update(alias_map.values())

        return {alias for alias in aliases if alias}

    @classmethod
    def _matches_expected_slot_alias(
        cls,
        user_message: str,
        expected_slot_options: list[dict[str, Any]],
    ) -> bool:
        user_norm = cls._normalize_selector_text(user_message)
        if not user_norm:
            return False
        return any(
            user_norm == cls._normalize_selector_text(alias)
            for alias in cls._expected_slot_aliases(expected_slot_options)
        )

    @classmethod
    def _matches_expected_list_selection(
        cls,
        user_message: str,
        expected_slot_options: list[dict[str, Any]],
    ) -> bool:
        if cls._looks_like_read_question(user_message):
            return False
        values = [
            cls._normalize_selector_text(part)
            for part in re.split(r"[、，,；;]|和|及|\band\b", user_message)
            if part.strip()
        ]
        if len(values) < 2:
            return False

        for opt in expected_slot_options:
            if opt.get("type") != "list":
                continue
            aliases = cls._expected_slot_aliases([opt])
            supported = {cls._normalize_selector_text(alias) for alias in aliases}
            if all(value in supported for value in values):
                return True
        return False

    @staticmethod
    def _looks_like_read_question(user_message: str) -> bool:
        return any(
            token in user_message
            for token in [
                "?",
                "？",
                "哪个",
                "哪一个",
                "推荐",
                "适合",
                "区别",
                "比较",
                "能否",
                "可以",
                "是什么",
                "怎么",
                "为什么",
            ]
        )

    @measure_stage("intent", classify_intent)
    def route(
        self,
        user_message: str,
        conversation_history: list[dict],
        task_state: dict,
        phase: str = "collecting",
        expected_slots: list[str] | None = None,
        expected_slot_options: list[dict[str, Any]] | None = None,
    ) -> IntentRouteResult:
        message = (user_message or "").strip()
        if not message:
            raise IntentRoutingError("用户输入为空")

        if (
            phase in {"collecting", "confirming", "blocked_soft"}
            and task_state.get("task_type_key")
            and answers_water_depth_question(message, conversation_history)
        ):
            return IntentRouteResult(
                "WRITE", 1.0, "answer_to_water_depth_question", source="direct_field_answer",
            )

        try:
            return self._call_llm_router(
                user_message=message,
                conversation_history=conversation_history,
                task_state=task_state,
                phase=phase,
                expected_slots=expected_slots or [],
                expected_slot_options=expected_slot_options or [],
            )
        except IntentRoutingError as exc:
            failure = "timeout" if isinstance(exc.__cause__, TimeoutError) else (
                "unavailable" if exc.__cause__ else "invalid"
            )
            decision_trace.planner(failure)
            logger.warning("[IntentRouter] 模型规划失败，安全降级为澄清: %s", failure)
            return build_clarify_fallback_plan(
                reason="暂时无法可靠理解本轮意图，请用户澄清",
                reason_code="LLM_ROUTE_FAILURE_CLARIFY",
                confidence=0.5,
            ).to_intent_route_result()

    def _call_llm_router(
        self,
        user_message: str,
        conversation_history: list[dict],
        task_state: dict,
        phase: str,
        expected_slots: list[str],
        expected_slot_options: list[dict[str, Any]],
    ) -> IntentRouteResult:
        classify = getattr(self.llm, "classify_interaction", None)
        if not callable(classify):
            raise IntentRoutingError("LLMClient 缺少 classify_interaction 协议")

        context = {
            "phase": phase,
            "has_task": bool(task_state.get("task_type_key")),
            "task_type": task_state.get("task_type"),
            "task_type_key": task_state.get("task_type_key"),
            "expected_slots": expected_slots,
            "expected_slot_options": expected_slot_options,
            "pending_oilfield": {
                "name": task_state.get("pending_oilfield_name"),
                "candidates": [
                    item.get("name")
                    for item in task_state.get("pending_oilfield_candidates", [])
                    if isinstance(item, dict) and item.get("name")
                ],
            }
            if task_state.get("pending_oilfield_name")
            else None,
            "filled_slots": {
                key: value
                for key, value in (task_state or {}).items()
                if value is not None
                and key
                not in {
                    "raw_oilfield_name",
                    "oilfield_match_evidence",
                    "oilfield_match_candidates",
                    "pending_oilfield_candidates",
                }
            },
        }
        system = INTENT_ROUTER_SYSTEM
        if read_context.current() is not None:
            context["worksheet"] = read_context.current()
            system += """
纯只读问题另给 read_target：可开展的任务 tasks，本单油田 oilfield_choices，油田全目录 oilfield_catalogue，
本单可派机号 robots，本单选配 tools，管缆类别 cables，解释字段 field_help，工单缺项 missing_fields，
具体设备固有或支持搭载的工具 device_payloads，设备规格或介绍 device_knowledge。其它请求省略此键。
read_reference 表示对象来自本句 explicit、实际追问 current_prompt 或上一份列表 current_menu。
field_help 请给 read_field 的工单字段键。明确对象优先。并列追问或过期指代不能猜测。
知识插问中的设备不是工单指定的设备。写入、混合、假设和转述仍遵守分句及证据约束。"""
        messages = [
            {"role": "system", "content": system},
            *conversation_history[-8:],
            {
                "role": "user",
                "content": (
                    f"【当前上下文状态】{json.dumps(context, ensure_ascii=False)}\n"
                    f"【该输入的片段编号】{json.dumps(turn_segments(user_message), ensure_ascii=False)}\n"
                    f"【最新用户输入】{user_message}"
                ),
            },
        ]

        try:
            try:
                candidate = classify(
                    messages,
                    max_tokens=480,
                    role=ModelRole.ROUTER,
                )
            except TypeError as exc:
                if not _is_unsupported_role_keyword_error(exc):
                    raise
                candidate = classify(messages, max_tokens=480)
        except Exception as exc:
            raise IntentRoutingError(f"LLM 调用失败: {exc}") from exc

        if not isinstance(candidate, dict):
            raise IntentRoutingError("LLM 路由结果不是合法 JSON object")

        plan = validate_interaction_plan(candidate)

        decision_trace.planner("invalid" if plan.reason_code == "VALIDATION_FALLBACK_CLARIFY" else plan.operation)
        if plan.operation == "WRITE" and asks_for_selection_advice(user_message):
            candidate.update(operation="READ", query_intent="DEVICE_CAPABILITY",
                             reason_code="DEVICE_ADVICE_WITHOUT_SELECTION")
            plan = validate_interaction_plan(candidate)

        # A complete answer to a field we are collecting can repair a
        # clarification. Never override a read request or use a global alias
        # merely mentioned somewhere in a sentence.
        if (
            plan.operation == "CLARIFY"
            and plan.request_scope in (None, "task")
            and task_state.get("task_type_key")
        ):
            user_msg_strip = user_message.strip()
            selection = re.sub(
                r"^(?:(?:请|帮我|给我|那就|就|机器人)(?:给我)?\s*)*"
                r"(?:选择|选用|选|使用|用|配备|配|切换到|换成|安排(?:个|一个)?|来(?:个|一个))\s*",
                "",
                user_msg_strip,
            )
            bare_expected_alias = (
                not self._looks_like_read_question(user_msg_strip)
                and self._matches_expected_slot_alias(selection, expected_slot_options)
            )
            expected_list_selection = self._matches_expected_list_selection(
                user_msg_strip,
                expected_slot_options,
            )

            if bare_expected_alias or expected_list_selection:
                logger.info(
                    "[IntentRouter] Correcting route to WRITE because user "
                    "selected an expected slot alias",
                )
                candidate["operation"] = "WRITE"
                candidate["dialogue_mode"] = "task_collection"
                candidate["query_intent"] = None
                candidate["needs_clarification"] = False
                candidate["clarification_reason"] = None
                candidate["reason_code"] = (
                    "EXPECTED_LIST_SELECTION_WRITE_CORRECTION"
                    if expected_list_selection
                    else "EXPECTED_SLOT_ALIAS_WRITE_CORRECTION"
                )
                plan = validate_interaction_plan(candidate)

        if plan.reason_code == "VALIDATION_FALLBACK_CLARIFY":
            logger.warning("[IntentRouter] InteractionPlan 协议非法")
        return plan.to_intent_route_result()
