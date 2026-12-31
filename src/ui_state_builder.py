"""
ui_state_builder.py

统一 UI 状态构建模块。

从 DialogueManager 的当前状态构建前端所需的完整 ui_state 字典。
作为 /api/chat、/api/session/state、/api/history/load 的唯一状态构建来源。
"""

from __future__ import annotations

from contextlib import nullcontext
import copy
import logging
from typing import TYPE_CHECKING, Any
from . import coord_parser, device_authorization, intake_guidance, payload_editor, worksheet_options
from .turn_decisions import compatible_unit_cards
from .knowledge_retriever import RobotSelectionDataError
from .publication_review import draft_version, has_conflict, missing_required
from .simulated_time import get_telemetry_clock, uses_system_clock
from .telemetry_observations import OBSERVATIONS, observation_age_limits, observation_problems
from .mission_language import EN_CONSTRAINT_MESSAGES
from .query_context import task_history

if TYPE_CHECKING:
    from .dialogue_manager import DialogueManager

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# actions & read_only 计算
# ─────────────────────────────────────────────────────────────────────────────

_PHASE_ACTIONS: dict = {
    "collecting": {
        "can_send": True,
        "can_modify": True,
        "can_confirm": False,
        "can_ignore_soft_warning": False,
        "can_publish": False,
        "can_cancel": True,
    },
    "confirming": {
        "can_send": True,
        "can_modify": True,
        "can_confirm": True,
        "can_ignore_soft_warning": False,
        "can_publish": True,
        "can_cancel": True,
    },
    "blocked_soft": {
        "can_send": True,
        "can_modify": True,
        "can_confirm": False,
        "can_ignore_soft_warning": True,
        "can_publish": False,
        "can_cancel": True,
    },
    "blocked_hard": {
        "can_send": True,
        "can_modify": True,
        "can_confirm": False,
        "can_ignore_soft_warning": False,
        "can_publish": False,
        "can_cancel": True,
    },
    "done": {
        "can_send": True,
        "can_modify": False,
        "can_confirm": False,
        "can_ignore_soft_warning": False,
        "can_publish": False,
        "can_cancel": False,
    },
    "rejected": {
        "can_send": True,
        "can_modify": False,
        "can_confirm": False,
        "can_ignore_soft_warning": False,
        "can_publish": False,
        "can_cancel": False,
    },
}

_NORMAL_CHAT_ACTIONS: dict = {
    "can_send": True,
    "can_modify": False,
    "can_confirm": False,
    "can_ignore_soft_warning": False,
    "can_publish": False,
    "can_cancel": False,
}


def _compute_actions(phase: str, dialogue_mode: str) -> dict:
    """
    根据 phase 和 dialogue_mode 计算当前允许的操作集合。
    终态发布物仍保持只读，但不关闭对话输入；后端允许 READ/CLARIFY，
    后续 WRITE 则沿安全事务创建新草稿，不覆盖原发布物。
    """
    if phase in ("confirming", "blocked_soft", "blocked_hard", "done", "rejected"):
        return dict(_PHASE_ACTIONS[phase])
    if dialogue_mode != "task_collection":
        return dict(_NORMAL_CHAT_ACTIONS)
    return dict(_PHASE_ACTIONS.get(phase, _PHASE_ACTIONS["collecting"]))


def can_select_unit_card(manager):
    return (manager.phase in {"collecting", "confirming", "blocked_soft", "blocked_hard"}
            and not getattr(manager, "archive_review_id", None)
            and _compute_actions(manager.phase, manager.dialogue_mode)["can_modify"])


def _compute_read_only(phase: str, dialogue_mode: str = "task_collection") -> bool:
    """
    只要任务进入终态（done / rejected），任务对象均严格为只读。
    """
    return phase in ("done", "rejected")


def _compute_workflow_phase(phase: str) -> str:
    """Return the user-facing workflow phase, separate from constraint status."""
    if phase in ("blocked_soft", "blocked_hard"):
        return "validating"
    if phase in ("collecting", "confirming", "done", "rejected"):
        return phase
    return "collecting"


# ─────────────────────────────────────────────────────────────────────────────
# slot 合并
# ─────────────────────────────────────────────────────────────────────────────

