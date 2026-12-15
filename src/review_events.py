"""Find due work orders without attempting execution or delivering notifications."""

import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Event, Thread
from typing import Callable

from .dispatch_journal import DispatchJournal, DispatchStateError, intent_digest
from .review_schedule_index import schedule_times
from .ros_execution import ExecutionReviewRequired, check_schedule, task_time
from .task_intent_builder import load_published_intent, needs_runtime_validation
from .task_time import task_instant


logger = logging.getLogger(__name__)
REVIEW_SCAN_INTERVAL_SECONDS = 10
REVIEW_INDEX_BATCH_SIZE = 128
REVIEW_INDEX_RETRY_DELAY = timedelta(minutes=1)


def backfill_review_index(journal: DispatchJournal, task_schemas: dict, *, retry_now: datetime | None = None) -> tuple[int, int]:
    """Read and verify legacy archives outside write transactions, then index in batches."""
    now = datetime.now(timezone.utc) if retry_now is None else task_instant(retry_now)
    indexed = deferred = 0
    while batch := journal.review_index_batch(now, limit=REVIEW_INDEX_BATCH_SIZE):
        entries, retry_later = [], []
        for intent_id, digest in batch:
            try:
                intent = load_published_intent(intent_id, task_schemas, task_dir=journal.path.parent)
                if intent_digest(intent) != digest:
                    raise ValueError("归档指纹与已确认的下发记录不一致")
                entries.append((intent_id, digest, *schedule_times(intent)))
            except (OSError, ValueError, DispatchStateError) as exc:
                logger.warning("暂缓为工单 %s 建立到期索引：%s", intent_id, exc)
                retry_later.append((intent_id, digest))
        journal.complete_review_index_batch(entries, retry_later, now + REVIEW_INDEX_RETRY_DELAY)
        indexed += len(entries)
        deferred += len(retry_later)
    return indexed, deferred


def _due_intent(journal, task_schemas, now, intent_id):
    intent = load_published_intent(intent_id, task_schemas, task_dir=journal.path.parent)
    start = task_time(intent, "start")
    if start is None or not needs_runtime_validation(intent):
        return None
    check_schedule(intent, now)
    return intent, start, task_time(intent, "end")


def scan_due_reviews(journal: DispatchJournal, task_schemas: dict, now: datetime,
                     on_created: Callable[[str], None] | None = None) -> int:
    now = task_instant(now)
    backfill_review_index(journal, task_schemas)
    created = 0
    for intent_id in journal.indexed_review_candidates(now):
        try:
            due = _due_intent(journal, task_schemas, now, intent_id)
            if due and journal.record_review_due(*due):
                created += 1
                if on_created is not None:
                    on_created(intent_id)
        except ExecutionReviewRequired:
            continue
        except (OSError, ValueError, DispatchStateError):
            logger.warning("跳过无法核对的计划工单 %s，下一轮重试", intent_id, exc_info=True)
    return created


def compare_review_index(journal: DispatchJournal, task_schemas: dict, now: datetime) -> dict:
    """Compare the index with the old full scan, without writing reminders."""
    now = task_instant(now)
    expected, unreadable = set(), []
    for intent_id in journal.review_candidates():
        try:
            due = _due_intent(journal, task_schemas, now, intent_id)
            if due:
                journal.get(due[0])
                expected.add(intent_id)
        except ExecutionReviewRequired:
            continue
        except (OSError, ValueError, DispatchStateError):
            unreadable.append(intent_id)
    indexed = set(journal.indexed_review_candidates(now))
    return {"due": len(expected), "indexed_due": len(indexed), "missing": sorted(expected - indexed),
            "unexpected": sorted(indexed - expected), "unreadable": unreadable}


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
