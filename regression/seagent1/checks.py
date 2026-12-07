"""Assertions for the normalized admission and chat contracts."""

FIELD_LABELS = {
    "start_time": ("开始时间",), "end_time": ("结束时间",), "water_depth": ("水深",),
    "oilfield_name": ("油田名称", "油田"), "oilfield_coordinates": ("经纬度", "坐标"),
    "wellhead_id": ("井口",), "payload": ("载荷", "携带工具", "工具"),
    "equipment_class": ("机器人类别", "设备类别"), "equipment_family": ("机器人系列", "设备系列"),
    "equipment_type": ("型号",), "equipment_unit_id": ("机器人编号", "设备编号"),
    "cable_type": ("管缆类型",),
    "start_point": ("起始点", "起点"), "end_point": ("结束点", "终点"),
}


def admission_failures(expected, actual):
    return [f"{key} expected {target!r}, got {actual.get(key)!r}"
            for key, target in expected.items() if actual.get(key) != target]


def response_failures(expected, actual):
    values = ("http", "phase", "task_type", "dialogue_mode", "emergency", "done",
              "hard", "soft", "file_count", "intent_valid", "intent_depths", "same_intents", "same_collected")
    failures = admission_failures({k: v for k, v in expected.items() if k in values}, actual)
    for section in ("collected", "missing", "labels"):
        if "support_vessel" in actual.get(section, ()):
            failures.append(f"retired support_vessel appeared in {section}")
    if actual.get("archived_vessel_id"):
        failures.append("archived work order contains a support vessel ID")
    for key, value in expected.get("collected", {}).items():
        got = actual["collected"].get(key)
        if got != value:
            failures.append(f"collected.{key} expected {value!r}, got {got!r}")
    for key, value in expected.get("collected_unordered", {}).items():
        got = actual["collected"].get(key)
        if not isinstance(got, list) or sorted(got, key=str) != sorted(value, key=str):
            failures.append(f"collected.{key} expected {value!r} in any order, got {got!r}")
    missing = set(actual["missing"])
    for key in expected.get("missing_includes", []):
        if key not in missing:
            failures.append(f"missing did not include {key}")
    for key in expected.get("missing_excludes", []):
        if key in missing:
            failures.append(f"missing still contains {key}")
    if expected.get("all_missing_listed"):
        if not missing:
            failures.append("fixture requires missing fields in the reply")
        for key in sorted(missing):
            labels = FIELD_LABELS.get(key, (actual["labels"].get(key, key),))
            if not any(label in actual["reply"] for label in labels):
                failures.append(f"reply did not list missing {key}")
    for alternatives in expected.get("reply_contains", []):
        if not any(word in actual["reply"] for word in alternatives):
            failures.append(f"reply did not contain any of {alternatives!r}")
    for word in expected.get("reply_forbids", []):
        if word.casefold() in actual["reply"].casefold():
            failures.append(f"reply contains forbidden marker {word!r}")
    return failures


def validate_expectations(cases):
    admission_keys = {"status", "hard", "soft"}
    chat_keys = {
        "http", "phase", "task_type", "dialogue_mode", "emergency", "done",
        "hard", "soft", "file_count", "intent_valid", "intent_depths", "same_intents", "same_collected", "collected",
        "collected_unordered",
        "missing_includes", "missing_excludes", "all_missing_listed",
        "reply_contains", "reply_forbids",
    }
    for case in cases:
        for step in case["steps"]:
            expected = step["expect"]
            if case["layer"] == "admission":
                if set(expected) != admission_keys:
                    raise ValueError(f"{case['id']} requires exactly status, hard and soft assertions")
            elif "http" not in expected or set(expected) - chat_keys:
                raise ValueError(f"{case['id']} has unknown assertions or is missing the HTTP assertion")
            for key, value in expected.get("collected_unordered", {}).items():
                if not isinstance(value, list) or key in expected.get("collected", {}):
                    raise ValueError(f"{case['id']} requires a single list expectation for {key}")
