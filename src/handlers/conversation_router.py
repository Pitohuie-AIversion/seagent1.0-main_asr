"""
src/handlers/conversation_router.py - 普通对话与任务路由生命周期处理器

职责：
1. 全局离题检测（Off-Topic Gate，通过 off_topic_gate 子模块）；
2. 独立时间/状态查询快捷处理；
3. 意图分发（普通 LLM 对话、知识库问答、环境遥测查询、澄清提问、意图降级）；
4. 专有知识目录介绍与模式切换（通过 grounded_catalog 和 telemetry_status 子模块）；
5. 非任务查询状态不变性保障。
"""

from __future__ import annotations

import copy
import dataclasses
import logging
import re
from typing import Any

from .base import BaseDialogueHandler, DialogueContext, HandlerResult
from .routing import (
    GroundedCatalogHandler,
    TelemetryStatusHandler,
    answer_task_structure_query,
    build_hypothetical_time_reply,
    build_task_structure_evidence,
    check_off_topic_gate,
    ground_payload_requirement_reply,
    ground_task_structure_reply,
    is_off_topic_output,
)
from src.session.intent_router import IntentRouteResult
from src.knowledge.query.fleet_unit_inventory import fleet_unit_inventory_answer
from src.temporal.time_context import is_standalone_time_query, get_time_context
from src.slots.visible_selection_provenance import parse_ordinal_reference
from ..knowledge_retriever import format_seabed_type
from src.extraction.prompts import (
    OFF_TOPIC_REJECT_TEMPLATE,
    OFF_TOPIC_REJECT_TEMPLATE_EN,
    PUBLIC_IDENTITY_REPLY,
    PUBLIC_IDENTITY_REPLY_EN,
    build_general_chat_messages,
    build_knowledge_responder_messages,
)
from src.extraction.model_profile import ModelRole, _is_unsupported_role_keyword_error

logger = logging.getLogger(__name__)


