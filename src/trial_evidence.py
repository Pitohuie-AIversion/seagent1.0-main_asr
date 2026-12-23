"""Keep original submissions and outcomes in the private trial directory."""

from contextlib import closing, contextmanager
from heapq import nsmallest
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile

from src import decision_trace
from src.draft_journal import CheckpointUncertain, StorageFailure
from src.trial_diagnostics import timestamp


TRIAL_REQUEST_HEADER = "X-SEAgent-Trial-Request"
REQUEST_ID = re.compile(r"req_[0-9a-f]{16}\Z")
ROUTES = {"api/chat": "chat", "api/asr": "asr"}
PAGE_SIZE = 50
LOGGER = logging.getLogger(__name__)
STORAGE_ERRORS = (OSError, sqlite3.Error, TypeError, ValueError)
DRAFT_COLUMNS = {"before": "draft_before", "after": "draft_after"}
PATCH_FIELDS = {"finished_at", "status", "result", "decision", *DRAFT_COLUMNS.values()}


# Cursors are advisory. Recovery is safe to repeat after a concurrent scan or restart.
_scan_positions: dict[Path, str] = {}


def pending_batch(directory, limit):
    cursor = _scan_positions.get(directory, "")
    batch = nsmallest(limit, directory.glob("*.json"), key=lambda path: (path.name <= cursor, path.name))
    if batch and len(batch) == limit:
        _scan_positions[directory] = batch[-1].name
    else:
        _scan_positions.pop(directory, None)
    return batch


def atomic_bytes(path, value, *, replace=True):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(value)
            file.flush()
            os.fsync(file.fileno())
            if replace:
                os.replace(temporary, path)
            else:
                # Publish only if no concurrent writer has already supplied the receipt.
                os.link(temporary, path)
            fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            temporary.unlink(missing_ok=True)


