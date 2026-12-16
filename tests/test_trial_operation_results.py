from unittest.mock import patch

from flask import jsonify

import pytest

import single_trial
from src.trial_feedback import TrialFeedback
from src.trial_metrics import TrialMetrics
from src.trial_sessions import TrialError
from tests.test_single_trial import admin_headers, claim, open_round, trial_setup, url


def test_published_result_survives_transport_loss_and_worker_restart(trial_setup, monkeypatch):
    from src.trial_operations import record_publication

    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    tid = opened["trial"]["id"]
    entry = claim(tester, opened["link"]).json["entry"]
    directory = rounds._latest.directory
    rounds._latest.session_id = "session"
    turn = "d" * 32

    def lost(runtime, path, request_id, **kwargs):
        record_publication(directory, request_id, "session", turn, "TI2026063001")
        raise TrialError("lost", 502)

    monkeypatch.setattr(single_trial, "proxy_to_runtime", lost)
    response = url(tester, entry + "api/chat", method="POST", headers={"X-Trial-Session-Epoch": "0"},
                   json={"session_id": "session", "expected_slot_version": 0, "client_turn_id": turn, "message": "private text"})
    rid = response.headers["X-Request-ID"]
    assert response.status_code == 502
    path = f"/manage/operations/{tid}/{rid}"
    assert url(tester, path).status_code == 401
    result = url(tester, entry + "_trial/operations/" + rid).json
    assert result["http_status"] == 502 and result["outcome"] == "archived"
    assert result["intent_id"] == "TI2026063001" and result["operation_id"] == turn
    assert "private text" not in str(result)
    for _ in range(81):
        TrialMetrics(directory).browser("workspace_open")
    rounds.end(tid)
    assert url(tester, entry + "_trial/operations/" + rid).status_code == 410
    assert url(admin, path, headers=headers).json == result
    assert url(admin, f"/manage/operations/{'0' * 16}/{rid}", headers=headers).status_code == 404


def test_new_resume_and_reset_have_independent_receipts(trial_setup, monkeypatch):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    rounds._latest.session_id = "child"

    def response(runtime, path, *args, **kw):
        return jsonify(session_id="parent") if path.endswith("resume") else jsonify(reset=True)

    monkeypatch.setattr(single_trial, "proxy_to_runtime", response)
    for path, data in (("api/session/resume", dict(session_id="child", expected_slot_version=0)),
                       ("api/reset", dict(session_id="parent", expected_slot_version=0, client_reset_id="a" * 32)),
                       ("_trial/session/new", dict(client_reset_id="b" * 32))):
        reply = url(tester, entry + path, method="POST", json=data,
                    headers={"X-Trial-Session-Epoch": str(rounds._latest.session_epoch)})
        assert reply.status_code == 200
        receipt = url(tester, entry + "_trial/operations/" + reply.headers["X-Request-ID"]).json
        assert receipt["outcome"] == "ok" and receipt["path"] == path
        assert receipt["session_id"] == reply.json.get("session_id")


def test_feedback_write_error_retry_and_receipt_after_reload(trial_setup):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    opened = open_round(admin, admin_headers(admin))
    entry = claim(tester, opened["link"]).json["entry"]
    data = dict(view="workspace", nonce="3" * 32)
    feedback = entry + "_trial/feedback"

    def send():
        return url(tester, feedback, method="POST", data=dict(data, description="private input"))

    with patch.object(TrialFeedback, "_write", side_effect=OSError("unavailable")):
        failed = send()
    assert failed.status_code == 503 and failed.json["request_id"] == failed.headers["X-Request-ID"]
    saved, retry = send(), send()
    assert saved.status_code == 201 and retry.status_code == 200
    assert saved.json["id"] == retry.json["id"]
    recovered = url(tester, feedback + "/receipt", method="POST", json=data)
    assert recovered.json["receipt_url"] == saved.json["receipt_url"]
    assert "private input" not in recovered.get_data(as_text=True)
    assert url(tester, feedback + "/receipt", method="POST", json=dict(data, nonce="1" * 32)).status_code == 404
    for reply, outcome in ((failed, "error"), (saved, "ok"), (retry, "duplicate")):
        receipt = url(tester, entry + "_trial/operations/" + reply.headers["X-Request-ID"]).json
        assert receipt["outcome"] == outcome and "receipt_url" not in receipt
    rows = TrialMetrics(rounds._latest.directory).recent()
    assert [row["outcome"] for row in rows] == ["duplicate", "ok", "error"]