def _build_slots(
    manager: "DialogueManager",
    slot_snapshot: dict[str, Any] | None = None,
) -> list:
    """
    将 builder.get_schema() 与 slot_store.get_slot_snapshot() 合并。

    核心规则（P1-1 修复）：
    不再因为 dialogue_mode != "task_collection" 就直接清空 slots！
    只要 task_state 中存在 task_type_key，就返回任务槽位完整状态，确保知识问答期间已有任务视图不丢失。
    """
    task_type_key = None
    try:
        if hasattr(manager, "task_state") and isinstance(manager.task_state, dict):
            task_type_key = manager.task_state.get("task_type_key")
    except Exception:
        pass

    if not task_type_key:
        return []

    try:
        schema_fields = manager.builder.get_schema(task_type_key, manager.mode)
    except Exception as exc:
        logger.warning("build_frontend_ui_state: get_schema 失败 task_type_key=%r: %s", task_type_key, exc)
        return []

    if slot_snapshot is None:
        try:
            slot_snapshot = manager.slot_store.get_slot_snapshot()
        except Exception as exc:
            logger.warning("build_frontend_ui_state: get_slot_snapshot 失败: %s", exc)
            slot_snapshot = {}

    resolver = None
    try:
        if hasattr(manager.builder, "resolve_allowed_values"):
            def _make_resolver(builder, ttk, ts):
                def _resolver(field_def):
                    return builder.resolve_allowed_values(field_def, ttk, ts)
                return _resolver
            resolver = _make_resolver(manager.builder, task_type_key, manager.task_state)
    except Exception:
        pass

    result = []
    # Older drafts can store registry IDs instead of Chinese display names.
    # Only display a verified identity. Leave the historical values intact.
    labels = {}
    cls_val = _valid_slot_value(slot_snapshot, "equipment_class")
    if cls_val:
        try:
            cls_cfg = manager.kb.get_robot_classes().get(str(cls_val), {})
            if isinstance(cls_cfg, dict) and cls_cfg.get("full_name"):
                labels["equipment_class"] = cls_cfg["full_name"]
        except Exception:
            logger.debug("Robot class label unavailable for %r", cls_val)
    if any(_valid_slot_value(slot_snapshot, key) for key in ("equipment_family", "equipment_type")):
        try:
            selectors = {key: _valid_slot_value(slot_snapshot, key) for key in
                         ("equipment_class", "equipment_family", "equipment_type", "equipment_unit_id")}
            device = manager.kb.validate_robot_selection_from_task_state(
                dict(selectors, task_type_key=task_type_key)
            ) or {}
            labels.update({"equipment_family": device.get("family_name"), "equipment_type": device.get("equipment_type")})
            if not labels.get("equipment_class") and device.get("robot_class_name"):
                labels["equipment_class"] = device.get("robot_class_name")
        except (AttributeError, RobotSelectionDataError):
            logger.debug("Device labels unavailable for current selection")

    # Surface derived robot class & name whenever validly committed, even if absent from base schema.
    if (cls_val and not any(field.get("key") == "equipment_class" for field in schema_fields)):
        schema_fields = list(schema_fields)
        index = next((i for i, field in enumerate(schema_fields)
                      if field.get("key") == "equipment_family"), len(schema_fields))
        schema_fields.insert(index, {"key": "equipment_class", "required": False,
                                     "label": {"zh": "机器人类别", "en": "Robot class"}})
    if (_valid_slot_value(slot_snapshot, "equipment_name")
            and not any(field.get("key") == "equipment_name" for field in schema_fields)):
        schema_fields = list(schema_fields)
        index = next((i for i, field in enumerate(schema_fields)
                      if field.get("key") == "equipment_unit_id"), len(schema_fields))
        schema_fields.insert(index + 1 if index < len(schema_fields) else index, {
            "key": "equipment_name", "required": False,
            "label": {"zh": "设备名称", "en": "Robot name"},
        })

    for field_def in schema_fields:
        key = field_def.get("key", "")
        ftype = field_def.get("type", "string")

        if ftype in ("auto", "fixed"):
            continue

        label_raw = field_def.get("label", key)
        if isinstance(label_raw, str):
            label = {"zh": label_raw, "en": label_raw}
        elif isinstance(label_raw, dict):
            label = label_raw
        else:
            label = {"zh": str(label_raw), "en": str(label_raw)}

        allowed_values = []
        if resolver is not None:
            try:
                allowed_values = list(resolver(field_def) or [])
            except Exception:
                allowed_values = list(field_def.get("allowed_values") or [])
        else:
            allowed_values = list(field_def.get("allowed_values") or [])

        slot_data = slot_snapshot.get(key, {})

        # P2-3 修复：区分 schema_type 与 SlotStore 的 canonical value_type
        canonical_value_type = slot_data.get("value_type", "string")

        slot_val = slot_data.get("value")
        display_val = slot_data.get("display_value")
        if slot_data.get("status") == "valid" and isinstance(labels.get(key), str):
            display_val = labels[key]
        if display_val is None and slot_val is not None:
            display_val = coord_parser.format_slot_display_value(key, slot_val)

        slot_entry = {
            "key": key,
            "label": label,
            "schema_type": ftype,
            "value_type": canonical_value_type,
            "required": field_def.get("required", True),
            "allowed_values": allowed_values,
            "value": slot_val,
            "display_value": display_val,
            "raw_value": slot_data.get("raw_value"),
            "status": slot_data.get("status", "missing"),
            "source": slot_data.get("source"),
            "confidence": slot_data.get("confidence"),
            "validation_error": slot_data.get("validation_error"),
            "candidate_value": slot_data.get("candidate_value"),
            "updated_at": slot_data.get("updated_at"),
            "version": slot_data.get("version", 0),
        }
        if key == "payload":
            history = task_history(getattr(manager, "conversation_history", None) or [])
            slot_entry["selection_requested"] = bool(
                len(history) >= 2 and history[-1].get("role") == "assistant"
                and history[-1].get("content", "").endswith(payload_editor.SELECTOR_PROMPT)
                and history[-2].get("role") == "user"
                and payload_editor.requests_selector(history[-2]["content"])
            )
            try:
                eq_type = str(manager.task_state.get("equipment_type") or "")
                robot = manager.kb.get_rov(eq_type) if eq_type else None
                payload_groups = robot.get("payload_groups") if robot else None
                if isinstance(payload_groups, dict):
                    slot_entry["payload_groups"] = payload_groups
                onboard_payload_groups = robot.get("onboard_payload_groups") if robot else None
                ps2 = robot.get("payload_spec_v2") if isinstance(robot, dict) else None
                catalog = (getattr(manager.kb, "assets", {}) or {}).get("payload_catalog") or {}
                hierarchy = (
                    manager.kb.resolve_payload_hierarchy(robot)
                    if robot and hasattr(manager.kb, "resolve_payload_hierarchy")
                    else {}
                )
                payload_metadata = hierarchy.get("payload_metadata") or {}
                if payload_metadata:
                    slot_entry["payload_metadata"] = payload_metadata
                if hierarchy.get("l0_platform_context"):
                    slot_entry["l0_platform_context"] = hierarchy["l0_platform_context"]
                if isinstance(onboard_payload_groups, dict):
                    selected_list = slot_val if isinstance(slot_val, list) else []
                    effective_onboard, replacements = payload_editor.compute_onboard_replacements(
                        selected_list,
                        onboard_payload_groups,
                        payload_groups if isinstance(payload_groups, dict) else {},
                        payload_spec_v2=ps2 if isinstance(ps2, dict) else None,
                        catalog=catalog,
                        payload_metadata=payload_metadata,
                    )
                    held_by_gripper = payload_editor.compute_gripper_held_tools(
                        selected_list,
                        onboard_payload_groups,
                        payload_spec_v2=ps2 if isinstance(ps2, dict) else None,
                        catalog=catalog,
                        payload_metadata=payload_metadata,
                    )
                    slot_entry["base_onboard_payload_groups"] = copy.deepcopy(onboard_payload_groups)
                    slot_entry["onboard_payload_groups"] = effective_onboard
                    slot_entry["payload_replacements"] = replacements
                    slot_entry["payload_gripper_held"] = held_by_gripper
            except Exception as exc:
                logger.debug("build_frontend_ui_state: payload_groups unavailable: %s", exc)
        basis = getattr(manager, "field_basis", {}).get(key)
        if basis and slot_entry["status"] == "valid" and basis["value"] == slot_val and all(
                manager.task_state.get(k) == v for k, v in basis["inputs"].items()):
            slot_entry["basis"] = basis
        result.append(slot_entry)

    return result