class TrialEvidence:
    def __init__(self, directory):
        self.path = Path(directory) / "turns.sqlite3"
        self.pending = self.path.parent / "turns_pending"

    def connect(self):
        return sqlite3.connect(self.path, timeout=0.25)

    @contextmanager
    def _write(self):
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
                    draft_after TEXT,
                    decision TEXT
                )
            """)
            yield connection

    @staticmethod
    def _insert(connection, request_id, record, audio):
        connection.execute("""
            INSERT INTO turns (request_id, kind, received_at, submission, audio) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(request_id) DO NOTHING
        """, (request_id, record["kind"], record["received_at"],
              json.dumps(record["submission"], ensure_ascii=False), audio))

    @staticmethod
    def _update(connection, request_id, values):
        if not values or any(key not in PATCH_FIELDS for key in values):
            raise ValueError("invalid evidence patch")
        # Old archives stay readable without a write. Migrate only when a
        # decision arrives, including when recovering a staged record.
        if "decision" in values and not TrialEvidence._has_decision(connection):
            connection.execute("ALTER TABLE turns ADD COLUMN decision TEXT")
        assignments = ", ".join(f"{key} = ?" for key in values)
        return connection.execute(
            f"UPDATE turns SET {assignments} WHERE request_id = ?", (*values.values(), request_id),
        ).rowcount

    @staticmethod
    def _has_decision(connection):
        return any(row[1] == "decision" for row in connection.execute("PRAGMA table_info(turns)"))

    def _json_write(self, request_id, chunk, value):
        atomic_bytes(self.pending / request_id / chunk, json.dumps(value, ensure_ascii=False).encode())

    @staticmethod
    def _json_read(path):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def begin(self, request_id, kind, submission, audio=None):
        record = {"kind": kind, "received_at": timestamp(), "submission": submission, "has_audio": audio is not None}
        try:
            with self._write() as connection:
                self._insert(connection, request_id, record, audio)
        except STORAGE_ERRORS:
            if audio is not None:
                atomic_bytes(self.pending / request_id / "audio", audio)
            self._json_write(request_id, "input.json", record)

    def _write_patch(self, request_id, chunk, values):
        try:
            with self._write() as connection:
                if self._update(connection, request_id, values):
                    return
        except STORAGE_ERRORS:
            pass
        self._json_write(request_id, chunk, values)

    def finish(self, request_id, status, result):
        self._write_patch(request_id, "result.json", {
            "finished_at": timestamp(), "status": status, "result": json.dumps(result, ensure_ascii=False),
        })

    def capture_draft(self, request_id, column, manager, session_id):
        snapshot = {
            "session_id": session_id, "phase": manager.phase, "mode": manager.mode,
            "state": dict(manager.task_state), "collected": manager._last_built_json,
        }
        encoded = json.dumps(snapshot, ensure_ascii=False, default=str)
        self.write_draft(request_id, column, encoded)
        return encoded

    def write_draft(self, request_id, column, encoded):
        self._write_patch(request_id, f"{column}.json", {DRAFT_COLUMNS[column]: encoded})

    @staticmethod
    def decode(row):
        record = dict(row)
        for field in ("submission", "result", "draft_before", "draft_after"):
            if isinstance(record.get(field), str):
                record[field] = json.loads(record[field])
        if isinstance(record.get("decision"), str):
            try:
                record["decision"] = json.loads(record["decision"])
            except ValueError:
                LOGGER.warning("Malformed trial decision for %s", record.get("request_id"))
                record["decision"] = None
        trace = record.get("decision")
        if trace is not None and (not isinstance(trace, dict) or trace.get("request_id") != record["request_id"]):
            record["decision"] = None
        return record

    def _parts(self, request_id):
        path = self.pending / request_id
        original = self._json_read(path / "input.json")
        chunks = {}
        for name in ("result.json", "before.json", "after.json", "decision.json"):
            value = self._json_read(path / name)
            if value is not None:
                chunks[name] = value
        return original, chunks

    def recover(self, limit=10):
        directories = dict.fromkeys(piece.parent for piece in self.pending.glob("req_*/*.json"))
        cursor = _scan_positions.get(self.pending, "")
        batch = nsmallest(limit, directories, key=lambda path: (path.name <= cursor, path.name))
        for path in batch:
            _scan_positions[self.pending] = path.name
            request_id = path.name
            if not REQUEST_ID.fullmatch(request_id):
                continue
            try:
                input_data, chunks = self._parts(request_id)
                if not input_data and not chunks:
                    continue
                with self._write() as connection:
                    if input_data:
                        audio = (path / "audio").read_bytes() if input_data["has_audio"] else None
                        self._insert(connection, request_id, input_data, audio)
                    recovered = [name for name, values in chunks.items()
                                 if self._update(connection, request_id, values)]
                if input_data:
                    (path / "input.json").unlink(missing_ok=True)
                    (path / "audio").unlink(missing_ok=True)
                for name in recovered:
                    (path / name).unlink(missing_ok=True)
            except sqlite3.OperationalError:
                # This database is shared by all staged turns. Do not pay a lock timeout per item.
                break
            except (*STORAGE_ERRORS, KeyError, AttributeError):
                # Leave all durable staged pieces available to the operator and retry later.
                continue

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

    def pending_inputs(self):
        return {path.parent.name for path in self.pending.glob("req_*/input.json") if REQUEST_ID.fullmatch(path.parent.name)}

    def pending_requests(self):
        return {path.parent.name for path in self.pending.glob("req_*/*.json")
                if REQUEST_ID.fullmatch(path.parent.name)}

    def staged_originals(self):
        records = []
        for request_id in self.pending_inputs():
            try:
                original, chunks = self._parts(request_id)
                if original:
                    records.append({
                        "request_id": request_id, "kind": original["kind"],
                        "received_at": original["received_at"],
                        "status": chunks.get("result.json", {}).get("status"),
                    })
            except (*STORAGE_ERRORS, KeyError):
                LOGGER.warning("Unable to read staged original for %s", request_id)
        return sorted(records, key=lambda record: record["received_at"], reverse=True)

    def coverage_ids(self):
        original = self.pending_inputs()
        outcomes = {path.parent.name for path in self.pending.glob("req_*/result.json")
                    if REQUEST_ID.fullmatch(path.parent.name)}
        readable = True
        if self.path.is_file():
            try:
                with closing(self.connect()) as connection:
                    rows = connection.execute("SELECT request_id, status FROM turns").fetchall()
                original.update(row[0] for row in rows)
                outcomes.update(row[0] for row in rows if row[1] is not None)
            except (OSError, sqlite3.Error):
                readable = False
        return original, outcomes, readable

    def contains(self, request_id):
        if not REQUEST_ID.fullmatch(request_id):
            return False
        if (self.pending / request_id / "input.json").is_file():
            return True
        if not self.path.is_file():
            return False
        with closing(self.connect()) as connection:
            return connection.execute("SELECT 1 FROM turns WHERE request_id = ?", (request_id,)).fetchone() is not None

    def get(self, request_id):
        if not REQUEST_ID.fullmatch(request_id):
            return None
        staged, chunks = self._parts(request_id)
        record = None
        if self.path.is_file():
            try:
                with closing(self.connect()) as connection:
                    connection.row_factory = sqlite3.Row
                    decision = "decision" if self._has_decision(connection) else "NULL AS decision"
                    row = connection.execute(f"""
                        SELECT request_id, kind, received_at, submission, audio IS NOT NULL AS has_audio, status,
                               finished_at, result, draft_before, draft_after, {decision}
                        FROM turns WHERE request_id = ?
                    """, (request_id,)).fetchone()
                record = dict(row) if row is not None else None
            except sqlite3.Error:
                if staged is None:
                    raise
        if record is None and staged:
            record = dict(staged, request_id=request_id, status=None, result=None,
                          finished_at=None, draft_before=None, draft_after=None)
        if record:
            for values in chunks.values():
                record.update(values)
            return self.decode(record)
        return None

    def audio(self, request_id):
        if not REQUEST_ID.fullmatch(request_id):
            return None
        try:
            return (self.pending / request_id / "audio").read_bytes()
        except FileNotFoundError:
            pass
        if not self.path.is_file():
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

    def capture(phase, *, rolled_back=False):
        try:
            if rolled_back:
                # Never reconstruct from the discarded, already-mutated manager.
                if before is not None:
                    evidence.write_draft(request_id, phase, before)
                return
            return evidence.capture_draft(request_id, phase, manager, session_id)
        except STORAGE_ERRORS:
            LOGGER.error("Trial draft evidence missing (%s) for %s", phase, request_id)

    before = capture("before")
    previous = decision_trace.snapshot(manager)
    failure = "failed"
    with decision_trace.observe(request_id, manager) as trace:
        try:
            yield
            failure = None
        except CheckpointUncertain:
            failure = "unverified"
            raise
        except StorageFailure:
            failure = "rolled_back"
            raise
        finally:
            if failure != "unverified":
                capture("after", rolled_back=failure == "rolled_back")
            try:
                decision_trace.finish(trace, manager, previous, failure)
                evidence._write_patch(request_id, "decision.json", {"decision": json.dumps(trace)})
            except Exception as exc:
                # A diagnostic cannot undo a committed edit or mask the primary error.
                LOGGER.error("Decision unavailable for %s (%s)", request_id, type(exc).__name__)