def test_reset_timeout_links_to_exact_replay_after_end(trial_setup, monkeypatch):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    entry = claim(tester, opened["link"]).json["entry"]
    tid = opened["trial"]["id"]
    rounds._latest.session_id = "child"
    payload = dict(session_id="child", preserve_return=True, client_reset_id="c" * 32, expected_slot_version=0)

    def send():
        return url(tester, entry + "api/reset", method="POST", headers={"X-Trial-Session-Epoch": "0"}, json=payload)

    def lookup(rid):
        return url(admin, f"/manage/operations/{tid}/{rid}", headers=headers).json

    with patch.object(single_trial, "proxy_to_runtime", side_effect=TrialError("lost", 504)):
        first = send().headers["X-Request-ID"]
    assert lookup(first)["outcome"] == "unknown"
    monkeypatch.setattr(single_trial, "proxy_to_runtime", lambda *a, **kw: jsonify(reset=True, session_id="new"))
    replay = send()
    assert replay.status_code == 200
    rounds.end(tid)
    result = lookup(first)
    assert result["outcome"] == "ok" and result["http_status"] == 504
    assert result["request_id"] == first and result["resolved_by"] == replay.headers["X-Request-ID"]
    assert result["session_id"] == "new" and result["session_epoch"] == 1


def test_reset_receipt_never_links_another_operation(tmp_path):
    from src.trial_operations import operation_result, record_response

    data = dict(session_id="child", preserve_return=True, expected_slot_version=0, client_reset_id="a" * 32)
    rid = "req_" + "1" * 16
    record_response(tmp_path, rid, "api/reset", "reset", 502, {}, data["client_reset_id"], reset=data)
    for i, changes in enumerate([dict(session_id="other"), dict(expected_slot_version=1),
                                 dict(preserve_return=False), dict(client_reset_id="b" * 32)]):
        other = dict(data, **changes)
        record_response(tmp_path, "req_" + str(i + 2) * 16, "api/reset", "reset", 200,
                        dict(reset=True, session_epoch=1), other["client_reset_id"], reset=other)
    assert operation_result(tmp_path, rid)["outcome"] == "unknown"


def test_receipt_storage_outage_preserves_feedback_and_worker_proof(trial_setup):
    from src import trial_operations as ops

    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    entry = claim(tester, opened["link"]).json["entry"]
    directory = rounds._latest.directory
    rid, turn = "req_" + "d" * 16, "b" * 32
    with patch.object(ops, "atomic_bytes", side_effect=OSError("operations unavailable")):
        reply = url(tester, entry + "_trial/feedback", method="POST",
                    data=dict(view="workspace", nonce="3" * 32, description="private input"))
        ops.record_publication(directory, rid, "session", turn, "TI2026063001")
        assert reply.status_code == 201
        assert ops.published_order(directory, "session", turn) == "TI2026063001"
    ops.record_response(directory, rid, "api/chat", "conversation", 502, {}, turn)
    rounds.end(opened["trial"]["id"])
    for _ in range(2):
        result = ops.operation_result(directory, rid)
        assert result["outcome"] == "archived" and result["http_status"] == 502
        feedback = ops.operation_result(directory, reply.headers["X-Request-ID"])
        assert feedback["feedback_id"] == reply.json["id"] and "private input" not in str(feedback)
        ops.recover_operations(directory)
    assert (directory / "operations" / (rid + "-commit.json")).exists()


def test_committed_edit_during_pending_reset_keeps_selection_and_receipt(trial_setup, monkeypatch):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    trial = rounds._latest
    trial.session_id = "draft"

    def edit(*args, **kwargs):
        rounds.check_reset(trial, "draft", "b" * 32, 0, True, 0)
        return jsonify(session_id="draft", ui_state={"slot_version": 1})

    monkeypatch.setattr(single_trial, "proxy_to_runtime", edit)
    reply = url(tester, entry + "api/chat", method="POST", headers={"X-Trial-Session-Epoch": "0"},
                json=dict(session_id="draft", expected_slot_version=0, message="修改", client_turn_id="a" * 32))
    assert reply.status_code == 200
    assert rounds.session_snapshot(trial) == ("draft", 0, "b" * 32)
    receipt = url(tester, entry + "_trial/operations/" + reply.headers["X-Request-ID"]).json
    assert receipt["outcome"] == "ok"
    rounds.reject_reset(trial, "b" * 32, 0)
    assert rounds.session_snapshot(trial) == ("draft", 0, None)


