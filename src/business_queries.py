"""Read-only answers that can be assembled from authoritative task data."""

import re


_DEPTH_AMOUNT = r"\d+(?:\.\d+)?"
_DEPTH_UNIT = r"(?:米|m\b|meters?\b)"
_DEPTH = re.compile(rf"(?<![\d.])({_DEPTH_AMOUNT})\s*{_DEPTH_UNIT}", re.I)
_SCENARIO_DEPTH = re.compile(
    rf"(?:水深(?:为|是|[:：])?|(?:作业|巡检)?场景(?:是|为|在|[:：])|\bat)\s*"
    rf"(?P<stated>{_DEPTH_AMOUNT})\s*{_DEPTH_UNIT}"
    rf"|(?<![\d.])(?P<implied>{_DEPTH_AMOUNT})\s*{_DEPTH_UNIT}"
    r"(?=\s*(?:水深|深处|(?:的)?(?:管缆)?巡检|下潜|作业))",
    re.I,
)
_NON_DEPTH_PREFIX = re.compile(r"(?:长|长度|距离|间距|半径|直径)(?:约|为|是|[:：]|\s)*$")
_DEPTH_READ_CONTEXT = re.compile(
    rf"(?:作业场景|巡检场景|场景|作业水深|水深)(?:为|是|在|[:：])?\s*"
    rf"{_DEPTH_AMOUNT}\s*{_DEPTH_UNIT}[。.!！？?]?$",
    re.I,
)
_CABLE_COMPARISON = re.compile(r"区别|比较|对比|\b(?:compare|difference)\b", re.I)
_GREETING = r"(?:你好|您好|嗨|哈喽|早上好|上午好|下午好|晚上好)(?:呀|啊|哇)?"
_RATING = re.compile(
    rf"(?:{_GREETING}[，,！!]?)?(?:请问|麻烦|请|帮我|我想知道|我想了解|顺便|说一下|查一下|查询|告诉我|看看|[，,])*"
    r"(?P<name>[^，,。！？?；;]{1,64}?)的?"
    r"(?:(?:最大|额定|极限)(?:作业|工作|下潜)?(?:水深|深度)|(?:作业|工作)?水深上限|"
    r"(?:最大|最多|最深)?能(?:下潜|潜)(?:到)?(?:多深|多少米))"
    r"(?:(?:是|为|有)?(?:多少米?|多深))?(?:呢|啊)?[。！？?]*"
)


def rating_subject(text, *, allow_task_reference=False):
    """Only a standalone equipment specification is independent of draft admission."""
    match = _RATING.fullmatch(re.sub(r"\s+", "", text))
    if not match:
        return None
    name = match["name"]
    if not allow_task_reference and re.search(
            r"任务|草稿|本次|当前|现在|准入|适合|推荐|巡检|选择|改为|使用|创建|油田|海域", name):
        return None
    return name


def standalone_read_answer(kb, text):
    """Answer complete read requests before any draft edit or model-generated claims."""
    compact = re.sub(r"\s+", "", text)
    if (re.fullmatch(_GREETING + r"[。！!？?]*", compact)
            or re.fullmatch(rf"(?:{_GREETING}[，,！!]?)?(?:请问)?(?:你|您|系统)(?:都)?"
                            r"(?:是谁|(?:能|可以)(?:帮我)?(?:做|干)(?:什么|啥)|"
                            r"(?:有|具备|支持)(?:什么(?:样的)?|哪些)(?:能力|功能))(?:呢|啊)?[？?。！!]*", compact)):
        from .prompts import PUBLIC_IDENTITY_REPLY
        return PUBLIC_IDENTITY_REPLY
    purpose = re.fullmatch(r"(?:那|请问|请介绍一下)?(.+?)(?:是做什么用的|是干什么用的|有什么用途|的用途是什么|有什么用)[呢啊]?[？?。]*", compact)
    if purpose:
        for cable in kb.assets.get("cable_types", []):
            if purpose[1] in (cable["label"], *cable.get("aliases", [])) and cable.get("purpose"):
                return f"「{cable['label']}」用于{cable['purpose']}。"
    subject = rating_subject(text)
    if not subject:
        return None
    evidence = kb.execute_typed_query("DEVICE_CAPABILITY", text)
    alias = evidence.get("matched_alias")
    if not alias:
        if subject.endswith("号机"):
            return "设备目录中未匹配到该机号，请核对设备名称或编号。"
        return None
    if subject.casefold() != alias.replace(" ", "").casefold():
        return None
    if evidence.get("reason") == "ambiguous_device_alias":
        return "该名称对应多种设备，请补充型号或机号。"
    lines = [
        f"{device['full_name']}的最大作业水深为 {device['max_depth_m']:g} 米。"
        for device in evidence["results"] if device.get("max_depth_m") is not None
    ]
    if lines:
        return f"【{alias}】" + "\n".join(lines)
    return f"设备目录中没有【{alias}】的最大作业水深记录。"


