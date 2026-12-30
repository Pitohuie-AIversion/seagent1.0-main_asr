"""Bind HTTP publication to the business parameters displayed for review."""

from contextlib import contextmanager
from contextvars import ContextVar

from .dispatch_journal import intent_digest


class DraftChanged(Exception):
    pass


class WarningsChanged(Exception):
    pass


_review = ContextVar("publication_review", default=None)


def draft_version(manager):
    """Expose a monotonic UI revision without rebinding telemetry validation to UI decisions."""
    decisions = getattr(manager, "_decision_revision", 0)
    return manager.slot_store.version + (decisions if type(decisions) is int else 0)


def has_conflict(manager):
    slots = getattr(getattr(manager, "slot_store", None), "slots", {})
    return any(slot.status == "conflict" for slot in slots.values())


def missing_required(manager):
    """Recheck live slots even when a restored draft is already in confirming."""
    key = manager.task_state.get("task_type_key")
    if not key:
        return [{"key": "task_type", "label": "任务类型"}]
    schema = manager.builder.get_schema(key, manager.mode)
    required = [field for field in schema if field.get("type") not in ("auto", "fixed")]
    if not required:
        return [{"key": "task_type", "label": "任务类型"}]
    return manager.slot_store.get_missing_slots(required)


def publication_token(manager, session_id):
    if has_conflict(manager) or getattr(manager, "_field_anomaly_report", None):
        return None
    if isinstance(getattr(manager, "archive_review_id", None), str):
        return None
    if manager.phase == "blocked_soft":
        # Bind the review to what changed for the user, not the sampling clock.
        warnings = [v.to_dict() for v in manager._blocking_violations if v.severity == "soft"]
        if not warnings:
            return None
        return intent_digest({
            "session": session_id, "mode": manager.mode, "version": draft_version(manager),
            "task": manager.task_state, "warnings": sorted(warnings, key=intent_digest),
        })
    if manager.phase != "confirming" or missing_required(manager):
        return None
    # Sampling timestamps and telemetry versions belong to the final safety checks.
    return intent_digest({
        "session": session_id, "mode": manager.mode, "version": draft_version(manager),
        "task": manager.task_state, "parameters": manager._last_built_json,
    })


@contextmanager
def publication_review(session_id, supplied):
    token = _review.set((session_id, supplied))
    try:
        yield
    finally:
        _review.reset(token)


def verify_publication_review(manager):
    review = _review.get()
    if review is not None:
        session_id, supplied = review
        if not supplied or supplied != publication_token(manager, session_id):
            raise DraftChanged


def verify_warning_review(manager):
    """Refresh under the chat lock before acknowledging any member of the set."""
    review = _review.get()
    if review is None:
        return
    session_id, supplied = review
    manager.refresh_external_state_constraints()
    if (manager.phase != "blocked_soft" or not supplied
            or supplied != publication_token(manager, session_id)):
        raise WarningsChanged
    return manager.slot_store.validation_result