class ConversationRouterHandler(BaseDialogueHandler):
    """普通对话与意图路由分发处理器（HSM 分层状态机主入口）"""

    def __init__(self, manager: Any):
        super().__init__(manager)
        self.grounded_catalog = GroundedCatalogHandler(manager)
        self.telemetry_status = TelemetryStatusHandler(manager)


    # --- 代理 DialogueManager 上下文属性，确保下沉逻辑零摩擦访问 ---
    @property
    def slot_store(self): return getattr(self.manager, "slot_store", None)
    @property
    def task_state(self): return getattr(self.manager, "task_state", {})
    @task_state.setter
    def task_state(self, val): self.manager.task_state = val
    @property
    def llm(self): return getattr(self.manager, "llm", None)
    @property
    def kb(self): return getattr(self.manager, "kb", None)
    @property
    def builder(self): return getattr(self.manager, "builder", None)
    @property
    def extractor(self): return getattr(self.manager, "extractor", None)
    @property
    def conversation_history(self): return getattr(self.manager, "conversation_history", [])
    @property
    def mode(self): return getattr(self.manager, "mode", "normal")
    @property
    def phase(self): return getattr(self.manager, "phase", "idle")
    @property
    def _last_built_json(self): return getattr(self.manager, "_last_built_json", {})
    @property
    def _last_missing(self): return getattr(self.manager, "_last_missing", [])
    @property
    def _pending_rov_candidates(self): return getattr(self.manager, "_pending_rov_candidates", None)
    @property
    def _last_visible_catalog_items(self): return self.manager._last_visible_catalog_items
    @_last_visible_catalog_items.setter
    def _last_visible_catalog_items(self, val): self.manager._last_visible_catalog_items = val
    @property
    def _last_discussed_task_type(self): return self.manager._last_discussed_task_type
    @_last_discussed_task_type.setter
    def _last_discussed_task_type(self, val): self.manager._last_discussed_task_type = val
    @property
    def _last_discussed_robot(self): return self.manager._last_discussed_robot
    @_last_discussed_robot.setter
    def _last_discussed_robot(self, val): self.manager._last_discussed_robot = val
    @property
    def _last_discussed_oilfield(self): return self.manager._last_discussed_oilfield
    @_last_discussed_oilfield.setter
    def _last_discussed_oilfield(self, val): self.manager._last_discussed_oilfield = val
    @property
    def _last_discussed_payload(self): return self.manager._last_discussed_payload
    @_last_discussed_payload.setter
    def _last_discussed_payload(self, val): self.manager._last_discussed_payload = val
    @property
    def intent_router(self): return self.manager.intent_router
    @property
    def capability_adapter(self): return self.manager.capability_adapter
    @property
    def slot_filter(self): return self.manager.slot_filter

    def _switch_dialogue_mode(self, *args, **kwargs):
        return self.manager._switch_dialogue_mode(*args, **kwargs)

    def _set_execution_control_state(self, *args, **kwargs):
        return self.manager._set_execution_control_state(*args, **kwargs)

    def _transition_phase(self, *args, **kwargs):
        return self.manager._transition_phase(*args, **kwargs)

    def _ensure_payload_guidance(self, *args, **kwargs):
        return self.manager._ensure_payload_guidance(*args, **kwargs)

    # --- 生命周期门禁与处理入口 ---
    def can_handle(self, ctx: DialogueContext) -> bool:
        user_message = ctx.user_message.strip()
        if not user_message:
            return True

        lang = getattr(self.manager, "_turn_lang", "zh")
        if hasattr(self.manager, "_check_off_topic_gate"):
            try:
                off_topic_reply = self.manager._check_off_topic_gate(user_message, lang=lang)
            except TypeError:
                off_topic_reply = self.manager._check_off_topic_gate(user_message)
                if lang == "en" and off_topic_reply == OFF_TOPIC_REJECT_TEMPLATE:
                    off_topic_reply = OFF_TOPIC_REJECT_TEMPLATE_EN
            if off_topic_reply is not None:
                ctx.metadata["off_topic_reply"] = off_topic_reply
                return True

        if is_standalone_time_query(user_message):
            ctx.metadata["is_time_query"] = True
            return True

        return False

    def handle(self, ctx: DialogueContext) -> HandlerResult:
        user_message = ctx.user_message.strip()
        lang = getattr(self.manager, "_turn_lang", "zh")

        if "off_topic_reply" in ctx.metadata:
            reply = ctx.metadata["off_topic_reply"]
            if lang == "en" and reply == OFF_TOPIC_REJECT_TEMPLATE:
                reply = OFF_TOPIC_REJECT_TEMPLATE_EN
            self.manager.conversation_history.append({"role": "user", "content": user_message})
            self.manager.conversation_history.append({"role": "assistant", "content": reply})
            return HandlerResult.success(reply=reply)

        if ctx.metadata.get("is_time_query"):
            self.manager._switch_dialogue_mode("knowledge_qa", source="fast_path", reason="系统时间/环境状态查询")
            reply = get_time_context().build_user_reply(lang=lang)
            self.manager.conversation_history.append({"role": "user", "content": user_message})
            self.manager.conversation_history.append({"role": "assistant", "content": reply})
            return HandlerResult.success(reply=reply)

        return HandlerResult.not_handled()

    # --- 完整的非任务处理集群（下沉实现） ---
    def _handle_non_task_route(self, user_message: str, route: IntentRouteResult, request_id: str) -> str:
        lang = getattr(self.manager, "_turn_lang", "zh")
        off_topic_reply = check_off_topic_gate(user_message, lang=lang)
        if off_topic_reply is not None:
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": off_topic_reply})
            return off_topic_reply

        # 1. 记录前置快照镜像（用于严格的只读状态不变性断言）
        initial_version = self.slot_store.version
        initial_snapshot = copy.deepcopy(self.slot_store.export_snapshot())
        initial_unresolved = list(self.slot_store.unresolved)
        initial_task_state = copy.deepcopy(self.task_state)
        initial_built_json = copy.deepcopy(self._last_built_json)
        initial_missing = copy.deepcopy(self._last_missing)
        initial_phase = self.phase
        initial_mode = self.mode
        initial_rov_candidates = copy.deepcopy(self._pending_rov_candidates)

        query_intent = route.query_intent
        plan = route.interaction_plan
        inventory_answer = (
            fleet_unit_inventory_answer(user_message, self.kb, self.task_state, plan, lang=lang)
            if plan and plan.operation == "READ" else None
        )

        # 0. 优先检测基于上一轮可见选项列表的序号提问指代 (如: "介绍下第一种", "第2个水深多少")
        ordinal_ref = parse_ordinal_reference(user_message)
        if inventory_answer is None and ordinal_ref and self._last_visible_catalog_items:
            idx = ordinal_ref.position
            target_item = None
            if 1 <= idx <= len(self._last_visible_catalog_items):
                target_item = self._last_visible_catalog_items[idx - 1]
            elif idx < 0 and abs(idx) <= len(self._last_visible_catalog_items):
                target_item = self._last_visible_catalog_items[idx]

            if target_item:
                item_name = target_item.get("name")
                item_type = target_item.get("type")
                item_key = target_item.get("key")

                if item_type == "task_type":
                    self._last_discussed_task_type = item_key
                    reply = self._build_grounded_single_task_introduction(item_key)
                elif item_type == "device_class":
                    self._last_discussed_robot = item_name
                    new_msg = f"介绍一下{item_name}"
                    raw_route = self.intent_router.route(new_msg, self.conversation_history, self.task_state, expected_slots=[])
                    new_plan = dataclasses.replace(raw_route.interaction_plan, query_intent="DEVICE_CAPABILITY", subject_text=item_name) if raw_route.interaction_plan else None
                    new_route = dataclasses.replace(raw_route, query_intent="DEVICE_CAPABILITY", interaction_plan=new_plan)
                    class_ans = self._build_grounded_device_class_answer(new_msg, new_route)
                    if class_ans:
                        reply = class_ans
                    else:
                        reply = self._handle_knowledge_query(new_msg, new_route, request_id)
                elif item_type == "environment":
                    self._last_discussed_oilfield = item_name
                    new_msg = f"介绍一下{item_name}"
                    raw_route = self.intent_router.route(new_msg, self.conversation_history, self.task_state, expected_slots=[])
                    new_plan = dataclasses.replace(raw_route.interaction_plan, query_intent="ENVIRONMENT_QUERY", subject_text=item_name) if raw_route.interaction_plan else None
                    new_route = dataclasses.replace(raw_route, query_intent="ENVIRONMENT_QUERY", interaction_plan=new_plan)
                    reply = self._handle_knowledge_query(new_msg, new_route, request_id)
                else:
                    new_msg = f"介绍一下{item_name}"
                    raw_route = self.intent_router.route(new_msg, self.conversation_history, self.task_state, expected_slots=[])
                    new_intent = "TOOL_QUERY" if item_type == "tool_category" else "KNOWLEDGE_QA"
                    new_plan = dataclasses.replace(raw_route.interaction_plan, query_intent=new_intent, subject_text=item_name) if raw_route.interaction_plan else None
                    new_route = dataclasses.replace(raw_route, query_intent=new_intent, interaction_plan=new_plan)
                    reply = self._handle_knowledge_query(new_msg, new_route, request_id)

                self.conversation_history.append({"role": "user", "content": user_message})
                self.conversation_history.append({"role": "assistant", "content": reply})
                return reply

        is_payload_query = query_intent == "TOOL_QUERY" or bool(plan and plan.subject_type == "payload")
        is_targeted_device_query = bool(
            plan
            and (
                plan.relation in ("recommend", "compare")
                or plan.subject_type in ("device", "device_class", "device_family", "device_model", "equipment_family")
            )
        )

        grounded_answer = inventory_answer or (
            build_hypothetical_time_reply(user_message, self.task_state)
            if plan and plan.operation == "READ" else None
        )
        if grounded_answer is None and plan and plan.operation == "READ":
            grounded_answer = answer_task_structure_query(user_message, build_task_structure_evidence(
                self.kb.task_schemas, self.mode, self.task_state.get("task_type_key"),
            ))
        task_fit_answer = (
            self.grounded_catalog.build_grounded_task_fit_answer(user_message, route)
            if grounded_answer is None else None
        )
        if grounded_answer is not None:
            reply = grounded_answer
        elif (
            plan and plan.source_policy == "session_state"
            and plan.relation in ("status", "filled_fields", "missing_fields")
        ):
            # Honor the plan's evidence source even if its legacy query_intent
            # calls a saved device/payload selection DEVICE_STATUS or TOOL_QUERY.
            reply = self._handle_status_query(user_message, route)
        elif task_fit_answer is not None:
            reply = task_fit_answer
        elif self._is_environment_status_query(user_message, route):
            reply = self._handle_status_query(user_message, route, as_environment_status=True)
        elif (
            query_intent in ("KNOWLEDGE_QA", "TOOL_QUERY", "DEVICE_CAPABILITY")
            and (
                (plan and plan.subject_type == "general_concept")
                or re.search(r"解释|为什么|为何|原因|关系|影响|如何|怎样|怎么|方式|方法|技术|算法|原理|区别|风险|步骤|流程|规范|标准|特点|优势|劣势|注意事项|导航|定位|通信|测速", user_message)
            )
        ):
            # Explanations, concepts and general technical queries need evidence and a synthesized answer.
            reply = self._handle_knowledge_query(user_message, route, request_id)
        elif (
            not is_targeted_device_query
            and not is_payload_query
            and not (plan and plan.subject_type == "general_concept")
            and not re.search(r"方式|方法|技术|算法|原理|区别|风险|步骤|流程|规范|标准|特点|优势|劣势|注意事项|导航|定位|通信|测速", user_message)
            and any(d in user_message for d in ("机器人", "设备", "装备", "ROV", "AUV"))
            and any(q in user_message for q in ("介绍", "哪些", "支持", "包含", "列表", "清单", "所有", "有哪些", "有什么"))
            and not any(e in user_message for e in ("金牛座", "天鹰座", "凤凰座", "LROV", "WROV", "通用工作级", "轻型工作级", "特种工作级", "001", "002"))
        ):
            reply = self._build_grounded_fleet_introduction()
        elif (
            not is_targeted_device_query
            and self._is_task_catalog_query(user_message)
        ):
            spec_task = self._extract_task_type_from_text(user_message)
            if spec_task:
                self._last_discussed_task_type = spec_task
                reply = self._build_grounded_single_task_introduction(spec_task)
            else:
                reply = self._build_grounded_task_catalog_introduction()
        elif (
            any(p in user_message for p in ("载荷", "工具", "传感器", "机械臂", "摄像机", "声呐", "水射流", "切断刀", "扳手", "刷洗"))
            and any(q in user_message for q in ("哪些", "什么", "支持", "包含", "列表", "清单", "有哪些", "有什么"))
            and any(q in user_message for q in ("所有", "概览", "汇总", "清单", "有哪些", "有什么"))
        ):
            reply = self._build_tool_catalog_introduction()
        elif (
            any(o in user_message for o in ("油田", "油气田", "海域", "水域", "区域"))
            and any(q in user_message for q in ("介绍", "哪些", "什么", "支持", "包含", "列表", "收录", "有什么", "在哪些"))
            and not any(of in user_message for of in ("流花", "陆丰", "文昌", "陵水", "11-1", "14-8", "16-2", "17-2"))
        ):
            reply = self._build_grounded_oilfield_catalog_introduction()
        elif (
            re.search(
                r"(?:列出|介绍|有哪些|有什么|什么|哪些).{0,12}(?:规则|约束|准入条件)"
                r"|(?:规则|约束|准入条件).{0,5}(?:列表|清单|有哪些|有什么)",
                user_message,
            )
        ):
            reply = self._build_grounded_rule_catalog_introduction()
        elif query_intent in ("TOOL_QUERY", "DEVICE_CAPABILITY", "KNOWLEDGE_QA"):
            reply = self._handle_knowledge_query(user_message, route, request_id)
        elif query_intent == "ENVIRONMENT_QUERY":
            plan = route.interaction_plan
            is_realtime = (
                plan is not None
                and (plan.source_policy == "realtime_state" or plan.relation == "status")
            )
            if is_realtime:
                reply = self._handle_status_query(user_message, route, as_environment_status=True)
            else:
                reply = self._handle_knowledge_query(user_message, route, request_id)
        elif query_intent in ("TASK_STATUS", "DEVICE_STATUS"):
            reply = self._handle_status_query(user_message, route)
        elif query_intent == "GENERAL_CHAT":
            reply = self._handle_general_chat(user_message, route)
        elif query_intent == "CLARIFICATION":
            reply = self._handle_clarification(user_message, route)
        elif query_intent == "UNKNOWN":
            reply = self._handle_unknown_intent(user_message, route)
        else:
            reply = self._handle_unknown_intent(user_message, route)

        self.conversation_history.append({"role": "user", "content": user_message})
        self.conversation_history.append({"role": "assistant", "content": reply})

        # 2. 状态不变性断言与校验
        v_ok = (self.slot_store.version == initial_version)
        s_ok = (self.slot_store.export_snapshot() == initial_snapshot)
        u_ok = (self.slot_store.unresolved == initial_unresolved)
        t_ok = (self.task_state == initial_task_state)
        b_ok = (self._last_built_json == initial_built_json)
        m_ok = (self._last_missing == initial_missing)
        p_ok = (self.phase == initial_phase)
        mo_ok = (self.mode == initial_mode)
        r_ok = (self._pending_rov_candidates == initial_rov_candidates)

        if not (v_ok and s_ok and u_ok and t_ok and b_ok and m_ok and p_ok and mo_ok and r_ok):
            logger.critical(
                f"[CRITICAL] State invariance violation in non-task route '{route.query_intent}'! "
                f"ver_ok={v_ok}, snap_ok={s_ok}, unres_ok={u_ok}, state_ok={t_ok}, built_ok={b_ok}, miss_ok={m_ok}"
            )
            raise RuntimeError(f"State invariance violation in non-task route {route.query_intent}")

        return reply

    @staticmethod
    def _is_task_catalog_query(user_message: str) -> bool:
        """Only explicit task enumeration/introduction requests belong in the catalog."""
        if re.search(r"为什么|为何|原因|适合|适配|适用|胜任", user_message):
            return False
        return bool(re.search(
            r"(?:哪些|什么|哪几种)(?:样的)?(?:任务|作业|工作|活)"
            r"|(?:任务|作业类型)(?:列表|清单|类型|有哪些|有哪几种)"
            r"|介绍.*(?:任务|作业)"
            r"|(?:支持(?!船)|包含)[^。！？?\n]*(?:任务|作业)",
            user_message,
        ))

    def _build_knowledge_fallback(self, kb_evidence: dict, lang: str = "zh") -> str:
        query_type = kb_evidence.get("query_type")
        query_mode = kb_evidence.get("query_mode")
        if query_type == "TOOL_QUERY" or query_mode == "tool_list":
            matched_payloads = []
            tools = []
            for item in kb_evidence.get("results", []):
                if isinstance(item, dict):
                    if item.get("category") == "payload_catalog" and item.get("matched_payloads"):
                        matched_payloads = item.get("matched_payloads")
                    elif item.get("category") == "all_supported_tools":
                        tools = item.get("tools", [])

            if matched_payloads:
                if lang == "en":
                    p_desc = "; ".join(f"[{p.get('name')}]: {p.get('description')}" for p in matched_payloads if p.get("name"))
                    if p_desc:
                        return f"Found payload specifications: {p_desc}"
                else:
                    p_desc = "；".join(f"【{p.get('name')}】：{p.get('description')}" for p in matched_payloads if p.get("name"))
                    if p_desc:
                        return f"已查询到相关载荷说明：{p_desc}"

            if tools:
                if lang == "en":
                    return "Supported tools and payloads for the current robot include: " + ", ".join(map(str, tools)) + "."
                return "当前机器人可搭载的工具与负载包括：" + "、".join(map(str, tools)) + "。"

        if (
            query_type == "DEVICE_CAPABILITY"
            and query_mode == "device_list"
        ):
            results = kb_evidence.get("results", [])
            names = [
                item.get("full_name") or item.get("display_name") or item.get("robot_class_name")
                for item in results
                if isinstance(item, dict) and (item.get("full_name") or item.get("display_name") or item.get("robot_class_name"))
            ]
            unique_names = list(dict.fromkeys(names))
            if unique_names:
                if lang == "en":
                    return "Available equipment in the knowledge base includes: " + ", ".join(unique_names) + "."
                return "当前可查询的设备包括：" + "、".join(unique_names) + "。"

        if query_type == "ENVIRONMENT_QUERY":
            results = kb_evidence.get("results", [])
            for item in results:
                if isinstance(item, dict):
                    if item.get("category") == "oil_field_details":
                        of = item.get("oil_field", {})
                        seabed_cn = format_seabed_type(of.get("seabed_type"))
                        if lang == "en":
                            return (
                                f"[{of.get('name')}] reference water depth: ~{of.get('water_depth')} m, "
                                f"verified maximum water depth: {of.get('maximum_reference_water_depth')} m, "
                                f"seabed type: {of.get('seabed_type') or seabed_cn}. Notes: {of.get('notes')}"
                            )
                        return f"【{of.get('name')}】参考水深约 {of.get('water_depth')} 米，校验水深上限 {of.get('maximum_reference_water_depth')} 米，海床类型为{seabed_cn}。说明：{of.get('notes')}"
                    elif item.get("category") == "forbidden_area_details":
                        fa = item.get("forbidden_area", {})
                        if lang == "en":
                            return f"[{fa.get('name')}] is an ecologically sensitive restricted zone (latitude {fa.get('lat_range')}, longitude {fa.get('lon_range')}). Notes: {fa.get('notes')}"
                        return f"【{fa.get('name')}】为生态敏感禁入保护区，坐标范围纬度 {fa.get('lat_range')}，经度 {fa.get('lon_range')}。说明：{fa.get('notes')}"
                    elif item.get("category") == "dvl_area_details":
                        da = item.get("dvl_area", {})
                        if lang == "en":
                            return f"[{da.get('name')}] is a DVL bottom-lock risk zone (latitude {da.get('lat_range')}, longitude {da.get('lon_range')}). Notes: {da.get('notes')}"
                        return f"【{da.get('name')}】为DVL底锁风险区，坐标范围纬度 {da.get('lat_range')}，经度 {da.get('lon_range')}。说明：{da.get('notes')}"
                    elif item.get("category") == "oil_fields_summary":
                        names = [f.get("name") for f in item.get("oil_fields", []) if f.get("name")]
                        if names:
                            if lang == "en":
                                return f"Recorded offshore oil and gas fields in the knowledge base include: {', '.join(names)}."
                            return f"当前知识库收录的油气田包括：{'、'.join(names)}。"

        if lang == "en":
            return "Relevant information was found in the knowledge base, but a complete response could not be generated at this time."
        return "当前知识库已检索到相关信息，但暂时无法生成完整回答。"

    def _missing_field_definition(self, target_key: str) -> dict | None:
        for item in self._last_missing or []:
            if isinstance(item, dict) and item.get("key") == target_key:
                return item
        return None

    def _safe_llm_chat(
        self,
        messages: list[dict],
        temperature: float = 0.7,
        max_tokens: int = 1500,
        role: ModelRole | str | None = None,
    ) -> str:
        try:
            return self.llm.chat(messages, temperature=temperature, max_tokens=max_tokens, role=role)
        except TypeError as exc:
            if not _is_unsupported_role_keyword_error(exc):
                raise
            return self.llm.chat(messages, temperature=temperature, max_tokens=max_tokens)

    def _safe_llm_filter_reply(
        self,
        reply: Any,
        role: ModelRole | str | None = None,
    ) -> str:
        if not hasattr(self.llm, "filter_reply"):
            return str(reply or "")
        try:
            return self.llm.filter_reply(reply, role=role)
        except TypeError as exc:
            if not _is_unsupported_role_keyword_error(exc):
                raise
            return self.llm.filter_reply(reply)
        except AttributeError:
            return str(reply or "")

    def _handle_knowledge_query(
        self,
        user_message: str,
        route: IntentRouteResult,
        request_id: str = "req_default",
    ) -> str:
        lang = getattr(self.manager, "_turn_lang", "zh")
        off_topic_reply = check_off_topic_gate(user_message, lang=lang)
        if off_topic_reply is not None:
            return off_topic_reply

        # Early identity detection: check BEFORE KB lookup so that KB evidence
        # (e.g. oil_fields_summary with found=True) cannot suppress the reply.
        _lowered_early = user_message.lower()
        _is_identity_early = (
            any(kw in user_message for kw in ("你叫什么", "你是什么系统", "自我介绍", "系统功能介绍", "系统能力介绍", "你有什么能力"))
            or any(kw in _lowered_early for kw in ("who are you", "what are you", "introduce yourself", "what can you do", "what is this system", "system capabilities", "your capabilities"))
        )
        if _is_identity_early:
            return PUBLIC_IDENTITY_REPLY_EN if lang == "en" else PUBLIC_IDENTITY_REPLY

        structure_evidence = build_task_structure_evidence(
            self.kb.task_schemas, self.mode, self.task_state.get("task_type_key"),
        )
        structure_answer = answer_task_structure_query(user_message, structure_evidence)
        if structure_answer is not None:
            return structure_answer

        grounded_recommendation = self._build_grounded_recommendation(
            route,
            user_message=user_message,
        )
        if grounded_recommendation is not None:
            return grounded_recommendation

        grounded_class_answer = self._build_grounded_device_class_answer(
            user_message,
            route,
        )
        if grounded_class_answer is not None:
            return grounded_class_answer

        plan = route.interaction_plan
        is_payload_query = route.query_intent == "TOOL_QUERY" or bool(plan and plan.subject_type == "payload")
        is_concept_query = bool(
            (plan and plan.subject_type == "general_concept")
            or re.search(r"解释|为什么|为何|原因|关系|影响|如何|怎样|怎么|方式|方法|技术|算法|原理|区别|风险|步骤|流程|规范|标准|特点|优势|劣势|注意事项|导航|定位|通信|测速", user_message)
        )
        if (
            not is_payload_query
            and not is_concept_query
            and any(d in user_message for d in ("机器人", "设备", "装备", "ROV", "AUV"))
            and any(q in user_message for q in ("介绍", "哪些", "支持", "包含", "列表", "清单", "所有", "有哪些", "有什么"))
            and not any(e in user_message for e in ("金牛座", "天鹰座", "凤凰座", "LROV", "WROV", "通用工作级", "轻型工作级", "特种工作级", "001", "002"))
        ):
            return self._build_grounded_fleet_introduction()

        asks_project_rules = bool(re.search(
            r"(?:结合|根据|依据).{0,15}(?:系统|项目)"
            r"|(?:本系统|本项目|当前系统|当前项目|系统中|项目中).{0,40}(?:规则|约束|准入|校验|配置)",
            user_message,
        ))
        if (
            not asks_project_rules
            and (
                (
                    plan is not None
                    and plan.source_policy == "general_domain"
                    and plan.subject_type in {"general_concept", "unknown"}
                    and plan.relation != "status"
                )
                or (
                    is_concept_query
                    and not any(e in user_message for e in ("金牛座", "天鹰座", "凤凰座", "流花", "陆丰", "文昌", "陵水"))
                )
            )
        ):
            return self._handle_general_chat(user_message, route)

        context = {
            "task_type_key": self.task_state.get("task_type_key") or self._last_discussed_task_type,
            "equipment_type": (
                self.task_state.get("equipment_type")
                or self.task_state.get("equipment_name")
                or self._last_discussed_robot
            ),
            "oilfield_name": (
                self.task_state.get("oilfield_name")
                or self._last_discussed_oilfield
            ),
            "payload_name": self._last_discussed_payload,
            "phase": self.phase,
            "mode": self.mode,
            "user_requirements": self.slot_store.get_built_json(),
            "missing_slots": [m.get("label") for m in self._last_missing if isinstance(m, dict)],
        }
        if plan is not None:
            context.update({
                "subject_type": plan.subject_type,
                "subject_text": plan.subject_text,
                "relation": plan.relation,
                "source_policy": plan.source_policy,
            })
        effective_query_type = (
            route.query_intent
            or (route.interaction_plan.query_intent if route.interaction_plan else None)
            or "KNOWLEDGE_QA"
        )
        if asks_project_rules:
            # A mixed concept/project question must not lose project evidence
            # when the planner labels its first clause as general_domain.
            effective_query_type = "KNOWLEDGE_QA"
            context.update(subject_type="system_rule", source_policy="hybrid")
        kb_query_text = user_message
        if lang == "en" or re.search(r"[A-Za-z]", user_message):
            from src.constants import VALUE_LABELS_EN
            lower_um = user_message.lower()
            matched_cn_terms: list[str] = []
            for cn_val, en_val in sorted(VALUE_LABELS_EN.items(), key=lambda kv: len(kv[1]), reverse=True):
                if len(en_val) >= 4 and en_val.lower() in lower_um and re.search(r"[\u4e00-\u9fff]", cn_val):
                    if cn_val not in matched_cn_terms:
                        matched_cn_terms.append(cn_val)
            if matched_cn_terms:
                kb_query_text = f"{user_message} {' '.join(matched_cn_terms)}"
                if not context.get("subject_text"):
                    context["subject_text"] = matched_cn_terms[0]
        kb_evidence = self.kb.execute_typed_query(effective_query_type, kb_query_text, context=context)
        logger.info(
            "[KNOWLEDGE_QUERY] request_id=%s requested=%s effective=%s "
            "subject_type=%s subject_text=%r matched_entity=%s found=%s reason=%s raw_ev=%s",
            request_id,
            route.query_intent,
            kb_evidence.get("query_type"),
            context.get("subject_type"),
            context.get("subject_text"),
            kb_evidence.get("matched_entity"),
            kb_evidence.get("found"),
            kb_evidence.get("reason"),
            kb_evidence,
        )

        # 遇到确切实体检索结果时，更新上一轮讨论的设备/油田实体，便于下一轮代词指代消解
        if kb_evidence.get("found"):
            matched_alias = kb_evidence.get("matched_alias")
            if matched_alias:
                qtype = kb_evidence.get("query_type")
                if qtype == "ENVIRONMENT_QUERY":
                    self._last_discussed_oilfield = str(matched_alias)
                elif qtype in ("DEVICE_CAPABILITY", "TOOL_QUERY"):
                    self._last_discussed_robot = str(matched_alias)

        if not kb_evidence.get("found"):
            reason = kb_evidence.get("reason")
            lowered_msg = user_message.lower()
            is_system_query = (
                reason == "system_identity"
                or (
                    context.get("subject_type") in {"system_rule"}
                    and not any(d in user_message for d in ("机器人", "ROV", "AUV", "油田", "水深", "能力", "工具"))
                    and not any(d in lowered_msg for d in ("robot", "rov", "auv", "oilfield", "depth", "payload", "tool"))
                )
                or any(kw in user_message for kw in ("你叫什么", "你是什么系统", "自我介绍", "系统功能介绍", "系统能力介绍", "你有什么能力"))
                or any(kw in lowered_msg for kw in ("who are you", "what are you", "introduce yourself", "what can you do", "what is this system", "system capabilities", "your capabilities"))
            )
            is_fleet_query = (
                not is_payload_query
                and not is_concept_query
                and (
                    (
                        any(d in user_message for d in ("机器人", "设备", "装备", "ROV", "AUV"))
                        and any(q in user_message for q in ("介绍", "哪些", "什么", "支持", "包含", "列表", "清单", "所有", "推荐", "有哪些", "有什么"))
                    )
                    or (
                        bool(re.search(r"\b(?:what|which|all|available|supported|list)\s+(?:underwater\s+|subsea\s+)?(?:robots?|rovs?|auvs?|equipment|fleet)\b|\b(?:robot|rov|equipment)\s+(?:list|fleet|catalog|overview)\b", lowered_msg))
                        and not any(attr in lowered_msg for attr in ("depth", "payload", "power", "speed", "weight", "pressure"))
                    )
                )
                and not any(e in user_message for e in ("金牛座", "天鹰座", "凤凰座", "LROV", "WROV", "通用工作级", "轻型工作级", "特种工作级", "001", "002"))
                and not any(e in lowered_msg for e in ("taurus", "aquila", "phoenix", "lrov", "wrov", "001", "002", "150hp", "250hp", "600hp", "75hp", "1500hp", "1600hp", "324cc", "work-class", "observation-class", "crawler"))
            )
            if is_fleet_query:
                return self._build_grounded_fleet_introduction()

            if is_system_query:
                return PUBLIC_IDENTITY_REPLY_EN if lang == "en" else PUBLIC_IDENTITY_REPLY

            if is_concept_query and not asks_project_rules:
                return self._handle_general_chat(user_message, route)

            if any(kw in user_message for kw in ("机器人", "所有", "支持", "哪些", "型号", "系列")):
                class_ans = self._build_grounded_device_class_answer(user_message, route)
                if class_ans:
                    return class_ans

            if reason == "device_not_resolved":
                if lang == "en":
                    return "That equipment could not be found in the project knowledge base. Please specify a robot model or name, or ask for the list of supported robots."
                return "项目知识库中未找到该设备信息，请说明具体的机器人型号或名称；您也可以查询当前支持的所有机器人。"
            elif reason == "ambiguous_device_alias":
                alias = kb_evidence.get("matched_alias", "the specified equipment" if lang == "en" else "该设备")
                cands = kb_evidence.get("candidate_entities", [])
                if lang == "en":
                    return f'Equipment alias "{alias}" matches multiple candidate robots; please specify the exact model series.'
                return f"设备别名【{alias}】对应多个候选设备，请明确说明具体型号系列。"
            elif reason in ("no_matching_device", "unsupported_relation"):
                if lang == "en":
                    return "No matching information was found for that attribute in the knowledge base. You can query a robot's maximum operating depth, supported payloads, suitable tasks, or recorded oilfields."
                return "当前知识库暂未查到该维度的信息。您可以查询机器人的最大作业水深、支持载荷、适用任务或收录的油气田信息。"
            else:
                if lang == "en":
                    return "This information is not available in the current knowledge base."
                return "当前知识库未提供该信息。"

        if kb_evidence.get("reason") == "system_identity" or kb_evidence.get("query_mode") == "system_identity":
            return PUBLIC_IDENTITY_REPLY_EN if lang == "en" else PUBLIC_IDENTITY_REPLY

        if route.query_intent == "DEVICE_CAPABILITY" and kb_evidence.get("query_mode") == "device_check":
            results = kb_evidence.get("results", [])
            depth_cond = kb_evidence.get("depth_condition", {})
            target_depth = depth_cond.get("depth_m")
            unmet_devices = [r for r in results if r.get("matches_depth_condition") is False]
            all_devices_unmet = bool(results) and len(unmet_devices) == len(results)
            if all_devices_unmet and target_depth:
                dev = unmet_devices[0]
                dev_name = dev.get("robot_class_name") or dev.get("full_name") or ("target equipment" if lang == "en" else "目标设备")
                max_d = dev.get("max_depth_m")
                if lang == "en":
                    return f"Identified equipment [{dev_name}], whose maximum operating depth is {max_d} m and cannot meet the requested {target_depth} m depth."
                return f"已识别设备【{dev_name}】，其最大作业水深为 {max_d}米，无法满足您询问的 {target_depth}米 作业要求。"

        if (
            kb_evidence.get("query_type") == "TOOL_QUERY"
            and plan and plan.subject_type == "payload" and plan.relation == "list"
            and kb_evidence.get("selected_equipment_info")
        ):
            # The selected equipment already provides the authoritative onboard
            # and optional lists. The global catalogue can overflow context and
            # introduce tools belonging to other robots into this scoped answer.
            kb_evidence = {**kb_evidence, "results": []}

        messages = build_knowledge_responder_messages(
            kb_evidence,
            self.conversation_history,
            user_message,
            task_state=self.task_state,
            task_structure_evidence=structure_evidence,
            lang=lang,
        )
        reply = self._safe_llm_chat(messages, temperature=0.1, role=ModelRole.KNOWLEDGE_QA)
        result_items = kb_evidence.get("results", [])
        all_devices_unmet = bool(result_items) and all(
            item.get("matches_depth_condition") is False
            for item in result_items
        )
        if not reply or not reply.strip() or ("符合条件" in reply and all_devices_unmet) or ("已返回相关信息" in reply):
            if route.query_intent == "DEVICE_CAPABILITY" and kb_evidence.get("query_mode") == "device_check":
                if all_devices_unmet:
                    dev = result_items[0]
                    dev_name = dev.get("robot_class_name") or dev.get("full_name") or ("target equipment" if lang == "en" else "目标设备")
                    max_d = dev.get("max_depth_m")
                    target_d = kb_evidence.get("depth_condition", {}).get("depth_m")
                    if lang == "en":
                        return f"Identified equipment [{dev_name}], whose maximum operating depth is {max_d} m and cannot meet the requested {target_d} m depth."
                    return f"已识别设备【{dev_name}】，其最大作业水深为 {max_d}米，无法满足您询问的 {target_d}米 作业要求。"
            if kb_evidence.get("found"):
                return self._build_knowledge_fallback(kb_evidence, lang=lang)
            if lang == "en":
                return "This information is not available in the current knowledge base."
            return "当前知识库未提供该信息。"
        filtered_reply = self._safe_llm_filter_reply(reply, role=ModelRole.FILTER_REPLY)
        if is_off_topic_output(filtered_reply or ""):
            logger.warning("[OFF_TOPIC_GATE_L3] knowledge_query output blocked, forcing reject template. preview=%r",
                           (filtered_reply or "")[:120])
            return OFF_TOPIC_REJECT_TEMPLATE_EN if lang == "en" else OFF_TOPIC_REJECT_TEMPLATE
        if kb_evidence.get("query_mode") == "payload_requirements":
            filtered_reply = ground_payload_requirement_reply(filtered_reply)
        return ground_task_structure_reply(filtered_reply, structure_evidence)

    def _handle_general_chat(self, user_message: str, route: IntentRouteResult) -> str:
        lang = getattr(self.manager, "_turn_lang", "zh")
        off_topic_reply = check_off_topic_gate(user_message, lang=lang)
        if off_topic_reply is not None:
            return off_topic_reply
        structure_evidence = build_task_structure_evidence(
            self.kb.task_schemas, self.mode, self.task_state.get("task_type_key"),
        )
        structure_answer = answer_task_structure_query(user_message, structure_evidence)
        if structure_answer is not None:
            return structure_answer
        messages = build_general_chat_messages(
            self.conversation_history, user_message,
            task_structure_evidence=structure_evidence,
            lang=lang,
        )
        reply = self._safe_llm_chat(messages, temperature=0.7, role=ModelRole.GENERAL_REASONING)
        if not reply or not reply.strip():
            reply = (
                "Hello! I am the Underwater Multi-Agent Task Planning and Decision Assistant. How can I help you?"
                if lang == "en"
                else "您好！我是水下多智能体任务规划与决策助手。请问有什么可以帮您的？"
            )
        filtered_reply = self._safe_llm_filter_reply(reply, role=ModelRole.FILTER_REPLY)
        if is_off_topic_output(filtered_reply or ""):
            logger.warning("[OFF_TOPIC_GATE_L3] general_chat output blocked, forcing reject template. preview=%r",
                           (filtered_reply or "")[:120])
            return OFF_TOPIC_REJECT_TEMPLATE_EN if lang == "en" else OFF_TOPIC_REJECT_TEMPLATE
        return ground_task_structure_reply(filtered_reply, structure_evidence)

    def _handle_clarification(self, user_message: str, route: IntentRouteResult) -> str:
        lang = getattr(self.manager, "_turn_lang", "zh")
        plan = route.interaction_plan
        if plan is not None and plan.reason_code == "OFFLINE_SEMANTIC_MODEL_UNAVAILABLE":
            return self._handle_general_chat(user_message, route)
        if plan is not None and plan.clarification_reason:
            if lang == "en" and re.search(r"[\u4e00-\u9fff]", plan.clarification_reason):
                return "I cannot safely determine whether you want to query information or modify a task yet. Please clarify your goal for this turn."
            return plan.clarification_reason
        if lang == "en":
            return "I cannot safely determine whether you want to query information or modify a task yet. Please clarify your goal for this turn."
        return "我还不能安全判断您是想查询信息还是修改任务，请再说明一下本轮目的。"

    def _handle_unknown_intent(self, user_message: str, route: IntentRouteResult) -> str:
        lang = getattr(self.manager, "_turn_lang", "zh")
        if lang == "en":
            return "Sorry, I did not fully understand your request. Would you like to create a new underwater task, update task parameters, or query equipment and system capabilities?"
        return "对不起，我没有完全理解您的意思。请问您是要新建水下任务、修改任务参数，还是查询设备工具与系统功能？"

    # --- 向后兼容委托：所有下沉至领域子处理器的方法保持同名直调 ---
    def _build_grounded_recommendation(self, route: IntentRouteResult, user_message: str | None = None) -> str | None:
        return self.grounded_catalog.build_grounded_recommendation(route, user_message=user_message)

    def _resolve_project_robot_classes(self, text: str) -> list[tuple[str, str]]:
        return self.grounded_catalog.resolve_project_robot_classes(text)

    def _extract_robot_entity_from_text(self, text: str) -> str | None:
        return self.grounded_catalog.extract_robot_entity_from_text(text)

    def _extract_oilfield_entity_from_text(self, text: str) -> str | None:
        return self.grounded_catalog.extract_oilfield_entity_from_text(text)

    def _extract_payload_entity_from_text(self, text: str) -> str | None:
        return self.grounded_catalog.extract_payload_entity_from_text(text)

    def _extract_task_type_from_text(self, text: str) -> str | None:
        return self.grounded_catalog.extract_task_type_from_text(text)

    def _build_grounded_single_task_introduction(self, task_type_key: str) -> str:
        return self.grounded_catalog.build_grounded_single_task_introduction(task_type_key)

    def _build_grounded_fleet_introduction(self) -> str:
        return self.grounded_catalog.build_grounded_fleet_introduction()

    def _build_grounded_task_catalog_introduction(self) -> str:
        return self.grounded_catalog.build_grounded_task_catalog_introduction()

    def _build_grounded_tool_catalog_introduction(self) -> str:
        return self.grounded_catalog.build_grounded_tool_catalog_introduction()

    _build_tool_catalog_introduction = _build_grounded_tool_catalog_introduction

    def _build_grounded_oilfield_catalog_introduction(self) -> str:
        return self.grounded_catalog.build_grounded_oilfield_catalog_introduction()

    def _build_grounded_rule_catalog_introduction(self) -> str:
        return self.grounded_catalog.build_grounded_rule_catalog_introduction()

    def _build_grounded_device_class_answer(self, user_message: str, route: IntentRouteResult) -> str | None:
        return self.grounded_catalog.build_grounded_device_class_answer(user_message, route)

    def _is_environment_status_query(self, user_message: str, route: IntentRouteResult) -> bool:
        return self.telemetry_status.is_environment_status_query(user_message, route)

    def _handle_status_query(self, user_message: str, route: IntentRouteResult, *, as_environment_status: bool = False) -> str:
        return self.telemetry_status.handle_status_query(user_message, route, as_environment_status=as_environment_status)

    def _build_environment_status_reply(self, equipment: str, state_dict: dict) -> str:
        return self.telemetry_status.build_environment_status_reply(equipment, state_dict)

    def _align_status_reply_with_backend_facts(self, reply: str, state_dict: dict | None) -> str:
        return self.telemetry_status.align_status_reply_with_backend_facts(reply, state_dict)

    # 显式别名导出（兼容不带下划线的前缀调用）
    build_grounded_recommendation = _build_grounded_recommendation
    resolve_project_robot_classes = _resolve_project_robot_classes
    extract_robot_entity_from_text = _extract_robot_entity_from_text
    extract_oilfield_entity_from_text = _extract_oilfield_entity_from_text
    extract_payload_entity_from_text = _extract_payload_entity_from_text
    extract_task_type_from_text = _extract_task_type_from_text
    build_grounded_single_task_introduction = _build_grounded_single_task_introduction
    build_grounded_fleet_introduction = _build_grounded_fleet_introduction
    build_grounded_task_catalog_introduction = _build_grounded_task_catalog_introduction
    build_grounded_tool_catalog_introduction = _build_grounded_tool_catalog_introduction
    build_grounded_oilfield_catalog_introduction = _build_grounded_oilfield_catalog_introduction
    build_grounded_rule_catalog_introduction = _build_grounded_rule_catalog_introduction
    build_grounded_device_class_answer = _build_grounded_device_class_answer
    is_environment_status_query = _is_environment_status_query
    handle_status_query = _handle_status_query
    build_environment_status_reply = _build_environment_status_reply
    align_status_reply_with_backend_facts = _align_status_reply_with_backend_facts