def scenario_depths(text: str) -> list[float]:
    """Recognize operating depths without turning a route length into a depth."""
    return list(dict.fromkeys(
        float(match["stated"] or match["implied"])
        for match in _SCENARIO_DEPTH.finditer(text)
        if match["stated"] or not _NON_DEPTH_PREFIX.search(text[max(0, match.start() - 10):match.start()])
    ))


def is_read_depth_context(text: str) -> bool:
    return bool(_DEPTH_READ_CONTEXT.fullmatch(text.strip()))


def _task_field(kb, task_key: str, name: str) -> dict:
    template = kb.task_schemas.get("task_templates", {}).get(task_key, {})
    return next((field for field in template.get("output_schema", {}).get("normal", [])
                 if field.get("key") == name), {})


def _mentioned_cable_options(kb, text: str) -> list[dict]:
    allowed = _task_field(kb, "pipeline_inspection", "cable_type").get("allowed_values", [])
    return [item for item in kb.assets.get("cable_types", [])
            if item.get("label") in allowed and item["label"] in text]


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
    if re.search(r"巡检|pipeline inspection", text, re.I) or (
        _CABLE_COMPARISON.search(text) and len(_mentioned_cable_options(kb, text)) >= 2
    ):
        return kb.get_task_type_map().get("管缆巡检") or current_key
    return current_key


def device_depth_answer(
    kb, text: str, relation: str | None, current_key: str | None, *, depths: list[float] | None = None,
) -> str | None:
    """Answer each stated depth independently, without treating a depth as a name."""
    if depths is None:
        depths = list(dict.fromkeys(float(value) for value in _DEPTH.findall(text)))
    if not depths or relation not in {"compare", "recommend", "capabilities", "limitations", "supports"}:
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
    elif relation in {"compare", "recommend"} and (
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


def grounded_project_answer(kb, text: str, current_key: str | None) -> str | None:
    """Render project facts shared with task configuration and admission checks."""
    task_key = task_key_for_query(kb, text, current_key)
    if task_key == "pipeline_inspection" and _CABLE_COMPARISON.search(text):
        choices = _mentioned_cable_options(kb, text)
        if len(choices) >= 2:
            lines = [f"「{item['label']}」用于{item['purpose']}。" for item in choices if item.get("purpose")]
            lines.append("这些选项属于同一管缆巡检模板，共享设备准入条件。")
            classes = kb.get_robot_classes()
            allowed_classes = kb.get_task_allowed_robot_classes(task_key)
            names = "、".join(classes[key]["full_name"] for key in allowed_classes)
            if names:
                lines.append(f"当前允许的设备类别为{names}。")
            allowed_devices = kb.get_task_allowed_robot_variants(task_key)
            for depth in scenario_depths(text):
                candidates = [f"{row['full_name']}（最大作业水深 {row['max_depth_m']:g} 米）"
                              for row in allowed_devices if row.get("max_depth_m") is not None
                              and row["max_depth_m"] >= depth]
                if candidates:
                    lines.append(f"{depth:g} 米场景下，满足水深条件的候选：{'、'.join(candidates)}。")
                else:
                    lines.append(f"当前没有满足 {depth:g} 米水深条件的候选型号。")
            lines.append("完整准入仍需核对所选型号、载荷和其他适用条件。")
            return "\n".join(lines)

    if task_key and re.search(r"水深.{0,8}(?:怎么填|如何填|填写方式|填写规则)", text):
        field = _task_field(kb, task_key, "water_depth")
        if field and field.get("exclusive_minimum") is not None:
            minimum = field["exclusive_minimum"]
            lines = [f"在「{field['label']}」字段填写作业区域的实际水深，单位为米，数值必须大于 {minimum:g}。"]
            checks = {rule["check_type"] for rule in kb.get_constraints(task_key)}
            if "depth_vs_rov_limit" in checks:
                lines.append("系统会按所选设备的最大作业水深校验，超出上限会触发硬性约束。")
            if "oilfield_reference_depth_exceeded" in checks:
                lines.append("任务关联油田时，还会校验该油田配置的参考水深上限。")
            return "\n".join(lines)

    if re.search(r"准入|admission", text, re.I) and kb._find_query_entity_targets(text)[1]:
        depths = scenario_depths(text)
        if depths:
            return device_depth_answer(kb, text, "limitations", task_key, depths=depths)
    return None
