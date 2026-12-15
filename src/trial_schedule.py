"""Bound planned work orders to the current managed trial's lifetime."""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta


from src.simulated_time import get_current_datetime
from src.task_time import BEIJING_TZ, task_instant


TRIAL_END_HEADER = "X-SEAgent-Trial-Ends-At"
_TRIAL_END = ContextVar("managed_trial_end", default=None)
REVIEW_WINDOW = timedelta(minutes=1)


@contextmanager
def trial_schedule_window(value):
    if value is None:
        yield
        return
    deadline = task_instant(value)
    token = _TRIAL_END.set(deadline)
    try:
        yield
    finally:
        _TRIAL_END.reset(token)


def plan_beyond_trial(value):
    deadline = _TRIAL_END.get()
    if deadline is None or not isinstance(value, str) or not value.strip():
        return None
    try:
        start = task_instant(value)
    except ValueError:
        return None
    latest = deadline - REVIEW_WINDOW
    if start > task_instant(get_current_datetime()) and start > latest:
        return latest.astimezone(BEIJING_TZ)
    return None
