"""Facts for a single draft write. Never derive success from model prose."""
from copy import deepcopy
import re

from .publication_review import draft_version


_ASSIGNMENTS = {
    "water_depth": r"(?:作业)?水深\s*(?:为|是|[:：])?\s*[-+]?[0-9一二两三四五六七八九十百千零]",
    "start_time": r"(?:任务)?开始时间\s*(?:为|是|[:：])?\s*(?:[0-9今明后下周])",
    "end_time": r"(?:任务)?结束时间\s*(?:为|是|[:：])?\s*(?:[0-9今明后下周])",
    "cable_type": r"管缆类型(?:为|是|[:：])\s*\S",
    "equipment_unit_id": r"(?:具体)?机器人编号\s*(?:为|是|[:：])?\s*[a-zA-Z0-9]",
    "start_point": r"起点\s*[(（]\s*[0-9]",
    "end_point": r"终点\s*[(（]\s*[0-9]",
}


def assignment_keys(message):
    """Coverage check only. Never turn an assignment label alone into a write."""
    clauses = re.split(r"[，,。；;\n]", message)
    return {key for key, pattern in _ASSIGNMENTS.items()
            if any(re.match(pattern, clause.strip()) for clause in clauses)}


def same_depth_assignment(message, current):
    match = re.fullmatch(
        r"\s*(?:把|将)?(?:作业)?水深\s*(?:改成|改为|为|[:：])?\s*([0-9]+(?:\.[0-9]+)?)\s*[米mM][。！!]?\s*", message,
    )
    return bool(match and float(match[1]) == current)


def draft_result(manager, request_id, before_version, before, accepted, missing, diagnostics, labels):
    current = manager.slot_store.get_task_state()
    valid = {key: current[key] for key in accepted if key in labels and key in current}
    committed = {k: v for k, v in valid.items() if k not in before or before[k] != v}
    unchanged = {k: v for k, v in valid.items() if k not in committed}
    previous = {k: before[k] for k in committed if before.get(k) is not None}
    rejected = {}
    removed = []
    for key, slot in manager.slot_store.slots.items():
        if key not in labels or key == "task_id":
            continue
        if slot.status == "conflict":
            rejected[key] = {"previous": slot.value, "candidate": slot.candidate_value}
        elif before.get(key) is not None and key not in current:
            removed.append(key)
    changed = bool(committed or removed)
    unresolved = bool(diagnostics or rejected or manager.pending_fields)
    outcome = ("partial" if unresolved else "committed") if changed else (
        "needs_confirmation" if unresolved else "unchanged"
    )
    return deepcopy({
        "request_id": request_id, "session_id": manager.session_id,
        "version_before": before_version, "version_after": draft_version(manager),
        "outcome": outcome, "committed": committed, "previous": previous,
        "unchanged": unchanged, "removed": removed, "rejected": rejected,
        "pending": manager.pending_fields, "diagnostics": diagnostics,
        "missing": [field["key"] for field in missing if field.get("key") in labels],
        "phase": manager.phase,
    })


_DEPTH_VALUE = r"(?:\d+(?:\.\d+)?|[零一二两三四五六七八九十百千]+)[米mM]"
_DEPTH_HOLD = re.compile(
    rf"(?:(?:请)?(?:别|不用|不要|不|无需|禁止|请勿)(?:再)?(?:把|将)?(?:改|修改|设置|调整)?(?:作业)?水深"
    rf"(?:(?:改成|改为|调整为|设为|为)?{_DEPTH_VALUE})?(?:保持原状)?"
    rf"|(?:作业)?水深(?:为|是)?(?:{_DEPTH_VALUE})?(?:先)?(?:别改|不要修改|不修改|保持原状))"
)
_DEPTH_CHOICE = re.compile(
    rf"(?:请问)?(?:作业)?水深(?:为|是)?(?:{_DEPTH_VALUE}(?:到|至|或(?:者)?|还是|和|也可能是|、|[-~～])"
    rf"{_DEPTH_VALUE}(?:合适|哪个好)?|[一二两三四五六七八九]{{2}}[十百千]米)"
)
_DEPTH_FEASIBILITY = re.compile(
    rf"(?:请问|如果|假如|假设)?(?:作业)?水深(?:为|是)?{_DEPTH_VALUE}(?:可以吗|合适吗|会怎么样|怎么办)"
)


