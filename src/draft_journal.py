"""Per-trial durable draft checkpoint and idempotent turn receipts."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3

from .chat_turns import TurnConflict


class StorageFailure(Exception):
    """A draft could not be read or committed."""


def enabled():
    return bool(os.environ.get("SEAGENT_DRAFT_DB"))


@contextmanager
def database():
    path = Path(os.environ["SEAGENT_DRAFT_DB"])
    try:
        with closing(sqlite3.connect(path, timeout=3)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS drafts (sid TEXT PRIMARY KEY, seq INTEGER, snapshot TEXT)")
            db.execute("""CREATE TABLE IF NOT EXISTS turns (
                scope TEXT, turn TEXT, digest BLOB, sid TEXT, request TEXT, receipt TEXT,
                PRIMARY KEY(scope, turn), UNIQUE(sid, request))""")
            yield db
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        raise StorageFailure("Draft storage unavailable") from exc


def read(sid):
    with database() as db:
        row = db.execute("SELECT seq,snapshot FROM drafts WHERE sid=?", (sid,)).fetchone()
        if not row:
            return None
        if row[1] is None:
            return False
        return row[0], json.loads(row[1])


def persist(manager, snapshot, ticket, receipt):
    """Compare and advance the checkpoint and insert its receipt in one transaction."""
    sid = manager.session_id
    seq = getattr(manager, "_journal_seq", 0)
    with database() as db:
        data = json.dumps(snapshot, ensure_ascii=False, allow_nan=False)
        if seq:
            changed = db.execute("UPDATE drafts SET seq=seq+1,snapshot=? WHERE sid=? AND seq=? AND snapshot IS NOT NULL",
                                 (data, sid, seq)).rowcount
        else:
            changed = db.execute("INSERT OR IGNORE INTO drafts VALUES (?,1,?)", (sid, data)).rowcount
        if not changed:
            raise StorageFailure("Concurrent draft change")
        if receipt:
            (scope, turn), digest = ticket or ((sid, None), None)
            db.execute("INSERT INTO turns VALUES (?,?,?,?,?,?)",
                       (scope or "", turn, digest, sid, receipt["request_id"],
                        json.dumps(receipt, ensure_ascii=False, allow_nan=False)))
    manager._journal_seq = seq + 1


def replay(ticket):
    (scope, turn), digest = ticket
    with database() as db:
        row = db.execute("SELECT digest,sid,receipt FROM turns WHERE scope=? AND turn=?",
                         (scope or "", turn)).fetchone()
        if not row:
            return None
        if row[2] is None:
            raise TurnConflict("原会话已经结束，请重新开始。")
        if row[0] != digest:
            raise TurnConflict("本轮消息内容或会话已变化，请核对当前草稿。")
        receipt = json.loads(row[2])
        return {"session_id": row[1], "turn_result": receipt, "reply": receipt["reply"],
                "edit_request_id": receipt["request_id"]}


def lookup(sid, request_id):
    with database() as db:
        row = db.execute("""SELECT receipt FROM turns JOIN drafts USING(sid)
                          WHERE sid=? AND request=? AND snapshot IS NOT NULL""", (sid, request_id)).fetchone()
        return json.loads(row[0]) if row else None


def discard(sid):
    # Tombstones also invalidate delayed retries after a worker restart.
    with database() as db:
        db.execute("INSERT OR REPLACE INTO drafts VALUES (?,0,NULL)", (sid,))
        db.execute("UPDATE turns SET receipt=NULL WHERE sid=?", (sid,))
