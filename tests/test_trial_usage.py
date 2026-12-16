from datetime import datetime, timedelta, timezone

import sqlite3

import pytest
from flask import jsonify, request

import single_trial
from src.dispatch_journal import DispatchJournal
from src.trial_metrics import TrialMetrics, begin_steps, collected_steps, end_steps, measure_stage
from tests.test_single_trial import admin_headers, claim, management_version, open_round, trial_setup, url


def stage(report, name):
    return next(row for row in report["summary"]["stages"] if row["stage"] == name)


def test_trial_usage_scopes_requests_and_keeps_originals_out_of_export(trial_setup, monkeypatch):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    trial = open_round(admin, headers)
    trial_id = trial["trial"]["id"]
    entry = claim(tester, trial["link"]).json["entry"]
    report_path = f"/manage/usage/{trial_id}/report.json"

    def fake_backend(_runtime, path, request_id, **_kwargs):
        if path == "api/asr":
            return jsonify({"error": "invalid_audio"}), 400
        if path == "api/chat":
            return jsonify({
                "reply": "secret reply", "ui_state": {"workflow_phase": "confirming"},
                "collected": {"intent_id": "TI202612140001"},
            })
        if path == "api/mcp/execution-review":
            return jsonify({"state": "DEFERRED", "risk_token": "secret acknowledgement token"})
        return jsonify({"dispatch_state": "SENT"})

    def proxy(*args, **kwargs):
        return app.make_response(fake_backend(*args, **kwargs))

    monkeypatch.setattr(single_trial, "proxy_to_runtime", proxy)
    assert url(tester, report_path).status_code == 401
    assert url(tester, entry + "_trial/usage", method="POST",
               json={"event": "workspace_open", "message": "extra private content"}).status_code == 204
    assert url(tester, entry + "_trial/usage", method="POST", json={"event": "arbitrary event"}).status_code == 400
    assert url(tester, entry + "api/mcp/status").status_code == 200
    assert url(tester, entry + "api/mcp/dispatch").status_code == 200
    chat = url(tester, entry + "api/chat", method="POST", json={"message": "secret input"})
    assert chat.status_code == 200
    chat_id = chat.headers["X-Request-ID"]
    assert url(tester, entry + "api/asr", method="POST", data={}).status_code == 400
    assert url(tester, entry + "api/mcp/execution-review", method="POST",
               json={"intent_id": "TI202612140001", "expected_confirmation_token": "secret token"}).status_code == 200
    body = {"nonce": "1" * 32, "view": "workspace", "description": "secret feedback note"}
    assert url(tester, entry + "_trial/feedback", method="POST", data=body).status_code == 201
    assert url(tester, entry + "_trial/feedback", method="POST", data=body).status_code == 200
    exported = url(admin, report_path, headers=headers)
    assert exported.status_code == 200 and b"secret" not in exported.data
    report = exported.json
    assert report["summary"]["draft_orders"] == report["summary"]["ready_orders"] == 1
    assert report["summary"]["phases"] == {"confirming": 1}
    assert stage(report, "workspace_open")["outcomes"] == {"ok": 1}
    assert stage(report, "dispatch")["count"] == 0
    assert stage(report, "conversation")["outcomes"] == {"ok": 1}
    assert stage(report, "voice")["outcomes"] == {"blocked": 1}
    assert stage(report, "review")["outcomes"] == {"attention": 1}
    assert stage(report, "feedback")["outcomes"] == {"ok": 1, "duplicate": 1}
    assert {"stage": "voice", "reason": "invalid_audio", "count": 1} in report["summary"]["failures"]
    assert any(item["request_id"] == chat_id and item["has_original"] for item in report["recent"])
    page = url(admin, f"/manage/usage/{trial_id}", headers=headers)
    assert "上线核查证据" in page.get_data(as_text=True)
    assert f"/manage/turns/{trial_id}/{chat_id}" in page.get_data(as_text=True)
    assert url(admin, f"/manage/trial/{trial_id}/end", method="POST", headers=headers, json=management_version(admin, headers)).status_code == 200
    assert url(admin, report_path, headers=headers).status_code == 200
    other = open_round(admin, headers)["trial"]["id"]
    another = url(admin, f"/manage/usage/{other}/report.json", headers=headers).json
    assert stage(another, "conversation")["count"] == 0
    assert not another["usage_available"]
    assert url(tester, entry + "_trial/usage", method="POST", json={"event": "workspace_open"}).status_code == 410


