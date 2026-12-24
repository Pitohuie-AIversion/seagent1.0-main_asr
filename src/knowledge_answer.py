"""Render project facts from catalogue records. No task writes or publication claims."""


def _names(items):
    return "、".join(dict.fromkeys(str(item) for item in items if item)) or "未记录"


def _property(robot, label, key, unit):
    value = robot.get(key)
    if value in (None, "", "不适用"):
        return f"{label}未记录或不适用"
    value = f"{value:g}" if isinstance(value, (float, int)) else str(value)
    return f"{label}为 {value}{unit}"


def robot_facts(kb, robot, relation):
    unit = robot.get("selected_unit") or {}
    title = robot["full_name"]
    if unit:
        title += f"（{unit['unit_id']}）"
    if relation == "payload":
        return (f"{title}的固有载荷：{_names(robot.get('onboard_payloads', []))}。"
                f"支持的扩展载荷：{_names(robot.get('supported_payloads', []))}。")
    if relation == "units":
        ids = [unit["unit_id"]] if unit else robot["unit_ids"]
        return f"{title}的单机编号：{_names(ids)}。"
    fields = {
        "rating": ("最大作业水深", "max_depth_m", " 米"),
        "power": ("功率", "power_hp", " HP"),
        "size": ("尺寸", "dimensions", ""),
        "weight": ("空气中重量", "weight_in_air_kg", " 千克"),
    }
    if relation in fields:
        return title + "的" + _property(robot, *fields[relation]) + "。"
    supported = [name for name, key in kb.get_task_type_map().items() if kb.robot_matches_task(robot, key)]
    description = f"{title}，所属类别为{robot['robot_class_name']}，对应作业类型为{_names(supported)}。"
    if robot.get("max_depth_m") is not None:
        description += _property(robot, *fields["rating"]) + "。"
    brief = (robot.get("brief") or "").strip().split("。", 1)[0]
    if brief and relation == "describe":
        description += brief + "。"
    return description


def area_facts(field):
    facts = [field["name"]]
    for key, label in (("lat_range", "纬度范围"), ("lon_range", "经度范围")):
        if field.get(key):
            facts.append(label + " " + " 至 ".join(map(str, field[key])) + " 度")
    if field.get("water_depth") is not None:
        facts.append(f"参考水深 {field['water_depth']} 米")
    return "，".join(facts) + "。坐标为项目内部模拟范围，仅供场景参考。"