# ─────────────────────────────────────────────────────────────────────────────
# 约束状态 (P1-2 修复：使用 Issue #14 权威 ValidationResult)
# ─────────────────────────────────────────────────────────────────────────────

def _serialize_violation(v: Any) -> dict[str, Any] | None:
    """序列化 Violation 结构，保留完整上下文（check_type, observed_value, threshold 等）。"""
    try:
        if isinstance(v, dict):
            raw = v
        elif hasattr(v, "to_dict"):
            raw = v.to_dict()
        else:
            raw = {
                "constraint_id": getattr(v, "constraint_id", ""),
                "constraint_name": getattr(v, "constraint_name", ""),
                "message": getattr(v, "message", str(v)),
                "severity": getattr(v, "severity", "warning"),
                "related_fields": getattr(v, "related_fields", []),
                "check_type": getattr(v, "check_type", ""),
                "observed_value": getattr(v, "observed_value", None),
                "threshold": getattr(v, "threshold", None),
            }

        related_fields = list(raw.get("related_fields") or [])
        code = str(raw.get("code") or raw.get("constraint_id") or "")
        field = str(raw.get("field") or (related_fields[0] if related_fields else ""))
        constraint_id = str(raw.get("constraint_id") or code)
        message_en = EN_CONSTRAINT_MESSAGES.get(constraint_id)

        return {
            "code": code,
            "constraint_id": constraint_id,
            "constraint_name": str(raw.get("constraint_name") or ""),
            "message": str(raw.get("message") or ""),
            **({"message_en": message_en} if message_en else {}),
            "severity": str(raw.get("severity") or "warning"),
            "field": field,
            "related_fields": related_fields,
            "check_type": str(raw.get("check_type") or ""),
            "observed_value": raw.get("observed_value"),
            "threshold": raw.get("threshold"),
        }
    except Exception:
        return None