def test_storage_failure_still_allows_chat_original_evidence_and_feedback(trial_setup, monkeypatch):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    trial = open_round(admin, headers)
    trial_id = trial["trial"]["id"]
    entry = claim(tester, trial["link"]).json["entry"]
    (rounds.root / trial_id / "usage.sqlite3").mkdir()

    def fake_backend(*_args, **_kwargs):
        assert request.get_json()["message"] == "continue"
        return jsonify({"reply": "continue reply"})

    monkeypatch.setattr(single_trial, "proxy_to_runtime", fake_backend)
    chat = url(tester, entry + "api/chat", method="POST", json={"message": "continue"})
    assert chat.json["reply"] == "continue reply"
    assert (rounds.root / trial_id / "turns.sqlite3").is_file()
    assert url(tester, entry + "_trial/feedback", method="POST",
               data={"nonce": "b" * 32, "view": "workspace", "description": "continue feedback"}).status_code == 201


def test_steps_and_percentiles_are_explicit_and_request_scoped(tmp_path):
    metrics = TrialMetrics(tmp_path)

    @measure_stage("intent")
    def route():
        return "model input stays outside metrics"

    assert route() and not collected_steps()
    token = begin_steps()
    try:
        assert route()
        metrics.steps("req_1111111111111111", collected_steps(), "TI202612140001")
    finally:
        end_steps(token)
    assert not collected_steps()
    for elapsed in [1, 2, 20, 25]:
        event_id = metrics.start("req_1111111111111111", "conversation")
        metrics.finish(event_id, "conversation", 200, {}, elapsed)
    row = stage({"summary": metrics.summary()}, "conversation")
    assert (row["count"], row["p50"], row["p95"]) == (4, 2, 25)
    assert stage({"summary": metrics.summary()}, "intent")["count"] == 1
    assert all(item["request_id"] == "req_1111111111111111" for item in metrics.recent())


def test_draft_counts_before_a_formal_number_and_across_turns(tmp_path):
    metrics = TrialMetrics(tmp_path)
    draft_id = "a1b77bee-3da8-4231-87c8-69d244239f8c"
    for phase, intent_id in (("collecting", None), ("confirming", None), ("done", "TI202612140001")):
        event_id = metrics.start("req_1111111111111111", "conversation")
        metrics.finish(event_id, "conversation", 200, {
            "task_type": "pipeline_inspection",
            "ui_state": {"workflow_phase": phase},
            "collected": {"internal_id": draft_id, "intent_id": intent_id},
        }, 20)
        assert metrics.summary()["draft_orders"] == 1
    assert metrics.summary()["ready_orders"] == 1


def test_durable_reminder_and_transport_receipt_are_counted_separately(tmp_path):
    journal = DispatchJournal(tmp_path)
    intent = {"intent_id": "TI202612140001"}
    now = datetime.now(timezone.utc)
    assert journal.trial_outcomes()["states"] == {}
    journal.register_archived(intent)
    assert journal.record_review_due(intent, now, now + timedelta(hours=1))
    assert not journal.record_review_due(intent, now, now + timedelta(hours=1))
    initial = journal.trial_outcomes()
    assert initial["archives"] == initial["reminders"] == initial["reminded_orders"] == 1
    assert initial["states"] == {"PENDING": 1}
    assert initial["attempted_orders"] == 0
    journal.reserve(intent, 3, lambda: 42)
    journal.begin(intent["intent_id"], "mock")
    journal.finish(intent["intent_id"], sent=True)
    assert journal.trial_outcomes()["states"] == {"SENT": 1}
    assert journal.trial_outcomes()["orders"][0]["receipt_ms"] is None
    journal.reconcile("mock", [(42, 3)], received_at=(now + timedelta(seconds=5)).isoformat())
    confirmed = journal.trial_outcomes()
    assert confirmed["attempted_orders"] == 1
    assert confirmed["states"] == {"CONFIRMED": 1}
    assert confirmed["orders"][0]["receipt_ms"] >= 0