@pytest.mark.parametrize("result", [{"draft_updated": True}, {"ros2_control": {"outcome": "unknown"}}])
def test_late_edit_receipt_cannot_reselect_reset_draft(trial_setup, monkeypatch, result):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    trial = rounds._latest
    trial.session_id = "draft"

    def edit(*args, **kwargs):
        rounds.remember_reset(trial, "draft", "replacement", "b" * 32, 0)
        return jsonify(session_id="draft", **result, ui_state={"slot_version": 1})

    monkeypatch.setattr(single_trial, "proxy_to_runtime", edit)
    reply = url(tester, entry + "api/chat", method="POST", headers={"X-Trial-Session-Epoch": "0"}, json=dict(session_id="draft", expected_slot_version=0, message="修改"))
    assert reply.status_code == 200 and reply.json["selection_changed"]
    assert rounds.session_snapshot(trial) == ("replacement", 1, None)
    assert TrialMetrics(trial.directory).recent()[0]["outcome"] == "ok"


def test_feedback_followup_failure_and_conflict_have_private_receipts(trial_setup):
    from tests.test_trial_followup import post_case

    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    entry = claim(tester, open_round(admin, headers)["link"]).json["entry"]
    tid, fid = rounds._latest.id, post_case(tester, entry)["id"]
    path = f"/manage/feedback/{tid}/{fid}/followup"
    payload = dict(action="triage", category="defect", priority="normal", revision=0, note="private text")

    def check(status):
        result = url(admin, path, method="POST", headers=headers, json=payload)
        assert result.status_code == status and result.is_json
        rid = result.headers["X-Request-ID"]
        if status != 200:
            assert result.json["request_id"] == rid
        receipt = url(admin, f"/manage/operations/{tid}/{rid}", headers=headers).json
        assert receipt["feedback_id"] == fid and receipt["http_status"] == status
        assert receipt["action"] == "triage" and receipt["expected_revision"] == 0
        assert "private text" not in str(receipt)
        assert url(tester, entry + "_trial/operations/" + rid).status_code == 404
        return receipt

    for method in ("_write", "_replace"):
        with patch.object(TrialFeedback, method, side_effect=OSError("private text")):
            assert check(503)["outcome"] == "error"
    assert check(200)["revision"] == 1
    assert check(409)["outcome"] == "blocked"
    assert TrialFeedback(rounds.root).get(tid, fid)["workflow"]["revision"] == 1


def test_blocked_receipt_rotates_without_losing_other_results(tmp_path):
    from src import trial_operations as ops

    ids = ["req_" + char * 16 for char in "abc"]
    with patch.object(ops, "atomic_bytes", side_effect=OSError("offline")):
        for rid in ids:
            ops.record_response(tmp_path, rid, "_trial/feedback", "feedback", 201, {})
    persist = ops.atomic_bytes

    def blocked(path, value, **kwargs):
        if path.stem == ids[0]:
            raise OSError("one blocked receipt")
        return persist(path, value, **kwargs)

    with patch.object(ops, "atomic_bytes", blocked):
        for _ in range(2):
            ops.recover_operations(tmp_path, limit=2)
        assert all(ops.operation_result(tmp_path, rid)["outcome"] == "ok" for rid in ids)
        assert {path.stem for path in (tmp_path / "operations").glob("*.json")} == set(ids[1:])
    ops.record_response(tmp_path, ids[0], "_trial/feedback", "feedback", 200, {})
    for _ in range(2):
        ops.recover_operations(tmp_path)
    assert ops.operation_result(tmp_path, ids[0])["outcome"] == "duplicate"


def test_history_recovery_rotates_past_blocked_batch(tmp_path):
    import json
    from src import history_manager as history

    for i in range(21):
        history.stage_history(tmp_path, dict(
            session_id=f"s{i}", intent_id=f"TI20261216{i:02d}", history_revision=1,
            conversation_history=[], task_state={}, built_json={}, mode="normal", phase="done", slot_store={},
        ))
    pending = tmp_path / "history_pending"
    target = tmp_path / "runtime/result/history"
    first_batch = set()
    persist = history.save_conversation

    def block_first_batch(**data):
        if len(first_batch) < 20:
            first_batch.add(data["intent_id"])
        if data["intent_id"] in first_batch:
            raise OSError("persistent")
        return persist(**data)

    with patch.object(history, "save_conversation", block_first_batch):
        history.recover_history(tmp_path)
        history.recover_history(tmp_path)
        assert {json.loads(p.read_bytes())["intent_id"] for p in pending.glob("*.json")} == first_batch
        assert len(list(target.glob("*.json"))) == 1
    history.recover_history(tmp_path)
    history.recover_history(tmp_path)
    assert not list(pending.glob("*.json")) and len(list(target.glob("*.json"))) == 21


