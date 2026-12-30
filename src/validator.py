"""
validator.py — 结构化约束验证服务 (Issue #14 增强版)
- 支持基于具体单机 (unit_id -> status_ref) 的严格遥测状态快照提取
- 支持 ValidationResult 结构化输出（包含指纹、版本号、快照、错误信息与违规列表）
- 区分交互中(interactive)、预览(preview)、发布(publish)与运行时(runtime_execution)不同目的
- 支持未来任务标记 pending_runtime_validation
"""

import copy
import hashlib
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .constraint_config import CHECK_FIELDS as _CHECK_FIELDS
from .coord_parser import parse_coord_value
from .exceptions import (
    StateSelectorError,
    StateSnapshotValidationError,
)
from .knowledge_retriever import (
    KnowledgeBase,
    RobotSelectionDataError,
    robot_selection_result_contract_error,
)
from .safety_checks import admission_gaps, missing_inputs, required_rules
from .oilfield_linker import OilfieldEntityLinker
from .simulated_time import get_current_datetime, get_telemetry_clock, uses_system_clock
from .state_info import TELEMETRY_MAX_FUTURE_SKEW_SECONDS
from .task_time import BEIJING_TZ, task_instant
from .telemetry_observations import (
    FIELD_ALIASES, OBSERVATIONS, observation_age_limits, observation_problem_message, observation_problems,
)


START_TIME_PAST_GRACE_MINUTES = 5


def _matches_numeric_thresholds(value: Any, thresholds: dict[str, Any]) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"telemetry value must be numeric, got {type(value).__name__}")
    if not math.isfinite(float(value)):
        raise ValueError("telemetry value must be finite")
    if "min_exclusive" in thresholds and value <= thresholds["min_exclusive"]:
        return False
    if "min_inclusive" in thresholds and value < thresholds["min_inclusive"]:
        return False
    if "max_exclusive" in thresholds and value >= thresholds["max_exclusive"]:
        return False
    if "max_inclusive" in thresholds and value > thresholds["max_inclusive"]:
        return False
    return True


def _display_threshold(thresholds: dict[str, Any]) -> Any:
    for key in ("max_inclusive", "min_exclusive", "min_inclusive", "max_exclusive"):
        if key in thresholds:
            return thresholds[key]
    return None