_ROBOT_STATE_SELECTOR_KEYS = {
    "equipment_family",
    "equipment_type",
    "equipment_unit_id",
    "equipment_name",
}


def _valid_slot_value(slot_snapshot: dict[str, Any], key: str) -> Any:
    slot_data = slot_snapshot.get(key)
    if not isinstance(slot_data, dict):
        return None
    if slot_data.get("status") != "valid":
        return None
    value = slot_data.get("value")
    return value if value not in (None, "") else None


def _resolve_current_status_ref(manager: "DialogueManager", unit_id: str) -> str | None:
    try:
        state_info = getattr(getattr(manager, "kb", None), "state_info", None)
        resolver = getattr(state_info, "resolve_status_ref", None)
        if callable(resolver):
            resolved = resolver(unit_id)
            return str(resolved) if resolved not in (None, "") else None
    except Exception:
        return None
    return None


def _state_snapshot_matches_current_unit(
    manager: "DialogueManager",
    state_snapshot: Any,
) -> bool:
    """Runtime state may only be exposed for the currently valid concrete unit."""
    if not isinstance(state_snapshot, dict) or not state_snapshot:
        return True

    try:
        slot_snapshot = manager.slot_store.get_slot_snapshot()
    except Exception:
        return True
    if not isinstance(slot_snapshot, dict):
        return True

    # Older unit tests and callers may construct a manager without robot slots.
    # In that case there is no current selector evidence to compare against.
    if not any(key in slot_snapshot for key in _ROBOT_STATE_SELECTOR_KEYS):
        return True

    current_unit = _valid_slot_value(slot_snapshot, "equipment_unit_id")
    if current_unit is None:
        return False
    current_unit = str(current_unit)

    snapshot_unit = (
        state_snapshot.get("unit_id")
        or state_snapshot.get("equipment_unit_id")
    )
    if snapshot_unit not in (None, ""):
        return str(snapshot_unit) == current_unit

    snapshot_status_ref = state_snapshot.get("status_ref")
    current_status_ref = _resolve_current_status_ref(manager, current_unit)
    if snapshot_status_ref not in (None, "") and current_status_ref:
        return str(snapshot_status_ref) == current_status_ref

    # If a concrete unit exists but the snapshot lacks comparable identifiers,
    # keep compatibility with legacy ValidationResult producers.
    return True


