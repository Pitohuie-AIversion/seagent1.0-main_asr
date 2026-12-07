"""Durable handoff records for authorized TaskIntent artifacts."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .id_sequence import validate_intent_id


class DispatchStateError(RuntimeError):
    """The archived intent cannot safely enter the transport."""


class DispatchOutcomeUnknown(DispatchStateError):
    """Bytes may have been sent. A second send is unsafe."""


class DispatchArchiveUnconfirmed(DispatchStateError):
    """The final archive has no durable confirmation."""


class DispatchPreflightBlocked(DispatchStateError):
    """The task or its validation snapshot must be refreshed before sending."""


def _intent_digest(intent: dict) -> str:
    canonical = json.dumps(intent, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(canonical.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DispatchJournal:
    def __init__(self, task_dir: Path):
        self.path = Path(task_dir) / ".dispatch.sqlite3"

    @contextmanager
    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA synchronous = FULL")
                db.execute("""
                    CREATE TABLE IF NOT EXISTS dispatch (
                        intent_id TEXT PRIMARY KEY, digest TEXT NOT NULL,
                        task_id INTEGER UNIQUE, task_type INTEGER, gateway TEXT,
                        state TEXT NOT NULL CHECK(state IN ('PENDING','SENDING','SENT','UNKNOWN','CONFIRMED')),
                        updated_at TEXT NOT NULL, error TEXT
                    )
                """)
                # A separate table preserves P3 receipts without trusting its legacy pending rows.
                db.execute("""
                    CREATE TABLE IF NOT EXISTS dispatch_archives (
                        intent_id TEXT PRIMARY KEY NOT NULL, digest TEXT NOT NULL
                    )
                """)
                yield db
        except sqlite3.Error as exc:
            raise DispatchStateError("无法安全读写下发记录，请检查任务目录") from exc

    @staticmethod
    def _fetch(db, intent_id: str) -> dict | None:
        row = db.execute("""
            SELECT dispatch.*, dispatch_archives.intent_id IS NOT NULL AS archive_confirmed
            FROM dispatch LEFT JOIN dispatch_archives USING (intent_id, digest)
            WHERE dispatch.intent_id = ?
        """, (intent_id,)).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def _matching_record(db, intent: dict) -> dict:
        record = DispatchJournal._fetch(db, intent.get("intent_id"))
        if record is None:
            raise DispatchArchiveUnconfirmed("工单缺少可信的归档或下发记录，请先人工核查")
        if record["digest"] != _intent_digest(intent):
            raise DispatchStateError("工单内容与已登记的下发记录不一致")
        return record

    def register_archived(self, intent: dict) -> None:
        """Record the archive only after the file and its directory have been synced."""
        intent_id = intent.get("intent_id")
        if not validate_intent_id(intent_id):
            raise DispatchStateError("下发登记要求有效的正式 intent_id")
        digest = _intent_digest(intent)
        with self._db() as db:
            db.execute("""
                INSERT INTO dispatch (intent_id, digest, state, updated_at)
                VALUES (?, ?, 'PENDING', ?) ON CONFLICT(intent_id) DO NOTHING
            """, (intent_id, digest, _now()))
            db.execute("""
                UPDATE dispatch SET digest = ?, updated_at = ?
                WHERE intent_id = ? AND state = 'PENDING' AND task_id IS NULL AND digest != ?
                  AND NOT EXISTS (
                    SELECT 1 FROM dispatch_archives WHERE dispatch_archives.intent_id = dispatch.intent_id
                  )
            """, (digest, _now(), intent_id, digest))
            record = self._matching_record(db, intent)
            if record["state"] != "PENDING" or record["task_id"] is not None:
                raise DispatchStateError("该编号已有下发记录，请先人工核查")
            db.execute("""
                INSERT INTO dispatch_archives (intent_id, digest)
                VALUES (?, ?) ON CONFLICT(intent_id) DO NOTHING
            """, (intent_id, digest))
            if not self._matching_record(db, intent)["archive_confirmed"]:
                raise DispatchArchiveUnconfirmed("工单归档确认与已登记内容不一致，请先人工核查")

    def get(self, intent: dict) -> dict | None:
        if not self.path.exists():
            return None
        with self._db() as db:
            if self._fetch(db, intent.get("intent_id")) is None:
                return None
            return self._matching_record(db, intent)

    def reserve(self, intent: dict, task_type: int, generate_id) -> dict:
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            record = self._matching_record(db, intent)
            if record["state"] == "PENDING" and not record["archive_confirmed"]:
                raise DispatchArchiveUnconfirmed("工单缺少可信的归档确认，请先人工核查")
            if record["task_id"] is None:
                task_id = generate_id()
                db.execute("UPDATE dispatch SET task_id = ?, task_type = ?, updated_at = ? WHERE intent_id = ?",
                           (task_id, task_type, _now(), record["intent_id"]))
                record.update(task_id=task_id, task_type=task_type)
            return record

    def begin(self, intent_id: str, gateway: str) -> None:
        with self._db() as db:
            changed = db.execute("""
                UPDATE dispatch SET state = 'SENDING', gateway = ?, updated_at = ?, error = NULL
                WHERE intent_id = ? AND state = 'PENDING' AND task_id IS NOT NULL
                  AND EXISTS (
                    SELECT 1 FROM dispatch_archives
                    WHERE dispatch_archives.intent_id = dispatch.intent_id AND dispatch_archives.digest = dispatch.digest
                  )
            """, (gateway, _now(), intent_id)).rowcount
            if changed != 1:
                raise DispatchOutcomeUnknown("另一进程已取得下发权，请查询现有任务状态")

    def note_preflight_failure(self, intent_id: str, error: str) -> None:
        with self._db() as db:
            db.execute("UPDATE dispatch SET error = ?, updated_at = ? WHERE intent_id = ? AND state = 'PENDING'",
                       (error, _now(), intent_id))

    def finish(self, intent_id: str, *, sent: bool, error: str | None = None) -> None:
        with self._db() as db:
            db.execute("""
                UPDATE dispatch SET state = ?, error = ?, updated_at = ?
                WHERE intent_id = ? AND state = 'SENDING'
            """, ("SENT" if sent else "UNKNOWN", error, _now(), intent_id))

    def reconcile(self, gateway: str, observed_tasks: list[tuple[int, int]]) -> None:
        if not self.path.exists() or not observed_tasks:
            return
        with self._db() as db:
            db.executemany("""
                UPDATE dispatch SET state = 'CONFIRMED', updated_at = ?, error = NULL
                WHERE gateway = ? AND task_id = ? AND task_type = ? AND state IN ('SENDING','SENT','UNKNOWN')
            """, [(_now(), gateway, task_id, task_type) for task_id, task_type in observed_tasks])

    def records(self) -> list[dict]:
        if not self.path.exists():
            return []
        with self._db() as db:
            return [dict(row) for row in db.execute("SELECT * FROM dispatch WHERE task_id IS NOT NULL ORDER BY task_id")]