# Match whole clauses only. Never swallow another field or a separate
# command in a mixed read/write turn.
_DEPTH_DEFER = re.compile(
    rf"(?:(?:请|先|暂时|目前|现在){{0,3}}(?:不用|不要|先别|别|无需|不必|不)(?:再)?(?:把|将)?"
    rf"(?:改动|更改|修改|调整|设置|改|动)?(?:作业)?水深(?:(?:改为|改成|设为|调整为)?{_DEPTH_VALUE})?"
    rf"|(?:作业)?水深(?:{_DEPTH_VALUE})?(?:暂时|现在|目前)?(?:先)?(?:不用|不要|别|无需|不必|不)"
    rf"(?:改动|修改|更改|调整|动|改)(?:成|为)?(?:{_DEPTH_VALUE})?"
    rf"|(?:请)?(?:先记着|先记下|记住)?(?:作业)?水深(?:是|为)?{_DEPTH_VALUE}"
    rf"(?:等我确认后再改|先不改|稍后再改|仅供参考|只是参考值|只作参考|仅作参考|先不保存|不要保存)"
    rf"|(?:作业)?水深(?:约为|大约|大概|约|差不多|接近){_DEPTH_VALUE}(?:左右|上下)?"
    rf"|(?:作业)?水深{_DEPTH_VALUE}(?:左右|上下|附近)"
    rf"|(?:作业)?水深(?:介于|在){_DEPTH_VALUE}(?:和|至|到){_DEPTH_VALUE}(?:之间)?)"
)
_DEPTH_WHAT_IF = re.compile(
    rf"(?:假设|假如|如果|要是)(?:把|将)?(?:作业)?(?:水深)?(?:变成|改成|改为|设为|调整为|是|为)"
    rf"{_DEPTH_VALUE}(?:的话)?(?:会怎么样|会怎样|怎么办|合适吗|可以吗|有什么影响|会有什么影响|呢)?"
)


def depth_read_reply(message, state, english=False):
    """A self-contained hold, range or feasibility question needs no generated write claims."""
    text = re.sub(r"[\s,，]", "", message).rstrip("。？！?!")
    hold = _DEPTH_HOLD.fullmatch(text) or _DEPTH_DEFER.fullmatch(text)
    hypothetical = _DEPTH_WHAT_IF.fullmatch(text) and ("水深" in text or state.get("water_depth") is not None)
    choice = _DEPTH_CHOICE.fullmatch(text)
    if not hold and not choice:
        if not (hypothetical or _DEPTH_FEASIBILITY.fullmatch(text)) or any(
            state.get(k) for k in ("equipment_family", "equipment_type", "equipment_unit_id")
        ):
            return None
    current = state.get("water_depth")
    if english:
        reply = "Draft depth unchanged. " + (f"Current depth: {current} m." if current is not None else "No depth set.")
        if choice:
            return reply + " Please specify one depth in metres to change it."
        if not hold:
            return reply + " No equipment selected. Which device should I check?"
        return reply
    reply = "草稿水深未修改，" + (f"仍为 {current} 米。" if current is not None else "目前尚未填写。")
    if choice:
        return reply + "如需修改，请指定一个明确的作业水深。"
    if not hold:
        return reply + "目前尚未选择设备。请告诉我计划使用的设备型号，以便核对作业水深是否合适。"
    return reply


