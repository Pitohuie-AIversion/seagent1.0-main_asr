"""Per-trial durable draft checkpoint and idempotent turn receipts."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3

from .chat_turns import TurnConflict


class StorageFailure(Exception):
    """A draft could not be read or committed."""


class CheckpointUncertain(StorageFailure):
    """The commit could not be verified. Do not report a confirmed rollback."""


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
            db.execute("""CREATE TABLE IF NOT EXISTS draft_operations (
                request TEXT PRIMARY KEY, proof TEXT NOT NULL)""")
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


def persist(manager, snapshot, ticket, receipt, proof=None, *, finish_control=False):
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
        if finish_control:
            _finish_reserved(db, ticket, receipt)
        elif receipt:
            (scope, turn), digest = ticket or ((sid, None), None)
            db.execute("INSERT INTO turns VALUES (?,?,?,?,?,?)",
                       (scope or "", turn, digest, sid, receipt["request_id"],
                        json.dumps(receipt, ensure_ascii=False, allow_nan=False)))
        # Unlike the replay payload, a redacted operation must survive session reset.
        if proof:
            db.execute("INSERT INTO draft_operations VALUES (?,?)",
                       (proof["request_id"], json.dumps(proof, allow_nan=False)))
    manager._journal_seq = seq + 1


def operation_proofs(directory, requests):
    """Read only this trial's redacted proofs, including after a worker restart."""
    path = Path(directory) / "runtime" / "drafts.sqlite3"
    if not requests or not path.is_file():
        return {}
    proofs = {}
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
            if not db.execute("PRAGMA table_info(draft_operations)").fetchone():
                return {}  # Trials predating durable edit proofs.
            ids = list(requests)
            for i in range(0, len(ids), 500):
                batch = ids[i:i + 500]
                marks = ",".join("?" for _ in batch)
                for rid, data in db.execute(
                    f"SELECT request,proof FROM draft_operations WHERE request IN ({marks})", batch
                ):
                    proof = json.loads(data)
                    if not isinstance(proof, dict) or proof.get("request_id") != rid:
                        raise ValueError("Invalid draft operation")
                    proofs[rid] = proof
    except sqlite3.Error as exc:
        raise OSError("Draft operations temporarily unavailable") from exc
    return proofs


def _finish_reserved(db, ticket, receipt):
    (sid, turn), digest = ticket
    changed = db.execute("""UPDATE turns SET receipt=? WHERE scope=? AND turn=?
                          AND digest=? AND sid=? AND request=? AND receipt IS NOT NULL""",
                         (json.dumps(receipt), sid, turn, digest, sid, receipt["request_id"])).rowcount
    if not changed:
        raise StorageFailure("Control reservation changed")


def finish_control_only(ticket, receipt, proof):
    """If a full session checkpoint failed, preserve the original result without replacing a newer session."""
    with database() as db:
        _finish_reserved(db, ticket, receipt)
        if proof:
            db.execute("INSERT INTO draft_operations VALUES (?,?)",
                       (proof["request_id"], json.dumps(proof)))


def reserve_control(ticket, fallback):
    """Before any side effect, make retries read-only even if the process stops mid-call."""
    (sid, turn), digest = ticket
    with database() as db:
        if not db.execute("INSERT OR IGNORE INTO turns VALUES (?,?,?,?,?,?)",
                          (sid, turn, digest, sid, fallback["request_id"], json.dumps(fallback))).rowcount:
            raise TurnConflict("本轮控制已有记录，请核对原请求。")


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
        if receipt.get("ros2_control"):
            return {"session_id": row[1], **receipt}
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


def persist_turn(manager, ticket, receipt, proof):
    """After an ambiguous acknowledgement, trust only this exact committed turn."""
    sequence = getattr(manager, "_journal_seq", 0) + 1
    checkpoint = {
        "snapshot": manager.export_snapshot(),
        "decision_revision": manager._decision_revision,
        "previous": getattr(manager, "_previous_session_id", None),
        "last_turn_result": receipt,
    }
    try:
        persist(manager, checkpoint, ticket, receipt, proof)
    except StorageFailure:
        if not ticket or not receipt:
            raise
        (scope, turn), digest = ticket
        try:
            with database() as db:
                row = db.execute(
                    """SELECT seq,receipt,snapshot FROM turns JOIN drafts USING(sid)
                       WHERE scope=? AND turn=? AND digest=? AND sid=? AND request=?""",
                    (scope or "", turn, digest, manager.session_id, receipt["request_id"]),
                ).fetchone()
                matches = (row and row[0] == sequence and row[1] and row[2]
                           and json.loads(row[1]) == receipt and json.loads(row[2]) == checkpoint)
        except StorageFailure as exc:
            raise CheckpointUncertain("Cannot verify draft commit") from exc
        if not row:
            raise
        if not matches:
            raise CheckpointUncertain("Draft advanced or receipt differs")
        manager._journal_seq = sequence