@pytest.mark.parametrize("lock_at", ["start", "finish"])
def test_usage_recovery_restores_completed_order_once_after_contention(trial_setup, monkeypatch, lock_at):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    entry = claim(tester, opened["link"]).json["entry"]
    directory = rounds._latest.directory
    report = f"/manage/usage/{directory.name}/report.json"
    metrics = TrialMetrics(directory)
    metrics.start("req_1111111111111111", "conversation")  # No result should be inferred for this request.
    calls = []

    def publish(*args, **kwargs):
        calls.append(True)
        if lock_at == "finish":
            writer.execute("BEGIN IMMEDIATE")
        return jsonify(session_id="A", newly_archived=True, reply="private reply",
                       final_json={"intent_id": "TI2026063001"}, ui_state={"phase": "done"})

    monkeypatch.setattr(single_trial, "proxy_to_runtime", publish)
    with sqlite3.connect(metrics.path) as writer:
        if lock_at == "start":
            writer.execute("BEGIN IMMEDIATE")
        response = url(tester, entry + "api/chat", method="POST", json={"message": "private input"})
        assert response.status_code == 200
        rid = response.headers["X-Request-ID"]
        assert url(admin, report, headers=headers).json["usage_pending"] == 1
        pending, = (directory / "usage_pending").glob("*.json")
        saved = pending.read_bytes()
        assert b"private" not in saved
    rounds.end(directory.name)
    for _ in range(2):
        # Repeat recovery even if the process had stopped just before removing the staged result.
        pending.write_bytes(saved)
        result = url(admin, report, headers=headers).json
        assert not result["usage_pending"] and not pending.exists()
        assert stage(result, "conversation")["outcomes"] == {"pending": 1, "ok": 1}
        row, = [item for item in result["recent"] if item["request_id"] == rid]
        assert row["intent_id"] == "TI2026063001" and row["outcome"] == "ok"
        assert calls == [True]


def test_step_batches_recover_once_and_keep_repeated_measurements(tmp_path):
    metrics = TrialMetrics(tmp_path)
    request_id = "req_0101010101010101"
    metrics.start(request_id, "conversation")
    steps = [(stage, "ok", None, 2, "2026-12-15T00:00:00Z")
             for stage in ("model_call", "model_call", "confirmation", "archive")]
    with sqlite3.connect(metrics.path) as db:
        db.execute("BEGIN IMMEDIATE")
        metrics.steps(request_id, steps, "TI2026063001")
        pending, = metrics.pending.glob("*.json")
        content = pending.read_bytes()
    for _ in range(2):
        pending.write_bytes(content)
        metrics.recover()
        assert not pending.exists()
        rows = metrics.recent()
        assert [row["stage"] for row in rows].count("model_call") == 2
        assert [row["stage"] for row in rows].count("archive") == 1
        assert [row["stage"] for row in rows].count("confirmation") == 1


def test_browser_error_is_durable_under_write_lock_and_recoverable_once(trial_setup, monkeypatch):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    entry = claim(tester, opened["link"]).json["entry"]
    metrics = TrialMetrics(rounds._latest.directory)
    event = "conversation_network_error"

    def notify():
        return url(tester, entry + "_trial/usage", method="POST", json={"event": event})

    assert notify().status_code == 204
    with sqlite3.connect(metrics.path) as db:
        db.execute("BEGIN IMMEDIATE")
        assert notify().status_code == 204
        pending, = metrics.pending.glob("*.json")
        saved = pending.read_bytes()
        with monkeypatch.context() as fault:
            def unavailable(*args):
                raise OSError("full")
            fault.setattr("src.trial_metrics.atomic_bytes", unavailable)
            assert notify().status_code == 503
    metrics.recover()
    assert not pending.exists()
    pending.write_bytes(saved)
    rounds.end(opened["trial"]["id"])
    report = url(admin, f"/manage/usage/{opened['trial']['id']}/report.json", headers=headers).json
    assert stage(report, event)["count"] == 2 and report["usage_pending"] == 0
    assert stage(report, event)["outcomes"] == {"error": 2}


