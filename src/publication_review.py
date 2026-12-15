"""Bind HTTP publication to the business parameters displayed for review."""

from contextlib import contextmanager
from contextvars import ContextVar

from .dispatch_journal import intent_digest


class DraftChanged(Exception):
    pass


_review = ContextVar("publication_review", default=None)


def publication_token(manager, session_id):
    if manager.phase != "confirming":
        return None
    # Sampling timestamps and telemetry versions belong to the final safety checks.
    return intent_digest({
        "session": session_id, "mode": manager.mode, "version": manager.slot_store.version,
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
