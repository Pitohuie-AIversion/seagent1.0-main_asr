"""Conversation references supplied to the read planner. No business actions live here."""
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import os

from . import decision_trace, worksheet_options
from .query_context import last_query_context, task_history

logger = logging.getLogger(__name__)
_decisions = ContextVar("pending_read_decisions", default=None)
_shadow = ContextVar("readonly_shadow", default=False)
_context = ContextVar("dialogue_read_context", default=None)


def capture(dm):
    row = worksheet_options.last_row(dm)
    prompt = row.get("option_prompt")
    fields = []
    if worksheet_options.current(dm, prompt):
        fields = prompt.get("fields", [prompt.get("field")])
        fields = [key for key in fields if isinstance(key, str)]
    menu = worksheet_options.visible_menu(dm)
    task = dm.task_state.get("task_type_key")
    schema = dm.builder.get_schema(task, dm.mode) if task and dm.phase not in {"done", "rejected"} else []
    # Capturing references must not open the fleet directory or resolve candidates.
    missing = dm.slot_store.get_missing_slots([f for f in schema if f.get("type") not in {"auto", "fixed"}])
    return dict(worksheet_options.binding(dm), phase=dm.phase, prompt_fields=fields,
                menu={key: menu[key] for key in ("id", "kind", "items")} if menu else None,
                task=task, filled_fields=[key for key, value in dm.task_state.items() if value is not None],
                missing_fields=[f["key"] for f in missing], deferred=sorted(dm.deferred_guidance),
                pending_jobs=[j.task for j in dm._job_choices], pending_fields=list(dm.pending_fields),
                pending_urgency=bool(dm._pending_urgency), knowledge=last_query_context(dm.conversation_history))


def in_shadow():
    return _shadow.get()


def current():
    return _context.get()


@contextmanager
def bound(dm):
    token = _context.set(capture(dm))
    pending = _decisions.set((dm.slot_store.version, dm._job_choices, dm.pending_fields,
                              dm._pending_urgency, dm._decision_revision))
    try:
        yield
    finally:
        _decisions.reset(pending)
        _context.reset(token)


def preserve_pending_for_read(dm):
    # The legacy write path tentatively consumes pending selections before calling the planner.
    saved = _decisions.get()
    ctx = current()
    if (saved and ctx["session"] == dm.session_id and ctx["draft"] == dm.task_state.get("internal_id")
            and dm.slot_store.version == saved[0]):
        dm._job_choices, dm.pending_fields, dm._pending_urgency, dm._decision_revision = saved[1:]


def shadow(dm, message, request_id):
    if os.environ.get("SEAGENT_SHADOW_READ_ROUTER") != "1":
        return None
    # The secondary plan only observes. Its diagnostics have a separate scope.
    shadow_token = _shadow.set(True)
    try:
        with bound(dm), decision_trace.observe(request_id, dm):
            route = dm.intent_router.route(message, task_history(dm.conversation_history), dm.task_state, phase=dm.phase)
    except Exception:
        logger.exception("Read-only shadow unavailable request_id=%s", request_id)
        return None
    finally:
        _shadow.reset(shadow_token)
    plan = route.interaction_plan
    return (plan.read_target or plan.query_intent or plan.operation) if plan else route.interaction_type


def compare(dm, request_id, prediction, before):
    if prediction is None:
        return
    row = worksheet_options.last_row(dm)
    menu = row.get("option_menu") or {}
    observed = menu.get("kind") or ("write_or_decision" if before != worksheet_options.binding(dm)["version"]
                                    else row.get("knowledge_relation") or "reply")
    logger.info("read_shadow request_id=%s proposed=%s observed=%s", request_id, prediction, observed)
