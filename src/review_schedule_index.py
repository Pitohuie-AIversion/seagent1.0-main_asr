"""Rebuildable SQLite index of scheduled work orders registered in the archive."""

from .task_time import task_instant


def ensure_review_index(db, *, repair=False):
    installed = "SELECT 1 FROM sqlite_master WHERE type = 'trigger' AND name = 'enqueue_review_index'"
    if not repair and db.execute(installed).fetchone():
        return
    db.execute("BEGIN IMMEDIATE")
    db.execute("""
        CREATE TABLE IF NOT EXISTS execution_review_schedule (
            intent_id TEXT PRIMARY KEY NOT NULL, digest TEXT NOT NULL,
            scheduled_for TEXT, expires_at TEXT
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS execution_review_schedule_due
        ON execution_review_schedule(scheduled_for) WHERE scheduled_for IS NOT NULL
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS execution_review_index_queue (
            intent_id TEXT PRIMARY KEY NOT NULL, digest TEXT NOT NULL,
            retry_at TEXT NOT NULL DEFAULT ''
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS execution_review_index_queue_due
        ON execution_review_index_queue(retry_at, intent_id)
    """)
    db.execute("""
        CREATE TRIGGER IF NOT EXISTS enqueue_review_index AFTER INSERT ON dispatch_archives
        BEGIN
            INSERT INTO execution_review_index_queue (intent_id, digest) VALUES (NEW.intent_id, NEW.digest)
            ON CONFLICT(intent_id) DO UPDATE SET digest = excluded.digest, retry_at = '';
        END
    """)
    enqueue_missing_archives(db)


def enqueue_missing_archives(db):
    db.execute("""
        INSERT OR IGNORE INTO execution_review_index_queue (intent_id, digest)
        SELECT a.intent_id, a.digest FROM dispatch_archives AS a
        LEFT JOIN execution_review_schedule AS s USING (intent_id, digest)
        WHERE s.intent_id IS NULL
    """)


def schedule_times(intent):
    """Store a null start for an examined archive that cannot produce a reminder."""
    from .task_intent_builder import needs_runtime_validation

    times = intent.get("time") or {}
    if times.get("start") is None or not needs_runtime_validation(intent):
        return None, None

    from mcp.core.sealien_protocol import ProtocolValidationError, validate_valve_operation

    try:
        validate_valve_operation(intent)
    except ProtocolValidationError:
        return None, None
    start = task_instant(times["start"]).isoformat(timespec="microseconds")
    end = times.get("end")
    return start, task_instant(end).isoformat(timespec="microseconds") if end is not None else None


def write_review_index(db, entries):
    db.executemany("""
        INSERT INTO execution_review_schedule (intent_id, digest, scheduled_for, expires_at)
        SELECT intent_id, digest, ?, ? FROM dispatch_archives
        WHERE intent_id = ? AND digest = ?
        ON CONFLICT(intent_id) DO UPDATE SET digest = excluded.digest,
            scheduled_for = excluded.scheduled_for, expires_at = excluded.expires_at
    """, [(start, end, intent_id, digest) for intent_id, digest, start, end in entries])
    db.executemany("""
        DELETE FROM execution_review_index_queue WHERE intent_id = ? AND digest = ?
          AND EXISTS (SELECT 1 FROM execution_review_schedule AS s
                      WHERE s.intent_id = execution_review_index_queue.intent_id
                        AND s.digest = execution_review_index_queue.digest)
    """, [(intent_id, digest) for intent_id, digest, _, _ in entries])
