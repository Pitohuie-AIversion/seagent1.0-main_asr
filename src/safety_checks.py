"""Safety checks required independently of the list loaded from YAML.

A check may be deferred for a scheduled task but must still exist. Limits and
messages remain configuration, the identity and minimum severity are policy.
"""
from math import isfinite

from .coord_parser import parse_coord_value

# id suffix -> check type. The task-specific scopes are checked below.
REQUIRED = {
    1: "robot_category", 2: "robot_category", 4: "depth_vs_rov_limit",
    8: "forbidden_area", 9: "seabed_compatibility", 10: "dvl_high_risk",
    11: "obstacle_dense", 12: "mothership_support", 13: "turbidity", 14: "turbidity",
    15: "current_velocity", 16: "current_velocity", 17: "current_velocity",
    18: "state_confidence", 19: "state_timestamp", 20: "robot_overall_status",
    21: "robot_survival_status", 22: "robot_thruster_status", 23: "robot_depth_keeping_status",
    24: "robot_sonar_status", 25: "robot_vision_status", 26: "robot_manipulator_status",
    27: "robot_communication_status", 28: "oilfield_coordinate_mismatch",
    29: "oilfield_reference_depth_exceeded", 30: "start_time_not_in_past",
    31: "end_time_after_start_time", 32: "future_task_runtime_notice", 33: "start_end_points_distinct",
}
HARD = {1, 2, 4, 8, 9, 17, 20, 29, 31, 33}
SCOPES = {1: "pipeline_inspection", 33: "pipeline_inspection", 2: "tree_valve_operation",
          28: "tree_valve_operation", 29: "tree_valve_operation"}


def required_rules(rules, task_type):
    indexed = {rule["id"]: rule for rule in rules}
    if len(indexed) != len(rules):
        raise ValueError("安全规则编号重复")
    required = set()
    for number, check in REQUIRED.items():
        if number in SCOPES and SCOPES[number] != task_type:
            continue
        key = f"C{number:03}"
        rule = indexed.get(key)
        if (not rule or rule.get("check_type") != check
                or not {"all", task_type}.intersection(rule["applies_to"])
                or rule.get("severity") not in ({"hard"} if number in HARD else {"hard", "soft"})):
            raise ValueError(f"必要安全规则 {key} 缺失、适用范围或级别异常，请检查配置")
        required.add(key)
    return required


def missing_inputs(task, rov, state):
    """Account for checks that would otherwise silently return no violation."""
    missing = set()
    if not rov:
        missing.update(("robot_category", "depth_vs_rov_limit", "seabed_compatibility"))
    if task.get("water_depth") is None:
        missing.update(("depth_vs_rov_limit", "oilfield_reference_depth_exceeded"))
    if not task.get("start_time"):
        missing.update(("start_time_not_in_past", "end_time_after_start_time", "future_task_runtime_notice"))
    if not task.get("end_time"):
        missing.add("end_time_after_start_time")
    tree = task.get("task_type_key") == "tree_valve_operation"
    fields = ("oilfield_coordinates",) if tree else ("start_point", "end_point")
    for i, field in enumerate(fields):
        point = task.get(field)
        if not isinstance(point, dict) or not parse_coord_value({
            "lat": point.get("lat", point.get("latitude")), "lon": point.get("lon", point.get("longitude")),
        }):
            missing.update(("forbidden_area", "start_end_points_distinct", "oilfield_coordinate_mismatch"))
            if not i:
                missing.update(("seabed_compatibility", "dvl_high_risk"))
    for key, alias, check in (("water_current_velocity", "current_velocity", "current_velocity"),
                              ("water_turbidity", "turbidity", "turbidity")):
        values = [state[k] for k in (key, alias) if k in state]
        if (not values or any(type(v) not in (int, float) or not isfinite(v) or v < 0 for v in values)
                or len(set(values)) != 1):
            missing.add(check)
    if not state.get("overall_status") or state["overall_status"] == "unknown":
        missing.add("robot_overall_status")
    return missing


def admission_gaps(result, task_type, rules):
    """A partial validation result must never authorize publication or execution."""
    required = required_rules(rules, task_type)
    scheduled = any(v.constraint_id == "C032" and v.check_type == "future_task_runtime_notice"
                    for v in result.violations) and result.purpose == "publish"
    incomplete = set()
    for key in required:
        outcome = result.checks.get(key)
        if outcome in ("passed", "soft", "hard", "warning"):
            continue
        if outcome == "deferred" and scheduled and 11 <= int(key[1:]) <= 27:
            continue
        if outcome == "not_applicable" and key in ("C028", "C029"):
            continue  # no linked oilfield entity
        incomplete.add(key)
    return sorted(incomplete)


def verify_immediate_checks(validation, task_type, rules):
    """Reconcile the immutable publish record before an immediate send."""
    task_type = "tree_valve_operation" if task_type == "valve_operation" else task_type
    if task_type not in {"pipeline_inspection", "pipeline_burial", "tree_valve_operation"}:
        raise ValueError("未知的任务类型")
    if (validation.get("purpose") != "publish" or validation.get("error")
            or validation.get("overall_status") not in {"valid", "warning", "blocked_soft"}):
        raise ValueError("无有效发布记录")
    checks = validation.get("checks")
    if not isinstance(checks, dict):
        raise ValueError("缺少逐项校验记录")
    required = required_rules(rules, task_type)
    evidence = {v["constraint_id"]: v["severity"] for v in validation.get("violations", [])}
    acknowledged = {ack["constraint_id"] for ack in validation.get("acknowledged_constraints", [])
                    if all(validation.get(k) is not None and validation[k] == ack.get(k) for k in
                           ("task_version", "validation_version", "validation_fingerprint", "status_ref", "state_version"))}
    for key in required | checks.keys() | evidence.keys():
        outcome = checks.get(key)
        if outcome == "passed" and key not in evidence:
            continue
        if outcome == "not_applicable" and key in ("C028", "C029") and key not in evidence:
            continue
        if (outcome == "soft" and evidence.get(key) == "soft" and key in acknowledged
                and key not in {"C019", "C032"} and not any(
                    r["id"] == key and r["severity"] == "hard" for r in rules)):
            continue
        raise ValueError(f"{key} 未通过或缺少有效确认")
