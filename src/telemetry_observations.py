"""Per-field observation evidence for the persisted single-unit snapshot."""

import copy
import math
from datetime import datetime, timezone


OBSERVATIONS = "_observations"
DEFAULT_MAX_AGE_SECONDS = 30 * 60
ENVIRONMENT_FIELDS = frozenset({
    "water_current_velocity", "water_turbidity", "confidence", "obstacle_density", "mothership_support",
})
DEVICE_FIELDS = frozenset({
    "overall_status", "is_online", "is_busy", "connection_status", "task_status", "survival_status",
    "thruster_status", "depth_keeping_status", "sonar_status", "vision_status", "arm_status",
    "end_effector_status", "acoustic_comms_status", "tether_connection_status",
})
FIELD_ALIASES = {"current_velocity": "water_current_velocity", "turbidity": "water_turbidity", "status": "overall_status"}
GROUP_FIELDS = {"environment": ENVIRONMENT_FIELDS, "device": DEVICE_FIELDS}
REQUIRED_FIELDS = {"environment": {"water_current_velocity", "water_turbidity"}, "device": {"overall_status"}}
NUMERIC_FIELDS = {"water_current_velocity", "water_turbidity", "confidence"}
BOOLEAN_FIELDS = {"is_online", "is_busy"}


def equivalent_resample(previous, current):
    """Only the sampling times and counters may change for the same registered unit."""
    if not previous or not current or not all(
        previous.get(key) and previous[key] == current.get(key) for key in ("unit_id", "status_ref")
    ):
        return False
    for snapshot in (previous, current):
        if not isinstance(snapshot.get("state"), dict) or type(snapshot.get("state_version")) is not int:
            return False
    if current["state_version"] <= previous["state_version"]:
        return False

    def readings(snapshot):
        state = copy.deepcopy(snapshot["state"])
        for key in ("version", "updated_at", "update_timestamp", "update_at"):
            state.pop(key, None)
        observations = state.get(OBSERVATIONS)
        if not isinstance(observations, dict) or not observations:
            return None
        for metadata in observations.values():
            if not isinstance(metadata, dict):
                return None
            metadata.pop("observed_at", None)
            metadata.pop("received_at", None)
        return state

    before = readings(previous)
    return before is not None and before == readings(current)


def parse_timestamp(value):
    if not isinstance(value, str):
        raise ValueError("observation timestamp must be an ISO 8601 string with timezone")
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("observation timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def merge_observation(state, params, observation, now):
    """Merge only sampled fields. An identical retry does not advance any clock."""
    if not isinstance(observation, dict):
        raise ValueError("observation must be an object")
    group = observation.get("group")
    if not isinstance(group, str) or group not in GROUP_FIELDS:
        raise ValueError("observation.group must be environment or device")
    source = observation.get("source")
    if not isinstance(source, str) or not source.strip() or len(source) > 128:
        raise ValueError("observation.source must name the collector")
    quality = observation.get("quality", "good")
    if quality not in ("good", "unknown", "bad"):
        raise ValueError("observation.quality must be good, unknown or bad")
    observed_at = parse_timestamp(observation.get("observed_at"))
    if observed_at > now:
        raise ValueError("observation timestamp is later than receipt")
    location = observation.get("location")
    if location is not None:
        if group != "environment":
            raise ValueError("observation.location is only valid for environment observations")
        location = _validate_location(location)

    result = copy.deepcopy(state)
    evidence = result.setdefault(OBSERVATIONS, {})
    metadata = {"observed_at": observed_at.isoformat(), "received_at": now.isoformat(),
                "source": source.strip(), "quality": quality}
    if location is not None:
        metadata["location"] = location
    changed = False
    seen = set()
    for name, value in params.items():
        field = FIELD_ALIASES.get(name, name)
        if field not in GROUP_FIELDS[group] or field in seen:
            raise ValueError(f"unexpected or repeated {group} field: {field}")
        seen.add(field)
        if value is not None:
            _validate_value(field, value)
        earlier = evidence.get(field)
        if earlier:
            previous_at = parse_timestamp(earlier["observed_at"])
            if observed_at < previous_at:
                raise ValueError(f"older observation for {field}")
            if observed_at == previous_at:
                if value != result.get(field) or any(metadata.get(key) != earlier.get(key)
                                                     for key in ("source", "quality", "location")):
                    raise ValueError(f"conflicting observation for {field} at the same time")
                continue
        # Legacy aliases are regenerated by the YAML normalizer.
        for alias, canonical in FIELD_ALIASES.items():
            if canonical == field:
                result.pop(alias, None)
        result[field] = value
        evidence[field] = metadata.copy()
        changed = True
    return result if changed else None


def _validate_location(location):
    bounds = {"latitude": (-90, 90), "longitude": (-180, 180), "depth_m": (0, math.inf)}
    if not isinstance(location, dict) or location.keys() != bounds.keys():
        raise ValueError("location must contain latitude, longitude and depth_m")
    for key, (lower, upper) in bounds.items():
        value = location[key]
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not lower <= value <= upper or not math.isfinite(value)):
            raise ValueError(f"invalid environment observation location: {key}")
    return dict(location)


