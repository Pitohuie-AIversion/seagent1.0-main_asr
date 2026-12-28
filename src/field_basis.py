"""Provenance for verified worksheet values, captured at the draft write boundary."""
from .simulated_time import get_business_timezone
from .task_time import task_instant

END = "end_time"
POINT = "oilfield_coordinates"
HIERARCHY = ("equipment_class", "equipment_family", "equipment_type")


def current(records, state, slots=None):
    if not isinstance(records, dict):
        return {}
    return {key: item for key, item in records.items()
            if key in (END, POINT, *HIERARCHY) and isinstance(item, dict)
            and (slots is None or item.get("kind") != "unique_robot_option"
                 or (key in slots and slots[key].source == "auto"))
            and item.get("value") is not None and item["value"] == state.get(key)
            and isinstance(item.get("inputs"), dict)
            and all(state.get(k) == v for k, v in item["inputs"].items())
            and all(isinstance(item.get(k), str) for k in ("kind", "zh", "en"))}


def protects_end(records, state, timing):
    prior = current(records, state).get(END, {})
    return prior.get("kind") == "explicit_end" and timing and any(
        c["canonical_key"] == END and c["resolution_method"] == "duration_arithmetic"
        and c["normalized_value"] != prior["value"] for c in timing.candidates)


def duration_reply(record, previous):
    """Describe the verified window once, using the work order's local clock."""
    zone = get_business_timezone()
    start = task_instant(record["inputs"]["start_time"], zone).astimezone(zone)
    end = task_instant(record["value"], zone).astimezone(zone)
    days = (end.date() - start.date()).days
    end_day = {0: "", 1: "次日 "}.get(days, f"{end.year}年{end.month}月{end.day}日 ")
    hours, rest = divmod(record["duration_seconds"], 3600)
    minutes, seconds = divmod(rest, 60)
    duration = "".join(f"{n} {unit}" for n, unit in ((hours, "小时"), (minutes, "分钟"), (seconds, "秒")) if n)

    def clock(value):
        return value.strftime("%H:%M:%S" if value.second else "%H:%M")

    changed = []
    for key, label in (("start_time", "开始"), ("end_time", "结束")):
        if key in previous:
            try:
                old = task_instant(previous[key], zone).astimezone(zone)
                when = f"{old.year}年{old.month}月{old.day}日 {clock(old)}"
            except (TypeError, ValueError):
                when = str(previous[key])
            changed.append(f"{when}{label}")
    lead = "原定" + "、".join(changed) + "。现在调整为" if changed else "时间记好了："
    return (f"{lead}{start.year}年{start.month}月{start.day}日 {clock(start)} 开工，"
            f"预计{end_day}{clock(end)} 收工，共 {duration}。")


def committed(before, state, slots, timing, unit, area, unique_matches, template_label):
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
    else:
        task = state.get("task_type") or template_label or "当前工单"
        parents = ("task_type_key", "task_type")
        for key in HIERARCHY:
            inputs = {k: state[k] for k in parents if k in state}
            parents += (key,)
            if key not in unique_matches:
                continue
            value, capabilities = unique_matches[key]
            if (state.get(key) != value or slots[key].source != "auto" or
                    (before.get(key) == value and all(before.get(k) == v for k, v in inputs.items()))):
                continue
            if key == "equipment_class":
                names = {"inspection": "巡检", "tree_operation": "采油树操作", "cable_burial": "管缆埋设"}
                reason = "、".join(names.get(cap, cap) for cap in capabilities)
                if reason and reason not in value:
                    zh = f"这项作业需要{reason}能力，当前只有{value}符合。"
                else:
                    zh = f"按这项作业的要求，目前只有{value}这一类符合。"
                en = f"{value} is the only robot class in the directory matching the capabilities required by {task}."
            elif key == "equipment_family":
                zh = f"这个类别中，符合本次任务要求的系列只有{value}。"
                en = f"{value} is the only family in this class that matches the task."
            else:
                zh = f"这个系列在当前目录中只有一种匹配的型号：{value}。"
                en = f"{value} is the only matching model listed for this family."
            add(key, "unique_robot_option", inputs, zh, en)
            changes[key]["required_capabilities"] = list(capabilities)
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