def test_return_does_not_race_an_inflight_write(trial_setup, monkeypatch):
    from src.trial_runtime import browser_lock

    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    trial = rounds._latest
    trial.session_id = "child"
    monkeypatch.setattr(single_trial, "proxy_to_runtime", lambda *a, **k: jsonify(session_id="parent"))
    with browser_lock(trial.directory):
        response = url(tester, entry + "api/session/resume", method="POST",
                       json=dict(session_id="child", expected_slot_version=1))
    assert response.status_code == 409 and trial.session_id == "child"
    assert url(tester, entry + "_trial/operations/" + response.headers["X-Request-ID"]).json["outcome"] == "blocked"


def test_recovery_cannot_detach_an_existing_or_busy_draft(trial_setup, monkeypatch):
    from src.trial_runtime import browser_lock

    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    trial = rounds._latest
    trial.session_id = "draft"

    def clear():
        return url(tester, entry + "_trial/session/new", method="POST", headers={"X-Trial-Session-Epoch": "0"},
                   json=dict(expected_session_id="draft", client_reset_id="c" * 32))

    with browser_lock(trial.directory):
        assert clear().status_code == 409
    assert clear().status_code == 503  # TestWorker cannot attest that a session is missing.
    monkeypatch.setattr(single_trial, "missing_session", lambda *_: False)
    assert clear().status_code == 409 and trial.session_id == "draft"
    monkeypatch.setattr(single_trial, "missing_session", lambda *_: True)
    assert clear().status_code == clear().status_code == 200
    assert rounds.session_snapshot(trial) == (None, 1, None)


def test_existing_selection_rejects_missing_epoch_and_reset_version(trial_setup, monkeypatch):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    trial = rounds._latest
    trial.session_id = "draft"
    for action in ("chat", "session/resume", "history/load", "reset"):
        reply = url(tester, entry + "api/" + action, method="POST", json=dict(session_id="draft", message="old"))
        assert reply.status_code == 409
    assert url(tester, entry + "api/reset", method="POST", headers={"X-Trial-Session-Epoch": "0"},
               json=dict(session_id="draft", client_reset_id="a" * 32, preserve_return=True)).status_code == 400
    assert rounds.session_snapshot(trial) == ("draft", 0, None)