def _validate_value(field, value):
    if field in NUMERIC_FIELDS:
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not (0 <= value <= 1 if field == "confidence" else 0 <= value < math.inf)):
            raise ValueError(f"invalid numeric observation for {field}")
    elif field in BOOLEAN_FIELDS:
        if not isinstance(value, bool):
            raise ValueError(f"{field} must be boolean")
    elif not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")


def observation_age_limits(constraints):
    thresholds = next((rule.get("thresholds", {}) for rule in constraints if rule["id"] == "C019"), {})
    return {
        "environment": thresholds.get("max_age_seconds", DEFAULT_MAX_AGE_SECONDS),
        "device": thresholds.get("device_max_age_seconds", DEFAULT_MAX_AGE_SECONDS),
    }


def observation_problems(state, now, limits):
    """Report missing, unusable or expired evidence for fields consumed by admission."""
    observations = state.get(OBSERVATIONS)
    observations = observations if isinstance(observations, dict) else {}
    problems = {}
    for group, max_age in limits.items():
        fields = REQUIRED_FIELDS[group] | GROUP_FIELDS[group].intersection(state.keys() | observations.keys())
        for field in sorted(fields):
            evidence = observations.get(field)
            if (not isinstance(evidence, dict) or not evidence.get("source")
                    or evidence.get("quality") != "good" or state.get(field) in (None, "unknown")):
                problems[field] = "缺少有效观测"
                continue
            try:
                observed = parse_timestamp(evidence.get("observed_at"))
                received = parse_timestamp(evidence.get("received_at"))
                _validate_value(field, state[field])
                if not observed <= received <= now:
                    raise ValueError("invalid observation chronology")
            except ValueError:
                problems[field] = "观测无效"
                continue
            if (now - observed).total_seconds() > max_age:
                problems[field] = "已过期"
    return problems


def observation_problem_message(problems):
    fields = "、".join(f"{field}（{reason}）" for field, reason in problems.items())
    return f"状态信息已过期或缺少有效观测：{fields}。请刷新状态后重新确认。"


def live_observation_evidence(state, now, limits, targets, project_location):
    """Evaluate the same sampled fields and spatial envelope for review and send."""
    problems = observation_problems(state, now, {
        "device": limits.device_max_age_seconds,
        "environment": limits.environment_max_age_seconds,
    })
    samples = state.get(OBSERVATIONS)
    samples = samples if isinstance(samples, dict) else {}
    for field, expected, message in (("is_online", True, "设备未确认在线"), ("is_busy", False, "设备未确认空闲")):
        if field not in samples or state.get(field) is not expected:
            problems.setdefault(field, message)
    for field in ENVIRONMENT_FIELDS.intersection(samples):
        if field in problems:
            continue
        try:
            position = project_location(_validate_location(samples[field].get("location")))
        except ValueError:
            problems[field] = "缺少有效的现场经纬度和深度"
            continue
        if any(math.hypot(x - position[0], y - position[1]) > limits.environment_radius_m
               or abs(z - position[2]) > limits.environment_depth_tolerance_m for x, y, z in targets):
            problems[field] = "观测范围未覆盖工单的作业区域或深度"
    if problems:
        return problems, {}
    return {}, {field: {"value": state[field], **metadata}
                for field, metadata in samples.items() if field in ENVIRONMENT_FIELDS | DEVICE_FIELDS}
