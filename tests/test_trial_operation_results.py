from unittest.mock import patch

from flask import jsonify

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
    turn = "d" * 32

    def lost(runtime, path, request_id, **kwargs):
        record_publication(directory, request_id, "session", turn, "TI2026063001")
        raise TrialError("lost", 502)

    monkeypatch.setattr(single_trial, "proxy_to_runtime", lost)
    response = url(tester, entry + "api/chat", method="POST",
                   json={"session_id": "session", "client_turn_id": turn, "message": "private text"})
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
    for path, data in (("api/session/resume", dict(session_id="child")),
                       ("api/reset", dict(session_id="parent", client_reset_id="a" * 32)),
                       ("_trial/session/new", dict(client_reset_id="b" * 32))):
        reply = url(tester, entry + path, method="POST", json=data)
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
