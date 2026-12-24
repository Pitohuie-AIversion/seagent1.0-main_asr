"""Plan a draft transition without mutating the session or reserving identifiers."""
from __future__ import annotations

from dataclasses import dataclass

from . import key_field_evidence as evidence, time_decision as times


_PREVIEW_FIELDS = frozenset({
    "task_type", "start_time", "end_time", "cable_position", "cable_type", "start_point", "end_point",
    "water_depth", "equipment_family", "equipment_type", "equipment_name", "equipment_unit_id",
    "payload", "oilfield_name", "oilfield_coordinates", "wellhead_id",
})
_METADATA = {"emergency_mode", "rov_description", "__clear_oilfield_name", "__clear_pending_oilfield"}


def changed_parameters(slots, updates):
    """Invalidate acknowledgements only for actual edits of business parameters."""
    return {
        key for key, value in updates.items()
        if key not in _METADATA and value is not None and value != ""
        and (slots[key].value if slots.get(key) else None) != value
    }


def valid_task_key(slots):
    slot = slots.get("task_type_key")
    return slot.value if slot and slot.status == "valid" else None


@dataclass(frozen=True)
class DraftProgress:
    phase: str
    pending_review: bool
    needs_intent_id: bool


def plan_progress(slots, unresolved, schema, *, task_key, phase, revising, mode_changed):
    """Use the proposed schema, including conflicts that cannot be inferred from missing fields."""
    pending = bool(times.review(unresolved) or evidence.pending(unresolved)
                   or any(slot.status == "conflict" for slot in slots.values()))
    missing = pending or not task_key or any(
        field["type"] not in ("auto", "fixed")
        and (not (slot := slots.get(field["key"])) or slot.status != "valid" or slot.value is None)
        for field in schema
    )
    intent = slots.get("intent_id")
    needs_id = revising or (not missing and not (intent and intent.status == "valid" and intent.value))
    if revising:
        phase = "collecting" if missing else "confirming"
    elif missing and (mode_changed or pending) and phase == "confirming":
        phase = "collecting"
    elif not missing and phase not in ("blocked_hard", "blocked_soft", "confirming", "done"):
        phase = "confirming"
    return DraftProgress(phase, pending, needs_id)


def constraint_scope(phase, missing, changed):
    """During soft-warning review only recheck changed fields; a hard block needs a full preview."""
    if missing:
        return changed, "interactive"
    return (changed if phase == "blocked_soft" else set(_PREVIEW_FIELDS)), "preview"


def record_review(review, unresolved, diagnostics):
    """Keep the pending item for recovery and emit its explanation once in this turn."""
    unresolved.append(review)
    if review["message"] not in diagnostics:
        diagnostics.append(review["message"])
