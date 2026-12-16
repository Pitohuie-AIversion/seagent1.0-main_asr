"""Per-round, redacted receipts. Worker commits and proxy responses have independent writers."""

import hashlib
import json
import logging
from pathlib import Path
import re

from src.trial_diagnostics import identifier, timestamp
from src.trial_evidence import REQUEST_ID, atomic_bytes
from src.trial_metrics import api_outcome, response_dimensions, work_order_id

LOGGER = logging.getLogger(__name__)


def _write(directory, key, fields):
    try:
        atomic_bytes(Path(directory) / "operations" / (key + ".json"), json.dumps(fields).encode())
    except OSError:
        # Do not turn a committed action into a failed response.
        LOGGER.exception("Could not persist operation receipt %s", key)


def _read(directory, key):
    try:
        return json.loads((Path(directory) / "operations" / (key + ".json")).read_bytes())
    except FileNotFoundError:
        return None


def _turn_key(session_id, turn):
    return "turn-" + hashlib.sha256(json.dumps([session_id, turn]).encode()).hexdigest()


def record_publication(directory, request_id, session_id, turn, intent_id):
    if not REQUEST_ID.fullmatch(request_id or "") or not work_order_id(intent_id):
        return
    fields = dict(request_id=request_id, path="api/chat", operation_id=identifier(turn),
                  session_id=identifier(session_id), intent_id=intent_id, outcome="archived",
                  committed_at=timestamp())
    _write(directory, request_id + "-commit", fields)
    if session_id and turn:
        _write(directory, _turn_key(session_id, turn), fields)


def published_order(directory, session_id, turn):
    if not directory or not session_id or not turn:
        return None
    record = _read(directory, _turn_key(session_id, turn))
    return record and record["intent_id"]


def record_response(directory, request_id, path, stage, status, body, operation_id=None):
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
    if stage in {"dispatch", "control", "review", "control_review"}:
        record["state"] = identifier(body.get("dispatch_state") or body.get("outcome"))
    for key in ("session_epoch", "revision"):
        if type(body.get(key)) is int:
            record[key] = body[key]
    _write(directory, request_id, record)


def operation_result(directory, request_id):
    if not REQUEST_ID.fullmatch(request_id):
        return None
    response = _read(directory, request_id)
    commit = _read(directory, request_id + "-commit")
    if commit:
        return {**(response or {"http_status": None}), **commit}
    return response
