"""Read-only questions about the next decision in an incomplete draft."""

QUESTIONS = {
    "start_time": ("准备什么时候开始作业？", "When should the operation start?"),
    "end_time": ("预计做多久，或者什么时候结束？", "How long will it take, or when should it end?"),
    "water_depth": ("作业点的水深是多少米？", "What is the water depth at the work site, in metres?"),
    "oilfield_name": ("这次在哪个油田作业？", "Which oilfield is the work in?"),
    "wellhead_id": ("要在哪个井口作业？", "Which wellhead will you use?"),
    "equipment_unit_id": ("打算使用哪台机器人？也可以让我列出匹配的机号。", "Which robot will you use? You can ask for matching unit IDs."),
    "payload": ("这次准备携带哪些工具？", "Which tools would you like to carry?"),
}


def next_field(keys):
    return next((k for k in ("start_time", "end_time", "water_depth", "oilfield_name", "wellhead_id", *keys)
                 if k in keys), None)


def next_question(fields, english=False, deferred=(), *, duration_known=False):
    by_key = {f["key"]: f for f in fields if f.get("key") and f["key"] not in deferred}
    if "start_time" in by_key and "end_time" in by_key and not duration_known:
        return ("When should the operation start, and how long will it take?" if english
                else "准备什么时候开始，预计做多久？")
    key = next_field(by_key)
    if key:
        if key in QUESTIONS:
            return QUESTIONS[key][bool(english)]
        from .mission_language import EN_FIELD_LABELS
        label = EN_FIELD_LABELS.get(key, key) if english else by_key[key].get("label") or key
        return f"What would you like to enter for {label}?" if english else f"方便告诉我{label}吗？"
    if fields:
        return "You can return to the deferred items later." if english else "暂缓的项目可以稍后再填。"
    return ""


# Values and permissions stay in the schema/transaction pipeline. These hints
# describe how to enter a value and never provide a default value.
FIELD_HELP = {
    "start_time": ("start", "开始时间", "作业计划开始的北京时间。也可以一起给出预计时长。", "Planned start in Beijing time. You can include the duration.", "明天上午 9 点开始，持续 2 小时", "Tomorrow at 9 am for 2 hours"),
    "end_time": ("end", "结束时间", "作业计划结束的北京时间，应晚于开始时间。", "Planned end in Beijing time, after the start.", "明天下午 3 点结束", "Tomorrow at 3 pm"),
    "water_depth": ("depth", "水深", "填写作业点的实际水深，用于核对设备的作业范围。", "Site depth in metres, used to check equipment limits.", "300", "300"),
    "oilfield_name": ("oilfield", "油田", "填写本次作业所在油田的名称。", "Name of the oilfield where this job will take place.", "流花11-1油田", "Liuhua 11-1"),
    "wellhead_id": ("wellhead", "井口", "填写本次操作的井口编号。", "Identifier of the wellhead for this operation.", "A", "A"),
    "start_point": ("point", "起点", "填写巡检起点的纬度和经度。", "Latitude and longitude of the start of the route.", "20.81, 115.73", "20.81, 115.73"),
    "end_point": ("point", "终点", "填写巡检终点的纬度和经度。", "Latitude and longitude of the end of the route.", "20.82, 115.74", "20.82, 115.74"),
    "oilfield_coordinates": ("point", "实际坐标", "填写作业位置的实际纬度和经度。", "Actual latitude and longitude of the work site.", "20.81, 115.73", "20.81, 115.73"),
}


def field_guidance(field, deferred):
    key = field["key"]
    spec = FIELD_HELP.get(key)
    label = field.get("label") or key
    if isinstance(label, dict):
        label = label.get("zh") or key
    kind, term, zh, en, example, example_en = spec or (
        "conversation", label, f"可以在对话中说明{label}，也可以先询问它的含义。",
        "Provide this detail in chat, or ask what it means.", "", "")
    return dict(kind=kind, term=term, help={"zh": zh, "en": en}, example={"zh": example, "en": example_en},
                deferred=key in deferred)