@dataclass
class Violation:
    constraint_id: str
    constraint_name: str
    message: str
    severity: str          # "hard" | "soft" | "warning"
    related_fields: list[str] = field(default_factory=list)
    check_type: str = ""
    observed_value: Any = None
    threshold: Any = None

    def to_dict(self) -> dict:
        return {
            "constraint_id": self.constraint_id,
            "constraint_name": self.constraint_name,
            "message": self.message,
            "severity": self.severity,
            "related_fields": copy.deepcopy(self.related_fields),
            "check_type": self.check_type,
            "observed_value": copy.deepcopy(self.observed_value),
            "threshold": copy.deepcopy(self.threshold),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Violation":
        if not isinstance(data, dict):
            raise TypeError("Violation data must be a dictionary")
        return cls(
            constraint_id=str(data.get("constraint_id", "")),
            constraint_name=str(data.get("constraint_name", "")),
            message=str(data.get("message", "")),
            severity=str(data.get("severity", "warning")),
            related_fields=list(data.get("related_fields", []) or []),
            check_type=str(data.get("check_type", "")),
            observed_value=copy.deepcopy(data.get("observed_value")),
            threshold=copy.deepcopy(data.get("threshold")),
        )


@dataclass
class ValidationResult:
    overall_status: str     # "valid" | "pending_runtime_validation" | "warning" | "blocked_soft" | "blocked_hard" | "validation_error"
    validated_at: str
    task_version: int
    validation_version: int
    validation_fingerprint: str
    state_snapshot: dict | None
    violations: list[Violation] = field(default_factory=list)
    error: dict | None = None
    purpose: str = ""
    checks: dict[str, str] = field(default_factory=dict)

    @property
    def admission_status(self):
        if self.purpose == "interactive" and self.overall_status in ("valid", "pending_runtime_validation"):
            return "missing"
        return self.overall_status

    def to_dict(self) -> dict:
        return {
            "overall_status": self.overall_status,
            "purpose": self.purpose,
            "checks": self.checks.copy(),
            "validated_at": self.validated_at,
            "task_version": self.task_version,
            "validation_version": self.validation_version,
            "validation_fingerprint": self.validation_fingerprint,
            "state_snapshot": copy.deepcopy(self.state_snapshot),
            "violations": [v.to_dict() if hasattr(v, "to_dict") else copy.deepcopy(v) for v in self.violations],
            "error": copy.deepcopy(self.error),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ValidationResult":
        if not isinstance(data, dict):
            raise TypeError("ValidationResult data must be a dictionary")
        raw_violations = data.get("violations", []) or []
        violations = [
            v if isinstance(v, Violation) else Violation.from_dict(v)
            for v in raw_violations
            if isinstance(v, (dict, Violation))
        ]
        return cls(
            overall_status=str(data.get("overall_status", "validation_error")),
            purpose=str(data.get("purpose", "")),
            checks=dict(data.get("checks") or {}),
            validated_at=str(data.get("validated_at", "")),
            task_version=int(data.get("task_version", 1)),
            validation_version=int(data.get("validation_version", 1)),
            validation_fingerprint=str(data.get("validation_fingerprint", "")),
            state_snapshot=copy.deepcopy(data.get("state_snapshot")),
            violations=violations,
            error=copy.deepcopy(data.get("error")),
        )


_DYNAMIC_CHECKS = {
    "current_velocity",
    "turbidity",
    "obstacle_dense",
    "mothership_support",
    "state_confidence",
    "state_timestamp",
    "robot_overall_status",
    "robot_survival_status",
    "robot_thruster_status",
    "robot_depth_keeping_status",
    "robot_sonar_status",
    "robot_vision_status",
    "robot_manipulator_status",
    "robot_communication_status",
}


def is_telemetry_readiness(violation: Violation) -> bool:
    return violation.constraint_id == "C019" and violation.check_type == "state_timestamp"


def _compute_fingerprint(
    task_version: int,
    status_ref: str | None,
    state_version: int | None,
    violations: list[Violation],
    error: dict | None,
) -> str:
    parts = [
        f"tv:{task_version}",
        f"sref:{status_ref or ''}",
        f"sver:{state_version or 0}",
        f"err:{error.get('code') if error else ''}",
    ]
    v_parts = []
    for v in sorted(violations, key=lambda x: x.constraint_id):
        v_parts.append(f"{v.constraint_id}:{v.severity}:{v.observed_value}")
    parts.append("v:[" + ",".join(v_parts) + "]")
    raw = "|".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class TaskValidator:

    def __init__(self, kb: KnowledgeBase):
        self.kb = kb

    # ──────────────────────────────────────────────────────────────────────────
    # 静态数据校验辅助函数 (Fail-Closed)
    # ──────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _validate_water_depth_value(val: Any) -> tuple[float | None, dict | None]:
        if val is None:
            return None, None
        if isinstance(val, bool):
            return None, {"code": "INVALID_WATER_DEPTH", "message": "水深 (water_depth) 不能为布尔值。"}
        if isinstance(val, (int, float, str)):
            try:
                f_val = float(val)
            except (ValueError, TypeError):
                return None, {"code": "INVALID_WATER_DEPTH", "message": f"水深 (water_depth='{val}') 格式非法，无法解析为数字。"}
            import math
            if math.isnan(f_val) or math.isinf(f_val):
                return None, {"code": "INVALID_WATER_DEPTH", "message": f"水深 (water_depth='{val}') 不能为 NaN 或 Inf。"}
            if f_val <= 0:
                return None, {"code": "INVALID_WATER_DEPTH", "message": f"水深 (water_depth={f_val}) 必须为大于 0 的正数。"}
            return f_val, None
        return None, {"code": "INVALID_WATER_DEPTH", "message": f"水深 (water_depth) 类型非法: {type(val).__name__}"}

    @staticmethod
    def _validate_time_value(val: Any, field_name: str) -> tuple[datetime | None, dict | None]:
        if val is None or (isinstance(val, str) and val.strip() == ""):
            return None, None
        if isinstance(val, bool):
            return None, {"code": "MALFORMED_TIME_FORMAT", "message": f"{field_name} 不能为布尔值。"}
        if not isinstance(val, (str, datetime)):
            return None, {"code": "MALFORMED_TIME_FORMAT", "message": f"{field_name} 类型非法。"}
        try:
            dt = task_instant(val).astimezone(BEIJING_TZ)
        except (ValueError, OverflowError):
            return None, {"code": "MALFORMED_TIME_FORMAT", "message": f"{field_name} ('{val}') 时间格式非法，无法解析。"}
        return dt, None

    @staticmethod
    def _validate_max_depth_m_value(max_depth_raw: Any, rov_name: str = "") -> tuple[float | None, dict | None]:
        if max_depth_raw is None:
            return None, {"code": "INVALID_ROV_MAX_DEPTH", "message": f"机器人 '{rov_name}' 规格中缺少最大作业深度 (max_depth_m)。"}
        if isinstance(max_depth_raw, bool):
            return None, {"code": "INVALID_ROV_MAX_DEPTH", "message": f"机器人 '{rov_name}' 最大作业深度 (max_depth_m) 不能为布尔值。"}
        if isinstance(max_depth_raw, (int, float, str)):
            try:
                max_depth = float(max_depth_raw)
            except (ValueError, TypeError):
                return None, {"code": "INVALID_ROV_MAX_DEPTH", "message": f"机器人 '{rov_name}' 最大作业深度 (max_depth_m='{max_depth_raw}') 无法解析为数字。"}
            import math
            if math.isnan(max_depth) or math.isinf(max_depth):
                return None, {"code": "INVALID_ROV_MAX_DEPTH", "message": f"机器人 '{rov_name}' 最大作业深度 (max_depth_m='{max_depth_raw}') 不能为 NaN 或 Inf。"}
            if max_depth <= 0:
                return None, {"code": "INVALID_ROV_MAX_DEPTH", "message": f"机器人 '{rov_name}' 最大作业深度 (max_depth_m={max_depth}) 必须为大于 0 的正数。"}
            return max_depth, None
        return None, {"code": "INVALID_ROV_MAX_DEPTH", "message": f"机器人 '{rov_name}' 最大作业深度 (max_depth_m) 类型非法。"}

    # ──────────────────────────────────────────────────────────────────────────
    # 公开接口
    # ──────────────────────────────────────────────────────────────────────────

    def validate_robot_selection_tuple(
        self,
        task_state: dict,
        *,
        require_unit: bool = False,
    ) -> tuple[dict | None, dict | None]:
        """Validate a complete robot tuple without reading runtime telemetry."""
        if self.kb is None:
            return None, None
        validator = getattr(self.kb, "validate_robot_selection_from_task_state", None)
        if not callable(validator):
            has_robot_fields = any(
                task_state.get(k) is not None
                for k in ("equipment_type", "equipment_name", "equipment_unit_id", "equipment_class", "robot_class")
            )
            if (require_unit or task_state.get("equipment_unit_id") is not None) and has_robot_fields:
                return None, {
                    "code": "STATIC_ROBOT_VALIDATOR_UNAVAILABLE",
                    "message": "机器人四级静态校验器不可用，无法安全继续。",
                }
            return None, None
        try:
            selection = validator(task_state, require_unit=require_unit)
            missing_key = robot_selection_result_contract_error(
                task_state,
                selection,
                require_unit=require_unit,
            )
            if missing_key is not None:
                return None, {
                    "code": "STATIC_ROBOT_VALIDATOR_FAILURE",
                    "message": (
                        "机器人四级静态校验器返回结果不完整，"
                        f"缺少规范字段 {missing_key}。"
                    ),
                }
            return selection, None
        except RobotSelectionDataError as exc:
            return None, {
                "code": exc.error_code,
                "message": f"机器人四级选择关系不一致：{exc}",
                "details": exc.to_dict(),
            }
        except Exception as exc:
            return None, {
                "code": "STATIC_ROBOT_VALIDATOR_FAILURE",
                "message": f"机器人四级静态校验失败：{exc}",
            }

    def _validate_partial_robot_selection_feasibility(
        self,
        task_state: dict,
        canonical_selection: dict | None,
    ) -> dict | None:
        """Fail closed when an explicit Class/Family has no feasible child.

        Concrete Variant/Unit selections deliberately stay on the normal
        constraint path so the existing depth and runtime gates can report
        C004/C020 with their more specific diagnostics.
        """
        if not isinstance(task_state, dict) or not isinstance(
            canonical_selection,
            dict,
        ):
            return None
        if task_state.get("equipment_type") is not None or task_state.get(
            "equipment_unit_id"
        ) is not None:
            return None

        has_explicit_class = task_state.get("equipment_class") is not None
        has_explicit_family = task_state.get("equipment_family") is not None
        task_type_key = task_state.get("task_type_key")
        if not task_type_key or not (has_explicit_class or has_explicit_family):
            return None

        domain_builder = getattr(
            self.kb,
            "get_feasible_robot_selection_domain",
            None,
        )
        if not callable(domain_builder):
            return None

        try:
            domain = domain_builder(task_type_key, task_state)
        except RobotSelectionDataError as exc:
            return {
                "code": exc.error_code,
                "message": f"机器人候选域校验失败：{exc}",
                "details": exc.to_dict(),
            }
        except Exception as exc:
            return {
                "code": "ROBOT_FEASIBILITY_CHECK_FAILED",
                "message": f"机器人候选域计算失败：{exc}",
            }

        if not isinstance(domain, dict) or not isinstance(
            domain.get("classes"),
            list,
        ):
            return {
                "code": "ROBOT_FEASIBILITY_CHECK_FAILED",
                "message": "机器人候选域返回了非法结构，无法安全继续。",
            }

        class_id = (
            (canonical_selection.get("robot_class") if canonical_selection else None)
            or self.kb._resolve_class_key(str(task_state.get("equipment_class") or ""))
        )
        class_node = next(
            (
                item
                for item in domain.get("classes", [])
                if item.get("class_id") == class_id
            ),
            None,
        )
        family_id = (
            (canonical_selection.get("family_id") if canonical_selection else None)
            or self.kb._resolve_family_key(str(task_state.get("equipment_family") or ""))
        )

        # 优先防线：若仅显式指定了 equipment_family 而未指定 equipment_class，依据 Capabilities 筛选出的 domain 自动查找对应的父级 class_node
        if class_node is None and has_explicit_family and family_id:
            for c_node in domain.get("classes", []):
                if any(
                    f_node.get("family_id") == family_id
                    for f_node in c_node.get("families", [])
                ):
                    class_node = c_node
                    class_id = c_node.get("class_id")
                    break

        family_node = None
        if class_node is not None and has_explicit_family:
            family_node = next(
                (
                    item
                    for item in class_node.get("families", [])
                    if item.get("family_id") == family_id
                ),
                None,
            )

        # 若选定了 class_node 且未指定 family_id 时，只要 class_node 包含可行的 families 候选，说明处于正常等待选择阶段，不触发硬约束违规
        if class_node is not None and (
            (not has_explicit_family and bool(class_node.get("families")))
            or family_node is not None
        ):
            return None

        selected_level = "Family" if has_explicit_family else "Class"
        selected_value = family_id if has_explicit_family else class_id
        return {
            "code": "NO_FEASIBLE_ROBOT_CANDIDATE",
            "message": (
                f"当前任务条件下，已选机器人 {selected_level} "
                f"'{selected_value}' 不符合作业能力要求 (Capabilities) 或没有可行的下级机器人候选。"
                "请修改任务条件或更换机器人选择。"
            ),
            "details": {
                "task_type_key": task_type_key,
                "selected_level": selected_level.lower(),
                "selected_value": selected_value,
            },
        }

    def _validate_concrete_robot_payload_feasibility(
        self,
        task_state: dict,
        canonical_selection: dict | None,
    ) -> dict | None:
        """Validate payload compatibility for a concrete selected Variant.

        Snapshot restore intentionally validates only the static four-level
        lineage.  Publish and execution need one additional fail-closed gate:
        a payload that was collected before (or in the same turn as) a robot
        change must still be supported by the final canonical Variant.
        """
        if not isinstance(task_state, dict) or task_state.get("payload") is None:
            return None
        if not isinstance(canonical_selection, dict):
            return None
        if task_state.get("equipment_type") is None and task_state.get(
            "equipment_unit_id"
        ) is None:
            return None

        fleet = getattr(self.kb, "robot_fleet", None)
        variants = fleet.get("model_variants") if isinstance(fleet, dict) else None
        evaluator = getattr(type(self.kb), "evaluate_static_robot_variant", None)
        authoritative_gate = isinstance(variants, dict) and callable(evaluator)
        if not authoritative_gate:
            # Compatibility fakes used by older callers expose the static tuple
            # API but do not own a fleet registry/evaluator.  They remain on the
            # legacy contract; real KnowledgeBase instances never use this path.
            return None

        variant_id = canonical_selection.get("variant_id")
        canonical_unit_id = canonical_selection.get("unit_id")
        explicit_unit_selector = task_state.get("equipment_unit_id")
        if explicit_unit_selector is not None:
            exact_unit_resolver = getattr(
                type(self.kb),
                "_resolve_robot_unit_exact",
                None,
            )
            if not callable(exact_unit_resolver):
                return {
                    "code": "STATIC_ROBOT_VALIDATOR_FAILURE",
                    "message": "权威机器人注册表缺少精确 Unit 解析器。",
                }
            try:
                explicit_unit = exact_unit_resolver(
                    self.kb,
                    explicit_unit_selector,
                    task_state.get("task_type_key"),
                )
            except RobotSelectionDataError as exc:
                return {
                    "code": "STATIC_ROBOT_VALIDATOR_FAILURE",
                    "message": f"显式机器人 Unit 无法安全解析：{exc}",
                    "details": exc.to_dict(),
                }
            explicit_unit_id = (
                explicit_unit.get("unit_id")
                if isinstance(explicit_unit, dict)
                else None
            )
            if not isinstance(explicit_unit_id, str) or not explicit_unit_id:
                return {
                    "code": "STATIC_ROBOT_VALIDATOR_FAILURE",
                    "message": (
                        f"显式机器人 Unit '{explicit_unit_selector}' 无法在 "
                        "fleet registry 中唯一解析。"
                    ),
                }
            if canonical_unit_id != explicit_unit_id:
                return {
                    "code": "STATIC_ROBOT_VALIDATOR_FAILURE",
                    "message": (
                        f"显式机器人 Unit '{explicit_unit_id}' 与静态校验器返回的 "
                        f"canonical Unit '{canonical_unit_id}' 不一致。"
                    ),
                }

        if isinstance(canonical_unit_id, str) and canonical_unit_id.strip():
            # Independently bind Unit -> Variant from the registry.  This both
            # fills a legacy helper omission and rejects a malformed helper
            # result that pairs a real Unit with the wrong Variant.
            fleet_units = fleet.get("fleet_units")
            matching_units = [
                unit
                for unit in (fleet_units if isinstance(fleet_units, list) else [])
                if isinstance(unit, dict)
                and unit.get("unit_id") == canonical_unit_id
            ]
            if len(matching_units) != 1:
                return {
                    "code": "STATIC_ROBOT_VALIDATOR_FAILURE",
                    "message": (
                        f"canonical unit_id '{canonical_unit_id}' 无法在 fleet registry "
                        "中唯一绑定机器人型号。"
                    ),
                }
            registry_variant_id = matching_units[0].get("variant_id")
            if (
                isinstance(variant_id, str)
                and variant_id.strip()
                and variant_id != registry_variant_id
            ):
                return {
                    "code": "STATIC_ROBOT_VALIDATOR_FAILURE",
                    "message": (
                        f"canonical unit_id '{canonical_unit_id}' 属于型号 "
                        f"'{registry_variant_id}'，但静态校验器返回 '{variant_id}'。"
                    ),
                }
            variant_id = registry_variant_id

        if not isinstance(variant_id, str) or not variant_id.strip():
            # Unit-level tuple results historically only guaranteed unit_id.
            # If neither a concrete Unit nor Variant is available, the
            # authoritative publish gate cannot safely determine capabilities.
            return {
                "code": "STATIC_ROBOT_VALIDATOR_FAILURE",
                "message": (
                    "机器人四级静态校验器未返回 canonical variant_id，"
                    "且无法由 canonical unit_id 安全反推。"
                ),
            }

        variant_cfg = variants.get(variant_id)
        if not isinstance(variant_cfg, dict):
            return {
                "code": "ROBOT_FEASIBILITY_CHECK_FAILED",
                "message": (
                    f"无法读取已选机器人型号 '{variant_id}' 的载荷能力配置，"
                    "不能安全继续发布或执行。"
                ),
            }

        try:
            feasibility = evaluator(
                variant_id,
                variant_cfg,
                {"payload": copy.deepcopy(task_state.get("payload"))},
            )
        except RobotSelectionDataError as exc:
            return {
                "code": exc.error_code,
                "message": f"机器人载荷可行性校验失败：{exc}",
                "details": exc.to_dict(),
            }
        except Exception as exc:
            return {
                "code": "ROBOT_FEASIBILITY_CHECK_FAILED",
                "message": f"机器人载荷可行性校验失败：{exc}",
            }

        eligible = getattr(feasibility, "eligible", None)
        reasons = getattr(feasibility, "reasons", None)
        if not isinstance(eligible, bool) or not isinstance(reasons, tuple):
            return {
                "code": "ROBOT_FEASIBILITY_CHECK_FAILED",
                "message": "机器人载荷可行性校验器返回了非法结构。",
            }
        if eligible:
            return None
        return {
            "code": "ROBOT_SELECTION_NOT_FEASIBLE",
            "message": (
                f"已选机器人型号 '{variant_id}' 不支持当前载荷要求："
                + "; ".join(str(reason) for reason in reasons)
            ),
            "details": {
                "variant_id": variant_id,
                "payload": copy.deepcopy(task_state.get("payload")),
                "reasons": list(reasons),
            },
        }

    def validate_task(
        self,
        task_state: dict,
        *,
        task_version: int = 1,
        previous_result: ValidationResult | dict | None = None,
        purpose: str = "interactive",
        require_complete: bool = False,
    ) -> ValidationResult:
        """
        结构化约束校验服务主入口。
        purpose 可选: "interactive" | "preview" | "publish" | "runtime_execution"
        """
        try:
            validated_at = get_current_datetime().isoformat(timespec="seconds")
            is_now = self._is_task_start_now(task_state) if purpose != "runtime_execution" else True

            # 如果 previous_result 是 dict，安全还原为 ValidationResult 对象
            if isinstance(previous_result, dict):
                try:
                    previous_result = ValidationResult.from_dict(previous_result)
                except Exception:
                    previous_result = None

            # 校验原始输入字段的基础合法性 (water_depth, start_time, end_time)
            error_dict = None
            if error_dict is None and task_state.get("water_depth") is not None:
                _, w_err = self._validate_water_depth_value(task_state.get("water_depth"))
                if w_err:
                    error_dict = w_err

            if error_dict is None and task_state.get("start_time") is not None:
                _, st_err = self._validate_time_value(task_state.get("start_time"), "开始时间 (start_time)")
                if st_err:
                    error_dict = st_err

            if error_dict is None and task_state.get("end_time") is not None:
                _, et_err = self._validate_time_value(task_state.get("end_time"), "结束时间 (end_time)")
                if et_err:
                    error_dict = et_err

            canonical_selection = None
            if error_dict is None:
                canonical_selection, error_dict = self.validate_robot_selection_tuple(
                    task_state,
                    require_unit=purpose
                    in ("publish", "preview", "runtime_execution"),
                )

            # During collection, a task/robot capability mismatch is an
            # ordinary hard constraint (C001/C002), not malformed registry
            # structure.  Keep the strict static gate for publish/preview/
            # execution, while allowing the existing robot_category rules to
            # explain and block an incompatible interactive choice.
            if (
                purpose == "interactive"
                and error_dict is not None
                and error_dict.get("code")
                in {
                    "CLASS_NOT_ALLOWED_FOR_TASK",
                    "FAMILY_CAPABILITY_MISMATCH",
                }
                # C001/C002 need a concrete Variant/Unit from which to build
                # their robot-category fact.  With only Class/Family present,
                # suppressing the static error would leave no later check and
                # incorrectly accept an inadmissible partial selection.
                and (
                    task_state.get("equipment_type") is not None
                    or task_state.get("equipment_unit_id") is not None
                )
            ):
                error_dict = None

            if error_dict is None:
                error_dict = self._validate_partial_robot_selection_feasibility(
                    task_state,
                    canonical_selection,
                )

            if (
                error_dict is None
                and purpose in ("publish", "preview", "runtime_execution")
            ):
                error_dict = self._validate_concrete_robot_payload_feasibility(
                    task_state,
                    canonical_selection,
                )

            # 尝试确定具体单机并提取状态快照
            state_snapshot = None
            if error_dict is None:
                state_snapshot, error_dict = self._resolve_single_unit_snapshot(
                    task_state,
                    is_now=is_now,
                    purpose=purpose,
                )

            violations: list[Violation] = []
            defer_telemetry_error = (
                (purpose == "interactive" or (not is_now and purpose != "runtime_execution"))
                and error_dict is not None
                and error_dict.get("code") in ("INVALID_STATE_SNAPSHOT", "MISSING_TELEMETRY", "EXPIRED_TELEMETRY", "INVALID_STATE_DATA", "STATE_READ_FAILED")
            )

            checks = {}
            if purpose not in {"interactive", "preview", "publish", "runtime_execution"}:
                raise ValueError("未知的校验阶段")
            if error_dict is None:
                violations = self._run_checks(task_state, trigger_fields=None, state_snapshot=state_snapshot,
                                              purpose=purpose, checks=checks)
            elif defer_telemetry_error:
                # Missing live evidence does not stop collection or static planning.
                violations = self._run_checks(task_state, trigger_fields=None, state_snapshot=None, purpose=purpose, checks=checks)
                error_dict = None
            else:
                # 存在 validation_error 时，不得返回空违规列表
                code = error_dict.get("code") if (error_dict and error_dict.get("code")) else "VAL_ERR"
                payload_feasibility_error = code in {
                    "ROBOT_SELECTION_NOT_FEASIBLE",
                    "INVALID_PAYLOAD_REQUIREMENTS",
                    "INVALID_VARIANT_PAYLOAD_CONFIG",
                }
                feasibility_error = payload_feasibility_error or code in {
                    "NO_FEASIBLE_ROBOT_CANDIDATE",
                    "ROBOT_FEASIBILITY_CHECK_FAILED",
                }
                err_violation = Violation(
                    constraint_id=code,
                    constraint_name=(
                        "机器人载荷可行性校验失败"
                        if payload_feasibility_error
                        else (
                            "机器人候选可行性校验失败"
                            if feasibility_error
                            else "单机状态校验失败"
                        )
                    ),
                    message=error_dict.get("message", "机器人选择校验错误"),
                    severity="hard",
                    related_fields=(
                        ["payload", "equipment_type", "equipment_unit_id"]
                        if payload_feasibility_error
                        else (
                            [
                                "equipment_class",
                                "equipment_family",
                                "water_depth",
                                "payload",
                                "start_time",
                            ]
                            if feasibility_error
                            else ["equipment_unit_id"]
                        )
                    ),
                    check_type="validation_error",
                )
                violations.append(err_violation)

            # 状态优先级规则：
            # validation_error > blocked_hard > blocked_soft > warning > pending_runtime_validation > valid
            blocking_soft_violations = [
                v for v in violations
                if v.severity == "soft" and v.check_type != "future_task_runtime_notice"
            ]
            if error_dict is not None:
                overall_status = "validation_error"
            elif any(v.severity == "hard" for v in violations):
                overall_status = "blocked_hard"
            elif blocking_soft_violations:
                overall_status = "blocked_soft"
            elif any(v.severity == "warning" for v in violations):
                overall_status = "warning"
            elif not is_now:
                overall_status = "pending_runtime_validation"
            else:
                overall_status = "valid"

            status_ref = state_snapshot.get("status_ref") if state_snapshot else None
            state_version = state_snapshot.get("state_version") if state_snapshot else None

            fingerprint = _compute_fingerprint(
                task_version=task_version,
                status_ref=status_ref,
                state_version=state_version,
                violations=violations,
                error=error_dict,
            )

            if previous_result and previous_result.validation_fingerprint == fingerprint:
                validation_version = previous_result.validation_version
            else:
                validation_version = (previous_result.validation_version + 1) if previous_result else 1

            result = ValidationResult(
                overall_status=overall_status, purpose=purpose, checks=checks,
                validated_at=validated_at,
                task_version=task_version,
                validation_version=validation_version,
                validation_fingerprint=fingerprint,
                state_snapshot=state_snapshot,
                violations=violations,
                error=error_dict,
            )
            if require_complete and not error_dict and not any(is_telemetry_readiness(v) for v in violations):
                gaps = admission_gaps(result, task_state.get("task_type_key"), self.kb.get_constraints())
                if gaps:
                    raise ValueError("必要安全检查缺少有效输入：" + "、".join(gaps))
            return result

        except Exception as e:
            err_dict = {"code": "VALIDATOR_EXCEPTION", "message": f"校验流程内部发生未捕获异常: {e}"}
            err_v = Violation(
                constraint_id="VALIDATOR_EXCEPTION",
                constraint_name="校验服务异常",
                message=err_dict["message"],
                severity="hard",
                check_type="validation_error",
            )
            fp = _compute_fingerprint(task_version, None, None, [err_v], err_dict)
            return ValidationResult(
                overall_status="validation_error", purpose=purpose,
                validated_at=get_current_datetime().isoformat(timespec="seconds"),
                task_version=task_version,
                validation_version=1,
                validation_fingerprint=fp,
                state_snapshot=None,
                violations=[err_v],
                error=err_dict,
            )

    def validate(self, task_state: dict) -> list[Violation]:
        """全量约束检查，返回所有当前违规（兼容旧接口）"""
        res = self.validate_task(task_state, purpose="preview")
        return res.violations

    def preflight_check_candidates(
        self,
        current_task_state: dict,
        new_candidates: dict,
    ) -> list[Violation]:
        """准即时 Pre-flight 冲突预检：在候选提交前模拟合并，提前捕获硬性物理/环境约束违规。"""
        if not new_candidates:
            return []
        draft_state = copy.deepcopy(current_task_state or {})
        draft_state.update(new_candidates)
        violations = self.validate(draft_state)
        return [v for v in violations if getattr(v, "severity", "hard") == "hard"]

    def validate_for_fields(
        self,
        task_state: dict,
        changed_fields: set[str],
        purpose: str = "publish",
    ) -> list[Violation]:
        """增量模式检查"""
        canonical_selection, error_dict = self.validate_robot_selection_tuple(
            task_state
        )
        if (
            error_dict is not None
            and error_dict.get("code")
            in {
                "CLASS_NOT_ALLOWED_FOR_TASK",
                "FAMILY_CAPABILITY_MISMATCH",
            }
            and (
                task_state.get("equipment_type") is not None
                or task_state.get("equipment_unit_id") is not None
            )
        ):
            error_dict = None
        if error_dict is None:
            error_dict = self._validate_partial_robot_selection_feasibility(
                task_state,
                canonical_selection,
            )
        snapshot = None
        if error_dict is None:
            snapshot, error_dict = self._resolve_single_unit_snapshot(
                task_state,
                is_now=self._is_task_start_now(task_state),
                purpose=purpose,
            )
        if error_dict is not None:
            code = error_dict.get("code") if (error_dict and error_dict.get("code")) else "VAL_ERR"
            err_v = Violation(
                constraint_id=code,
                constraint_name="单机状态校验失败",
                message=error_dict.get("message", "单机校验错误"),
                severity="hard",
                related_fields=["equipment_unit_id"],
                check_type="validation_error",
            )
            return [err_v]
        return self._run_checks(task_state, trigger_fields=changed_fields, state_snapshot=snapshot, purpose=purpose)

    def has_hard_violations(self, violations: list[Violation]) -> bool:
        return any(v.severity == "hard" for v in violations)

    def format_violations(self, violations: list[Violation]) -> str:
        if not violations:
            return ""
        lines = []
        for v in violations:
            if v.check_type == "validation_error":
                tag = "⛔ 系统校验错误" if v.constraint_id == "VALIDATOR_EXCEPTION" else "⛔ 数据校验错误"
            else:
                tag = "⛔ 硬性违规" if v.severity == "hard" else "⚠️ 软性警告"
            lines.append(f"{tag} [{v.constraint_id}] {v.constraint_name}\n  {v.message}")
        return "\n\n".join(lines)

    # ──────────────────────────────────────────────────────────────────────────
    # 内部实现
    # ──────────────────────────────────────────────────────────────────────────

    def _resolve_single_unit_snapshot(
        self,
        task_state: dict,
        is_now: bool,
        purpose: str = "interactive",
    ) -> tuple[dict | None, dict | None]:
        unit_selector = task_state.get("equipment_unit_id")
        task_type = task_state.get("task_type_key")
        variant_selector = (
            task_state.get("equipment_type")
            or task_state.get("equipment_name")
            or task_state.get("equipment_family")
        )

        # 显式提供了 unit_id
        if unit_selector is not None and str(unit_selector).strip():
            clean_unit_id = str(unit_selector).strip()
            try:
                snapshot = None
                if hasattr(self.kb, "get_unit_state_snapshot"):
                    snapshot = self.kb.get_unit_state_snapshot(clean_unit_id)
                elif hasattr(self.kb, "state_info") and hasattr(self.kb.state_info, "get_unit_state_snapshot"):
                    snapshot = self.kb.state_info.get_unit_state_snapshot(clean_unit_id)
                
                if snapshot:
                    err = self._validate_state_snapshot_content(clean_unit_id, snapshot)
                    if err:
                        return None, err
                    return snapshot, None
                else:
                    return None, {"code": "MISSING_TELEMETRY", "message": f"未找到单机 '{clean_unit_id}' 的实时遥测状态快照。"}
            except StateSelectorError as e:
                return None, {"code": "UNIT_NOT_FOUND", "message": f"未在系统中注册匹配单机 '{clean_unit_id}': {e}"}
            except StateSnapshotValidationError as e:
                return None, {"code": "INVALID_STATE_SNAPSHOT", "message": f"单机 '{clean_unit_id}' 状态记录或结构不合法: {e}"}
            except Exception as e:
                return None, {"code": "STATE_READ_FAILED", "message": f"读取单机 '{clean_unit_id}' 状态失败: {e}"}

        # 没有 unit_id，但有 family / variant_selector
        if variant_selector and isinstance(variant_selector, str) and variant_selector.strip():
            clean_selector = variant_selector.strip()
            robot_fleet = getattr(self.kb, "robot_fleet", {}) if isinstance(getattr(self.kb, "robot_fleet", None), dict) else {}
            fleet_units = robot_fleet.get("fleet_units", []) if isinstance(robot_fleet, dict) else []
            matches = []
            if isinstance(fleet_units, list):
                for u in fleet_units:
                    if not isinstance(u, dict):
                        continue
                    u_id = u.get("unit_id")
                    u_disp = u.get("display_name", "")
                    u_var = u.get("variant_id", "")
                    u_fam = u.get("family_id", "")
                    if clean_selector in (u_id, u_disp, u_var, u_fam):
                        matches.append(u)
                    elif hasattr(self.kb, "resolve_robot_unit"):
                        resolved = self.kb.resolve_robot_unit(u_id or "", task_type, clean_selector)
                        if resolved and resolved.get("unit_id") == u_id:
                            matches.append(u)

            unique_matches = {m.get("unit_id"): m for m in matches if m.get("unit_id")}
            # A unique catalogue candidate still needs a user-selected unit.
            # Attaching its telemetry during collection produces a stale review
            # in the worksheet, which correctly has no unit to match it to.
            if unique_matches and purpose == "interactive":
                return None, None
            if len(unique_matches) > 1:
                return None, {
                    "code": "AMBIGUOUS_UNIT_SELECTOR",
                    "message": f"所选设备 '{clean_selector}' 对应多台在役单机 ({sorted(unique_matches.keys())})，必须指定确切单机编号 (equipment_unit_id)。",
                }
            elif len(unique_matches) == 1:
                single_unit_id = next(iter(unique_matches.keys()))
                try:
                    snapshot = None
                    if hasattr(self.kb, "get_unit_state_snapshot"):
                        snapshot = self.kb.get_unit_state_snapshot(single_unit_id)
                    elif hasattr(self.kb, "state_info") and hasattr(self.kb.state_info, "get_unit_state_snapshot"):
                        snapshot = self.kb.state_info.get_unit_state_snapshot(single_unit_id)
                    if snapshot:
                        err = self._validate_state_snapshot_content(single_unit_id, snapshot)
                        if err:
                            return None, err
                        return snapshot, None
                    else:
                        return None, {"code": "MISSING_TELEMETRY", "message": f"未找到单机 '{single_unit_id}' 的实时遥测状态快照。"}
                except StateSelectorError as e:
                    return None, {"code": "UNIT_NOT_FOUND", "message": f"未在系统中注册匹配单机 '{single_unit_id}': {e}"}
                except StateSnapshotValidationError as e:
                    return None, {"code": "INVALID_STATE_SNAPSHOT", "message": f"单机 '{single_unit_id}' 状态记录或结构不合法: {e}"}
                except Exception as e:
                    return None, {"code": "STATE_READ_FAILED", "message": f"读取单机 '{single_unit_id}' 状态快照失败: {e}"}
            else:
                rov_static = self.kb.get_rov(clean_selector) if hasattr(self.kb, "get_rov") else None
                if not rov_static:
                    return None, {"code": "UNIT_NOT_FOUND", "message": f"未找到匹配的选择器或型号 '{clean_selector}'。"}

        return None, None

    @staticmethod
    def _validate_state_snapshot_content(unit_id: str, snapshot: dict) -> dict | None:
        if not isinstance(snapshot, dict):
            return {"code": "INVALID_STATE_DATA", "message": f"单机 '{unit_id}' 的状态快照非字典"}
        if not snapshot.get("status_ref"):
            return {"code": "INVALID_STATE_SNAPSHOT", "message": f"单机 '{unit_id}' 状态快照缺少 status_ref 标识。"}
        if snapshot.get("state_version") is None or not isinstance(snapshot.get("state_version"), int):
            return {"code": "INVALID_STATE_SNAPSHOT", "message": f"单机 '{unit_id}' 状态快照缺少合法的 state_version 版本号。"}
        state_dict = snapshot.get("state")
        if not isinstance(state_dict, dict):
            return {"code": "INVALID_STATE_DATA", "message": f"单机 '{unit_id}' 的状态记录不存在或非字典"}
        if OBSERVATIONS not in state_dict and state_dict.get("overall_status") is None:
            return {"code": "INVALID_STATE_DATA", "message": f"单机 '{unit_id}' 缺少状态指标 (overall_status)。"}
        overall_val = state_dict.get("overall_status")
        if OBSERVATIONS not in state_dict and overall_val == "unknown":
            return {"code": "INVALID_STATE_DATA", "message": f"单机 '{unit_id}' 的 overall_status 为无法识别的值 'unknown'。"}
        timestamp_values = [
            ("state.updated_at", state_dict.get("updated_at")),
            ("state.update_timestamp", state_dict.get("update_timestamp")),
            ("state.update_at", state_dict.get("update_at")),
            ("snapshot.updated_at", snapshot.get("updated_at")),
        ]
        now_dt = get_current_datetime()
        for field_name, timestamp_value in timestamp_values:
            if timestamp_value is None:
                continue
            if not isinstance(timestamp_value, str) or not timestamp_value.strip():
                return {
                    "code": "INVALID_STATE_DATA",
                    "message": f"单机 '{unit_id}' 的 {field_name} 必须是非空 ISO 时间字符串。",
                }
            try:
                parsed_timestamp = datetime.fromisoformat(
                    timestamp_value.strip().replace("Z", "+00:00")
                )
            except ValueError:
                return {
                    "code": "INVALID_STATE_DATA",
                    "message": f"单机 '{unit_id}' 的 {field_name} 时间格式无法解析。",
                }
            if parsed_timestamp.tzinfo is None:
                parsed_timestamp = parsed_timestamp.replace(tzinfo=now_dt.tzinfo)
            else:
                parsed_timestamp = parsed_timestamp.astimezone(now_dt.tzinfo)
            if (
                parsed_timestamp - now_dt
            ).total_seconds() > TELEMETRY_MAX_FUTURE_SKEW_SECONDS:
                return {
                    "code": "INVALID_STATE_DATA",
                    "message": (
                        f"单机 '{unit_id}' 的 {field_name} 明显晚于系统时间，"
                        "请校准设备时钟并刷新遥测。"
                    ),
                }
        return None

    def _run_checks(
        self,
        task_state: dict,
        trigger_fields: set[str] | None,
        state_snapshot: dict | None,
        purpose: str = "interactive",
        checks: dict | None = None,
    ) -> list[Violation]:
        violations = []
        task_type = task_state.get("task_type_key")
        unit_selector = task_state.get("equipment_unit_id")
        variant_selector = task_state.get("equipment_type") or task_state.get("equipment_name")
        water_depth = task_state.get("water_depth")
        tree_type = task_state.get("tree_type")

        # 尝试静态信息获取 rov spec
        resolved_unit = (
            self.kb.resolve_robot_unit(
                str(unit_selector),
                task_type,
                str(variant_selector) if variant_selector else None,
            )
            if unit_selector
            else None
        )
        rov = (
            resolved_unit.get("robot")
            if resolved_unit
            else (
                self.kb.get_rov(str(variant_selector))
                if variant_selector
                else None
            )
        )

        rules = self.kb.get_constraints()
        strict = purpose in ("publish", "runtime_execution") or (purpose == "preview" and task_type)
        required = required_rules(rules, task_type) if checks is not None and strict else set()
        visible_snapshot = state_snapshot
        readiness = None
        state = state_snapshot.get("state") if state_snapshot else None
        dynamic = purpose in ("preview", "publish", "runtime_execution")
        runtime_window = purpose == "runtime_execution" or self._is_task_start_now(task_state)
        if isinstance(state, dict) and (OBSERVATIONS in state or uses_system_clock()) and dynamic and runtime_window:
            readiness = observation_problems(state, get_telemetry_clock(), observation_age_limits(rules))
            if readiness:
                # Unusable values cannot cause operational warnings or clear a hard check.
                stale_fields = set(readiness) | {alias for alias, field in FIELD_ALIASES.items() if field in readiness}
                visible_snapshot = {**state_snapshot, "state": {key: value for key, value in state.items()
                                                                if key not in stale_fields}}

        missing = missing_inputs(task_state, rov, (visible_snapshot or {}).get("state") or {})
        if readiness is None and not ((state_snapshot or {}).get("updated_at") or any(
                (state or {}).get(k) for k in ("update_timestamp", "updated_at", "update_at"))):
            missing.add("state_timestamp")
        context = None
        if task_type == "tree_valve_operation" and task_state.get("oilfield_entity_id"):
            context = OilfieldEntityLinker(self.kb.environment, rules).evaluate_context(
                entity_id=task_state["oilfield_entity_id"], coordinates=task_state.get("oilfield_coordinates") or task_state.get("start_point"),
                water_depth=water_depth)
        for c in rules:
            check = c["check_type"]

            # 若是增量模式，跳过与 changed_fields 无关的约束（但硬约束除外）
            if trigger_fields is not None:
                if c.get("severity") != "hard":
                    watched = set(_CHECK_FIELDS.get(check, []))
                    if check in _DYNAMIC_CHECKS:
                        watched.add("start_time")
                    if not watched.intersection(trigger_fields):
                        continue

            # 过滤任务类型适用范围
            applies = c["applies_to"]
            if "all" not in applies:
                if not task_type or task_type not in applies:
                    continue

            outcome = "passed"
            v = None
            if check in _DYNAMIC_CHECKS and (not dynamic or not runtime_window):
                outcome = "deferred"
            elif check in ("oilfield_reference_depth_exceeded", "oilfield_coordinate_mismatch"):
                if context is None:
                    outcome = "not_applicable"
                else:
                    issue = next((x for x in context.issues if x.constraint_id == c["id"]), None)
                    if issue:
                        v = Violation(issue.constraint_id, issue.constraint_name, issue.message,
                                      issue.severity, list(issue.related_fields), check_type=check)
            elif check == "state_timestamp" and readiness is not None:
                if readiness:
                    v = Violation(c["id"], c["name"], observation_problem_message(readiness), c["severity"],
                                  _CHECK_FIELDS[check], check_type=check, observed_value=readiness)
            else:
                v = self._check_one(c, check, task_state, rov, water_depth, tree_type,
                                    visible_snapshot, purpose=purpose)
            if v:
                violations.append(v)
                outcome = v.severity
            elif outcome == "passed" and check in missing:
                outcome = "missing"
            if checks is not None:
                checks[c["id"]] = outcome

        if required:
            absent = required.difference(checks)
            if absent:
                raise ValueError("安全检查未完成：" + "、".join(sorted(absent)))
            if not readiness and any(checks.get(k) == "missing" for k in ("C017", "C014", "C020")):
                raise ValueError("流速、浑浊度或设备状态缺失或不一致，无法完成安全检查")
        return violations

    def _is_task_start_now(self, task_state: dict, time_window_minutes: int = 60) -> bool:
        start_time_raw = task_state.get("start_time")
        if not start_time_raw or (isinstance(start_time_raw, str) and start_time_raw.strip() == ""):
            return True
        st_dt, err = self._validate_time_value(start_time_raw, "start_time")
        if err or st_dt is None:
            return True
        now = get_current_datetime().replace(microsecond=0)
        if now.tzinfo is None:
            now = now.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        else:
            now = now.astimezone(ZoneInfo("Asia/Shanghai"))
        delta_seconds = (st_dt - now).total_seconds()
        return delta_seconds <= time_window_minutes * 60

    def _check_one(
        self,
        c: dict,
        check: str,
        task_state: dict,
        rov: dict | None,
        water_depth: Any,
        tree_type: str | None,
        state_snapshot: dict | None,
        purpose: str = "interactive",
    ) -> Violation | None:
        # state.yaml 中的机器人/环境状态只代表近实时运行态。
        # 未来排期任务保留 C032 延后校验提示，真正执行窗口再做动态强校验。
        if check in _DYNAMIC_CHECKS:
            if purpose == "interactive":
                return None
            if purpose != "runtime_execution" and not self._is_task_start_now(task_state):
                return None

        rel_fields = _CHECK_FIELDS.get(check, [])
        state_dict = state_snapshot.get("state") if state_snapshot else None

        if check == "robot_category" and rov:
            task_type = task_state.get("task_type_key")
            if not self.kb.robot_matches_task(rov, task_type):
                return Violation(
                    c["id"], c["name"], c["violation_message"].strip(),
                    c["severity"], rel_fields, check_type=check
                )
        elif check == "depth_vs_rov_limit" and rov:
            if water_depth is not None:
                depth_val, depth_err = self._validate_water_depth_value(water_depth)
                if depth_err:
                    return Violation(
                        c["id"], c["name"], depth_err["message"], "hard",
                        rel_fields, check_type=check, observed_value=water_depth
                    )
                max_depth, max_depth_err = self._validate_max_depth_m_value(
                    rov.get("max_depth_m"), rov_name=str(rov.get("full_name") or rov.get("display_name") or "ROV")
                )
                if max_depth_err:
                    return Violation(
                        c["id"], c["name"], max_depth_err["message"], "hard",
                        rel_fields, check_type=check, observed_value=rov.get("max_depth_m")
                    )
                if depth_val is not None and max_depth is not None and depth_val > max_depth:
                    cls_key = str(rov.get("robot_class") or "").lower()
                    dev_kind = "AUV" if cls_key == "auv" else ("海底拖拉机" if cls_key == "seabed_tractor" else "ROV")
                    msg = c["violation_message"].replace("{rov_max_depth}", str(max_depth))
                    cname = c["name"]
                    if dev_kind != "ROV":
                        msg = msg.replace("ROV", dev_kind)
                        cname = cname.replace("ROV", dev_kind)
                    return Violation(
                        c["id"], cname, msg.strip(), c["severity"],
                        rel_fields, check_type=check, observed_value=depth_val, threshold=max_depth
                    )

        elif check == "start_time_not_in_past":
            start_time, st_err = self._validate_time_value(task_state.get("start_time"), "start_time")
            if st_err:
                return Violation(
                    c["id"], c["name"], st_err["message"], "hard",
                    rel_fields, check_type=check, observed_value=task_state.get("start_time")
                )
            if start_time is None:
                return None
            now = get_current_datetime().replace(microsecond=0)
            if now.tzinfo is None:
                now = now.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
            else:
                now = now.astimezone(ZoneInfo("Asia/Shanghai"))
            grace_deadline = now - timedelta(minutes=START_TIME_PAST_GRACE_MINUTES)
            if start_time < grace_deadline:
                msg = (
                    c["violation_message"]
                    .replace("{start_time}", start_time.strftime("%Y-%m-%d %H:%M:%S"))
                    .replace("{current_time}", now.strftime("%Y-%m-%d %H:%M:%S"))
                )
                return Violation(
                    c["id"], c["name"], msg.strip(), c["severity"],
                    rel_fields, check_type=check, observed_value=start_time.isoformat()
                )

        elif check == "end_time_after_start_time":
            raw_st = task_state.get("start_time")
            raw_et = task_state.get("end_time")
            if not raw_st or not raw_et:
                return None
            start_time, st_err = self._validate_time_value(raw_st, "start_time")
            end_time, et_err = self._validate_time_value(raw_et, "end_time")
            if st_err:
                return Violation(
                    c["id"], c["name"], st_err["message"], "hard",
                    rel_fields, check_type=check, observed_value=task_state.get("start_time")
                )
            if et_err:
                return Violation(
                    c["id"], c["name"], et_err["message"], "hard",
                    rel_fields, check_type=check, observed_value=task_state.get("end_time")
                )
            if start_time is None or end_time is None or end_time > start_time:
                return None
            msg = (
                c["violation_message"]
                .replace("{start_time}", start_time.strftime("%Y-%m-%d %H:%M:%S"))
                .replace("{end_time}", end_time.strftime("%Y-%m-%d %H:%M:%S"))
            )
            return Violation(
                c["id"], c["name"], msg.strip(), c["severity"],
                rel_fields, check_type=check, observed_value=end_time.isoformat()
            )

        elif check == "future_task_runtime_notice":
            start_time, st_err = self._validate_time_value(task_state.get("start_time"), "start_time")
            if st_err or start_time is None:
                return None
            if not self._is_task_start_now(task_state):
                msg = (
                    c["violation_message"]
                    .replace("{start_time}", start_time.strftime("%Y-%m-%d %H:%M:%S"))
                )
                return Violation(
                    c["id"], c["name"], msg.strip(), c["severity"],
                    rel_fields, check_type=check, observed_value=start_time.isoformat()
                )

        elif check == "start_end_points_distinct":
            points = []
            for field in ("start_point", "end_point"):
                raw = task_state.get(field)
                if not isinstance(raw, dict):
                    return None
                point = parse_coord_value({
                    "lat": raw.get("lat", raw.get("latitude")),
                    "lon": raw.get("lon", raw.get("longitude")),
                })
                if point is None:
                    return None
                points.append(point)
            start, end = points
            if all(abs(start[axis] - end[axis]) < 1e-5 for axis in ("lat", "lon")):
                msg = c["violation_message"].format(
                    start_point=f"({start['lat']:.6f}, {start['lon']:.6f})",
                    end_point=f"({end['lat']:.6f}, {end['lon']:.6f})",
                )
                return Violation(
                    c["id"], c["name"], msg.strip(), c["severity"], rel_fields,
                    check_type=check, observed_value={"start_point": start, "end_point": end},
                )

        elif check == "forbidden_area":
            for field_name in ["start_point", "end_point", "oilfield_coordinates", "cable_position"]:
                coords = task_state.get(field_name)
                if coords:
                    try:
                        env_info = self.kb.get_environment_info_dict(coords)
                    except Exception as e:
                        return Violation(
                            c["id"], c["name"], f"查询环境坐标数据失败: {e}", "hard",
                            rel_fields, check_type=check, observed_value=coords
                        )
                    if not isinstance(env_info, dict):
                        return Violation(
                            c["id"], c["name"], "环境坐标查询结果非字典格式", "hard",
                            rel_fields, check_type=check, observed_value=coords
                        )
                    if env_info.get("forbidden") is True:
                        return Violation(
                            c["id"], c["name"], c["violation_message"].strip(),
                            c["severity"], rel_fields, check_type=check, observed_value={field_name: coords}
                        )

        elif check == "dvl_high_risk":
            for field_name in ["start_point", "oilfield_coordinates", "cable_position"]:
                coords = task_state.get(field_name)
                if coords:
                    try:
                        env_info = self.kb.get_environment_info_dict(coords)
                    except Exception as e:
                        return Violation(
                            c["id"], c["name"], f"查询环境坐标数据失败: {e}", "hard",
                            rel_fields, check_type=check, observed_value=coords
                        )
                    if not isinstance(env_info, dict):
                        return Violation(
                            c["id"], c["name"], "环境坐标查询结果非字典格式", "hard",
                            rel_fields, check_type=check, observed_value=coords
                        )
                    if env_info.get("dvl_risk") is True:
                        return Violation(
                            c["id"], c["name"], c["violation_message"].strip(),
                            c["severity"], rel_fields, check_type=check
                        )

        elif check == "seabed_compatibility" and rov:
            for field_name in ["start_point", "oilfield_coordinates"]:
                coords = task_state.get(field_name)
                if coords:
                    try:
                        env_info = self.kb.get_environment_info_dict(coords)
                    except Exception as e:
                        return Violation(
                            c["id"], c["name"], f"查询底质环境数据失败: {e}", "hard",
                            rel_fields, check_type=check, observed_value=coords
                        )
                    if not isinstance(env_info, dict):
                        return Violation(
                            c["id"], c["name"], "环境坐标查询结果非字典格式", "hard",
                            rel_fields, check_type=check, observed_value=coords
                        )
                    seabed = env_info.get("seabed_type")
                    if seabed and seabed != "unknown":
                        supported_raw = rov.get("supported_seabed")
                        if not supported_raw:
                            continue
                        supported = [supported_raw] if isinstance(supported_raw, str) else supported_raw
                        if seabed not in supported:
                            rov_name = rov.get("full_name", str(rov))
                            msg = c["violation_message"].replace("{current_rov}", rov_name)
                            msg = msg.replace("{current_seabed}", str(seabed))
                            return Violation(
                                c["id"], c["name"], msg.strip(), c["severity"],
                                rel_fields, check_type=check, observed_value=seabed
                            )

        # ────────────── 动态遥测状态检查 (依赖 state_snapshot) ──────────────
        elif check == "mothership_support":
            if state_dict and isinstance(state_dict, dict):
                support_cap = state_dict.get("mothership_support")
                if support_cap == "weak":
                    return Violation(
                        c["id"], c["name"], c["violation_message"].strip(),
                        c["severity"], rel_fields,
                        check_type=check, observed_value=support_cap
                    )

        elif check == "obstacle_dense":
            if state_dict and isinstance(state_dict, dict):
                dense = state_dict.get("obstacle_density")
                if dense == "high":
                    return Violation(
                        c["id"], c["name"], c["violation_message"].strip(),
                        c["severity"], rel_fields,
                        check_type=check, observed_value=dense
                    )

        elif check == "turbidity":
            if state_dict and isinstance(state_dict, dict):
                turb_w = state_dict.get("water_turbidity")
                turb_c = state_dict.get("turbidity")
                turb = turb_c if (turb_c is not None and turb_w is not None and turb_c != turb_w) else (turb_w if turb_w is not None else turb_c)
                if turb is not None:
                    thresholds = c["thresholds"]
                    if _matches_numeric_thresholds(turb, thresholds):
                        msg = c["violation_message"].replace("{turbidity}", str(turb))
                        return Violation(
                            c["id"], c["name"], msg.strip(), c["severity"],
                            rel_fields, check_type=check, observed_value=turb,
                            threshold=_display_threshold(thresholds),
                        )

        elif check == "current_velocity":
            if state_dict and isinstance(state_dict, dict):
                vel_w = state_dict.get("water_current_velocity")
                vel_c = state_dict.get("current_velocity")
                vel = vel_c if (vel_c is not None and vel_w is not None and vel_c != vel_w) else (vel_w if vel_w is not None else vel_c)
                if vel is not None:
                    thresholds = c["thresholds"]
                    if _matches_numeric_thresholds(vel, thresholds):
                        msg = c["violation_message"].replace("{current_velocity}", f"{vel:.2f}")
                        return Violation(
                            c["id"], c["name"], msg.strip(), c["severity"],
                            rel_fields, check_type=check, observed_value=vel,
                            threshold=_display_threshold(thresholds),
                        )

        elif check == "state_confidence":
            if state_dict and isinstance(state_dict, dict):
                confidence = state_dict.get("confidence")
                thresholds = c["thresholds"]
                if confidence is not None and _matches_numeric_thresholds(confidence, thresholds):
                    msg = c["violation_message"].replace("{confidence}", str(confidence))
                    return Violation(
                        c["id"], c["name"], msg.strip(), c["severity"],
                        rel_fields, check_type=check, observed_value=confidence,
                        threshold=_display_threshold(thresholds),
                    )

        elif check == "state_timestamp":
            if state_dict and isinstance(state_dict, dict):
                timestamp_str = (
                    state_dict.get("update_timestamp")
                    or state_dict.get("updated_at")
                    or state_dict.get("update_at")
                    or (state_snapshot.get("updated_at") if state_snapshot else None)
                )
                if timestamp_str is not None:
                    try:
                        if isinstance(timestamp_str, str):
                            clean_ts = timestamp_str.replace("Z", "+00:00")
                            dt = datetime.fromisoformat(clean_ts)
                        elif isinstance(timestamp_str, (int, float)):
                            dt = datetime.fromtimestamp(timestamp_str, tz=ZoneInfo("Asia/Shanghai"))
                        else:
                            return None

                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
                        else:
                            dt = dt.astimezone(ZoneInfo("Asia/Shanghai"))

                        now_sim = get_current_datetime()
                        dt_ts = dt.timestamp()
                        now_ts = now_sim.timestamp()
                        max_age_seconds = c["thresholds"]["max_age_seconds"]
                        if (now_ts - dt_ts) > max_age_seconds:
                            msg = c["violation_message"].replace("{update_timestamp}", str(timestamp_str))
                            return Violation(
                                c["id"], c["name"], msg.strip(), c["severity"],
                                rel_fields, check_type=check, observed_value=timestamp_str,
                                threshold=max_age_seconds,
                            )
                    except (TypeError, ValueError, OverflowError) as exc:
                        return Violation(
                            c["id"], c["name"],
                            f"环境信息更新时间格式非法，无法完成时效校验: {exc}",
                            "hard", rel_fields, check_type=check,
                            observed_value=timestamp_str,
                        )

        elif check == "robot_overall_status":
            if state_dict and isinstance(state_dict, dict):
                overall = state_dict.get("overall_status")
                is_online = state_dict.get("is_online")
                is_busy = state_dict.get("is_busy")
                conn_status = state_dict.get("connection_status")
                task_status = state_dict.get("task_status")

                is_offline = (
                    overall in ("offline", "disconnected")
                    or conn_status in ("offline", "disconnected")
                    or is_online is False
                    or (isinstance(is_online, str) and is_online.strip().lower() in ("false", "0"))
                )
                is_busy_status = (
                    overall in ("busy", "working", "operating", "executing", "unavailable", "maintenance", "fault")
                    or task_status in ("busy", "working", "operating", "executing")
                    or is_busy is True
                    or (isinstance(is_busy, str) and is_busy.strip().lower() in ("true", "1"))
                )

                if is_offline or is_busy_status or (overall and overall not in ("available", "idle", "ready")):
                    unit_disp = state_snapshot.get("unit_id") if state_snapshot else str(rov.get("full_name") if rov else "")
                    msg = c["violation_message"].replace("{equipment_name}", unit_disp)
                    if is_offline:
                        msg = f"无法发布任务：机器人 {unit_disp} 当前处于离线状态。"
                    elif overall in ("maintenance", "fault") or task_status in ("maintenance", "fault"):
                        msg = f"无法发布任务：机器人 {unit_disp} 当前处于故障/维护状态。"
                    elif is_busy_status:
                        msg = f"无法发布任务：机器人 {unit_disp} 当前处于忙碌状态。"
                    return Violation(
                        c["id"], c["name"], msg.strip(), c["severity"],
                        rel_fields, check_type=check, observed_value=overall or ("offline" if is_offline else ("fault" if overall in ("maintenance", "fault") else "busy"))
                    )

        elif check == "robot_survival_status":
            if state_dict and isinstance(state_dict, dict):
                survival = state_dict.get("survival_status")
                if survival == "abnormal":
                    unit_disp = state_snapshot.get("unit_id") if state_snapshot else str(rov.get("full_name") if rov else "")
                    msg = c["violation_message"].replace("{equipment_name}", unit_disp)
                    return Violation(
                        c["id"], c["name"], msg.strip(), c["severity"],
                        rel_fields, check_type=check, observed_value=survival
                    )

        elif check == "robot_thruster_status":
            if state_dict and isinstance(state_dict, dict):
                thruster = state_dict.get("thruster_status")
                if thruster == "abnormal":
                    unit_disp = state_snapshot.get("unit_id") if state_snapshot else str(rov.get("full_name") if rov else "")
                    msg = c["violation_message"].replace("{equipment_name}", unit_disp)
                    return Violation(
                        c["id"], c["name"], msg.strip(), c["severity"],
                        rel_fields, check_type=check, observed_value=thruster
                    )

        elif check == "robot_depth_keeping_status":
            if state_dict and isinstance(state_dict, dict):
                depth_keep = state_dict.get("depth_keeping_status")
                if depth_keep == "abnormal":
                    unit_disp = state_snapshot.get("unit_id") if state_snapshot else str(rov.get("full_name") if rov else "")
                    msg = c["violation_message"].replace("{equipment_name}", unit_disp)
                    return Violation(
                        c["id"], c["name"], msg.strip(), c["severity"],
                        rel_fields, check_type=check, observed_value=depth_keep
                    )

        elif check == "robot_sonar_status":
            if state_dict and isinstance(state_dict, dict):
                sonar = state_dict.get("sonar_status")
                if sonar == "abnormal":
                    unit_disp = state_snapshot.get("unit_id") if state_snapshot else str(rov.get("full_name") if rov else "")
                    msg = c["violation_message"].replace("{equipment_name}", unit_disp)
                    return Violation(
                        c["id"], c["name"], msg.strip(), c["severity"],
                        rel_fields, check_type=check, observed_value=sonar
                    )

        elif check == "robot_vision_status":
            if state_dict and isinstance(state_dict, dict):
                vision = state_dict.get("vision_status")
                if vision == "abnormal":
                    unit_disp = state_snapshot.get("unit_id") if state_snapshot else str(rov.get("full_name") if rov else "")
                    msg = c["violation_message"].replace("{equipment_name}", unit_disp)
                    return Violation(
                        c["id"], c["name"], msg.strip(), c["severity"],
                        rel_fields, check_type=check, observed_value=vision
                    )

        elif check == "robot_manipulator_status":
            if state_dict and isinstance(state_dict, dict):
                arm = state_dict.get("arm_status")
                end_effector = state_dict.get("end_effector_status")
                if arm == "abnormal" or end_effector == "abnormal":
                    unit_disp = state_snapshot.get("unit_id") if state_snapshot else str(rov.get("full_name") if rov else "")
                    msg = c["violation_message"].replace("{equipment_name}", unit_disp)
                    return Violation(
                        c["id"], c["name"], msg.strip(), c["severity"],
                        rel_fields, check_type=check, observed_value={"arm": arm, "end_effector": end_effector}
                    )

        elif check == "robot_communication_status":
            if state_dict and isinstance(state_dict, dict):
                is_auv = rov.get("robot_class") == "auv" if rov else False
                details = []
                if is_auv:
                    acoustic = state_dict.get("acoustic_comms_status")
                    if acoustic == "abnormal":
                        details.append("水声无线通信异常")
                else:
                    tether = state_dict.get("tether_connection_status")
                    if tether in ("abnormal", "weak"):
                        details.append("与母船连接异常")

                if details:
                    detail_str = "、".join(details)
                    unit_disp = state_snapshot.get("unit_id") if state_snapshot else str(rov.get("full_name") if rov else "")
                    msg = c["violation_message"].replace("{equipment_name}", unit_disp)
                    msg = msg.replace("{detail}", detail_str)
                    return Violation(
                        c["id"], c["name"], msg.strip(), c["severity"],
                        rel_fields, check_type=check, observed_value=details
                    )

        return None

    def _parse_task_datetime(self, value: Any) -> datetime | None:
        dt, err = self._validate_time_value(value, "time")
        if err:
            return None
        return dt