def _build_constraint_state(manager: "DialogueManager") -> dict:
    """
    构建约束状态。
    P1-2 修复 & 五、六要求：优先使用 ValidationResult 权威结构，严禁 OR 匹配过宽识别 acknowledgement。
    支持 ValidationResult 对象与 dict 结构。
    """
    hard_violations = []
    soft_warnings = []
    ignored_soft_warnings = []
    legacy_acknowledgements = []
    all_serialized_violations = []
    overall_status = "none"
    validated_at = None
    task_version = 0
    validation_version = 0
    validation_fingerprint = None
    state_snapshot = {}
    error_msg = None
    source = "none"

    # 1. 尝试使用 SlotStore 中的 ValidationResult
    val_result = None
    try:
        if hasattr(manager.slot_store, "validation_result"):
            val_result = manager.slot_store.validation_result
    except Exception:
        pass

    if val_result is not None:
        source = "validation_result"
        try:
            if isinstance(val_result, dict):
                overall_status = val_result.get("overall_status") or val_result.get("status", "none")
                validated_at = val_result.get("validated_at")
                task_version = val_result.get("task_version", 0)
                validation_version = val_result.get("validation_version", 0)
                validation_fingerprint = val_result.get("validation_fingerprint")
                state_snapshot = val_result.get("state_snapshot") or {}
                raw_violations = val_result.get("violations", []) or []
                error_msg = val_result.get("error")
            else:
                overall_status = getattr(val_result, "overall_status", "none")
                validated_at = getattr(val_result, "validated_at", None)
                task_version = getattr(val_result, "task_version", 0)
                validation_version = getattr(val_result, "validation_version", 0)
                validation_fingerprint = getattr(val_result, "validation_fingerprint", None)
                state_snapshot = getattr(val_result, "state_snapshot", {}) or {}
                raw_violations = getattr(val_result, "violations", []) or []
                error_msg = getattr(val_result, "error", None)

            for v in raw_violations:
                v_dict = _serialize_violation(v)
                if v_dict is None:
                    continue
                all_serialized_violations.append(v_dict)
                if v_dict["severity"] == "hard":
                    hard_violations.append(v_dict)
                else:
                    soft_warnings.append(v_dict)

            # 获取有效 acknowledgement:
            # 优先调用 DialogueManager 独有的 _get_valid_acknowledgements 过滤逻辑
            valid_ack_objs = []
            if hasattr(manager, "_get_valid_acknowledgements") and callable(manager._get_valid_acknowledgements):
                try:
                    res_acks = manager._get_valid_acknowledgements(val_result)
                    if isinstance(res_acks, list):
                        valid_ack_objs = res_acks
                except Exception:
                    valid_ack_objs = []

            status_ref = state_snapshot.get("status_ref", "") if isinstance(state_snapshot, dict) else ""
            state_ver = state_snapshot.get("state_version", 0) if isinstance(state_snapshot, dict) else 0
            violation_ids = {v["constraint_id"] for v in soft_warnings}
            soft_warning_by_id = {
                v["constraint_id"]: v
                for v in soft_warnings
                if v.get("constraint_id")
            }

            raw_acks = getattr(manager.slot_store, "validation_acknowledgements", []) or []
            for ack in raw_acks:
                ack_dict = ack.to_dict() if hasattr(ack, "to_dict") else (ack if isinstance(ack, dict) else {})
                ack_cid = ack_dict.get("constraint_id")
                ack_tv = ack_dict.get("task_version")
                ack_vv = ack_dict.get("validation_version")
                ack_fp = ack_dict.get("validation_fingerprint")
                ack_sr = ack_dict.get("status_ref")
                ack_sv = ack_dict.get("state_version")

                # 状态与关联确认判定：在 valid_ack_objs 中，或遥测状态与校验指纹一致且历史版本有效
                is_valid = (
                    ack in valid_ack_objs or
                    (
                        ack_cid != "C032" and ack_cid in violation_ids and
                        ack_tv is not None and
                        ack_tv <= task_version and
                        ack_sr == status_ref and
                        ack_sv == state_ver and
                        (ack_fp == validation_fingerprint or ack_fp is None)
                    )
                )

                if is_valid:
                    ignored_soft_warnings.append({
                        **soft_warning_by_id.get(ack_cid, {}),
                        **ack_dict,
                    })
                else:
                    legacy_acknowledgements.append(ack_dict)

            # 从 soft_warnings 中移除已被有效确认忽略的条目，
            # 避免已忽略的警告仍在 soft_warnings 里出现，导致前端持续展示。
            if ignored_soft_warnings:
                ignored_cids = {a.get("constraint_id") for a in ignored_soft_warnings}
                soft_warnings = [w for w in soft_warnings if w.get("constraint_id") not in ignored_cids]

        except Exception as exc:
            logger.warning("解析 ValidationResult 失败，退回降级逻辑: %s", exc)
            val_result = None

    # 2. 降级逻辑（当 validation_result 不存在时）
    if val_result is None:
        source = "fallback"
        violations = []
        try:
            violations = list(manager._blocking_violations or [])
        except AttributeError:
            pass

        for v in violations:
            v_dict = _serialize_violation(v)
            if v_dict is None:
                continue
            all_serialized_violations.append(v_dict)
            if v_dict["severity"] == "hard":
                hard_violations.append(v_dict)
            else:
                soft_warnings.append(v_dict)

        try:
            whitelist = manager._soft_whitelist or set()
            for item in whitelist:
                if isinstance(item, (tuple, list)) and len(item) >= 3:
                    ignored_soft_warnings.append({
                        "field": item[0],
                        "value": item[1],
                        "constraint_id": item[2],
                    })
        except AttributeError:
            pass

        # 降级路径同样从 soft_warnings 剔除已白名单的条目
        if ignored_soft_warnings:
            ignored_cids = {a.get("constraint_id") for a in ignored_soft_warnings}
            soft_warnings = [w for w in soft_warnings if w.get("constraint_id") not in ignored_cids]

        phase = getattr(manager, "phase", "collecting")
        if phase == "blocked_hard":
            overall_status = "blocked_hard"
        elif phase == "blocked_soft":
            overall_status = "blocked_soft"
        elif hard_violations:
            overall_status = "blocked_hard"
        elif soft_warnings:
            overall_status = "warning"

    if not _state_snapshot_matches_current_unit(manager, state_snapshot):
        source = "stale_validation_result"
        overall_status = "none"
        validated_at = None
        task_version = 0
        validation_version = 0
        validation_fingerprint = None
        state_snapshot = {}
        error_msg = None
        hard_violations = []
        soft_warnings = []
        ignored_soft_warnings = []
        legacy_acknowledgements = []
        all_serialized_violations = []

    return {
        "source": source,
        "status": overall_status,
        "overall_status": overall_status,
        "validated_at": validated_at,
        "task_version": task_version,
        "validation_version": validation_version,
        "validation_fingerprint": validation_fingerprint,
        "state_snapshot": state_snapshot,
        "violations": all_serialized_violations,
        "hard_violations": hard_violations,
        "soft_warnings": soft_warnings,
        "ignored_soft_warnings": ignored_soft_warnings,
        "legacy_acknowledgements": legacy_acknowledgements,
        "error": error_msg,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 主入口
# ─────────────────────────────────────────────────────────────────────────────

def _robot_candidates(manager, slots):
    unit = next((slot for slot in slots if slot["key"] == "equipment_unit_id"), None)
    draft_id = manager.task_state.get("internal_id")
    if not unit or not draft_id:
        return {}
    history = getattr(manager, "conversation_history", ()) or ()
    reply = history[-1].get("content", "") if history and history[-1].get("role") == "assistant" else ""
    asked = len(history) >= 2 and device_authorization.asks_for_unit_options(history[-2].get("content", ""))
    recovery = any(fragment in reply for fragment in ("机号已不在本单候选", "原选项已不在当前任务的候选", "无法获取设备候选", "无法核对设备候选",
                                                    "机号未登记", "请核对机器人编号", "暂无可选设备"))
    pending = [slot["key"] for slot in slots if "guidance" in slot and not slot["guidance"]["deferred"]]
    unit_help = getattr(manager, "field_attempts", {}).get("equipment_unit_id", {})
    expanded = (asked or recovery or unit_help.get("count") == 2
                or bool(device_authorization.menu_rows(reply.rsplit("\n\n", 1)[-1], explicit=True))
                or unit["status"] in {"invalid", "conflict"}
                or intake_guidance.next_field(pending) in {"equipment_class", "equipment_family",
                                                          "equipment_type", "equipment_unit_id"})
    if not expanded and unit["status"] == "valid":
        return {}
    result = dict(draft_id=draft_id, expanded=expanded, items=[], status="collapsed")
    if expanded:
        try:
            result["items"] = compatible_unit_cards(manager.kb, manager.task_state["task_type_key"], manager.task_state)
            result["status"] = "ready" if result["items"] else "empty"
        except (RobotSelectionDataError, OSError):
            result["status"] = "unavailable"
    return {"robot_candidates": result}


def _build_frontend_ui_state_locked(manager: "DialogueManager") -> dict:
    """
    从 DialogueManager 当前状态构建统一 ui_state 字典。
    """
    try:
        phase = getattr(manager, "phase", "collecting")
        dialogue_mode = getattr(manager, "dialogue_mode", "task_collection")
        mode = getattr(manager, "mode", "normal")

        task_type_key = None
        task_id = None
        task_id_preview = None
        try:
            if hasattr(manager, "task_state") and isinstance(manager.task_state, dict):
                task_type_key = manager.task_state.get("task_type_key")
                task_id = manager.task_state.get("task_id")
            task_id_preview = getattr(manager, "task_id_preview", None)
        except Exception:
            pass

        slot_snapshot = {}
        slot_version = 0
        try:
            slot_snapshot = manager.slot_store.get_slot_snapshot()
            slot_version = int(draft_version(manager))
        except Exception as exc:
            logger.warning("build_frontend_ui_state: get_slot_snapshot 失败: %s", exc)

        slots = _build_slots(manager, slot_snapshot=slot_snapshot)
        from .time_decision import KEYS, review
        from . import key_field_evidence as evidence
        pending_keys = evidence.pending(getattr(manager.slot_store, "unresolved", []) or [])
        for slot in slots:
            if slot["key"] in pending_keys:
                slot.update(status="unresolved", validation_error=evidence.message(slot["key"]))
        pending_window = review(getattr(manager.slot_store, "unresolved", []) or [])
        if pending_window:
            for slot in slots:
                if slot["key"] in KEYS:
                    slot.update(status="unresolved", validation_error=pending_window["message"])
        constraint_state = _build_constraint_state(manager)
        result = getattr(getattr(manager, "slot_store", None), "validation_result", None)
        if constraint_state["source"] == "validation_result" and result:
            get = result.get if isinstance(result, dict) else lambda key, default: getattr(result, key, default)
            constraint_state["checks"] = dict(get("checks", {}) or {})
            constraint_state["purpose"] = get("purpose", "")
        if (constraint_state["overall_status"] in ("valid", "pending_runtime_validation")
                and (phase == "collecting" or constraint_state.get("purpose") == "interactive")):
            constraint_state.update(status="missing", overall_status="missing")
        actions = _compute_actions(phase, dialogue_mode)
        incomplete = phase == "confirming" and missing_required(manager)
        if incomplete and constraint_state["overall_status"] in ("valid", "pending_runtime_validation"):
            constraint_state.update(status="missing", overall_status="missing")
        if incomplete or pending_window or pending_keys or has_conflict(manager):
            actions = {**actions, "can_publish": False, "can_confirm": False}
        checks = constraint_state.get("checks", {})
        if checks.get("C019") == "passed" and constraint_state["state_snapshot"]:
            snap_state = (constraint_state["state_snapshot"] or {}).get("state")
            live_problems = {}
            if (checks.get("C032") != "soft" and isinstance(snap_state, dict)
                    and (OBSERVATIONS in snap_state or uses_system_clock())):
                try:
                    live_problems = observation_problems(
                        snap_state, get_telemetry_clock(), observation_age_limits(manager.kb.get_constraints())
                    )
                except Exception:
                    live_problems = {}
            if live_problems:
                constraint_state["telemetry_freshness"] = {
                    "usable": False, "status": "stale", "problems": live_problems,
                }
                actions = {**actions, "can_publish": False, "can_confirm": False}
            else:
                constraint_state["telemetry_freshness"] = {"usable": True, "status": "at_validation"}
        elif checks.get("C019") in {"hard", "soft", "missing"}:
            constraint_state["telemetry_freshness"] = {"usable": False, "status": "stale"}
            actions = {**actions, "can_publish": False, "can_confirm": False}
        anomaly_report = getattr(manager, "_field_anomaly_report", None)
        if anomaly_report:
            constraint_state["field_anomaly_report"] = dict(anomaly_report)
            actions = {**actions, "can_publish": False, "can_confirm": False}
        if checks.get("C032") == "soft":
            constraint_state["runtime_validation_deferred"] = True
        read_only = _compute_read_only(phase, dialogue_mode)
        review_id = getattr(manager, "archive_review_id", None)
        needs_review = isinstance(review_id, str) and bool(review_id)
        if needs_review:
            actions = dict.fromkeys(actions, False)
            read_only = True

        if not read_only and actions.get("can_modify"):
            deferred = getattr(manager, "deferred_guidance", ())
            for slot in slots:
                if slot["status"] == "missing" and slot["schema_type"] not in ("auto", "fixed"):
                    slot["guidance"] = intake_guidance.field_guidance(slot, deferred)
                attempt = getattr(manager, "field_attempts", {}).get(slot["key"], {})
                if attempt.get("count") == 2 and slot["key"] != "equipment_unit_id" and slot["key"] not in deferred:
                    slot["repair"] = intake_guidance.field_guidance(slot, deferred)
                    if slot["key"] == "cable_type":
                        slot["repair"].update(kind="enum", term="管缆类型")
                    if slot["key"] == "end_time":
                        slot["repair"].update(kind="window", term="作业时段", help={
                            "zh": "请一起核对开始和结束的北京时间。跨日时选好两个日期。",
                            "en": "Check both endpoints in Beijing time, including the date for an overnight job."})

        prompt = worksheet_options.last_row(manager).get("option_prompt")
        return {
            **({"option_menu": menu} if not read_only and actions.get("can_modify")
               and (menu := worksheet_options.click_menu(manager)) else {}),
            "prompt_fields": (prompt.get("fields", []) if worksheet_options.current(manager, prompt) else []),
            "state_status": "ok",
            "dialogue_mode": dialogue_mode,
            "mode": mode,
            "phase": phase,
            "workflow_phase": "archive_review" if needs_review else _compute_workflow_phase(phase),
            **({"archive_review_id": review_id} if needs_review else {}),
            "task_type_key": task_type_key,
            "task_id": task_id,
            "task_id_preview": task_id_preview,
            **(_robot_candidates(manager, slots) if not read_only and actions.get("can_modify") else {}),
            "slot_version": slot_version,
            "read_only": read_only,
            "slots": slots,
            "constraint_state": constraint_state,
            "actions": actions,
        }

    except Exception as exc:
        logger.error("build_frontend_ui_state 发生内部错误，fail closed: %s", exc, exc_info=True)
        return {
            "state_status": "error",
            "error_message": "暂时无法读取草稿状态，请刷新后重试。",
            "dialogue_mode": "task_collection",
            "mode": "normal",
            "phase": "collecting",
            "workflow_phase": "collecting",
            "task_type_key": None,
            "task_id": None,
            "task_id_preview": None,
            "slot_version": 0,
            "read_only": True,
            "slots": [],
            "constraint_state": {
                "status": "none",
                "overall_status": "none",
                "hard_violations": [],
                "soft_warnings": [],
                "ignored_soft_warnings": [],
            },
            "actions": {
                "can_send": False,
                "can_modify": False,
                "can_confirm": False,
                "can_ignore_soft_warning": False,
                "can_publish": False,
                "can_cancel": False,
            },
        }


def build_frontend_ui_state(manager: "DialogueManager") -> dict:
    """Build a coherent UI snapshot under the manager's per-session lock."""
    try:
        manager_lock = getattr(manager, "_session_lock", None)
        lock_context = (
            manager_lock
            if hasattr(manager_lock, "__enter__")
            else nullcontext()
        )
        with lock_context:
            return _build_frontend_ui_state_locked(manager)
    except Exception:
        return _build_frontend_ui_state_locked(manager)
