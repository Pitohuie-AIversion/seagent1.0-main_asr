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


def depth_read_reply(message, state, english=False):
    """A self-contained hold, range or feasibility question needs no generated write claims."""
    text = re.sub(r"[\s,，]", "", message).rstrip("。？！?!")
    hold = _DEPTH_HOLD.fullmatch(text)
    choice = _DEPTH_CHOICE.fullmatch(text)
    if not hold and not choice:
        if not _DEPTH_FEASIBILITY.fullmatch(text) or any(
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
