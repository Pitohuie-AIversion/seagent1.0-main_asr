"""Bound planned work orders to the current managed trial's lifetime."""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from zoneinfo import ZoneInfo


TRIAL_END_HEADER = "X-SEAgent-Trial-Ends-At"
_TRIAL_END = ContextVar("managed_trial_end", default=None)
BUSINESS_TZ = ZoneInfo("Asia/Shanghai")


@contextmanager
def trial_schedule_window(value):
    if value is None:
        yield
        return
    deadline = datetime.fromisoformat(value)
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
        start = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=BUSINESS_TZ)
    return deadline.astimezone(BUSINESS_TZ) if start >= deadline else None
