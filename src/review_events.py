"""Find due work orders without attempting execution or delivering notifications."""

import logging
from contextlib import contextmanager
from datetime import datetime
from threading import Event, Thread
from typing import Callable

from .dispatch_journal import DispatchJournal, DispatchStateError
from .ros_execution import ExecutionReviewRequired, check_schedule, task_time
from .task_intent_builder import load_published_intent, needs_runtime_validation


logger = logging.getLogger(__name__)
REVIEW_SCAN_INTERVAL_SECONDS = 10


def scan_due_reviews(journal: DispatchJournal, task_schemas: dict, now: datetime,
                     on_created: Callable[[str], None] | None = None) -> int:
    created = 0
    for intent_id in journal.review_candidates():
        try:
            intent = load_published_intent(intent_id, task_schemas)
            start = task_time(intent, "start")
            if start is None or not needs_runtime_validation(intent):
                continue
            check_schedule(intent, now)
            if journal.record_review_due(intent, start, task_time(intent, "end")):
                created += 1
                if on_created is not None:
                    on_created(intent_id)
        except ExecutionReviewRequired:
            continue
        except (OSError, ValueError, DispatchStateError):
            logger.warning("跳过无法核对的计划工单 %s，下一轮重试", intent_id, exc_info=True)
    return created


@contextmanager
def review_event_worker(scan: Callable[[], int]):
    stopped = Event()

    def poll():
        while not stopped.is_set():
            try:
                scan()
            except Exception:
                logger.exception("工单到期扫描失败，下一轮重试")
            stopped.wait(REVIEW_SCAN_INTERVAL_SECONDS)

    thread = Thread(target=poll, name="execution-review-events", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join(timeout=2)
