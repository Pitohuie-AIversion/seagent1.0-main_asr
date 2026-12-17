"""Per-round, redacted receipts. Worker commits and proxy responses have independent writers."""

from contextlib import closing
import hashlib
import json
import logging
from pathlib import Path
import re
import sqlite3

from src.draft_journal import operation_proofs
from src.dispatch_journal import DispatchJournal
from src.trial_diagnostics import identifier, timestamp
from src.trial_evidence import REQUEST_ID, atomic_bytes
from src.trial_metrics import api_outcome, response_dimensions, work_order_id

LOGGER = logging.getLogger(__name__)


PENDING_DB = "operations_pending.sqlite3"
_RECEIPT_KEY = re.compile(r"(?:req_[a-f0-9]{16}(?:-commit|-replay)?|(?:turn|reset)-[a-f0-9]{64})")


def _write(directory, key, fields):
    value = json.dumps(fields).encode()
    try:
        atomic_bytes(Path(directory) / "operations" / (key + ".json"), value)
    except OSError:
        # A separate store keeps the redacted receipt queryable during a file outage.
        try:
            with closing(sqlite3.connect(Path(directory) / PENDING_DB, timeout=0.25)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS receipts (name TEXT PRIMARY KEY, data BLOB NOT NULL)")
                db.execute("INSERT OR REPLACE INTO receipts VALUES (?, ?)", (key, value))
        except sqlite3.Error:
            LOGGER.exception("Could not persist or stage operation receipt %s", key)


def recover_operations(directory, limit=50):
    pending = Path(directory) / PENDING_DB
    if not pending.is_file():
        return
    with closing(sqlite3.connect(pending, timeout=0.25)) as db:
        rows = db.execute("SELECT rowid, name, data FROM receipts ORDER BY rowid LIMIT ?", (limit,)).fetchall()
        for row_id, key, value in rows:
            try:
                if not isinstance(key, str) or not _RECEIPT_KEY.fullmatch(key) or not isinstance(value, bytes):
                    raise ValueError("Invalid receipt")
                target = pending.parent / "operations" / (key + ".json")
                try:
                    atomic_bytes(target, value, replace=False)
                except FileExistsError:
                    if not target.is_file() or target.is_symlink():
                        raise
            except (OSError, ValueError):
                LOGGER.warning("Could not restore pending operation receipt %s", key)
                # Move only the unchanged copy to the back of the queue.
                with db:
                    db.execute("""INSERT OR REPLACE INTO receipts (name, data)
                                  SELECT name, data FROM receipts WHERE rowid=? AND name=? AND data=?""",
                               (row_id, key, value))
            else:
                with db:
                    db.execute("DELETE FROM receipts WHERE rowid=? AND name=? AND data=?", (row_id, key, value))


def _read(directory, key, *, timeout=0.25):
    primary = Path(directory) / "operations" / (key + ".json")
    pending = Path(directory) / PENDING_DB
    try:
        return json.loads(primary.read_bytes())
    except OSError as error:
        if pending.is_file():
            try:
                with closing(sqlite3.connect(pending, timeout=timeout)) as db:
                    row = db.execute("SELECT data FROM receipts WHERE name=?", (key,)).fetchone()
            except sqlite3.Error as exc:
                raise OSError("Operation receipts temporarily unavailable") from exc
            if row:
                return json.loads(row[0])
            # A concurrent recovery may have moved the receipt between reads.
            if primary.is_file():
                return json.loads(primary.read_bytes())
        if not isinstance(error, FileNotFoundError):
            raise
        return None


def _reset_key(data):
    op, sid = data.get("client_reset_id"), data.get("session_id")
    if not isinstance(op, str) or not re.fullmatch(r"[a-f0-9]{32}", op) or not isinstance(sid, str) or not sid:
        return None
    identity = [op, sid, data.get("preserve_return") is True, data.get("expected_slot_version")]
    return "reset-" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def _turn_key(session_id, turn):
    return "turn-" + hashlib.sha256(json.dumps([session_id, turn]).encode()).hexdigest()


def record_reset(directory, request_id, data, replacement):
    """Worker removal is final even if the proxy has not switched its selection."""
    if REQUEST_ID.fullmatch(request_id or "") and _reset_key(data):
        _write(directory, request_id + "-commit", dict(
            request_id=request_id, path="api/reset", operation_id=data["client_reset_id"],
            previous_session_id=identifier(data["session_id"]), session_id=identifier(replacement),
            worker_reset=True, committed_at=timestamp(),
        ))


def edit_proof(request_id, session_id, turn, version, *, phase, collected, task_type,
               warnings_acknowledged=False):
    """Build only whitelisted dimensions from the worker's verified state."""
    if not REQUEST_ID.fullmatch(request_id or "") or type(version) is not int:
        return None
    phase, _, draft_id = response_dimensions(dict(
        ui_state={"phase": phase}, collected=collected, task_type=task_type,
    ))
    return dict(
        request_id=request_id, path="api/chat", operation_id=identifier(turn),
        session_id=identifier(session_id), slot_version=version, outcome="ok", committed_at=timestamp(),
        action="acknowledge_warnings" if warnings_acknowledged else "edit",
        business_outcome="acknowledged" if warnings_acknowledged else "committed",
        phase=phase, draft_id=draft_id,
    )


def record_edit(directory, proof, *, rolled_back=False):
    if rolled_back:
        # Never expose the candidate version or its fields as committed.
        proof = dict(request_id=proof["request_id"], path="api/chat", operation_id=proof["operation_id"],
                     session_id=proof["session_id"], action=proof["action"], outcome="error",
                     business_outcome="rolled_back", reason="draft_rollback")
    _write(directory, proof["request_id"] + "-commit", proof)


def record_edit_replay(directory, original, request_id):
    if directory and REQUEST_ID.fullmatch(original or "") and REQUEST_ID.fullmatch(request_id or ""):
        _write(directory, original + "-replay", dict(resolved_by=request_id))


def control_proof(item, session_id, turn):
    state = item["outcome"]
    outcome = {"pending_updated": "ok", "confirmed": "ok", "blocked": "blocked",
               "unknown": "unknown"}.get(state, "attention")
    proof = dict(request_id=item["request_id"], path="api/chat", session_id=identifier(session_id),
                 operation_id=identifier(turn), intent_id=work_order_id(item["intent_id"]),
                 action=item["action"], control_outcome=state, outcome=outcome, committed_at=timestamp())
    if "cmd_task_id" in item:
        proof["cmd_task_id"] = item["cmd_task_id"]
    return proof


def record_control(directory, proof):
    _write(directory, proof["request_id"] + "-commit", proof)


def record_plan_review(directory, request_id, review):
    """Only the worker can attest that the review transaction completed."""
    if not REQUEST_ID.fullmatch(request_id or ""):
        return
    _write(directory, request_id + "-commit", dict(
        path="api/mcp/execution-review", request_id=request_id, intent_id=review["intent_id"],
        review_state=review["state"], acknowledged=bool(review["acknowledged"]),
        outcome="ok" if review["state"] == "ready" else "attention", committed_at=timestamp(),
    ))


def record_dispatch(directory, request_id, journal, intent_id, body):
    """Bind only a worker-verified archive to its transmission, never a submitted id alone."""
    state = body.get("dispatch_state")
    if not REQUEST_ID.fullmatch(request_id or "") or not work_order_id(intent_id) or state not in {
        "SENT", "CONFIRMED", "UNKNOWN"
    }:
        return
    fields = dict(request_id=request_id, path="api/mcp/dispatch", intent_id=intent_id, state=state,
                  outcome="unknown" if state == "UNKNOWN" else "ok", committed_at=timestamp())
    task_id = body.get("task_id")
    if type(task_id) is int:
        fields["task_id"] = task_id
    try:
        attempt = journal.trial_attempt(intent_id, task_id)
        if attempt:
            fields.update(task_id=attempt["task_id"], attempt_started_at=attempt["started_at"])
    except (OSError, sqlite3.Error):
        LOGGER.warning("Dispatch attempt temporarily unavailable for %s", request_id)
    _write(directory, request_id + "-commit", fields)


def _latest_dispatch(directory, commit):
    task_id = commit.get("task_id")
    if type(task_id) is not int:
        return
    journal = DispatchJournal(Path(directory) / "runtime" / "result" / "task")
    try:
        attempt = journal.trial_attempt(commit["intent_id"], task_id, commit.get("attempt_started_at"))
    except (OSError, sqlite3.Error):
        commit["evidence_unavailable"] = True
        return
    if attempt:
        commit["attempt_started_at"] = attempt["started_at"]
        commit["latest_state"] = "UNKNOWN" if attempt["state"] == "SENDING" else attempt["state"]


def record_publication(directory, request_id, session_id, turn, intent_id, *, review=False, draft_id=None):
    if not REQUEST_ID.fullmatch(request_id or "") or not work_order_id(intent_id):
        return
    fields = dict(request_id=request_id, path="api/chat", operation_id=identifier(turn),
                  session_id=identifier(session_id), intent_id=intent_id, outcome="archived",
                  committed_at=timestamp())
    if isinstance(draft_id, str) and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", draft_id):
        fields["draft_id"] = draft_id
    if review:
        fields.update(outcome="archive_review", state="UNTRACKED")
    _write(directory, request_id + "-commit", fields)
    if session_id and turn:
        _write(directory, _turn_key(session_id, turn), fields)


def publication_result(directory, session_id, turn):
    if not directory or not session_id or not turn:
        return None
    return _read(directory, _turn_key(session_id, turn))


def published_order(directory, session_id, turn):
    record = publication_result(directory, session_id, turn)
    return record["intent_id"] if record and record["outcome"] == "archived" else None


def record_response(directory, request_id, path, stage, status, body, operation_id=None, *, reset=None):
    if not REQUEST_ID.fullmatch(request_id):
        return
    body = body if isinstance(body, dict) else {}
    outcome, reason = api_outcome(stage, status, body)
    if status in (502, 504) and path != "_trial/feedback":
        outcome = "unknown"
    _, order, _ = response_dimensions(body)
    if body.get("newly_archived") is True and order:
        outcome = "archived"
    feedback = identifier(body.get("id"))
    record = dict(request_id=request_id, operation_id=identifier(operation_id), path=path,
                  http_status=status, outcome=outcome, reason=reason, recorded_at=timestamp(),
                  session_id=identifier(body.get("session_id")), intent_id=order,
                  feedback_id=feedback if feedback and re.fullmatch(r"FB-[0-9A-F]{16}", feedback) else None)
    if path.startswith("manage/"):
        record["status"] = identifier(body.get("stage") or body.get("status"))
        if stage in {"create", "claim", "extend", "reissue", "recover", "end"}:
            record["trial_id"] = identifier(body.get("id"))
            for key in ("claim_expires_at", "ends_at", "ended_at"):
                if isinstance(body.get(key), str):
                    record[key] = body[key]
    if stage in {"feedback_followup", "feedback_status"}:
        for key in ("action", "expected_revision"):
            if key in body:
                record[key] = body[key]
    if stage in {"dispatch", "control", "review", "control_review"}:
        record["state"] = identifier(body.get("dispatch_state") or body.get("outcome"))
    for key in ("session_epoch", "revision"):
        if type(body.get(key)) is int:
            record[key] = body[key]
    if path == "api/reset" and isinstance(reset, dict):
        key = _reset_key(reset)
        if key and outcome == "unknown":
            record["reset_key"] = key
        if key and outcome == "ok" and body.get("reset") is True and "session_epoch" in record:
            _write(directory, key, dict(resolved_by=request_id, session_id=record["session_id"],
                                        session_epoch=record["session_epoch"], outcome="ok"))
    _write(directory, request_id, record)


def operation_commits(directory, request_ids):
    """Resolve late and missing mirrors without waiting per row on either database."""
    ids = {rid for rid in request_ids if REQUEST_ID.fullmatch(rid or "")}
    unavailable = set()
    try:
        proofs = operation_proofs(directory, ids)
    except (OSError, ValueError):
        proofs = {}
        unavailable.update(ids)
    for rid in ids - proofs.keys():
        try:
            proof = _read(directory, rid + "-commit", timeout=0)
        except (OSError, ValueError):
            unavailable.add(rid)
            continue
        if proof:
            proofs[rid] = proof
            unavailable.discard(rid)
    return proofs, unavailable


def operation_result(directory, request_id):
    if not REQUEST_ID.fullmatch(request_id):
        return None
    try:
        response = _read(directory, request_id)
    except (OSError, ValueError):
        # A locked proxy fallback must not hide an independently confirmed edit.
        proof = operation_proofs(directory, [request_id]).get(request_id)
        if not proof:
            raise
        return dict(proof, http_status=None, evidence_unavailable=True)
    if not response or response.get("path") == "api/chat":
        proofs, unavailable = operation_commits(directory, [request_id])
        if unavailable:
            raise OSError("Operation receipts temporarily unavailable")
        commit = proofs.get(request_id)
    else:
        commit = _read(directory, request_id + "-commit")
    if commit and commit.get("worker_reset"):
        response = {**{"http_status": None}, **(response or {}), **commit}
        commit = None
    if commit:
        if commit["path"] == "api/mcp/dispatch":
            _latest_dispatch(directory, commit)
        if "slot_version" in commit or "control_outcome" in commit:
            try:
                confirmation = _read(directory, request_id + "-replay")
            except (OSError, ValueError):
                confirmation = None
                commit["evidence_unavailable"] = True
            if confirmation:
                commit["resolved_by"] = confirmation["resolved_by"]
        return {**(response or {"http_status": None}), **commit}
    if response and (key := response.pop("reset_key", None)):
        if re.fullmatch(r"reset-[a-f0-9]{64}", key):
            confirmed = _read(directory, key)
            if confirmed:
                response.update(confirmed)
    if response and response.get("worker_reset"):
        response["selection_confirmed"] = "session_epoch" in response and response.get("outcome") == "ok"
        if not response["selection_confirmed"]:
            response["outcome"] = "worker_reset"
    return response