# A read can explain a capability, but claims about the user's own draft
# are reconstructed from slots. Never infer a selection from a recommendation.
_READ_STATE_CLAIM = re.compile(
    r"(?:已(?:经)?|成功|刚刚|刚才)(?:为您|帮您|给您|为你|帮你)?(?:把|将)?[^，,。！？；;\n未]{0,25}"
    r"(?:保存|记录|记下|选定|选好|选择|锁定|修改|更新|设置|写入|提交|发布|下发|改成|改为|改到|调整|填写|填入|创建|新建)"
    r"|(?:当前|本次|您的|你的)(?:任务|草稿|工单)(?:使用|采用|指定|配置|绑定|搭载|选用|选择)(?:的|了)?(?:是|为|[:：])?"
    r"|(?:水深|参数|任务|草稿|设备|机器人|管缆类型|时间|编号)[^，。！？；;\n未]{0,12}(?:已被|已经|已由|现已)"
    r"|(?:我|我们|系统)(?:帮您|为您|为你|帮你)?(?:把|将).{0,22}(?:改到|改为|保存好|记下|选好|更新为|调整为)"
    r"|(?:已选|当前选择|之前选择|之前选定|已指定|您选的|你选的|您选择的|你选择的)"
    r"|(?:当前|现在|草稿|本次任务|您的任务).{0,12}(?:水深|型号|机器人编号|开始时间|结束时间|管缆类型)"
    r"(?:[（(]米[）)])?\s*(?:是|为|[:：]|设|[0-9])"
    r"|(?:水深|任务|草稿|设备|参数).{0,14}(?:保存成功|设置成功|修改成功|发布成功|记录好了|记下了|存好了)"
    r"|\b(?:selected|chosen|assigned)\s+(?:robot|equipment|device)\b"
    r"|\b(?:you(?:'ve| have)?\s+(?:selected|chosen)|(?:current|draft|your)\s+(?:water )?depth\s*(?:is\b|:))"
    r"|\b(?:has been|have been|was|successfully|i have|i've)\s+(?:saved|recorded|selected|submitted|published|dispatched)\b",
    re.I,
)


_WORKFLOW_EXPLANATION = re.compile(
    r"步骤|流程|业务范围|需经过|经过以下|分别要经过|完成.*后再|确认后(?:方可|即可)?发布|发布前.{0,12}(?:校验|检查)"
)
_EXPLICIT_COMMIT_CLAIM = re.compile(
    r"(?:已(?:经)?|刚刚|刚才)(?:为您|帮您|给您|为你|帮你)(?:把|将)?[^，。！？；;\n未]{0,16}"
    r"(?:保存|记录|记下|选定|修改|更新|设置|写入|提交|发布|下发|创建|新建)"
    r"|(?:当前|本次)草稿.{0,10}(?:水深|型号|编号|时间|坐标)\s*(?:是|为|[:：]|设|[0-9])"
)


def read_state_fallback(reply, state, english):
    if not _READ_STATE_CLAIM.search(reply):
        return None
    if (not state.get("task_type")
            and _WORKFLOW_EXPLANATION.search(reply)
            and not _EXPLICIT_COMMIT_CLAIM.search(reply)):
        return None
    fields = (
        ("task_type", "任务类型", "Task"),
        ("water_depth", "水深", "Water depth"),
        ("cable_type", "管缆类型", "Cable type"),
        ("start_time", "开始时间", "Start time"),
        ("end_time", "结束时间", "End time"),
        ("equipment_family", "机器人系列", "Robot family"),
        ("equipment_type", "设备型号", "Robot model"),
        ("equipment_unit_id", "机器人编号", "Robot ID"),
    )
    parts = []
    for key, zh, en in fields:
        if state.get(key) is None:
            continue
        value = state[key]
        if key == "water_depth":
            value = f"{value} m" if english else f"{value} 米"
        parts.append(f"{en}: {value}" if english else f"{zh}：{value}")
    if not state.get("task_type"):
        return "There is no current draft." if english else "当前没有任务草稿。"
    if not any(state.get(k) for k in ("equipment_type", "equipment_family", "equipment_unit_id")):
        parts.append("No equipment selected" if english else "尚未选择设备")
    return ("Current draft: " + "; ".join(parts) + ".") if english else "当前草稿：" + "；".join(parts) + "。"
