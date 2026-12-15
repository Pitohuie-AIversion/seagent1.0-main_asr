"""Validate the rules consumed by the validator and oilfield linker."""

import math
import re


# check_type → 该约束关注的字段集合
_EQUIPMENT_FIELDS = ["equipment_unit_id", "equipment_family", "equipment_type", "equipment_name"]

CHECK_FIELDS: dict[str, list[str]] = {
    "robot_category":              _EQUIPMENT_FIELDS,
    "depth_vs_rov_limit":          [*_EQUIPMENT_FIELDS, "water_depth"],
    "forbidden_area":              ["start_point", "end_point", "oilfield_coordinates", "cable_position"],
    "start_end_points_distinct":   ["start_point", "end_point"],
    "dvl_high_risk":               ["start_point", "oilfield_coordinates", "cable_position"],
    "seabed_compatibility":        [*_EQUIPMENT_FIELDS, "start_point", "oilfield_coordinates"],
    "obstacle_dense":              [*_EQUIPMENT_FIELDS, "start_time"],
    "mothership_support":          [*_EQUIPMENT_FIELDS, "start_time"],
    "turbidity":                   [*_EQUIPMENT_FIELDS, "start_time"],
    "current_velocity":            [*_EQUIPMENT_FIELDS, "start_time"],
    "state_confidence":            [*_EQUIPMENT_FIELDS, "start_time"],
    "state_timestamp":             [*_EQUIPMENT_FIELDS, "start_time"],
    "robot_overall_status":        [*_EQUIPMENT_FIELDS, "start_time"],
    "robot_survival_status":       [*_EQUIPMENT_FIELDS, "start_time"],
    "robot_thruster_status":       [*_EQUIPMENT_FIELDS, "start_time"],
    "robot_depth_keeping_status":  [*_EQUIPMENT_FIELDS, "start_time"],
    "robot_sonar_status":          [*_EQUIPMENT_FIELDS, "start_time"],
    "robot_vision_status":         [*_EQUIPMENT_FIELDS, "start_time"],
    "robot_manipulator_status":    [*_EQUIPMENT_FIELDS, "start_time"],
    "robot_communication_status":  [*_EQUIPMENT_FIELDS, "start_time"],
    "start_time_not_in_past":      ["start_time"],
    "end_time_after_start_time":   ["start_time", "end_time"],
    "future_task_runtime_notice":  ["start_time"],
}

_OILFIELD_CHECKS = {
    "oilfield_coordinate_mismatch": "C028",
    "oilfield_reference_depth_exceeded": "C029",
}
_NUMERIC_CHECKS = {"turbidity", "current_velocity", "state_confidence"}
_NUMERIC_BOUNDS = {"min_exclusive", "min_inclusive", "max_exclusive", "max_inclusive"}
_AGE_BOUNDS = {"max_age_seconds", "device_max_age_seconds"}


def _validate_thresholds(rule, check):
    bounds = rule.get("thresholds", {})
    if not isinstance(bounds, dict):
        raise ValueError("thresholds must be a mapping")
    names = _NUMERIC_BOUNDS if check in _NUMERIC_CHECKS else _AGE_BOUNDS if check == "state_timestamp" else set()
    for name, value in bounds.items():
        if name not in names:
            raise ValueError(f"thresholds.{name} is not supported by {check}")
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or (check == "state_timestamp" and value <= 0)):
            raise ValueError(f"thresholds.{name} must be a finite {'positive ' if check == 'state_timestamp' else ''}number")
    if check in _NUMERIC_CHECKS:
        if not bounds:
            raise ValueError(f"thresholds required for {check}")
        lower = [name for name in bounds if name.startswith("min_")]
        upper = [name for name in bounds if name.startswith("max_")]
        if len(lower) > 1 or len(upper) > 1:
            raise ValueError("thresholds may specify only one lower and one upper bound")
        if lower and upper:
            low, high = lower[0], upper[0]
            if bounds[low] > bounds[high] or (bounds[low] == bounds[high] and "exclusive" in low + high):
                raise ValueError("thresholds define an empty range")


def validate_constraints(config, templates):
    if not isinstance(config, dict) or not isinstance(config.get("constraints"), list) or not config["constraints"]:
        raise ValueError("constraints.yaml: constraints must be a non-empty list")
    seen = set()
    for index, rule in enumerate(config["constraints"], 1):
        if not isinstance(rule, dict):
            raise ValueError(f"constraints.yaml rule #{index}: expected a mapping")
        ident = rule.get("id")
        try:
            if not isinstance(ident, str) or re.fullmatch(r"C[0-9]{3,}[A-Z]*", ident) is None:
                raise ValueError("invalid rule id")
            if ident in seen:
                raise ValueError("duplicate rule id")
            for field in ("name", "violation_message"):
                if not isinstance(rule.get(field), str) or not rule[field].strip():
                    raise ValueError(f"{field} must be a non-empty string")
            if rule.get("severity") not in ("hard", "soft", "warning"):
                raise ValueError("invalid severity")
            applies = rule.get("applies_to")
            if (not isinstance(applies, list) or not applies
                    or any(not isinstance(name, str) or name not in templates and name != "all" for name in applies)):
                raise ValueError("applies_to must contain registered task types or all")
            check = rule.get("check_type")
            if not isinstance(check, str) or (check not in CHECK_FIELDS and check not in _OILFIELD_CHECKS):
                raise ValueError(f"unknown check_type {check!r}")
            if (check == "state_timestamp") != (ident == "C019"):
                raise ValueError("check_type state_timestamp must be used with C019")
            if (check in _OILFIELD_CHECKS or ident in _OILFIELD_CHECKS.values()) and _OILFIELD_CHECKS.get(check) != ident:
                raise ValueError(f"check_type {check!r} does not match the oilfield rule id")
            _validate_thresholds(rule, check)
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"constraints.yaml rule #{index} ({ident!r}): {exc}") from exc
        seen.add(ident)
    return config["constraints"]
