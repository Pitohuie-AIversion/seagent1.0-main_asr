"""
dialogue_manager.py - 对话主控制器

协调提取、验证、知识检索、响应生成的完整流程。

阶段状态机:
  collecting
    → blocked_hard   (硬违规阻塞)
    → blocked_soft   (软违规阻塞)
    → confirming     (字段齐全无阻塞，等待确认)
    → done           (确认，输出最终JSON)
    → rejected       (拒绝)

约束检查策略:
  - 字段变化后增量检查
  - Hard违规阻塞，连续失败达上限则拒绝
  - Soft违规询问一次，用户可忽略并加入白名单
  - 白名单key: (field, str(value), constraint_id)，字段值变化时失效
"""

import copy
import json
import logging
import math
import re
import threading
import uuid
from dataclasses import replace
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

from .llm_client import LLMClient
from .model_profile import (
    ModelRole,
    _is_unsupported_role_keyword_error,
    is_normalization_contract_v2_enabled,
    is_session_state_v2_enabled,
    is_task_patch_v2_enabled,
)
from .session_state_shadow import (
    compare_session_state_shadow,
    record_shadow_metric,
    should_run_session_state_shadow,
)
from .session_state import (
    ConversationState,
    ExecutionControlState,
    SessionState,
    StateContractError,
    TaskLifecycleState,
    VALID_DIALOGUE_MODES,
    VALID_PHASES,
    VALID_TASK_MODES,
    session_state_from_legacy_snapshot,
    session_state_to_legacy_fields,
    validate_task_phase_transition,
)
from .normalization_contract import (
    NORMALIZATION_RUNTIME_PASSTHROUGH_KEYS,
    NormalizationApplyPlan,
    normalize_task_patch,
    normalized_task_patch_to_apply_plan,
    validate_normalization_runtime_flags,
)
from .task_patch import build_task_patch, task_patch_to_legacy_updates
from .knowledge_retriever import KnowledgeBase, RobotSelectionDataError
from .extractor import TASK_SELECTION_FIELDS, ParameterExtractor, explicit_depth_metres
from . import key_field_evidence as evidence
from .depth_measurement import background_depths
from .draft_result import assignment_keys, depth_read_reply, draft_result, read_state_fallback, same_depth_assignment
from .publication_review import draft_version, has_conflict, missing_required
from .mission_language import (
    EN_FIELD_LABELS,
    EN_MISSION_VALUES,
    english_command,
    english_constraint_message,
    is_chinese_prose,
    wants_english_reply,
)
from .task_slot_filter import TaskSlotFilter
from .task_capability_adapter import TaskCapabilityAdapter

_USER_FACING_EXCLUDED_KEYS = {
    "raw_oilfield_name",
    "oilfield_match_status",
    "oilfield_match_confidence",
    "oilfield_match_evidence",
    "oilfield_match_candidates",
    "pending_oilfield_name",
    "pending_oilfield_candidates",
    "_rov_candidates",
}

_ENVIRONMENT_STATUS_SUBJECT_TERMS = (
    "环境",
    "海况",
    "水文",
    "海流",
    "水流",
    "流速",
    "浑浊",
    "浊度",
    "能见度",
    "障碍物",
    "母船支援",
)

_RETIRED_VESSEL_FIELD_TEXT = re.compile(
    r"船号|(?:支持船|母船)(?!\s*(?:支援|支持|连接))"
    r"|\b(?:support[ -]+vessel|mother[ -]*ship)\b(?![ -]+support)",
    re.IGNORECASE,
)

_RETIRED_VESSEL_REMOVAL_COMMAND = re.compile(
    r"(?:请\s*)?(?:取消|撤销|删除|清除|移除|去掉)\s*"
    r"(?:(?:当前|本次|这个)?(?:任务|草稿|工单)(?:里|中)?的?)?\s*"
    r"(?:(?:支持船|母船)(?:的?(?:编号|船号|信息|字段|选择|配置|修改))?|船号)"
    r"|(?:please\s+)?(?:cancel|remove|clear|delete|drop)\s+(?:the\s+)?"
    r"(?:(?:this\s+|current\s+)?(?:task|draft|work order)['’]s\s+)?"
    r"(?:support[ -]+vessel|mother[ -]*ship)(?:\s+(?:id|number|field|selection|information))?"
    r"(?:\s+from\s+(?:the\s+|this\s+)?(?:current\s+)?(?:task|draft|work order))?",
    re.IGNORECASE,
)

_DRAFT_WRITE_CLAIM = re.compile(
    r"(?:已(?:经)?|成功)(?:(?:为您|帮您|给您|为你|帮你|将|把)\s*)*"
    r"(?:锁定|创建|新建|建立|建好|写入|记录|保存|确认|下发|发布)"
    r"|(?:草稿|任务|工单|任务类型).{0,22}(?:建好了|创建成功|已(?:经)?(?:创建|建好|锁定|写入|保存|发布|下发))"
    r"|\b(?:created|saved|recorded|locked in|published|dispatched)\b.{0,30}\b(?:draft|task|inspection)\b"
    r"|\b(?:draft|task|inspection)\b.{0,30}\b(?:created|saved|recorded|locked in|published|dispatched)\b",
    re.I,
)

_DRAFT_MUTATION_CLAIM = re.compile(
    r"(?:已(?:经)?|成功)(?:为[您你]|帮[您你]|替[您你]|给[您你])?\s*"
    r"(?:修改|更新|改成|改为|设(?:置)?为|切换|建好|(?:创|新)建.{0,18}草稿|记录|记下|保存|写入)"
    r"|(?:已(?:经)?|成功)(?:把|将)[^。！？；;\n]{0,50}(?:修改|更新|改[为成]|设为|切换|加急)"
    r"|\b(?:I(?:'ve| have)?|we(?:'ve| have)?)\s+(?:updated|changed|edited|created|saved|switched)\b"
    r"|\b(?:draft|depth|priority|mode)\b[^.!?\n]{0,28}\b(?:has been|was|is now)\s+"
    r"(?:updated|changed|edited|created|saved|switched)\b",
    re.I,
)


def _without_draft_mutation_claims(reply: str) -> str:
    sentences = re.split(r"(?<=[。！？!?；;\n])|(?<=\.)(?=\s)", reply)
    return "".join(sentence for sentence in sentences if not _DRAFT_MUTATION_CLAIM.search(sentence)).strip()


_INTERNAL_DETAIL = re.compile(r"(?<![a-z0-9_])[a-z]+_[a-z_]+(?![a-z0-9_])|[{}]", re.I)
_DEPTH_TEXT = re.compile(r"水深|深度|\bdepth\b", re.I)


def _diagnostic_keys(item, labels, accepted):
    # TaskPatch requires strings. New structured diagnostics are JSON, but
    # older snapshots can also contain a Python representation.
    if isinstance(item, str) and item.startswith("{"):
        try:
            item = json.loads(item)
        except (ValueError, RecursionError):
            pass
    if isinstance(item, dict):
        field = item.get("field") or item.get("canonical_key")
        if isinstance(field, str) and field in labels:
            return [field]
        raw = item.get("raw_text")
        if raw:
            for key, value in accepted.items():
                if raw == value and key in labels:
                    return [key]
    text = str(item)
    keys = [key for key in labels if re.search(rf"(?<![a-z0-9_]){re.escape(key)}(?![a-z0-9_])", text)]
    return keys or (["water_depth"] if "水深" in text else [])


def _field_aliases(missing_fields, labels):
    aliases = {key: key for key in labels}
    for names in (FIELD_LABELS, EN_FIELD_LABELS):
        aliases.update({label: key for key, label in names.items() if key in labels})
    aliases.update({"作业机器人系列": "equipment_family", "作业设备型号": "equipment_type",
                    "任务开始时间": "start_time", "任务结束时间": "end_time", "水深": "water_depth"})
    aliases.update({field["label"]: field["key"] for field in missing_fields or []
                    if field.get("key") in labels and field.get("label")})
    return aliases


def _diagnosed_keys(diagnostics, aliases):
    return {key for label, key in aliases.items() if any(label in line for line in diagnostics)}


def _visible_diagnostics(items, labels, accepted, missing, english, aliases=None):
    """Keep structured model diagnostics internal. Surface only their field labels."""
    aliases = aliases or _field_aliases([], labels)
    resolved = {labels[key] for key in accepted if key in labels}
    pending = {labels[key] for key in missing if key in labels}
    fallback = "Please clarify your input" if english else "请确认本轮未识别的内容"
    visible = []
    for item in items:
        text = str(item).strip()
        if not text or _RETIRED_VESSEL_FIELD_TEXT.search(text):
            continue
        if not isinstance(item, dict) and not text.startswith("{") and internal_text(text):
            continue
        if isinstance(item, str) and not re.search(r"[{}]|raw_text|raw_value|canonical_key", text):
            text = _INTERNAL_DETAIL.sub(lambda match: labels.get(match[0], match[0]), text)
        if isinstance(item, dict) or _INTERNAL_DETAIL.search(text):
            keys = _diagnostic_keys(item, labels, accepted)
            if keys:
                visible.extend(labels[k] for k in keys if k not in accepted and k not in missing)
            else:
                visible.append(fallback)
            continue
        # A bare schema label is a prompt, not evidence that the user
        # attempted a field. Preserve actual validation reasons below.
        canonical = aliases.get(text.rstrip("。.:："))
        if canonical in missing or canonical in accepted:
            continue
        if text in pending or text in resolved:
            continue
        if _DRAFT_WRITE_CLAIM.search(text) or re.search(r"已提取|已记录|记录为|已保存|已写入|保存成功|成功保存", text):
            continue
        if any(label in text for label in resolved) and ("无法解析" in text or "Invalid datetime format" in text):
            continue
        visible.append(text)
    return list(dict.fromkeys(visible))


_REALTIME_STATUS_TERMS = (
    "现在",
    "当前",
    "实时",
    "最新",
    "状态",
    "情况",
    "如何",
    "怎么样",
    "怎样",
)


def sanitize_user_facing_json(data: dict) -> dict:
    if not isinstance(data, dict):
        return data
    return {
        k: v for k, v in data.items()
        if not str(k).startswith("_") and str(k) not in _USER_FACING_EXCLUDED_KEYS
    }

from . import intake_guidance
from .normalizer import FieldNormalizer
from .output_builder import OutputBuilder
from .validator import TaskValidator, Violation, ValidationResult, is_telemetry_readiness
from .prompts import (
    OFF_TOPIC_REJECT_TEMPLATE,
    build_general_chat_messages,
    build_knowledge_responder_messages,
    build_status_responder_messages,
)
from .task_urgency import (
    analyze_urgency, answers_task_question, mentioned_tasks, refers_to_current_task,
    requests_execution_control, requests_new_task, resolve_urgency_change, urgency_claim,
)
from .task_intent_builder import TaskIntentBuilder
from .relative_time_parser import TemporalKind, parse_relative_datetime_detail
from .publication_review import verify_publication_review, verify_warning_review
from .publication_receipt import archive_headline
from .telemetry_observations import OBSERVATIONS, equivalent_resample, observation_age_limits, observation_problems
from .simulated_time import evaluate_at, evaluate_turn_at, get_current_datetime, get_telemetry_clock, uses_system_clock
from . import catalogue_options, field_basis, read_context, read_routing, repeat_guidance, worksheet_options
from . import time_decision as times
from .time_context import get_time_context, is_standalone_time_query
from .coord_parser import ROUTE_KEYS, RouteEdit, inspect_route, parse_coordinate_updates
from . import coord_parser
from .oilfield_linker import OilfieldEntityLinker, _UNSET
from . import task_intent_builder as _ti_builder_module
from .id_sequence import validate_intent_id, validate_task_id, validate_task_id_for_task_type, next_daily_id
from .slot_store import (
    BASE_SLOT_TYPES,
    DEFERRED_UNIT_SOURCE,
    Slot,
    SlotStore,
    SnapshotValidationError,
    ValidationAcknowledgement,
    normalize_slot_value_type,
    reset_slot_to_missing,
)

from .exceptions import ArchiveReviewRequired, TaskPersistenceError, IntentIdConflict, IdReservationError, TaskRollbackError
from .intent_router import IntentRouter, IntentRouteResult
from .public_diagnostics import clarification, internal_text, model_answer
from .intake_evidence import IntakeEvidence, form_query_reply, inspect_form
from .trial_metrics import classify_confirmation, classify_validation, measure_stage
from .trial_schedule import plan_beyond_trial
from .draft_turn import (
    depth_answer_segments,
    evidence_text, has_business_question, scope_draft_turn,
    select_current_draft_condition, select_turn_segments, stated_in_draft_text, turn_segments,
    write_projection,
)
from .business_queries import (
    standalone_read_answer,
    device_depth_answer, grounded_project_answer, is_read_depth_context,
    robot_recommendation_answer, task_key_for_query, task_status_question,
)


def _clean_markdown_markers(text: str) -> str:
    """Remove redundant Markdown bold/heading markers from API plain-text replies."""
    if not text:
        return text
    cleaned = re.sub(r"\*\*([^\n]+?)\*\*", r"\1", text)
    cleaned = re.sub(r"^[ \t]*#{1,6}[ \t]+", "", cleaned, flags=re.MULTILINE)
    return cleaned
from . import payload_editor, device_authorization, device_consistency
from .knowledge_query_service import read_turn, catalogue_answer, status_target, telemetry_issue
from .query_context import Scope, task_history, last_query_context, scope_for, explicit_query
from . import decision_trace
from .draft_routing import project_draft_route
from .draft_transition import changed_parameters, constraint_scope, plan_progress, record_review, valid_task_key
from .parameter_intent import decide_parameters, device_instruction, edit_with_menu
from .turn_decisions import (
    JobChoice, apply_device_evidence, choose, compatible_units, device_intent, class_mismatch_reply, selection_mismatch,
    device_change_declined, device_reference_only, separate_requests,
)
from .task_request_guard import analyze_task_request, continues_draft_collection, explicit_draft_task
from .result_paths import get_task_dir
from .visible_selection_provenance import (
    build_candidate_terms,
    parse_ordinal_reference,
    visible_ordinal_matches_candidate,
)


HARD_REFUSAL_LIMIT = 4   # 连续拒绝上限

FIELD_LABELS = {
    "task_id":             "任务编号",
    "task_type":           "任务类型",
    "start_time":          "开始时间",
    "end_time":            "结束时间",
    "cable_position":      "管缆位置",
    "cable_type":          "管缆类型",
    "start_point":         "起始点经纬度",
    "end_point":           "结束点经纬度",
    "water_depth":         "水深（米）",
    "equipment_class":     "机器人类别",
    "equipment_family":    "机器人系列",
    "equipment_type":      "设备型号",
    "equipment_name":      "设备全称",
    "equipment_unit_id":   "具体机器人编号",
    "payload":             "携带工具",
    "oilfield_name":       "油田名称",
    "oilfield_coordinates":"油田经纬度",
    "wellhead_id":         "井口编号",
    # 采油树不再区分立式/卧式，停用该状态标签。
    # "tree_type":           "采油树类型",
}

RECOMMENDATION_FIELD_BY_SUBJECT = {
    "device_class": "equipment_family",
    "device_family": "equipment_family",
    "device": "equipment_type",
}
ROBOT_CASCADE_FIELDS = {
    "equipment_class",
    "equipment_family",
    "equipment_type",
    "equipment_unit_id",
}
OILFIELD_CONTEXT_FIELDS = {
    "oilfield_name",
    "oilfield_coordinates",
    "raw_oilfield_name",
    "oilfield_match_status",
    "oilfield_match_confidence",
    "oilfield_match_evidence",
    "oilfield_match_candidates",
    "oilfield_entity_id",
    "pending_oilfield_name",
    "pending_oilfield_candidates",
}
TASK_TRANSITION_NON_INHERITED_FIELDS = {
    "task_type",
    "payload",
    "equipment_name",
    *ROBOT_CASCADE_FIELDS,
    *OILFIELD_CONTEXT_FIELDS,
}

# 软约束忽略关键词
SOFT_IGNORE_KEYWORDS = {"忽略", "继续", "确认", "无视", "不管", "没关系", "ok", "好的", "是"}


class DialogueManager:
    def __init__(
        self,
        llm: Optional[LLMClient] = None,
        kb: Optional[KnowledgeBase] = None,
        session_id: str | None = None,
    ):
        if kb is None:
            kb = KnowledgeBase()
        if llm is None:
            llm = LLMClient(None, None)
        self.llm = llm
        self.kb = kb
        self.session_id = session_id
        self._reply_in_english = False
        self.last_turn_result = None
        self.deferred_guidance = set()
        self.field_basis = {}
        self.field_attempts = {}
        self.pending_fields = {}
        self.extractor = ParameterExtractor(llm)
        # LHL 归一化器采用确定性规则，不依赖 LLM 猜测合法字段值。
        self.normalizer = FieldNormalizer()
        self.builder = OutputBuilder(kb)
        self.validator = TaskValidator(kb)
        self.oilfield_linker = OilfieldEntityLinker(kb.environment, getattr(kb, "constraints", None))
        self.intent_router = IntentRouter(llm)
        self.slot_filter = TaskSlotFilter(kb.task_schemas)
        self.capability_adapter = TaskCapabilityAdapter(kb.task_schemas)

        # 对话核心状态
        self.conversation_history: list[dict] = []
        self.slot_store = SlotStore(kb)
        self.task_state: dict = self.slot_store.get_task_state()
        self.mode: str = "normal"
        self._job_choices: tuple[JobChoice, ...] = ()
        self._pending_urgency: bool | None = None
        self.phase: str = "collecting"
        self.final_result: dict | None = None
        self.awaiting_final_confirm = False
        self.task_start_now = False

        # 约束管理状态
        self._blocking_violations: list[Violation] = []
        self.ignored_soft_warning_ids: set[str] = set()
        self.pending_warning_violations: list[Violation] = []
        self._soft_whitelist: set[tuple[str, str, str]] = set()
        self._hard_refusal_counts: dict[str, int] = {}

        # ROV候选暂存
        self._pending_rov_candidates: list[dict] = []

        # 缓存构建结果
        self._last_built_json: dict = {}
        self._last_missing: list[dict] = []

        # 会话锁（按 session 隔离并发控制）
        self._session_lock = threading.RLock()
        # Outlive the short reply cache, but never persist message bodies or replay keys in history.
        self._applied_chat_turns: dict[str, tuple[bytes, str | None]] = {}
        self.archive_review_id = None
        self._decision_revision = 0
        self._field_anomaly_report: dict | None = None
        self.history_pending = False

        # 内存控制状态（Issue #10 运行期控制请求记录）
        self.control_state: str = "idle"
        self.last_control_request: dict | None = None

        # 会话模式状态（Issue #10 会话模式管理）
        self.dialogue_mode: str = "task_collection"
        self.last_mode_transition: dict | None = None
        self.mode_transition_history: list[dict] = []

    def _ensure_payload_guidance(self, text: str, missing_fields: list) -> str:
        return self.capability_adapter.format_payload_guidance(text, missing_fields)

    @property
    def task_id_preview(self) -> str | None:
        """只读预览属性：草稿阶段预估的下一个任务业务编号（仅供 UI/API 展示）。"""
        if self.slot_store:
            slot = self.slot_store.slots.get("task_id")
            if slot and slot.status == "candidate" and slot.candidate_value is not None:
                return slot.candidate_value
        return None

    def _switch_dialogue_mode(
        self,
        new_mode: str,
        *,
        source: str = "rule",
        confidence: float = 1.0,
        reason: str = "",
        restore_transition_state: tuple[dict | None, list[dict]] | None = None,
    ) -> None:
        """Issue #10 统一模式切换方法：记录切换元数据与历史轨迹。"""
        old_mode = getattr(self, "dialogue_mode", "task_collection")
        if is_session_state_v2_enabled():
            if old_mode not in VALID_DIALOGUE_MODES:
                raise StateContractError(f"Invalid old dialogue_mode in runtime: {old_mode!r}")

        changed_at = datetime.now(timezone.utc).isoformat()
        transition = {
            "from": old_mode,
            "to": new_mode,
            "source": source,
            "confidence": confidence,
            "reason": reason,
            "changed_at": changed_at,
        }

        cand_mode = new_mode
        if restore_transition_state is not None:
            restored_last, restored_history = restore_transition_state
            cand_last_transition = copy.deepcopy(restored_last)
            cand_history = copy.deepcopy(restored_history)
        elif old_mode != new_mode:
            cand_last_transition = transition
            hist = list(getattr(self, "mode_transition_history", []) or [])
            hist.append(transition)
            if len(hist) > 50:
                hist.pop(0)
            cand_history = hist
        else:
            cand_last_transition = getattr(self, "last_mode_transition", None)
            cand_history = list(getattr(self, "mode_transition_history", []) or [])

        if is_session_state_v2_enabled():
            _cand_conv = ConversationState(
                dialogue_mode=cand_mode,
                last_mode_transition=cand_last_transition,
                mode_transition_history=cand_history,
            )

        self.dialogue_mode = cand_mode
        if old_mode != new_mode or restore_transition_state is not None:
            self.last_mode_transition = cand_last_transition
            self.mode_transition_history = cand_history

    def _set_execution_control_state(
        self,
        control_state: str,
        last_control_request: dict | None,
        *,
        reason: str = "",
        source: str = "runtime",
    ) -> None:
        """Issue #10 / G3.3-B 统一 Execution Control 修改入口。

        Runtime 修改 control_state 与 last_control_request 两个字段的唯一入口。
        """
        if is_session_state_v2_enabled():
            if control_state != "idle" and self.phase != "done":
                raise StateContractError(
                    f"Cannot set non-idle execution control state '{control_state}' when task phase is '{self.phase}' (must be 'done')"
                )
            _cand_exec = ExecutionControlState(
                control_state=control_state,
                last_control_request=last_control_request,
            )

        self.control_state = control_state
        self.last_control_request = copy.deepcopy(last_control_request) if last_control_request is not None else None

    def _transition_phase(
        self,
        new_phase: str,
        *,
        reason: str = "",
        source: str = "runtime",
    ) -> None:
        """Issue #10 / G3.3-A & G3.4-A 统一 Task Phase 修改入口。

        只负责 phase 状态迁移。
        在 session_state_v2=true 时增加 old_phase, new_phase 及 transition edge 的合法性校验。
        """
        if is_session_state_v2_enabled():
            old_phase = getattr(self, "phase", "collecting")
            validate_task_phase_transition(old_phase, new_phase)

        self.phase = new_phase

    def _build_session_state_contract(self) -> SessionState:
        """从 DialogueManager 当前 Runtime 内存字段构造 SessionState 合约。无副作用，纯只读校验。"""
        conv = ConversationState(
            dialogue_mode=getattr(self, "dialogue_mode", "task_collection"),
            last_mode_transition=getattr(self, "last_mode_transition", None),
            mode_transition_history=getattr(self, "mode_transition_history", []),
        )
        task = TaskLifecycleState(
            phase=getattr(self, "phase", "collecting"),
            mode=getattr(self, "mode", "normal"),
            awaiting_final_confirm=getattr(self, "awaiting_final_confirm", False),
        )
        exec_ctrl = ExecutionControlState(
            control_state=getattr(self, "control_state", "idle"),
            last_control_request=getattr(self, "last_control_request", None),
        )
        return SessionState(
            schema_version=2,
            conversation=conv,
            task=task,
            execution=exec_ctrl,
        )

    def _apply_session_state_contract(self, state: SessionState) -> None:
        """将已校验通过的 SessionState 合约对象字段写入 DialogueManager 内存状态。"""
        fields = session_state_to_legacy_fields(state)
        self.phase = fields["phase"]
        self.mode = fields["mode"]
        self.awaiting_final_confirm = fields["awaiting_final_confirm"]
        self.dialogue_mode = fields["dialogue_mode"]
        self.last_mode_transition = copy.deepcopy(fields["last_mode_transition"])
        self.mode_transition_history = [copy.deepcopy(t) for t in fields["mode_transition_history"]]
        self.control_state = fields["control_state"]
        self.last_control_request = copy.deepcopy(fields["last_control_request"])




    # --------------------------------------------------------------------------
    # 主入口
    # --------------------------------------------------------------------------

    def process(self, user_message: str, request_id: str = "req_default", language: str | None = None, *, unit_card=False, option_card=None) -> str:
        with self._session_lock, read_context.bound(self):
            self.last_turn_result = None
            self.turn_control_request = None
            self._turn_start_version = draft_version(self)
            self._turn_evidence = set()
            self._turn_rejections = {}
            self._intake_prompt = None
            previous_urgency = self._pending_urgency
            previous_version = self.slot_store.version
            # State refreshes belong to telemetry updates and task transitions.
            self._reply_in_english = wants_english_reply(user_message, language)
            try:
                urgency = analyze_urgency(user_message)
                prior_menu = worksheet_options.visible_menu(self)
                prediction = read_context.shadow(self, user_message, request_id)
                history_start = len(self.conversation_history)
                before_mode = self.mode
                if option_card is not None:
                    reply = worksheet_options.choose(self, option_card, user_message, request_id)
                elif unit_card:
                    reply = self._select_unit_card(user_message, request_id)
                elif times.ELAPSED_OFFSET.search(user_message) and not requests_execution_control(user_message):
                    # Keep the user's reference instant stable across planning,
                    # extraction and draft validation. Dispatch uses its own clock.
                    with evaluate_turn_at(get_current_datetime()):
                        reply = self._process_requests(user_message, request_id)
                else:
                    reply = self._process_requests(user_message, request_id)
                # A repeated explicit value can be classified as a status query.
                # Still acknowledge that exact value without claiming a new write.
                depth = self.slot_store.get_task_state().get("water_depth")
                if (self.last_turn_result is None and depth is not None
                        and self.phase not in {"done", "rejected"}
                        and self._turn_start_version == draft_version(self)
                        and same_depth_assignment(user_message, depth)):
                    reply = self._receipt_reply(
                        request_id, self.task_state, {"water_depth": depth}, [], self._last_missing,
                    )
                if urgency.related and before_mode == self.mode and urgency_claim(reply) and (
                    self.mode == "normal" or self.dialogue_mode != "task_collection"
                ):
                    reply = self._current_urgency_summary()
                guidance = repeat_guidance.update(self, {} if unit_card else self._turn_rejections, request_id)
                if guidance:
                    reply += "\n" + guidance
                if self.deferred_guidance:
                    self.deferred_guidance.difference_update(self.slot_store.get_task_state())
                if len(self.conversation_history) > history_start:
                    for message in self.conversation_history[history_start:]:
                        if message["role"] == "user":
                            message["content"] = user_message
                            break
                    if self.conversation_history[-1]["role"] == "assistant":
                        if (prior_menu and prior_menu["version"] != draft_version(self)
                                and "option_menu" not in self.conversation_history[-1]):
                            self.conversation_history[-1]["retired_option_kind"] = prior_menu["kind"]
                        if self._intake_prompt and self._intake_prompt[0] in reply:
                            reply = worksheet_options.attach_prompt(self, reply, *self._intake_prompt)
                        self.conversation_history[-1]["content"] = reply
            finally:
                self._reply_in_english = False
                if self._pending_urgency is not previous_urgency:
                    self.slot_store.advance_draft_after(previous_version)
            if self.last_turn_result is not None:
                self.last_turn_result["version_after"] = draft_version(self)
                self.last_turn_result["reply"] = reply
            read_context.compare(self, request_id, prediction, self._turn_start_version)
            self._run_session_state_shadow_check(checkpoint="process", request_id=request_id)
            return reply

    def _run_session_state_shadow_check(
        self,
        checkpoint: str,
        request_id: str | None = None,
    ) -> None:
        """在稳定边界运行 SessionState V2 Shadow 旁路比较（只读、不干预、异常隔离、日志脱敏）。"""
        if not should_run_session_state_shadow(self.session_id):
            return

        try:
            snapshot = self.export_snapshot()
            result = compare_session_state_shadow(snapshot, checkpoint=checkpoint, request_id=request_id)
            if result.classification == "PARITY":
                record_shadow_metric("parity")
                logger.info(
                    "[SESSION_STATE_SHADOW_PARITY] checkpoint=%s request_id=%s",
                    checkpoint,
                    request_id,
                )
            elif result.classification == "STRICT_REJECTED":
                record_shadow_metric("strict_rejected")
                logger.warning(
                    "[SESSION_STATE_SHADOW_STRICT_REJECTED] checkpoint=%s request_id=%s exc_type=%s",
                    checkpoint,
                    request_id,
                    result.exception_type,
                )
            elif result.classification == "MISMATCH":
                record_shadow_metric("mismatch")
                logger.warning(
                    "[SESSION_STATE_SHADOW_MISMATCH] checkpoint=%s request_id=%s diff_fields=%s",
                    checkpoint,
                    request_id,
                    result.diff_fields,
                )
        except Exception as exc:
            record_shadow_metric("error")
            logger.warning(
                "[SESSION_STATE_SHADOW_ERROR] checkpoint=%s request_id=%s exc_type=%s",
                checkpoint,
                request_id,
                type(exc).__name__,
            )

    def _read_projection(self, message: str, route: IntentRouteResult) -> str:
        plan = route.interaction_plan
        if not plan or plan.operation != "READ" or plan.request_scope == "off_topic":
            return ""
        parts = turn_segments(message)
        if any(scope_draft_turn(parts[key]).off_topic for key in plan.read_segments if key in parts):
            return ""
        read_ids = set(plan.read_segments)
        read_ids.update(
            number + 1 for number in plan.read_segments
            if parts.get(number, "").endswith(("，", ",")) and is_read_depth_context(parts.get(number + 1, ""))
        )
        return select_turn_segments(message, tuple(read_ids))

    def _ground_read_reply(self, reply: str) -> str:
        facts = read_state_fallback(reply, self.slot_store.get_task_state(), self._reply_in_english)
        if facts is not None:
            return facts
        return _without_draft_mutation_claims(reply) or (
            "No task fields were recorded in this turn."
            if self._reply_in_english else "本轮未写入任务状态。"
        )

    def _answer_projected_read(self, message: str, route: IntentRouteResult, request_id: str) -> str:
        # Schema, slot summaries and KB lookups below are already authoritative.
        # Only the free-form handlers at the end require claim verification.
        plan = route.interaction_plan
        key = self.task_state.get("task_type_key")
        query = explicit_query(self.kb, message, **last_query_context(self.conversation_history),
                               selected=self.task_state.get("equipment_unit_id"), task_key=key)
        if query and query.scope != Scope.REALTIME and (query.subject or not plan.subject_text):
            return catalogue_answer(self.kb, query)
        facts = standalone_read_answer(self.kb, message) or grounded_project_answer(self.kb, message, key)
        if facts:
            return facts
        query_task = task_key_for_query(self.kb, message, key)
        if "草稿" in message and "水深" in message and re.search(r"(?:什么|哪个)阶段", message):
            return "在草稿收集阶段可以查看和修改作业水深。发布后修改需要按工单变更流程处理。"
        if query_task and re.search(
            r"(?:必填|需要).{0,10}字段|字段.{0,12}(?:requires|required)|draft.{0,18}requires",
            message, re.I,
        ):
            task_state = self.task_state if query_task == key else {}
            required = self.builder.get_required(query_task, self.mode, task_state)
            labels = [
                (EN_FIELD_LABELS.get(field["key"], field["key"]) if self._reply_in_english
                 else field.get("label") or FIELD_LABELS.get(field["key"], field["key"]))
                for field in required if field.get("key")
            ]
            if labels:
                if self._reply_in_english:
                    return f"The draft requires: {', '.join(labels)}."
                return f"这类任务草稿的必填字段有：{'、'.join(labels)}。"
        if query_task and "管缆类型" in message and re.search(r"可选|哪些|支持", message):
            schema = self.builder.get_schema(query_task, self.mode)
            field = next((item for item in schema if item.get("key") == "cable_type"), {})
            options = field.get("allowed_values") or []
            if options:
                return f"当前配置的管缆类型有：{'、'.join(options)}。"
        if route.query_intent == "TASK_STATUS" or (
            plan.subject_type == "task"
            and plan.relation in {"status", "missing_fields", "filled_fields"}
        ) or task_status_question(message):
            if not key:
                return "当前没有任务草稿。创建草稿后，可在任务参数中查看起止时间和待填字段。"
            name = self.task_state.get("task_type") or key
            missing = [field.get("label") or field.get("key") for field in self._last_missing]
            _skip_status_keys = {
                "task_type", "task_type_key", "task_id", "intent_id",
                "raw_oilfield_name", "oilfield_entity_id", "oilfield_match_status",
                "oilfield_match_confidence", "oilfield_match_evidence",
                "oilfield_match_candidates", "pending_oilfield_name",
                "pending_oilfield_candidates", "emergency_mode", "rov_description", "internal_id",
            }
            schema_order = [
                f.get("key") for f in self.builder.get_schema(key, self.mode)
                if f.get("key") and f.get("type") not in ("auto", "fixed")
            ]
            ordered_keys = list(dict.fromkeys([
                *schema_order,
                *(k for k in ("equipment_class", "equipment_name", "oilfield_name", "oilfield_coordinates") if k in self.task_state),
            ]))
            raw_filled = {
                k: self.task_state[k]
                for k in ordered_keys
                if k not in _skip_status_keys and self.task_state.get(k) not in (None, "", [], {})
            }
            display_filled = self._get_committed_update_display_values(raw_filled)
            filled = "、".join(
                f"{FIELD_LABELS.get(k, k)} {display_filled.get(k, v)}"
                for k, v in raw_filled.items()
            )
            return (
                f"当前有一张{name}草稿。"
                + (f"已填写：{filled}。" if filled else "")
                + (f"待补充：{'、'.join(missing)}。" if missing else "当前没有待填的必填项。")
            )
        if "准入" in message and "发布" in message and ("区别" in message or plan.relation == "compare"):
            return (
                "准入是发布前校验，依据任务参数、设备能力及环境约束判断任务能否继续。"
                "工单发布是在任务信息齐全并经用户确认后，将任务正式记录为工单。"
                "准入通过只是具备发布条件，是否下发仍由工单状态和下发前校验决定。"
            )
        if query_task and ("支持" in message or plan.relation == "supports") and (
            "坐标" in message and ("起点" in message or "终点" in message)
        ):
            schema = self.builder.get_schema(query_task, self.mode)
            keys = {item.get("key") for item in schema}
            outputs = [
                name for field, name in (("start_point", "起点坐标"), ("end_point", "终点坐标"))
                if field in keys
            ]
            if outputs:
                return f"该任务支持填写{'和'.join(outputs)}。请提供对应的经纬度。"
        if plan.subject_type in {"device", "device_class", "device_family"} or (
            re.search(r"机器人|设备|机型|型号|ROV|AUV", message, re.I)
            and re.search(r"推荐|首选|建议|筛选|适用|适合|满足|\d+(?:\.\d+)?\s*(?:米|m\b)", message, re.I)
            and not re.search(r"工具|载荷|负载|搭载|加装|自带|固有", message)
        ):
            scope = scope_for(message, route.query_intent, plan.relation, plan.source_policy)
            scoped_key = None if scope == Scope.CATALOG else key
            answer = device_depth_answer(
                self.kb,
                message,
                plan.relation if plan.relation in {"compare", "recommend", "capabilities", "limitations", "supports"} else "recommend",
                scoped_key,
            )
            if not answer and not key:
                answer = robot_recommendation_answer(self.kb, message, scoped_key or key)
            if answer:
                return answer
        if self._is_environment_status_query(message, route):
            answer = self._handle_status_query(message, route, as_environment_status=True)
        elif route.query_intent == "DEVICE_STATUS":
            answer = self._handle_status_query(message, route)
        else:
            answer = self._handle_knowledge_query(message, route, request_id, scoped_read=True)
        return self._ground_read_reply(answer) if answer else ""

    def _answer_followup_read(self, message: str, plan, request_id: str) -> str:
        if not plan or not plan.read_followup:
            return ""
        route = plan.read_followup.to_intent_route_result()
        projection = self._read_projection(message, route)
        if not projection:
            return ""
        # A planner can mistake a fragment of a depth edit for a request
        # for equipment advice. Never make that fragment a confirmable choice.
        if (plan.read_followup.relation == "recommend"
                and plan.read_followup.subject_type in RECOMMENDATION_FIELD_BY_SUBJECT
                and not device_authorization.requests_advice(projection)):
            return ""
        return self._answer_projected_read(projection, route, request_id)

    def _handle_non_task_route(self, user_message: str, route: IntentRouteResult, request_id: str) -> str:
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

        projection = self._read_projection(user_message, route)
        plan = route.interaction_plan
        if projection:
            reply = self._answer_projected_read(projection, route, request_id)
            if plan.request_scope == "mixed_off_topic":
                reply += ("\nI can only help with the underwater operations part of this request."
                          if self._reply_in_english else "\n这条消息里的其他请求超出了水下作业支持范围。")
        elif plan and plan.operation == "READ" and (
            plan.read_segments or plan.request_scope in {"off_topic", "reported", "mixed", "mixed_off_topic"}
        ):
            reply = OFF_TOPIC_REJECT_TEMPLATE if plan.request_scope in {"off_topic", "mixed_off_topic"} \
                else "请单独说明本轮要查询的水下业务问题。"
        elif not scope_draft_turn(user_message).off_topic and (
            facts := grounded_project_answer(self.kb, user_message, self.task_state.get("task_type_key"))
        ):
            reply = facts
        elif self._is_environment_status_query(user_message, route):
            reply = self._handle_status_query(user_message, route, as_environment_status=True)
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

        if not projection:
            reply = self._ground_read_reply(reply)
        self.conversation_history.append({"role": "user", "content": user_message})
        self.conversation_history.append({"role": "assistant", "content": reply})
        if (plan and plan.operation == "READ" and query_intent in
                {"KNOWLEDGE_QA", "DEVICE_CAPABILITY", "TOOL_QUERY", "ENVIRONMENT_QUERY", "DEVICE_STATUS"}
                and scope_for(user_message, query_intent, plan.relation, plan.source_policy)
                in {Scope.CATALOG, Scope.REALTIME}):
            self._tag_knowledge_pair()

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
    def _extract_4part_payload_evidence(kb_evidence: dict) -> tuple[dict, dict | None]:
        selected = kb_evidence.get("selected_equipment_info")
        selected_dict = selected if isinstance(selected, dict) else {}
        rec4d = selected_dict.get("payload_recommendation_evidence")
        if not isinstance(rec4d, dict) or not rec4d.get("found"):
            top_rec4d = kb_evidence.get("payload_recommendation_evidence")
            if isinstance(top_rec4d, dict) and top_rec4d.get("found"):
                rec4d = top_rec4d
            else:
                rec4d = None
        return selected_dict, rec4d

    @classmethod
    def _should_render_4part_payload_qa(cls, kb_evidence: dict) -> bool:
        query_type = kb_evidence.get("query_type")
        query_mode = kb_evidence.get("query_mode")
        if query_type not in ("TOOL_QUERY", "DEVICE_CAPABILITY") and query_mode not in ("tool_list", "device_check"):
            return False
        _, rec4d = cls._extract_4part_payload_evidence(kb_evidence)
        if not rec4d:
            return False
        query_text = str(kb_evidence.get("query_text") or kb_evidence.get("_user_message") or "")
        if not query_text:
            return False
        rec_keywords = ("推荐", "配置", "载荷", "选配", "配载", "适合", "方案", "如何配", "怎么配", "带什么", "配什么")
        inventory_keywords = ("自带", "固有", "原装", "选装有哪些")
        has_rec_intent = any(kw in query_text for kw in rec_keywords)
        is_inventory = any(kw in query_text for kw in inventory_keywords)
        is_def_only = bool(re.search(r"是什么|是啥|干什么用|有什么用|用途|定义|简介", query_text)) and not has_rec_intent
        return has_rec_intent and not is_inventory and not is_def_only

    @staticmethod
    def _clip_clause(text: str, limit: int) -> str:
        s = re.sub(r"\s+", " ", str(text or "")).strip()
        if len(s) <= limit:
            return s
        for sep in ("。", "；", "，"):
            idx = s.rfind(sep, 0, limit)
            if idx >= max(16, limit // 2):
                return s[:idx]
        return s[: max(1, limit - 1)] + "…"

    @classmethod
    def _render_4part_payload_qa(
        cls,
        selected: dict,
        rec4d: dict,
        *,
        kb_evidence: dict | None = None,
    ) -> str:
        equip_name = rec4d.get("equipment_type") or selected.get("equipment_type") or "目标设备"
        mod_level = rec4d.get("modification_level") or "甲板增量加装"
        wb = rec4d.get("weight_budget") or {}
        cap_prof = rec4d.get("capability_profile") or selected.get("capability_profile") or {}
        hydro = rec4d.get("hydrology_context") or {}

        results = (kb_evidence or {}).get("results") or []
        unmet_depth = any(isinstance(r, dict) and r.get("matches_depth_condition") is False for r in results)
        depth_exceeded = bool(rec4d.get("depth_exceeded") or unmet_depth)
        if depth_exceeded:
            mod_level = "平台能力越界不适配"

        # 第一段：定性结论与配载等级
        depth_note = ""
        if depth_exceeded:
            target_d = hydro.get("water_depth_m") or ((kb_evidence or {}).get("depth_condition") or {}).get("depth_m")
            max_d = next((r.get("max_depth_m") for r in results if isinstance(r, dict) and r.get("max_depth_m") is not None), None)
            if target_d is not None and max_d is not None:
                depth_note = f"目标水深 {target_d:g} m 超出平台最大作业水深 {max_d:g} m，需升级深水平台。"
            elif target_d is not None:
                depth_note = f"目标水深 {target_d:g} m 超出平台额定耐压深度，需升级深水平台。"
        part1 = (
            f"1. 定性结论与配载等级：{equip_name}配载等级为「{mod_level}」。"
            f"{depth_note}能力适配不等于可直接发布/执行，正式发布前仍需核验参数、软硬约束与实时状态。"
        )

        # 第二段：本体在线基线与分级配载方案
        baseline = [x.get("name") for x in rec4d.get("baseline_online") or [] if x.get("name")]
        baseline_str = "、".join(baseline) if baseline else "无"

        def _fmt_rec_item(item: dict) -> str:
            name = item.get("name", "")
            dw = item.get("delta_weight_kg")
            w_txt = f"+{dw:g}kg" if isinstance(dw, (int, float)) else ""
            if item.get("mount_mode") == "slot_replacement" and item.get("replaces"):
                action = f"工位换装(拆【{item['replaces']}】换【{name}】{(' ' + w_txt) if w_txt else ''})"
            elif item.get("held_by_gripper") or item.get("deployment_method") == "manipulator_t_handle":
                action = f"{name}(夹爪持握{(' ' + w_txt) if w_txt else ''})"
            else:
                action = f"{name}{('(' + w_txt + ')') if w_txt else '(增量加装)'}"
            deps = item.get("co_mount_dependencies") or []
            if deps:
                dep_txt = "、".join(
                    f"{d['name']}({'已在线' if d.get('status') == 'baseline_online' else '需协同'})"
                    for d in deps
                )
                action += f"[依赖:{dep_txt}]"
            comps = [
                c for c in (item.get("recommended_companion_tools") or [])
                if isinstance(c, dict) and c.get("name") and c.get("status") in ("recommended_companion_addon", "already_recommended")
            ]
            if comps:
                comp_txt = "、".join(c["name"] for c in comps[:2])
                action += f"[配套:{comp_txt}]"
            return action

        core_items = (rec4d.get("core_task_recommendations") or [])[:5]
        cond_items = (rec4d.get("condition_enhancements") or [])[:3]
        core_str = "；".join(_fmt_rec_item(x) for x in core_items) if core_items else "无额外核心加装项"
        cond_str = "；".join(_fmt_rec_item(x) for x in cond_items) if cond_items else "当前工况下无额外增强项"

        max_w = wb.get("max_payload_weight_kg")
        if max_w is not None:
            budget_str = (
                f"预计新增 {wb.get('estimated_added_kg', 0):g} kg ≤ 上限 {max_w:g} kg"
                f"（余量 {wb.get('remaining_kg', 0):g} kg）"
            )
        else:
            budget_str = f"预计新增 {wb.get('estimated_added_kg', 0):g} kg"

        l0_ctx = rec4d.get("platform_mobility_and_utility_context") or []
        l0_line = ""
        if l0_ctx and any(e.get("reason_code") == "platform_l0_non_mission_payload" for e in (rec4d.get("capability_exclusions") or [])):
            l0_line = "\n- 平台构型(L0非任务外挂)：" + "、".join(x["name"] for x in l0_ctx[:3]) + "。"
        part2 = (
            f"2. 本体基线与分级配载方案：\n"
            f"- 在线基线(免装)：{baseline_str}。\n"
            f"- 核心推荐：{core_str}。\n"
            f"- 工况增强：{cond_str}。{l0_line}\n"
            f"- 余重核算：{budget_str}。"
        )

        # 第三段：平台能力与海工机理依据
        strengths = cls._clip_clause(cap_prof.get("engineering_strengths") or "", 90)
        rationales = [
            f"{x.get('name')}：{cls._clip_clause(x.get('rationale'), 48)}"
            for x in (core_items + cond_items)[:2]
            if x.get("rationale")
        ]
        mech_parts = []
        if strengths:
            mech_parts.append(strengths)
        if rationales:
            mech_parts.append("；".join(rationales))
        if hydro.get("turbidity") is not None and float(hydro["turbidity"]) >= 4.0:
            mech_parts.append(f"浊度 {hydro['turbidity']:g} 下采用浑水抑散射与声呐实现声光互补。")
        part3 = "3. 平台能力与海工机理依据：" + (" ".join(mech_parts) if mech_parts else "依据平台构型、水深与作业任务机理完成匹配。")

        # 第四段：作业边界、排除项与规则/状态预警
        boundary_parts = []
        exclusions = rec4d.get("capability_exclusions") or []
        if exclusions:
            excl_str = "；".join(
                f"{e.get('name')}({cls._clip_clause(e.get('reason'), 28)})"
                for e in exclusions[:3]
            )
            boundary_parts.append(f"受限排除：{excl_str}")
        if cap_prof.get("operational_limits"):
            boundary_parts.append("平台限值：" + cls._clip_clause(cap_prof["operational_limits"], 75))
        rules = rec4d.get("triggered_constraints") or []
        if rules:
            rule_str = "；".join(f"[{r.get('id')}-{r.get('severity')}] {cls._clip_clause(r.get('detail'), 40)}" for r in rules[:3])
            boundary_parts.append("约束预警：" + rule_str)
        health = rec4d.get("unit_health_summary")
        if isinstance(health, dict) and health.get("unit_id"):
            abn = health.get("abnormal_subsystems") or {}
            abn_str = "、".join(f"{k}={v}" for k, v in abn.items()) if abn else "子系统正常"
            boundary_parts.append(
                f"单机状态({health['unit_id']}, v={health.get('version')}, {health.get('updated_at')})：{abn_str}"
            )
        part4 = "4. 作业边界与风险预警：" + ("；".join(boundary_parts) if boundary_parts else "未触发额外规则或单机子系统告警。")

        text = "\n".join((part1, part2, part3, part4))
        for banned in ("首选推荐", "最佳推荐", "优选方案", "备选方案"):
            text = text.replace(banned, "工况匹配方案")
        cleaned = _clean_markdown_markers(text)
        if len(cleaned) > 800:
            # 二次紧凑化：优先缩短第3段机理描述和第4段冗余文本，确保严格 <= 800 字符且保留全部四段
            part3_short = "3. 平台能力与海工机理依据：" + (cls._clip_clause(strengths or "依据平台动力与工况匹配。", 65))
            part4_short = cls._clip_clause(part4, 210)
            cleaned = _clean_markdown_markers("\n".join((part1, part2, part3_short, part4_short)))
            if len(cleaned) > 800:
                cleaned = cleaned[:799] + "…"
        return cleaned

    def _build_knowledge_fallback(self, kb_evidence: dict) -> str:
        query_type = kb_evidence.get("query_type")
        query_mode = kb_evidence.get("query_mode")
        if (
            (query_type in ("TOOL_QUERY", "DEVICE_CAPABILITY") or query_mode in ("tool_list", "device_check"))
            and self._should_render_4part_payload_qa(kb_evidence)
        ):
            selected, rec4d = self._extract_4part_payload_evidence(kb_evidence)
            if rec4d:
                return self._render_4part_payload_qa(selected, rec4d, kb_evidence=kb_evidence)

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
                p_chunks = []
                for p in matched_payloads:
                    pname = p.get("name")
                    if not pname:
                        continue
                    ep = p.get("engineering_profile") if isinstance(p.get("engineering_profile"), dict) else {}
                    hl = str(ep.get("hierarchy_level") or "")
                    dm_mode = str(ep.get("deployment_method") or "")
                    sub_cat = str(ep.get("sub_category") or "")
                    parent_sub = ep.get("parent_subsystem")
                    tags = []
                    if ep.get("is_mission_payload") is False or hl.startswith("L0_"):
                        tags.append("L0平台行走机构" if hl == "L0_platform_mobility" else "L0平台基础公用设施")
                    elif dm_mode == "manipulator_t_handle":
                        tags.append("ISO 13628-8 T型手柄夹爪持握外挂，不替换腕部夹爪")
                    elif dm_mode == "replaceable_slot" and ep.get("slot_id"):
                        tags.append(f"可替换工位({ep['slot_id']})")
                    if sub_cat == "wrist_instrumentation" and parent_sub == "mechanical_arm":
                        tags.append("机械臂腕部感知仪表")
                    elif sub_cat == "emergency_recovery_pinger":
                        tags.append("独立电池应急找回信标")
                    tag_txt = f"（{'，'.join(tags)}）" if tags else ""
                    p_chunks.append(f"【{pname}】{tag_txt}：{p.get('description')}")
                p_desc = "；".join(p_chunks)
                if p_desc:
                    return f"已查询到相关载荷说明：{p_desc}"

            selected = kb_evidence.get("selected_equipment_info")
            if selected:
                onboard = "、".join(selected["onboard_payloads"]) or "无"
                supported = "、".join(selected["supported_payloads"]) or "无"
                reply = f"【{selected['equipment_type']}】自带：{onboard}。支持加装：{supported}。"
                recommended = selected["recommended_extension_payloads"]
                if recommended:
                    reply += "当前任务建议加装：" + "、".join(recommended) + "。"
                return reply

            if tools:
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
                return "当前可查询的设备包括：" + "、".join(unique_names) + "。"

        if query_type == "ENVIRONMENT_QUERY":
            results = kb_evidence.get("results", [])
            for item in results:
                if isinstance(item, dict):
                    if item.get("category") == "oil_field_details":
                        of = item.get("oil_field", {})
                        return f"【{of.get('name')}】参考水深约 {of.get('water_depth')} 米，校验上限 {of.get('maximum_reference_water_depth')} 米，海床类型为 {of.get('seabed_type')}。说明：{of.get('notes')}"
                    elif item.get("category") == "forbidden_area_details":
                        fa = item.get("forbidden_area", {})
                        return f"【{fa.get('name')}】为生态敏感禁入保护区，坐标范围纬度 {fa.get('lat_range')}，经度 {fa.get('lon_range')}。说明：{fa.get('notes')}"
                    elif item.get("category") == "dvl_area_details":
                        da = item.get("dvl_area", {})
                        return f"【{da.get('name')}】为DVL底锁风险区，坐标范围纬度 {da.get('lat_range')}，经度 {da.get('lon_range')}。说明：{da.get('notes')}"
                    elif item.get("category") == "oil_fields_summary":
                        names = [f.get("name") for f in item.get("oil_fields", []) if f.get("name")]
                        if names:
                            return f"当前知识库收录的油气田包括：{'、'.join(names)}。"

        return "当前知识库已检索到相关信息，但暂时无法生成完整回答。"

    def _missing_field_definition(self, key: str) -> dict | None:
        return next(
            (
                item
                for item in self._last_missing
                if isinstance(item, dict) and item.get("key") == key
            ),
            None,
        )

    def _build_grounded_recommendation(
        self,
        route: IntentRouteResult,
        user_message: str | None = None,
    ) -> str | None:
        """把模型的推荐选择约束到当前待填字段的配置候选中。

        设计原则：
        - 仅拦截 operation=READ、relation=recommend 的询问。
        - 合法候选（allowed_values）来自项目配置，是唯一可信来源。
        - LLM 的 subject_text 可能与配置名称存在出入（幻觉、别名等），
          因此优先从 allowed_values 中选取推荐值，而不依赖 subject_text 精确匹配。
        - 若 subject_type 无对应字段或当前任务无合法候选，则不拦截，
          让后续知识库检索逻辑处理。
        """
        plan = route.interaction_plan
        if plan is None or plan.operation != "READ" or plan.relation != "recommend":
            return None

        target_key = RECOMMENDATION_FIELD_BY_SUBJECT.get(plan.subject_type or "")
        if not target_key:
            # subject_type 不在推荐字段映射中，不拦截
            return None

        field_def = self._missing_field_definition(target_key)
        allowed_values = list((field_def or {}).get("allowed_values") or [])
        label = FIELD_LABELS.get(target_key, target_key or "该字段")

        if not allowed_values:
            # 当前任务阶段无合法候选（字段尚未解析或不在缺失列表中），不拦截
            return None

        # OutputBuilder.build() 的 missing_fields 只承担确定性完整性校验，运行时
        # 不携带候选描述。推荐属于只读语义判断：从同一 task_state 下的权威 schema
        # 补齐别名和候选证据，但保留原 missing field 的 allowed_values 作为最终边界。
        semantic_field_def = dict(field_def or {})
        task_type_key = self.task_state.get("task_type_key")
        if task_type_key:
            required = self.builder.get_required(
                task_type_key,
                self.mode,
                self.task_state,
            )
            authoritative = next(
                (
                    item
                    for item in required
                    if isinstance(item, dict) and item.get("key") == target_key
                ),
                {},
            )
            allowed_set = set(allowed_values)
            for evidence_key in (
                "alias_mappings",
                "ambiguous_aliases",
                "candidate_evidence",
            ):
                value = authoritative.get(evidence_key)
                if evidence_key == "candidate_evidence" and isinstance(value, list):
                    value = [
                        item
                        for item in value
                        if isinstance(item, dict)
                        and item.get("canonical_value") in allowed_set
                    ]
                if value:
                    semantic_field_def[evidence_key] = value
        semantic_field_def["allowed_values"] = allowed_values

        selected = plan.subject_text
        task_name = self.task_state.get("task_type") or self.task_state.get("task_type_key")
        task_prefix = f"针对当前【{task_name}】任务，" if task_name else ""

        def recommend(value):
            # This is a read projection, even when other fields were committed.
            return (
                f"{task_prefix}我明确推荐{label}【{value}】。"
                f"本次建议未修改{label}。若接受，请回复“确认采用该选择”。"
            )

        # 兼容直接调用：没有用户原句时，模型初选若已是合法候选可直接使用。
        # 真实对话中则必须结合用户原句和候选证据复核，避免 TurnPlanner 在缺少
        # 候选说明时碰巧输出一个合法、但并不符合用户偏好的枚举值。
        if not user_message and selected and selected in allowed_values:
            return recommend(selected)

        if len(allowed_values) == 1:
            return recommend(allowed_values[0])

        # 有原始用户表达时以它为唯一偏好证据；TurnPlanner 初选可能缺少候选说明，
        # 把它再次塞给消歧模型反而会制造冲突。仅在没有原句的兼容调用中使用初选。
        semantic_input = user_message or selected or ""
        if semantic_input:
            chosen = (
                ParameterExtractor._match_allowed_value(
                    semantic_input,
                    allowed_values,
                )
                or ParameterExtractor._match_alias_value(
                    semantic_input,
                    semantic_field_def,
                )
            )
            if chosen in allowed_values:
                return recommend(chosen)
            chosen = self.extractor.resolve_allowed_candidate(
                semantic_input,
                target_key,
                semantic_field_def,
                current_state=self.task_state,
                conversation_history=task_history(self.conversation_history),
            )
            if chosen in allowed_values:
                return recommend(chosen)
            # 用户没有给出足以区分候选的偏好时，允许 TurnPlanner 在合法域内
            # 直接做一次语义选择。这不是按列表顺序默认；selected 必须是模型明确
            # 输出且可通过当前字段别名归一到 allowed_values。包含明确偏好时，
            # 上面的证据解析优先。
            if selected:
                selected_chosen = (
                    ParameterExtractor._match_allowed_value(selected, allowed_values)
                    or ParameterExtractor._match_alias_value(
                        selected,
                        semantic_field_def,
                    )
                )
                if selected_chosen in allowed_values:
                    return recommend(selected_chosen)
                selected_chosen = self.extractor.resolve_allowed_candidate(
                    selected,
                    target_key,
                    semantic_field_def,
                    current_state=self.task_state,
                    conversation_history=task_history(self.conversation_history),
                )
                if selected_chosen in allowed_values:
                    return recommend(selected_chosen)
            if selected in allowed_values:
                return recommend(selected)
            logger.info(
                "[GROUNDED_RECOMMEND] subject_text=%r 无法唯一映射到合法%s候选，"
                "allowed=%r",
                selected,
                label,
                allowed_values,
            )

        # 多候选仍无法消歧时只展示权威候选，不用列表顺序伪造推荐。
        candidates = "、".join(map(str, allowed_values))
        return (
            f"{task_prefix}当前任务允许的{label}选项有：{candidates}。\n"
            "目前信息不足以可靠推荐其中一个，请补充偏好或作业侧重点。"
            f"本次建议未修改{label}。"
        )

    def _resolve_project_robot_classes(self, text: str) -> list[tuple[str, str]]:
        """仅依据 robot_fleet 配置识别文本中明确提到的机器人类别。"""
        raw_text = str(text or "")
        compact = raw_text.lower().replace(" ", "")
        matched: set[str] = set()
        classes = self.kb.get_robot_classes()

        for class_id, config in classes.items():
            names = [class_id, config.get("full_name")]
            if any(
                str(name).lower().replace(" ", "") in compact
                for name in names
                if name
            ):
                matched.add(class_id)

        # “ROV”是类别族称而不是某个固定 class。仅当当前任务的权威可行域中
        # 恰好存在一个 ROV class 时才消歧，避免在全局多类别下武断映射。
        if re.search(r"(?<![A-Za-z0-9_])ROV(?![A-Za-z0-9_])", raw_text, re.IGNORECASE):
            task_type_key = self.task_state.get("task_type_key")
            if task_type_key:
                domain = self.kb.get_feasible_robot_selection_domain(
                    task_type_key,
                    self.task_state,
                )
                rov_classes = [
                    node.get("class_id")
                    for node in domain.get("classes", [])
                    if node.get("class_id") in classes
                    and (
                        str(node.get("class_id")).endswith("_rov")
                        or "ROV" in str(classes[node.get("class_id")].get("full_name") or "")
                    )
                ]
                if len(rov_classes) == 1:
                    matched.add(rov_classes[0])

        for family in self.kb.robot_fleet.get("robot_families", {}).values():
            class_id = family.get("robot_class")
            if class_id not in classes:
                continue
            names = [family.get("full_name"), *(family.get("aliases") or [])]
            if any(
                str(name).lower().replace(" ", "") in compact
                for name in names
                if name
            ):
                matched.add(class_id)

        return [
            (class_id, config.get("full_name", class_id))
            for class_id, config in classes.items()
            if class_id in matched
        ]

    def _build_grounded_device_class_answer(
        self,
        user_message: str,
        route: IntentRouteResult,
    ) -> str | None:
        """用 task_schemas/robot_fleet 回答类别适用任务，禁止自由补充项目事实。"""
        plan = route.interaction_plan
        if (
            plan is None
            or plan.operation != "READ"
            or plan.subject_type != "device_class"
            or plan.relation not in {"compare", "supports", "capabilities", "describe", "list"}
        ):
            return None

        # 如果是广义全量设备列表查询（如“当前支持的所有机器人”），跳过单 class 问答限制，交给全量知识库查询
        if any(kw in user_message for kw in ("所有", "全部", "清单", "有哪些机器人", "支持的所有机器人", "当前支持")):
            return None

        mentioned = self._resolve_project_robot_classes(
            f"{plan.subject_text or ''} {user_message}"
        )
        if plan.relation == "compare" and len(mentioned) < 2 and re.search(
            r"两个|两类|两种|不同.{0,8}类型", user_message
        ):
            mentioned = [
                (class_id, item.get("full_name", class_id))
                for class_id, item in self.kb.get_robot_classes().items()
                if class_id.endswith("_rov")
            ][:2]
        if not mentioned:
            return None

        templates = self.kb.task_schemas.get("task_templates", {})
        catalogue = scope_for(user_message, route.query_intent, plan.relation, plan.source_policy) == Scope.CATALOG
        task_type_key = None if catalogue else self.task_state.get("task_type_key")

        robot_classes = self.kb.get_robot_classes()
        robot_families = self.kb.robot_fleet.get("robot_families", {})
        model_variants = self.kb.robot_fleet.get("model_variants", {})
        fleet_units = self.kb.robot_fleet.get("fleet_units", [])

        required = (
            self.builder.get_required(
                task_type_key,
                self.mode,
                self.task_state,
            )
            if task_type_key
            else []
        )
        class_field = next(
            (field for field in required if isinstance(field, dict) and field.get("key") == "equipment_class"),
            {},
        ) if required else {}
        evidence_by_name = {
            item.get("canonical_value"): item
            for item in class_field.get("candidate_evidence", [])
            if isinstance(item, dict) and item.get("canonical_value")
        }

        include_models_and_units = any(
            kw in user_message
            for kw in ("型号", "单机", "机号", "编号", "在册", "水深", "系列", "哪些", "列出")
        )
        results = []
        for class_id, class_name in mentioned:
            supported_tasks: list[str] = []
            for task_key, template in templates.items():
                domain = self.kb.get_feasible_robot_selection_domain(task_key)
                if any(node.get("class_id") == class_id for node in domain.get("classes", [])):
                    supported_tasks.append(template.get("display_name", task_key))

            class_info = robot_classes.get(class_id, {})
            assoc_families = [
                {
                    "family_id": f.get("family_id"),
                    "full_name": f.get("full_name"),
                    "aliases": f.get("aliases", []),
                }
                for f in robot_families.values()
                if isinstance(f, dict) and f.get("robot_class") == class_id
            ]
            item = {
                "class_id": class_id,
                "full_name": class_name,
                "supported_tasks": supported_tasks,
                "class_info": class_info,
                "associated_families": assoc_families,
                "candidate_evidence": evidence_by_name.get(class_name, {}),
            }
            if include_models_and_units:
                assoc_family_ids = {
                    f.get("family_id")
                    for f in assoc_families
                    if f.get("family_id")
                }
                models = []
                registered_unit_ids: list[str] = []
                for vid, v in model_variants.items():
                    if not isinstance(v, dict):
                        continue
                    fid = v.get("family_id")
                    fam_cfg = robot_families.get(fid, {})
                    v_class = v.get("robot_class") or (fam_cfg.get("robot_class") if isinstance(fam_cfg, dict) else None)
                    if v_class != class_id and fid not in assoc_family_ids:
                        continue
                    matched_units = [
                        {
                            "unit_id": u.get("unit_id"),
                            "display_name": u.get("display_name"),
                        }
                        for u in fleet_units
                        if isinstance(u, dict) and u.get("variant_id") == vid and u.get("unit_id")
                    ]
                    unit_ids = [u["unit_id"] for u in matched_units]
                    registered_unit_ids.extend(unit_ids)
                    models.append({
                        "variant_id": vid,
                        "full_name": v.get("full_name"),
                        "family_id": fid,
                        "max_depth_m": (v.get("hard_params") or {}).get("max_depth_m"),
                        "unit_ids": unit_ids,
                        "fleet_units": matched_units,
                    })
                item["models"] = models
                item["registered_unit_ids"] = sorted(set(registered_unit_ids))

            results.append(item)

        kb_evidence = {
            "found": True,
            "query_type": "DEVICE_CAPABILITY",
            "query_mode": "device_class_compare" if plan.relation == "compare" else "device_class_describe",
            "relation": plan.relation,
            "task_type": None if catalogue else self.task_state.get("task_type") or task_type_key,
            "results": results,
            "note": "本轮未创建或修改任务，仅为只读信息展示",
        }

        messages = build_knowledge_responder_messages(
            kb_evidence,
            [] if catalogue else task_history(self.conversation_history),
            user_message,
            task_state={} if catalogue else self.task_state,
        )
        reply = self._safe_llm_chat(
            messages,
            temperature=0.1,
            role=ModelRole.KNOWLEDGE_QA,
        )
        if reply and reply.strip() and reply.strip() != "不应调用自由回答模型":
            return _clean_markdown_markers(self._safe_llm_filter_reply(
                reply,
                role=ModelRole.FILTER_REPLY,
            ))

        lines = ["依据项目配置："]
        for item in results:
            class_name = item["full_name"]
            supported_tasks = item["supported_tasks"]
            rendered = "、".join(supported_tasks) if supported_tasks else "暂无已配置的适用任务"
            lines.append(f"- 【{class_name}】：{rendered}。")
        lines.append("以上仅说明项目知识库中已配置的适用关系，本轮未创建或修改任务。")
        return "\n".join(lines)

    def _safe_llm_chat(
        self,
        messages: list[dict],
        temperature: float = 0.7,
        max_tokens: int = 1500,
        role: ModelRole | str | None = None,
    ) -> str:
        if getattr(self, "_reply_in_english", False) and messages and messages[0]["role"] == "system":
            messages = [
                {**messages[0], "content": messages[0]["content"] + (
                    "\nReply in English. Preserve registered IDs and canonical values when quoting them. "
                    "When awaiting final publication confirmation, say 'Confirm and publish'. "
                    "For a pending soft warning, use 'Acknowledge risk and continue checks'. "
                    "Respect the supplied validation status and never claim publication before confirmation."
                )},
                *messages[1:],
            ]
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
            filtered = reply
        else:
            try:
                filtered = self.llm.filter_reply(reply, role=role)
            except TypeError as exc:
                if not _is_unsupported_role_keyword_error(exc):
                    raise
                filtered = self.llm.filter_reply(reply)
            except AttributeError:
                filtered = reply
        return model_answer(filtered, self._reply_in_english)

    def _legacy_class_rating(self, message):
        # Old snapshots may have only a class name, without an entity ID or
        # conversational antecedent. Never infer a particular family or unit.
        if self.conversation_history or any(self.task_state.get(key) for key in (
                "equipment_unit_id", "equipment_type", "equipment_family", "equipment_class")):
            return None
        name = self.task_state.get("equipment_name")
        if not isinstance(name, str) or not self.kb.exact_class_alias(name):
            return None
        turn = read_turn(self.kb, message, last=name)
        if turn and not turn.edit and not turn.hold and len(turn.queries) == 1:
            query = turn.queries[0]
            if query.scope == Scope.CATALOG and query.relation == "rating" and query.subject == name:
                return turn
        return None

    def _handle_knowledge_query(
        self,
        user_message: str,
        route: IntentRouteResult,
        request_id: str = "req_default",
        *,
        scoped_read: bool = False,
    ) -> str:
        # A projected read can reach retrieval without passing the standalone
        # worksheet handler. Resolve its explicit object before using a model label.
        kind = read_routing.explicit_list(user_message)
        if kind:
            reply, items = worksheet_options.options(self, kind)
            suggested = route.query_intent or "unknown"
            worksheet_options.trace(self, request_id, kind, len(items), suggested,
                                    "subject_mismatch" if suggested == "TOOL_QUERY" else "none")
            return reply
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
        if (
            not scoped_read
            and plan is not None
            and plan.source_policy == "general_domain"
            and plan.subject_type in {"general_concept", "unknown"}
            and plan.relation != "status"
        ):
            return self._handle_general_chat(user_message, route)

        context = {
            "task_type_key": (
                task_key_for_query(self.kb, user_message, self.task_state.get("task_type_key"))
                if scoped_read else self.task_state.get("task_type_key")
            ),
            "equipment_type": (
                self.task_state.get("equipment_type")
                or self.task_state.get("equipment_name")
            ),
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
        kb_evidence = self.kb.execute_typed_query(effective_query_type, user_message, context=context)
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
        if not kb_evidence.get("found"):
            reason = kb_evidence.get("reason")
            if reason == "catalogue_subject_mismatch":
                if (re.search(r"油田|气田|油气田", user_message)
                        and not re.search(r"任务类型|可创建的任务|工具|载荷", user_message)):
                    return self._handle_knowledge_query(
                        user_message, replace(route, query_intent="ENVIRONMENT_QUERY"), request_id, scoped_read=scoped_read
                    )
                return ("Which options would you like to see: task types, oilfields, robots or tools?"
                        if self._reply_in_english else "你想查看可创建的任务、可选油田、机器人，还是可携带的工具？")
            is_system_query = (
                reason == "system_identity"
                or (not scoped_read and context.get("subject_type") in {"system_rule", "device_family"})
                or any(kw in user_message for kw in ("你具备", "你能干", "你会", "你的能力", "你能做", "干什么", "会什么", "自我介绍", "系统功能", "系统能力", "哪些能力", "能做什么"))
            )
            if is_system_query:
                from .prompts import PUBLIC_IDENTITY_REPLY
                return PUBLIC_IDENTITY_REPLY

            if any(kw in user_message for kw in ("机器人", "所有", "支持", "哪些", "型号", "系列")):
                class_ans = self._build_grounded_device_class_answer(user_message, route)
                if class_ans:
                    return class_ans

            if reason == "device_not_resolved":
                if effective_query_type == "DEVICE_CAPABILITY":
                    legacy = self._legacy_class_rating(user_message)
                    if legacy:
                        return catalogue_answer(self.kb, legacy.queries[0])
                return "项目知识库中未找到该设备信息，请说明具体的机器人型号或名称；您也可以查询当前支持的所有机器人。"
            elif reason == "ambiguous_device_alias":
                alias = kb_evidence.get("matched_alias", "该设备")
                cands = kb_evidence.get("candidate_entities", [])
                return f"设备别名【{alias}】对应多个候选设备，请明确说明具体型号系列。"
            elif reason == "no_matching_device":
                alias = kb_evidence.get("matched_alias")
                if alias and context.get("task_type_key") and scope_for(user_message, effective_query_type) != Scope.CATALOG:
                    return f"【{alias}】不在该任务的可选设备范围内。"
                return "设备目录中没有符合这些查询条件的设备。"
            elif reason == "unsupported_relation":
                return "当前暂不支持该维度的查询，您可以查询机器人的能力、载荷、所属系列或适合作业水深。"
            else:
                if any(kw in user_message for kw in ("能力", "系统", "功能", "机器人", "支持", "你能")):
                    from .prompts import PUBLIC_IDENTITY_REPLY
                    return PUBLIC_IDENTITY_REPLY
                return "当前知识库未提供该信息。"

        if kb_evidence.get("reason") == "system_identity" or kb_evidence.get("query_mode") == "system_identity":
            from .prompts import PUBLIC_IDENTITY_REPLY
            return PUBLIC_IDENTITY_REPLY

        if route.query_intent == "DEVICE_CAPABILITY" and kb_evidence.get("query_mode") == "device_check":
            results = kb_evidence.get("results", [])
            depth_cond = kb_evidence.get("depth_condition", {})
            target_depth = depth_cond.get("depth_m")
            unmet_devices = [r for r in results if r.get("matches_depth_condition") is False]
            all_devices_unmet = bool(results) and len(unmet_devices) == len(results)
            if all_devices_unmet and target_depth:
                dev = unmet_devices[0]
                dev_name = dev.get("robot_class_name") or dev.get("full_name") or "目标设备"
                max_d = dev.get("max_depth_m")
                return f"已识别设备【{dev_name}】，其最大作业水深为 {max_d}米，无法满足您询问的 {target_depth}米 作业要求。"

        if kb_evidence.get("query_type") == "TOOL_QUERY":
            # Tool evidence describes payloads. Render only its structured facts.
            if isinstance(kb_evidence, dict) and not kb_evidence.get("query_text"):
                kb_evidence["query_text"] = user_message
            return self._build_knowledge_fallback(kb_evidence)

        catalogue = scope_for(user_message, effective_query_type, context.get("relation"),
                              context.get("source_policy")) == Scope.CATALOG
        messages = build_knowledge_responder_messages(
            kb_evidence,
            [] if scoped_read or catalogue else task_history(self.conversation_history),
            user_message,
            task_state={} if catalogue else self.task_state,
        )
        reply = self._safe_llm_chat(messages, temperature=0.1, role=ModelRole.KNOWLEDGE_QA)
        result_items = kb_evidence.get("results", [])
        all_devices_unmet = bool(result_items) and all(
            item.get("matches_depth_condition") is False
            for item in result_items
        )
        if not reply or not reply.strip() or ("符合条件" in reply and all_devices_unmet):
            if route.query_intent == "DEVICE_CAPABILITY" and kb_evidence.get("query_mode") == "device_check":
                if all_devices_unmet:
                    dev = result_items[0]
                    dev_name = dev.get("robot_class_name") or dev.get("full_name") or "目标设备"
                    max_d = dev.get("max_depth_m")
                    target_d = kb_evidence.get("depth_condition", {}).get("depth_m")
                    return f"已识别设备【{dev_name}】，其最大作业水深为 {max_d}米，无法满足您询问的 {target_d}米 作业要求。"
            if kb_evidence.get("found"):
                if isinstance(kb_evidence, dict) and not kb_evidence.get("query_text"):
                    kb_evidence["query_text"] = user_message
                return self._build_knowledge_fallback(kb_evidence)
            return "当前知识库未提供该信息。"
        return _clean_markdown_markers(self._safe_llm_filter_reply(reply, role=ModelRole.FILTER_REPLY))


    def _is_environment_status_query(self, user_message: str, route: IntentRouteResult) -> bool:
        plan = route.interaction_plan
        if route.query_intent == "ENVIRONMENT_QUERY" and plan is not None:
            if plan.source_policy == "realtime_state" or plan.relation == "status":
                return True

        text = (user_message or "").strip()
        if not text:
            return False
        has_environment_subject = any(term in text for term in _ENVIRONMENT_STATUS_SUBJECT_TERMS)
        has_realtime_status_relation = any(term in text for term in _REALTIME_STATUS_TERMS)
        return has_environment_subject and has_realtime_status_relation

    def _handle_status_query(
        self,
        user_message: str,
        route: IntentRouteResult,
        *,
        as_environment_status: bool = False,
        explicit_unit: str | None = None,
    ) -> str:
        state_dict = None
        if route.query_intent == "TASK_STATUS":
            status_evidence = {
                "query_type": "TASK_STATUS",
                "phase": self.phase,
                "mode": self.mode,
                "task_type": self.task_state.get("task_type", "(未确定)"),
                "collected_slots": self._last_built_json,
                "missing_slots": [m.get("label") for m in self._last_missing if isinstance(m, dict)],
                "found": True,
            }
        else:
            if not explicit_unit and not as_environment_status:
                alias, targets = self.kb._find_query_entity_targets(user_message)
                if alias and targets and not alias.isdigit():
                    explicit_unit = status_target(self.kb, alias)
                    if not explicit_unit:
                        return "实时状态需要唯一的单机，请明确指定机器人机号。"
            equipment = explicit_unit or (
                self.task_state.get("equipment_unit_id")
                or self.task_state.get("equipment_name")
                or self.task_state.get("equipment_type")
            )
            if not equipment:
                alias_index = self.kb.get_device_alias_index()
                matched_alias = None
                for alias in sorted(alias_index.keys(), key=len, reverse=True):
                    if len(alias) >= 2 and alias in user_message:
                        matched_alias = alias
                        break
                if matched_alias:
                    equipment = matched_alias
                else:
                    rov_match = self.kb._find_rov(user_message)
                    if rov_match:
                        equipment = rov_match.get("full_name") or rov_match.get("variant_name")
                    else:
                        unit_match = self.kb.resolve_robot_unit(user_message)
                        if unit_match:
                            equipment = unit_match.get("robot", {}).get("full_name") or unit_match.get("unit_id")
            has_realtime = False
            if equipment and (
                as_environment_status
                or route.query_intent in ("DEVICE_STATUS", "DEVICE_CAPABILITY", "ENVIRONMENT_QUERY")
            ):
                state_dict = self.kb.get_robot_state_dict(equipment)
                if state_dict and any(v is not None for v in state_dict.values()):
                    has_realtime = True

            if has_realtime:
                issue = telemetry_issue(self.kb, state_dict, user_message, as_environment_status)
                if issue:
                    return f"设备【{equipment}】{issue}"
                if as_environment_status:
                    return self._build_environment_status_reply(equipment, state_dict)
                for keywords, field, positive, negative in (
                    (("在线", "离线"), "is_online", "在线", "离线"),
                    (("忙碌", "空闲"), "is_busy", "忙碌", "空闲"),
                ):
                    if any(word in user_message for word in keywords):
                        value = state_dict.get(field)
                        if not isinstance(value, bool):
                            return f"设备【{equipment}】缺少有效观测，无法确认当前状态。"
                        return f"设备【{equipment}】最近一次观测为{positive if value else negative}。"
                if "电量" in user_message and state_dict.get("battery") is None:
                    return f"设备【{equipment}】没有可用的电量观测。"
                status_evidence = {
                    "query_type": route.query_intent,
                    "target": equipment,
                    "state_data": state_dict,
                    "found": True,
                }
            else:
                if as_environment_status:
                    return "环境状态由当前机器人实时遥测提供；当前会话未绑定可读取的机器人状态源，请先指定或选择具体机器人。"
                return "当前实时状态源尚未建立或暂时不可用，无法确认设备/环境的最新状态。"

        messages = build_status_responder_messages(status_evidence, [] if explicit_unit else self.conversation_history, user_message)
        reply = self._safe_llm_chat(messages, temperature=0.1, role=ModelRole.KNOWLEDGE_QA)
        if not reply or not reply.strip():
            if state_dict:
                return f"已读取设备【{equipment}】的观测，暂时无法生成状态说明。"
            return f"当前任务处于【{self.phase}】阶段，已收集 {len(self._last_built_json)} 个字段。"
        reply = self._align_status_reply_with_backend_facts(reply, state_dict)
        return _clean_markdown_markers(self._safe_llm_filter_reply(reply, role=ModelRole.FILTER_REPLY))

    def _build_environment_status_reply(self, equipment: str, state_dict: dict) -> str:
        fields = [
            ("current_velocity", "海流流速", " m/s"),
            ("water_current_velocity", "海流流速", " m/s"),
            ("water_turbidity", "水体浑浊度", ""),
            ("turbidity", "水体浑浊度", ""),
            ("visibility_m", "能见度", " m"),
            ("obstacle_density", "障碍物密度", ""),
            ("mothership_support", "母船支援", ""),
            ("overall_status", "机器人状态", ""),
        ]
        lines = [
            "已读取当前机器人采集的实时环境状态：",
            f"- 数据来源机器人：{equipment}",
        ]
        emitted_labels: set[str] = set()
        for key, label, unit in fields:
            value = state_dict.get(key)
            if value is None or label in emitted_labels:
                continue
            lines.append(f"- {label}：{value}{unit}")
            emitted_labels.add(label)

        timestamp = state_dict.get("update_timestamp")
        if timestamp:
            lines.append(f"- 更新时间：{timestamp}")
        version = state_dict.get("version")
        if version is not None:
            lines.append(f"- 状态版本：{version}")
        if len(lines) == 2:
            lines.append("- 环境遥测：当前状态源未提供可展示的环境字段。")
        return "\n".join(lines)

    def _align_status_reply_with_backend_facts(self, reply: str, state_dict: dict | None) -> str:
        """后端数据硬对齐护栏：强制校对并替换 LLM 回复中与后端真理源不一致的所有遥测数值、文本与单位。"""
        if not isinstance(state_dict, dict) or not reply:
            return reply

        import re

        # 1. 强制水流速度对齐 (water_current_velocity / current_velocity)
        vel = state_dict.get("water_current_velocity")
        if vel is None:
            vel = state_dict.get("current_velocity")
        if vel is not None:
            try:
                vel_val = float(vel)
                vel_str = f"{vel_val:.2f}".rstrip("0").rstrip(".") if vel_val % 1 != 0 else str(int(vel_val))
                pattern = r"(海流流速|水流速度|海流速度|流速)\s*[:：]\s*(\d+(?:\.\d+)?)\s*(?:\([^)]*\)|[a-zA-Z/米秒]*)"
                def replace_vel(match):
                    prefix = match.group(1)
                    return f"{prefix}：{vel_str} m/s"
                reply = re.sub(pattern, replace_vel, reply)
            except Exception:
                pass

        # 2. 强制水体浑浊度对齐 (water_turbidity / turbidity)
        turb = state_dict.get("water_turbidity")
        if turb is None:
            turb = state_dict.get("turbidity")
        if turb is not None:
            try:
                turb_val = float(turb)
                turb_str = f"{turb_val:.1f}".rstrip("0").rstrip(".") if turb_val % 1 != 0 else str(int(turb_val))
                pattern = r"(水体浑浊度|浑浊度)\s*[:：]\s*(\d+(?:\.\d+)?)\s*(?:\([^)]*\)|[a-zA-Z/]*)"
                def replace_turb(match):
                    prefix = match.group(1)
                    return f"{prefix}：{turb_str} NTU"
                reply = re.sub(pattern, replace_turb, reply)
            except Exception:
                pass

        # 3. 强制障碍物密度对齐 (obstacle_density)
        obs = state_dict.get("obstacle_density")
        if obs is not None:
            obs_map = {"low": "低 (low)", "medium": "中 (medium)", "high": "高 (high)"}
            obs_str = obs_map.get(str(obs).lower(), str(obs))
            pattern = r"(障碍物密度)\s*[:：]\s*[\w\u4e00-\u9fa5\(\)\s]+"
            reply = re.sub(pattern, f"\\1：{obs_str}", reply)

        # 4. 强制母船支持对齐 (mothership_support)
        ship = state_dict.get("mothership_support")
        if ship is not None:
            ship_map = {"strong": "强 (strong)", "weak": "弱 (weak)", "none": "无 (none)"}
            ship_str = ship_map.get(str(ship).lower(), str(ship))
            pattern = r"(母船支持|母船支持能力)\s*[:：]\s*[\w\u4e00-\u9fa5\(\)\s]+"
            reply = re.sub(pattern, f"\\1：{ship_str}", reply)

        # 5. 强制整体状态对齐 (overall_status / status)
        ov = state_dict.get("overall_status") or state_dict.get("status")
        if ov is not None:
            ov_map = {"available": "可用 (available)", "busy": "繁忙 (busy)", "maintenance": "维护中 (maintenance)", "offline": "离线 (offline)"}
            ov_str = ov_map.get(str(ov).lower(), str(ov))
            pattern = r"(整体状态|设备整体状态|当前整体状态)\s*[:：]\s*[\w\u4e00-\u9fa5\(\)\s]+"
            reply = re.sub(pattern, f"\\1：{ov_str}", reply)

        # 6. 强制生存状态对齐 (survival_status)
        surv = state_dict.get("survival_status")
        if surv is not None:
            surv_map = {"normal": "正常 (normal)", "warning": "预警 (warning)", "critical": "危急 (critical)"}
            surv_str = surv_map.get(str(surv).lower(), str(surv))
            pattern = r"(生存状态|设备生存状态)\s*[:：]\s*[\w\u4e00-\u9fa5\(\)\s]+"
            reply = re.sub(pattern, f"\\1：{surv_str}", reply)

        # 7. 强制状态版本号对齐 (version)
        ver = state_dict.get("version")
        if ver is not None:
            try:
                ver_str = str(ver)
                pattern = r"(状态版本号|版本号|version)\s*[:：]\s*\d+"
                reply = re.sub(pattern, rf"\1：{ver_str}", reply)
            except Exception:
                pass

        # 8. 强制最后更新时间对齐 (updated_at / update_timestamp)
        up_time = state_dict.get("updated_at") or state_dict.get("update_timestamp")
        if up_time is not None:
            up_str = str(up_time)
            pattern = r"(最后更新时间|更新时间)\s*[:：]\s*[\d\-\:\.\+T\s]+"
            reply = re.sub(pattern, f"\\1：{up_str}", reply)

        return reply

    def _handle_general_chat(self, user_message: str, route: IntentRouteResult) -> str:
        messages = build_general_chat_messages(self.conversation_history, user_message)
        reply = self._safe_llm_chat(messages, temperature=0.7, role=ModelRole.GENERAL_REASONING)
        if not reply or not reply.strip():
            reply = "您好！我是水下多智能体任务规划与决策助手。请问有什么可以帮您的？"
        return self._safe_llm_filter_reply(reply, role=ModelRole.FILTER_REPLY)

    def _handle_clarification(self, user_message: str, route: IntentRouteResult) -> str:
        plan = route.interaction_plan
        # 离线协议明确表示“没有语义模型”，不把内部能力状态当成对用户的澄清问题；
        # 继续走无副作用通用回复，保留 mock/降级环境的基本可用性。
        if plan is not None and plan.reason_code == "OFFLINE_SEMANTIC_MODEL_UNAVAILABLE":
            return self._handle_general_chat(user_message, route)
        return clarification(
            user_message, has_draft=bool(self.task_state.get("task_type_key")),
            english=self._reply_in_english,
            failed=bool(plan and plan.reason_code == "LLM_ROUTE_FAILURE_CLARIFY"),
        )

    def _handle_unknown_intent(self, user_message: str, route: IntentRouteResult) -> str:
        return "对不起，我没有完全理解您的意思。请问您是要新建水下任务、修改任务参数，还是查询设备工具与系统功能？"

    # --------------------------------------------------------------------------
    # TASK_CONFIRM 独立控制指令处理（彻底隔离于槽位抽取流水线）
    # --------------------------------------------------------------------------

    def _handle_task_confirm(self, user_message: str, request_id: str = "req_default") -> str:
        """处理 TASK_CONFIRM 控制指令。

        不得调用 extractor.extract_updates / slot normalization /
        _apply_updates_in_transaction / slot_store.commit_transaction。
        只修改控制状态（phase / _soft_whitelist / _blocking_violations）。
        """
        if self.phase == "blocked_soft":
            return self._handle_soft_warning_confirmation(user_message, request_id)
        elif self.phase == "confirming":
            return self._handle_final_publish_confirmation(user_message, request_id)
        else:
            # 非 confirming/blocked_soft 阶段出现确认指令 → 澄清
            reply = "当前没有待确认的任务。请先创建或补充任务参数。"
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply

    @measure_stage("validation", classify_validation)
    def _refresh_validation(
        self,
        purpose: str = "interactive",
        changed_fields: Optional[set[str]] = None,
    ) -> Any:
        """DialogueManager 的单一权威校验刷新入口。"""
        task_ver = getattr(self.slot_store, "version", 1)
        prev_res = getattr(self.slot_store, "validation_result", None)
        res = self.validator.validate_task(
            self.task_state,
            task_version=task_ver,
            previous_result=prev_res,
            purpose=purpose,
            require_complete=purpose in ("publish", "runtime_execution"),
        )
        if purpose != "runtime_execution" and self.slot_store.validation_acknowledgements:
            self._refresh_future_notice_ack(prev_res, res)
        self.slot_store.validation_result = res
        return res

    def _refresh_future_notice_ack(self, previous, current):
        """Rebind only a confirmed scheduling notice after an equivalent telemetry sample."""
        if not (
            previous and current
            and previous.overall_status == current.overall_status == "pending_runtime_validation"
            and not previous.error and not current.error
            and previous.task_version == current.task_version
            and len(current.violations) == 1 and previous.violations == current.violations
        ):
            return
        notice = current.violations[0]
        if not (
            notice.constraint_id == "C032" and notice.check_type == "future_task_runtime_notice"
            and notice.severity == "soft"
            and equivalent_resample(previous.state_snapshot, current.state_snapshot)
        ):
            return
        valid = self._get_valid_acknowledgements(previous)
        for index, ack in enumerate(self.slot_store.validation_acknowledgements):
            if ack in valid:
                self.slot_store.validation_acknowledgements[index] = replace(
                    ack, validation_version=current.validation_version,
                    validation_fingerprint=current.validation_fingerprint,
                    state_version=current.state_snapshot["state_version"],
                )

    def _task_uses_status_ref(self, status_ref: str | None) -> bool:
        """Return whether the current task is tied to a specific robot state ref."""
        if not status_ref:
            return True

        selectors = [
            self.task_state.get("equipment_unit_id"),
            self._last_built_json.get("equipment_unit_id"),
        ]
        unit_slot = self.slot_store.slots.get("equipment_unit_id")
        if unit_slot and unit_slot.status == "valid" and unit_slot.value is not None:
            selectors.append(unit_slot.value)

        for selector in selectors:
            if selector is None or selector == "":
                continue
            try:
                resolved_ref = self.kb.state_info.resolve_status_ref(str(selector))
            except Exception:
                resolved_ref = None
            if resolved_ref == status_ref or str(selector) == status_ref:
                return True
        return False

    def _missing_user_fields(self, task_type_key: str) -> list[dict]:
        schema = self.builder.get_schema(task_type_key, self.mode)
        user_fields = [field for field in schema if field.get("type") not in ("auto", "fixed")]
        return self.slot_store.get_missing_slots(
            user_fields,
            allowed_values_resolver=lambda field: self.builder.resolve_allowed_values(
                field, task_type_key, self.task_state,
            ),
        )

    def refresh_external_state_constraints(self, status_ref: str | None = None) -> dict:
        """Refresh validation after external robot telemetry/state changes.

        This does not publish or edit task slots; it only synchronizes phase,
        blockers, validation_result, and missing fields with current evidence.
        """
        if self.phase in ("done", "rejected"):
            return {"refreshed": False, "reason": "terminal_phase"}
        if not self._task_uses_status_ref(status_ref):
            return {"refreshed": False, "reason": "unrelated_status_ref"}

        task_type_key = self.task_state.get("task_type_key")
        if task_type_key:
            missing = self._missing_user_fields(task_type_key)
            self._last_missing = missing
        else:
            self._last_missing = [{
                "key": "task_type",
                "label": "任务类型",
                "type": "string",
                "allowed_values": self.kb.get_all_task_type_values(),
            }]
            missing = self._last_missing

        purpose = "preview" if task_type_key and not missing else "interactive"
        val_res = self._refresh_validation(purpose=purpose)
        violations = self._merge_oilfield_context_violations(val_res.violations)
        hard = [v for v in violations if v.severity == "hard"]
        soft = [
            v for v in violations
            if v.severity == "soft" and not is_telemetry_readiness(v) and not self._is_whitelisted(v)
        ]

        if hard or val_res.overall_status == "validation_error":
            self._transition_phase("blocked_hard", reason="external_state_hard_detected")
            self._blocking_violations = hard
        elif soft:
            self._transition_phase("blocked_soft", reason="external_state_soft_detected")
            self._blocking_violations = soft
        else:
            self._blocking_violations = []
            self._hard_refusal_counts.clear()
            if task_type_key and not missing:
                self._transition_phase("confirming", reason="external_state_constraints_resolved")
            else:
                self._transition_phase("collecting", reason="external_state_constraints_resolved")

        return {
            "refreshed": True,
            "phase": self.phase,
            "overall_status": val_res.overall_status,
            "hard_violations": len(hard),
            "soft_violations": len(soft),
            "missing": [m.get("key") for m in missing if isinstance(m, dict)],
        }

    def _recheck_draft(self) -> str:
        """Read current evidence without interpreting a recheck as an edit or acceptance."""
        self.refresh_external_state_constraints()
        result = self.slot_store.validation_result
        english = getattr(self, "_reply_in_english", False)
        reasons = list(self._blocking_violations)
        reasons.extend(v for v in result.violations if is_telemetry_readiness(v) and v not in reasons)
        if reasons:
            title = "Rechecked. The task has not been published." if english else "已重新检查，任务尚未发布。"
            return "\n".join([title, *(english_constraint_message(v) if english else v.message for v in reasons)])
        if self.phase == "collecting":
            return ("Required fields are still missing. Complete the draft before rechecking." if english
                    else "仍有必填参数缺失，请补齐后再检查。")
        if self.phase != "confirming" or result.error:
            return "Could not complete validation. Publication is blocked." if english else "未能完成校验，暂不能发布。"
        if any(v.constraint_id == "C032" for v in result.violations):
            return ("Plan rechecked. Live conditions must be checked again at execution. Not published." if english
                    else "计划已重新检查，执行前仍需复核现场条件。任务尚未发布。")
        return ("Recheck passed. Review the draft before confirming publication. It has not been published." if english
                else "重新检查通过。请核对草稿后再确认发布，当前尚未发布。")

    def _get_valid_acknowledgements(
        self,
        validation_result: ValidationResult | None,
    ) -> list[ValidationAcknowledgement]:
        """
        过滤并返回与当前 validation_result 完全匹配的有效确认。
        至少匹配：
        - constraint_id
        - task_version
        - validation_version
        - validation_fingerprint
        - status_ref
        - state_version
        - observed_value (or field/value)
        """
        if not validation_result or not self.slot_store.validation_acknowledgements:
            return []

        status_ref = (
            validation_result.state_snapshot.get("status_ref", "")
            if validation_result.state_snapshot
            else ""
        )
        state_version = (
            validation_result.state_snapshot.get("state_version", 0)
            if validation_result.state_snapshot
            else 0
        )

        violation_map = {
            v.constraint_id: v for v in (validation_result.violations or [])
        }

        valid_acks = []
        for ack in self.slot_store.validation_acknowledgements:
            if not isinstance(ack, ValidationAcknowledgement):
                continue
            # ack 的创建版本不能晚于当前 validation_result
            if ack.task_version > validation_result.task_version:
                continue
            if ack.status_ref != status_ref:
                continue
            if ack.state_version != state_version:
                continue
            # 必须对应当前实际存在的软警告 Violation
            if ack.constraint_id not in violation_map:
                continue
            v = violation_map[ack.constraint_id]
            if ack.constraint_id == "C032" and not (
                v.severity == "soft" and v.check_type == "future_task_runtime_notice"
                and ack.task_version == validation_result.task_version
                and ack.validation_version == validation_result.validation_version
                and ack.validation_fingerprint == validation_result.validation_fingerprint
                and ack.field in v.related_fields and ack.value == v.observed_value
            ):
                continue
            if v.severity != "soft" or ack.value != getattr(v, "observed_value", None):
                continue
            valid_acks.append(ack)
        return valid_acks

    def _handle_soft_warning_confirmation(self, user_message: str, request_id: str) -> str:
        """blocked_soft 阶段的确认/忽略处理。

        将已确认忽略的软警告录入 SlotStore.validation_acknowledgements 绑定快照版本，
        清除 _blocking_violations，然后根据缺失槽位决定进入 collecting 或 confirming。
        """
        task_type_key = self.task_state.get("task_type_key")
        missing = self._missing_user_fields(task_type_key) if task_type_key else []
        target_purpose = "preview" if task_type_key and not missing else "interactive"

        res = verify_warning_review(self) or self._refresh_validation(purpose=target_purpose)
        status_ref = res.state_snapshot.get("status_ref") if res.state_snapshot else None
        state_ver = res.state_snapshot.get("state_version") if res.state_snapshot else None

        if self._blocking_violations:
            # Bind the decision to the browser revision, not the validation task version.
            self._decision_revision += 1
            for v in self._blocking_violations:
                if is_telemetry_readiness(v):
                    continue
                if getattr(v, "severity", "soft") == "soft":
                    ack = ValidationAcknowledgement(
                        constraint_id=v.constraint_id,
                        acknowledged_at=get_current_datetime().isoformat(timespec="seconds"),
                        task_version=res.task_version,
                        validation_version=res.validation_version,
                        validation_fingerprint=res.validation_fingerprint,
                        status_ref=status_ref or "",
                        state_version=state_ver or 0,
                        field=getattr(v, "related_fields", [""])[0] if getattr(v, "related_fields", None) else "",
                        value=getattr(v, "observed_value", None),
                    )
                    if ack not in self.slot_store.validation_acknowledgements:
                        self.slot_store.validation_acknowledgements.append(ack)
                for f in v.related_fields:
                    val = self.task_state.get(f)
                    if val is not None:
                        self._soft_whitelist.add((f, str(val), v.constraint_id))
            self._blocking_violations = []

        # 重新检查约束（使用白名单过滤后的结果）
        res = self._refresh_validation(purpose=target_purpose)
        all_violations = self._merge_oilfield_context_violations(res.violations)
        remaining_soft = [v for v in all_violations
                          if v.severity == "soft" and not is_telemetry_readiness(v) and not self._is_whitelisted(v)]
        remaining_hard = [v for v in all_violations if v.severity == "hard"]

        if remaining_hard:
            self._transition_phase("blocked_hard", reason="hard_constraint_detected")
            self._blocking_violations = remaining_hard
        elif remaining_soft:
            self._transition_phase("blocked_soft", reason="soft_warning_detected")
            self._blocking_violations = remaining_soft
        else:
            if task_type_key:
                if not missing:
                    self._transition_phase("confirming", reason="required_slots_complete")
                else:
                    self._transition_phase("collecting", reason="required_slots_missing")
            else:
                self._transition_phase("collecting", reason="task_type_missing")

        if getattr(self, "_reply_in_english", False):
            if remaining_hard or remaining_soft:
                reply = "The task is still blocked. Resolve the remaining checks before publication.\n" + "\n".join(
                    english_constraint_message(v) for v in remaining_hard + remaining_soft
                )
            elif self.phase == "confirming":
                reply = "Risk acknowledged. The task is ready for review. To publish it, say 'Confirm and publish'."
            else:
                labels = [EN_FIELD_LABELS.get(field["key"], field["key"]) for field in missing]
                reply = "Risk acknowledged. Please provide: " + ", ".join(labels) + "."
        elif remaining_hard:
            reply = (
                "未能继续：重新校验发现硬约束，软警告确认不能绕过硬约束。"
                "任务尚未发布，请先修改相关参数。"
            )
        elif remaining_soft:
            reply = (
                "已记录可忽略软警告的确认，但仍有未确认的软警告。"
                "任务保持阻断且尚未发布。"
            )
        elif self.phase == "confirming":
            reply = (
                "已记录您对当前软警告的确认。任务尚未发布；"
                "所有必填字段已完整，如确认无误，请回复“确认发布”。"
            )
        else:
            labels = [
                item.get("label") or item.get("key")
                for item in self._last_missing
                if isinstance(item, dict) and (item.get("label") or item.get("key"))
            ]
            missing_text = "、".join(labels)
            suffix = (
                f"请继续补充：{missing_text}。"
                if missing_text
                else "请继续补充任务信息。"
            )
            reply = f"已记录您对当前软警告的确认。任务尚未发布；{suffix}"

        self.conversation_history.append({"role": "user", "content": user_message})
        self.conversation_history.append({"role": "assistant", "content": reply})
        return reply

    @measure_stage("confirmation", classify_confirmation)
    def _handle_final_publish_confirmation(self, user_message: str, request_id: str) -> str:
        """confirming 阶段的唯一正式确认发布处理。

        使用已有 SlotStore 内的 valid intent_id 关联并发布文件。
        不重新调用 extractor，不修改 SlotStore。
        """
        if self.phase != "confirming":
            reply = "当前没有处于等待确认状态的任务。"
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply

        if getattr(self, "archive_review_id", None):
            raise ArchiveReviewRequired(self.archive_review_id)
        if getattr(self, "_field_anomaly_report", None):
            return self._record_urgency_reply(
                user_message,
                "当前存在待核实的现场异常反馈，系统已暂挂发布。"
                "请先核实现场传感器数据；如已确认现场正常，可回复“已核实以实时遥测为准”解除暂挂后再确认发布。",
            )
        if has_conflict(self):
            return self._record_urgency_reply(
                user_message, "草稿仍有待确认的修改，请先核对携带工具或其他冲突字段，再确认发布。",
            )
        pending_keys = evidence.pending(self.slot_store.unresolved)
        if pending_keys:
            return self._record_urgency_reply(user_message, evidence.message(sorted(pending_keys)[0]))
        window_review = times.review(self.slot_store.unresolved)
        if window_review:
            return self._record_urgency_reply(user_message, window_review["message"])
        verify_publication_review(self)
        deadline = plan_beyond_trial(self._last_built_json.get("start_time"))
        if deadline:
            limit = deadline.strftime("%Y-%m-%d %H:%M")
            reply = (
                f"Set the start no later than {limit} Beijing time so there is time for execution review."
                if self._reply_in_english
                else f"请把开工时间改到北京时间 {limit} 或之前，为本场到点复检留出时间，再确认发布。"
            )
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply

        prev_phase = self.phase
        prev_snap = self.slot_store.export_snapshot()
        prev_whitelist = copy.deepcopy(self._soft_whitelist)
        prev_missing = copy.deepcopy(self._last_missing)
        prev_pending_rov = copy.deepcopy(self._pending_rov_candidates)
        prev_blocking_violations = copy.deepcopy(self._blocking_violations)
        prev_hist = list(self.conversation_history)
        prev_task_start_now = self.task_start_now

        task_type_key = self.task_state.get("task_type_key")
        cand_state = copy.deepcopy(self.task_state)
        cand_built = copy.deepcopy(self._last_built_json)
        is_task_now = self.is_start_time_near_now()
        unit_id = cand_state.get("equipment_unit_id") or cand_built.get("equipment_unit_id")
        if not unit_id and self.slot_store.slots.get("equipment_unit_id"):
            unit_slot = self.slot_store.slots.get("equipment_unit_id")
            if unit_slot and unit_slot.status == "valid":
                unit_id = unit_slot.value

        # 最终约束全量检查（包含 C020 设备总体状态与 C019 遥测新鲜度核验）
        val_res = self._refresh_validation(purpose="publish")
        all_violations = self._merge_oilfield_context_violations(val_res.violations)
        has_hard = self.validator.has_hard_violations(all_violations) or val_res.overall_status == "validation_error"
        telemetry_readiness = [v for v in all_violations if is_telemetry_readiness(v)]
        unwhitelisted_soft = [
            v for v in all_violations
            if v.severity == "soft" and not is_telemetry_readiness(v) and not self._is_whitelisted(v)
        ]

        missing = missing_required(self)

        if missing or has_hard or telemetry_readiness or unwhitelisted_soft:
            if has_hard:
                self._transition_phase("blocked_hard", reason="publish_hard_constraint_detected")
                hard_violations = [v for v in all_violations if v.severity == "hard"]
                self._blocking_violations = hard_violations
                if hard_violations:
                    reply = "\n".join(v.message for v in hard_violations)
                else:
                    reply = val_res.error.get("message") if (val_res and val_res.error) else "当前任务参数包含硬性约束冲突，无法发布。"
            elif telemetry_readiness and not missing:
                reply = "\n".join(v.message for v in telemetry_readiness)
            elif unwhitelisted_soft:
                self._transition_phase("blocked_soft", reason="publish_soft_warning_detected")
                self._blocking_violations = unwhitelisted_soft
                reply = "\n".join(v.message for v in unwhitelisted_soft)
            else:
                self._transition_phase("collecting", reason="publish_slots_missing")
                reply = "当前任务参数不满足发布条件，请补充或修正参数。"
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply

        # 检查 intent_id 是否在 SlotStore/built_json 中有效存在 (Fail Closed)
        intent_id = cand_built.get("intent_id") or cand_state.get("intent_id")
        intent_slot = self.slot_store.slots.get("intent_id")
        if not intent_id or not intent_slot or intent_slot.status != "valid" or not validate_intent_id(intent_slot.value):
            reply = "当前任务缺少唯一任务标识(intent_id)，无法完成确认发布。"
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply

        # 准备发布：正式且唯一预约任务业务编号（在跨进程锁内原子递增）。
        # reserve_task_id() 的返回值是唯一权威正式编号，必须覆盖任何草稿阶段的 preview。
        # 整个发布流程（reserve -> commit -> prepare -> staging -> publish）包含在单一 try...except 回滚保护块内。
        try:
            official_task_id = self.builder.reserve_task_id(task_type_key)

            # 正式编号通过 SlotStore 单一事务写入工作副本，维持 SSOT 与乐观锁 (store_version / version)
            publish_slots = copy.deepcopy(self.slot_store.slots)
            if "task_id" not in publish_slots:
                publish_slots["task_id"] = Slot("task_id")
            publish_slots["task_id"].value = official_task_id
            publish_slots["task_id"].status = "valid"
            publish_slots["task_id"].source = "auto_reserved"
            publish_slots["task_id"].candidate_value = None
            publish_slots["task_id"].raw_value = None
            publish_slots["task_id"].value_type = "string"
            publish_slots["task_id"].validation_error = None

            expected_version = self.slot_store.version
            self.slot_store.commit_transaction(
                publish_slots,
                list(self.slot_store.unresolved),
                request_id=request_id,
                expected_version=expected_version,
            )

            # 提交后从 SlotStore 统一重新派生权威状态，绝对不手工篡改各缓存副本
            self.task_state = self.slot_store.get_task_state()
            self._last_built_json = self.slot_store.get_built_json()

            cand_state = dict(self.task_state)
            cand_built = dict(self._last_built_json)

            # TOCTOU 防线：在最终写盘发布前核对 state_version (仅即时任务需要防线)
            if unit_id and is_task_now and val_res and getattr(val_res, "state_snapshot", None):
                try:
                    current_state_snap = self.kb.get_unit_state_snapshot(str(unit_id))
                    if current_state_snap.get("state_version") != val_res.state_snapshot.get("state_version"):
                        re_val_res = self._refresh_validation(purpose="publish")
                        # 重新校验后执行全量门禁检查：
                        # validation_error / blocked_hard -> 阻断并回滚
                        if re_val_res.overall_status in ("blocked_hard", "validation_error"):
                            raise TaskPersistenceError(f"单机 {unit_id} 的状态遥测在确认发布过程中发生变更，触发阻断告警。")
                        elif re_val_res.overall_status == "blocked_soft":
                            readiness = [v.message for v in re_val_res.violations if is_telemetry_readiness(v)]
                            if readiness:
                                raise TaskPersistenceError("\n".join(readiness))
                            valid_acks = {ack.constraint_id for ack in self._get_valid_acknowledgements(re_val_res)}
                            unacked = [v for v in re_val_res.violations
                                       if v.severity == "soft" and v.constraint_id not in valid_acks]
                            if unacked:
                                self._transition_phase("blocked_soft", reason="telemetry_soft_warning_detected")
                                self._blocking_violations = unacked
                                raise TaskPersistenceError(f"单机 {unit_id} 的状态遥测在确认发布过程中发生变更，触发未确认的软性告警。")
                        elif re_val_res.overall_status == "pending_runtime_validation" and self.task_start_now:
                            raise TaskPersistenceError(f"单机 {unit_id} 的状态遥测在确认发布过程中发生变更，实时任务无法在缺乏遥测时发布。")
                        val_res = re_val_res
                except Exception as check_exc:
                    if isinstance(check_exc, TaskPersistenceError):
                        raise check_exc
                    raise TaskPersistenceError(f"发布前单机状态复核失败 (fail closed): {check_exc}") from check_exc

            # 准备发布：仅传入匹配当前 validation_result 的有效确认
            valid_acknowledgements = self._get_valid_acknowledgements(val_res)
            ti_builder = TaskIntentBuilder(self.kb)
            ti_json_artifact = ti_builder.prepare(
                task_state=cand_state,
                built_json=cand_built,
                mode=self.mode,
                task_type_key=task_type_key,
                intent_id=intent_id,
                validation_result=val_res,
                validation_acknowledgements=valid_acknowledgements,
            )
            staging_file = ti_builder.create_staging(ti_json_artifact)

            expected_state_ver = val_res.state_snapshot.get("state_version") if (val_res and val_res.state_snapshot) else None
            if (is_task_now and unit_id and expected_state_ver is not None
                    and hasattr(getattr(self.kb, "state_info", None), "guard_unit_state_version")):
                with self.kb.state_info.guard_unit_state_version(str(unit_id), expected_state_ver):
                    ti_builder.publish_staging(staging_file, ti_json_artifact)
            else:
                ti_builder.publish_staging(staging_file, ti_json_artifact)
        except Exception as exc:
            if isinstance(exc, ArchiveReviewRequired):
                self.archive_review_id = exc.intent_id
                self._decision_revision += 1
            # 回滚：包含 reserve, commit_transaction, prepare, create_staging, publish_staging 在内的全流程失败保护
            target_phase = self.phase if self.phase == "blocked_soft" else prev_phase
            target_blocking = copy.deepcopy(self._blocking_violations) if self.phase == "blocked_soft" else prev_blocking_violations
            self._transition_phase(target_phase, reason="publish_rollback")
            self.final_result = None

            rollback_failed = False
            rollback_err = None
            if prev_snap:
                try:
                    self.slot_store.restore_snapshot(prev_snap)
                except Exception as rb_e:
                    rollback_failed = True
                    rollback_err = rb_e

            self.task_state = self.slot_store.get_task_state()
            self._last_built_json = self.slot_store.get_built_json()
            self._soft_whitelist = prev_whitelist
            self._pending_rov_candidates = prev_pending_rov
            self._blocking_violations = target_blocking
            self.conversation_history = prev_hist
            self.task_start_now = prev_task_start_now

            self._last_missing = prev_missing

            logger.error(
                "TaskIntent publish failed: request_id=%s, task_id=%s, intent_id=%s, err_type=%s, err=%s, rollback_failed=%s",
                request_id,
                cand_built.get("task_id", "unknown"),
                intent_id,
                type(exc).__name__,
                exc,
                rollback_failed,
                exc_info=True,
            )

            if rollback_failed:
                raise TaskRollbackError(f"TaskIntent publish failed ({exc}) and rollback error occurred: {rollback_err}") from exc
            if isinstance(exc, (TaskPersistenceError, IntentIdConflict, IdReservationError)):
                raise exc
            else:
                raise TaskPersistenceError(f"TaskIntent publish failed: {exc}") from exc

        # 发布成功
        self._transition_phase("done", reason="publish_success")
        self.task_state = self.slot_store.get_task_state()
        self._last_built_json = self.slot_store.get_built_json()
        # Keep the published TaskIntent v2 artifact as the execution contract.
        # ``_last_built_json`` is the flat UI/slot representation and must not
        # be sent directly to the ROS adapter.
        self.final_result = ti_json_artifact
        self.task_start_now = self.is_start_time_near_now()
        
        user_facing_built = sanitize_user_facing_json(cand_built)
        # The one-hour validation window says nothing about transmission.
        # This receipt is persisted before the first dispatch attempt.
        start = (ti_json_artifact.get("time") or {}).get("start")
        title = archive_headline(start, getattr(self, "_reply_in_english", False))
        reply = f"{title}\n{json.dumps(user_facing_built, ensure_ascii=False, indent=2)}"
        self.conversation_history.append({"role": "user", "content": user_message})
        self.conversation_history.append({"role": "assistant", "content": reply})
        return reply

    def _clear_task_draft_preserving_dialogue_audit(self) -> None:
        """清空未发布任务草稿与约束，但保留会话历史与模式流转审计。"""
        task_type_key = self.task_state.get("task_type_key")
        self._decision_revision += self.slot_store.version + 1
        self.slot_store = SlotStore(self.kb)
        if task_type_key:
            schema = self.builder.get_schema(task_type_key, self.mode)
            self.slot_store.init_task_slots(schema)

        self.task_state = self.slot_store.get_task_state()
        self.final_result = None
        self.awaiting_final_confirm = False
        self.task_start_now = False
        self._blocking_violations = []
        self._soft_whitelist = set()
        self._hard_refusal_counts = {}
        self._pending_rov_candidates = []
        self._last_built_json = {}
        self._last_missing = []
        self._set_execution_control_state("idle", None, reason="clear_task_draft")

    def _handle_emergency_intervention(
        self,
        user_message: str,
        route: IntentRouteResult,
        request_id: str = "req_default",
    ) -> str:
        action = route.emergency_action
        valid_actions = {"stop", "pause", "abort", "cancel"}
        if not action or action not in valid_actions:
            return self._handle_non_task_route(user_message, route, request_id)

        action_cn_map = {
            "stop": "停止",
            "pause": "暂停",
            "abort": "终止",
            "cancel": "取消",
        }
        action_cn = action_cn_map.get(action, action)

        if self.phase == "done":
            target_intent_id = self.task_state.get("intent_id") or (self._last_built_json.get("intent_id") if isinstance(self._last_built_json, dict) else None)
            target_task_id = self.task_state.get("task_id") or (self._last_built_json.get("task_id") if isinstance(self._last_built_json, dict) else None)
            target_internal_id = self.task_state.get("internal_id") or (self._last_built_json.get("internal_id") if isinstance(self._last_built_json, dict) else None)

            if is_session_state_v2_enabled():
                if not target_intent_id or not validate_intent_id(target_intent_id):
                    raise StateContractError(
                        f"Cannot create execution control request: invalid or missing target_intent_id ({target_intent_id!r}) in phase 'done'"
                    )

            req_dict = {
                "action": action,
                "status": "requested",
                "target_intent_id": target_intent_id,
                "target_task_id": target_task_id,
                "target_internal_id": target_internal_id,
                "source": route.source,
                "confidence": route.confidence,
                "reason": route.reason,
            }
            self._set_execution_control_state(
                f"{action}_requested",
                req_dict,
                reason="emergency_intervention_requested",
                source=route.source,
            )
            # A historical request must never authorize the next turn.
            self.turn_control_request = req_dict
            reply = f"已识别针对已发布任务的控制指令【{action_cn}】。尚未确认执行结果。"
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply

        has_active_draft = bool(self.task_state.get("task_type_key")) or any(
            s.status == "valid" and s.value is not None
            for s in self.slot_store.slots.values()
        ) or bool(self._last_built_json)

        if has_active_draft:
            if action == "cancel":
                self._clear_task_draft_preserving_dialogue_audit()
                self._transition_phase("rejected", reason="user_cancelled_draft")
                self.final_result = None
                reply = "任务已取消。如需重新规划，请重新开始。"
            else:
                reply = (
                    f"当前任务尚未发布，无正在运行的机器人实例可执行【{action_cn}】操作。"
                    f"任务草稿已保留；如需放弃草稿，请明确指示“取消当前任务”。"
                )
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply
        else:
            reply = "当前没有活动任务或可取消的未发布任务。"
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply

    def starts_separate_urgency_draft(self, message: str) -> bool:
        """Use a separate session for an explicitly named new draft."""
        if not self.task_state.get("task_type_key"):
            return False
        text = scope_draft_turn(message).text
        if not text:
            return False
        urgency = analyze_urgency(text)
        return bool(
            urgency.change is not None
            and requests_new_task(urgency.change.evidence)
            and not refers_to_current_task(urgency.change.evidence)
            and not requests_execution_control(urgency.text)
            and len(mentioned_tasks(urgency.change.evidence, self.kb.get_task_type_map())) == 1
        )

    def _current_urgency_summary(self) -> str:
        task = self.task_state.get("task_type_key")
        english = getattr(self, "_reply_in_english", False)
        if not task:
            return "There is no current draft. Which task should we prepare?" if english else "当前没有任务草稿。请说明要安排哪项任务。"
        if self.mode == "emergency":
            return "The current draft remains urgent." if english else "当前草稿保持紧急模式。"
        return "The current draft remains in normal mode." if english else "当前草稿保持普通模式。"

    def _record_urgency_reply(self, message: str, reply: str) -> str:
        self.conversation_history.append({"role": "user", "content": message})
        self.conversation_history.append({"role": "assistant", "content": reply})
        return reply

    def _urgency_transition_reply(self, previous_mode: str) -> str:
        english = getattr(self, "_reply_in_english", False)
        if self.mode == "emergency":
            if previous_mode == self.mode:
                return "The current draft is already urgent." if english else "当前草稿已是紧急模式。"
            return "The current draft is now urgent." if english else "已将当前草稿切换为紧急模式。"
        if previous_mode == self.mode:
            return "The current draft remains in normal mode." if english else "当前草稿保持普通模式。"
        return "The current draft is now in normal mode." if english else "已将当前草稿恢复为普通模式。"

    @staticmethod
    def _scope_extraction_candidates(
        extraction: dict,
        actionable: str,
        require_evidence: bool,
        *,
        strict_scope: bool = False,
        date_without_time: bool = False,
    ) -> dict:
        def from_current_message(candidate):
            if not isinstance(candidate, dict):
                return True
            key = candidate.get("canonical_key")
            if key == "emergency_mode" or (date_without_time and key in {"start_time", "end_time"}):
                return False
            if not strict_scope and (not require_evidence or key in {"task_type_key", "task_type"}):
                return True
            return stated_in_draft_text(candidate.get("raw_value"), actionable)

        scoped = dict(extraction)
        candidates = extraction.get("slot_candidates")
        if isinstance(candidates, list):
            scoped["slot_candidates"] = [candidate for candidate in candidates if from_current_message(candidate)]
        mutations = extraction.get("list_mutations")
        if strict_scope and isinstance(mutations, list):
            scoped["list_mutations"] = [
                mutation for mutation in mutations
                if not isinstance(mutation, dict) or stated_in_draft_text(mutation.get("raw_text"), actionable)
            ]
        return scoped

    def _reply_outside_draft(self, message: str, *, off_topic: bool = False, unclear: bool = False) -> str:
        if off_topic:
            reply = (
                "I can help with underwater task planning, equipment and operational conditions."
                if self._reply_in_english else OFF_TOPIC_REJECT_TEMPLATE
            )
        elif unclear:
            reply = (
                "Which task and fields do you want to update?"
                if self._reply_in_english else "请说明你想建哪项任务，或要修改当前草稿的哪些字段。"
            )
        else:
            reply = (
                "The quoted or hypothetical content did not change the draft."
                if self._reply_in_english else "这段转述或示例没有写入草稿。"
            )
        return self._record_urgency_reply(message, reply)

    def _tag_knowledge_pair(self):
        for row in self.conversation_history[-2:]:
            row["knowledge_read"] = True

    def _answer_read_turn(self, message, turn, request_id):
        """Run only a separate, explicit edit through the normal task transaction."""
        start = len(self.conversation_history)
        edit_reply = ""
        if turn.edit:
            edit_reply = self._process_task_requests(turn.edit, request_id)
            if any(q.scope == Scope.TASK_CONTEXT for q in turn.queries):
                # A request about the selected device uses the committed edit,
                # including the unchanged device if validation refused the edit.
                selected = self.task_state.get("equipment_unit_id") or self.task_state.get("equipment_type") or ""
                turn = read_turn(self.kb, message, **last_query_context(self.conversation_history[:start]),
                                 selected=selected, task_key=self.task_state.get("task_type_key")) or turn
        else:
            decision_trace.direct_read()
            self._switch_dialogue_mode("knowledge_qa", source="catalogue", reason="independent_read")
        answers = [edit_reply] if edit_reply else []
        for query in turn.queries:
            try:
                if query.scope == Scope.REALTIME:
                    unit = status_target(self.kb, query.subject) if query.subject else None
                    if not unit:
                        answers.append("实时状态需要唯一的单机，请明确指定机器人机号。")
                        continue
                    route = IntentRouteResult("QUERY", 1.0, "explicit_status", query_intent="DEVICE_STATUS",
                                              dialogue_mode="knowledge_qa")
                    answers.append(self._handle_status_query(query.status_question, route, explicit_unit=unit))
                else:
                    answers.append(catalogue_answer(self.kb, query))
            except (RobotSelectionDataError, OSError, KeyError, ValueError):
                logger.warning("Read unavailable for %s", query.scope.value, exc_info=True)
                answers.append("暂时无法读取所需资料，请稍后再查询。")
        if turn.hold:
            answers.append("本轮未执行控制或发布操作，请单独确认。")
        reply = "\n\n".join(answers)
        if len(self.conversation_history) == start:
            self._record_urgency_reply(message, reply)
        rows = self.conversation_history[start:]
        if edit_reply:
            for row in rows:
                row["task_content"] = turn.edit if row["role"] == "user" else edit_reply
        else:
            for row in rows:
                row["knowledge_read"] = True
        if turn.subject:
            self.conversation_history[-1]["knowledge_subject"] = turn.subject
            self.conversation_history[-1]["knowledge_relation"] = turn.queries[-1].relation
        return reply

    def _next_intake_question(self, missing):
        if self.phase == "blocked_hard":
            return self._ensure_constraint_details("", {"type": "hard", "violations": self._blocking_violations}).strip()
        window = times.review(self.slot_store.unresolved)
        deferred = getattr(self, "deferred_guidance", ())
        prompt = intake_guidance.next_question(missing, getattr(self, "_reply_in_english", False), deferred,
                                               duration_known=bool(window and window.get("seconds")))
        field = intake_guidance.next_field([f["key"] for f in missing if f.get("key") and f["key"] not in deferred])
        if field and prompt:
            keys = {f["key"] for f in missing} - set(deferred)
            paired = {"start_time", "end_time"} <= keys and not (window and window.get("seconds"))
            self._intake_prompt = prompt, field, ["start_time", "end_time"] if paired else [field]
        return prompt

    def _option_reply(self, kind):
        return worksheet_options.options(self, kind)[0]

    def _process_requests(self, message: str, request_id: str) -> str:
        switch_menu = worksheet_options.task_switch_menu(self, message, request_id)
        if switch_menu is not None:
            return switch_menu
        request = read_routing.direct(self, message)
        if request:
            if self.task_state.get("task_type_key") and request.target == "tools":
                decision_trace.hold("tools_read")
            return read_routing.answer(self, message, request_id, request)
        menu_reply = worksheet_options.handle(self, message, request_id)
        if menu_reply is not None:
            if self.task_state.get("task_type_key"):
                menu = worksheet_options.visible_menu(self)
                if menu and menu.get("kind") == "tools":
                    decision_trace.hold("tools_read")
            return menu_reply
        if self.phase in {"collecting", "blocked_soft", "blocked_hard", "confirming"} and (task := self.task_state.get("task_type_key")):
            text = message.strip().rstrip("。？！?!").lower()
            english = self._reply_in_english
            if text in {"先不定时间", "稍后填写作业时段", "defer schedule"}:
                self.deferred_guidance.update(("start_time", "end_time"))
                prompt = self._next_intake_question(self._missing_user_fields(task))
                return self._record_urgency_reply(message, ("We can set the schedule later. " if english else "作业时段可以稍后再定。") + prompt)
            if text.startswith("稍后填写"):
                fields = self._missing_user_fields(task)
                for field in fields:
                    term = intake_guidance.field_guidance(field, ())["term"]
                    if text == "稍后填写" + term:
                        self.deferred_guidance.add(field["key"])
                        prompt = self._next_intake_question(fields)
                        return self._record_urgency_reply(message, ("We can come back to this. " if english else f"{term}可以稍后填写。") + prompt)
        selected = (self.task_state.get("equipment_unit_id") or self.task_state.get("equipment_type") or "")
        turn = read_turn(self.kb, message, **last_query_context(self.conversation_history), selected=selected,
                         task_key=self.task_state.get("task_type_key"))
        if turn and not turn.subject and turn.queries[0].relation == "rating":
            turn = self._legacy_class_rating(message) or turn
        if turn:
            query = turn.queries[0]
            if (not turn.edit and not turn.hold and len(turn.queries) == 1
                    and query.scope == Scope.CATALOG and query.relation == "describe" and not query.subject):
                # A conversational reference may have an explicit structured
                # antecedent even in legacy sessions without catalogue metadata.
                route = self.intent_router.route(message, task_history(self.conversation_history),
                                                 self.task_state, phase=self.phase)
                plan = route.interaction_plan
                if (plan and plan.operation == "READ" and plan.subject_text
                        and plan.subject_type in {"device", "device_family", "device_class"}
                        and self.kb._find_query_entity_targets(plan.subject_text)[1]):
                    decision_trace.direct_read()
                    return self._handle_non_task_route(message, route, request_id)
            # Retain the classification audit for factual questions. It cannot
            # authorize a write or replace the named subject.
            if (not turn.edit and not turn.hold and len(turn.queries) == 1
                    and query.relation in {"rating", "status", "asset"}):
                route = self.intent_router.route(message, task_history(self.conversation_history),
                                                 self.task_state, phase=self.phase)
                decision_trace.routed(route)
            return self._answer_read_turn(message, turn, request_id)
        if (self.conversation_history and self.conversation_history[-1].get("knowledge_read")
                and not self._job_choices and (device_authorization.ordinal_choice(message)
                                               or device_authorization.acceptance(message))):
            return self._record_urgency_reply(message, "上一轮是知识查询，请明确指定设备型号或机号。")
        # The legacy planner recognizes additional questions only after it has
        # tentatively consumed pending decisions. Keep them on a pure read.
        pending = self._job_choices, self.pending_fields, self._pending_urgency, self._decision_revision
        start = len(self.conversation_history)
        reply = self._process_task_requests(message, request_id)
        if (len(self.conversation_history) == start + 2 and self.conversation_history[-1].get("knowledge_read")
                and self.last_turn_result is None and not self.turn_control_request):
            self._job_choices, self.pending_fields, self._pending_urgency, self._decision_revision = pending
        return reply

    def _process_task_requests(self, message: str, request_id: str) -> str:
        if self.phase in {"done", "rejected"}:
            return self._process_internal(message, request_id)
        if self._job_choices:
            selected = choose(self._job_choices, message)
            self._job_choices = ()
            self._decision_revision += 1
            if selected:
                return self._process_internal(selected.request(), request_id, chosen=selected.task)
        text, unsupported, jobs = separate_requests(message, self.kb.get_all_task_type_values())
        refusal = "、".join(unsupported) + "不在支持范围内，无法执行。" if unsupported else ""
        if requests_execution_control(text) and re.search(r"(?:创建|新建|另建|安排).{0,12}(?:管缆|采油树)", text):
            return self._record_urgency_reply(message, "检测到任务控制和新建请求，请分开确认。本轮未执行。")
        if jobs:
            self._pending_urgency = None
            self.pending_fields = {}
            if self.task_state.get("task_type_key"):
                return self._record_urgency_reply(
                    message, refusal + "检测到多个任务。当前草稿已保留，请另开会话选择新任务。",
                )
            self._job_choices = jobs
            self._decision_revision += 1
            options = "、".join(f"{i}. {job.task}" for i, job in enumerate(jobs, 1))
            return self._record_urgency_reply(
                message, refusal + f"检测到多个任务：{options}。一次只能创建一个任务，请选择先处理哪一项。",
            )
        if not text and unsupported:
            return self._record_urgency_reply(message, refusal)
        key = self.task_state.get("task_type_key")
        edit = edit_with_menu(text, self.kb) if key else None
        reply = self._process_internal(edit or text, request_id)
        if edit:
            reply += "\n\n" + self._device_menu(key, after_edit=True)
        return reply + ("\n" + refusal if unsupported else "")

    def _select_unit_card(self, unit, request_id):
        key = self.task_state.get("task_type_key")
        if not key or self.phase not in {"collecting", "confirming", "blocked_soft", "blocked_hard"}:
            return self._record_urgency_reply(unit, "当前草稿不能选机。")
        try:
            options = compatible_units(self.kb, key, self.task_state)
        except (RobotSelectionDataError, OSError):
            return self._record_urgency_reply(unit, "暂时无法获取设备候选，请稍后重试查询。")
        if unit not in options:
            return self._record_urgency_reply(unit, "该机号已不在本单候选中，请重新选择。\n\n"
                                              + device_authorization.menu(options))
        return self._process_task_requests("指定机器人编号 " + unit, request_id)

    def _device_menu(self, key, *, after_edit=False):
        # Asking which unit to use returns from a catalogue question to this worksheet.
        if key and self.dialogue_mode != "task_collection" and self.phase not in {"done", "rejected"}:
            self._switch_dialogue_mode("task_collection", source="user_input", reason="查看本单候选机号")
        try:
            options = compatible_units(self.kb, key, self.task_state)
            return device_authorization.menu(options, after_edit=after_edit)
        except (RobotSelectionDataError, OSError):
            logger.warning("Device menu unavailable", exc_info=True)
            return "暂时无法获取设备候选，未修改设备。请稍后重试查询。"

    def _process_internal(self, user_message: str, request_id: str = "req_default", *, chosen=None, switch_to=None) -> str:
        has_draft = bool(self.task_state.get("task_type_key"))
        # A bare answer to the immediate task-type question can consume the
        # uncommitted evidence. A new request never inherits it.
        if self.pending_fields and not has_draft:
            answer = user_message.strip().rstrip("。！!")
            if answer in self.kb.get_task_type_map():
                user_message = f"创建{answer}，水深{self.pending_fields['water_depth']}"
            self.pending_fields = {}
            self._decision_revision += 1
        if has_draft and self.phase not in {"done", "rejected"}:
            read_reply = depth_read_reply(user_message, self.slot_store.get_task_state(), self._reply_in_english)
            if read_reply:
                decision_trace.hold("hold")
                return self._record_urgency_reply(user_message, read_reply)
        conditional = select_current_draft_condition(user_message, has_draft)
        if conditional is not None:
            if not conditional:
                reply = "There is no current draft." if self._reply_in_english else "当前没有任务草稿。"
                return self._record_urgency_reply(user_message, reply)
            user_message = conditional
        if has_draft and self.phase not in {"done", "rejected"}:
            catalog = self.kb.assets.get("payload_catalog", {})
            preview_edits = payload_editor.hypothetical_edits(user_message, catalog)
            if preview_edits:
                state = self.slot_store.get_task_state()
                schema = self.builder.get_required(state["task_type_key"], self.mode, state)
                field = next((f for f in schema if f["key"] == "payload"), None)
                if field is not None:
                    decision_trace.hold("tools_read")
                    reply = payload_editor.preview(preview_edits, state.get("payload") or [], field, catalog)
                    return self._record_urgency_reply(user_message, reply)
        original_turn = user_message
        draft_turn = scope_draft_turn(user_message)
        if not draft_turn.text:
            decision_trace.hold("outside_draft")
            if has_business_question(user_message) or (
                not draft_turn.off_topic and re.search(r"[？?]$", user_message.strip())
            ):
                route = self.intent_router.route(
                    user_message, task_history(self.conversation_history), self.task_state, phase=self.phase,
                )
                # Scope filtering can classify a hypothetical route as entirely
                # non-actionable. It must obey the same validation boundary.
                preview = inspect_route(user_message, self.task_state)
                if preview.reference and preview.issue:
                    decision_trace.hold("coordinate_reference")
                    return self._record_urgency_reply(user_message, preview.issue)
                plan = route.interaction_plan
                if plan and plan.operation == "READ" and (
                    self._read_projection(user_message, route)
                    or plan.request_scope not in {"off_topic", "reported"}
                ):
                    return self._handle_non_task_route(user_message, route, request_id)
            return self._reply_outside_draft(user_message, off_topic=draft_turn.off_topic)
        user_message = draft_turn.text
        strict_scope = draft_turn.excluded or chosen is not None or switch_to is not None
        pending_urgency, self._pending_urgency = self._pending_urgency, None
        urgency = analyze_urgency(user_message)
        mode_before = self.mode
        old_phase = self.phase
        execution_control_requested = requests_execution_control(urgency.text)
        if urgency.change is not None and execution_control_requested:
            reply = (
                "Do you want to change the draft's urgency or control an executing task?"
                if self._reply_in_english else "请明确要调整草稿紧急度，还是下达执行控制指令？"
            )
            return self._record_urgency_reply(user_message, reply)

        draft_key = self.task_state.get("task_type_key")
        if old_phase == "collecting" and continues_draft_collection(user_message):
            if not draft_key:
                reply = (
                    "There is no current draft. Which task do you want to continue collecting information for?"
                    if self._reply_in_english else "当前没有草稿。请告诉我你想继续收集哪项任务？"
                )
            else:
                self._switch_dialogue_mode("task_collection", source="continue_draft_collection")
                missing = self._missing_user_fields(draft_key)
                task_name = self.task_state.get("task_type") or draft_key
                reply = (f"Continuing the {EN_MISSION_VALUES.get(task_name, task_name)} draft. "
                         if self._reply_in_english else f"我们继续填写「{task_name}」。")
                reply += self._next_intake_question(missing) or ("All required details are recorded." if self._reply_in_english else "必填信息已经齐了。")
            return self._record_urgency_reply(user_message, reply)

        if is_standalone_time_query(user_message):
            self._switch_dialogue_mode("knowledge_qa", source="fast_path", reason="系统时间/环境状态查询")
            reply = get_time_context().user_reply
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply

        if _RETIRED_VESSEL_REMOVAL_COMMAND.fullmatch(user_message.strip().rstrip("。.！!")):
            reply = "任务采集已取消支持船编号。"
            if getattr(self, "_reply_in_english", False):
                reply = "Task collection no longer uses a support vessel ID."
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply

        if self.phase == "done" and (
            self._is_confirmation_only(user_message)
            or self._is_final_publish_confirmation(user_message)
        ):
            self._switch_dialogue_mode("task_collection", source="user_confirmation", reason="已发布任务重复确认")
            intent_id = self.task_state.get("intent_id") or self._last_built_json.get("intent_id")
            intent_detail = f"（intent_id: {intent_id}）" if intent_id else ""
            reply = f"任务已发布成功{intent_detail}，无需重复发布。"
            if getattr(self, "_reply_in_english", False):
                reply = f"The task is already published (intent ID: {intent_id})." if intent_id else "The task is already published."
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply


        if self.phase == "done" and self._user_requested_modification(user_message):
            self._switch_dialogue_mode("task_collection", source="user_modification", reason="已发布任务原地修改拒绝")
            intent_id = self.task_state.get("intent_id") or (self._last_built_json.get("intent_id") if isinstance(self._last_built_json, dict) else None)
            intent_detail = f"（任务ID: {intent_id}）" if intent_id else ""
            reply = f"当前任务已正式确认发布{intent_detail}并归档，无法就地修改参数。如需调整，请点击“重新开始”创建新任务，或提交工单变更申请。"
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply

        if self.phase not in ("done", "rejected") and self.task_state.get("task_type_key"):
            clean_msg = user_message.strip().rstrip("。.!！").lower()
            exact_recheck = clean_msg in {
                "重新检查", "重新校验", "重新核验", "重新检查约束", "recheck", "check again", "recheck constraints"
            }
            clear_anomaly = bool(
                self._field_anomaly_report
                and re.search(r"以实时遥测为准|以传感器(?:数据|遥测)?为准|已核实现场正常|解除现场异常|取消异常暂挂", user_message)
            )
            anomaly_findings = []
            if re.search(
                r"(?:水流速度|流速|海流(?:速度)?).{0,8}(?:\d+(?:\.\d+)?|过大|过高|超限|超标|异常)",
                user_message,
            ) and not re.search(r"请问|是多少|查询|查看|如果|假设|假如", user_message):
                anomaly_findings.append("水流速度异常/超限反馈")
            if re.search(
                r"推进器(?:异常|故障|损坏|失效|离线)|设备(?:异常|故障|离线)|机械臂(?:异常|故障)|通讯(?:中断|异常|断开)|海况(?:恶化|超限)|浊度.{0,6}(?:过高|过大|超限|异常)",
                user_message,
            ) and not re.search(r"请问|如果|假设|假如", user_message):
                anomaly_findings.append("设备/现场异常反馈")
            nl_recheck = bool(
                not re.search(r"如果|假设|假如|是多少|有哪些|定义|意思|什么叫", user_message)
                and (
                    re.search(r"(?:重新检查|重新校验|重新核验|重新评估|再次核验|复核|核验|刷新).{0,16}(?:准入|约束|状态|环境|遥测|条件|数据)", user_message)
                    or re.search(r"(?:准入|约束|状态|环境|遥测|条件).{0,10}(?:重新检查|重新校验|重新核验|重新评估|复核|刷新)", user_message)
                    or re.search(r"(?:检查|核验|核查).{0,12}(?:最近|当前|最新)?.{0,12}(?:环境数据|数据时效|遥测|机器人状态)", user_message)
                )
            )
            if clear_anomaly:
                self._field_anomaly_report = None
                self._decision_revision += 1
                self.refresh_external_state_constraints()
                if self.phase in ("blocked_hard", "blocked_soft") and self._blocking_violations:
                    ctype = "hard" if self.phase == "blocked_hard" else "soft"
                    reply = "已解除现场异常暂挂，并基于当前权威传感器遥测重新校验。当前存在以下待处理约束："
                    ensured = self._ensure_constraint_details(
                        reply, {"type": ctype, "violations": self._blocking_violations}
                    )
                    if ensured == reply:
                        details = self.validator.format_violations(self._blocking_violations)
                        reply = f"{reply}\n\n{details}" if details else reply
                    else:
                        reply = ensured
                else:
                    reply = "已解除现场异常暂挂，并基于当前权威传感器遥测重新校验。请核对最新参数后再决定是否发布。"
                self.conversation_history.extend([{"role": "user", "content": user_message},
                                                  {"role": "assistant", "content": reply}])
                return reply
            if anomaly_findings:
                self.refresh_external_state_constraints()
                val_res = getattr(self.slot_store, "validation_result", None)
                snap = (getattr(val_res, "state_snapshot", None) or {}) if val_res else {}
                snap_state = snap.get("state") or {}
                self._field_anomaly_report = {
                    "message": user_message,
                    "findings": anomaly_findings,
                    "state_version": snap.get("state_version"),
                }
                self._decision_revision += 1
                speed = next(
                    (
                        snap_state.get(k)
                        for k in ("current_velocity", "current_speed", "water_current_velocity")
                        if snap_state.get(k) is not None
                    ),
                    "未知",
                )
                is_online = snap_state.get("is_online")
                online_str = "在线" if is_online is True else ("离线" if is_online is False else "未知")
                thruster = snap_state.get("thruster_status")
                thruster_str = str(thruster) if thruster is not None else "未知"
                reply = (
                    f"已收到您的现场反馈（{'、'.join(anomaly_findings)}），并已基于权威传感器遥测重新执行准入核验。\n"
                    f"当前传感器快照读数：流速={speed}，在线状态={online_str}，推进器状态={thruster_str}（对话文本不会直接篡改传感器遥测值）。\n"
                    "提示：您的口头反馈与当前传感器遥测存在潜在冲突，系统已暂挂发布（can_publish=false）。请核实现场传感器数据；如已确认现场正常，可回复“已核实以实时遥测为准”解除暂挂。"
                )
                self.conversation_history.extend([{"role": "user", "content": user_message},
                                                  {"role": "assistant", "content": reply}])
                return reply
            if (exact_recheck or nl_recheck) and self.phase in ("blocked_hard", "blocked_soft", "confirming", "collecting"):
                reply = self._recheck_draft()
                self.conversation_history.extend([{"role": "user", "content": user_message},
                                                  {"role": "assistant", "content": reply}])
                return reply

        if self.phase in ("blocked_hard", "blocked_soft") and self._combined_risk_publish(user_message):
            # A compound instruction must never become a cancel or accept two gates at once.
            if self.phase == "blocked_hard":
                return self._reject_hard_constraint_bypass(user_message)
            reply = ("Review the warning and accept the risk separately before publishing."
                     if getattr(self, "_reply_in_english", False) else
                     "当前仍有软警告。请先核对风险并单独确认接受，再确认发布。草稿已保留，尚未发布。")
            self.conversation_history.extend([{"role": "user", "content": user_message},
                                              {"role": "assistant", "content": reply}])
            return reply

        if self.phase == "blocked_hard" and (
            self._is_confirmation_only(user_message)
            or self._is_final_publish_confirmation(user_message)
            or self._is_ignore_warning(user_message)
        ):
            prev_val = getattr(self.slot_store, "validation_result", None)
            prev_has_hard = bool((prev_val and getattr(prev_val, "violations", None) and any(getattr(v, "severity", "") == "hard" for v in prev_val.violations)) or (self._blocking_violations and any(getattr(v, "severity", "") == "hard" for v in self._blocking_violations)))

            task_type_key = self.task_state.get("task_type_key")
            complete = task_type_key and not self._missing_user_fields(task_type_key)
            purpose = "preview" if complete else "interactive"
            val_res = self._refresh_validation(purpose=purpose)
            violations = self._merge_oilfield_context_violations(val_res.violations)
            current_hard = [violation for violation in violations if violation.severity == "hard"]
            if current_hard:
                self._blocking_violations = current_hard
                return self._reject_hard_constraint_bypass(user_message)

            is_real_validation = getattr(val_res, "validation_version", 0) > 0
            if prev_has_hard and is_real_validation and getattr(val_res, "overall_status", "") in ("valid", "none"):
                self._blocking_violations = []
                self._hard_refusal_counts.clear()
                self._transition_phase("collecting", reason="external_state_constraint_resolved")
            else:
                return self._reject_hard_constraint_bypass(user_message)

        if self.phase == "blocked_soft" and self._is_ignore_warning(user_message):
            return self._handle_soft_warning_confirmation(user_message, request_id)

        if self.phase == "blocked_soft" and self._is_final_publish_confirmation(user_message):
            reply = "当前仍存在软警告。请先修改相关参数，或明确接受当前软警告后继续。"
            if getattr(self, "_reply_in_english", False):
                reply = "A soft warning is pending. Correct the relevant inputs or say 'Acknowledge risk and continue checks'."
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply

        if self.phase == "confirming":
            if self._is_final_publish_confirmation(user_message):
                return self._handle_task_confirm(user_message, request_id)
            elif self._is_confirmation_only(user_message):
                reply = "当前任务尚未发布。如确认无误，请回复‘确认发布’；如需调整，可直接说明要修改的参数。"
                if getattr(self, "_reply_in_english", False):
                    reply = "The task is awaiting publication. Say 'Confirm and publish' or provide the changes you want."
                self.conversation_history.append({"role": "user", "content": user_message})
                self.conversation_history.append({"role": "assistant", "content": reply})
                return reply

        if self.phase == "collecting" and self._is_final_publish_confirmation(user_message):
            english_reply = getattr(self, "_reply_in_english", False)
            missing_fields = [field for field in self._last_missing if isinstance(field, dict) and field.get("key")]
            if english_reply:
                missing = [EN_FIELD_LABELS.get(field["key"], field["key"]) for field in missing_fields]
                reply = "The task is still being collected. Complete the required fields before publishing."
                if missing:
                    reply += " Still required: " + ", ".join(missing) + "."
            else:
                missing = [field.get("label") or FIELD_LABELS.get(field["key"], field["key"]) for field in missing_fields]
                reply = "当前任务仍在收集参数，请补齐必填信息后再确认发布。"
                if missing:
                    reply += "发布前还要填写" + "、".join(missing) + "。"
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply

        # ── 独立意图路由分流阶段 ──
        expected_slots = [m["key"] for m in self._last_missing if isinstance(m, dict) and "key" in m]
        expected_slot_options = [
            {
                "key": item.get("key"),
                "label": item.get("label"),
                "type": item.get("type"),
                "allowed_values": copy.deepcopy(item.get("allowed_values") or []),
                "alias_mappings": copy.deepcopy(item.get("alias_mappings") or {}),
            }
            for item in self._last_missing
            if isinstance(item, dict) and item.get("key")
        ]
        # ════════════════════════════════════════════════════════════════
        # 修复3的关键：路由切换 dialogue_mode 之前快照保存原始 mode
        #   否则 L1207-1212 _switch_dialogue_mode(route.dialogue_mode)
        #   会把原本的 task_collection 先覆盖成 knowledge_qa，
        #   后续 _already_in_task 检测（用 self.dialogue_mode）永远 False。
        route_text = urgency.text if urgency.scoped and not urgency.read_only else user_message
        form_task = None
        form = IntakeEvidence()
        if (old_phase not in {"done", "rejected"} and not chosen and not execution_control_requested
                and not urgency.change and not urgency.conflict and pending_urgency is None):
            form = inspect_form(original_turn, self.kb)
            if form.task and not strict_scope and not urgency.read_only and original_turn == route_text:
                if has_draft and form.task != self.task_state.get("task_type"):
                    return self._record_urgency_reply(
                        user_message, "当前草稿已保留。要切换任务请明确说明，或在新会话中创建另一项任务。",
                    )
                if not has_draft and old_phase == "collecting":
                    form_task = form.task
        previous_reply = (
            self.conversation_history[-1]["content"] if self.conversation_history
            and self.conversation_history[-1].get("role") == "assistant" else ""
        )
        menu_rows = device_authorization.menu_rows(previous_reply, explicit=True)
        if draft_key and not execution_control_requested and not urgency.read_only and (
                device_authorization.ordinal_choice(route_text) or device_authorization.acceptance(route_text)
                or any(unit.casefold() == route_text.strip().casefold() for unit in menu_rows)):
            try:
                options = compatible_units(self.kb, draft_key, self.task_state)
            except (RobotSelectionDataError, OSError):
                return self._record_urgency_reply(user_message, "暂时无法核对设备候选，请稍后重新查询并重新选择。")
            chosen_unit, issue = device_authorization.menu_choice(route_text, previous_reply, options)
            if issue:
                decision_trace.hold("device_recommendation")
                return self._record_urgency_reply(user_message, issue)
            if chosen_unit:
                user_message = route_text = "指定机器人编号 " + chosen_unit
        device = device_intent(route_text, self.kb)
        deferred = device.hold or self._user_deferred_robot_unit(route_text)
        named = mentioned_tasks(route_text, self.kb.get_task_type_map())
        target = next(iter(named)) if len(named) == 1 else None
        target_key = named.get(target) if target else draft_key
        catalog = self.kb.assets.get("payload_catalog", {})
        tools = payload_editor.parse_request(route_text, catalog)
        if (draft_key and not tools.edits and not tools.read and self.conversation_history
                and self.conversation_history[-1].get("role") == "assistant"
                and not self.conversation_history[-1].get("knowledge_read")
                and payload_editor.is_selection_prompt(self.conversation_history[-1].get("content"))):
            fields = self.builder.get_required(draft_key, self.mode, self.task_state)
            field = next((f for f in fields if f["key"] == "payload"), None)
            tools = payload_editor.selection_reply(
                route_text, self.conversation_history[-1].get("content", ""), field, catalog,
            )
        tool_slot = self.slot_store.slots.get("payload")
        pending_tools = tool_slot is not None and tool_slot.status == "conflict"
        saved_tools = list(tool_slot.value) if (
            tool_slot and tool_slot.status in ("valid", "conflict") and isinstance(tool_slot.value, list)
        ) else []
        if (draft_key and not pending_tools and not execution_control_requested
                and self.phase not in {"done", "rejected"} and payload_editor.requests_selector(original_turn)):
            decision_trace.hold("tools_read")
            fields = self.builder.get_required(draft_key, self.mode, self.task_state)
            field = next((f for f in fields if f["key"] == "payload"), None)
            if not field or not field.get("allowed_values"):
                return self._record_urgency_reply(user_message, "请先指定适用的机器人型号或机号，再选择携带工具。")
            return self._record_urgency_reply(
                user_message, "当前携带工具：" + payload_editor.describe(saved_tools) + "。" + payload_editor.SELECTOR_PROMPT,
            )
        resolution = payload_editor.conflict_action(original_turn) if has_draft else None
        if resolution and not execution_control_requested and self.phase not in {"done", "rejected"}:
            if not pending_tools:
                return self._record_urgency_reply(user_message, "当前没有待确认的工具修改。当前携带工具：" +
                                                  payload_editor.describe(saved_tools) + "。")
            try:
                tools = payload_editor.conflict_request(resolution, tool_slot)
            except payload_editor.InvalidEdit as exc:
                return self._record_urgency_reply(user_message, str(exc) + "。本轮未修改草稿。")
        else:
            resolution = None
        if (pending_tools and not resolution and not execution_control_requested
                and payload_editor.mentions_unresolved_change(original_turn)):
            return self._record_urgency_reply(user_message, "请明确要确认还是取消哪项修改。本轮未修改草稿。")
        tool_result = None
        selection = None
        depth_answers = depth_answer_segments(route_text, self.conversation_history) if draft_key else frozenset()
        route_edit = RouteEdit()
        schema = {f["key"]: f for f in self.builder.get_schema(target_key, self.mode)} if target_key else {}
        if (not execution_control_requested and old_phase not in {"done", "rejected"}
                and set(ROUTE_KEYS).issubset(schema)):
            route_edit = inspect_route(route_text, self.task_state)
        tools_only = not (
            target or device.has_selection or urgency.change or depth_answers or route_edit.points
            or times.ELAPSED_OFFSET.search(route_text)
            or re.search(r"水深|开始时间|结束时间|更换机器人|换机|指定机器人|改用|切换设备", route_text)
        )
        if (tools.read in ("query", "keep") and not tools.edits and tools_only
                and not execution_control_requested and (not has_draft or self.phase not in {"done", "rejected"})):
            if (tools.read == "query" or original_turn.rstrip().endswith(("？", "?"))) and re.search(
                r"固有|自带|已(?:经)?搭载|原装|选装|增配|可扩展|支持", original_turn
            ) and not re.search(
                r"同步时间|更新时间|数据来源|额定|最大作业", original_turn
            ) and not self.kb._find_environment_entity_targets(original_turn)[1]:
                named_robot = None
                _alias, _targets = self.kb._find_query_entity_targets(original_turn)
                if _alias:
                    named_robot = self.kb._find_rov(_alias) or device_authorization.exact_variant(_alias, self.kb)
                    if not named_robot:
                        _u = self.kb.resolve_robot_unit(_alias)
                        if _u and isinstance(_u.get("robot"), dict):
                            named_robot = _u["robot"]
                if not named_robot and len(_targets) == 1:
                    _t = _targets[0]
                    if _t.startswith("unit:"):
                        _u = self.kb.resolve_robot_unit(_t.split(":", 1)[1])
                        if _u and isinstance(_u.get("robot"), dict):
                            named_robot = _u["robot"]
                    elif _t.startswith("variant:"):
                        _vid = _t.split(":", 1)[1]
                        named_robot = next((r for r in self.kb.get_all_rovs() if r.get("variant_id") == _vid), None)
                if named_robot is not None:
                    if has_draft:
                        decision_trace.hold("tools_read")
                    else:
                        decision_trace.direct_read()
                    eq_type = self.task_state.get("equipment_type") if has_draft else None
                    robot_tools = saved_tools if (eq_type and named_robot.get("full_name") == str(eq_type)) else []
                    return self._record_urgency_reply(
                        user_message,
                        payload_editor.format_onboard_summary(
                            named_robot,
                            robot_tools,
                            catalog=(self.kb.assets or {}).get("payload_catalog"),
                        ),
                    )
        if (has_draft and tools.read and not tools.edits and tools_only
                and not execution_control_requested and self.phase not in {"done", "rejected"}):
            decision_trace.hold("tools_read")
            if tools.read == "query" or (tools.read == "keep" and original_turn.rstrip().endswith(("？", "?"))):
                eq_type = self.task_state.get("equipment_type")
                if eq_type and re.search(r"固有|自带|已(?:经)?搭载|原装|选装|增配|可扩展|支持", original_turn):
                    robot = self.kb.get_rov(str(eq_type))
                    if robot:
                        return self._record_urgency_reply(
                            user_message,
                            payload_editor.format_onboard_summary(
                                robot,
                                saved_tools,
                                catalog=(self.kb.assets or {}).get("payload_catalog"),
                            ),
                        )
                request = read_routing.payload_question(self, original_turn)
                if request:
                    read_context.preserve_pending_for_read(self)
                    return read_routing.answer(self, original_turn, request_id, request)
            reply = "当前携带工具：" + payload_editor.describe(saved_tools) + "。"
            if tools.read == "recommend":
                options = self.builder.get_required(draft_key, self.mode, self.task_state)
                field = next((f for f in options if f["key"] == "payload"), {})
                reply += "可供选择的工具：" + payload_editor.describe(field.get("allowed_values")) + "。请明确选择，未修改清单。"
            elif tools.read == "hold":
                reply += "工具可稍后选择，清单未修改。"
            elif tools.read == "keep":
                reply += "清单未修改。"
            return self._record_urgency_reply(user_message, reply)
        tool_order = bool(tools.edits and (draft_key or target) and not execution_control_requested)
        device_order = device_instruction(
            route_text, device, target=target, draft_key=draft_key, deferred=deferred,
        )
        reference_only = device_reference_only(route_text, device)
        mismatch = ""
        if (device_order and target_key and not execution_control_requested
                and old_phase not in {"done", "rejected"} and not urgency.read_only
                and not reference_only):
            mismatch = selection_mismatch(self.kb, target_key, device)
            if not mismatch and has_draft and device.models and len(device.models) == 1 and not device.unit:
                variant = device_authorization.exact_variant(device.models[0], self.kb)
                depth = self.task_state.get("water_depth")
                limit = variant.get("hard_params", {}).get("max_depth_m") if variant else None
                if (isinstance(depth, (float, int)) and isinstance(limit, (float, int)) and depth > limit
                        and not re.search(r"水深|深度", route_text)):
                    choices = [v["full_name"] for _, _, v in self.kb.worksheet_variants(target_key, {"water_depth": depth})]
                    mismatch = (f"本单水深为 {depth:g} 米，{variant['full_name']} 的最大作业水深为 {limit:g} 米，无法选入。"
                                + ("可选型号：" + "、".join(choices) + "。" if choices else "暂无匹配型号。"))
        incompatible = bool(mismatch)
        if incompatible and (has_draft or device.unit or device.models):
            decision_trace.hold("device_incompatible")
            self._pending_urgency = pending_urgency
            return self._record_urgency_reply(user_message, mismatch)
        if device.conflict and not execution_control_requested and not urgency.read_only:
            decision_trace.hold("device_conflict")
            return self._record_urgency_reply(user_message, "机号选择存在冲突，请确认需要使用哪一台。")
        if device.recommend and has_draft and not device.unit and not execution_control_requested:
            decision_trace.hold("device_recommendation")
            return self._record_urgency_reply(user_message, self._device_menu(draft_key))
        automatic_unit = None
        if device.authorize and draft_key:
            decision_trace.hold("device_recommendation")
            options = compatible_units(self.kb, draft_key, self.task_state)
            if len(options) != 1:
                return self._record_urgency_reply(user_message, "当前无法唯一确定可用设备，请明确指定机号。")
            # Resolve delegation to exactly one eligible ID before parsing a
            # numeric choice. Preserve the actual user message in process().
            automatic_unit = options[0]
            user_message = route_text = "指定机器人编号 " + automatic_unit
            device = device_intent(route_text, self.kb)
            reference_only = device_reference_only(route_text, device)
        route = self.intent_router.route(
            user_message=route_text,
            conversation_history=task_history(self.conversation_history),
            task_state=self.task_state,
            phase=self.phase,
            expected_slots=expected_slots,
            expected_slot_options=expected_slot_options,
        )

        decision_trace.routed(route)
        plan = route.interaction_plan
        if (answer := standalone_read_answer(self.kb, route_text)) or (
            not draft_key
            and not re.search(r"创建|新建|改用|改为|改成|指定|使用|选择", route_text)
            and (answer := robot_recommendation_answer(self.kb, route_text, draft_key))
        ):
            decision_trace.direct_read()
            self._pending_urgency = pending_urgency
            self._switch_dialogue_mode("knowledge_qa", source="catalogue", reason="standalone_read")
            self._record_urgency_reply(user_message, answer)
            self._tag_knowledge_pair()
            return answer
        if (route_edit.reference and not route_edit.deferred) or route_edit.issue:
            decision_trace.hold("coordinate_reference" if route_edit.reference else "coordinate_invalid")
            self._pending_urgency = pending_urgency
            if not route_edit.issue and plan and plan.operation == "READ" and has_business_question(route_text):
                return self._handle_non_task_route(route_text, route, request_id)
            reply = self._record_urgency_reply(user_message, route_edit.issue or "本轮未修改起止坐标。")
            if route_edit.unassigned_point:
                self.conversation_history[-1]["route_point_choice"] = dict(
                    worksheet_options.binding(self), point=route_edit.unassigned_point,
                )
            return reply
        if form.question or form.hold:
            decision_trace.hold("form_reference")
            self._pending_urgency = pending_urgency
            self._switch_dialogue_mode("knowledge_qa", source="intake_evidence", reason="read_only_form")
            answer = form_query_reply(form, original_turn, self.kb, self.builder)
            if answer:
                return self._record_urgency_reply(user_message, answer)
            if plan and plan.operation == "READ":
                return self._handle_non_task_route(route_text, route, request_id)
            return self._record_urgency_reply(
                user_message, "未创建或修改任务。若要咨询，请说明需要核对的内容。",
            )
        if reference_only and not execution_control_requested:
            decision_trace.hold("device_reference")
            self._pending_urgency = pending_urgency
            if device_change_declined(route_text):
                return self._record_urgency_reply(user_message, "好的，本轮未修改设备和草稿。")
            # An explicit pause is already a complete instruction. A READ
            # prediction must not turn it into an unrelated knowledge query.
            if (re.search(r"(?:先别改|先不改|暂缓修改|等我确认再改)[。！!\s]*$", route_text)
                    and not re.search(r"查询|只查|请问|能否|是否|[？?]", route_text)):
                return self._record_urgency_reply(
                    user_message, "好的，本轮未修改草稿。等您确认后再调整设备。",
                )
            if plan and plan.operation == "READ":
                return self._handle_non_task_route(route_text, route, request_id)
            return self._record_urgency_reply(
                user_message, "本轮未修改草稿。如需选择设备，请明确指定型号或机号。",
            )
        pending_answer = pending_urgency is not None and answers_task_question(route_text, named)
        decision = decide_parameters(
            route_text, schema, self.kb,
            depth_answers=depth_answers,
            active=bool(draft_key and draft_key == target_key),
            whole=not strict_scope and original_turn == route_text,
            form_task=form_task, route_edit=route_edit, device_order=device_order, tool_order=tool_order,
            context_write=bool(chosen or switch_to or urgency.change is not None or urgency.conflict or pending_answer),
            protected=execution_control_requested or urgency.read_only or old_phase in {"done", "rejected"},
        )
        if route_edit.deferred and not decision.fields:
            decision_trace.hold("coordinate_reference")
            self._pending_urgency = pending_urgency
            return self._record_urgency_reply(user_message, "本轮未修改起止坐标。")
        area = {}
        if ({"oilfield_name", "oilfield_coordinates"} <= schema.keys() and original_turn == route_text
                and not (execution_control_requested or urgency.read_only or strict_scope or decision.hold)
                and old_phase not in {"done", "rejected"} and (not draft_key or target_key == draft_key)):
            area = self.oilfield_linker.explicit_area(route_text, target)
            if not area and not draft_key:
                area = self.oilfield_linker.extract_creation_oilfield(route_text)
            if not area and draft_key:
                area = self.oilfield_linker.site_point(route_text, self.task_state.get("oilfield_name"))
            if not area and draft_key:
                from .oilfield_linker import requests_default_coordinates
                _folded_route = route_text.casefold()
                _mentions_catalog_site = any(
                    term and term.casefold() in _folded_route
                    for entity in self.oilfield_linker.entities
                    for term in (entity.get("name"), *(entity.get("aliases") or []))
                )
                if (
                    requests_default_coordinates(route_text)
                    and not _mentions_catalog_site
                    and not re.search(r"改到|改为|改成|换到|换成|切换", route_text)
                    and not re.search(r"[+-]?\d+(?:\.\d+)?\s*[,，]\s*[+-]?\d+(?:\.\d+)?|北纬|南纬|东经|西经", route_text)
                    and not re.search(r"[？?]|如果|假设|假如|是多少|是什么|为什么|怎么", route_text)
                ):
                    _entity_id = self.task_state.get("oilfield_entity_id")
                    if _entity_id:
                        try:
                            _ctx_res = self.oilfield_linker.evaluate_context(entity_id=str(_entity_id))
                            _site_name = self.task_state.get("oilfield_name") or (
                                self.oilfield_linker.entities_by_id.get(str(_entity_id)) or {}
                            ).get("name")
                            if _ctx_res and _ctx_res.default_coordinates and _site_name:
                                area = {"oilfield_name": _site_name}
                        except Exception:
                            pass
                    elif not (decision.fields or device.has_selection or tools.edits or route_edit.points):
                        decision_trace.hold("coordinate_reference")
                        self._pending_urgency = pending_urgency
                        _site_name = self.task_state.get("oilfield_name")
                        _msg = (
                            f"当前区域「{_site_name}」为自定义区域，系统目录中没有预设默认坐标，请直接提供具体的经纬度坐标。"
                            if _site_name else
                            "当前尚未选定目录油田，无法获取默认坐标，请先指定油田名称或直接提供经纬度坐标。"
                        )
                        return self._record_urgency_reply(user_message, _msg)
            if area and draft_key:
                decision = replace(decision, write=True, strict=True, fields=frozenset(area))
        if decision.hold:
            decision_trace.hold("hold")
            self._pending_urgency = pending_urgency
            if plan and plan.operation == "READ" and (
                has_business_question(route_text) or re.match(r"只查|只咨询|请问|查询|查看", route_text)
            ):
                return self._handle_non_task_route(route_text, route, request_id)
            return self._record_urgency_reply(user_message, "本轮未修改草稿。请确认后再指定要更新的参数。")
        if resolution:
            decision = replace(decision, write=True, strict=True, fields=frozenset({"payload"}))
        if (decision.depth_limit and decision.depth_limit.status == "ambiguous"
                and (not plan or plan.operation != "WRITE")):
            # A misclassified draft edit still needs a durable review. Never
            # widen an existing WRITE projection to the rest of the message.
            decision = replace(decision, write=True, strict=True)
        force_write = decision.write
        if not force_write and not strict_scope and not execution_control_requested:
            pure_read = read_routing.planned(self, original_turn, route)
            if pure_read:
                read_context.preserve_pending_for_read(self)
                return read_routing.answer(self, original_turn, request_id, pure_read)
        if force_write:
            decision_trace.write(decision.fields, form=form_task, device=device_order, tools=tool_order)
        projection = project_draft_route(
            route_text, route, decision, has_draft=has_draft, strict=strict_scope, off_topic=draft_turn.off_topic,
        )
        route = projection.route
        strict_scope = projection.strict
        plan = route.interaction_plan
        request_scope = plan.request_scope if plan else None
        if not has_draft and projection.needs_draft:
            edit_ids = projection.edit_ids
            followup_plan = projection.followup
            written_text = select_turn_segments(route_text, edit_ids) if edit_ids else route_text
            named_tasks = mentioned_tasks(written_text, self.kb.get_task_type_map())
            name = next(iter(named_tasks)) if len(named_tasks) == 1 else None
            if self._reply_in_english:
                reply = "There is no current draft to update. Would you like to create one?"
            elif name:
                reply = f"当前没有可修改的{name}草稿。要创建这张草稿吗？"
            else:
                reply = "当前没有可修改的草稿。你想为哪项任务创建草稿？"
            if followup_plan:
                followup_route = followup_plan.to_intent_route_result()
                read_text = self._read_projection(route_text, followup_route)
                followup = self._answer_projected_read(read_text, followup_route, request_id) if read_text else ""
            else:
                followup = self._answer_followup_read(route_text, plan, request_id)
            return self._record_urgency_reply(user_message, f"{reply}\n\n{followup}" if followup else reply)
        if (
            plan and plan.operation == "READ" and self._read_projection(route_text, route)
            and urgency.change is None and not urgency.conflict
        ):
            self._pending_urgency = pending_urgency
            self._switch_dialogue_mode("knowledge_qa", source=route.source, reason=route.reason)
            return self._handle_non_task_route(route_text, route, request_id)
        if request_scope in {"off_topic", "reported"}:
            self._pending_urgency = pending_urgency
            return self._reply_outside_draft(user_message, off_topic=request_scope == "off_topic")

        if not force_write and plan and plan.operation in {"WRITE", "CONTROL"} and (
            request_scope in {"mixed", "mixed_off_topic"} or plan.write_segments
        ):
            if plan.write_segments:
                actionable = write_projection(route_text, plan.write_segments)
            else:
                actionable = evidence_text(route_text, plan.draft_evidence)
            if not actionable:
                self._pending_urgency = pending_urgency
                followup = self._answer_followup_read(route_text, plan, request_id)
                reply = self._reply_outside_draft(user_message, unclear=True)
                return f"{reply}\n\n{followup}" if followup else reply
            user_message = actionable
            # The model's field projection cannot erase a conflicting or explicit
            # urgency instruction established by the scoped user turn.
            if urgency.change is None and not urgency.conflict and not urgency.read_only:
                urgency = analyze_urgency(actionable)
            strict_scope = True

        plan = route.interaction_plan
        change = resolve_urgency_change(urgency, plan)
        urgency_mode = change.mode if change is not None else None
        urgency_target = change.evidence if change is not None else urgency.text
        new_task_requested = requests_new_task(urgency_target)
        current_task_requested = refers_to_current_task(urgency_target)
        named_tasks = {}
        if urgency_mode is not None or pending_urgency is not None:
            task_types = self.kb.get_task_type_map()
            named_tasks = mentioned_tasks(urgency_target, task_types)
            if not named_tasks and (not current_task_requested or not draft_key):
                named_tasks = mentioned_tasks(urgency.text, task_types)
        if pending_urgency is not None and not draft_key and not urgency.related and answers_task_question(
            urgency.text, named_tasks,
        ):
            urgency_mode = pending_urgency

        draft_name = self.task_state.get("task_type")
        other_task = bool(draft_key and named_tasks and (
            draft_key not in named_tasks.values() or (draft_name and draft_name not in named_tasks)
        ))
        if urgency.conflict:
            reply = (
                "Should this task be urgent or stay in normal mode?"
                if self._reply_in_english else "请明确这项任务要加急，还是按普通模式处理？"
            )
            return self._record_urgency_reply(user_message, reply)
        ambiguous_target = len(named_tasks) > 1 or other_task or (new_task_requested and current_task_requested)
        if urgency_mode is not None and ambiguous_target:
            reply = (
                "Which task do you want to update?"
                if self._reply_in_english else "请明确要调整哪项任务，是当前草稿还是另建任务？"
            )
            return self._record_urgency_reply(user_message, reply)
        if urgency_mode is not None and execution_control_requested:
            reply = (
                "Do you want to change the draft's urgency or control an executing task?"
                if self._reply_in_english else "请明确要调整草稿紧急度，还是下达执行控制指令？"
            )
            return self._record_urgency_reply(user_message, reply)
        explicit_collection = re.search(r"(?:先|开始)?收集.{0,24}(?:资料|参数|信息)", urgency.text)
        if urgency_mode is not None and not draft_key and (
            not named_tasks or (current_task_requested and not explicit_collection)
        ):
            self._pending_urgency = urgency_mode
            reply = "Which task do you want to prepare?" if self._reply_in_english else "请告诉我需要处理哪项任务？"
            return self._record_urgency_reply(user_message, reply)
        if urgency_mode is not None and draft_key and new_task_requested:
            reply = (
                "The current draft is preserved. Open a new conversation for the separate task."
                if self._reply_in_english else "当前草稿已保留。请在新会话中创建这项独立任务。"
            )
            return self._record_urgency_reply(user_message, reply)

        ordinary_draft_task = form_task
        if (
            not form_task and not draft_key and old_phase == "collecting" and urgency_mode is None
            and not urgency.read_only and not current_task_requested
            and route.dialogue_mode != "emergency_intervention" and not requests_execution_control(urgency.text)
        ):
            ordinary_draft_task = explicit_draft_task(urgency.text, self.kb.get_all_task_type_values())

        if urgency.read_only and (
            route.interaction_type != "QUERY" or route.dialogue_mode == "emergency_intervention"
        ):
            route = IntentRouteResult("QUERY", 1.0, "reported_or_read_only_urgency",
                                      query_intent="KNOWLEDGE_QA", dialogue_mode="knowledge_qa")
        elif urgency_mode is not None and route.interaction_type != "WRITE":
            decision_trace.write((), reason="urgency")
            route = IntentRouteResult("WRITE", 1.0, "explicit_task_urgency")
        elif ordinary_draft_task and route.interaction_type != "WRITE":
            decision_trace.write((), reason="draft_collection")
            route = IntentRouteResult("WRITE", 1.0, "explicit_draft_collection")
        if urgency.scoped and not urgency.read_only:
            user_message = urgency.text
        working_mode = self.mode if urgency_mode is None else ("emergency" if urgency_mode else "normal")

        self._switch_dialogue_mode(
            route.dialogue_mode,
            source=route.source,
            confidence=route.confidence,
            reason=route.reason,
        )

        if urgency.read_only:
            decision_trace.hold("urgency_read")
            return self._handle_non_task_route(user_message, route, request_id)

        plan = route.interaction_plan
        is_ignore_warning_cmd = self._is_ignore_warning(user_message)
        english_question = getattr(self, "_reply_in_english", False) and bool(re.search(r"[?？]", user_message))
        has_acknowledge_action = bool(
            urgency_mode is None and (
                (plan and plan.warning_action == "acknowledge" and not english_question)
                or (self.phase == "blocked_soft" and is_ignore_warning_cmd)
            )
        )

        if has_acknowledge_action:
            if self.phase == "blocked_hard":
                return self._reject_hard_constraint_bypass(user_message)
            # warning_action 是 WRITE 中的次级副作用，不能在字段抽取前抢占整轮。
            # 真实模型可能把“补充参数后继续”同时误标成 acknowledge；执行器必须
            # 先尝试提取并校验字段，只有没有任何任务候选时才执行警告确认。

        pending_reply = self._resolve_pending_oilfield_confirmation(
            user_message,
            request_id=request_id,
            pending_action=plan.pending_action if plan and urgency_mode is None else None,
            subject_text=plan.subject_text if plan and urgency_mode is None else None,
        )
        if pending_reply is not None:
            self._switch_dialogue_mode(
                "task_collection",
                source="interaction_plan",
                reason="结构化待确认油田消解",
            )
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": pending_reply})
            return pending_reply

        if route.dialogue_mode == "emergency_intervention":
            return self._handle_emergency_intervention(user_message, route, request_id)

        if route.interaction_type == "QUERY":
            return self._handle_non_task_route(user_message, route, request_id)

        if self.phase == "done":
            is_new_task = any(kw in user_message for kw in ["重新", "新任务", "创建", "新建", "重置"]) or any(user_message.startswith(kw) for kw in ["安排", "派", "我想做", "开始做"])
            if not is_new_task:
                self._switch_dialogue_mode("task_collection", source="user_input", reason="已发布任务尝试修改")
                intent_id = self.task_state.get("intent_id") or (self._last_built_json.get("intent_id") if isinstance(self._last_built_json, dict) else None)
                intent_detail = f"（任务ID: {intent_id}）" if intent_id else ""
                reply = f"当前任务已正式确认发布{intent_detail}并归档，无法就地修改参数。如需调整，请点击“重新开始”创建新任务，或提交工单变更申请。"
                self.conversation_history.append({"role": "user", "content": user_message})
                self.conversation_history.append({"role": "assistant", "content": reply})
                return reply

        compound_request = analyze_task_request(
            user_message,
            self.kb.get_all_task_type_values(),
        )
        if compound_request.should_block:
            reply = compound_request.build_reply()
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply

        # 3. Parameter Extraction & Processing Pipeline (Atomic Transaction with Optimistic Lock)
        task_patch_v2_active = is_task_patch_v2_enabled()
        norm_v2_active = is_normalization_contract_v2_enabled()
        validate_normalization_runtime_flags(task_patch_v2_active, norm_v2_active)

        self._turn_evidence = assignment_keys(user_message)
        new_slots, _previous_unresolved, expected_version = self.slot_store.snapshot()
        # Keep an explicitly requested new draft for an unregistered unit,
        # but never substitute another robot or commit a linked tool change.
        unknown_unit = device.unknown and not has_draft and not tools.edits and not device.models
        defer_robot_unit = deferred or incompatible or device.recommend or unknown_unit
        self._prepare_unit_selection(new_slots, deferred=defer_robot_unit, selecting=device.has_selection)
        # unresolved is turn-scoped diagnostic state.  Old parse/normalization
        # failures must not be carried into unrelated later turns; durable
        # per-field problems live on Slot.status/validation_error instead.
        # A pending operation window is part of the versioned snapshot, unlike ordinary diagnostics.
        previous_fields = evidence.pending(_previous_unresolved)
        field_review, verified_fields, input_errors = [], {}, {}
        previous_window = times.review(_previous_unresolved)
        new_unresolved = [previous_window] if previous_window else []
        new_unresolved.extend(evidence.reviews(previous_fields, (), {}, new_slots))
        time_decision = None

        task_type_key = valid_task_key(new_slots)
        had_task_type_key_at_turn_start = task_type_key is not None
        current_state = self.slot_store.get_task_state()
        state_before_turn = dict(current_state)
        if pending_tools and tools.edits:
            state_before_turn["payload"] = saved_tools

        if task_type_key:
            schema = self.builder.get_schema(task_type_key, working_mode)
            for f in schema:
                k = f.get("key")
                if k and k not in new_slots:
                    new_slots[k] = Slot(slot_name=k, value_type=f.get("type", "string"), status="missing")

        merged_updates = {}
        merged_updates_meta = {}
        payload_mutation_failed = False
        mutation_failure_result = None
        list_mutations = []

        extraction_res = {}
        proposed_pending_rov = list(self._pending_rov_candidates)
        turn_unresolved: list = []

        def record_unresolved(result: dict) -> None:
            for item in result.get("unresolved", []):
                if item not in turn_unresolved:
                    turn_unresolved.append(item)
                if item not in new_unresolved:
                    new_unresolved.append(item)

        def reply_write_without_candidates() -> str:
            """No usable proposal. Never ask a responder to invent a result."""
            if has_acknowledge_action:
                self._switch_dialogue_mode(
                    "task_collection",
                    source="interaction_plan",
                    reason="无任务候选时执行结构化软警告确认",
                )
                if self.phase == "blocked_soft":
                    return self._handle_soft_warning_confirmation(
                        user_message,
                        request_id,
                    )
                reply = (
                    "当前没有等待确认的软警告，未执行忽略操作。"
                    "任务状态和已填写参数均未改变。"
                )
                self.conversation_history.append({"role": "user", "content": user_message})
                self.conversation_history.append({"role": "assistant", "content": reply})
                return reply

            unresolved = list(turn_unresolved)
            if decision.depth_limit and decision.depth_limit.status == "hold" and not unresolved:
                return self._record_urgency_reply(user_message, "好的，本轮未修改水深。")
            literal = explicit_depth_metres(user_message) if task_type_key is None else None
            if literal:
                self.pending_fields = {"water_depth": literal}
                self._decision_revision += 1
                unresolved = [f"已识别水深{literal}，尚未写入。请单独回复具体任务类型"]
            if not unresolved:
                unresolved.append(
                    ("Please specify the field and its value" if task_type_key else "Please specify the task type")
                    if self._reply_in_english else
                    ("请说明要修改的参数和具体值" if task_type_key else "请说明要创建的任务类型")
                )

            missing = []
            if task_type_key:
                required = self.builder.get_required(
                    task_type_key, self.mode, self.slot_store.get_task_state(),
                )
                missing = self.slot_store.get_missing_slots(required)
            reply = self._receipt_reply(request_id, state_before_turn, {}, unresolved, missing)
            if task_type_key is None:
                supported = self.kb.get_all_task_type_values()
                if (
                    supported
                    and "当前支持的任务类型" not in reply
                    and not any(st in reply for st in supported)
                ):
                    reply += " 当前支持的任务类型：" + "、".join(supported) + "。"
            self.conversation_history.append({"role": "user", "content": user_message})
            self.conversation_history.append({"role": "assistant", "content": reply})
            return reply

        if (device_order or tool_order) and not draft_key and target:
            ordinary_draft_task = target
        known_task_name = chosen or form_task
        if urgency_mode is not None and len(named_tasks) == 1:
            known_task_name = next(iter(named_tasks))
        if not task_type_key and known_task_name:
            known_task_key = self.kb.get_task_type_map()[known_task_name]
            self._apply_updates_in_transaction(
                {"task_type_key": known_task_key, "task_type": known_task_name}, new_slots,
            )
            task_type_key = new_slots["task_type_key"].value
            merged_updates.update(task_type_key=task_type_key, task_type=known_task_name)

        if task_type_key is None:
            # Stage 1: Extract task type
            extraction_res = self.extractor.extract_updates(
                user_message, current_state,
                internal_notes=new_unresolved,
                task_type_key=None,
                task_type_map=self.kb.get_task_type_map(),
                required=None,
                conversation_history=task_history(self.conversation_history),
                allow_empty_for_side_effect=has_acknowledge_action,
                restrict_to_message=strict_scope,
            )

            extraction_res = self._scope_extraction_candidates(
                extraction_res, user_message, urgency.scoped or change is not None,
                strict_scope=strict_scope,
            )
            # Enforce the same boundary even for alternate extractors. Only
            # selectors may seed the transaction or the next model's context.
            candidates = [
                c for c in extraction_res.get("slot_candidates") or []
                if isinstance(c, dict) and isinstance(c.get("canonical_key"), str)
                and c["canonical_key"] in TASK_SELECTION_FIELDS
            ]
            extraction_res = {
                "slot_candidates": candidates,
                "unresolved": extraction_res.get("unresolved", []),
                "list_mutations": [],
            }
            selectors, selector_error = self._task_selector_updates_from_extraction(extraction_res)
            if not selector_error:
                _, _, _, selector_error = self._resolve_task_type_update_context(selectors, new_slots)
            if selector_error:
                # A conflicting schema cannot own even a pending depth.
                reply = self._receipt_reply(request_id, state_before_turn, {}, [selector_error], [])
                return self._record_urgency_reply(user_message, reply)
            if ordinary_draft_task and not candidates:
                # A direct request names one supported task. Use that catalog
                # type when the extractor cannot supply a structured candidate.
                catalog_key = self.kb.get_task_type_map()[ordinary_draft_task]
                extraction_res = {
                    "slot_candidates": [
                        {
                            "raw_key": field,
                            "canonical_key": field,
                            "raw_value": ordinary_draft_task,
                            "normalized_value": value,
                            "confidence": 1.0,
                            "resolution_method": "canonical_exact",
                        }
                        for field, value in (
                            ("task_type", ordinary_draft_task),
                            ("task_type_key", catalog_key),
                        )
                    ],
                    "unresolved": [], "list_mutations": [],
                }
            if is_task_patch_v2_enabled():
                patch = build_task_patch(extraction_res, allowed_keys=TASK_SELECTION_FIELDS)
                stage1_updates, _, patch_unresolved = task_patch_to_legacy_updates(patch)
                for u in patch_unresolved:
                    if u not in turn_unresolved:
                        turn_unresolved.append(u)
                    if u not in new_unresolved:
                        new_unresolved.append(u)
                if not stage1_updates:
                    if new_unresolved:
                        self.slot_store.commit_transaction(
                            new_slots,
                            new_unresolved,
                            request_id=request_id,
                            expected_version=expected_version,
                        )
                    return reply_write_without_candidates()
                for k, cand_info in stage1_updates.items():
                    merged_updates[k] = cand_info["value"]
                    merged_updates_meta[k] = cand_info
            else:
                if not extraction_res.get("slot_candidates"):
                    record_unresolved(extraction_res)
                    if new_unresolved:
                        self.slot_store.commit_transaction(
                            new_slots,
                            new_unresolved,
                            request_id=request_id,
                            expected_version=expected_version,
                        )
                    return reply_write_without_candidates()

                stage1_updates = {}
                for candidate in extraction_res.get("slot_candidates", []):
                    k = candidate["canonical_key"]
                    v = candidate["normalized_value"]
                    cand_info = {
                        "value": v,
                        "raw_value": candidate.get("raw_value"),
                        "confidence": candidate.get("confidence", 1.0),
                        "source": self._source_for_resolution_method(candidate.get("resolution_method"))
                    }
                    stage1_updates[k] = cand_info
                    merged_updates[k] = v
                    merged_updates_meta[k] = cand_info
                record_unresolved(extraction_res)

            self._apply_updates_in_transaction(stage1_updates, new_slots)

            task_type_key = valid_task_key(new_slots)

        # WRITE 已由 TurnPlanner 结合上下文判定。不要再根据原句关键词决定是否
        # 调用参数抽取，否则自然表达会在模型判断后被第二道语义门静默丢弃。
        should_extract_task_parameters = bool(task_type_key)

        apply_plan: NormalizationApplyPlan | None = None

        if should_extract_task_parameters:
            # Stage 2: Extract task parameters
            current_state = {k: s.value for k, s in new_slots.items() if s.status == "valid" and s.value is not None}
            field_defs = self.builder.get_schema(task_type_key, working_mode)
            required_field_defs = self.builder.get_required(task_type_key, working_mode, current_state)
            if switch_to:
                # The user explicitly picked a catalogue item. There are no
                # other parameters to extract from this choice.
                extraction_res = {
                    "slot_candidates": [
                        {"canonical_key": key, "raw_key": key, "raw_value": switch_to,
                         "normalized_value": value, "confidence": 1.0}
                        for key, value in (
                            ("task_type", switch_to),
                            ("task_type_key", self.kb.get_task_type_map()[switch_to]),
                        )
                    ],
                    "list_mutations": [],
                    "unresolved": [],
                }
            elif (tools.standalone and tools.edits and tools_only
                  and working_mode != "emergency"
                  and "payload" in {f.get("key") for f in required_field_defs}
                  and not any(t in user_message for t in self.kb.get_task_type_map())
                  and not re.search(r"任务|切换|新建|创建|埋设|巡检|采油树", user_message)
                  and not pending_tools and not resolution and not device.has_selection
                  and urgency.change is None and not urgency.conflict and not depth_answers and not route_edit.points
                  and not times.TIME_HINT.search(user_message)
                  and not self.task_state.get("pending_oilfield_name")
                  and not any(isinstance(item, dict) for item in (getattr(self.slot_store, "unresolved", None) or ()))
                  and not task_patch_v2_active):
                # Standalone payload edits are validated deterministically; model payload proposals are discarded by guard_model_edits.
                extraction_res = {"slot_candidates": [], "list_mutations": [], "unresolved": []}
            else:
                extraction_res = self.extractor.extract_updates(
                    user_message, current_state,
                    internal_notes=new_unresolved,
                    task_type_key=task_type_key,
                    task_type_map=self.kb.get_task_type_map(),
                    required=required_field_defs,
                    **({"pending_duration": previous_window["seconds"]} if previous_window and previous_window.get("seconds") else {}),
                    ROV2type=self.kb.ROV2type,
                    conversation_history=task_history(self.conversation_history),
                    allow_empty_for_side_effect=has_acknowledge_action,
                    allow_task_type_transition=not (form_task or decision.fields or decision.depth_limit),
                    restrict_to_message=strict_scope,
                    **({"depth_binding": decision.depth} if decision.depth else {}),
                    **({"depth_limit": decision.depth_limit} if decision.depth_limit else {}),
                    **({"excluded_depths": background_depths(original_turn, draft_turn.text)}
                       if draft_turn.excluded else {}),
                )
            decision.scope_candidates(extraction_res)
            if user_message != route_text:
                route_edit = inspect_route(user_message, self.task_state) if route_edit.points else RouteEdit()
            if set(ROUTE_KEYS).issubset(f["key"] for f in field_defs):
                route_edit.reconcile(extraction_res, user_message)
            if form_task:
                # The task was resolved from the catalog before field extraction.
                extraction_res["slot_candidates"] = [
                    c for c in extraction_res.get("slot_candidates", [])
                    if not isinstance(c, dict) or c.get("canonical_key") not in {"task_type_key", "task_type"}
                ]
            time_decision = extraction_res.get("time_decision")
            field_review = extraction_res.get("field_review", [])
            input_errors = extraction_res.get("input_errors", {})
            verified_fields = extraction_res.get("verified_fields", {})
            date_without_time = False
            if ordinary_draft_task:
                temporal = parse_relative_datetime_detail(user_message)
                date_without_time = temporal.kind == TemporalKind.DATE_ONLY or (
                    temporal.kind == TemporalKind.INVALID and temporal.ir.day_offset is not None
                )
            extraction_res = self._scope_extraction_candidates(
                extraction_res, user_message, urgency.scoped or change is not None,
                strict_scope=strict_scope, date_without_time=date_without_time,
            )
            if task_patch_v2_active:
                # Validate the raw extractor protocol before any semantic or
                # target-schema projection can remove malformed foreign
                # entries.  This is pure and preserves TaskPatch V2's atomic
                # fail-closed boundary for both candidates and mutations.
                build_task_patch(extraction_res, allowed_keys=None)

            (
                extracted_task_type_updates,
                duplicate_task_selector_error,
            ) = self._task_selector_updates_from_extraction(extraction_res)
            extraction_selector_error = next(
                (
                    item
                    for item in extraction_res.get("unresolved", [])
                    if "同轮具体任务类型互相冲突" in str(item)
                ),
                None,
            )
            (
                pending_task_type_key,
                effective_task_type_key,
                task_type_change_locked,
                task_type_preflight_error,
            ) = self._resolve_task_type_update_context(
                extracted_task_type_updates,
                new_slots,
            )
            task_type_preflight_error = (
                duplicate_task_selector_error
                or extraction_selector_error
                or task_type_preflight_error
            )
            if task_type_preflight_error:
                self._record_task_type_update_error(
                    new_slots,
                    task_type_preflight_error,
                )
                if task_type_preflight_error not in turn_unresolved:
                    turn_unresolved.append(task_type_preflight_error)
                if task_type_preflight_error not in new_unresolved:
                    new_unresolved.append(task_type_preflight_error)
                self.slot_store.commit_transaction(
                    new_slots,
                    new_unresolved,
                    request_id=request_id,
                    expected_version=expected_version,
                )
                return reply_write_without_candidates()

            effective_task_type_key = effective_task_type_key or task_type_key
            transition_state = dict(current_state)
            transition_state_active = False
            if (
                pending_task_type_key
                and pending_task_type_key != task_type_key
                and not task_type_change_locked
            ):
                transition_state_active = True
                transition_state = self._build_task_transition_state(
                    current_state,
                    task_type_key,
                    pending_task_type_key,
                )
                transition_shared_keys = self._task_transition_shared_field_keys(
                    task_type_key,
                    pending_task_type_key,
                )
                (
                    discovery_updates,
                    discovery_touched_keys,
                ) = self._normalize_transition_discovery_candidates(
                    extraction_res,
                    pending_task_type_key,
                    transition_state,
                    transition_shared_keys,
                )
                for touched_key in discovery_touched_keys:
                    transition_state.pop(touched_key, None)
                transition_state.update(discovery_updates)
                target_required = self.builder.get_required(
                    pending_task_type_key,
                    working_mode,
                    transition_state,
                )
                if switch_to:
                    target_extraction = extraction_res
                else:
                    target_extraction = self.extractor.extract_updates(
                        user_message,
                        transition_state,
                        internal_notes=new_unresolved,
                        task_type_key=pending_task_type_key,
                        task_type_map=self.kb.get_task_type_map(),
                        required=target_required,
                        ROV2type=self.kb.ROV2type,
                        conversation_history=task_history(self.conversation_history),
                        allow_empty_for_side_effect=has_acknowledge_action,
                    )
                if task_patch_v2_active:
                    build_task_patch(target_extraction, allowed_keys=None)
                (
                    _target_task_type_updates,
                    duplicate_target_selector_error,
                ) = self._task_selector_updates_from_extraction(
                    target_extraction,
                )
                duplicate_target_selector_error = (
                    duplicate_target_selector_error
                    or next(
                        (
                            item
                            for item in target_extraction.get("unresolved", [])
                            if "同轮具体任务类型互相冲突" in str(item)
                        ),
                        None,
                    )
                )
                if duplicate_target_selector_error:
                    self._record_task_type_update_error(
                        new_slots,
                        duplicate_target_selector_error,
                    )
                    if duplicate_target_selector_error not in turn_unresolved:
                        turn_unresolved.append(duplicate_target_selector_error)
                    if duplicate_target_selector_error not in new_unresolved:
                        new_unresolved.append(duplicate_target_selector_error)
                    self.slot_store.commit_transaction(
                        new_slots,
                        new_unresolved,
                        request_id=request_id,
                        expected_version=expected_version,
                    )
                    return reply_write_without_candidates()
                time_decision = target_extraction.get("time_decision")
                field_review = target_extraction.get("field_review", [])
                input_errors = target_extraction.get("input_errors", {})
                verified_fields = target_extraction.get("verified_fields", {})
                extraction_res = self._merge_task_transition_extractions(
                    extraction_res,
                    target_extraction,
                    transition_shared_keys,
                )
                (
                    final_task_type_updates,
                    duplicate_final_selector_error,
                ) = self._task_selector_updates_from_extraction(extraction_res)
                (
                    _final_pending_task_type_key,
                    final_effective_task_type_key,
                    _final_task_type_change_locked,
                    final_preflight_error,
                ) = self._resolve_task_type_update_context(
                    final_task_type_updates,
                    new_slots,
                )
                final_preflight_error = (
                    duplicate_final_selector_error or final_preflight_error
                )
                if (
                    final_preflight_error
                    or final_effective_task_type_key != pending_task_type_key
                ):
                    error = final_preflight_error or (
                        "目标任务二次抽取结果与首次任务类型不一致，请只指定一个任务类型。"
                    )
                    self._record_task_type_update_error(new_slots, error)
                    if error not in turn_unresolved:
                        turn_unresolved.append(error)
                    if error not in new_unresolved:
                        new_unresolved.append(error)
                    self.slot_store.commit_transaction(
                        new_slots,
                        new_unresolved,
                        request_id=request_id,
                        expected_version=expected_version,
                    )
                    return reply_write_without_candidates()
                effective_task_type_key = final_effective_task_type_key
                (
                    transition_updates,
                    transition_touched_keys,
                ) = self._normalize_transition_discovery_candidates(
                    extraction_res,
                    pending_task_type_key,
                    transition_state,
                    transition_shared_keys,
                )
                for touched_key in transition_touched_keys:
                    transition_state.pop(touched_key, None)
                transition_state.update(transition_updates)

            # Only backend-verified evidence may reach either tool projection
            # or the transaction. Model-provided provenance is not authority.
            if user_message != route_text:
                device = device_intent(user_message, self.kb)
            ordinal = device_authorization.ordinal_choice(user_message)
            if ordinal and not defer_robot_unit:
                for candidate in extraction_res["slot_candidates"]:
                    if candidate.get("canonical_key") in device_authorization.DEVICE_FIELDS:
                        candidate["raw_value"] = ordinal.raw_text
                        candidate.pop("resolution_method", None)
            else:
                device_authorization.discard_device_proposals(extraction_res)
            if not defer_robot_unit and device_authorization.accepts_recommendation(user_message, previous_reply):
                extraction_res = self._scope_confirmed_recommendation(extraction_res, plan, user_message)
            if task_type_change_locked:
                # The rejected task and its dependent choices are one operation.
                # Independent facts still pass through the active task's schema.
                turn_unresolved.append(
                    "The task ID is locked. Task type, robot and tools remain unchanged. Create a new task to switch types."
                    if self._reply_in_english else
                    "当前任务编号处于锁定状态，任务类型、设备和携带工具均未更改。如需切换类型，请新建任务。"
                )
                tools = payload_editor.Request()
                device_authorization.discard_device_proposals(extraction_res)
            elif not (unknown_unit or incompatible or device.recommend):
                issue = apply_device_evidence(device, extraction_res, effective_task_type_key, self.kb)
                if issue:
                    if reason := extraction_res.get("unit_rejection"):
                        self._turn_rejections["equipment_unit_id"] = reason
                    decision_trace.hold("device_invalid")
                    return self._record_urgency_reply(user_message, issue + "本轮未写入草稿。")
            extraction_res = self._scope_visible_ordinal_selections(
                extraction_res,
                user_message,
                self.builder.get_required(effective_task_type_key, working_mode, transition_state),
            )
            if ordinal:
                extraction_res["slot_candidates"] = [
                    c for c in extraction_res["slot_candidates"]
                    if c.get("canonical_key") not in device_authorization.DEVICE_FIELDS
                    or c.get("resolution_method") == "visible_ordinal_selection"
                ]
            field_defs = self.builder.get_schema(effective_task_type_key, working_mode)
            effective_schema_keys = {
                str(field.get("key"))
                for field in field_defs
                if field.get("key")
            }
            # Pre-filter equipment_class candidates compatibility promotion
            raw_candidates = extraction_res.get("slot_candidates", [])
            from .oilfield_linker import requests_default_coordinates
            _wants_default_coords = requests_default_coordinates(user_message) and not re.search(
                r"[+-]?\d+(?:\.\d+)?\s*[,，]\s*[+-]?\d+(?:\.\d+)?|北纬|南纬|东经|西经", user_message
            )
            if _wants_default_coords:
                raw_candidates = [c for c in raw_candidates if not (isinstance(c, dict) and c.get("canonical_key") == "oilfield_coordinates")]
            if area and not task_type_change_locked and (target_key is None or effective_task_type_key == target_key):
                drop_keys = {"oilfield_name", "raw_oilfield_name"}
                if "oilfield_coordinates" in area or _wants_default_coords:
                    drop_keys.add("oilfield_coordinates")
                raw_candidates = [c for c in raw_candidates if c.get("canonical_key") not in drop_keys]
                raw_candidates.extend(dict(canonical_key=k, raw_key=k, raw_value=v, normalized_value=v,
                                           confidence=1.0, resolution_method="rule_parser") for k, v in area.items())
            filtered_candidates = []
            for candidate in raw_candidates:
                if isinstance(candidate, dict) and candidate.get("canonical_key") == "equipment_class":
                    projected = self._project_legacy_equipment_class_candidate(
                        candidate,
                        effective_task_type_key,
                        transition_state,
                    )
                    if projected is not None:
                        filtered_candidates.append(projected)
                    elif device.robot_class and effective_task_type_key:
                        domain = self.kb.get_feasible_robot_selection_domain(effective_task_type_key, transition_state)
                        choices = [f["full_name"] for group in domain["classes"]
                                   if group["class_id"] == device.robot_class for f in group["families"]]
                        if not choices:
                            turn_unresolved.append(class_mismatch_reply(
                                self.kb, effective_task_type_key, device.robot_class, domain,
                            ))
                        elif len(choices) > 1:
                            all_fams = [f["full_name"] for group in domain["classes"] for f in group["families"]]
                            extra = f"（当前任务工作单也支持切换其他系列：{'、'.join(x for x in all_fams if x not in choices)}）" if len(all_fams) > len(choices) else ""
                            turn_unresolved.append("请指定机器人系列或机号，当前类别可选系列有" + "、".join(choices) + extra + "。")
                else:
                    filtered_candidates.append(candidate)

            projected_candidates, filter_unresolved = self.slot_filter.filter_candidates(
                task_type_key=effective_task_type_key,
                effective_schema_keys=effective_schema_keys,
                candidates=filtered_candidates,
                task_type_change_locked=task_type_change_locked,
                pending_task_type_key=pending_task_type_key,
                active_task_type_key=task_type_key,
            )
            extraction_res["slot_candidates"] = projected_candidates
            # A contextual model candidate cannot resolve a pending conflict.
            # Keep the saved value until the new depth is independently verified.
            block_depth = bool(decision.depth_limit) or (
                not transition_state_active and "water_depth" in previous_fields
                and "water_depth" not in verified_fields
            )
            if block_depth:
                # All candidate paths, including alternate extractors, meet
                # here before both legacy and V2 build their update sets.
                extraction_res["slot_candidates"] = [
                    c for c in projected_candidates if c.get("canonical_key") != "water_depth"
                ]
                verified_fields.pop("water_depth", None)
            if filter_unresolved:
                extraction_res.setdefault("unresolved", []).extend(filter_unresolved)

            mention_guidance = self.slot_filter.check_non_template_oilfield_mention(
                task_type_key=effective_task_type_key,
                effective_schema_keys=effective_schema_keys,
                user_message=user_message,
                unresolved_list=extraction_res.get("unresolved", []),
                oilfield_linker=self.oilfield_linker,
            )
            if mention_guidance:
                extraction_res.setdefault("unresolved", []).append(mention_guidance)

            if "payload" in effective_schema_keys:
                # A planner-selected fragment may narrow the request, but must
                # never turn a question or a negation into permission to edit.
                if user_message != route_text and tools.edits and not resolution:
                    scoped = payload_editor.parse_request(user_message, catalog)
                    if scoped.edits != tools.edits:
                        tools = payload_editor.Request()
                payload_editor.guard_model_edits(extraction_res, tools, tools_only=tools_only)

            filtered_mutations = []
            for mutation in extraction_res.get("list_mutations", []):
                # Structural validation belongs to TaskPatch.  Preserve
                # malformed entries here so V2 rejects them atomically instead
                # of downgrading a missing/non-string field into an ordinary
                # foreign-schema unresolved item.
                if (
                    not isinstance(mutation, dict)
                    or not isinstance(mutation.get("field"), str)
                    or not mutation.get("field", "").strip()
                ):
                    filtered_mutations.append(mutation)
                    continue
                mutation_key = mutation["field"].strip()
                if mutation_key in effective_schema_keys:
                    filtered_mutations.append(mutation)
                    continue
                message = (
                    f"列表字段 {mutation_key or '未知字段'} 不属于目标任务 "
                    f"{effective_task_type_key}，未写入。"
                )
                extraction_res.setdefault("unresolved", []).append(message)
            extraction_res["list_mutations"] = filtered_mutations

            # Payload and other dynamically constrained fields must be
            # evaluated against the robot explicitly selected in this same
            # turn.  Project that robot tuple into an isolated sandbox first;
            # never mutate the transaction merely to compute allowed values.
            evaluation_slots, effective_state = (
                self._build_post_update_evaluation_context(
                    new_slots,
                    effective_task_type_key,
                    transition_state,
                    extraction_res,
                    transition_state_active=transition_state_active,
                )
            )
            required_field_defs = self.builder.get_required(
                effective_task_type_key,
                working_mode,
                effective_state,
            )
            payload_field = next((field for field in required_field_defs if field["key"] == "payload"), None)
            projected_change = any(
                effective_state.get(k) != self.task_state.get(k)
                for k in ROBOT_CASCADE_FIELDS
            )
            if pending_tools and projected_change and not tools.edits and not transition_state_active:
                decision_trace.hold("payload_conflict")
                return self._record_urgency_reply(
                    user_message, "携带工具仍有待确认的修改，请先确认或取消工具修改，再更换设备。本轮未修改草稿。",
                )
            prior_tools = [] if transition_state_active else saved_tools
            if "payload" in effective_schema_keys and (
                tools.edits or (projected_change and prior_tools and not extraction_res.get("list_mutations"))
            ):
                try:
                    if payload_field is None:
                        raise payload_editor.InvalidEdit("该任务不支持选配工具")
                    if not task_type_change_locked and device.unit and effective_state.get("equipment_unit_id") != device.unit:
                        raise payload_editor.InvalidEdit("设备编号未确认，请先核对机号")
                    eval_field = dict(payload_field)
                    eval_eq = effective_state.get("equipment_type") or self.task_state.get("equipment_type")
                    eval_robot = self.kb.get_rov(str(eval_eq)) if eval_eq else None
                    if eval_robot:
                        eval_field.setdefault("onboard_payload_groups", eval_robot.get("onboard_payload_groups") or {})
                        eval_field.setdefault("payload_groups", eval_robot.get("payload_groups") or {})
                        eval_field.setdefault("onboard_payloads", eval_robot.get("onboard_payloads") or [])
                        eval_field.setdefault("payload_spec_v2", eval_robot.get("payload_spec_v2") or {})
                        if hasattr(self.kb, "resolve_payload_hierarchy"):
                            eval_field.setdefault(
                                "payload_metadata",
                                self.kb.resolve_payload_hierarchy(eval_robot).get("payload_metadata") or {},
                            )
                    tool_result = payload_editor.evaluate(tools.edits, prior_tools, eval_field, catalog)
                except payload_editor.InvalidEdit as exc:
                    decision_trace.hold("payload_invalid")
                    if projected_change and prior_tools and not tools.edits and payload_field:
                        allowed = set(payload_field.get("allowed_values") or [])
                        conflicts = [item for item in prior_tools if item not in allowed]
                        if conflicts:
                            model = effective_state.get("equipment_type") or "所选设备"
                            return self._record_urgency_reply(user_message, f"已识别你选择的{model}。原清单中的"
                                + "、".join(conflicts) + "不能作为该型号的额外选配。请先移除这些旧选配，再选择设备。设备和工具均未修改。")
                    return self._record_urgency_reply(
                        user_message, f"操作失败：{exc}。设备和工具均未修改。当前携带工具："
                        + payload_editor.describe(saved_tools) + "。",
                    )
                if (not pending_tools and tools.standalone and tools_only and tools.edits and has_draft
                        and not transition_state_active and tool_result == saved_tools
                        and self.phase == "collecting" and not self._reply_in_english):
                    # Different wording of a repeated add must not change the
                    # draft version or stale another tab's review.
                    state = self.slot_store.get_task_state()
                    reply = self._receipt_reply(
                        request_id, state, {"payload": saved_tools}, [], self._last_missing,
                        tool_receipt=payload_editor.receipt(saved_tools, saved_tools),
                    )
                    return self._record_urgency_reply(user_message, reply)
            if payload_field is not None:
                for candidate in extraction_res.get("slot_candidates", []):
                    if candidate.get("canonical_key") == "payload":
                        candidate["normalized_value"] = self.builder.canonicalize_payload_list(
                            candidate.get("normalized_value"), payload_field,
                        )

            if task_patch_v2_active:
                allowed_stage2 = self.extractor._allowed_candidate_keys(
                    effective_task_type_key,
                    field_defs,
                )
                patch = build_task_patch(extraction_res, allowed_keys=allowed_stage2)

                if norm_v2_active:
                    current_state_dict = dict(effective_state)

                    def allowed_resolver(fdef: dict[str, Any], state: dict[str, Any]) -> list[Any] | None:
                        return self.builder._resolve_allowed(
                            fdef,
                            effective_task_type_key,
                            state,
                        )

                    normalized_patch = normalize_task_patch(
                        patch,
                        field_defs,
                        current_state_dict,
                        allowed_resolver,
                        passthrough_keys=NORMALIZATION_RUNTIME_PASSTHROUGH_KEYS,
                    )
                    apply_plan = normalized_task_patch_to_apply_plan(normalized_patch)

                    stage2_updates = {}
                    for succ in apply_plan.successful_updates:
                        stage2_updates[succ.key] = {
                            "value": succ.value,
                            "raw_value": succ.raw_value,
                            "confidence": succ.confidence,
                            "source": succ.source,
                        }
                        merged_updates[succ.key] = succ.value
                        merged_updates_meta[succ.key] = stage2_updates[succ.key]

                    for p in apply_plan.passthrough_slot_updates:
                        stage2_updates[p.key] = {
                            "value": p.candidate_value,
                            "raw_value": p.raw_value,
                            "confidence": p.confidence,
                            "source": p.source,
                        }
                        merged_updates[p.key] = p.candidate_value
                        merged_updates_meta[p.key] = stage2_updates[p.key]

                    for u in apply_plan.unresolved:
                        if u not in turn_unresolved:
                            turn_unresolved.append(u)
                        if u not in new_unresolved:
                            new_unresolved.append(u)

                    list_mutations = [
                        {
                            "op": m.operation,
                            "operation": m.operation,
                            "field": m.field,
                            "items": list(m.items) if m.items else [],
                            "target_items": list(m.target_items) if m.target_items else [],
                            "raw_text": m.raw_text,
                            "confidence": m.confidence,
                            "source": m.source,
                        }
                        for m in apply_plan.list_mutations
                    ]
                else:
                    stage2_updates, list_mutations, patch_unresolved = task_patch_to_legacy_updates(patch)
                    for u in patch_unresolved:
                        if u not in turn_unresolved:
                            turn_unresolved.append(u)
                        if u not in new_unresolved:
                            new_unresolved.append(u)
                    for k, cand_info in stage2_updates.items():
                        merged_updates[k] = cand_info["value"]
                        merged_updates_meta[k] = cand_info
            else:
                record_unresolved(extraction_res)
                stage2_updates = {}
                for candidate in extraction_res.get("slot_candidates", []):
                    k = candidate["canonical_key"]
                    v = candidate["normalized_value"]
                    if k == "equipment_model":
                        k = "equipment_type"
                    cand_info = {
                        "value": v,
                        "raw_value": candidate.get("raw_value"),
                        "confidence": candidate.get("confidence", 1.0),
                        "source": self._source_for_resolution_method(candidate.get("resolution_method"))
                    }
                    stage2_updates[k] = cand_info
                    merged_updates[k] = v
                    merged_updates_meta[k] = cand_info
                list_mutations = extraction_res.get("list_mutations", [])
            payload_mutation_failed = False
            mutation_failure_result = None

            if list_mutations:
                # Use the same post-update sandbox as ordinary V2
                # normalization.  In particular, a same-turn robot change
                # must affect payload add/remove validation immediately.
                mutation_slots = copy.deepcopy(evaluation_slots)
                for mutation in list_mutations:
                    m_field = mutation.get("field")
                    if m_field == "payload":
                        stage2_updates.pop("payload", None)
                        merged_updates.pop("payload", None)
                        merged_updates_meta.pop("payload", None)

                        mut_res = self.slot_store.apply_list_mutation(
                            mutation_slots,
                            mutation,
                            required_schema=field_defs,
                            payload_catalog=self.kb.assets.get("payload_catalog"),
                            allowed_values_resolver=lambda f: self.builder.resolve_allowed_values(
                                f,
                                effective_task_type_key,
                                effective_state,
                            ),
                        )
                        if mut_res.get("success"):
                            new_payload_val = mut_res.get("new_value")
                            merged_updates["payload"] = new_payload_val
                            merged_updates_meta["payload"] = {
                                "value": new_payload_val,
                                "raw_value": mutation.get("raw_text"),
                                "confidence": mutation.get("confidence", 0.95),
                                "source": mutation.get("source", "user_input"),
                            }
                            stage2_updates["payload"] = merged_updates_meta["payload"]
                        else:
                            payload_mutation_failed = True
                            mutation_failure_result = mut_res
                            payload_slot = new_slots.get("payload")
                            if payload_slot is None:
                                payload_slot = Slot(
                                    "payload",
                                    value_type="list",
                                    status="missing",
                                )
                                new_slots["payload"] = payload_slot
                            payload_slot.raw_value = mutation.get("raw_text")
                            payload_slot.source = mutation.get(
                                "source",
                                "user_input",
                            )
                            payload_slot.confidence = mutation.get(
                                "confidence",
                                0.95,
                            )
                            payload_slot.validation_error = mut_res.get("error")
                            break
                    else:
                        # List mutations are currently schema-supported only
                        # for payload. Keep the isolated sandbox contract if a
                        # future list field is introduced instead of mutating
                        # the transaction before validation completes.
                        payload_mutation_failed = True
                        mutation_failure_result = {
                            "error": f"不支持的列表字段 '{m_field}'",
                        }
                        break

            if tool_result is not None:
                info = {"value": tool_result, "raw_value": user_message,
                        "source": "rule_parser", "confidence": 1.0}
                stage2_updates["payload"] = merged_updates_meta["payload"] = info
                merged_updates["payload"] = tool_result
            if payload_mutation_failed and (len(list_mutations) > 1 or projected_change and saved_tools):
                return self._record_urgency_reply(
                    user_message, "操作失败：" + mutation_failure_result["error"] + "。原设备和工具清单未修改。",
                )

            raw_stage2 = self._merge_coordinate_updates(user_message, {k: v.get("value") if isinstance(v, dict) else v for k, v in stage2_updates.items()}, required_field_defs)
            for k, v in raw_stage2.items():
                if k not in stage2_updates:
                    c_info = {"value": v, "raw_value": user_message, "confidence": 1.0, "source": "rule_parser"}
                    stage2_updates[k] = c_info
                    merged_updates_meta[k] = c_info
                merged_updates[k] = v

            if transition_state_active:
                self._clear_non_inherited_transition_slots(new_slots)
                self._prepare_unit_selection(new_slots, deferred=defer_robot_unit, selecting=device.has_selection)
            raw_linked = self._link_oilfield_update_in_transaction({k: v.get("value") if isinstance(v, dict) else v for k, v in stage2_updates.items()}, new_slots, user_message=user_message)
            if "oilfield_name" in stage2_updates and "oilfield_name" not in raw_linked:
                stage2_updates.pop("oilfield_name", None)
                merged_updates.pop("oilfield_name", None)
                merged_updates_meta.pop("oilfield_name", None)

            for k, v in raw_linked.items():
                if k.startswith("__"):
                    stage2_updates[k] = v
                    continue
                old_info = stage2_updates.get(k)
                old_raw = old_info.get("raw_value") if isinstance(old_info, dict) else None
                c_info = {
                    "value": v,
                    "raw_value": old_raw if old_raw is not None else str(v),
                    "confidence": old_info.get("confidence", 1.0) if isinstance(old_info, dict) else 1.0,
                    "source": old_info.get("source", "entity_linker") if isinstance(old_info, dict) else "entity_linker",
                }
                stage2_updates[k] = c_info
                merged_updates_meta[k] = c_info
                merged_updates[k] = v

            turn_unresolved = self._filter_robot_selection_unresolved(
                turn_unresolved,
                stage2_updates,
            )
            new_unresolved = self._filter_robot_selection_unresolved(
                new_unresolved,
                stage2_updates,
            )

            _has_conflict = any(s.status == "conflict" for s in new_slots.values())
            has_successful_mutation = any(m.get("field") == "payload" for m in list_mutations)
            if (
                had_task_type_key_at_turn_start and urgency_mode is None and not defer_robot_unit
                and not stage2_updates and not _has_conflict and not turn_unresolved
                and not has_successful_mutation and (apply_plan is None or not apply_plan.failures)
            ):
                if new_unresolved:
                    self.slot_store.commit_transaction(
                        new_slots,
                        new_unresolved,
                        request_id=request_id,
                        expected_version=expected_version,
                    )
                return reply_write_without_candidates()

            # Scoped & Negation-Safe Conflict resolution check
            slot_name_aliases = {
                "equipment_type": ["设备", "机器人", "rov", "auv"],
                "water_depth": ["水深", "深度"],
                "cable_type": ["管缆类型", "缆线", "电缆"],
                "payload": ["载荷", "工具", "传感器", "抓手", "配备"],
                "oilfield_name": ["油田", "油田名称"],
            }
            has_negation_confirm = any(nc in user_message for nc in ["不确认", "不修改", "不要修改", "先不确认"])
            has_explicit_upd = bool(stage2_updates)

            conflict_slots = [k for k, s in new_slots.items() if s.status == "conflict" and s.candidate_value is not None]
            is_ambiguous_global_confirm = (
                len(conflict_slots) >= 2
                and user_message.strip() in ("确认这个修改", "确认修改", "好的", "确认", "确定修改")
                and not has_explicit_upd
            )

            if not is_ambiguous_global_confirm:
                for k, slot in list(new_slots.items()):
                    # Tool proposals require explicit source authorization and catalog validation.
                    if k == "payload" or (k == "water_depth" and block_depth):
                        continue
                    if slot.status == "conflict" and slot.candidate_value is not None:
                        raw_ext = stage2_updates.get(k)
                        extracted_cand_v = raw_ext.get("value") if isinstance(raw_ext, dict) else raw_ext
                        # 1. 显式输入与 candidate_value 完全一致
                        if extracted_cand_v is not None and extracted_cand_v == slot.candidate_value:
                            slot.value = slot.candidate_value
                            slot.status = "valid"
                            slot.candidate_value = None
                            slot.validation_error = None
                            continue

                        # 2. 如果包含其他新槽位修改（如"水深改成500米"），不得顺带确认本冲突槽位
                        if has_explicit_upd and k not in stage2_updates and not any(alias in user_message for alias in slot_name_aliases.get(k, [k])):
                            continue

                        # 3. 检查针对具体槽位 k 的定向确认/取消
                        k_aliases = slot_name_aliases.get(k, [k])
                        msg_targets_k = any(alias in user_message for alias in k_aliases) or (slot.candidate_value and str(slot.candidate_value) in user_message)

                        if msg_targets_k:
                            is_cancel_k = any(c_kw in user_message for c_kw in ["取消", "放弃", "不要", "不修改", "不用"])
                            is_confirm_k = any(c_kw in user_message for c_kw in ["确认", "确定", "好的", "可以", "使用", "改为"]) and not is_cancel_k

                            if is_confirm_k and not has_negation_confirm:
                                slot.value = slot.candidate_value
                                slot.status = "valid"
                                slot.candidate_value = None
                                slot.validation_error = None
                                if k in stage2_updates:
                                    del stage2_updates[k]
                            elif is_cancel_k:
                                slot.status = "valid"
                                slot.candidate_value = None
                                slot.validation_error = None
                                if k in stage2_updates:
                                    del stage2_updates[k]

            selection = device_consistency.Selection.projected(
                {"task_type_key": effective_task_type_key} if incompatible else effective_state,
                tool_result if tool_result is not None else prior_tools,
                pending_payload=tool_slot if pending_tools and tool_result is None and not transition_state_active else None,
                requested_unit=None if task_type_change_locked else device.unit,
                deferred=defer_robot_unit and not state_before_turn.get("equipment_unit_id"),
            )
            if apply_plan is not None:
                self._apply_normalized_plan_in_transaction(
                    apply_plan,
                    new_slots,
                    allow_overwrite=had_task_type_key_at_turn_start,
                    transition_from_task_type_key=(
                        task_type_key
                        if effective_task_type_key != task_type_key
                        else None
                    ),
                    transition_to_task_type_key=(
                        effective_task_type_key
                        if effective_task_type_key != task_type_key
                        else None
                    ),
                )
                task_type_updates = {
                    k: v for k, v in stage2_updates.items()
                    if k in ("task_type", "task_type_key")
                }
                for k, info in task_type_updates.items():
                    val = info.get("value") if isinstance(info, dict) else info
                    if val is not None and val != "":
                        self._handle_task_type_update_in_transaction(k, val, new_slots)

                applied_keys = {outcome.key for outcome in apply_plan.successful_updates} | {f.key for f in apply_plan.failures}
                extra_updates = {
                    k: v for k, v in stage2_updates.items()
                    if (k.startswith("equipment_") or k not in applied_keys)
                    and k not in ("task_type", "task_type_key")
                }
                if extra_updates:
                    self._apply_updates_in_transaction(
                        extra_updates,
                        new_slots,
                        allow_overwrite=had_task_type_key_at_turn_start,
                    )
            else:
                # The transition was already cleared before oilfield linking
                # at the shared Stage-2 seam.  Clearing again here would erase
                # newly linked target-task metadata.
                self._apply_updates_in_transaction(
                    stage2_updates,
                    new_slots,
                    allow_overwrite=had_task_type_key_at_turn_start,
                    transition_slots_already_cleared=transition_state_active,
                )

            for key in stage2_updates:
                slot = new_slots.get(key)
                if (
                    slot
                    and slot.status in ("invalid", "conflict")
                    and slot.validation_error
                ):
                    detail = f"{FIELD_LABELS.get(key, key)}：{slot.validation_error}"
                    if detail not in turn_unresolved:
                        turn_unresolved.append(detail)

            if "rov_description" in stage2_updates:
                all_rovs = self.kb.get_all_rovs()
                proposed_pending_rov = self.extractor.resolve_rov_description(
                    stage2_updates["rov_description"].get("value") if isinstance(stage2_updates["rov_description"], dict) else str(stage2_updates["rov_description"]),
                    all_rovs,
                    valid_task_key(new_slots),
                )
        else:
            if extraction_res.get("unresolved"):
                for u in extraction_res["unresolved"]:
                    if u not in new_unresolved:
                        new_unresolved.append(u)

        self._apply_oilfield_default(new_slots, state_before_turn, user_message)

        if defer_robot_unit:
            self._defer_robot_unit_selection(new_slots)
        if incompatible:
            for key in ROBOT_CASCADE_FIELDS - {"equipment_unit_id"}:
                if key in new_slots and new_slots[key].source == "auto":
                    reset_slot_to_missing(new_slots[key], source=DEFERRED_UNIT_SOURCE)
        proposed_mode = self.mode
        if urgency_mode is not None and task_type_key:
            proposed_mode = working_mode
            new_slots["emergency_mode"] = Slot(
                "emergency_mode", value=urgency_mode, status="valid", value_type="boolean", source="user",
            )

        changed_fields = changed_parameters(self.slot_store.slots, merged_updates)
        proposed_whitelist = {item for item in self._soft_whitelist if item[0] not in changed_fields}
        if switch_to and "task_type" in changed_fields:
            proposed_whitelist.clear()
        curr_task_type_key = valid_task_key(new_slots)
        skip_keys = None
        if apply_plan is not None:
            # Dynamic allowed-value fields were normalized before specialized
            # robot updates were committed.  Revalidate them once more against
            # the final authoritative robot tuple.  Static scalar fields may
            # safely keep the V2 single-normalization fast path.
            dynamic_keys = self._dynamic_allowed_schema_keys(field_defs)
            skip_keys = set(apply_plan.normalized_schema_keys) - dynamic_keys
        unique_matches = {}
        failure = self._validate_draft_selection(
            new_slots, curr_task_type_key, proposed_mode, selection, catalog, skip_keys, unique_matches,
        )
        if failure:
            decision_trace.hold(failure)
            reply = device_consistency.failure_reply(failure, dict(state_before_turn, payload=saved_tools))
            self.last_turn_result = draft_result(
                self, request_id, self._turn_start_version, state_before_turn, {},
                self._last_missing or [], [reply], FIELD_LABELS,
            )
            return self._record_urgency_reply(user_message, reply)

        # Validation can invalidate the proposed task key.
        curr_task_type_key = valid_task_key(new_slots)

        decision_trace.checked(
            verified_fields, field_review, device=None if defer_robot_unit else device,
            points=route_edit.points, timing=time_decision, tools=tool_result is not None,
        )
        if previous_fields or field_review or verified_fields:
            new_unresolved = [x for x in new_unresolved
                              if not isinstance(x, dict) or x.get("kind") != evidence.REVIEW]
            for review in evidence.reviews(() if transition_state_active else previous_fields,
                                           field_review, verified_fields, new_slots):
                record_review(review, new_unresolved, turn_unresolved)

        if not transition_state_active and field_basis.protects_end(self.field_basis, state_before_turn, time_decision):
            time_decision = times.TimeDecision("clarify", issue=(
                "你曾单独指定结束时间，按新条件推算会改变它。请同时确认开始和结束时间。"))
        if time_decision or previous_window:
            new_unresolved = [x for x in new_unresolved if x != previous_window]
            pending = times.reconcile(
                time_decision, None if transition_state_active else previous_window, new_slots,
                {} if transition_state_active else self.slot_store.slots, merged_updates, turn_unresolved,
            )
            if pending:
                if time_decision is not None or times.KEYS.intersection(merged_updates):
                    record_review(pending, new_unresolved, turn_unresolved)
                else:
                    # Keep the pending review on the checklist to block publish without leaking into unrelated turns.
                    new_unresolved.append(pending)

        revising = old_phase == "done"
        if curr_task_type_key:
            self._prepare_draft_identifiers(new_slots, curr_task_type_key)
        schema = self.builder.get_schema(curr_task_type_key, proposed_mode) if curr_task_type_key else []
        progress = plan_progress(
            new_slots, new_unresolved, schema, task_key=curr_task_type_key, phase=self.phase,
            revising=revising, mode_changed=proposed_mode != mode_before,
        )
        if progress.needs_intent_id:
            self._allocate_draft_intent(new_slots)

        # The write boundary. No phase, whitelist or visible field may change on version conflict.
        self.slot_store.commit_transaction(
            new_slots, new_unresolved, request_id=request_id, expected_version=expected_version,
        )
        if revising:
            self.final_result = None
        if time_decision:
            logger.info("[TIME_DECISION] request_id=%s draft_version=%s decision=%s blocked=%s", request_id,
                        self.slot_store.version, time_decision.audit(), bool(times.review(new_unresolved)))
        self._apply_committed_draft(
            curr_task_type_key, mode=proposed_mode, phase=progress.phase,
            whitelist=proposed_whitelist, candidates=proposed_pending_rov,
        )
        if transition_state_active:
            self.field_basis.clear()
            self.field_attempts.clear()
        self.field_basis = field_basis.current(self.field_basis, self.task_state, new_slots)
        basis_updates = field_basis.committed(state_before_turn, self.task_state, new_slots, time_decision,
                                             device.unit, area, unique_matches,
                                             self.kb.get_task_schema(curr_task_type_key).get("display_name"))
        self.field_basis.update(basis_updates)
        self._turn_rejections.update(input_errors)
        if time_decision and time_decision.rejection:
            self._turn_rejections["end_time"] = time_decision.rejection
        if decision.depth_limit and decision.depth_limit.reason == "ambiguous":
            self._turn_rejections["water_depth"] = "depth_ambiguous"
        missing = self._last_missing

        pending_oilfield_reply = self._build_pending_oilfield_reply()
        if pending_oilfield_reply:
            if urgency_mode is not None:
                pending_oilfield_reply = self._urgency_transition_reply(mode_before) + "\n" + pending_oilfield_reply
            self._transition_phase("collecting", reason="oilfield_clarification_needed")
            pending_oilfield_reply = self._receipt_reply(
                request_id, state_before_turn,
                self._get_committed_turn_updates(merged_updates, state_before_turn),
                turn_unresolved, missing, prefix=pending_oilfield_reply, basis_updates=basis_updates,
            )
            return self._record_urgency_reply(user_message, pending_oilfield_reply)

        constraint_context = self._check_committed_draft(changed_fields, missing, progress.pending_review)

        accepted_updates = self._get_committed_turn_updates(
            merged_updates,
            state_before_turn,
        )

        reply = self._draft_receipt_prefix(
            mode_before=mode_before, urgency_mode=urgency_mode, ordinary_draft_task=ordinary_draft_task,
            scoped=urgency.scoped, automatic_unit=automatic_unit, mismatch=mismatch, unknown_unit=unknown_unit,
            defer_robot_unit=defer_robot_unit, deferred_points=route_edit.deferred,
        )
        # A request for the remaining fields is answered by the same receipt,
        # after writing. Do not append a second summary of the same draft.
        followup_plan = getattr(route.interaction_plan, "read_followup", None)
        asks_missing = bool(
            followup_plan and followup_plan.relation == "missing_fields"
            and followup_plan.subject_type == "task"
            and self._read_projection(route_text, followup_plan.to_intent_route_result())
        )
        reply = self._receipt_reply(
            request_id, state_before_turn, accepted_updates, turn_unresolved, missing,
            prefix=reply, urgency_changed=self.mode != mode_before, basis_updates=basis_updates,
            creating=bool(ordinary_draft_task and urgency_mode is None),
            asks_missing=asks_missing,
            explicit_tool_edit=bool(tools.edits),
            tool_receipt=(("已取消工具修改，候选清单未写入任务状态。" if resolution == "cancel" else "")
                          + (lambda _eq_robot, _new_tools: payload_editor.receipt(
                              saved_tools,
                              _new_tools,
                              replacements=payload_editor.compute_onboard_replacements(
                                  _new_tools,
                                  (_eq_robot or {}).get("onboard_payload_groups"),
                                  (_eq_robot or {}).get("payload_groups"),
                                  payload_spec_v2=(_eq_robot or {}).get("payload_spec_v2"),
                                  catalog=(self.kb.assets or {}).get("payload_catalog"),
                                  payload_metadata=(
                                      self.kb.resolve_payload_hierarchy(_eq_robot).get("payload_metadata")
                                      if _eq_robot and hasattr(self.kb, "resolve_payload_hierarchy") else None
                                  ),
                              )[1],
                              held_by_gripper=payload_editor.compute_gripper_held_tools(
                                  _new_tools,
                                  (_eq_robot or {}).get("onboard_payload_groups"),
                                  payload_spec_v2=(_eq_robot or {}).get("payload_spec_v2"),
                                  catalog=(self.kb.assets or {}).get("payload_catalog"),
                                  payload_metadata=(
                                      self.kb.resolve_payload_hierarchy(_eq_robot).get("payload_metadata")
                                      if _eq_robot and hasattr(self.kb, "resolve_payload_hierarchy") else None
                                  ),
                              ),
                          ))(
                              self.kb.get_rov(str(self.task_state.get("equipment_type") or "")),
                              self.task_state.get("payload") or [],
                          )
                          if tool_result is not None and tools.edits and not self._reply_in_english else ""),
        )
        if time_decision and self.last_turn_result:
            self.last_turn_result["time_decision"] = dict(
                time_decision.audit(), blocked=bool(times.review(self.slot_store.unresolved)))
        reply = self._ensure_constraint_details(reply, constraint_context)

        if payload_mutation_failed and mutation_failure_result:
            err_msg = mutation_failure_result.get("error") or "载荷修改操作失败。"
            if accepted_updates:
                reply = f"{reply}\n注意：载荷操作失败：{err_msg}"
            else:
                reply = f"操作失败：{err_msg}"

        reply = self._append_draft_advice(
            reply, route_text, route.interaction_plan, request_id, asks_missing=asks_missing,
            off_topic=draft_turn.off_topic or request_scope == "mixed_off_topic",
        )
        self._record_urgency_reply(user_message, reply)
        if self.phase == "blocked_hard" and len(route_edit.points) == 1:
            field, point = next(iter(route_edit.points.items()))
            if any(v.check_type == "forbidden_area" and v.observed_value == {field: point}
                   for v in constraint_context["violations"]):
                self.conversation_history[-1]["route_correction"] = dict(worksheet_options.binding(self), field=field)
        return reply

    def _append_draft_advice(self, reply, route_text, plan, request_id, *, asks_missing, off_topic):
        """Answer follow-ups against committed state without claiming any further writes."""
        followup = "" if asks_missing else self._answer_followup_read(route_text, plan, request_id)
        if followup:
            answer = _without_draft_mutation_claims(followup)
            if answer:
                reply = f"{reply}\n\n{answer}"
        if off_topic:
            if self._reply_in_english:
                reply += "\nI can only help with the underwater operations part of this request."
            else:
                reply += "\n这条消息里的其他请求超出了水下作业支持范围。"
        return reply

    def _apply_oilfield_default(self, new_slots, state_before_turn, user_message):
        # 同一油田、同一点位时，后续修改其他参数不能重置用户已经确认的坐标。
        of_id_slot = new_slots.get("oilfield_entity_id")
        point = new_slots.get("oilfield_coordinates")
        old_entity = self.slot_store.slots.get("oilfield_entity_id")
        from .oilfield_linker import requests_default_coordinates
        wants_default = bool(user_message and requests_default_coordinates(user_message))
        retained_point = (
            not wants_default
            and old_entity and of_id_slot and old_entity.value == of_id_slot.value
            and point and point.status == "valid" and point.value is not None
            and point.value == state_before_turn.get("oilfield_coordinates")
        )
        if of_id_slot and of_id_slot.status == "valid" and of_id_slot.value and not retained_point:
            has_explicit_coord = False
            if user_message and not requests_default_coordinates(user_message):
                kw = ["北纬", "南纬", "东经", "西经", "纬度", "经度", "坐标", "lat", "lon", "coord"]
                if any(k in user_message.lower() for k in kw) or re.search(r"[（(]\s*[-+]?\d+(?:\.\d*)?\s*[,，、/]\s*[-+]?\d+(?:\.\d*)?\s*[）)]", user_message):
                    has_explicit_coord = True
            if not has_explicit_coord:
                try:
                    ctx_res = self.oilfield_linker.evaluate_context(entity_id=str(of_id_slot.value))
                    if ctx_res and ctx_res.default_coordinates:
                        if "oilfield_coordinates" not in new_slots:
                            new_slots["oilfield_coordinates"] = Slot("oilfield_coordinates")
                        new_slots["oilfield_coordinates"].value = ctx_res.default_coordinates
                        new_slots["oilfield_coordinates"].status = "valid"
                        new_slots["oilfield_coordinates"].source = "oilfield_default"
                except Exception:
                    pass

    def _validate_draft_selection(self, new_slots, task_key, mode, selection, catalog, skip_keys, unique_matches):
        try:
            # Some older schemas omit the derived name, and a unique
            # descendant can be selected without an explicit unit update.
            unit = new_slots.get("equipment_unit_id")
            name = new_slots.get("equipment_name")
            if (selection and selection.unit and unit and unit.status == "valid"
                    and unit.value == selection.unit and (not name or name.status == "missing")):
                info = self.kb._resolve_robot_unit_exact(selection.unit, task_key)
                if info:
                    new_slots["equipment_name"] = Slot(
                        "equipment_name", value=info["display_name"], status="valid", source="auto",
                    )
            self._normalize_and_validate_in_transaction(
                new_slots, task_key, skip_schema_keys=skip_keys, mode=mode, unique_matches=unique_matches,
            )
            return selection and selection.check(new_slots, self.kb, self.builder, mode, catalog)
        except (RobotSelectionDataError, OSError):
            if selection is None:
                raise
            logger.warning("Device validation interrupted", exc_info=True)
            return "device_unavailable"

    def _prepare_draft_identifiers(self, new_slots, curr_task_type_key):
        internal_id_slot = new_slots.get("internal_id")
        if not internal_id_slot or internal_id_slot.status != "valid" or not internal_id_slot.value:
            new_uuid = str(uuid.uuid4())
            if "internal_id" not in new_slots:
                new_slots["internal_id"] = Slot("internal_id")
            new_slots["internal_id"].value = new_uuid
            new_slots["internal_id"].status = "valid"
            new_slots["internal_id"].source = "auto"
            new_slots["internal_id"].raw_value = None
            new_slots["internal_id"].value_type = "string"

        task_id_slot = new_slots.get("task_id")
        # 草稿阶段仅预览编号：不消耗正式序号，不写 valid status。
        # 只有当前没有任何 preview 或已有 valid 编号（来自正式 reserve）时才刷新预览。
        # 正式编号在用户确认发布时由 _publish_confirmed_task 调用 reserve_task_id() 分配。
        existing_valid = (
            task_id_slot
            and task_id_slot.status == "valid"
            and task_id_slot.value is not None
            and validate_task_id_for_task_type(str(task_id_slot.value), curr_task_type_key, self.kb.task_schemas)
            and task_id_slot.source == "auto_reserved"  # 只有正式预约的才保留
        )
        if not existing_valid:
            try:
                preview_id = self.builder.preview_task_id(curr_task_type_key)
            except IdReservationError:
                # 底层 ID 序列配置错误或 counter 损坏时 Fail Closed，不吞异常
                raise
            except Exception as _preview_err:
                logger.warning(
                    "[DM] non-fatal preview_task_id failed for %s: %s", curr_task_type_key, _preview_err
                )
                preview_id = None
            if preview_id is not None:
                if "task_id" not in new_slots:
                    new_slots["task_id"] = Slot("task_id")
                # candidate_value: 预估编号，仅供展示，不进入 TaskIntent
                new_slots["task_id"].candidate_value = preview_id
                new_slots["task_id"].status = "candidate"
                new_slots["task_id"].source = "auto_preview"
                new_slots["task_id"].value = None          # 正式值为空，防止被 prepare() 误用
                new_slots["task_id"].raw_value = None
                new_slots["task_id"].value_type = "string"
                new_slots["task_id"].validation_error = None

    def _allocate_draft_intent(self, new_slots):
        today = get_current_datetime().strftime("%Y%m%d")
        from .task_intent_builder import get_task_dir
        task_dir = get_task_dir(create=False)
        from .id_sequence import next_daily_id
        ti_intent_id = next_daily_id("TI", today, 2, [(task_dir, "intent_id")])
        if "intent_id" not in new_slots:
            new_slots["intent_id"] = Slot("intent_id")
        new_slots["intent_id"].value = ti_intent_id
        new_slots["intent_id"].status = "valid"
        new_slots["intent_id"].source = "auto"
        new_slots["intent_id"].raw_value = None

    def _apply_committed_draft(self, task_key, *, mode, phase, whitelist, candidates):
        """Project the committed store without another write or ID reservation."""
        self.mode = mode
        self._transition_phase(phase, reason="task_modified")
        self._soft_whitelist = whitelist
        self._pending_rov_candidates = candidates
        self.task_state = self.slot_store.get_task_state()
        if task_key:
            built = self.slot_store.get_built_json()
            self._last_missing = self._missing_user_fields(task_key)
            self._last_built_json = built
        else:
            self._last_missing = [{"key": "task_type", "label": "任务类型", "type": "string",
                                   "allowed_values": self.kb.get_all_task_type_values()}]
            self._last_built_json = {}
        self.task_start_now = self.is_start_time_near_now()

    def _check_committed_draft(self, changed_fields, missing, pending_review):
        fields, purpose = constraint_scope(self.phase, missing, changed_fields)
        constraint_context = self._run_constraint_check(fields, purpose=purpose)
        # 约束处理可能把 blocked_soft/blocked_hard 解除为 collecting。若此时
        # 必填字段已经齐全，必须继续完成本轮状态收敛，不能停在“无缺失但仍收集”。
        if (
            not missing and not pending_review
            and self.phase == "collecting"
            and constraint_context.get("type") == "none"
        ):
            self._transition_phase(
                "confirming",
                reason="constraints_resolved_and_required_slots_complete",
            )
        return constraint_context

    def _draft_receipt_prefix(
        self, *, mode_before, urgency_mode, ordinary_draft_task, scoped, automatic_unit,
        mismatch, unknown_unit, defer_robot_unit, deferred_points,
    ):
        if urgency_mode is not None:
            reply = self._urgency_transition_reply(mode_before)
        elif ordinary_draft_task and self.task_state.get("task_type"):
            task_name = self.task_state["task_type"]
            if self._reply_in_english:
                reply = f"Created a draft for {EN_MISSION_VALUES.get(task_name, task_name)}."
            else:
                reply = f"{task_name}的草稿建好了。"
        elif scoped:
            reply = self._current_urgency_summary()
        else:
            reply = ""
        if automatic_unit and self.task_state.get("equipment_unit_id") == automatic_unit:
            reply += f"已按您的授权自动选择 {automatic_unit}。"
        if mismatch:
            reply = mismatch + reply
        elif unknown_unit:
            reply = ("Unregistered robot ID. Please check the ID. " if self._reply_in_english
                     else "该机号未登记，未选择替代设备，请核对编号。") + reply
        elif defer_robot_unit and not self.task_state.get("equipment_unit_id"):
            reply = ("Unit selection is pending. " if self._reply_in_english else "具体机号暂未选择。") + reply
        if deferred_points:
            reply += ("Deferred route coordinates left unchanged. " if self._reply_in_english
                      else "、".join(deferred_points) + "待定，本轮未修改。")
        return reply


    # --------------------------------------------------------------------------
    # 参数更新与规范化
    # --------------------------------------------------------------------------
    def _receipt_reply(self, request_id, before, accepted, unresolved, missing, *, prefix="", urgency_changed=False, asks_missing=False, tool_receipt="", basis_updates=None, explicit_tool_edit=True, creating=False):
        english = self._reply_in_english
        labels = EN_FIELD_LABELS if english else FIELD_LABELS
        aliases = _field_aliases(missing, labels)
        diagnostics = _visible_diagnostics(
            unresolved, labels, accepted, {item.get("key") for item in missing}, english, aliases,
        )
        diagnosed = _diagnosed_keys(diagnostics, aliases)
        # Explicit assignments which disappear in extraction must be accounted
        # for even if their fields would not be among the first three prompts.
        for key in sorted(self._turn_evidence - accepted.keys()):
            if key in labels and key not in self.pending_fields and key not in diagnosed:
                diagnostics.append(f"Please confirm {labels[key]}" if english else f"请核对{labels[key]}")
        receipt = draft_result(self, request_id, self._turn_start_version, before, accepted,
                               missing, diagnostics, labels)
        if pending_keys := evidence.pending(self.slot_store.unresolved):
            receipt["field_review"] = sorted(pending_keys)
        self.last_turn_result = receipt
        if creating and english and set(receipt["committed"]) == {"task_type"}:
            prefix = "Draft created."
        lines = [prefix] if prefix else []
        explained_robot_fields = {key for key, item in (basis_updates or {}).items()
                                  if item["kind"] == "unique_robot_option"}
        window = (basis_updates or {}).get("end_time", {})
        spoken_times = {"start_time", "end_time"} if not english and window.get("kind") == "duration" else set()
        if basis_updates:
            receipt["field_basis"] = basis_updates
            lang = "en" if english else "zh"
            lines.extend(dict.fromkeys(field_basis.duration_reply(item, receipt["previous"]) if spoken_times and item["kind"] == "duration"
                                       else item[lang] for item in basis_updates.values()
                                       if item["kind"] not in {"explicit_end", "explicit_window"}))
        intake_paused = self.phase in {"blocked_hard", "rejected"}
        if not intake_paused and "equipment_type" in explained_robot_fields and not self.task_state.get("equipment_unit_id"):
            lines.append("Please choose the individual unit." if english else "具体机号还需你选择。")
        if tool_receipt:
            lines.append(tool_receipt)
        display = self._get_committed_update_display_values(receipt["committed"])
        previous_display = self._get_committed_update_display_values(receipt["previous"])
        for key in receipt["previous"]:
            if key in spoken_times:
                continue
            if tool_receipt and key == "payload":
                continue
            old, value = previous_display[key], display[key]
            if key == "equipment_class" and old == value:
                continue
            if not english:
                lines.append(f"✅ 已记录：{labels[key]}已从{old}改为{value}。")
            else:
                lines.append(f"{labels[key]} changed from {old} to {value}.")
        for key, rendered in self._get_committed_update_display_values(receipt["unchanged"]).items():
            # Revalidating the retained loadout is part of selecting a robot.
            if key in spoken_times:
                continue
            if key == "payload" and (tool_receipt or ("equipment_type" in accepted and not explicit_tool_edit)):
                continue
            lines.append(f"{labels[key]} unchanged: {rendered}." if english
                         else f"{labels[key]}未变化，仍为{rendered}。")
        for key in receipt["removed"]:
            if tool_receipt and key == "payload":
                continue
            lines.append(f"Cleared: {labels[key]}." if english else f"已清除：{labels[key]}。")
        # Keep the complete checklist in the receipt. Only the conversational follow-up waits.
        conversational_missing = missing or ([] if self.task_state.get("task_type_key") else None)
        if intake_paused and not asks_missing:
            conversational_missing = None
        summary = self._ground_write_reply(
            "", accepted_updates=receipt["committed"], unresolved_inputs=diagnostics,
            missing_fields=conversational_missing,
            list_all_missing=self.mode == "emergency", urgency_changed=urgency_changed or bool(lines),
            display_updates=display,
            described=spoken_times | explained_robot_fields | set(receipt["previous"]) | ({"payload"} if tool_receipt else set()) | (
                {"task_type"} if creating and (not english or len(receipt["committed"]) > 1) else set()
            ),
            classified=True, asks_missing=asks_missing,
        )
        if summary:
            lines.append(summary)
        return "\n".join(lines)

    def _ground_write_reply(
        self_or_reply: object,
        model_reply: str = "",
        *,
        accepted_updates: dict,
        unresolved_inputs: list,
        missing_fields: list[dict] | None = None,
        display_updates: dict | None = None,
        list_all_missing: bool = False,
        urgency_changed: bool = False,
        described: set | None = None,
        classified: bool = False,
        asks_missing: bool = False,
    ) -> str:
        """Only backend facts can confirm a write."""
        self_obj = None if isinstance(self_or_reply, str) else self_or_reply
        english_reply = self_obj is not None and getattr(self_obj, "_reply_in_english", False)
        field_labels = EN_FIELD_LABELS if english_reply else FIELD_LABELS

        # Only the schema label allowlist can enter the receipt.
        user_visible_updates = {
            key: value
            for key, value in accepted_updates.items()
            if key in field_labels
        }
        missing_keys = {item.get("key") for item in missing_fields or [] if isinstance(item, dict)}
        aliases = _field_aliases(missing_fields, field_labels)
        unresolved = unresolved_inputs if classified else _visible_diagnostics(
            unresolved_inputs, field_labels, user_visible_updates, missing_keys, english_reply, aliases,
        )
        # Only partition the presentation. The complete business checklist
        # stays available to validation, the sidebar and the stored receipt.
        covered = _diagnosed_keys(unresolved, aliases) | set(user_visible_updates)
        # A retained duration needs one anchor. Keep both fields on the business
        # checklist but never ask for a second value the backend will derive.
        window = times.review(getattr(getattr(self_obj, "slot_store", None), "unresolved", []))
        if window and window.get("seconds") and not english_reply:
            covered.add(times.END)
        prompts = [item for item in missing_fields or [] if item.get("key") not in covered]

        suffix_parts: list[str] = []
        if user_visible_updates:
            committed = []
            for key, value in user_visible_updates.items():
                if described and key in described:
                    continue
                label = field_labels[key]
                display_value = (display_updates or {}).get(key, value)
                if english_reply:
                    if isinstance(value, dict) and {"lat", "lon"} <= value.keys():
                        rendered = f"{value['lat']}, {value['lon']}"
                    elif isinstance(value, list):
                        rendered = ", ".join(EN_MISSION_VALUES.get(str(item), str(item)) for item in value)
                    else:
                        rendered = EN_MISSION_VALUES.get(str(value), str(value))
                    committed.append(f"{label}: {rendered}")
                else:
                    rendered = coord_parser.format_slot_display_value(key, display_value)
                    committed.append(f"{label}：{rendered}")
            if committed:
                suffix_parts.append(("Recorded: " + "; ".join(committed) + ".") if english_reply else ("✅ 已记录：" + "；".join(committed) + "。"))

        if unresolved:
            if english_reply:
                untranslated = [item for item in unresolved if not is_chinese_prose(item)]
                if len(untranslated) < len(unresolved):
                    untranslated.append("Some inputs still need clarification. Check the recorded fields below the reply.")
                suffix_parts.append("Still to clarify: " + "; ".join(untranslated))
            else:
                suffix_parts.append("⚠️ 未写入或仍需确认：" + "；".join(item.rstrip("。") for item in unresolved) + "。")

        if missing_fields is not None:
            labels = [
                str((None if english_reply else item.get("label")) or field_labels.get(item.get("key")) or ("Other details" if english_reply else "其他任务信息"))
                for item in prompts
                if isinstance(item, dict) and (item.get("label") or item.get("key"))
            ]
            if labels:
                labels = list(dict.fromkeys(labels))
                if isinstance(self_obj, DialogueManager) and not (list_all_missing or asks_missing):
                    if not unresolved:
                        suffix_parts.append(self_obj._next_intake_question(prompts))
                else:
                    heading = "Still required: " if english_reply else ("待补充：" if asks_missing else "仍需补充：")
                    suffix_parts.append(heading + (", " if english_reply else "、").join(labels) + ("." if english_reply else "。"))
                if not english_reply and any(isinstance(item, dict) and item.get("key") == "payload" for item in prompts[:3]):
                    eq_type = str(
                        (accepted_updates or {}).get("equipment_type")
                        or ((display_updates or {}).get("equipment_type"))
                        or ""
                    )
                    if not eq_type and self_obj and hasattr(self_obj, "slot_store") and self_obj.slot_store:
                        eq_slot = self_obj.slot_store.slots.get("equipment_type")
                        if eq_slot and eq_slot.status == "valid" and eq_slot.value:
                            eq_type = str(eq_slot.value)
                    if eq_type and self_obj and hasattr(self_obj, "kb") and self_obj.kb:
                        robot = self_obj.kb.get_rov(eq_type)
                        if robot:
                            ob_list = robot.get("onboard_payloads", [])
                            sp_list = robot.get("supported_payloads", [])
                            if ob_list:
                                guidance_msg = self_obj.capability_adapter.format_payload_guidance(
                                    "",
                                    [{"key": "payload", "equipment_type": eq_type, "onboard_payloads": ob_list}]
                                )
                                suffix_parts.append(guidance_msg)
            elif user_visible_updates and not missing_fields and not unresolved:
                suffix_parts.append("All required fields are recorded. The task has not been published." if english_reply else "所有必填字段已收集完成，任务尚未发布。")

        has_writes = bool(accepted_updates) or urgency_changed
        if english_reply:
            if not has_writes:
                suffix_parts.insert(0, "No task fields were recorded in this turn.")
            if missing_fields:
                suffix_parts.append("The task has not been published.")
            return "\n".join(suffix_parts)

        suffix = "\n".join(suffix_parts)

        if not has_writes:
            suffix = "本轮没有任务字段通过验证，因此未写入任务状态。" + ("\n" + suffix if suffix else "")
        return suffix

    @staticmethod
    def _filter_robot_selection_unresolved(
        unresolved_items: list,
        accepted_updates: dict | None,
    ) -> list:
        """清理机器人选择迁移后的 unresolved 噪声。

        equipment_class 已经是内部派生元数据，不再是 schema 采集字段；同一个
        raw phrase 如果已被 family/type/unit 成功写入，下游层级对同 raw 的失败
        fan-out 也不应继续展示给用户。
        """
        if not unresolved_items:
            return []

        accepted_raws: set[str] = set()
        for key, info in (accepted_updates or {}).items():
            if key not in {
                "equipment_family",
                "equipment_type",
                "equipment_unit_id",
                "equipment_name",
            }:
                continue
            raw = info.get("raw_value") if isinstance(info, dict) else None
            value = info.get("value") if isinstance(info, dict) else info
            for item in (raw, value):
                if item is not None and str(item).strip():
                    accepted_raws.add(str(item).strip())

        filtered: list = []
        for item in unresolved_items:
            text = str(item)
            if "equipment_class" in text:
                continue
            match = re.search(
                r"(equipment_family|equipment_type|equipment_unit_id|equipment_name) 表达“([^”]+)”",
                text,
            )
            if match and match.group(2).strip() in accepted_raws:
                continue
            if item not in filtered:
                filtered.append(item)
        return filtered

    def _project_legacy_equipment_class_candidate(
        self,
        candidate: dict,
        task_type_key: str | None,
        task_state: dict | None,
    ) -> dict | None:
        """Map a legacy equipment_class candidate to family when unambiguous."""
        raw_value = candidate.get("raw_value", candidate.get("normalized_value"))
        normalized_value = candidate.get("normalized_value", raw_value)
        class_id = self.kb._resolve_class_key(str(normalized_value or ""))
        if not class_id and raw_value is not None:
            class_id = self.kb._resolve_class_key(str(raw_value))
        if not class_id or not task_type_key:
            return None
        try:
            domain = self.kb.get_feasible_robot_selection_domain(
                task_type_key,
                task_state,
            )
        except Exception:
            return None
        class_node = next(
            (
                item
                for item in domain.get("classes", [])
                if item.get("class_id") == class_id
            ),
            None,
        )
        families = class_node.get("families", []) if class_node else []
        if len(families) != 1:
            return None
        family = families[0]
        projected = dict(candidate)
        projected["canonical_key"] = "equipment_family"
        projected["normalized_value"] = family.get("full_name") or family.get("family_id")
        projected.setdefault("raw_value", raw_value)
        projected["resolution_method"] = "legacy_class_to_single_family"
        return projected

    def _get_committed_update_display_values(self, accepted_updates: dict) -> dict:
        """从领域配置生成写入回执的展示值，不改变 SlotStore 标准值。"""
        display = {}
        for k, v in (accepted_updates or {}).items():
            if k == "equipment_class" and v is not None:
                class_config = self.kb.get_robot_classes().get(str(v), {})
                display["equipment_class"] = class_config.get(
                    "full_name",
                    v,
                )
            else:
                display[k] = coord_parser.format_slot_display_value(k, v)
        return display

    def _get_committed_turn_updates(
        self,
        proposed_updates: dict,
        state_before_turn: dict,
    ) -> dict:
        """返回本轮已由 SlotStore 提交的用户字段更新。"""
        if not proposed_updates:
            return {}

        # 内部元数据字段：由 oilfield linker 等中间件写入，仅供后端推理，不得面向用户展示
        _INTERNAL_METADATA_KEYS = {
            "raw_oilfield_name",
            "oilfield_match_status",
            "oilfield_match_confidence",
            "oilfield_match_evidence",
            "oilfield_match_candidates",
            "oilfield_entity_id",
            "pending_oilfield_name",
            "pending_oilfield_candidates",
        }
        ignored_keys = {
            "task_id",
            "intent_id",
            "internal_id",
            "task_type_key",
            "emergency_mode",
            "rov_description",
            "__clear_oilfield_name",
            "__clear_pending_oilfield",
        } | _INTERNAL_METADATA_KEYS
        accepted: dict = {}
        for key, value in self.task_state.items():
            if key in ignored_keys or key.startswith("__") or value is None:
                continue
            if key not in proposed_updates and state_before_turn.get(key) == value:
                continue
            slot = self.slot_store.slots.get(key)
            if slot and slot.status == "valid":
                accepted[key] = value
        return accepted



    def _link_oilfield_update_in_transaction(self, updates: dict, new_slots: dict, user_message: str = "") -> dict:
        task_type_key = updates.get("task_type_key") or (
            new_slots["task_type_key"].value
            if new_slots.get("task_type_key")
            and new_slots["task_type_key"].status == "valid"
            else None
        )
        if task_type_key:
            field_defs = self.builder.get_schema(task_type_key, self.mode)
            schema_keys = {str(field.get("key")) for field in field_defs if field.get("key")}
            if not self.slot_filter.supports_oilfield_slots(schema_keys):
                linked = dict(updates)
                linked.pop("oilfield_name", None)
                linked.pop("raw_oilfield_name", None)
                return linked

        raw_name = updates.get("oilfield_name") or updates.get("raw_oilfield_name")
        if isinstance(raw_name, dict):
            raw_name = raw_name.get("value")

        coords = (
            updates.get("oilfield_coordinates")
            or updates.get("start_point")
            or updates.get("cable_position")
            or next(
                (
                    new_slots[key].value
                    for key in (
                        "oilfield_coordinates",
                        "start_point",
                        "cable_position",
                    )
                    if new_slots.get(key)
                    and new_slots[key].status == "valid"
                    and new_slots[key].value is not None
                ),
                None,
            )
        )
        linked = dict(updates)

        # 反向映射：检查坐标是否包含在知识库某油田范围内
        matched_entity_by_coords = self.oilfield_linker.find_entity_by_coords(coords) if coords else None

        if not raw_name:
            if matched_entity_by_coords:
                # 坐标落入已知油田，反向自动跟随推导油田名称
                raw_name = matched_entity_by_coords.get("name")
            else:
                # 坐标不落入任何已知油田，且用户未提供油田名称：
                # 若坐标被更新且原槽位绑定了知识库油田，解绑原知识库油田，让用户提供名称占位
                existing_entity_id_slot = new_slots.get("oilfield_entity_id")
                if (
                    "oilfield_coordinates" in updates
                    or "start_point" in updates
                    or "cable_position" in updates
                ) and existing_entity_id_slot and existing_entity_id_slot.value is not None:
                    linked.pop("oilfield_name", None)
                    if "oilfield_name" in new_slots:
                        new_slots["oilfield_name"].value = None
                        new_slots["oilfield_name"].status = "missing"
                    if "oilfield_entity_id" in new_slots:
                        new_slots["oilfield_entity_id"].value = None
                        new_slots["oilfield_entity_id"].status = "missing"
                    linked["__clear_oilfield_name"] = True
                return linked

        match = self.oilfield_linker.link(str(raw_name), coords)

        for k in ("raw_oilfield_name", "oilfield_match_status", "oilfield_match_confidence", "oilfield_match_evidence", "oilfield_match_candidates"):
            if k not in new_slots:
                new_slots[k] = Slot(slot_name=k)

        new_slots["raw_oilfield_name"].value = match.raw
        new_slots["raw_oilfield_name"].status = "valid"
        new_slots["oilfield_match_status"].value = match.status
        new_slots["oilfield_match_status"].status = "valid"
        new_slots["oilfield_match_confidence"].value = match.confidence
        new_slots["oilfield_match_confidence"].status = "valid"
        new_slots["oilfield_match_evidence"].value = match.evidence
        new_slots["oilfield_match_evidence"].status = "valid"
        new_slots["oilfield_match_candidates"].value = match.candidates
        new_slots["oilfield_match_candidates"].status = "valid"

        if match.status == "accepted" and match.standard_name:
            linked["oilfield_name"] = match.standard_name
            if "oilfield_name" not in new_slots:
                new_slots["oilfield_name"] = Slot("oilfield_name")
            new_slots["oilfield_name"].value = match.standard_name
            new_slots["oilfield_name"].status = "valid"
            if "oilfield_entity_id" not in new_slots:
                new_slots["oilfield_entity_id"] = Slot("oilfield_entity_id")
            new_slots["oilfield_entity_id"].value = match.entity_id
            new_slots["oilfield_entity_id"].status = "valid"
            linked["__clear_pending_oilfield"] = True

            # 自动映射油田坐标（若用户未上报自定义坐标，或明确要求使用默认坐标/切换到新目录油田且未提供新坐标）
            from .oilfield_linker import requests_default_coordinates
            prev_entity_slot = self.slot_store.slots.get("oilfield_entity_id")
            switching_entity = bool(
                match.entity_id and prev_entity_slot and prev_entity_slot.value
                and str(prev_entity_slot.value) != str(match.entity_id)
            )
            wants_default = requests_default_coordinates(user_message or "")
            existing_coord_slot = new_slots.get("oilfield_coordinates")
            if "oilfield_coordinates" in updates and not (wants_default and not re.search(r"[+-]?\d+(?:\.\d+)?\s*[,，]\s*[+-]?\d+(?:\.\d+)?", user_message or "")):
                has_user_custom_coord = True
            elif wants_default or switching_entity:
                has_user_custom_coord = False
            else:
                has_user_custom_coord = bool(
                    existing_coord_slot
                    and existing_coord_slot.status == "valid"
                    and existing_coord_slot.value is not None
                    and getattr(existing_coord_slot, "source", None) != "oilfield_default"
                )
            if not has_user_custom_coord and match.entity_id:
                try:
                    ctx_res = self.oilfield_linker.evaluate_context(entity_id=match.entity_id)
                    if ctx_res and ctx_res.default_coordinates:
                        default_coord = ctx_res.default_coordinates
                        linked["oilfield_coordinates"] = default_coord
                        if "oilfield_coordinates" not in new_slots:
                            new_slots["oilfield_coordinates"] = Slot("oilfield_coordinates")
                        new_slots["oilfield_coordinates"].value = default_coord
                        new_slots["oilfield_coordinates"].status = "valid"
                        new_slots["oilfield_coordinates"].source = "oilfield_default"
                except Exception:
                    pass
        elif match.raw and not match.candidates and (
            not matched_entity_by_coords
            or ("oilfield_name" in updates and "oilfield_coordinates" in updates)
        ):
            # 用户显式输入了自定义名称（如“自设A区”），且坐标不属于知识库任何油田：
            # 允许自定义名称作为 oilfield_name 生效（自定义名称占位），entity_id 为 None
            linked["oilfield_name"] = match.raw
            if "oilfield_name" not in new_slots:
                new_slots["oilfield_name"] = Slot("oilfield_name")
            new_slots["oilfield_name"].value = match.raw
            new_slots["oilfield_name"].status = "valid"
            new_slots["oilfield_name"].source = "user_input"
            if "oilfield_entity_id" not in new_slots:
                new_slots["oilfield_entity_id"] = Slot("oilfield_entity_id")
            new_slots["oilfield_entity_id"].value = None
            new_slots["oilfield_entity_id"].status = "missing"
            linked["__clear_pending_oilfield"] = True
        else:
            linked.pop("oilfield_name", None)
            for k in ("pending_oilfield_name", "pending_oilfield_candidates"):
                if k not in new_slots:
                    new_slots[k] = Slot(slot_name=k)
            new_slots["pending_oilfield_name"].value = match.raw
            new_slots["pending_oilfield_name"].status = "valid"
            new_slots["pending_oilfield_candidates"].value = match.candidates
            new_slots["pending_oilfield_candidates"].status = "valid"
            linked["__clear_oilfield_name"] = True
        return linked

    def _apply_updates_in_transaction(
        self,
        updates: dict,
        new_slots: dict,
        allow_overwrite: bool = False,
        transition_slots_already_cleared: bool = False,
    ):
        # main extractor 会携带 raw/confidence/source；LHL 归一化器只接收值本身。
        # 在事务入口拆开二者，既保留确定性归一化，也保留槽位审计信息。
        update_meta: dict[str, dict] = {}
        plain_updates: dict = {}
        # equipment_specification 是结构化 typed dict，其 "value" 字段是规格量值，不是 meta 包装。
        # 所有 equipment_specification 值应直接透传，不拆包。
        _spec_passthrough_keys = set()
        for key, item in updates.items():
            if key in _spec_passthrough_keys:
                plain_updates[key] = item
            elif isinstance(item, dict) and "value" in item:
                value = item.get("value")
                plain_updates[key] = value
                update_meta[key] = {
                    "raw_value": item.get("raw_value", value),
                    "confidence": item.get("confidence", 1.0),
                    "source": item.get("source", "user_input"),
                }
            else:
                plain_updates[key] = item
        updates = plain_updates

        task_type_key = valid_task_key(new_slots)
        (
            pending_task_type_key,
            normalization_task_type_key,
            _task_type_change_locked,
            task_type_preflight_error,
        ) = self._resolve_task_type_update_context(updates, new_slots)
        if task_type_preflight_error:
            self._record_task_type_update_error(
                new_slots,
                task_type_preflight_error,
            )
            return

        if (
            pending_task_type_key
            and task_type_key
            and pending_task_type_key != task_type_key
            and not _task_type_change_locked
            and not transition_slots_already_cleared
        ):
            self._clear_non_inherited_transition_slots(new_slots)

        if updates.get("__clear_oilfield_name"):
            if "oilfield_name" in new_slots:
                new_slots["oilfield_name"].value = None
                new_slots["oilfield_name"].status = "missing"
            if "oilfield_entity_id" in new_slots:
                new_slots["oilfield_entity_id"].value = None
                new_slots["oilfield_entity_id"].status = "missing"
        if updates.get("__clear_pending_oilfield"):
            if "pending_oilfield_name" in new_slots:
                new_slots["pending_oilfield_name"].value = None
                new_slots["pending_oilfield_name"].status = "missing"
            if "pending_oilfield_candidates" in new_slots:
                new_slots["pending_oilfield_candidates"].value = None
                new_slots["pending_oilfield_candidates"].status = "missing"

        equipment_keys = {
            "equipment_class",
            "equipment_family",
            "equipment_type",
            "equipment_name",
            "equipment_unit_id",
        }
        passthrough_keys = {
            "task_type",
            "task_type_key",
            "emergency_mode",
            "rov_description",
            "oilfield_name",
            "__clear_oilfield_name",
            "__clear_pending_oilfield",
            "task_id",
            "intent_id",
            "internal_id",
        }

        # Schema fields in a task-switch turn belong to the target task. Keep
        # the real task-type mutation in the normal apply loop (so task-id
        # locks and cascade invalidation remain atomic), but select the target
        # schema for this transaction's normalization.
        failures = {}
        if normalization_task_type_key:
            evaluation_slots = copy.deepcopy(new_slots)
            evaluation_task_slot = evaluation_slots.get("task_type_key")
            if evaluation_task_slot is None:
                evaluation_task_slot = Slot(
                    "task_type_key",
                    value_type="string",
                )
                evaluation_slots["task_type_key"] = evaluation_task_slot
            evaluation_task_slot.value = normalization_task_type_key
            evaluation_task_slot.status = "valid"
            evaluation_task_slot.candidate_value = None
            evaluation_task_slot.validation_error = None

            evaluation_equipment_updates = {
                key: value
                for key, value in updates.items()
                if key in equipment_keys
            }
            if evaluation_equipment_updates:
                self._project_equipment_updates_for_evaluation(
                    evaluation_equipment_updates,
                    evaluation_slots,
                    normalization_task_type_key,
                )
            current_state = {
                key: slot.value
                for key, slot in evaluation_slots.items()
                if slot.status == "valid" and slot.value is not None
            }
            if pending_task_type_key:
                current_state["task_type_key"] = pending_task_type_key
            schema_updates = {
                k: v for k, v in updates.items()
                if k not in equipment_keys and k not in passthrough_keys
            }
            norm_res = self.normalizer.normalize_updates_with_failures(
                schema_updates,
                self.builder.get_schema(normalization_task_type_key, self.mode),
                current_state,
                lambda field_def, state: self.builder._resolve_allowed(
                    field_def,
                    normalization_task_type_key,
                    state,
                ),
            )
            norm_schema = norm_res.normalized_updates
            failures = norm_res.failures
            eq_updates = {k: v for k, v in updates.items() if k in equipment_keys}
            pass_updates = {k: v for k, v in updates.items() if k in passthrough_keys}
            updates = {**norm_schema, **pass_updates, **eq_updates}

        skip = {
            "emergency_mode",
            "rov_description",
            "__clear_oilfield_name",
            "__clear_pending_oilfield",
            "task_id",
            "intent_id",
            "internal_id",
            *equipment_keys,
        }

        for key, value in updates.items():
            if key in skip or value is None or value == "":
                continue
            if key in ("task_type", "task_type_key"):
                self._handle_task_type_update_in_transaction(key, value, new_slots)
                continue
            self._apply_slot_update_in_transaction(
                key,
                value,
                new_slots,
                allow_overwrite,
            )
            slot = new_slots.get(key)
            meta = update_meta.get(key)
            if slot and meta:
                slot.raw_value = meta["raw_value"]
                slot.confidence = meta["confidence"]
                slot.source = meta["source"]

        for key, failure in failures.items():
            slot = new_slots.get(key)
            meta = update_meta.get(key)
            raw_val = failure.raw_value
            msg = failure.message

            candidate_val = raw_val
            original_raw = (
                meta.get("raw_value")
                if meta and meta.get("raw_value") is not None
                else (str(raw_val) if raw_val is not None else "")
            )

            if slot and slot.status in ("valid", "conflict") and slot.value is not None:
                slot.status = "conflict"
                slot.candidate_value = candidate_val
                slot.raw_value = str(original_raw)
                slot.validation_error = msg
            else:
                if slot is None:
                    slot = Slot(slot_name=key)
                    new_slots[key] = slot
                slot.value = None
                slot.status = "invalid"
                slot.candidate_value = candidate_val
                slot.raw_value = str(original_raw)
                slot.validation_error = msg

            if meta:
                slot.confidence = meta.get("confidence", 1.0)
                slot.source = meta.get("source", "user_input")

        if "emergency_mode" in updates:
            em_val = updates["emergency_mode"]
            if em_val is True:
                if "emergency_mode" not in new_slots:
                    new_slots["emergency_mode"] = Slot("emergency_mode")
                new_slots["emergency_mode"].value = True
                new_slots["emergency_mode"].status = "valid"
                self.mode = "emergency"
            elif em_val is False:
                if "emergency_mode" in new_slots:
                    new_slots["emergency_mode"].value = False
                    new_slots["emergency_mode"].status = "valid"
                self.mode = "normal"

        self._handle_equipment_updates_in_transaction(
            updates,
            new_slots,
            allow_overwrite,
        )
        for key in (
            "equipment_class",
            "equipment_family",
            "equipment_type",
            "equipment_name",
            "equipment_unit_id",
        ):
            slot = new_slots.get(key)
            meta = update_meta.get(key)
            if slot and meta:
                slot.raw_value = meta["raw_value"]
                slot.confidence = meta["confidence"]
                slot.source = meta["source"]

        self._auto_collapse_robot_cascade(new_slots, allow_overwrite)

    def _apply_normalized_plan_in_transaction(
        self,
        plan: NormalizationApplyPlan,
        new_slots: dict,
        allow_overwrite: bool = False,
        transition_from_task_type_key: str | None = None,
        transition_to_task_type_key: str | None = None,
    ) -> None:
        """根据 NormalizationApplyPlan 修改 working dict new_slots。"""
        # 1. 成功 outcomes 写入 new_slots
        for succ in plan.successful_updates:
            key = succ.key
            value = succ.value
            slot = new_slots.get(key)

            if (
                slot
                and slot.status == "valid"
                and slot.value is not None
                and slot.value != value
                and not allow_overwrite
            ):
                slot.status = "conflict"
                slot.candidate_value = value
                slot.raw_value = str(succ.raw_value) if succ.raw_value is not None else str(value)
                slot.confidence = succ.confidence
                slot.source = succ.source
                slot.validation_error = None
            else:
                if slot is None:
                    slot = Slot(slot_name=key)
                    new_slots[key] = slot

                slot.value = value
                slot.status = "valid"
                slot.candidate_value = None
                slot.raw_value = str(succ.raw_value) if succ.raw_value is not None else str(value)
                slot.confidence = succ.confidence
                slot.source = succ.source
                slot.validation_error = None

        # 2. 失败 outcomes 写入 new_slots
        for failure in plan.failures:
            key = failure.key
            slot = new_slots.get(key)
            cand_val = failure.candidate_value
            raw_val = failure.raw_value
            raw_str = str(raw_val) if raw_val is not None else ""

            if slot and slot.status in ("valid", "conflict") and slot.value is not None:
                slot.status = "conflict"
                slot.candidate_value = cand_val
                slot.raw_value = raw_str
                slot.confidence = failure.confidence
                slot.source = failure.source
                slot.validation_error = failure.error_message
            else:
                if slot is None:
                    slot = Slot(slot_name=key)
                    new_slots[key] = slot
                slot.value = None
                slot.status = "invalid"
                slot.candidate_value = cand_val
                slot.raw_value = raw_str
                slot.confidence = failure.confidence
                slot.source = failure.source
                slot.validation_error = failure.error_message

        if not (
            transition_from_task_type_key
            and transition_to_task_type_key
            and transition_from_task_type_key != transition_to_task_type_key
        ):
            self._auto_collapse_robot_cascade(new_slots, allow_overwrite)

    @staticmethod
    def _source_for_resolution_method(resolution_method: str | None) -> str:
        source_map = {
            "canonical_exact": "user_input",
            "alias_exact": "alias_mapping",
            "llm_semantic": "llm_semantic_match",
            "type_normalization": "user_input",
            "rule_parser": "rule_parser",
            "assistant_recommendation": "assistant_recommendation",
            "visible_ordinal_selection": "assistant_option_selection",
        }
        return source_map.get(resolution_method, "user_input")

    def _scope_confirmed_recommendation(
        self,
        extraction_result: dict,
        plan: Any,
        user_message: str,
    ) -> dict:
        """Only the value shown in an explicit recommendation can be accepted."""
        previous = (
            self.conversation_history[-1].get("content", "") if self.conversation_history
            and self.conversation_history[-1].get("role") == "assistant" else ""
        )
        result = copy.deepcopy(extraction_result)
        selected = device_authorization.recommended_value(previous)
        if selected and device_authorization.accepts_recommendation(user_message, previous):
            task = self.task_state.get("task_type_key")
            fields = {f["key"]: f for f in self.builder.get_required(task, self.mode, self.task_state)} if task else {}
            for key in ("equipment_family", "equipment_type"):
                field = fields.get(key) or self._missing_field_definition(key) or {}
                values = field.get("allowed_values")
                if selected not in (values or []):
                    continue
                device_authorization.discard_device_proposals(result)
                result["slot_candidates"].append(dict(
                    raw_key="上一轮明确推荐", canonical_key=key, raw_value=user_message,
                    normalized_value=selected, confidence=1.0, resolution_method="assistant_recommendation",
                ))
                return result
        if (plan and plan.operation == "WRITE" and plan.relation == "recommend"
                and not device_intent(user_message, getattr(self, "kb", None)).family):
            result.setdefault("unresolved", []).append("无法验证所接受的推荐与紧邻上一轮助手建议及当前合法候选一致")
        return result

    def _scope_visible_ordinal_selections(
        self,
        extraction_result: dict,
        user_message: str,
        required_fields: list[dict],
    ) -> dict:
        """只授权紧邻助手回复中真实可见的编号候选选择。"""
        result = copy.deepcopy(extraction_result or {})
        candidates = result.setdefault("slot_candidates", [])
        result.setdefault("list_mutations", [])
        unresolved = result.setdefault("unresolved", [])
        required_by_key = {
            str(field.get("key")): field
            for field in required_fields or []
            if isinstance(field, dict) and field.get("key")
        }
        previous_assistant = (
            self.conversation_history[-1].get("content", "")
            if self.conversation_history
            and self.conversation_history[-1].get("role") == "assistant"
            and not self.conversation_history[-1].get("knowledge_read")
            else ""
        )

        authorized: list[dict] = []
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            reference = parse_ordinal_reference(candidate.get("raw_value"))
            if reference is None and len(candidates) == 1:
                reference = parse_ordinal_reference(user_message)
            if reference is None:
                authorized.append(candidate)
                continue

            key = str(candidate.get("canonical_key") or "")
            field_definition = required_by_key.get(key) or {}
            allowed_values = list(field_definition.get("allowed_values") or [])
            if not allowed_values:
                # 数字、时间等非枚举值不依赖候选列表顺序，保持原抽取结果。
                authorized.append(candidate)
                continue

            selected = candidate.get("normalized_value")
            selected_values = selected if isinstance(selected, list) else [selected]
            valid_visible_selection = bool(
                len(selected_values) == 1
                and isinstance(selected_values[0], str)
                and selected_values[0] in allowed_values
                and visible_ordinal_matches_candidate(
                    previous_assistant,
                    reference,
                    selected_values[0],
                    build_candidate_terms(field_definition),
                )
            )
            if valid_visible_selection:
                accepted = copy.deepcopy(candidate)
                accepted["resolution_method"] = "visible_ordinal_selection"
                accepted["source"] = "assistant_option_selection"
                authorized.append(accepted)
                continue

            message = (
                f"{FIELD_LABELS.get(key, key or '该字段')}的编号选择“{reference.raw_text}”"
                "无法对应紧邻上一轮助手明确展示的可见候选，未写入"
            )
            if message not in unresolved:
                unresolved.append(message)

        result["slot_candidates"] = authorized
        return result

    @staticmethod
    def _user_deferred_robot_unit(message: str) -> bool:
        return bool(re.search(
            r"(?:具体(?:用哪台(?:机器人)?|(?:用|选|派)[^，,。；;！？!?\n]{1,30}(?:还是|或)[^，,。；;！？!?\n]{1,20}?)"
            r"|(?:机器人|设备|单机)编号|单机|机号)\s*(?:我(?:们)?)?\s*"
            r"(?:还没(?:有)?决定|尚未确定|暂未确定|暂不(?:选择|指定|确定)|待定|之后再定)"
            r"\s*(?=$|[，,。；;！!\n])",
            message,
        ))

    @classmethod
    def _prepare_unit_selection(cls, slots: dict, *, deferred: bool, selecting: bool) -> None:
        """Apply the same pending-unit policy before projection and after a task reset."""
        if deferred:
            cls._defer_robot_unit_selection(slots)
        elif not selecting:
            # Older drafts may lack the marker set on new unassigned drafts.
            # A unique compatible unit alone cannot authorize a physical assignment.
            # Preserve existing choices, conflicts, and any evidence of a broken lineage.
            unit = slots.setdefault("equipment_unit_id", Slot("equipment_unit_id"))
            if unit.status == "missing" and unit.value is None:
                unit.source = DEFERRED_UNIT_SOURCE

    @staticmethod
    def _defer_robot_unit_selection(slots: dict) -> None:
        unit = slots.setdefault("equipment_unit_id", Slot("equipment_unit_id"))
        if unit.status == "valid" and unit.source != "auto":
            return
        reset_slot_to_missing(unit, source=DEFERRED_UNIT_SOURCE)
        if "equipment_name" in slots:
            reset_slot_to_missing(slots["equipment_name"])

    @staticmethod
    def _apply_slot_update_in_transaction(
        key: str,
        value: Any,
        new_slots: dict,
        allow_overwrite: bool,
    ) -> None:
        """把一个候选值写入临时槽位；正式状态只能由后续 commit 生效。"""
        slot = new_slots.get(key)
        if (
            slot
            and slot.status == "valid"
            and slot.value is not None
            and slot.value != value
            and not allow_overwrite
        ):
            slot.status = "conflict"
            slot.candidate_value = value
            slot.raw_value = str(value)
            slot.validation_error = None
            return

        if slot is None:
            slot = Slot(slot_name=key)
            new_slots[key] = slot

        slot.value = value
        slot.status = "candidate"
        slot.candidate_value = None
        slot.raw_value = str(value)
        slot.validation_error = None

    def _auto_collapse_robot_cascade(self, new_slots: dict, allow_overwrite: bool = False, *, unique_matches=None) -> None:
        """
        [Issue #40] 四级级联自动收敛处理。
        只在 task_type_key 为 valid 时生效。
        规则：
        1. 前置校验：若已有槽位不属于当前 task 的 feasible_domain，作废该槽位及所有下游依赖。
        2. 逐级计算可行候选数 (candidate count)：
           - count == 0: Fail Closed (若槽位状态非 conflict/invalid，设为 invalid)；
           - count == 1: 自动绑定唯一 canonical value (status="valid", source="auto")，继续下一层推导；
           - count > 1: 停止自动收敛，等待用户选择该层。
        """
        task_type_slot = new_slots.get("task_type_key")
        if not task_type_slot or task_type_slot.status != "valid" or not task_type_slot.value:
            return

        task_type_key = str(task_type_slot.value)
        try:
            task_state = {
                key: copy.deepcopy(slot.value)
                for key, slot in new_slots.items()
                if slot.status == "valid" and slot.value is not None
            }
            domain = self.kb.get_feasible_robot_selection_domain(
                task_type_key,
                task_state,
            )
            # The admission domain contains only task/class/capability and
            # registry hierarchy rules.  It deliberately excludes mutable
            # task facts (depth/payload) and runtime telemetry.  Keeping this
            # second view lets us distinguish a structurally stale selector
            # from an explicit, structurally valid selector that is currently
            # infeasible and must remain visible to the Validator.
            admission_domain = self.kb.get_feasible_robot_selection_domain(
                task_type_key,
            )
        except Exception as exc:
            logger.warning("[DialogueManager] Failed to build feasible robot domain for task '%s': %s", task_type_key, exc)
            if "equipment_class" not in new_slots:
                new_slots["equipment_class"] = Slot("equipment_class")
            slot = new_slots["equipment_class"]
            slot.status = "invalid"
            slot.value = None
            slot.source = "system_candidate_resolution"
            slot.validation_error = str(exc)
            return

        from src.slot_store import (
            invalidate_robot_cascade_dependents,
            reset_slot_to_missing,
        )

        family = new_slots.get("equipment_family")
        if family and family.source == DEFERRED_UNIT_SOURCE and family.status == "missing":
            return

        # Auto-bound values express candidate uniqueness, not a durable user
        # preference. Recompute only the automatic suffix below the deepest
        # explicit user choice. Automatic ancestors of an explicit family,
        # variant, or unit must remain in place so that choice can still be
        # validated against its parent chain.
        cascade_keys = (
            "equipment_class",
            "equipment_family",
            "equipment_type",
            "equipment_unit_id",
        )
        for key in cascade_keys:
            slot = new_slots.get(key)
            if (
                slot
                and slot.status == "invalid"
                and slot.source == "system_candidate_resolution"
            ):
                reset_slot_to_missing(
                    slot,
                    source="system_candidate_recompute",
                )

        explicit_indices = [
            index
            for index, key in enumerate(cascade_keys)
            if (
                (slot := new_slots.get(key))
                and slot.status == "valid"
                and slot.value is not None
                and slot.source != "auto"
            )
        ]
        deepest_explicit = max(explicit_indices, default=-1)
        for index, key in enumerate(cascade_keys):
            slot = new_slots.get(key)
            if (
                index > deepest_explicit
                and slot
                and slot.status == "valid"
                and slot.source == "auto"
            ):
                reset_slot_to_missing(slot, source="system_candidate_recompute")

        # ── 1. 前置校验：分离“静态归属”和“当前可行性” ──
        # 任务类型/父层切换后已不在 admission domain 的旧值必须清理，
        # 无论其是否来自用户。但对仍在 admission domain、只因水深/
        # 载荷/运行状态而不在 feasible domain 的明确用户选择，必须保留
        # 给 Validator 产生硬约束；只重算 source=auto 的候选结论。
        def should_invalidate(
            slot: Any,
            *,
            admitted: bool,
            feasible: bool,
            level_index: int,
        ) -> bool:
            if not admitted:
                return True
            return (
                not feasible
                and bool(slot and slot.source == "auto")
                and level_index > deepest_explicit
            )

        def class_node(selection_domain: dict, class_id: str | None) -> dict | None:
            return next(
                (
                    item
                    for item in selection_domain.get("classes", [])
                    if item.get("class_id") == class_id
                ),
                None,
            )

        def family_node(parent: dict | None, family_id: str | None) -> dict | None:
            return next(
                (
                    item
                    for item in (parent or {}).get("families", [])
                    if item.get("family_id") == family_id
                ),
                None,
            )

        def variant_node(parent: dict | None, variant_id: str | None) -> dict | None:
            return next(
                (
                    item
                    for item in (parent or {}).get("variants", [])
                    if item.get("variant_id") == variant_id
                ),
                None,
            )

        cls_slot = new_slots.get("equipment_class")
        if cls_slot and cls_slot.status == "valid" and cls_slot.value:
            resolved_cls = self.kb._resolve_class_key(str(cls_slot.value))
            admitted_cls = class_node(admission_domain, resolved_cls) is not None
            feasible_cls = class_node(domain, resolved_cls) is not None
            if should_invalidate(
                cls_slot,
                admitted=admitted_cls,
                feasible=feasible_cls,
                level_index=0,
            ):
                invalidate_robot_cascade_dependents(new_slots, ["equipment_class"])
                reset_slot_to_missing(cls_slot, source="system_dependency_invalidation")

        fam_slot = new_slots.get("equipment_family")
        if fam_slot and fam_slot.status == "valid" and fam_slot.value:
            cur_cls = new_slots.get("equipment_class")
            cur_cls_id = (
                self.kb._resolve_class_key(str(cur_cls.value))
                if cur_cls and cur_cls.status == "valid" and cur_cls.value
                else None
            )
            resolved_fam_id = self.kb._resolve_family_key(str(fam_slot.value))
            canonical_cls_id = self.kb.get_ancestor_by_level(resolved_fam_id, "class", source_level="family") if resolved_fam_id else None
            if (cur_cls is None or cur_cls.status not in ("valid", "conflict", "candidate") or not cur_cls.value) and canonical_cls_id:
                if "equipment_class" not in new_slots:
                    new_slots["equipment_class"] = Slot("equipment_class")
                cls_s = new_slots["equipment_class"]
                cls_s.value = canonical_cls_id
                cls_s.status = "valid"
                cls_s.source = "auto"
                cls_s.raw_value = canonical_cls_id
                cls_s.confidence = 1.0
                cls_s.candidate_value = None
                cls_s.validation_error = None
                cur_cls_id = canonical_cls_id

            parent_matches = cur_cls_id is None or cur_cls_id == canonical_cls_id
            admitted_fam = family_node(
                class_node(admission_domain, canonical_cls_id),
                resolved_fam_id,
            ) is not None and parent_matches
            feasible_fam = family_node(
                class_node(domain, canonical_cls_id),
                resolved_fam_id,
            ) is not None and parent_matches
            if should_invalidate(
                fam_slot,
                admitted=admitted_fam,
                feasible=feasible_fam,
                level_index=1,
            ):
                invalidate_robot_cascade_dependents(new_slots, ["equipment_family"])
                reset_slot_to_missing(fam_slot, source="system_dependency_invalidation")

        type_slot = new_slots.get("equipment_type")
        if type_slot and type_slot.status == "valid" and type_slot.value:
            cur_cls = new_slots.get("equipment_class")
            cur_fam = new_slots.get("equipment_family")
            cur_cls_id = (
                self.kb._resolve_class_key(str(cur_cls.value))
                if cur_cls and cur_cls.status == "valid" and cur_cls.value
                else None
            )
            cur_fam_id = (
                self.kb._resolve_family_key(str(cur_fam.value))
                if cur_fam and cur_fam.status == "valid" and cur_fam.value
                else None
            )
            try:
                resolved_variant = self.kb._resolve_robot_variant_exact(
                    str(type_slot.value),
                )
            except RobotSelectionDataError:
                resolved_variant = None
            resolved_variant_id = (
                resolved_variant.get("variant_id") if resolved_variant else None
            )
            canonical_cls_id = self.kb.get_ancestor_by_level(resolved_variant_id, "class", source_level="variant") if resolved_variant_id else None
            canonical_fam_id = self.kb.get_ancestor_by_level(resolved_variant_id, "family", source_level="variant") if resolved_variant_id else None

            if (cur_fam is None or cur_fam.status not in ("valid", "conflict", "candidate") or not cur_fam.value) and canonical_fam_id:
                if "equipment_family" not in new_slots:
                    new_slots["equipment_family"] = Slot("equipment_family")
                fam_s = new_slots["equipment_family"]
                fam_cfg = self.kb.robot_fleet.get("robot_families", {}).get(canonical_fam_id, {})
                fam_name = fam_cfg.get("full_name", canonical_fam_id)
                fam_s.value = fam_name
                fam_s.status = "valid"
                fam_s.source = "auto"
                fam_s.raw_value = fam_name
                fam_s.confidence = 1.0
                fam_s.candidate_value = None
                fam_s.validation_error = None
                cur_fam_id = canonical_fam_id

            if (cur_cls is None or cur_cls.status not in ("valid", "conflict", "candidate") or not cur_cls.value) and canonical_cls_id:
                if "equipment_class" not in new_slots:
                    new_slots["equipment_class"] = Slot("equipment_class")
                cls_s = new_slots["equipment_class"]
                cls_s.value = canonical_cls_id
                cls_s.status = "valid"
                cls_s.source = "auto"
                cls_s.raw_value = canonical_cls_id
                cls_s.confidence = 1.0
                cls_s.candidate_value = None
                cls_s.validation_error = None
                cur_cls_id = canonical_cls_id
            parents_match = (
                (cur_cls_id is None or cur_cls_id == canonical_cls_id)
                and (cur_fam_id is None or cur_fam_id == canonical_fam_id)
            )
            admitted_var = variant_node(
                family_node(
                    class_node(admission_domain, canonical_cls_id),
                    canonical_fam_id,
                ),
                resolved_variant_id,
            ) is not None and parents_match
            feasible_var = variant_node(
                family_node(
                    class_node(domain, canonical_cls_id),
                    canonical_fam_id,
                ),
                resolved_variant_id,
            ) is not None and parents_match
            if should_invalidate(
                type_slot,
                admitted=admitted_var,
                feasible=feasible_var,
                level_index=2,
            ):
                invalidate_robot_cascade_dependents(new_slots, ["equipment_type"])
                reset_slot_to_missing(type_slot, source="system_dependency_invalidation")

        unit_slot = new_slots.get("equipment_unit_id")
        if unit_slot and unit_slot.status == "valid" and unit_slot.value:
            cur_cls = new_slots.get("equipment_class")
            cur_fam = new_slots.get("equipment_family")
            cur_type = new_slots.get("equipment_type")
            cur_cls_id = (
                self.kb._resolve_class_key(str(cur_cls.value))
                if cur_cls and cur_cls.status == "valid" and cur_cls.value
                else None
            )
            cur_fam_id = (
                self.kb._resolve_family_key(str(cur_fam.value))
                if cur_fam and cur_fam.status == "valid" and cur_fam.value
                else None
            )
            try:
                resolved_variant = (
                    self.kb._resolve_robot_variant_exact(str(cur_type.value))
                    if cur_type and cur_type.status == "valid" and cur_type.value
                    else None
                )
                resolved_unit = self.kb._resolve_robot_unit_exact(
                    str(unit_slot.value),
                    task_type_key,
                )
            except RobotSelectionDataError:
                resolved_variant = None
                resolved_unit = None
            resolved_variant_id = (
                resolved_variant.get("variant_id") if resolved_variant else None
            )
            resolved_unit_id = (
                resolved_unit.get("unit_id") if resolved_unit else None
            )
            unit_robot = resolved_unit.get("robot") if resolved_unit else None
            canonical_unit_cls_id = (
                unit_robot.get("robot_class") if unit_robot else None
            )
            canonical_unit_fam_id = (
                unit_robot.get("family_id") if unit_robot else None
            )
            canonical_unit_var_id = (
                unit_robot.get("variant_id") if unit_robot else None
            )
            parents_match = (
                (cur_cls_id is None or cur_cls_id == canonical_unit_cls_id)
                and (cur_fam_id is None or cur_fam_id == canonical_unit_fam_id)
                and (
                    resolved_variant_id is None
                    or resolved_variant_id == canonical_unit_var_id
                )
            )
            admission_var = variant_node(
                family_node(
                    class_node(admission_domain, canonical_unit_cls_id),
                    canonical_unit_fam_id,
                ),
                canonical_unit_var_id,
            )
            feasible_var_node = variant_node(
                family_node(
                    class_node(domain, canonical_unit_cls_id),
                    canonical_unit_fam_id,
                ),
                canonical_unit_var_id,
            )
            admitted_unit = any(
                item.get("unit_id") == resolved_unit_id
                for item in (admission_var or {}).get("units", [])
            ) and parents_match
            feasible_unit = any(
                item.get("unit_id") == resolved_unit_id
                for item in (feasible_var_node or {}).get("units", [])
            ) and parents_match
            if should_invalidate(
                unit_slot,
                admitted=admitted_unit,
                feasible=feasible_unit,
                level_index=3,
            ):
                reset_slot_to_missing(unit_slot, source="system_dependency_invalidation")

        # A valid deeper selector has one authoritative registry lineage.
        # Restore/migration callers may legitimately provide only Family,
        # Variant, or Unit, so materialize only missing ancestors before the
        # normal forward collapse.  Explicit ancestors were already checked
        # above and are never overwritten here.
        canonical_state = {
            key: copy.deepcopy(slot.value)
            for key, slot in new_slots.items()
            if key in cascade_keys
            and slot.status == "valid"
            and slot.value is not None
        }
        if canonical_state:
            try:
                canonical_selection = (
                    self.kb.validate_robot_selection_from_task_state(
                        {
                            "task_type_key": task_type_key,
                            **canonical_state,
                        },
                        require_unit=False,
                    )
                )
            except RobotSelectionDataError:
                canonical_selection = None

            if isinstance(canonical_selection, dict):
                canonical_ancestors = (
                    ("equipment_class", "robot_class"),
                    ("equipment_family", "family_name"),
                    ("equipment_type", "equipment_type"),
                )
                for slot_key, result_key in canonical_ancestors:
                    canonical_value = canonical_selection.get(result_key)
                    current_slot = new_slots.get(slot_key)
                    if (
                        isinstance(canonical_value, str)
                        and canonical_value.strip()
                        and (
                            current_slot is None
                            or (
                                current_slot.status == "missing"
                                and current_slot.value is None
                            )
                        )
                    ):
                        if current_slot is None:
                            current_slot = Slot(slot_key)
                            new_slots[slot_key] = current_slot
                        current_slot.value = canonical_value
                        current_slot.status = "valid"
                        current_slot.source = "auto"
                        current_slot.raw_value = canonical_value
                        current_slot.confidence = 1.0
                        current_slot.candidate_value = None
                        current_slot.validation_error = None

        # ── 2. 逐级四级 auto-collapse ──

        def bind_only_option(key, option):
            slot = new_slots.setdefault(key, Slot(key))
            value = option["full_name"]
            slot.value = slot.raw_value = value
            slot.status = "valid"
            slot.source = "auto"
            slot.confidence = 1.0
            slot.validation_error = None
            if unique_matches is not None:
                unique_matches[key] = (value, domain.get("required_capabilities", ()))

        # Level 1: equipment_class
        classes = domain["classes"]
        cls_slot = new_slots.get("equipment_class")
        if cls_slot and cls_slot.status in ("invalid", "conflict", "unresolved", "candidate"):
            return
        if not cls_slot or cls_slot.status != "valid" or not cls_slot.value:
            if len(classes) == 0:
                if "equipment_class" not in new_slots:
                    new_slots["equipment_class"] = Slot("equipment_class")
                slot = new_slots["equipment_class"]
                if slot.status not in ("conflict", "invalid"):
                    slot.status = "invalid"
                    slot.value = None
                    slot.source = "system_candidate_resolution"
                    slot.validation_error = f"No feasible robot class for task '{task_type_key}'"
                return
            elif len(classes) == 1:
                bind_only_option("equipment_class", classes[0])
            else:
                # > 1 候选且未指定 -> 停止自动收敛
                return

        # Level 2: equipment_family
        cur_cls_val = str(new_slots["equipment_class"].value)
        cur_cls_id = self.kb._resolve_class_key(cur_cls_val)
        cls_node = next((c for c in classes if c["class_id"] == cur_cls_id), None)
        if not cls_node:
            return

        families = cls_node["families"]
        fam_slot = new_slots.get("equipment_family")
        if fam_slot and fam_slot.status in ("invalid", "conflict", "unresolved", "candidate"):
            return
        if not fam_slot or fam_slot.status != "valid" or not fam_slot.value:
            if len(families) == 0:
                if "equipment_family" not in new_slots:
                    new_slots["equipment_family"] = Slot("equipment_family")
                slot = new_slots["equipment_family"]
                if slot.status not in ("conflict", "invalid"):
                    slot.status = "invalid"
                    slot.value = None
                    slot.source = "system_candidate_resolution"
                    slot.validation_error = f"No feasible robot family under class '{cur_cls_id}' for task '{task_type_key}'"
                return
            elif len(families) == 1:
                bind_only_option("equipment_family", families[0])
            else:
                # > 1 候选且未指定 -> 停止自动收敛
                return

        # Level 3: equipment_type
        cur_fam_val = str(new_slots["equipment_family"].value)
        cur_fam_id = self.kb.resolve_robot_family_id(cur_fam_val, task_type_key)
        fam_node = next((f for f in families if f["family_id"] == cur_fam_id), None)
        if not fam_node:
            return

        variants = fam_node["variants"]
        type_slot = new_slots.get("equipment_type")
        if type_slot and type_slot.status in ("invalid", "conflict", "unresolved", "candidate"):
            return
        if not type_slot or type_slot.status != "valid" or not type_slot.value:
            if len(variants) == 0:
                if "equipment_type" not in new_slots:
                    new_slots["equipment_type"] = Slot("equipment_type")
                slot = new_slots["equipment_type"]
                if slot.status not in ("conflict", "invalid"):
                    slot.status = "invalid"
                    slot.value = None
                    slot.source = "system_candidate_resolution"
                    slot.validation_error = f"No feasible robot variant under family '{cur_fam_id}' for task '{task_type_key}'"
                return
            elif len(variants) == 1:
                bind_only_option("equipment_type", variants[0])
            else:
                # > 1 候选且未指定 -> 停止自动收敛
                return

        # Level 4: equipment_unit_id
        cur_type_val = str(new_slots["equipment_type"].value)
        var_node = next((v for v in variants if v["full_name"] == cur_type_val or v["variant_id"] == cur_type_val), None)
        if not var_node:
            return

        units = var_node["units"]
        unit_slot = new_slots.get("equipment_unit_id")
        if unit_slot and unit_slot.source == DEFERRED_UNIT_SOURCE and unit_slot.status == "missing":
            return
        if unit_slot and unit_slot.status in ("invalid", "conflict", "unresolved", "candidate"):
            return
        if not unit_slot or unit_slot.status != "valid" or not unit_slot.value:
            if len(units) == 0:
                if "equipment_unit_id" not in new_slots:
                    new_slots["equipment_unit_id"] = Slot("equipment_unit_id")
                slot = new_slots["equipment_unit_id"]
                if slot.status not in ("conflict", "invalid"):
                    slot.status = "invalid"
                    slot.value = None
                    slot.source = "system_candidate_resolution"
                    slot.validation_error = f"No fleet units configured for variant '{cur_type_val}'"
                return

            # For an imminent task, live status can resolve a choice among
            # units of the same model. Keep the configured choices available
            # for manual selection when there is no unique idle unit.
            if len(units) > 1 and self.kb._task_starts_within_runtime_window(task_state):
                units = [
                    unit for unit in units
                    if self.kb.check_runtime_availability(unit["unit_id"])["available"]
                ]
            if len(units) == 1:
                unit_info = units[0]
                if "equipment_unit_id" not in new_slots:
                    new_slots["equipment_unit_id"] = Slot("equipment_unit_id")
                unit_slot = new_slots["equipment_unit_id"]
                unit_slot.value = unit_info["unit_id"]
                unit_slot.status = "valid"
                unit_slot.source = "auto"
                unit_slot.raw_value = unit_info["unit_id"]
                unit_slot.confidence = 1.0
                unit_slot.validation_error = None

    def _handle_equipment_updates_in_transaction(
        self,
        updates: dict,
        new_slots: dict,
        allow_overwrite: bool,
    ) -> None:
        """统一处理机器人类别、系列、型号和单机编号的四级层级联动与依赖失效。"""
        import copy
        from src.slot_store import (
            ROBOT_CASCADE_DEPENDENCIES,
            reset_slot_to_missing,
            invalidate_robot_cascade_dependents,
        )

        EQUIPMENT_KEYS = (
            "equipment_class",
            "equipment_family",
            "equipment_type",
            "equipment_unit_id",
            "equipment_name",
        )

        equipment_updates = {}
        for key in EQUIPMENT_KEYS:
            val = updates.get(key)
            if isinstance(val, dict):
                if "value" in val and len(val) <= 4 and ("raw_value" in val or "source" in val or "confidence" in val):
                    val = val.get("value")
            if val not in (None, ""):
                if isinstance(val, str):
                    val = val.strip()
                equipment_updates[key] = val

        # 兼容旧设备规格输入: 如果没有 equipment_type，但提供了 equipment_specification（含 variant_id），映射为 equipment_type
        if "equipment_type" not in equipment_updates and "equipment_specification" in updates:
            spec_val = updates.get("equipment_specification")
            if isinstance(spec_val, dict) and "variant_id" in spec_val:
                vid = spec_val.get("variant_id")
                var_info = self.kb.get_rov(vid) if hasattr(self, "kb") and self.kb else None
                if var_info and var_info.get("full_name"):
                    equipment_updates["equipment_type"] = var_info.get("full_name")
                elif vid:
                    equipment_updates["equipment_type"] = vid

        if not equipment_updates:
            return

        # 保存 5 槽完整前置快照
        equipment_before = {
            k: copy.deepcopy(new_slots[k])
            for k in EQUIPMENT_KEYS
            if k in new_slots
        }

        task_type = valid_task_key(new_slots)

        def _unwrap(v):
            return v.get("value") if isinstance(v, dict) else v

        # 辅助函数：校验/推演失败时，原子回滚 new_slots 并标记目标 Slot
        def _rollback_and_fail(target_key: str, candidate_val: Any, error_msg: str, force_conflict: bool = False):
            for k in EQUIPMENT_KEYS:
                if k in equipment_before:
                    new_slots[k] = copy.deepcopy(equipment_before[k])
                elif k in new_slots:
                    del new_slots[k]

            prior_slot = equipment_before.get(target_key)
            has_prior_valid_value = (
                prior_slot is not None
                and prior_slot.status in ("valid", "conflict")
                and prior_slot.value is not None
            )
            if force_conflict or has_prior_valid_value:
                target_slot = copy.deepcopy(prior_slot) if prior_slot else Slot(slot_name=target_key)
                target_slot.status = "conflict"
                target_slot.candidate_value = candidate_val
                target_slot.validation_error = error_msg
                new_slots[target_key] = target_slot
            else:
                default_vtype = BASE_SLOT_TYPES.get(target_key, "string")
                target_slot = copy.deepcopy(prior_slot) if prior_slot else Slot(slot_name=target_key, value_type=default_vtype)
                target_slot.status = "invalid"
                target_slot.value = None
                target_slot.value_type = default_vtype
                target_slot.candidate_value = candidate_val
                target_slot.validation_error = error_msg
                new_slots[target_key] = target_slot

        if not task_type:
            # 仅在 task_type 为 missing 时尝试根据设备自动补全唯一关联的任务类型，不得强改 candidate 状态
            task_type_slot = new_slots.get("task_type_key")
            if not task_type_slot or task_type_slot.status == "missing" or task_type_slot.value is None:
                inferred_tt_key = None
                for key in ("equipment_unit_id", "equipment_name", "equipment_type", "equipment_family", "equipment_class"):
                    val = equipment_updates.get(key)
                    if val:
                        val_str = str(val.get("value") if isinstance(val, dict) else val)
                        resolved_unit = self.kb.resolve_robot_unit(val_str, None)
                        resolved_family = self.kb.resolve_robot_family(val_str, None) if not resolved_unit else None
                        cls_id = None
                        family_id = None
                        if resolved_unit:
                            robot = resolved_unit.get("robot") or {}
                            cls_id = robot.get("robot_class")
                            family_id = robot.get("family_id")
                        elif resolved_family:
                            cls_id = resolved_family.get("robot_class")
                            family_id = resolved_family.get("family_id")
                        elif key == "equipment_class":
                            cls_id = self.kb._resolve_class_key(val_str)

                        if cls_id or family_id:
                            families_cfg = self.kb.robot_fleet.get("robot_families", {}) or {}
                            matched = [
                                t_k
                                for t_k, t_c in self.kb.task_schemas.get("task_templates", {}).items()
                                if any(
                                    set(t_c.get("required_capabilities", []) or []).issubset(
                                        set(f_cfg.get("capabilities", []) or [])
                                    )
                                    for f_id, f_cfg in families_cfg.items()
                                    if isinstance(f_cfg, dict)
                                    and (
                                        (family_id and f_id == family_id)
                                        or (
                                            not family_id
                                            and cls_id
                                            and f_cfg.get("robot_class") == cls_id
                                        )
                                    )
                                )
                            ]
                            if len(matched) == 1:
                                inferred_tt_key = matched[0]
                                break

                if inferred_tt_key:
                    self._handle_task_type_update_in_transaction("task_type_key", inferred_tt_key, new_slots)
                    task_type = valid_task_key(new_slots)

        if not task_type:
            for target_key in (
                "equipment_unit_id",
                "equipment_name",
                "equipment_type",
                "equipment_family",
                "equipment_class",
            ):
                if target_key in equipment_updates:
                    _rollback_and_fail(
                        target_key,
                        equipment_updates[target_key],
                        "Task type must be confirmed before robot selection",
                    )
                    return

        # Conflict Fence
        if not allow_overwrite:
            highest_conflict_key = None
            highest_candidate_val = None
            highest_conflict_reason = None

            # 1. 检查 equipment_class
            cls_in = equipment_updates.get("equipment_class")
            if cls_in:
                active_cls_slot = equipment_before.get("equipment_class")
                if active_cls_slot and active_cls_slot.status in ("valid", "conflict") and active_cls_slot.value is not None:
                    res_cls_id = self.kb._resolve_class_key(str(cls_in))
                    active_cls_id = self.kb._resolve_class_key(str(active_cls_slot.value)) or str(active_cls_slot.value)
                    if res_cls_id and active_cls_id and res_cls_id != active_cls_id:
                        highest_conflict_key = "equipment_class"
                        highest_candidate_val = cls_in
                        highest_conflict_reason = f"Robot class '{cls_in}' conflicts with active valid class '{active_cls_slot.value}'"

            # 2. 检查 equipment_family (若 class 未冲突)
            if not highest_conflict_key:
                fam_in = equipment_updates.get("equipment_family")
                if fam_in:
                    active_fam_slot = equipment_before.get("equipment_family")
                    if active_fam_slot and active_fam_slot.status in ("valid", "conflict") and active_fam_slot.value is not None:
                        res_fam = self.kb.resolve_robot_family(str(fam_in), task_type)
                        if res_fam:
                            active_fam_id = self.kb.resolve_robot_family_id(str(active_fam_slot.value), task_type)
                            if res_fam.get("family_id") and active_fam_id and res_fam.get("family_id") != active_fam_id:
                                highest_conflict_key = "equipment_family"
                                highest_candidate_val = fam_in
                                highest_conflict_reason = f"Robot family '{fam_in}' conflicts with active valid family '{active_fam_slot.value}'"

            # 3. 检查 equipment_type (若 class/family 未冲突)
            if not highest_conflict_key:
                type_in = equipment_updates.get("equipment_type")
                if type_in and "equipment_unit_id" not in equipment_updates:
                    active_type_slot = equipment_before.get("equipment_type")
                    if active_type_slot and active_type_slot.status in ("valid", "conflict") and active_type_slot.value is not None:
                        res_var = self.kb.get_rov_for_task(str(type_in), task_type)
                        if res_var and res_var.get("full_name") != active_type_slot.value:
                            highest_conflict_key = "equipment_type"
                            highest_candidate_val = type_in
                            highest_conflict_reason = f"Robot variant '{type_in}' conflicts with active valid type '{active_type_slot.value}'"

            # 4. 检查 equipment_unit_id
            if not highest_conflict_key:
                unit_in = equipment_updates.get("equipment_unit_id")
                if unit_in:
                    active_unit_slot = equipment_before.get("equipment_unit_id")
                    if active_unit_slot and active_unit_slot.status in ("valid", "conflict") and active_unit_slot.value is not None:
                        res_unit = self.kb.resolve_robot_unit(str(unit_in), task_type)
                        if res_unit and res_unit.get("unit_id") != active_unit_slot.value:
                            highest_conflict_key = "equipment_unit_id"
                            highest_candidate_val = unit_in
                            highest_conflict_reason = f"Robot unit '{unit_in}' conflicts with active valid unit '{active_unit_slot.value}'"

            if highest_conflict_key:
                _rollback_and_fail(
                    highest_conflict_key,
                    highest_candidate_val,
                    highest_conflict_reason,
                    force_conflict=True,
                )
                return

        # 在沙盒中推演
        sandbox_slots = copy.deepcopy(new_slots)
        changed_parents = []

        # 1. equipment_class 更新
        class_update = equipment_updates.get("equipment_class")
        if class_update:
            resolved_class_id = self.kb._resolve_class_key(str(class_update))
            try:
                if not resolved_class_id:
                    classes = self.kb.list_robot_classes(task_type)
                    for c in classes:
                        if c.get("class_id") == class_update or c.get("display_name") == class_update:
                            resolved_class_id = c.get("class_id")
                            break

                if task_type:
                    allowed_classes = [c.get("class_id") for c in self.kb.list_robot_classes(task_type)]
                    if resolved_class_id not in allowed_classes:
                        resolved_class_id = None
            except RobotSelectionDataError as _err:
                _rollback_and_fail(
                    "equipment_class",
                    class_update,
                    f"{_err.error_code}: {_err}",
                )
                return

            if resolved_class_id:
                class_slot = sandbox_slots.get("equipment_class")
                old_class = (
                    class_slot.value
                    if class_slot and class_slot.status == "valid"
                    else None
                )
                if allow_overwrite and old_class and old_class != resolved_class_id:
                    changed_parents.append("equipment_class")
                self._apply_slot_update_in_transaction(
                    "equipment_class",
                    resolved_class_id,
                    sandbox_slots,
                    allow_overwrite,
                )
                sandbox_slots["equipment_class"].status = "valid"
            else:
                _rollback_and_fail(
                    "equipment_class",
                    class_update,
                    f"Robot class '{class_update}' is unknown or not allowed for task '{task_type}'",
                )
                return

        # 2. equipment_family 更新
        family_update = equipment_updates.get("equipment_family")
        resolved_family = None
        if family_update:
            resolved_family = self.kb.resolve_robot_family(str(family_update), task_type)
            if not resolved_family and not task_type:
                resolved_family = self.kb.resolve_robot_family(str(family_update), None)
            if resolved_family:
                explicit_class_in_turn = "equipment_class" in equipment_updates
                active_class_slot = sandbox_slots.get("equipment_class")
                active_class_val = (
                    active_class_slot.value
                    if active_class_slot and active_class_slot.status == "valid"
                    else None
                )
                active_class = self.kb._resolve_class_key(str(active_class_val)) if active_class_val else None
                target_class = resolved_family.get("robot_class")

                if explicit_class_in_turn and active_class and target_class != active_class:
                    f_slot = sandbox_slots.get("equipment_family") or Slot(slot_name="equipment_family")
                    f_slot.status = "invalid"
                    f_slot.value = None
                    f_slot.candidate_value = family_update
                    f_slot.validation_error = f"Family '{family_update}' does not belong to selected class '{active_class}'"
                    sandbox_slots["equipment_family"] = f_slot
                elif not allow_overwrite and active_class and target_class != active_class:
                    _rollback_and_fail(
                        "equipment_family",
                        family_update,
                        f"Family '{family_update}' conflicts with active class '{active_class}'",
                        force_conflict=True,
                    )
                    return
                else:
                    if active_class and active_class != target_class:
                        changed_parents.append("equipment_class")
                    self._apply_slot_update_in_transaction(
                        "equipment_class",
                        target_class,
                        sandbox_slots,
                        allow_overwrite,
                    )
                    sandbox_slots["equipment_class"].status = "valid"
                    family_slot = sandbox_slots.get("equipment_family")
                    current_family_id = (
                        self.kb.resolve_robot_family_id(str(family_slot.value), task_type)
                        if family_slot and family_slot.value and family_slot.status == "valid"
                        else None
                    )
                    if (
                        allow_overwrite
                        and current_family_id
                        and current_family_id != resolved_family.get("family_id")
                    ):
                        changed_parents.append("equipment_family")
                    self._apply_slot_update_in_transaction(
                        "equipment_family",
                        resolved_family.get("full_name", family_update),
                        sandbox_slots,
                        allow_overwrite,
                    )
                    sandbox_slots["equipment_family"].status = "valid"
            else:
                _rollback_and_fail(
                    "equipment_family",
                    family_update,
                    f"Unknown robot family '{family_update}' for task '{task_type}'",
                )
                return

        # 3. equipment_type (model_variant) 更新
        variant_update = equipment_updates.get("equipment_type")
        selected_variant = None
        if variant_update:
            active_fam_slot = sandbox_slots.get("equipment_family")
            active_family = (
                active_fam_slot.value
                if active_fam_slot and active_fam_slot.status == "valid"
                else None
            )
            active_fam_info = self.kb.resolve_robot_family(str(active_family), task_type) if active_family else None
            active_fam_id = active_fam_info.get("family_id") if active_fam_info else None

            # 全局解算 target variant
            selected_variant = self.kb.get_rov_for_task(
                str(variant_update),
                task_type,
                active_fam_id,
            )
            if not selected_variant:
                selected_variant = self.kb.get_rov_for_task(
                    str(variant_update),
                    task_type,
                    None,
                )
            if not selected_variant and not task_type:
                selected_variant = self.kb.get_rov_for_task(
                    str(variant_update),
                    None,
                    None,
                )
            if not selected_variant:
                selected_variant = self.kb.get_rov(str(variant_update))

            if selected_variant and task_type and not self.kb.robot_matches_task(selected_variant, task_type):
                selected_variant = None

            if selected_variant:
                robot_cls = selected_variant.get("robot_class")
                fam_id = selected_variant.get("family_id")
                fam_full = selected_variant.get("family_full_name")

                explicit_fam_in_turn = "equipment_family" in equipment_updates
                explicit_fam_id = (
                    resolved_family.get("family_id") if resolved_family else None
                )
                if explicit_fam_in_turn and explicit_fam_id and explicit_fam_id != fam_id:
                    t_slot = sandbox_slots.get("equipment_type") or Slot(slot_name="equipment_type")
                    t_slot.status = "invalid"
                    t_slot.value = None
                    t_slot.candidate_value = variant_update
                    t_slot.validation_error = f"Variant '{variant_update}' does not belong to selected family '{family_update}'"
                    sandbox_slots["equipment_type"] = t_slot

                    # 清理/作废旧下级槽位，防止形成跨类目混合状态
                    for key_to_clear in ("equipment_unit_id", "equipment_name"):
                        if key_to_clear in sandbox_slots:
                            s = sandbox_slots[key_to_clear]
                            s.value = None
                            s.status = "missing"
                            s.validation_error = None

                    for k in EQUIPMENT_KEYS:
                        if k in sandbox_slots:
                            new_slots[k] = sandbox_slots[k]
                    return
                elif not allow_overwrite and active_fam_id and active_fam_id != fam_id:
                    _rollback_and_fail(
                        "equipment_type",
                        variant_update,
                        f"Variant '{variant_update}' conflicts with active family '{active_family}'",
                        force_conflict=True,
                    )
                    return

                old_variant_slot = sandbox_slots.get("equipment_type")
                old_variant_val = (
                    old_variant_slot.value
                    if old_variant_slot and old_variant_slot.status == "valid"
                    else None
                )
                new_variant_val = selected_variant.get("full_name", variant_update)
                if allow_overwrite and old_variant_val and old_variant_val != new_variant_val:
                    changed_parents.append("equipment_type")
                self._apply_slot_update_in_transaction(
                    "equipment_class",
                    robot_cls,
                    sandbox_slots,
                    allow_overwrite,
                )
                sandbox_slots["equipment_class"].status = "valid"
                self._apply_slot_update_in_transaction(
                    "equipment_family",
                    fam_full,
                    sandbox_slots,
                    allow_overwrite,
                )
                sandbox_slots["equipment_family"].status = "valid"
                self._apply_slot_update_in_transaction(
                    "equipment_type",
                    new_variant_val,
                    sandbox_slots,
                    allow_overwrite,
                )
                sandbox_slots["equipment_type"].status = "valid"
            else:
                _rollback_and_fail(
                    "equipment_type",
                    variant_update,
                    f"Unknown model variant '{variant_update}'",
                )
                return

        # 4. equipment_unit_id / equipment_name 更新
        unit_update = (
            _unwrap(equipment_updates.get("equipment_unit_id"))
            or _unwrap(equipment_updates.get("equipment_name"))
        )
        if unit_update:
            variant_context = (
                selected_variant.get("full_name")
                if selected_variant
                else None
            )
            resolved_unit = self.kb.resolve_robot_unit(
                str(unit_update),
                task_type,
                str(variant_context) if variant_context else None,
            )
            if not resolved_unit and not task_type:
                resolved_unit = self.kb.resolve_robot_unit(
                    str(unit_update),
                    None,
                )

            if not resolved_unit:
                unit_raw = None
                raw_item = updates.get("equipment_unit_id") or updates.get("equipment_name")
                if isinstance(raw_item, dict):
                    unit_raw = raw_item.get("raw_value")
                if unit_raw and isinstance(unit_raw, str) and unit_raw != str(unit_update):
                    resolved_unit = self.kb.resolve_robot_unit(
                        str(unit_raw),
                        task_type,
                        str(variant_context) if variant_context else None,
                    )
                    if not resolved_unit and not task_type:
                        resolved_unit = self.kb.resolve_robot_unit(
                            str(unit_raw),
                            None,
                        )

            if not resolved_unit and hasattr(self.kb, "resolve_robot_unit_from_text") and getattr(self, "conversation_history", None):
                last_user_msg = next((m.get("content") for m in reversed(self.conversation_history) if isinstance(m, dict) and m.get("role") == "user"), "")
                if last_user_msg:
                    resolved_unit = self.kb.resolve_robot_unit_from_text(last_user_msg, task_type)

            if resolved_unit and task_type and not self.kb.robot_matches_task(resolved_unit.get("robot"), task_type):
                resolved_unit = None

            if resolved_unit:
                unit_variant = resolved_unit["robot"]
                unit_robot_cls = unit_variant.get("robot_class")
                unit_fam_id = unit_variant.get("family_id")
                unit_fam_full = unit_variant.get("family_full_name")
                unit_vid = unit_variant.get("variant_id")
                unit_variant_full = unit_variant.get("full_name")

                explicit_class_in_turn = equipment_updates.get("equipment_class")
                explicit_family_in_turn = equipment_updates.get("equipment_family")
                explicit_type_in_turn = equipment_updates.get("equipment_type")

                explicit_cls_mismatch = (
                    explicit_class_in_turn is not None
                    and self.kb._resolve_class_key(str(explicit_class_in_turn)) != unit_robot_cls
                )
                explicit_fam_mismatch = False
                if explicit_family_in_turn is not None:
                    explicit_fam_resolved = self.kb.resolve_robot_family_id(str(explicit_family_in_turn), task_type)
                    explicit_fam_mismatch = (
                        explicit_fam_resolved is not None
                        and explicit_fam_resolved != unit_fam_id
                    )
                explicit_type_mismatch = False
                if explicit_type_in_turn is not None:
                    exp_v = self.kb.get_rov(str(explicit_type_in_turn))
                    exp_vid = exp_v.get("variant_id") if exp_v else explicit_type_in_turn
                    if exp_vid and exp_vid != unit_vid:
                        explicit_type_mismatch = True

                parent_mismatch = explicit_cls_mismatch or explicit_fam_mismatch or explicit_type_mismatch

                if parent_mismatch:
                    _rollback_and_fail(
                        "equipment_unit_id",
                        unit_update,
                        f"Unit '{unit_update}' belongs to variant '{unit_variant_full}' but explicitly selected parent is mismatched",
                    )
                    return

                # 四级组合权威校验
                try:
                    self.kb.validate_static_robot_selection(
                        unit_robot_cls,
                        unit_fam_id,
                        unit_variant_full,
                        resolved_unit["unit_id"],
                        task_type,
                    )
                except RobotSelectionDataError as _v_exc:
                    _rollback_and_fail(
                        "equipment_unit_id",
                        unit_update,
                        f"{_v_exc.error_code}: {_v_exc}",
                        force_conflict=True,
                    )
                    return

                # 四级校验通过，更新 sandbox
                self._apply_slot_update_in_transaction(
                    "equipment_class",
                    unit_robot_cls,
                    sandbox_slots,
                    allow_overwrite,
                )
                sandbox_slots["equipment_class"].status = "valid"
                self._apply_slot_update_in_transaction(
                    "equipment_family",
                    unit_fam_full,
                    sandbox_slots,
                    allow_overwrite,
                )
                sandbox_slots["equipment_family"].status = "valid"
                self._apply_slot_update_in_transaction(
                    "equipment_type",
                    unit_variant_full,
                    sandbox_slots,
                    allow_overwrite,
                )
                sandbox_slots["equipment_type"].status = "valid"
                self._apply_slot_update_in_transaction(
                    "equipment_unit_id",
                    resolved_unit["unit_id"],
                    sandbox_slots,
                    allow_overwrite,
                )
                sandbox_slots["equipment_unit_id"].status = "valid"
                if "equipment_name" in sandbox_slots:
                    self._apply_slot_update_in_transaction(
                        "equipment_name",
                        resolved_unit.get("display_name", resolved_unit["unit_id"]),
                        sandbox_slots,
                        allow_overwrite,
                    )
                    sandbox_slots["equipment_name"].status = "valid"
            else:
                _rollback_and_fail(
                    "equipment_unit_id",
                    unit_update,
                    f"Unknown fleet unit '{unit_update}'",
                )
                return

        # 执行层级依赖失效
        robot_cascade_preserve_keys = set(equipment_updates.keys())
        if "payload" in updates:
            robot_cascade_preserve_keys.add("payload")
        if changed_parents:
            invalidate_robot_cascade_dependents(
                sandbox_slots,
                changed_parents,
                preserve_keys=robot_cascade_preserve_keys,
            )
            unit_slot = sandbox_slots.get("equipment_unit_id")
            if not (
                unit_slot
                and unit_slot.status == "valid"
                and unit_slot.value not in (None, "")
            ):
                self.slot_store.validation_result = None

        # 事务生效
        for k in EQUIPMENT_KEYS:
            if k in sandbox_slots:
                new_slots[k] = sandbox_slots[k]
        if changed_parents and "payload" in sandbox_slots:
            new_slots["payload"] = sandbox_slots["payload"]

        # 若当前 task_type_key 为空，且设备类别已推导确定，自动推导唯一的关联任务类型
        cur_tt_slot = new_slots.get("task_type_key")
        if not cur_tt_slot or cur_tt_slot.status != "valid" or not cur_tt_slot.value:
            eq_cls_slot = new_slots.get("equipment_class")
            if eq_cls_slot and eq_cls_slot.status == "valid" and eq_cls_slot.value:
                cls_id = self.kb._resolve_class_key(str(eq_cls_slot.value))
                if cls_id:
                    families_cfg = self.kb.robot_fleet.get("robot_families", {}) or {}
                    matched_templates = [
                        t_key
                        for t_key, t_cfg in self.kb.task_schemas.get("task_templates", {}).items()
                        if any(
                            set(t_cfg.get("required_capabilities", []) or []).issubset(
                                set(f_cfg.get("capabilities", []) or [])
                            )
                            for f_cfg in families_cfg.values()
                            if isinstance(f_cfg, dict) and f_cfg.get("robot_class") == cls_id
                        )
                    ]
                    if len(matched_templates) == 1:
                        inferred_key = matched_templates[0]
                        self._handle_task_type_update_in_transaction("task_type_key", inferred_key, new_slots)


    def _resolve_task_type_target(self, key: str, value: object) -> str | None:
        """Resolve either task selector field through one authoritative rule."""
        if not isinstance(value, str):
            return None
        task_type_map = self.kb.get_task_type_map()
        templates = self.kb.task_schemas.get("task_templates", {})

        if value in task_type_map:
            return task_type_map[value]
        if key == "task_type_key" and value in templates:
            return str(value)
        return None

    def _task_transition_shared_field_keys(
        self,
        current_task_type_key: str,
        target_task_type_key: str,
    ) -> set[str]:
        """Return schema facts that are safe to inherit across a task switch.

        A matching key is not enough: both schemas must declare the same field
        contract.  Task-specific payload and robot selectors are always
        re-evaluated in the target domain even though their YAML keys match.
        """
        current_by_key = {
            str(field.get("key")): field
            for field in self.builder.get_schema(current_task_type_key, self.mode)
            if isinstance(field, dict) and field.get("key")
        }
        target_by_key = {
            str(field.get("key")): field
            for field in self.builder.get_schema(target_task_type_key, self.mode)
            if isinstance(field, dict) and field.get("key")
        }
        ignored_contract_keys = {"label"}

        def comparable(field: dict) -> dict:
            return {
                key: copy.deepcopy(value)
                for key, value in field.items()
                if key not in ignored_contract_keys
            }

        return {
            key
            for key in current_by_key.keys() & target_by_key.keys()
            if key not in TASK_TRANSITION_NON_INHERITED_FIELDS
            and current_by_key[key].get("type") not in {"auto", "fixed"}
            and target_by_key[key].get("type") not in {"auto", "fixed"}
            and comparable(current_by_key[key]) == comparable(target_by_key[key])
        }

    def _build_task_transition_state(
        self,
        current_state: dict,
        current_task_type_key: str,
        target_task_type_key: str,
    ) -> dict:
        """Project current facts into one clean target-task evaluation view."""
        shared_keys = self._task_transition_shared_field_keys(
            current_task_type_key,
            target_task_type_key,
        )
        target_state = {
            key: copy.deepcopy(value)
            for key, value in current_state.items()
            if key in shared_keys and value is not None
        }
        target_state["task_type_key"] = target_task_type_key
        return target_state

    def _build_post_update_evaluation_context(
        self,
        new_slots: dict,
        target_task_type_key: str,
        base_state: dict,
        extraction: dict,
        *,
        transition_state_active: bool,
    ) -> tuple[dict, dict]:
        """Project same-turn robot selectors into an isolated evaluation view.

        Dynamic schema values (notably payload) depend on the selected Variant.
        Reuse the KnowledgeBase static tuple authority to derive a canonical
        Class -> Family -> Variant -> Unit view before normalizing dependent
        fields.  The real transaction and its specialized equipment handler
        are not mutated or invoked here.
        """
        sandbox_slots = copy.deepcopy(new_slots)
        if transition_state_active:
            self._clear_non_inherited_transition_slots(sandbox_slots)

        task_slot = sandbox_slots.get("task_type_key")
        if task_slot is None:
            task_slot = Slot("task_type_key", value_type="string")
            sandbox_slots["task_type_key"] = task_slot
        task_slot.value = target_task_type_key
        task_slot.status = "valid"
        task_slot.candidate_value = None
        task_slot.validation_error = None

        # The transition discovery pass may already have normalized safe
        # shared facts (for example water_depth/start_time) that are not yet
        # committed to ``new_slots``.  Materialize those facts only inside the
        # evaluation sandbox so the robot feasibility domain sees the same
        # target-task context that dependent fields will use.
        for key, value in base_state.items():
            if key == "task_type_key" or value is None:
                continue
            slot = sandbox_slots.get(key)
            if slot is None:
                slot = Slot(key, value_type=BASE_SLOT_TYPES.get(key, "string"))
                sandbox_slots[key] = slot
            if slot.status not in ("missing", "valid"):
                continue
            slot.value = copy.deepcopy(value)
            slot.status = "valid"
            slot.candidate_value = None
            slot.validation_error = None

        equipment_updates: dict[str, dict[str, Any]] = {}
        for candidate in extraction.get("slot_candidates", []):
            if not isinstance(candidate, dict):
                continue
            key = str(candidate.get("canonical_key") or "")
            if key == "equipment_model":
                key = "equipment_type"
            if key not in ROBOT_CASCADE_FIELDS and key != "equipment_name":
                continue
            value = candidate.get("normalized_value")
            if value is None or value == "":
                continue
            equipment_updates[key] = {
                "value": value,
                "raw_value": candidate.get("raw_value", value),
                "confidence": candidate.get("confidence", 1.0),
                "source": self._source_for_resolution_method(
                    candidate.get("resolution_method")
                ),
            }

        projected_equipment = False
        if equipment_updates:
            projected_equipment = self._project_equipment_updates_for_evaluation(
                equipment_updates,
                sandbox_slots,
                target_task_type_key,
            )

        effective_state = {
            key: copy.deepcopy(slot.value)
            for key, slot in sandbox_slots.items()
            if slot.status == "valid" and slot.value is not None
        }
        # Safe shared values extracted in the discovery pass have not yet been
        # committed to sandbox_slots; overlay them for target-schema catalogs.
        effective_state.update(copy.deepcopy(base_state))
        effective_state["task_type_key"] = target_task_type_key

        if equipment_updates:
            # A failed same-turn robot selector must not silently fall back to
            # the previous robot when evaluating its dependent payload.
            for key in (*ROBOT_CASCADE_FIELDS, "equipment_name"):
                effective_state.pop(key, None)
            if projected_equipment:
                for key in (*ROBOT_CASCADE_FIELDS, "equipment_name"):
                    slot = sandbox_slots.get(key)
                    if slot and slot.status == "valid" and slot.value is not None:
                        effective_state[key] = copy.deepcopy(slot.value)

        return sandbox_slots, effective_state

    def _project_equipment_updates_for_evaluation(
        self,
        updates: dict,
        sandbox_slots: dict,
        task_type_key: str,
    ) -> bool:
        """Purely project a canonical robot lineage for dynamic-value lookup.

        This is intentionally not the mutating equipment handler.  It invokes
        the same KnowledgeBase static tuple authority on an isolated state and
        materializes only its canonical result, keeping the real equipment
        handler as the single transaction commit path.
        """
        selection_state: dict[str, Any] = {"task_type_key": task_type_key}

        def value_of(value: Any) -> Any:
            return value.get("value") if isinstance(value, dict) else value

        for key in ROBOT_CASCADE_FIELDS:
            value = value_of(updates.get(key))
            if value not in (None, ""):
                selection_state[key] = value
        if "equipment_unit_id" not in selection_state:
            equipment_name = value_of(updates.get("equipment_name"))
            if equipment_name not in (None, ""):
                selection_state["equipment_unit_id"] = equipment_name

        if len(selection_state) == 1:
            return False
        try:
            canonical = self.kb.validate_robot_selection_from_task_state(
                selection_state,
                require_unit=False,
            )
        except (RobotSelectionDataError, TypeError, ValueError):
            return False
        if not isinstance(canonical, dict):
            return False

        # The canonical result describes the deepest explicitly selected
        # level.  Any older descendant not present in that result belongs to
        # the previous selection and must not constrain dynamic values in this
        # evaluation sandbox (for example, Class-only AUV after an old ROV).
        for key in (*ROBOT_CASCADE_FIELDS, "equipment_name"):
            slot = sandbox_slots.get(key)
            if slot is not None and slot.source != DEFERRED_UNIT_SOURCE:
                reset_slot_to_missing(
                    slot,
                    source="evaluation_projection",
                )

        canonical_values = {
            "equipment_class": canonical.get("robot_class"),
            "equipment_family": canonical.get("family_name"),
            "equipment_type": canonical.get("equipment_type")
            or canonical.get("variant_name"),
            "equipment_unit_id": canonical.get("unit_id"),
            "equipment_name": canonical.get("unit_display_name"),
        }
        for key, value in canonical_values.items():
            if value is None or value == "":
                continue
            slot = sandbox_slots.get(key)
            if slot is None:
                slot = Slot(key, value_type=BASE_SLOT_TYPES.get(key, "string"))
                sandbox_slots[key] = slot
            slot.value = copy.deepcopy(value)
            slot.status = "valid"
            slot.candidate_value = None
            slot.validation_error = None

        # A Class- or Family-only selector can still have exactly one feasible
        # descendant chain.  Collapse that chain now, while still operating on
        # the isolated sandbox, so payload and other dynamic catalogs are
        # evaluated against the same final Variant that the real transaction
        # will auto-bind later.
        self._auto_collapse_robot_cascade(sandbox_slots)
        return True

    @staticmethod
    def _dynamic_allowed_schema_keys(field_defs: list[dict]) -> set[str]:
        """Fields whose allowed values depend on the finalized robot tuple."""
        dynamic_refs = {
            "supported_payloads",
            "onboard_payloads",
            "all_payloads",
        }
        result: set[str] = set()
        for field in field_defs:
            if not isinstance(field, dict) or not field.get("key"):
                continue
            ref = str(field.get("allowed_values_ref") or "")
            if ref in dynamic_refs or ref.startswith("payload_options."):
                result.add(str(field["key"]))
        return result

    @staticmethod
    def _clear_non_inherited_transition_slots(new_slots: dict) -> None:
        """Remove stale task-specific facts before target-task updates apply."""
        for key in TASK_TRANSITION_NON_INHERITED_FIELDS:
            slot = new_slots.get(key)
            if slot is not None:
                reset_slot_to_missing(
                    slot,
                    source="task_type_change_invalidation",
                )

    def _normalize_transition_discovery_candidates(
        self,
        extraction: dict,
        target_task_type_key: str,
        base_state: dict,
        shared_keys: set[str],
    ) -> tuple[dict, set[str]]:
        """Normalize safe first-pass siblings before building target catalogs.

        Touched keys are returned separately so an invalid new value can evict
        a stale inherited fact rather than leaving it to constrain the target
        robot domain.
        """
        raw_updates: dict[str, object] = {}
        for candidate in extraction.get("slot_candidates", []):
            if not isinstance(candidate, dict):
                continue
            key = str(candidate.get("canonical_key") or "")
            if key in shared_keys:
                raw_updates[key] = candidate.get("normalized_value")
        if not raw_updates:
            return {}, set()

        normalized = self.normalizer.normalize_updates_with_failures(
            raw_updates,
            self.builder.get_schema(target_task_type_key, self.mode),
            base_state,
            lambda field_def, state: self.builder._resolve_allowed(
                field_def,
                target_task_type_key,
                state,
            ),
        )
        return normalized.normalized_updates, set(raw_updates)

    @staticmethod
    def _merge_task_transition_extractions(
        initial: dict,
        target: dict,
        shared_keys: set[str] | None = None,
    ) -> dict:
        """Merge a selector-discovery pass with a target-schema pass.

        Target-schema ordinary fields and list mutations are authoritative.
        Task selectors from both passes are retained so the shared preflight
        can reject category or concrete-operation disagreement instead of
        silently choosing whichever extraction happened last.
        """
        initial = initial if isinstance(initial, dict) else {}
        target = target if isinstance(target, dict) else {}
        selector_keys = {"task_type", "task_type_key"}
        initial_candidates = [
            copy.deepcopy(candidate)
            for candidate in initial.get("slot_candidates", [])
            if isinstance(candidate, dict)
        ]
        target_candidates = [
            copy.deepcopy(candidate)
            for candidate in target.get("slot_candidates", [])
            if isinstance(candidate, dict)
        ]
        initial_selectors = [
            candidate
            for candidate in initial_candidates
            if candidate.get("canonical_key") in selector_keys
        ]
        target_selectors = [
            candidate
            for candidate in target_candidates
            if candidate.get("canonical_key") in selector_keys
        ]
        target_ordinary = [
            candidate
            for candidate in target_candidates
            if candidate.get("canonical_key") not in selector_keys
        ]
        target_ordinary_keys = {
            str(candidate.get("canonical_key"))
            for candidate in target_ordinary
        }
        candidates = [
            candidate
            for candidate in initial_candidates
            if candidate.get("canonical_key") in (shared_keys or set())
            and str(candidate.get("canonical_key")) not in target_ordinary_keys
        ]
        candidates.extend(target_ordinary)
        for selector_key in ("task_type", "task_type_key"):
            first = [
                candidate
                for candidate in initial_selectors
                if candidate.get("canonical_key") == selector_key
            ]
            second = [
                candidate
                for candidate in target_selectors
                if candidate.get("canonical_key") == selector_key
            ]
            def unique_values(items: list[dict]) -> list[object]:
                values: list[object] = []
                for item in items:
                    value = item.get("normalized_value")
                    if not any(value == existing for existing in values):
                        values.append(value)
                return values

            first_values = unique_values(first)
            second_values = unique_values(second)
            if first and second and first_values != second_values:
                candidates.extend([*first, *second])
            else:
                candidates.extend(second or first)
        return {
            "slot_candidates": candidates,
            **({"rejected_device": list(target["rejected_device"])} if target.get("rejected_device") else {}),
            "list_mutations": copy.deepcopy(
                target.get("list_mutations", [])
                if isinstance(target.get("list_mutations", []), list)
                else []
            ),
            "unresolved": copy.deepcopy(
                target.get("unresolved", [])
                if isinstance(target.get("unresolved", []), list)
                else []
            ),
        }

    @staticmethod
    def _task_selector_updates_from_extraction(
        extraction: dict,
    ) -> tuple[dict[str, object], str | None]:
        """Return task selectors, rejecting duplicate values in one result."""
        updates: dict[str, object] = {}
        for candidate in extraction.get("slot_candidates", []):
            if not isinstance(candidate, dict):
                continue
            key = candidate.get("canonical_key")
            if key not in TASK_SELECTION_FIELDS:
                continue
            value = candidate.get("normalized_value")
            if not isinstance(value, str) or not value.strip():
                return {}, "任务类型字段必须是非空字符串，请重新指定任务类型。"
            value = value.strip()
            if key in updates and updates[key] != value:
                return {}, "同轮具体任务类型互相冲突，请只指定一种任务操作。"
            updates[str(key)] = value
        return updates, None

    def _resolve_task_type_update_context(
        self,
        updates: dict,
        new_slots: dict,
    ) -> tuple[str | None, str | None, bool, str | None]:
        """Preflight task selectors and choose the schema for sibling updates.

        A reserved task ID locks the category, but does not turn ordinary
        sibling updates into an all-or-nothing operation. In that case sibling
        values are evaluated against the current task schema. Conflicting task
        selectors are different: there is no authoritative target schema, so
        the turn must stop before any field is mutated.
        """
        current_task_type_key = valid_task_key(new_slots)
        resolved_targets = {
            target
            for key in ("task_type", "task_type_key")
            if key in updates
            for target in [self._resolve_task_type_target(key, updates[key])]
            if target is not None
        }
        if len(resolved_targets) > 1:
            logger.warning(
                "[DialogueManager] Rejecting conflicting task type targets: %s",
                sorted(resolved_targets),
            )
            return (
                None,
                current_task_type_key,
                False,
                "同轮任务类型信息互相冲突，请只指定一个任务类型。",
            )

        task_type_map = self.kb.get_task_type_map()
        concrete_task_values = {
            value
            for key in ("task_type", "task_type_key")
            if key in updates
            for value in [updates[key]]
            if isinstance(value, str) and value in task_type_map
        }
        if len(concrete_task_values) > 1:
            logger.warning(
                "[DialogueManager] Rejecting conflicting concrete task values: %s",
                sorted(concrete_task_values),
            )
            return (
                None,
                current_task_type_key,
                False,
                "同轮具体任务类型互相冲突，请只指定一种任务操作。",
            )

        pending_task_type_key = (
            next(iter(resolved_targets)) if resolved_targets else None
        )
        existing_task_id = new_slots.get("task_id")
        task_type_change_locked = bool(
            pending_task_type_key
            and current_task_type_key
            and pending_task_type_key != current_task_type_key
            and existing_task_id
            and existing_task_id.status == "valid"
            and existing_task_id.value
        )
        effective_task_type_key = (
            current_task_type_key
            if task_type_change_locked
            else (pending_task_type_key or current_task_type_key)
        )
        return (
            pending_task_type_key,
            effective_task_type_key,
            task_type_change_locked,
            None,
        )

    @staticmethod
    def _record_task_type_update_error(new_slots: dict, message: str) -> None:
        slot = new_slots.get("task_type_key")
        if slot is None:
            slot = Slot("task_type_key")
            new_slots["task_type_key"] = slot
        slot.validation_error = message

    def _handle_task_type_update_in_transaction(self, key: str, value: str, new_slots: dict):
        task_type_map = self.kb.get_task_type_map()
        templates = self.kb.task_schemas.get("task_templates", {})
        target_key = self._resolve_task_type_target(key, value)

        existing_task_id = new_slots.get("task_id")
        old_task_type_slot = new_slots.get("task_type_key")
        old_task_type_key = (
            old_task_type_slot.value
            if old_task_type_slot
            and old_task_type_slot.status == "valid"
            and old_task_type_slot.value is not None
            else None
        )

        # 如果已有 valid 的 task_id，禁止原地跨类别修改任务类型 (Lock task category)
        if existing_task_id and existing_task_id.status == "valid" and existing_task_id.value:
            if target_key and old_task_type_key and target_key != old_task_type_key:
                err_msg = f"任务编号已锁定 ({existing_task_id.value})，无法直接修改任务类别。如需更换类别，请先取消或新建任务。"
                logger.warning(
                    "[DialogueManager] Rejecting task category modification from %s to %s because task_id %s is already locked.",
                    old_task_type_key,
                    target_key,
                    existing_task_id.value,
                )
                if "task_type_key" in new_slots:
                    new_slots["task_type_key"].validation_error = err_msg
                return

        if target_key:
            if value in task_type_map:
                new_slots["task_type"].value = value
                new_slots["task_type"].status = "valid"
                new_slots["task_type_key"].value = target_key
                new_slots["task_type_key"].status = "valid"
            elif key == "task_type_key" and value in templates:
                new_slots["task_type_key"].value = value
                new_slots["task_type_key"].status = "valid"
                values = templates[value].get("task_type_values", [])
                if len(values) == 1:
                    new_slots["task_type"].value = values[0]
                    new_slots["task_type"].status = "valid"

        if target_key:
            required_fields = self.builder.get_schema(target_key, self.mode)
            schema_keys = {f["key"] for f in required_fields}

            # A candidate/conflict/invalid/unresolved robot selector belongs
            # to the task context in which it was produced.  When the task
            # type actually changes, it must not block the new task's
            # admission-domain collapse.  Keep valid committed selectors for
            # the normal cross-task admission check; clear only the first
            # non-effective selector and its dependent suffix.
            if target_key != old_task_type_key:
                from .slot_store import (
                    invalidate_robot_cascade_dependents,
                    reset_slot_to_missing,
                )

                for selector_key in (
                    "equipment_class",
                    "equipment_family",
                    "equipment_type",
                    "equipment_unit_id",
                ):
                    selector_slot = new_slots.get(selector_key)
                    if not selector_slot or selector_slot.status not in {
                        "candidate",
                        "conflict",
                        "invalid",
                        "unresolved",
                    }:
                        continue
                    invalidate_robot_cascade_dependents(
                        new_slots,
                        [selector_key],
                    )
                    reset_slot_to_missing(
                        selector_slot,
                        source="task_type_change_invalidation",
                    )
                    if selector_key == "equipment_unit_id":
                        equipment_name_slot = new_slots.get("equipment_name")
                        if equipment_name_slot is not None:
                            reset_slot_to_missing(
                                equipment_name_slot,
                                source="task_type_change_invalidation",
                            )
                    break

            # Clean up old dynamic slots in new_slots that do not belong to BASE_SLOT_TYPES, schema_keys, or ALLOWED_INTERNAL_SLOTS
            from .slot_store import BASE_SLOT_TYPES, ALLOWED_INTERNAL_SLOTS
            to_remove = [
                k for k in list(new_slots.keys())
                if k not in BASE_SLOT_TYPES and k not in schema_keys and k not in ALLOWED_INTERNAL_SLOTS
            ]
            for k in to_remove:
                del new_slots[k]

            for f in required_fields:
                fkey = f["key"]
                ftype = f.get("type", "string")
                if fkey not in new_slots:
                    new_slots[fkey] = Slot(slot_name=fkey, value_type=ftype)
                else:
                    new_slots[fkey].value_type = ftype

            self._auto_collapse_robot_cascade(new_slots, allow_overwrite=True)

    def _handle_rov_description_in_transaction(self, description: str, new_slots: dict):
        all_rovs = self.kb.get_all_rovs()
        task_type_key = valid_task_key(new_slots)
        candidates = self.extractor.resolve_rov_description(
            description, all_rovs, task_type_key
        )
        self._pending_rov_candidates = candidates
        if candidates:
            new_slots["_rov_candidates"].value = [
                {"model": r["model"], "full_name": r["full_name"],
                 "category": r["category"], "available": True}
                for r in candidates[:3]
            ]
            new_slots["_rov_candidates"].status = "valid"

    def _normalize_and_validate_in_transaction(
        self,
        new_slots: dict,
        task_type_key: str | None,
        skip_schema_keys: set[str] | frozenset[str] | None = None,
        *, mode: str | None = None, unique_matches=None,
    ):
        if not task_type_key:
            return

        schema = self.builder.get_schema(task_type_key, mode or self.mode)

        for field_def in schema:
            key = field_def["key"]
            if skip_schema_keys and key in skip_schema_keys:
                continue
            ftype = field_def["type"]
            slot = new_slots.get(key)
            if not slot or slot.status in ("conflict", "invalid") or key.startswith("equipment_"):
                continue

            target_val = slot.candidate_value if slot.candidate_value is not None else slot.value
            if target_val is None or (isinstance(target_val, list) and len(target_val) == 0):
                if isinstance(target_val, list) and len(target_val) == 0 and slot.status != "conflict":
                    slot.status = "missing"
                continue

            temp_state = {
                state_key: (
                    state_slot.candidate_value
                    if state_slot.candidate_value is not None
                    else state_slot.value
                )
                for state_key, state_slot in new_slots.items()
                if (
                    state_slot.status not in ("invalid", "missing")
                    and (
                        state_slot.value is not None
                        or state_slot.candidate_value is not None
                    )
                    # Robot hierarchy fields are authoritative only after the
                    # dedicated equipment handler marks them valid.  A
                    # restored candidate/conflict must not influence dynamic
                    # payload or other schema candidate normalization.
                    and (
                        not state_key.startswith("equipment_")
                        or state_slot.status == "valid"
                    )
                )
            }

            allowed = self.builder._resolve_allowed(field_def, task_type_key, temp_state)
            if allowed:
                raw = target_val
                if ftype == "list":
                    normalized = self.normalizer.normalize(raw, allowed, ftype)
                else:
                    normalized = self.normalizer.normalize(str(raw), allowed, ftype)

                if normalized is not None:
                    slot.value = normalized
                    slot.candidate_value = None
                    slot.status = "valid"
                    if key != "payload" or slot.validation_error is None:
                        slot.validation_error = None
                else:
                    slot.status = "invalid"
                    slot.candidate_value = raw
                    slot.validation_error = f"Value '{raw}' could not be normalized to allowed options: {allowed}"
            else:
                if ftype == "datetime":
                    val_str = str(target_val)
                    normalized_time = self.builder._validate_datetime(val_str)
                    if normalized_time is not None:
                        slot.value = normalized_time
                        slot.candidate_value = None
                        slot.status = "valid"
                        slot.validation_error = None
                    else:
                        slot.status = "invalid"
                        slot.candidate_value = target_val
                        slot.validation_error = f"Invalid datetime format: {val_str}. Expected YYYY-MM-DDTHH:MM:SS"
                elif ftype == "coord":
                    coord = self.builder._validate_coord(target_val)
                    if coord:
                        slot.value = coord
                        slot.candidate_value = None
                        slot.status = "valid"
                        slot.validation_error = None
                    else:
                        slot.status = "invalid"
                        slot.candidate_value = target_val
                        slot.validation_error = f"Invalid coordinate format: {target_val}"
                elif ftype == "number":
                    num = self.builder._validate_number(target_val)
                    if num is not None:
                        slot.value = num
                        slot.candidate_value = None
                        slot.status = "valid"
                        slot.validation_error = None
                    else:
                        slot.status = "invalid"
                        slot.candidate_value = target_val
                        slot.validation_error = f"Invalid number: {target_val}"
                else:
                    slot.value = target_val
                    slot.candidate_value = None
                    slot.status = "valid"
                    slot.validation_error = None

        # Non-equipment facts become authoritative only after normalization.
        # Equipment updates are validated and promoted inside the dedicated
        # four-level handler.  Never scan/promote arbitrary equipment
        # candidates here: a restored candidate is pending user confirmation,
        # not a value submitted by this transaction.
        # Recompute the robot domain now so water_depth/start_time/payload from
        # this same transaction can participate in candidate convergence.
        self._auto_collapse_robot_cascade(new_slots, allow_overwrite=True, unique_matches=unique_matches)


        # 字段自身的格式/候选合法性与任务组合约束是两类状态：
        # 例如“水深 600m”和“最大水深 500m 的设备”均可被正确录入，
        # 但二者组合会触发硬约束。硬约束由对话阶段 blocked_hard 管理，
        # 不能把已合法录入的关联字段重新标记为 invalid，否则前端会误报缺失。

    def _resolve_pending_oilfield_confirmation(
        self,
        user_message: str,
        request_id: str = "req_default",
        pending_action: str | None = None,
        subject_text: str | None = None,
    ) -> str | None:
        pending_slot = self.slot_store.slots.get("pending_oilfield_name")
        if not pending_slot or not pending_slot.value or pending_slot.status != "valid":
            return None
        direct_area = self.oilfield_linker.explicit_area(user_message)
        if direct_area.get("oilfield_name"):
            direct_match = self.oilfield_linker.link(direct_area["oilfield_name"], direct_area.get("oilfield_coordinates"))
            if direct_match.status == "accepted" and direct_match.standard_name:
                self._commit_internal_slot_values({}, clear_keys=("pending_oilfield_name", "pending_oilfield_candidates"))
                return None
        if pending_action == "reject" or (
            pending_action is None and self._user_cancelled_oilfield(user_message)
        ):
            oil_slot = self.slot_store.slots.get("oilfield_name")
            clear_oil = ("oilfield_name", "oilfield_entity_id") if (not oil_slot or oil_slot.status != "valid") else ()
            self._commit_internal_slot_values(
                {},
                clear_keys=(
                    "pending_oilfield_name",
                    "pending_oilfield_candidates",
                    *clear_oil,
                ),
            )
            self._rebuild_cache()
            return "已取消当前待确认油田名称，请提供标准的油田名称（例如：流花11-1油田、陵水17-2油田等），或补充油田坐标。"


        if pending_action not in {"confirm", None}:
            return None
        if pending_action is None and not self._user_confirmed_oilfield(user_message):
            return None

        candidate = self._top_pending_oilfield_candidate(subject_text or user_message)
        if not candidate:
            return self._build_pending_oilfield_reply()

        confirmed_name = candidate.get("name")
        self._commit_internal_slot_values(
            {
                "oilfield_name": confirmed_name,
                "raw_oilfield_name": confirmed_name,
                "oilfield_entity_id": candidate.get("id"),
                "oilfield_match_status": "accepted",
                "oilfield_match_confidence": candidate.get("confidence"),
                "oilfield_match_evidence": candidate.get("evidence", []),
            },
            clear_keys=(
                "pending_oilfield_name",
                "pending_oilfield_candidates",
            ),
        )
        self._rebuild_cache()
        return f"已确认油田名称为“{confirmed_name}”，我会按这个标准名称继续收集任务信息。"

    def _build_pending_oilfield_reply(self) -> str | None:
        task_type_key = valid_task_key(self.slot_store.slots)
        if task_type_key:
            field_defs = self.builder.get_schema(task_type_key, self.mode)
            schema_keys = {str(field.get("key")) for field in field_defs if field.get("key")}
            if not self.slot_filter.supports_oilfield_slots(schema_keys):
                return None

        pending_slot = self.slot_store.slots.get("pending_oilfield_name")
        raw_name = pending_slot.value if (pending_slot and pending_slot.status == "valid") else None
        oil_slot = self.slot_store.slots.get("oilfield_name")
        has_oilfield = oil_slot.value if (oil_slot and oil_slot.status == "valid") else None
        if not raw_name or has_oilfield:
            return None

        candidate = self._top_pending_oilfield_candidate()
        if candidate:
            name = candidate.get("name")
            return f"我识别到油田名称“{raw_name}”，疑似为“{name}”。请确认是否采用该标准油田名称？"
        return (
            f"我识别到油田名称“{raw_name}”，但没有匹配到标准油田。"
            "请提供标准的油田名称（例如：流花11-1油田、陵水17-2油田等），或补充油田坐标。"
        )

    def _top_pending_oilfield_candidate(self, user_message: str = "") -> dict | None:
        cand_slot = self.slot_store.slots.get("pending_oilfield_candidates")
        candidates = cand_slot.value if (cand_slot and cand_slot.status == "valid") else None
        if isinstance(candidates, list) and candidates:
            if user_message:
                for c in candidates:
                    if isinstance(c, dict) and c.get("name") and c.get("name") in user_message:
                        return c
            candidate = candidates[0]
            if isinstance(candidate, dict) and candidate.get("name"):
                return candidate
        return None

    def _user_confirmed_oilfield(self, message: str) -> bool:
        keywords = ["是", "对", "就是", "采用", "确认", "确定", "可以", "好的", "ok", "使用"]
        negations = ["不", "别", "不要", "不是", "取消"]
        msg = message.strip().lower()
        if any(neg in msg for neg in negations):
            return False
        return any(kw in msg for kw in keywords)

    def _user_cancelled_oilfield(self, message: str) -> bool:
        msg = message.strip()
        if any(neg in msg for neg in ["不是要取消", "不是取消", "不要取消", "不取消", "别取消", "不要修改", "不修改"]):
            return False
        if any(mod_kw in msg for mod_kw in ["改成", "修改", "水深", "支持船", "母船", "管缆", "设备", "载荷"]) and "油田" not in msg:
            return False
        if "任务" in msg or "取消任务" in msg:
            return False

        pending_slot = self.slot_store.slots.get("pending_oilfield_name")
        pending_name = pending_slot.value if (pending_slot and pending_slot.status == "valid") else None
        if pending_name:
            import re
            mentioned_oilfields = re.findall(r"[\u4e00-\u9fa50-9\-]+油田", msg)
            if mentioned_oilfields:
                p_norm = pending_name.replace("油田", "").strip()
                matched_any = any(p_norm in m or m.replace("油田", "").strip() in p_norm for m in mentioned_oilfields)
                if not matched_any:
                    return False

        keywords = ["不是", "不对", "否", "错了", "重新", "取消油田", "不要此油田", "这个油田不对", "不要"]
        return any(kw in msg for kw in keywords) or msg in ("不要", "取消", "不对", "不是")



    # --------------------------------------------------------------------------
    # 约束检查（硬解除后检查软）
    # --------------------------------------------------------------------------

    def _merge_oilfield_context_violations(self, new_violations: list[Violation]) -> list[Violation]:
        task_type_key = self.task_state.get("task_type_key")
        if task_type_key:
            schema_keys = {
                str(field.get("key"))
                for field in self.builder.get_schema(task_type_key, self.mode)
                if isinstance(field, dict) and field.get("key")
            }
            # Oilfield linker metadata is task-scoped.  Even if an old/legacy
            # snapshot leaked an entity id, it must not inject C028/C029 into a
            # known task whose schema has no oilfield contract.  A missing task
            # key is retained as a fail-closed compatibility path for direct
            # validation of pre-schema/legacy state.
            if "oilfield_name" not in schema_keys:
                return new_violations

        entity_id = self.task_state.get("oilfield_entity_id")
        if not entity_id:
            return new_violations

        coords = self.task_state.get("oilfield_coordinates") or self.task_state.get("start_point")
        water_depth = self.task_state.get("water_depth")

        try:
            ctx_res = self.oilfield_linker.evaluate_context(
                entity_id=entity_id,
                coordinates=coords if coords is not None else _UNSET,
                water_depth=water_depth if water_depth is not None else _UNSET,
            )
            if ctx_res and ctx_res.issues:
                merged = list(new_violations)
                existing_ids = {v.constraint_id for v in merged}
                applicable_ids = None
                if task_type_key:
                    applicable_ids = {
                        str(item.get("id"))
                        for item in self.kb.get_constraints()
                        if isinstance(item, dict)
                        and (
                            task_type_key in (item.get("applies_to") or [])
                            or "all" in (item.get("applies_to") or [])
                        )
                    }
                for issue in ctx_res.issues:
                    if (
                        (
                            applicable_ids is None
                            or issue.constraint_id in applicable_ids
                        )
                        and issue.constraint_id not in existing_ids
                    ):
                        merged.append(
                            Violation(
                                constraint_id=issue.constraint_id,
                                constraint_name=issue.constraint_name,
                                check_type=issue.check_type,
                                severity=issue.severity,
                                message=issue.message,
                                related_fields=list(issue.related_fields),
                            )
                        )
                return merged
        except Exception as exc:
            merged = list(new_violations)
            merged.append(
                Violation(
                    constraint_id="C029",
                    constraint_name="油田上下文计算异常",
                    check_type="oilfield_context_failure",
                    severity="hard",
                    message=f"油田上下文计算失败，安全熔断: {exc}",
                    related_fields=["oilfield_name"],
                )
            )
            return merged

        return new_violations

    def _is_state_snapshot_stale(self) -> bool:
        """检查当前 validation_result 中绑定的 state_snapshot 是否已过时或与 state.yaml 不一致。"""
        val_res = getattr(self.slot_store, "validation_result", None)
        if not val_res:
            return True
        state_snap = getattr(val_res, "state_snapshot", None)
        if not state_snap or not isinstance(state_snap, dict):
            return False
        unit_id = state_snap.get("unit_id") or self.task_state.get("equipment_unit_id")
        if unit_id and isinstance(unit_id, str):
            try:
                curr_snap = self.kb.get_unit_state_snapshot(unit_id)
                if not curr_snap or not isinstance(curr_snap, dict):
                    return True
                if curr_snap.get("state_version") != state_snap.get("state_version"):
                    return True
                if curr_snap.get("updated_at") != state_snap.get("updated_at"):
                    return True
                if curr_snap.get("state") != state_snap.get("state"):
                    return True
                snap_state = state_snap.get("state")
                if isinstance(snap_state, dict) and (OBSERVATIONS in snap_state or uses_system_clock()):
                    if observation_problems(snap_state, get_telemetry_clock(), observation_age_limits(self.kb.get_constraints())):
                        return True
            except Exception:
                return True
        else:
            try:
                if hasattr(self.kb, "state_info") and self.kb.state_info.get_store_version() != state_snap.get("store_version", 0):
                    return True
            except Exception:
                return True
        return False

    def _run_constraint_check(self, changed_fields: set[str], purpose: str = "interactive") -> dict:
        """执行约束检查，返回上下文"""
        if not changed_fields and self.phase not in ("blocked_hard", "blocked_soft") and not self._is_state_snapshot_stale():
            state_snap = getattr(self.slot_store.validation_result, "state_snapshot", None)
            return {"type": "none", "violations": [], "hard_refusal_counts": {}, "state_snapshot": state_snap}

        val_res = self._refresh_validation(purpose=purpose, changed_fields=changed_fields)
        state_snap = val_res.state_snapshot
        new_violations = self._merge_oilfield_context_violations(val_res.violations)

        current_hard = [
            v for v in new_violations
            if v.severity == "hard" and (purpose != "interactive" or v.constraint_id not in ("CLASS_NOT_ALLOWED_FOR_TASK", "FAMILY_CLASS_MISMATCH"))
        ]
        current_soft = [
            v for v in new_violations
            if v.severity == "soft" and not is_telemetry_readiness(v) and not self._is_whitelisted(v)
        ]
        current_blockers = current_hard + current_soft

        # 处理 soft 阻塞升级为 hard / 维持 / 解除
        if self.phase == "blocked_soft":
            if current_hard:
                self._transition_phase("blocked_hard", reason="soft_upgraded_to_hard")
                self._blocking_violations = current_blockers
                for v in current_hard:
                    if v.constraint_id not in self._hard_refusal_counts:
                        self._hard_refusal_counts[v.constraint_id] = 0

                return {
                    "type": "hard",
                    "violations": current_hard,
                    "hard_refusal_counts": dict(self._hard_refusal_counts),
                    "state_snapshot": state_snap,
                }

            if current_soft:
                self._blocking_violations = current_soft
                return {
                    "type": "soft",
                    "violations": current_soft,
                    "hard_refusal_counts": {},
                    "state_snapshot": state_snap,
                }

            self._blocking_violations = []
            self._transition_phase("collecting", reason="soft_warning_resolved")
            return {
                "type": "none",
                "violations": [],
                "hard_refusal_counts": {},
                "state_snapshot": state_snap,
            }

        # 处理 hard 阻塞维持 / 降级为 soft / 解除
        if self.phase == "blocked_hard":
            if current_hard:
                self._blocking_violations = current_blockers
                for v in current_hard:
                    self._hard_refusal_counts[v.constraint_id] = \
                        self._hard_refusal_counts.get(v.constraint_id, 0) + 1

                final_ids = {
                    cid for cid, cnt in self._hard_refusal_counts.items()
                    if cnt >= HARD_REFUSAL_LIMIT
                }
                if final_ids:
                    self._transition_phase("rejected", reason="hard_refusal_limit_reached")
                    self._blocking_violations = []
                    return {
                        "type": "hard_rejected",
                        "violations": current_hard,
                        "hard_refusal_counts": dict(self._hard_refusal_counts),
                        "state_snapshot": state_snap,
                    }

                warn_ids = {
                    cid for cid, cnt in self._hard_refusal_counts.items()
                    if cnt == HARD_REFUSAL_LIMIT - 1
                }
                ctx_type = "hard_final_warning" if warn_ids else "hard"
                return {
                    "type": ctx_type,
                    "violations": current_hard,
                    "hard_refusal_counts": dict(self._hard_refusal_counts),
                    "state_snapshot": state_snap,
                }
            else:
                # 硬约束解除，清除计数
                resolved_ids = set(self._hard_refusal_counts.keys())
                for cid in resolved_ids:
                    self._hard_refusal_counts.pop(cid, None)

                if current_soft and purpose in ("preview", "publish"):
                    self._transition_phase("blocked_soft", reason="hard_downgraded_to_soft")
                    self._blocking_violations = current_soft
                    return {
                        "type": "soft",
                        "violations": current_soft,
                        "hard_refusal_counts": {},
                        "state_snapshot": state_snap,
                    }

                self._transition_phase("collecting", reason="hard_constraint_resolved")
                self._blocking_violations = []
                return {
                    "type": "none",
                    "violations": [],
                    "hard_refusal_counts": {},
                    "state_snapshot": state_snap,
                }

        # collecting / confirming 状态下的新违规
        if self.phase in ("collecting", "confirming"):
            if current_hard:
                self._transition_phase("blocked_hard", reason="hard_constraint_detected")
                self._blocking_violations = current_blockers
                for v in current_hard:
                    if v.constraint_id not in self._hard_refusal_counts:
                        self._hard_refusal_counts[v.constraint_id] = 0
                return {
                    "type": "hard",
                    "violations": current_hard,
                    "hard_refusal_counts": dict(self._hard_refusal_counts),
                    "state_snapshot": state_snap,
                }

            if current_soft:
                # 统一规则：所有的软警告都在任务字段收集完毕进行统一检查（purpose in ("preview", "publish") 或 confirming 阶段）。
                # 在字段收集阶段（collecting 且 purpose == "interactive"），软警告不中断槽位收集，只有硬约束可以在收集过程中即时触发阻断。
                if self.phase != "collecting" or purpose in ("preview", "publish"):
                    self._transition_phase("blocked_soft", reason="soft_warning_detected")
                    self._blocking_violations = current_soft
                    return {
                        "type": "soft",
                        "violations": current_soft,
                        "hard_refusal_counts": {},
                        "kb_alternatives": self._get_kb_alternatives_for_violations(current_soft),
                        "state_snapshot": state_snap,
                    }

        res = {"type": "none", "violations": [], "hard_refusal_counts": {}, "state_snapshot": state_snap}
        if current_blockers:
            res["kb_alternatives"] = self._get_kb_alternatives_for_violations(current_blockers)
        return res

    def _get_kb_alternatives_for_violations(self, violations: list) -> list[dict]:
        """从 KnowledgeBase 中检索真实的合规替代设备，严禁凭空编造非 KB 型号。"""
        task_type_key = self.task_state.get("task_type_key")
        water_depth = self.task_state.get("water_depth")
        if not task_type_key:
            return []

        try:
            wd = float(water_depth) if water_depth is not None else None
        except (ValueError, TypeError):
            wd = None

        valid_robots = self.kb.get_task_allowed_robot_variants(task_type_key)
        if wd is not None:
            valid_robots = [
                r for r in valid_robots
                if r.get("max_depth_m") is not None and float(r.get("max_depth_m")) >= wd
            ]

        curr_eq = self.task_state.get("equipment_type")
        alts = []
        for r in valid_robots:
            name = r.get("full_name") or r.get("name")
            if name and name != curr_eq:
                alts.append({
                    "name": name,
                    "max_depth_m": r.get("max_depth_m"),
                    "capabilities": r.get("capabilities") or [],
                })
        return alts[:3]

    # --------------------------------------------------------------------------
    # 工具方法
    # --------------------------------------------------------------------------

    def _merge_coordinate_updates(
        self,
        user_message: str,
        updates: dict,
        required: list[dict] | None,
    ) -> dict:
        coord_fields = {
            item["key"]
            for item in (required or [])
            if item.get("type") == "coord" and item.get("key")
        }
        coord_updates = parse_coordinate_updates(
            user_message,
            coord_fields,
            current_state=self.task_state,
            proposed_updates=updates,
        )
        if not coord_updates:
            return updates
        merged = dict(updates)
        merged.update(coord_updates)
        return merged

    def _invalidate_whitelist(self, changed_fields: set[str]):
        if changed_fields:
            self._soft_whitelist -= {e for e in self._soft_whitelist if e[0] in changed_fields}

    def _is_whitelisted(self, v: Violation) -> bool:
        res = getattr(self.slot_store, "validation_result", None)
        if res is None:
            return False

        curr_fp = getattr(res, "validation_fingerprint", None)
        state_snap = getattr(res, "state_snapshot", None)
        # 非遥测类约束（例如时间、区域风险）在尚未选择机器人时没有
        # state_snapshot。ValidationAcknowledgement 与 UI 契约均使用 ("", 0)
        # 表示该合法空状态；白名单校验必须采用同一标准值，否则确认会被永久判旧。
        curr_state_ver = (
            state_snap.get("state_version")
            if isinstance(state_snap, dict)
            else 0
        )
        curr_status_ref = (
            state_snap.get("status_ref")
            if isinstance(state_snap, dict)
            else ""
        )
        curr_state_ver = 0 if curr_state_ver is None else curr_state_ver
        curr_status_ref = curr_status_ref or ""

        if not curr_fp:
            return False
        if v.constraint_id == "C032":
            return v in res.violations and any(
                ack.constraint_id == v.constraint_id for ack in self._get_valid_acknowledgements(res)
            )

        acks = getattr(self.slot_store, "validation_acknowledgements", [])
        has_structured_ack = False
        for ack in acks:
            ack_cid = getattr(ack, "constraint_id", None) if not isinstance(ack, dict) else ack.get("constraint_id")
            if ack_cid != v.constraint_id:
                continue
            has_structured_ack = True

            ack_tv = getattr(ack, "task_version", None) if not isinstance(ack, dict) else ack.get("task_version")
            ack_vv = getattr(ack, "validation_version", None) if not isinstance(ack, dict) else ack.get("validation_version")
            ack_fp = getattr(ack, "validation_fingerprint", None) if not isinstance(ack, dict) else ack.get("validation_fingerprint")
            ack_sref = getattr(ack, "status_ref", None) if not isinstance(ack, dict) else ack.get("status_ref")
            ack_sver = getattr(ack, "state_version", None) if not isinstance(ack, dict) else ack.get("state_version")

            ack_val = getattr(ack, "value", None) if not isinstance(ack, dict) else ack.get("value")

            if ack_val != getattr(v, "observed_value", None):
                continue
            if (
                ack_tv == getattr(res, "task_version", 1)
                and ack_vv == getattr(res, "validation_version", 1)
                and ack_fp == curr_fp
                and ack_sref == curr_status_ref
                and ack_sver == curr_state_ver
            ):
                return True

            # 对于 check_type == 'state_timestamp' (如 C019)，只要环境观察值未改变，在补充槽位过程中保持白名单有效
            if (
                getattr(v, "check_type", None) == "state_timestamp"
                and ack_val is not None
                and ack_val == getattr(v, "observed_value", None)
            ):
                return True

            # 若单机状态版本与引用未变，且针对该约束的观察值一致，白名单保持有效
            if (
                ack_tv <= getattr(res, "task_version", 1)
                and ack_sref == curr_status_ref
                and ack_sver == curr_state_ver
                and (
                    ack_val is None
                    or ack_val == getattr(v, "observed_value", None)
                )
            ):
                return True

        if has_structured_ack:
            return False

        # 若 _soft_whitelist 中包含相关字段且字段值未变，同样放行
        for f in getattr(v, "related_fields", []):
            val = self.task_state.get(f)
            if val is not None and (f, str(val), v.constraint_id) in self._soft_whitelist:
                return True

        return False

    @staticmethod
    def _is_business_identity_query(message: str) -> bool:
        text = message.strip().lower()
        identity_patterns = (
            "你是什么", "你是谁", "你是啥", "你的身份", "你叫什么",
            "介绍一下你自己", "自我介绍", "你能做什么", "你有什么功能", "what are you", "who are you",
        )

        return any(pattern in text for pattern in identity_patterns)


    @staticmethod
    def _user_confirmed(message: str) -> bool:
        keywords = ["确认", "没问题", "发布", "提交", "ok", "好的", "可以", "确定"]
        return any(kw in message.lower() for kw in keywords)

    @staticmethod
    def _is_final_publish_confirmation(message: str) -> bool:
        """仅识别明确具有‘发布/提交当前任务’语义的独立指令。"""
        if "?" in message or "？" in message:
            return False
        if english_command(message) in {
            "confirm and publish", "confirm publish", "confirm publication",
            "publish", "publish task", "publish the task", "submit task",
        }:
            return True
        text = re.sub(r"[\s，,。.!！、；;：:]+", "", message).lower()
        text = re.sub(r"^请", "", text)
        text = re.sub(r"(?:当前|该|本)?任务$", "", text)
        return text in {
            "确认发布",
            "确认并发布",
            "发布",
            "立即发布",
            "现在发布",
            "确认提交",
            "确认并提交",
            "提交",
            "确认开始",
        }

    @staticmethod
    def _is_confirmation_only(message: str) -> bool:
        """仅识别不携带参数更新的独立泛确认/认可指令。"""
        if english_command(message) in {"confirm", "yes", "okay", "looks good", "go ahead", "continue"}:
            return True
        text = re.sub(r"[\s，,。.!！?？、；;：:]+", "", message).lower()
        return text in {
            "确认",
            "确认无误",
            "确认开始",
            "开始",
            "开始任务",
            "确定",
            "没问题",
            "好的",
            "可以",
            "ok",
            "继续",
        }

    @staticmethod
    def _combined_risk_publish(message: str) -> bool:
        text = re.sub(r"[\s，,。.!！、；;：:]+", "", message).lower()
        return bool(re.fullmatch(
            r"(?:(?:忽略|无视)(?:当前|此)?(?:软)?(?:警告|告警|风险)|接受风险)"
            r"(?:并且|然后|并)?(?:直接|立即|继续)?(?:确认)?(?:发布|提交)(?:当前)?(?:任务)?"
            r"|(?:ignore(?:the)?(?:soft)?warnings?|accept(?:the)?risk)(?:and|then)?(?:confirm)?"
            r"(?:publish|submit)(?:the)?(?:task)?", text))

    @staticmethod
    def _is_ignore_warning(message: str) -> bool:
        """仅识别明确具有忽略/无视软警告语义的独立控制指令。"""
        if english_command(message) in {
            "acknowledge risk and continue checks", "acknowledge the risk and continue checks",
            "acknowledge risk", "accept the risk", "accept risk", "ignore warning", "ignore the warning",
            "ignore soft warning", "ignore soft warnings",
        }:
            return True
        text = re.sub(r"[\s，,。.!！?？、；;：:]+", "", message).lower()
        negated = ["不忽略", "不要忽略", "不能忽略", "别忽略", "不无视", "不要无视", "不是忽略"]
        if any(neg in text for neg in negated):
            return False
        return text in {
            "忽略警告",
            "忽略警告继续",
            "忽略软警告",
            "忽略软警告继续",
            "忽略",
            "无视警告",
            "无视软警告",
            "忽略此警告",
            "忽略当前警告",
            "无视此警告",
            "无视当前警告",
            "接受风险",
            "忽略风险",
            "无视",
        }



    def _ensure_constraint_details(self, reply: str, constraint_context: dict) -> str:
        """Append canonical hard-blocking details omitted or paraphrased by the LLM."""
        context_type = str((constraint_context or {}).get("type") or "")
        if getattr(self, "_reply_in_english", False) and context_type.startswith(("soft", "hard")):
            details = [
                english_constraint_message(violation) for violation in constraint_context.get("violations", [])
                if violation.severity in {"hard", "soft"}
            ]
            if details:
                if context_type.startswith("soft"):
                    details.append("Correct the inputs or say 'Acknowledge risk and continue checks'.")
                return "\n\n".join([reply.rstrip(), "\n".join(details)])
        if getattr(self, "_reply_in_english", False) and self.phase == "confirming":
            return reply.rstrip() + "\n\nReview the draft, then say 'Confirm and publish'."
        if not context_type.startswith("hard"):
            return reply

        violations = [
            violation
            for violation in ((constraint_context or {}).get("violations") or [])
            if getattr(violation, "severity", "") == "hard"
        ]
        import re

        reply_str = str(reply)

        def _normalize(text: object) -> str:
            if not isinstance(text, str):
                text = str(text)
            return re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE)

        norm_reply = _normalize(reply_str)

        missing = []
        for violation in violations:
            msg = getattr(violation, "message", "") or ""
            cid = getattr(violation, "id", "") or getattr(violation, "constraint_id", "") or ""
            name = getattr(violation, "name", "") or getattr(violation, "constraint_name", "") or ""

            # 1. 严格包含
            if msg and str(msg) in reply_str:
                continue
            # 2. 规范化包含（忽略空格/标点差异）
            if msg and _normalize(msg) in norm_reply:
                continue
            # 3. 如果 reply 已经包含了约束 ID 或约束名称
            if cid and str(cid) in reply_str:
                continue
            if name and (_normalize(name) in norm_reply or str(name) in reply_str):
                continue
            missing.append(violation)

        if not missing:
            return reply

        details = self.validator.format_violations(missing)
        if isinstance(reply, str):
            return f"{reply.rstrip()}\n\n{details}" if reply.strip() else details
        return f"{reply}\n\n{details}"

    def _reject_hard_constraint_bypass(self, user_message: str) -> str:
        """Reject confirmation/ignore commands while hard violations remain."""
        violations = [
            violation
            for violation in self._blocking_violations
            if violation.severity == "hard"
        ]
        if not violations:
            val_res = self._refresh_validation(purpose="interactive")
            violations = [
                v for v in val_res.violations
                if v.severity == "hard"
            ]

        reply = "硬性约束不能通过确认或忽略警告绕过。请先修正以下问题后再发布任务。"
        if getattr(self, "_reply_in_english", False):
            reply = "Publication is blocked. Correct the hard constraints below before publishing."
        if violations:
            detail = "\n".join(english_constraint_message(v) for v in violations) if getattr(self, "_reply_in_english", False) else self.validator.format_violations(violations)
            reply = f"{reply}\n\n{detail}"
            self._blocking_violations = violations

        self.conversation_history.append({"role": "user", "content": user_message})
        self.conversation_history.append({"role": "assistant", "content": reply})
        return reply

    @staticmethod
    def _user_cancelled(message: str) -> bool:
        negated_cancel = ["不是要取消", "不是取消", "不要取消", "别取消", "不取消", "免取消"]
        if any(neg in message for neg in negated_cancel):
            return False

        if any(mod_kw in message for mod_kw in ["修改", "参数", "设置", "载荷", "水深", "支持船", "母船", "管缆", "油田", "设备", "工具"]) and "任务" not in message:
            return False
        keywords = ["取消任务", "放弃任务", "终止任务", "取消", "放弃", "不要了", "终止", "退出", "算了一会儿再做", "先不搞了", "不要创建了", "撤销", "作废", "重新来", "清空", "不做了", "算了不用了", "先退出来", "终止创建", "不搞了", "不用了"]
        return any(kw in message for kw in keywords)


    @staticmethod
    def _user_requested_modification(message: str) -> bool:
        """判断用户是否明确要求覆盖已经录入的参数。"""
        keywords = (
            "修改",
            "改成",
            "改为",
            "改到",
            "更改",
            "更换",
            "换成",
            "换为",
            "调整",
            "重新设置",
            "设置为",
            "设为",
            "替换",
        )
        return any(keyword in message for keyword in keywords)

    @staticmethod
    def _restore_explicit_payload_addition(
        extraction_res: dict,
        user_message: str,
        required_fields: list[dict],
        current_state: dict,
    ) -> None:
        """Compatibility adapter for callers supplying only an initial field schema."""
        if current_state.get("payload") or any(
            c.get("canonical_key") == "payload" for c in extraction_res.get("slot_candidates", [])
        ) or any(m.get("field") == "payload" for m in extraction_res.get("list_mutations", [])):
            return
        field = next((f for f in required_fields if f["key"] == "payload"), None)
        request = payload_editor.parse_request(user_message, {})
        if not field or len(request.edits) != 1 or request.edits[0].action != "add":
            return
        try:
            items = payload_editor.evaluate(request.edits, [], field, {})
        except payload_editor.InvalidEdit:
            return
        extraction_res.setdefault("list_mutations", []).append({
            "field": "payload", "operation": "add", "items": items, "raw_text": user_message,
            "confidence": 1.0, "source": "rule_parser",
        })

    def _normalize_payload_list_mutations(
        self,
        extraction_res: dict,
        user_message: str,
        current_slots: dict,
    ) -> None:
        """Compatibility for callers limited to one incremental replacement or removal."""
        catalog = self.kb.assets.get("payload_catalog", {})
        request = payload_editor.parse_request(user_message, catalog)
        incoming = extraction_res.get("list_mutations") or []
        payload_editor.guard_model_edits(extraction_res, request, tools_only=False)
        slot = current_slots.get("payload")
        if len(request.edits) != 1 or not slot or slot.status != "valid":
            return
        edit = request.edits[0]
        targets = edit.targets if edit.action == "replace" else edit.items
        if edit.action not in {"remove", "replace"} or len(targets) != 1:
            return
        # Only the old target is known here. SlotStore validates the replacement
        # against the target device's schema when it applies the mutation.
        try:
            payload_editor.evaluate(
                (payload_editor.Edit("remove", targets),), slot.value,
                {"allowed_values": slot.value}, catalog,
            )
        except payload_editor.InvalidEdit:
            return
        mutation = {
            "field": "payload", "operation": edit.action, "target_items": list(edit.targets),
            "items": list(edit.items),
        }
        if mutation not in incoming:
            mutation.update(raw_text=user_message, confidence=1.0, source="rule_parser")
        extraction_res["list_mutations"].append(mutation)

    # --------------------------------------------------------------------------
    # 状态查询与重置
    # --------------------------------------------------------------------------

    def get_status(self) -> dict:
        filled: dict = {}
        missing_display: list[dict] = []

        for k, v in self._last_built_json.items():
            if k.startswith("_"):
                continue
            label = FIELD_LABELS.get(k, k)
            filled[k] = {"label": label, "value": v}

        missing_source = self._last_missing
        task_type_key = self.task_state.get("task_type_key")
        if task_type_key:
            try:
                schema = self.builder.get_schema(task_type_key, self.mode)
                user_req_schema = [
                    field for field in schema
                    if field.get("type") not in ("auto", "fixed")
                ]
                missing_source = self.slot_store.get_missing_slots(
                    user_req_schema,
                    allowed_values_resolver=lambda field: self.builder.resolve_allowed_values(
                        field,
                        task_type_key,
                        self.task_state,
                    ),
                )
                self._last_missing = missing_source
            except Exception as exc:
                logger.warning(
                    "[DialogueManager] Failed to derive status missing fields from SlotStore: %s",
                    exc,
                )

        for m in missing_source:
            missing_display.append({
                "key": m["key"],
                "label": m["label"],
                "allowed_values": m.get("allowed_values", []),
            })

        return {
            "phase": self.phase,
            "workflow_phase": "validating" if self.phase in ("blocked_soft", "blocked_hard") else self.phase,
            "mode": self.mode,
            "dialogue_mode": self.dialogue_mode,
            "last_mode_transition": copy.deepcopy(self.last_mode_transition),
            "mode_transition_history": copy.deepcopy(self.mode_transition_history),
            "control_state": self.control_state,
            "last_control_request": copy.deepcopy(self.last_control_request),
            "filled": filled,
            "missing": missing_display,
            "whitelisted_soft": sorted({e[2] for e in self._soft_whitelist}),
        }

    def get_final_result(self) -> dict | None:
        return self.final_result

    def reset(self):
        with self._session_lock:
            self.archive_review_id = None
            self._field_anomaly_report = None
            self.history_pending = False
            self.deferred_guidance.clear()
            self.field_basis.clear()
            self.field_attempts.clear()
            self.pending_fields = {}
            self.last_turn_result = None
            self.conversation_history = []
            self.slot_store = SlotStore(self.kb)
            self.task_state = self.slot_store.get_task_state()
            self.mode = "normal"
            self._job_choices = ()
            self._pending_urgency = None
            self.phase = "collecting"
            self.final_result = None
            self.awaiting_final_confirm = False
            self.task_start_now = False
            self._blocking_violations = []
            self._soft_whitelist = set()
            self._hard_refusal_counts = {}
            self._pending_rov_candidates = []
            self._last_built_json = {}
            self._last_missing = []
            self.control_state = "idle"
            self.last_control_request = None
            self.dialogue_mode = "task_collection"
            self.last_mode_transition = None
            self.mode_transition_history = []
            self._run_session_state_shadow_check(checkpoint="reset")

    def _commit_internal_slot_values(
        self,
        values: dict,
        clear_keys: tuple[str, ...] = (),
    ) -> None:
        """提交可信的内部派生值，保持 SlotStore 为唯一状态源。"""
        new_slots = self.slot_store.clone_slots()
        for key in clear_keys:
            slot = new_slots.get(key)
            if slot is None:
                continue
            slot.value = None
            slot.status = "missing"
            slot.candidate_value = None
            slot.raw_value = None
            slot.validation_error = None

        for key, value in values.items():
            if value is None:
                continue
            slot = new_slots.get(key)
            if slot is None:
                slot = Slot(slot_name=key)
                new_slots[key] = slot
            slot.value = value
            slot.status = "valid"
            slot.candidate_value = None
            slot.raw_value = None
            slot.validation_error = None

        self.slot_store.commit_transaction(
            new_slots,
            self.slot_store.unresolved,
        )
        self.task_state = self.slot_store.get_task_state()

    # --------------------------------------------------------------------------
    # 时间判断
    # --------------------------------------------------------------------------

    def is_start_time_near_now(self, time_window_minutes: int = 60) -> bool:
        return self.validator._is_task_start_now(self.task_state, time_window_minutes=time_window_minutes)

    # --------------------------------------------------------------------------
    # 缓存重建
    # --------------------------------------------------------------------------

    def _rebuild_cache(self, commit_derived: bool = True) -> None:
        """根据当前 slot_store 重新构建 task_state, _last_built_json 和 _last_missing"""
        self.task_state = self.slot_store.get_task_state()
        task_type_key = self.task_state.get("task_type_key")
        eq_type = self.task_state.get("equipment_type") or self.task_state.get("equipment_name")
        family_slot = self.slot_store.slots.get("equipment_family")
        family_is_materializable = family_slot is None or (
            family_slot.status == "missing" and family_slot.value is None
        )
        if (
            commit_derived
            and eq_type
            and not self.task_state.get("equipment_family")
            and family_is_materializable
        ):
            rov = self.kb.get_rov(eq_type)
            family = (rov.get("family_full_name") if rov else None) or (rov.get("family") if rov else None) or "ROV"

            self._commit_internal_slot_values({"equipment_family": family})
            self.task_state["equipment_family"] = family

        if task_type_key:
            b_dict, missing = self.builder.build(self.task_state, task_type_key, self.mode)
            if commit_derived and "task_id" in b_dict and not self.task_state.get("task_id"):
                self._commit_internal_slot_values(
                    {"task_id": b_dict["task_id"]}
                )
            self._last_missing = missing
        else:
            self._last_missing = [{
                "key": "task_type",
                "label": "任务类型",
                "type": "string",
                "allowed_values": self.kb.get_all_task_type_values()
            }]
        self.task_state = self.slot_store.get_task_state()
        self._last_built_json = self.slot_store.get_built_json()
        self.task_start_now = self.is_start_time_near_now()

    def export_snapshot(self) -> dict:
        """导出 Issue #10 会话状态快照。"""
        if is_session_state_v2_enabled():
            _ = self._build_session_state_contract()

        return {
            "snapshot_version": 2,
            **({"field_attempts": copy.deepcopy(self.field_attempts)} if self.field_attempts else {}),
            **({"field_basis": copy.deepcopy(self.field_basis)} if self.field_basis else {}),
            **({"deferred_guidance": sorted(self.deferred_guidance)} if self.deferred_guidance else {}),
            **({"job_choices": [dict(task=j.task, facts=list(j.facts), urgent=j.urgent)
                                for j in self._job_choices]} if self._job_choices else {}),
            **({"pending_urgency": self._pending_urgency} if self._pending_urgency is not None else {}),
            **({"pending_fields": dict(self.pending_fields)} if self.pending_fields else {}),
            **({"field_anomaly_report": copy.deepcopy(self._field_anomaly_report)} if self._field_anomaly_report else {}),
            "session_id": self.session_id,
            "conversation_history": copy.deepcopy(self.conversation_history),
            "phase": self.phase,
            "mode": self.mode,
            "dialogue_mode": self.dialogue_mode,
            "last_mode_transition": copy.deepcopy(self.last_mode_transition),
            "mode_transition_history": copy.deepcopy(self.mode_transition_history),
            "control_state": self.control_state,
            "last_control_request": copy.deepcopy(self.last_control_request),
            "slot_store": self.slot_store.export_snapshot(),
            "task_state": copy.deepcopy(self.task_state),
        }

    # --------------------------------------------------------------------------
    # 历史快照恢复
    # --------------------------------------------------------------------------

    def load_snapshot(self, snapshot: dict, *, resume_draft=False) -> None:
        """原子恢复旧版扁平快照和 snapshot_version=2 完整快照。"""
        session_state_v2_active = is_session_state_v2_enabled()

        with self._session_lock:
            candidate = DialogueManager(
                llm=self.llm,
                kb=self.kb,
                session_id=self.session_id,
            )
            # Legacy restore does not own this field, so preserve its existing
            # value unless the SessionState contract explicitly replaces it.
            candidate.awaiting_final_confirm = self.awaiting_final_confirm
            candidate._load_snapshot_in_place(
                snapshot,
                session_state_v2_active=session_state_v2_active,
                resume_draft=resume_draft,
            )
            candidate.field_attempts = repeat_guidance.restore(snapshot.get("field_attempts"), candidate.task_state.get("internal_id"))
            candidate.field_basis = field_basis.current(
                snapshot.get("field_basis"), candidate.task_state, candidate.slot_store.slots,
            )
            deferred = snapshot.get("deferred_guidance", [])
            if isinstance(deferred, list):
                candidate.deferred_guidance = {k for k in deferred if isinstance(k, str) and k in FIELD_LABELS}
            jobs = snapshot.get("job_choices")
            if jobs is not None:
                names = self.kb.get_all_task_type_values()
                if (not isinstance(jobs, list) or not 2 <= len(jobs) <= len(names)
                        or candidate.task_state.get("task_type_key")):
                    raise ValueError("Invalid task choices")
                candidate._job_choices = tuple(JobChoice.restore(job, names) for job in jobs)
            urgency = snapshot.get("pending_urgency")
            if type(urgency) is bool and not candidate.task_state.get("task_type_key") and not jobs:
                candidate._pending_urgency = urgency
            pending = snapshot.get("pending_fields")
            if pending and not candidate.task_state.get("task_type_key"):
                depth = pending.get("water_depth") if isinstance(pending, dict) else None
                if not isinstance(depth, str) or explicit_depth_metres("水深" + depth) != depth:
                    raise ValueError("Invalid pending water depth")
                candidate.pending_fields = {"water_depth": depth}
            raw_anomaly = snapshot.get("field_anomaly_report")
            candidate._field_anomaly_report = copy.deepcopy(raw_anomaly) if isinstance(raw_anomaly, dict) else None
            self._commit_snapshot_runtime_state(candidate)
            self._run_session_state_shadow_check(checkpoint="load_snapshot")

    def _commit_snapshot_runtime_state(self, candidate: "DialogueManager") -> None:
        """Commit a fully validated candidate restore to the live manager."""
        runtime_fields = (
            "field_attempts", "field_basis", "deferred_guidance", "pending_fields", "_field_anomaly_report", "last_turn_result", "_pending_urgency", "_job_choices",
            "session_id",
            "conversation_history",
            "slot_store",
            "task_state",
            "mode",
            "phase",
            "final_result",
            "awaiting_final_confirm",
            "task_start_now",
            "_blocking_violations",
            "_soft_whitelist",
            "_hard_refusal_counts",
            "_pending_rov_candidates",
            "_last_built_json",
            "_last_missing",
            "control_state",
            "last_control_request",
            "dialogue_mode",
            "last_mode_transition",
            "mode_transition_history",
        )
        for field_name in runtime_fields:
            setattr(self, field_name, getattr(candidate, field_name))

    def _migrate_draft_payload_names(self, store: SlotStore, mode: str) -> None:
        state = store.get_task_state()
        task_type = state.get("task_type_key")
        payload = store.slots.get("payload")
        if not task_type or payload is None:
            return
        fields = self.builder.get_required(task_type, mode, state)
        field = next((entry for entry in fields if entry["key"] == "payload"), None)
        if field is None:
            return

        value = self.builder.canonicalize_payload_list(payload.value, field)
        candidate_value = self.builder.canonicalize_payload_list(payload.candidate_value, field)
        if value == payload.value and candidate_value == payload.candidate_value:
            return
        slots, unresolved, version = store.snapshot()
        slots["payload"].value = value
        slots["payload"].candidate_value = candidate_value
        store.commit_transaction(slots, unresolved, expected_version=version)
        store.validation_result = None

    def _load_snapshot_in_place(
        self,
        snapshot: dict,
        *,
        session_state_v2_active: bool,
        resume_draft=False,
    ) -> None:
        """Restore and validate a snapshot on an isolated candidate manager."""
        if session_state_v2_active:
            contract_state = session_state_from_legacy_snapshot(snapshot)
        else:
            contract_state = None

        if not isinstance(snapshot, dict):
            raise ValueError("History snapshot must be a dictionary")

        if "session_id" in snapshot and snapshot["session_id"] is not None:
            self.session_id = str(snapshot["session_id"])

        conversation_history = snapshot.get("conversation_history", [])
        if not isinstance(conversation_history, list):
            raise ValueError("conversation_history must be a list")

        mode = snapshot.get("mode", "normal")
        phase = snapshot.get("phase", "collecting")

        if type(mode) is not str or mode not in VALID_TASK_MODES:
            raise ValueError(f"Invalid task mode in snapshot: {mode}")
        if type(phase) is not str or phase not in VALID_PHASES:
            raise ValueError(f"Invalid task phase in snapshot: {phase}")

        # 校验模式与控制快照字段（原子校验，失败则不更改内存状态）
        valid_modes = {"task_collection", "knowledge_qa", "emergency_intervention", "uncertain"}
        valid_control = {"idle", "stop_requested", "pause_requested", "abort_requested", "cancel_requested"}

        dialogue_mode = snapshot.get("dialogue_mode", "task_collection")
        if not isinstance(dialogue_mode, str) or dialogue_mode not in valid_modes:
            raise ValueError(f"Invalid dialogue_mode in snapshot: {dialogue_mode}")
        if dialogue_mode == "uncertain":
            dialogue_mode = "knowledge_qa"

        control_state = snapshot.get("control_state", "idle")
        if not isinstance(control_state, str) or control_state not in valid_control:
            raise ValueError(f"Invalid control_state in snapshot: {control_state}")

        mode_transition_history = snapshot.get("mode_transition_history", [])
        if not isinstance(mode_transition_history, list):
            raise ValueError("mode_transition_history must be a list")

        def _val_trans(item: Any) -> dict:
            if not isinstance(item, dict):
                raise ValueError("Transition item must be a dictionary")
            from_m = item.get("from")
            to_m = item.get("to")
            if not isinstance(from_m, str) or from_m not in valid_modes:
                raise ValueError(f"Invalid 'from' mode: {from_m}")
            if not isinstance(to_m, str) or to_m not in valid_modes:
                raise ValueError(f"Invalid 'to' mode: {to_m}")

            conf = item.get("confidence", 1.0)
            if isinstance(conf, bool):
                raise ValueError("confidence cannot be bool")
            if not isinstance(conf, (int, float)) or not math.isfinite(float(conf)) or not (0.0 <= float(conf) <= 1.0):
                raise ValueError(f"Invalid confidence: {conf}")

            changed_at = item.get("changed_at")
            if not isinstance(changed_at, str) or not changed_at.strip():
                raise ValueError("Invalid changed_at in transition")

            try:
                parsed = datetime.fromisoformat(changed_at)
                if parsed.tzinfo is None or parsed.utcoffset() is None:
                    raise ValueError(f"changed_at must be timezone-aware ISO format: {changed_at}")
            except Exception as e:
                raise ValueError(f"Invalid timezone-aware ISO timestamp '{changed_at}': {e}")

            return item

        validated_history = [_val_trans(t) for t in mode_transition_history]

        last_mode_transition = snapshot.get("last_mode_transition")
        if last_mode_transition is not None:
            last_mode_transition = _val_trans(last_mode_transition)

        last_control_request = snapshot.get("last_control_request")
        if last_control_request is not None:
            if not isinstance(last_control_request, dict):
                raise ValueError("last_control_request must be a dictionary")
            act = last_control_request.get("action")
            if not isinstance(act, str) or act not in {"stop", "pause", "abort", "cancel"}:
                raise ValueError(f"Invalid action in last_control_request: {act}")
            st = last_control_request.get("status")
            if not isinstance(st, str) or st != "requested":
                raise ValueError(f"Invalid status in last_control_request: {st}")

        # 校验 control_state 与 last_control_request 的严格一致性
        if last_control_request is None:
            if control_state != "idle":
                raise ValueError("control_state must be 'idle' when last_control_request is None")
        else:
            act = last_control_request["action"]
            expected_state = f"{act}_requested"
            if control_state != expected_state:
                raise ValueError(
                    f"Mismatched control_state '{control_state}' for action '{act}' (expected '{expected_state}')"
                )

        candidate_store = None

        if "slot_store" in snapshot and isinstance(snapshot.get("slot_store"), dict):
            candidate_store = SlotStore.from_snapshot(snapshot["slot_store"], self.kb)

        if candidate_store is None:
            # 兼容没有 snapshot_version/slot_store 的旧历史记录。
            legacy_state = snapshot.get("task_state", {})
            if not isinstance(legacy_state, dict):
                raise ValueError("task_state must be a dictionary")
            candidate_store = SlotStore(self.kb)
            task_type_key = legacy_state.get("task_type_key")
            if task_type_key:
                required_fields = self.builder.get_schema(task_type_key, mode)
                candidate_store.init_task_slots(required_fields)

            new_slots = candidate_store.clone_slots()
            for key, value in legacy_state.items():
                vtype = normalize_slot_value_type(None, value)
                if key in new_slots:
                    new_slots[key].value = copy.deepcopy(value)
                    new_slots[key].status = "valid"
                    new_slots[key].value_type = vtype
                else:
                    new_slots[key] = Slot(
                        slot_name=key,
                        value=copy.deepcopy(value),
                        status="valid",
                        value_type=vtype,
                    )
            if task_type_key and ("internal_id" not in new_slots or new_slots["internal_id"].value is None):
                new_slots["internal_id"] = Slot(
                    slot_name="internal_id",
                    value=str(uuid.uuid4()),
                    status="valid",
                    value_type="string",
                    source="snapshot_migration",
                )
            # Route the migrated flat state through SlotStore's authoritative
            # snapshot validator before committing it to the candidate
            # manager.  This keeps legacy restore behavior aligned with v2
            # snapshots (including exact selector rules and alias migration)
            # without mutating the live manager on failure.
            migrated_snapshot = candidate_store.export_snapshot()
            migrated_snapshot["snapshot_schema_version"] = None
            migrated_snapshot["slots"] = {
                key: slot.to_dict()
                for key, slot in new_slots.items()
            }
            migrated_snapshot["unresolved"] = []
            candidate_store.restore_snapshot(migrated_snapshot)

        retired_vessel_slot = "support_vessel" in candidate_store.slots
        if retired_vessel_slot:
            slots, unresolved, version = candidate_store.snapshot()
            del slots["support_vessel"]
            candidate_store.commit_transaction(slots, unresolved, expected_version=version)
            candidate_store.validation_result = None

        if phase not in ("done", "rejected"):
            self._migrate_draft_payload_names(candidate_store, mode)

        # 候选 SlotStore 校验系统标识合法性与互斥结构完整性
        cand_internal_slot = candidate_store.slots.get("internal_id")
        cand_internal = cand_internal_slot.value if (cand_internal_slot and cand_internal_slot.status == "valid" and cand_internal_slot.value is not None) else None

        cand_task_id_slot = candidate_store.slots.get("task_id")
        cand_task_id = cand_task_id_slot.value if (cand_task_id_slot and cand_task_id_slot.status == "valid" and cand_task_id_slot.value is not None) else None

        cand_task_type_key_slot = candidate_store.slots.get("task_type_key")
        cand_task_type_key = cand_task_type_key_slot.value if (cand_task_type_key_slot and cand_task_type_key_slot.status == "valid" and cand_task_type_key_slot.value is not None) else None

        if cand_internal is not None:
            if not _ti_builder_module.validate_uuid4(str(cand_internal)):
                raise SnapshotValidationError(f"Invalid internal_id UUIDv4 in candidate snapshot: {cand_internal}")
            if cand_task_type_key is None:
                raise SnapshotValidationError(f"internal_id {cand_internal} present in candidate snapshot but task_type_key is missing")

        if cand_task_id is not None:
            if not validate_task_id(str(cand_task_id)):
                raise SnapshotValidationError(f"Invalid task_id format in candidate snapshot: {cand_task_id}")
            if not cand_task_type_key:
                raise SnapshotValidationError(f"task_id {cand_task_id} present in candidate snapshot but task_type_key is missing")
            if not validate_task_id_for_task_type(str(cand_task_id), cand_task_type_key, self.kb.task_schemas):
                raise SnapshotValidationError(f"task_id {cand_task_id} does not match task_type_key {cand_task_type_key} in candidate snapshot")
            if cand_internal is None or cand_task_type_key is None:
                raise SnapshotValidationError("v2 candidate snapshot with valid task_id must contain internal_id, task_id, and task_type_key simultaneously")

        # 候选 SlotStore 完整校验通过后再一次性替换，避免半恢复状态泄漏。
        self.conversation_history = copy.deepcopy(conversation_history)
        self.slot_store = candidate_store
        self.task_state = self.slot_store.get_task_state()

        if session_state_v2_active and contract_state is not None:
            self._apply_session_state_contract(contract_state)
        else:
            self.mode = mode
            self._switch_dialogue_mode(
                dialogue_mode,
                source="snapshot_restore",
                reason="restore validated snapshot state",
                restore_transition_state=(last_mode_transition, validated_history),
            )
            self._set_execution_control_state(
                control_state,
                last_control_request,
                source="snapshot_restore",
                reason="restore validated snapshot state",
            )

        self.final_result = None
        self.task_start_now = False
        # 清空阻塞与白名单，重新构建缓存
        self._blocking_violations = []
        self._soft_whitelist = set()
        self._hard_refusal_counts = {}
        self._pending_rov_candidates = []
        self._rebuild_cache(commit_derived=False)

        # ── 快照 Intent ID 校验与 done 阶段完整性校验 ──
        intent_slot = self.slot_store.slots.get("intent_id")
        intent_id_val = intent_slot.value if (intent_slot and intent_slot.status == "valid") else None
        is_valid_id = bool(intent_id_val and validate_intent_id(str(intent_id_val)))

        _REQUIRED_INTENT_KEYS = {
            "intent_id", "task_type", "priority", "time",
            "location", "task", "equipment", "conditions"
        }
        if phase == "done":
            validated = False
            _loaded_intent = None
            if is_valid_id and intent_id_val:
                try:
                    task_dir = _ti_builder_module.get_task_dir(create=False)
                    with _ti_builder_module.TaskPublishLock(task_dir):
                        pub_file = task_dir / f"task_intent_{intent_id_val}.json"
                        if pub_file.is_symlink():
                            logger.warning("[load_snapshot] final file is a symlink, rejecting done phase")
                        elif pub_file.is_file():
                            with open(pub_file, "r", encoding="utf-8") as _f:
                                _data = json.load(_f)
                            if isinstance(_data, dict) and _REQUIRED_INTENT_KEYS.issubset(_data.keys()):
                                _file_task_type = _data.get("task_type")
                                _file_intent_id = _data.get("intent_id")
                                _file_internal_id = _data.get("internal_id")
                                _file_task_id = _data.get("task_id")
                                _file_ver = _data.get("schema_version")

                                snap_internal_slot = self.slot_store.slots.get("internal_id")
                                snap_internal = snap_internal_slot.value if (snap_internal_slot and snap_internal_slot.status == "valid") else None

                                snap_task_id_slot = self.slot_store.slots.get("task_id")
                                snap_task_id = snap_task_id_slot.value if (snap_task_id_slot and snap_task_id_slot.status == "valid") else None

                                is_snap_v2 = bool(snap_internal or snap_task_id)
                                is_file_v2 = bool(_file_ver == 2 or _file_internal_id or _file_task_id)

                                if is_snap_v2 != is_file_v2:
                                    logger.warning("[load_snapshot] schema version mismatch: is_snap_v2=%s vs is_file_v2=%s", is_snap_v2, is_file_v2)
                                elif _file_intent_id != intent_id_val:
                                    logger.warning("[load_snapshot] intent_id mismatch in final file")
                                elif is_snap_v2 and (not _file_internal_id or snap_internal != _file_internal_id):
                                    logger.warning("[load_snapshot] internal_id mismatch or missing in final file: snap=%s vs file=%s", snap_internal, _file_internal_id)
                                elif is_snap_v2 and (not _file_task_id or snap_task_id != _file_task_id):
                                    logger.warning("[load_snapshot] task_id mismatch or missing in final file: snap=%s vs file=%s", snap_task_id, _file_task_id)
                                elif not _ti_builder_module.validate_task_intent(_data, self.kb.task_schemas):
                                    logger.warning("[load_snapshot] invalid task_type or TaskIntent structure in final file: %r", _file_task_type)
                                else:
                                    validated = True
                                    _loaded_intent = copy.deepcopy(_data)
                            else:
                                logger.warning("[load_snapshot] final file missing required keys")
                        else:
                            logger.warning("[load_snapshot] final file not found: %s", pub_file)
                except Exception as _e:
                    logger.warning("[load_snapshot] done-phase validation error: %s", _e)

            if validated:
                self._transition_phase(
                    "done",
                    source="snapshot_restore",
                    reason="validated published task file",
                )
                self.final_result = _loaded_intent
            else:
                self._transition_phase(
                    "collecting",
                    source="snapshot_restore",
                    reason="published task validation failed",
                )
                today = get_current_datetime().strftime("%Y%m%d")
                task_dir = _ti_builder_module.get_task_dir(create=False)
                new_id = next_daily_id("TI", today, 2, [(task_dir, "intent_id")])
                new_slots = self.slot_store.clone_slots()
                if "intent_id" not in new_slots:
                    new_slots["intent_id"] = Slot("intent_id")
                new_slots["intent_id"].value = new_id
                new_slots["intent_id"].value_type = "string"
                new_slots["intent_id"].status = "valid"
                new_slots["intent_id"].source = "auto"
                self.slot_store.commit_transaction(new_slots, self.slot_store.unresolved)
                self.task_state = self.slot_store.get_task_state()
                self._last_built_json = self.slot_store.get_built_json()
        else:
            self._transition_phase(
                phase,
                source="snapshot_restore",
                reason="restore validated snapshot phase",
            )
            # A live checkpoint is not a new history branch. Allocating an ID
            # here would change the version and reject the user's pending retry.
            if not is_valid_id and not resume_draft:
                today = get_current_datetime().strftime("%Y%m%d")
                task_dir = _ti_builder_module.get_task_dir(create=False)
                new_id = next_daily_id("TI", today, 2, [(task_dir, "intent_id")])
                new_slots = self.slot_store.clone_slots()
                if "intent_id" not in new_slots:
                    new_slots["intent_id"] = Slot("intent_id")
                new_slots["intent_id"].value = new_id
                new_slots["intent_id"].value_type = "string"
                new_slots["intent_id"].status = "valid"
                new_slots["intent_id"].source = "auto"
                self.slot_store.commit_transaction(new_slots, self.slot_store.unresolved)
                self.task_state = self.slot_store.get_task_state()
                self._last_built_json = self.slot_store.get_built_json()

        if retired_vessel_slot and self.phase == "blocked_hard":
            self.refresh_external_state_constraints()

        if session_state_v2_active:
            _ = self._build_session_state_contract()
