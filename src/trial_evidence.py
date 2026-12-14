"""Keep original submissions and outcomes in the private trial directory."""

from contextlib import closing, contextmanager
import json
import logging
import os
from pathlib import Path
import re
import sqlite3

from src.trial_diagnostics import timestamp


TRIAL_REQUEST_HEADER = "X-SEAgent-Trial-Request"
REQUEST_ID = re.compile(r"req_[0-9a-f]{16}\Z")
ROUTES = {"api/chat": "chat", "api/asr": "asr"}
PAGE_SIZE = 50
LOGGER = logging.getLogger(__name__)


class TrialEvidence:
    def __init__(self, directory):
        self.path = Path(directory) / "turns.sqlite3"

    def connect(self):
        return sqlite3.connect(self.path, timeout=1)

    def begin(self, request_id, kind, submission, audio=None):
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        with closing(self.connect()) as connection, connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS turns (
                    request_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    submission TEXT NOT NULL,
                    audio BLOB,
                    finished_at TEXT,
                    status INTEGER,
                    result TEXT,
                    draft_before TEXT,
                    draft_after TEXT
                )
            """)
            connection.execute(
                "INSERT INTO turns (request_id, kind, received_at, submission, audio) VALUES (?, ?, ?, ?, ?)",
                (request_id, kind, timestamp(), json.dumps(submission, ensure_ascii=False), audio),
            )

    def finish(self, request_id, status, result):
        with closing(self.connect()) as connection, connection:
            connection.execute(
                "UPDATE turns SET finished_at = ?, status = ?, result = ? WHERE request_id = ?",
                (timestamp(), status, json.dumps(result, ensure_ascii=False), request_id),
            )

    def capture_draft(self, request_id, column, manager, session_id):
        if not self.path.is_file():
            return
        try:
            snapshot = {
                "session_id": session_id, "phase": manager.phase, "mode": manager.mode,
                "state": dict(manager.task_state), "collected": manager._last_built_json,
            }
            # Column names are internal and cannot come from a request.
            statement = {
                "before": "UPDATE turns SET draft_before = ? WHERE request_id = ?",
                "after": "UPDATE turns SET draft_after = ? WHERE request_id = ?",
            }[column]
            with closing(self.connect()) as connection, connection:
                connection.execute(statement, (json.dumps(snapshot, ensure_ascii=False, default=str), request_id))
        except (OSError, sqlite3.Error, TypeError, ValueError):
            LOGGER.warning("Could not capture trial draft (%s) for %s", column, request_id)

    @staticmethod
    def decode(row):
        record = dict(row)
        for field in ("submission", "result", "draft_before", "draft_after"):
            if record.get(field) is not None:
                record[field] = json.loads(record[field])
        return record

    def page(self, before):
        if not self.path.is_file():
            return [], None
        with closing(self.connect()) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute("""
                SELECT rowid, request_id, kind, received_at, status FROM turns
                WHERE (? IS NULL OR rowid < ?) ORDER BY rowid DESC LIMIT ?
            """, (before, before, PAGE_SIZE + 1)).fetchall()
        return rows[:PAGE_SIZE], rows[PAGE_SIZE - 1]["rowid"] if len(rows) > PAGE_SIZE else None

    def contains(self, request_id):
        if not REQUEST_ID.fullmatch(request_id) or not self.path.is_file():
            return False
        with closing(self.connect()) as connection:
            return connection.execute("SELECT 1 FROM turns WHERE request_id = ?", (request_id,)).fetchone() is not None

    def get(self, request_id):
        if not REQUEST_ID.fullmatch(request_id) or not self.path.is_file():
            return None
        with closing(self.connect()) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute("""
                SELECT request_id, kind, received_at, submission, audio IS NOT NULL AS has_audio, status,
                       finished_at, result, draft_before, draft_after
                FROM turns WHERE request_id = ?
            """, (request_id,)).fetchone()
        return self.decode(row) if row is not None else None

    def audio(self, request_id):
        if not REQUEST_ID.fullmatch(request_id) or not self.path.is_file():
            return None
        with closing(self.connect()) as connection:
            row = connection.execute(
                "SELECT audio FROM turns WHERE request_id = ? AND kind = 'asr'", (request_id,),
            ).fetchone()
        return row[0] if row else None


@contextmanager
def capture_trial_draft(directory, request_id, manager, session_id):
    if not directory or not REQUEST_ID.fullmatch(request_id or ""):
        yield
        return
    evidence = TrialEvidence(directory)
    evidence.capture_draft(request_id, "before", manager, session_id)
    try:
        yield
    finally:
        evidence.capture_draft(request_id, "after", manager, session_id)
