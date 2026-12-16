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
