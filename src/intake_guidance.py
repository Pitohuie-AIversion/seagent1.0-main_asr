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


def next_question(fields, english=False, deferred=(), *, duration_known=False):
    by_key = {f["key"]: f for f in fields if f.get("key") and f["key"] not in deferred}
    if "start_time" in by_key and "end_time" in by_key and not duration_known:
        return ("When should the operation start, and how long will it take?" if english
                else "准备什么时候开始，预计做多久？")
    for key in ("start_time", "end_time", "water_depth", "oilfield_name", "wellhead_id", *by_key):
        if key in by_key:
            if key in QUESTIONS:
                return QUESTIONS[key][bool(english)]
            from .mission_language import EN_FIELD_LABELS
            label = EN_FIELD_LABELS.get(key, key) if english else by_key[key].get("label") or key
            return f"What would you like to enter for {label}?" if english else f"方便告诉我{label}吗？"
    if fields:
        return "You can return to the deferred items later." if english else "暂缓的项目可以稍后再填。"
    return ""
