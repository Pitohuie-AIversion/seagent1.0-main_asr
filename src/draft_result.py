"""Facts for a single draft write. Never derive success from model prose."""
from copy import deepcopy

from .publication_review import draft_version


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
