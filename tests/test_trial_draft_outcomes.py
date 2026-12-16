"""Check the same trial request across the worker, proxy and operator views."""
import json

import pytest

from src import draft_journal
from src.trial_evidence import TrialEvidence
from src.trial_metrics import TrialMetrics, response_dimensions
from src.trial_operations import operation_result, record_response
from tests.test_verified_draft import draft_client


@pytest.fixture
def trial(draft_client, monkeypatch, tmp_path):
    import web_backend as web

    (tmp_path / "runtime").mkdir()
    monkeypatch.setenv("SEAGENT_TRIAL_EVIDENCE_DIR", str(tmp_path))
    monkeypatch.setenv("SEAGENT_DRAFT_DB", str(tmp_path / "runtime" / "drafts.sqlite3"))
    evidence = TrialEvidence(tmp_path)
    usage = TrialMetrics(tmp_path)

    def post(number, data, *, lost=False):
        rid = f"req_{number:016x}"
        event = usage.start(rid, "conversation")
        evidence.begin(rid, "chat", data)
        response = draft_client.post("/api/chat", json=data, headers={web.TRIAL_REQUEST_HEADER: rid})
        code, body = (502, {}) if lost else (response.status_code, response.json)
        evidence.finish(rid, code, body)
        record_response(tmp_path, rid, "api/chat", "conversation", code, body, data["client_turn_id"])
        usage.finish(event, "conversation", code, body, 25)
        return rid, response

    return post, usage, evidence


FIRST = dict(message="创建管缆巡检，水深300米", client_turn_id="a" * 32)


def edit(first):
    return dict(session_id=first["session_id"], expected_slot_version=first["ui_state"]["slot_version"],
                message="把水深改为260米", client_turn_id="b" * 32)


def test_rejected_checkpoint_never_becomes_a_field_change(trial, draft_client, monkeypatch, tmp_path):
    post, usage, evidence = trial
    _, first = post(1, FIRST)
    change = edit(first.json)
    with monkeypatch.context() as patch:
        def fail(*args):
            raise draft_journal.StorageFailure("synthetic failure")

        patch.setattr(draft_journal, "persist", fail)
        rid, failed = post(2, change)
    assert failed.status_code == 503
    record = evidence.get(rid)
    assert record["submission"]["message"] == change["message"]
    assert record["draft_before"] == record["draft_after"]
    receipt = operation_result(tmp_path, rid)
    assert receipt["business_outcome"] == "rolled_back" and receipt["outcome"] == "error"
    assert "260" not in json.dumps(receipt)
    rows = [r for r in usage.recent() if r["request_id"] == rid and r["stage"] == "field_commit"]
    assert rows and all(r["outcome"] == "error" and r["reason"] == "draft_rollback" for r in rows)
    assert usage.summary()["recovered_edits"] == 0
    _, retry = post(3, change)
    assert retry.json["turn_result"]["previous"]["water_depth"] == 300
    assert retry.json["collected"]["water_depth"] == 260
    assert operation_result(tmp_path, rid)["business_outcome"] == "rolled_back"


def test_lost_response_does_not_hide_the_first_draft(trial, tmp_path):
    post, usage, evidence = trial
    rid, first = post(1, FIRST, lost=True)
    assert first.status_code == 200
    assert usage.summary()["draft_orders"] == 1
    assert usage.summary()["recovered_edits"] == 1
    row = next(r for r in usage.recent() if r["stage"] == "conversation")
    assert (row["outcome"], row["reason"], row["business_outcome"]) == ("error", "HTTP_502", "committed")
    assert (row["phase"], row["draft_id"]) == response_dimensions(first.json)[::2]
    receipt = operation_result(tmp_path, rid)
    assert receipt["business_outcome"] == "committed" and receipt["http_status"] == 502
    assert receipt["draft_id"] == row["draft_id"]
    assert "water_depth" not in json.dumps(receipt)
    _, replay = post(2, FIRST)
    assert replay.json["replayed"] is True
    _, second = post(3, edit(first.json))
    assert second.json["collected"]["water_depth"] == 260
    assert usage.summary()["draft_orders"] == 1
    assert operation_result(tmp_path, rid)["slot_version"] == first.json["ui_state"]["slot_version"]
    assert evidence.get(rid)["draft_after"]["state"]["water_depth"] == 300


def test_atomic_proof_survives_missing_mirror_and_reset(trial, tmp_path, monkeypatch):
    import web_backend as web

    post, usage, _ = trial
    with monkeypatch.context() as patch:
        patch.setattr(web, "record_edit", lambda *_: None)
        rid, first = post(1, FIRST, lost=True)
    assert not (tmp_path / "operations" / (rid + "-commit.json")).exists()
    sid = first.json["session_id"]
    draft_journal.discard(sid)
    assert draft_journal.lookup(sid, rid) is None
    for _ in range(2):
        assert operation_result(tmp_path, rid)["business_outcome"] == "committed"
        assert usage.summary()["draft_orders"] == usage.summary()["recovered_edits"] == 1
    other = tmp_path / "other"
    assert operation_result(other, rid) is None


def test_failure_inside_transaction_rolls_back_checkpoint_and_turn(trial, tmp_path):
    post, usage, evidence = trial
    _, first = post(1, FIRST)
    change = edit(first.json)
    sid = change["session_id"]
    before = draft_journal.read(sid)
    with draft_journal.database() as db:
        db.execute("""CREATE TRIGGER reject_receipt BEFORE INSERT ON draft_operations
                      BEGIN SELECT RAISE(ABORT, 'injected'); END""")
    rid, response = post(2, change, lost=True)
    assert response.status_code == 503 and draft_journal.read(sid) == before
    assert draft_journal.lookup(sid, rid) is None
    assert not draft_journal.operation_proofs(tmp_path, [rid])
    assert operation_result(tmp_path, rid)["business_outcome"] == "rolled_back"
    assert evidence.get(rid)["draft_after"]["state"]["water_depth"] == 300
    assert usage.summary()["recovered_edits"] == 0
    with draft_journal.database() as db:
        db.execute("DROP TRIGGER reject_receipt")
    _, retried = post(3, change)
    assert retried.json["collected"]["water_depth"] == 260


def test_stale_version_and_no_change_do_not_prove_an_edit(trial, tmp_path):
    post, usage, _ = trial
    _, first = post(1, FIRST)
    change = edit(first.json)
    stale, conflict = post(2, dict(change, expected_slot_version=0))
    assert conflict.status_code == 409
    same, unchanged = post(3, dict(change, message="水深300米", client_turn_id="c" * 32), lost=True)
    assert unchanged.json["turn_result"]["unchanged"] == {"water_depth": 300}
    for rid in (stale, same):
        assert "business_outcome" not in operation_result(tmp_path, rid)
    assert usage.summary()["recovered_edits"] == 0
    assert usage.summary()["draft_orders"] == 1


def test_locked_receipt_queue_cannot_hide_a_durable_edit(trial, tmp_path):
    import sqlite3
    from contextlib import closing
    from src.trial_operations import PENDING_DB

    post, usage, _ = trial
    rid, _ = post(1, FIRST, lost=True)
    with closing(sqlite3.connect(tmp_path / PENDING_DB)) as locked:
        locked.execute("BEGIN EXCLUSIVE")
        receipt = operation_result(tmp_path, rid)
        assert receipt["business_outcome"] == "committed" and receipt["http_status"] == 502
        assert receipt["evidence_unavailable"]
        assert usage.summary()["draft_orders"] == 1
