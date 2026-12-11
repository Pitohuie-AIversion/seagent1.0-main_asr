"""Read-only answers that can be assembled from authoritative task data."""

import re


_DEPTH = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:米|m\b|meters?\b)", re.I)


def task_status_question(text: str) -> bool:
    return bool(re.search(
        r"(?:查|看|有没|是否有|是否存在|where|show|list).{0,26}"
        r"(?:草稿|待填|已填|缺项|draft)"
        r"|(?:草稿|当前任务).{0,24}(?:缺哪些|缺什么|待填|已填|状态|起止时间)",
        text, re.I,
    ))


def task_key_for_query(kb, text: str, current_key: str | None) -> str | None:
    matching = [key for name, key in kb.get_task_type_map().items() if name in text]
    if len(set(matching)) == 1:
        return matching[0]
    if re.search(r"巡检|pipeline inspection", text, re.I):
        return kb.get_task_type_map().get("管缆巡检") or current_key
    return current_key


def device_depth_answer(kb, text: str, plan, current_key: str | None) -> str | None:
    """Answer each stated depth independently, without treating a depth as a name."""
    depths = list(dict.fromkeys(float(value) for value in _DEPTH.findall(text)))
    if not depths or plan.relation not in {"compare", "recommend", "capabilities", "limitations", "supports"}:
        return None

    key = task_key_for_query(kb, text, current_key)
    targets = {}
    # Try each requested side separately. The catalog resolves the names.
    for part in re.split(r"还是|以及|和|与|[、，,]|\b(?:or|versus|vs\.?|and)\b", text, flags=re.I):
        alias, ids = kb._find_query_entity_targets(part)
        class_aliases = [
            (label, class_id)
            for class_id, item in kb.get_robot_classes().items()
            for label in (item.get("full_name"), *(item.get("aliases") or []))
            if label and label.casefold() in part.casefold()
        ]
        if class_aliases:
            class_alias, class_id = max(class_aliases, key=lambda item: len(item[0]))
            if not alias or len(class_alias) >= len(alias):
                alias, ids = class_alias, [f"class:{class_id}"]
        if alias and len(ids) == 1:
            targets[alias] = ids[0]

    lines = []
    if targets:
        for alias, target in targets.items():
            _, devices = kb._robots_for_entity_target(target, key)
            if not devices:
                lines.append(f"【{alias}】当前任务没有配置该类别或系列的可用型号。")
                continue
            for depth in depths:
                eligible = [item for item in devices if item.get("max_depth_m") is not None]
                if not eligible:
                    lines.append(f"【{alias}】缺少最大作业水深，无法核实 {depth:g} 米是否适用。")
                    continue
                device = max(eligible, key=lambda item: item["max_depth_m"])
                maximum = device["max_depth_m"]
                result = "满足" if maximum >= depth else "不满足"
                lines.append(f"【{alias}】{device['full_name']}最大作业水深 {maximum:g} 米，{result} {depth:g} 米的水深要求。")
    elif plan.relation in {"compare", "recommend"} and (
        len(depths) > 1 or re.search(r"候选|选型|设备建议|推荐", text)
    ):
        devices = kb.get_task_allowed_robot_variants(key) if key else kb.get_all_rovs()
        for depth in depths:
            valid = [
                item for item in devices
                if item.get("max_depth_m") is not None and item["max_depth_m"] >= depth
            ]
            names = "、".join(f"{item['full_name']}（上限 {item['max_depth_m']:g} 米）" for item in valid[:3])
            lines.append(f"{depth:g} 米：{names or '当前配置没有满足该深度的候选型号'}。")
    if lines:
        if re.search(r"准入|constraints", text, re.I):
            lines.append("选型还要核对任务允许的设备类别、作业能力和载荷。完整准入会继续核对作业时间、位置与适用的环境约束。")
        else:
            lines.append("以上核对设备和水深，正式准入仍需按任务约束校验。")
        return "\n".join(lines)
    return None