def test_live_and_exported_recovery_state_match_during_rotation_and_expiry(trial_setup, monkeypatch):
    import json

    rounds, app, clock = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    tid = opened["trial"]["id"]
    claim(tester, opened["link"])
    directory = rounds._latest.directory

    def check(pending=False):
        current = url(admin, "/manage/trial", headers=headers).json["trial"]
        report = url(admin, f"/manage/usage/{tid}/report.json", headers=headers).json["trial"]
        assert current == report
        if pending:
            assert current["summary_pending"]
        else:
            assert json.loads((directory / "trial.json").read_text()) == current
        return current

    def recover():
        return url(admin, f"/manage/trial/{tid}/recover", method="POST", headers=headers, json=management_version(admin, headers)).json["link"]

    extend = dict(operation_id="a" * 32, expected_ends_at=check()["ends_at"], minutes=20)
    url(admin, f"/manage/trial/{tid}/extend", method="POST", headers=headers, json=extend)
    link = recover()
    assert check()["recovery_id"]
    assert claim(app.test_client(), link).status_code == 200
    assert not check()["recovery_id"]
    recover()
    assert check()["recovery_id"]
    with monkeypatch.context() as fault:
        def fail(*args):
            raise OSError("disk unavailable")
        fault.setattr(rounds, "_persist", fail)
        clock["tick"] += 601
        assert not check(pending=True)["recovery_id"]
    assert not check()["recovery_id"]
    rounds.end(tid)
    assert check()["status"] == "ended"


def test_recent_keeps_latest_event_across_multiple_backfill_batches(tmp_path, monkeypatch):
    import json

    metrics = TrialMetrics(tmp_path)
    metrics.pending.mkdir()
    batch = dict(request_id=None, intent_id=None,
                 steps=[["workspace_open", "ok", None, None, "2025-01-01T00:00:00.000+00:00"]])
    for i in range(80):
        (metrics.pending / f"steps-{i:032x}.json").write_text(json.dumps(batch))
    monkeypatch.setattr("src.trial_metrics.timestamp", lambda: "2026-01-01T00:00:00.000+00:00")
    for rid in ("req_" + "1" * 16, "req_" + "2" * 16):
        metrics.finish(metrics.start(rid, "feedback"), "feedback", 201, {}, 1)
    metrics.recover()
    metrics.recover()
    recent = metrics.recent()
    assert len(recent) == 80 and len(metrics.recent(100)) == 82
    assert [row["request_id"] for row in recent[:2]] == ["req_" + "2" * 16, "req_" + "1" * 16]


def test_usage_recovery_skips_one_failed_cleanup_and_rotates(tmp_path, monkeypatch):
    from pathlib import Path

    metrics = TrialMetrics(tmp_path)
    with sqlite3.connect(metrics.path) as db:
        db.execute("BEGIN IMMEDIATE")
        for i in range(3):
            event = metrics.start(f"req_{i:016x}", "feedback")
            metrics.finish(event, "feedback", 201, {}, 1)
    blocked = min(metrics.pending.glob("*.json"))
    unlink = Path.unlink

    def fail_one(path, *args, **kwargs):
        if path == blocked:
            raise PermissionError("one file busy")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patcher:
        patcher.setattr(Path, "unlink", fail_one)
        for _ in range(3):
            metrics.recover(limit=1)
        assert list(metrics.pending.glob("*.json")) == [blocked]
        assert len(metrics.recent()) == 3
    metrics.recover()
    assert not list(metrics.pending.glob("*.json")) and len(metrics.recent()) == 3