def test_dispatch_receipt_tracks_only_original_attempt_after_lost_reply(tmp_path):
    from datetime import datetime, timedelta, timezone
    from src.dispatch_journal import DispatchJournal
    from src.trial_operations import record_dispatch, record_response, operation_result

    journal = DispatchJournal(tmp_path / "runtime" / "result" / "task")
    intent = {"intent_id": "TI202612140001"}
    iid = intent["intent_id"]
    rid = "req_" + "7" * 16
    journal.register_archived(intent)
    journal.reserve(intent, 3, lambda: 42)
    journal.begin(iid, "mock")
    journal.finish(iid, sent=False)
    record_dispatch(tmp_path, rid, journal, iid, dict(task_id=42, dispatch_state="UNKNOWN"))
    record_response(tmp_path, rid, "api/mcp/dispatch", "dispatch", 502, {})
    before = operation_result(tmp_path, rid)
    assert before["latest_state"] == "UNKNOWN" and before["intent_id"] == iid
    status = journal.dispatch_review_status(intent)
    journal.review_dispatch_result(intent, "mock", "not_received", "tester", "isolated evidence",
                                   status["verification"]["token"])
    retry = journal.dispatch_review_status(intent)["retry_token"]
    journal.reserve(intent, 3, lambda: 43, gateway="mock", retry_token=retry)
    journal.begin(iid, "mock", retry_token=retry)
    journal.finish(iid, sent=True)
    second = "req_" + "8" * 16
    record_dispatch(tmp_path, second, journal, iid, dict(task_id=43, dispatch_state="SENT"))
    record_response(tmp_path, second, "api/mcp/dispatch", "dispatch", 502, {})
    journal.reconcile("mock", [(43, 3)], received_at=(datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat())
    first = operation_result(tmp_path, rid)
    assert first["latest_state"] == "NOT_RECEIVED" and first["task_id"] == 42
    assert first["attempt_started_at"] == before["attempt_started_at"] and "isolated evidence" not in str(first)
    latest = operation_result(tmp_path, second)
    assert latest["state"] == "SENT" and latest["latest_state"] == "CONFIRMED" and latest["http_status"] == 502


def test_late_archive_proof_repairs_usage_and_feedback_without_losing_http_error(trial_setup, monkeypatch):
    from src.trial_operations import record_publication
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    entry = claim(tester, open_round(admin, headers)["link"]).json["entry"]
    trial = rounds._latest
    metrics = TrialMetrics(trial.directory)
    form = dict(view="workspace", nonce="a" * 32)
    with patch.object(single_trial, "proxy_to_runtime", side_effect=TrialError("lost", 502)):
        rid = url(tester, entry + "api/chat", method="POST", json=dict(message="确认发布")).headers["X-Request-ID"]
    url(tester, entry + "_trial/feedback/context", method="POST", json=form)
    fb = url(tester, entry + "_trial/feedback", method="POST", data=dict(form, description="丢包")).json["id"]
    assert metrics.summary()["ready_orders"] == 0
    rounds.end(trial.id)
    draft = "01234567-1234-1234-1234-0123456789ab"
    record_publication(trial.directory, rid, "session", "b" * 32, "TI202612140001", draft_id=draft)
    for _ in range(2):
        summary = metrics.summary()
        assert summary["draft_orders"] == summary["ready_orders"] == 1
        row = next(row for row in metrics.recent() if row["request_id"] == rid)
        assert row["business_outcome"] == "archived" and row["reason"] == "HTTP_502"
        assert row["draft_id"] == draft and row["intent_id"] == "TI202612140001"
    report = url(admin, f"/manage/usage/{trial.id}/report.json", headers=headers).json
    assert report["summary"]["recovered_archives"] == 1
    assert next(check["observed"] for check in report["checks"] if check["label"] == "对话提交")
    detail = url(admin, f"/manage/feedback/{trial.id}/{fb}", headers=headers).get_data(as_text=True)
    assert f"/manage/operations/{trial.id}/{rid}" in detail and "archived" in detail
    other = "req_" + "f" * 16
    metrics.finish(metrics.start(other, "conversation"), "conversation", 502, {}, 10)
    record_publication(trial.directory, other, "other", "c" * 32, "TI202612140002", review=True)
    assert metrics.summary()["ready_orders"] == 1


def test_late_edit_proof_repairs_all_operator_views_after_feedback(trial_setup):
    from src.trial_operations import edit_proof, record_edit

    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    entry = claim(tester, open_round(admin, headers)["link"]).json["entry"]
    trial = rounds._latest
    metrics = TrialMetrics(trial.directory)
    with patch.object(single_trial, "proxy_to_runtime", side_effect=TrialError("lost", 502)):
        rid = url(tester, entry + "api/chat", method="POST", json=dict(message="修改")).headers["X-Request-ID"]
    form = dict(view="workspace", nonce="a" * 32)
    url(tester, entry + "_trial/feedback/context", method="POST", json=form)
    fb = url(tester, entry + "_trial/feedback", method="POST", data=dict(form, description="丢包")).json["id"]
    assert metrics.summary()["draft_orders"] == 0
    rounds.end(trial.id)
    proof = edit_proof(rid, "session", "b" * 32, 7, phase="confirming", task_type="pipeline_inspection",
                       collected={"internal_id": "01234567-1234-1234-1234-0123456789ab"})
    record_edit(trial.directory, proof)
    for _ in range(2):
        report = url(admin, f"/manage/usage/{trial.id}/report.json", headers=headers).json
        assert report["summary"]["recovered_edits"] == 1
        assert report["summary"]["draft_orders"] == report["summary"]["ready_orders"] == 1
        assert next(check["observed"] for check in report["checks"] if check["label"] == "对话提交")
    for route in (f"feedback/{trial.id}/{fb}", f"turns/{trial.id}/{rid}", f"usage/{trial.id}"):
        page = url(admin, "/manage/" + route, headers=headers).get_data(as_text=True)
        assert "草稿已保存 · 版本 7" in page
