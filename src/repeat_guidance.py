"""Field-scoped guidance for independently rejected edits in one draft."""
UNIT = "equipment_unit_id"

# Only stable rejection codes from the write path belong here.
GUIDES = {
    "unit_unknown": (UNIT, "这里要填设备目录里的单机编号，每台机器人都有自己的编号。",
                     "Use the unit ID of an individual robot in the equipment directory."),
    "unit_capability": (UNIT, "这台设备已登记，但它的作业能力和本单要求不匹配。",
                        "The unit is registered, but its capabilities do not match this task."),
    "time_order": ("end_time", "结束时刻要晚于开始时刻。跨过午夜时，请把结束日期选为次日。",
                   "Choose an end after the start. For an overnight job, select the following date."),
    "time_duration": ("end_time", "开始、结束和时长需要一致。可以只填写开始时刻和预计时长。",
                      "The start, end and duration must agree. You can enter just a start and duration."),
    "wellhead_id_ambiguous": ("wellhead_id", "一张工单需要一个作业井口。请核对现场编号，例如 B07。",
                              "Choose one wellhead for this work order, for example B07."),
    "cable_type_ambiguous": ("cable_type", "请选择本次巡检对象的管缆类型，每张工单选一种。",
                            "Select the type of cable or pipeline for this inspection."),
    "depth_ambiguous": ("water_depth", "水深指作业点到水面的垂直距离。请给出一个带单位的测量值，例如“水深300米”。",
                        "Enter one measured depth at the work site, with a unit, for example 300 m."),
}


def restore(records, draft_id):
    if not draft_id or not isinstance(records, dict):
        return {}
    return {key: dict(item) for key, item in records.items() if isinstance(item, dict)
            and item.get("draft") == draft_id and isinstance(item.get("reason"), str)
            and item["reason"] in GUIDES and GUIDES[item["reason"]][0] == key
            and type(item.get("count")) is int and item["count"] in (1, 2)
            and isinstance(item.get("request"), str)}


def update(manager, reasons, request_id):
    draft = manager.task_state.get("internal_id")
    records = restore(manager.field_attempts, draft)
    receipt = manager.last_turn_result or {}
    for key in (*receipt.get("committed", {}), *receipt.get("unchanged", {})):
        if key not in reasons:
            records.pop(key, None)
    manager.field_attempts = records
    if not draft or manager.phase in {"done", "rejected"}:
        return ""
    messages = []
    for field, reason in reasons.items():
        prior = records.get(field, {})
        if request_id != "req_default" and prior.get("request") == request_id:
            continue
        manager.deferred_guidance.discard(field)
        count = 2 if prior.get("reason") == reason else 1
        records[field] = dict(draft=draft, reason=reason, count=count, request=request_id)
        if count == 2:
            english = manager._reply_in_english
            explanation = GUIDES[reason][2 if english else 1]
            if field == UNIT:
                from .knowledge_retriever import RobotSelectionDataError
                from .turn_decisions import compatible_units
                try:
                    options = compatible_units(manager.kb, manager.task_state["task_type_key"], manager.task_state)
                except (RobotSelectionDataError, OSError):
                    options = []
                if options:
                    explanation += (f" For example, select {options[0]} from the cards." if english
                                    else f" 本单可选 {options[0]}，可以直接点卡片选入。")
            messages.append(explanation)
    return "\n".join(messages)
