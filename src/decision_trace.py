"""Request-local, private draft diagnostics. Never retain text or field values."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy

from .publication_review import draft_version

_FIELDS = frozenset({
    "task_type", "water_depth", "wellhead_id", "oilfield_name", "cable_type", "start_point",
    "end_point", "start_time", "end_time", "equipment_unit_id", "equipment_family",
    "equipment_type", "equipment_class", "payload",
})
_OPERATIONS = ("READ", "WRITE", "CONTROL", "CLARIFY")
_current = ContextVar("draft_decision_trace", default=None)


def _keys(fields):
    return sorted(_FIELDS.intersection(fields))


def snapshot(manager):
    return {k: deepcopy(v) for k, v in manager.task_state.items() if k in _FIELDS}


@contextmanager
def observe(request_id, manager):
    trace = dict(schema=1, request_id=request_id, before=draft_version(manager),
                 planner="not_called", effective="NONE", reason="not_routed",
                 requested=[], candidates=[], verified=[], review=[], checkpoint="not_confirmed")
    token = _current.set(trace)
    try:
        yield trace
    finally:
        _current.reset(token)


def planner(operation):
    trace = _current.get()
    if trace is not None:
        trace["planner"] = operation if operation in (*_OPERATIONS, "timeout", "unavailable") else "invalid"


def routed(route):
    trace = _current.get()
    if trace is None:
        return
    plan = route.interaction_plan
    operation = plan.operation if plan else route.interaction_type
    trace["effective"] = operation if operation in _OPERATIONS else "NONE"
    trace["reason"] = "router" if plan else "direct_answer"
    if plan and plan.request_scope in ("task", "mixed", "off_topic", "reported", "mixed_off_topic"):
        trace["scope"] = plan.request_scope


def candidates(items):
    trace = _current.get()
    if trace is not None:
        fields = (c.get("canonical_key") for c in items if isinstance(c, dict))
        trace["candidates"] = _keys(trace["candidates"] + [k for k in fields if isinstance(k, str)])


def depth(reason):
    """A fixed decision code only. No model fragments or user values."""
    trace = _current.get()
    if trace is not None:
        trace["depth_evidence"] = reason


def direct_read():
    trace = _current.get()
    if trace is not None:
        trace.update(effective="READ", reason="direct_answer")


def hold(reason):
    trace = _current.get()
    if trace is not None:
        trace.update(effective="HOLD", reason=reason)


def write(fields, *, form=False, device=False, tools=False, reason=None):
    trace = _current.get()
    if trace is None:
        return
    if not reason:
        if form:
            reason = "task_form"
        elif fields:
            reason = "explicit_parameters"
        elif device and tools:
            reason = "device_and_tools"
        elif device or tools:
            reason = "device" if device else "tools"
        else:
            reason = "draft_context"
    trace.update(effective="WRITE", reason=reason, requested=_keys(fields))


def checked(verified, review, *, device=None, points=(), timing=None, tools=False):
    trace = _current.get()
    if trace is not None:
        sources = dict.fromkeys(_keys(verified), "literal")
        sources.update(dict.fromkeys(_keys(points), "coordinates"))
        if device and (device.unit or device.models):
            sources["equipment_unit_id" if device.unit else "equipment_type"] = "catalog"
        if tools:
            sources["payload"] = "payload_catalog"
        if timing and not timing.issue:
            fields = (c.get("canonical_key") for c in timing.candidates if isinstance(c, dict))
            sources.update(dict.fromkeys(_keys(k for k in fields if isinstance(k, str)), "time"))
        trace.update(verified=sorted(sources), sources=sources, review=_keys(review))


def saved():
    trace = _current.get()
    if trace is not None:
        trace["checkpoint"] = "saved"


def finish(trace, manager, previous, failure):
    """Only a confirmed checkpoint can take precedence over a later delivery error."""
    if failure and trace["checkpoint"] != "saved":
        trace.update(checkpoint=failure, outcome=failure, changed=[],
                     after=trace["before"] if failure == "rolled_back" else None)
        return
    receipt = getattr(manager, "last_turn_result", None) or {}
    if receipt.get("request_id") != trace["request_id"]:
        receipt = {}
    current = manager.task_state
    changed = sorted(key for key in _FIELDS if previous.get(key) != current.get(key))
    outcome = receipt.get("outcome")
    if outcome not in ("committed", "partial", "unchanged", "needs_confirmation"):
        outcome = "modified" if changed else "no_field_change"
    trace.update(after=draft_version(manager), changed=changed, outcome=outcome,
                 unchanged=_keys(receipt.get("unchanged", {})), rejected=_keys(receipt.get("rejected", {})))
