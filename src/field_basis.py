"""Provenance for verified worksheet values, captured at the draft write boundary."""
from .task_time import task_instant

END = "end_time"
POINT = "oilfield_coordinates"
HIERARCHY = ("equipment_class", "equipment_family", "equipment_type")


def current(records, state):
    if not isinstance(records, dict):
        return {}
    return {key: item for key, item in records.items()
            if key in (END, POINT, *HIERARCHY) and isinstance(item, dict)
            and item.get("value") is not None and item["value"] == state.get(key)
            and isinstance(item.get("inputs"), dict)
            and all(state.get(k) == v for k, v in item["inputs"].items())
            and all(isinstance(item.get(k), str) for k in ("kind", "zh", "en"))}


def protects_end(records, state, timing):
    prior = current(records, state).get(END, {})
    return prior.get("kind") == "explicit_end" and timing and any(
        c["canonical_key"] == END and c["resolution_method"] == "duration_arithmetic"
        and c["normalized_value"] != prior["value"] for c in timing.candidates)


def committed(before, state, slots, timing, unit, area):
    changes = {}

    def add(key, kind, inputs, zh, en):
        changes[key] = dict(kind=kind, previous=before.get(key), value=state[key],
                            inputs=inputs, zh=zh, en=en)

    for c in timing.candidates if timing and not timing.issue else ():
        end = state.get(END)
        if c["canonical_key"] != END or end != c["normalized_value"]:
            continue
        start = state.get("start_time")
        if c["resolution_method"] == "duration_arithmetic" and start:
            minutes = (task_instant(end) - task_instant(start)).total_seconds() / 60
            add(END, "duration", {"start_time": start},
                f"从 {start} 开始，按作业时长 {minutes:g} 分钟推算出结束时间 {end}。",
                f"Starting at {start}, a duration of {minutes:g} minutes gives an end of {end}.")
            changes[END]["duration_seconds"] = int(minutes * 60)
        elif c["resolution_method"] in {"rule_parser", "relative_date_parsed", "cross_day_auto_corrected"}:
            add(END, "explicit_end" if len(timing.candidates) == 1 else "explicit_window", {}, "结束时刻由你指定。", "You supplied the end time.")
    if unit and unit == state.get("equipment_unit_id"):
        for key in HIERARCHY:
            if state.get(key):
                add(key, "unit_directory", {"equipment_unit_id": unit},
                    f"已按登记机号 {unit} 带入目录中的设备信息。",
                    f"Equipment details come from the directory entry for {unit}.")
    point = state.get(POINT)
    field = state.get("oilfield_name")
    if field and point:
        if area.get(POINT) == point:
            add(POINT, "site_point", {"oilfield_name": field}, "采用你提交的现场坐标。",
                "Using the site coordinates you supplied.")
        elif slots[POINT].source == "oilfield_default" and (
                point != before.get(POINT) or field != before.get("oilfield_name")):
            add(POINT, "catalog_point", {"oilfield_name": field},
                f"采用{field}目录条目的参考坐标，可填写现场实测值。",
                f"Using reference coordinates from the directory entry for {field}.")
    return changes
