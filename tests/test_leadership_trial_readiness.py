from datetime import datetime, timezone
import io
import json
import sqlite3

import pytest
from flask import jsonify

import single_trial
from src.dialogue_manager import DialogueManager
from src.trial_evidence import TrialEvidence
from src.slot_store import SlotStore
from src.simulated_time import evaluate_at
from src.trial_schedule import plan_beyond_trial, trial_schedule_window
from src.trial_sessions import TrialRounds
from tests.test_single_trial import TestWorker, admin_headers, claim, management_version, open_round, trial_setup, url


def test_claim_response_can_be_lost_and_admin_recovery_rotates_one_browser(trial_setup, monkeypatch):
    rounds, app, clock = trial_setup
    admin, first, retry, stranger = [app.test_client() for _ in range(4)]
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    trial_id = opened["trial"]["id"]
    assert url(first, "/trial/join").status_code == 200
    proof = first.get_cookie(single_trial.JOIN_COOKIE, path="/trial/join")
    claimed = claim(first, opened["link"])
    entry = claimed.json["entry"]
    retry.set_cookie(single_trial.JOIN_COOKIE, proof.value, path="/trial/join")
    replayed = claim(retry, opened["link"])
    assert replayed.status_code == 200
    assert replayed.json["entry"] == entry
    assert first.get_cookie(single_trial.COOKIE, path=entry).value == retry.get_cookie(single_trial.COOKIE, path=entry).value
    assert url(retry, "/trial/join", method="POST", json={"token": None}).status_code == 200
    assert claim(stranger, opened["link"]).status_code == 410

    monkeypatch.setattr(single_trial, "proxy_to_runtime", lambda *a, **kw: jsonify({
        "reply": "草稿仍在本场", "session_id": "synthetic-current-session",
    }))
    assert url(first, entry + "api/chat", method="POST", json={"message": "测试草稿"}).status_code == 200
    ends_at = rounds.status()["ends_at"]
    clock["tick"] = 60
    recovered = url(admin, f"/manage/trial/{trial_id}/recover", headers=headers, method="POST", json=management_version(admin, headers))
    assert url(first, entry + "_trial/status").status_code == 200
    assert recovered.json["link"] != opened["link"]
    resumed = claim(stranger, recovered.json["link"])
    assert resumed.json == {"entry": entry, "session_id": "synthetic-current-session"}
    assert rounds.status()["ends_at"] == ends_at
    assert url(first, entry + "_trial/status").status_code == 403
    assert claim(first, recovered.json["link"]).status_code == 410
    assert claim(stranger, recovered.json["link"]).status_code == 200


def test_trial_remembers_replacement_session_after_history_reset(trial_setup, monkeypatch):
    _, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    result = {"ok": True, "reset": True, "session_id": "replacement", "can_return": True}
    monkeypatch.setattr(single_trial, "proxy_to_runtime", lambda *a, **kw: jsonify(result))
    trial_setup[0]._latest.session_id = "old"
    for epoch, expected in enumerate(("replacement", None)):
        payload = dict(session_id="old" if not epoch else "replacement", expected_slot_version=0,
                       client_reset_id=str(epoch) * 32)
        assert url(tester, entry + "api/reset", method="POST", headers={"X-Trial-Session-Epoch": str(epoch)},
                   json=payload).status_code == 200
        assert url(tester, entry + "_trial/status").json["session_id"] == expected
        result.pop("session_id", None)


def test_replayed_reset_cannot_displace_a_newer_trial_session(trial_setup, monkeypatch):
    _, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    result = {"session_id": "child"}
    monkeypatch.setattr(single_trial, "proxy_to_runtime", lambda *a, **kw: jsonify(result))
    url(tester, entry + "api/chat", method="POST", json={"message": "draft"})
    payload = {"client_reset_id": "a" * 32, "session_id": "child", "preserve_return": True, "expected_slot_version": 0}
    result.update(reset=True, ok=True, session_id="replacement", can_return=True)
    for _ in range(2):
        assert url(tester, entry + "api/reset", method="POST", headers={"X-Trial-Session-Epoch": "0"}, json=payload).status_code == 200
        assert url(tester, entry + "_trial/status").json["session_id"] == "replacement"
    result["session_id"] = "newer"
    url(tester, entry + "api/chat", method="POST", headers={"X-Trial-Session-Epoch": "1"},
        json={"session_id": "replacement", "message": "new", "expected_slot_version": 0})
    result["session_id"] = "replacement"
    assert url(tester, entry + "api/reset", method="POST", headers={"X-Trial-Session-Epoch": "0"}, json=payload).status_code == 409
    assert url(tester, entry + "_trial/status").json["session_id"] == "newer"


def test_clear_first_turn_invalidates_late_results_and_survives_reload(trial_setup, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    _, app, _ = trial_setup
    admin, tester, other = (app.test_client() for _ in range(3))
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    other.set_cookie(single_trial.COOKIE, tester.get_cookie(single_trial.COOKIE, path=entry).value, path=entry)
    entered, release = Event(), Event()

    def reply(*args, **kwargs):
        if not entered.is_set():
            entered.set()
            assert release.wait(10)
            return jsonify(session_id="cancelled")
        return jsonify(session_id="new-draft")

    monkeypatch.setattr(single_trial, "proxy_to_runtime", reply)
    clear = entry + "_trial/session/new"
    status = entry + "_trial/status"
    original = {"X-Trial-Session-Epoch": "0"}
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(url, other, entry + "api/chat", method="POST",
                             headers=original, json={"message": "first"})
        try:
            assert entered.wait(5)
            for _ in range(2):
                response = url(tester, clear, method="POST", headers=original, json={"client_reset_id": "b" * 32})
                assert response.status_code == 200 and response.json["session_epoch"] == 1
            assert url(tester, status).json["session_id"] is None
            assert url(tester, entry + "api/chat", method="POST", headers=original,
                       json={"message": "stale"}).status_code == 409
            current = {"X-Trial-Session-Epoch": "1"}
            assert url(tester, entry + "api/chat", method="POST", headers=current,
                       json={"message": "new"}).status_code == 200
        finally:
            release.set()
        assert future.result().status_code == 409
    assert url(tester, status).json["session_id"] == "new-draft"
    assert url(tester, clear, method="POST", headers=original, json={"client_reset_id": "b" * 32}).status_code == 409
    # A second tab can still show the welcome screen at the same epoch.
    stale = url(tester, clear, method="POST", headers=current,
                json={"session_id": None, "client_reset_id": "c" * 32})
    assert stale.status_code == 409 and stale.json["error"] == "SessionChanged"
    assert url(tester, status).json["session_id"] == "new-draft"
    monkeypatch.setattr(single_trial, "missing_session", lambda *_: True)
    for _ in range(2):
        explicit = url(tester, clear, method="POST", headers=current,
                       json={"expected_session_id": "new-draft", "client_reset_id": "d" * 32})
        assert explicit.status_code == 200
    assert url(tester, status).json["session_id"] is None
    assert url(tester, status).json["session_epoch"] == 2


def test_expired_trial_accepts_only_feedback_prepared_before_expiry(trial_setup):
    rounds, app, clock = trial_setup
    admin, tester, other = [app.test_client() for _ in range(3)]
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    entry = claim(tester, opened["link"]).json["entry"]
    feedback = {"nonce": "e" * 32, "view": "workspace", "description": "接近结束时打开的反馈"}
    prepared = url(tester, entry + "_trial/feedback/context", method="POST",
                   json={"nonce": feedback["nonce"], "view": feedback["view"]})
    feedback["submit_token"] = prepared.json["submit_token"]
    clock["tick"] = 240
    status = url(tester, entry + "_trial/status")
    assert status.status_code == 410 and status.json["feedback_until"]
    assert url(tester, entry + "api/chat", method="POST", json={"message": "不会继续处理"}).status_code == 410
    assert url(tester, entry + "_trial/feedback/context", method="POST",
               json={"nonce": "a" * 32, "view": "workspace"}).status_code == 410
    assert url(tester, entry + "_trial/feedback", method="POST", data={**feedback, "nonce": "a" * 32}).status_code == 410
    assert url(other, entry + "_trial/feedback", method="POST", data=feedback).status_code == 410
    open_round(admin, headers)
    assert url(tester, entry + "_trial/feedback", method="POST", data=feedback).status_code == 201
    clock["tick"] = 540
    assert url(tester, entry + "_trial/feedback", method="POST", data=feedback).status_code == 410


def test_damaged_history_isolated_and_device_probe_does_not_claim(trial_setup):
    rounds, app, _ = trial_setup
    broken = rounds.root / ("e" * 16)
    broken.mkdir()
    (broken / "trial.json").write_text("{", encoding="utf-8")
    recovered = TrialRounds(rounds.root, runtime_factory=TestWorker)
    assert recovered.status() is None
    assert (broken / "trial.json").read_text(encoding="utf-8") == "{"

    admin, tester = [app.test_client() for _ in range(2)]
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    assert url(tester, "/trial/device-check/status").json == {"cookie": False}
    assert url(tester, "/trial/device-check").status_code == 200
    assert url(tester, "/trial/device-check/status").json == {"cookie": True}
    assert url(tester, "/trial/device-check/status").json == {"cookie": False}
    assert url(admin, "/manage/trial", headers=headers).json == opened


def test_contended_sqlite_preserves_input_audio_result_and_draft_then_recovers(trial_setup, monkeypatch):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    trial_id = opened["trial"]["id"]
    entry = claim(tester, opened["link"]).json["entry"]
    evidence = TrialEvidence(rounds.root / trial_id)
    monkeypatch.setattr(single_trial, "proxy_to_runtime", lambda *a, **kw: jsonify({
        "reply": "已接收", "corrected_text": "合成音频转写",
    }))
    assert url(tester, entry + "api/chat", method="POST", json={"message": "首个请求"}).status_code == 200
    with sqlite3.connect(evidence.path) as writer:
        writer.execute("BEGIN IMMEDIATE")
        audio = b"synthetic wav payload"
        response = url(tester, entry + "api/asr", method="POST",
                       data={"audio": (io.BytesIO(audio), "audit.wav"), "language": "zh"})
        request_id = response.headers["X-Request-ID"]
        assert response.status_code == 200
        assert request_id in evidence.pending_inputs()
        assert evidence.audio(request_id) == audio
        assert evidence.get(request_id)["result"]["corrected_text"] == "合成音频转写"
        report = url(admin, f"/manage/usage/{trial_id}/report.json", headers=headers).json
        assert report["evidence"]["staged"] == 1 and report["evidence"]["missing"] == 0
        assert not next(check["observed"] for check in report["checks"] if check["label"] == "原始记录完整入库")
        listing = url(admin, f"/manage/turns/{trial_id}", headers=headers).get_data(as_text=True)
        assert "待补入" in listing and request_id in listing
    evidence.recover()
    assert not evidence.pending_inputs()
    assert evidence.audio(request_id) == audio
    assert evidence.get(request_id)["submission"]["filename"] == "audit.wav"

    with sqlite3.connect(evidence.path) as writer:
        writer.execute("BEGIN IMMEDIATE")
        class Manager:
            phase, mode = "collecting", "normal"
            task_state, _last_built_json = {"water_depth": 50}, {}
        request_id = "req_0123456789abcdef"
        evidence.begin(request_id, "chat", {"message": "修改"})
        evidence.capture_draft(request_id, "before", Manager(), "trial-session")
        Manager.task_state = {"water_depth": 60}
        evidence.capture_draft(request_id, "after", Manager(), "trial-session")
        assert evidence.get(request_id)["draft_before"]["state"] == {"water_depth": 50}
    evidence.recover()
    assert evidence.get(request_id)["draft_after"]["state"] == {"water_depth": 60}


def test_total_input_storage_failure_is_visible_even_with_older_good_evidence(trial_setup, monkeypatch):
    rounds, app, _ = trial_setup
    tester, admin = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    trial_id = opened["trial"]["id"]
    entry = claim(tester, opened["link"]).json["entry"]
    monkeypatch.setattr(single_trial, "proxy_to_runtime", lambda *a, **kw: jsonify({"reply": "已接收"}))
    assert url(tester, entry + "api/chat", method="POST", json={"message": "正常落盘"}).status_code == 200

    def fail(*_args, **_kwargs):
        raise OSError("synthetic: unavailable storage")

    monkeypatch.setattr(TrialEvidence, "begin", fail)
    accepted = url(tester, entry + "api/chat", method="POST", json={"message": "故障时保持主流程"})
    assert accepted.status_code == 200
    report = url(admin, f"/manage/usage/{trial_id}/report.json", headers=headers).json
    assert (report["evidence"]["accepted"], report["evidence"]["saved"], report["evidence"]["missing"]) == (2, 1, 1)
    assert not next(item for item in report["checks"] if item["label"] == "原始记录完整入库")["observed"]
    assert any(event["request_id"] == accepted.headers["X-Request-ID"] and not event["has_original"]
               for event in report["recent"])


def test_usage_report_links_older_originals_beyond_the_evidence_list_page(trial_setup):
    rounds, app, _ = trial_setup
    admin = app.test_client()
    headers = admin_headers(admin)
    trial_id = open_round(admin, headers)["trial"]["id"]
    directory = rounds.root / trial_id
    evidence = TrialEvidence(directory)
    metrics = single_trial.TrialMetrics(directory)
    for number in range(51):
        request_id = f"req_{number:016x}"
        event = metrics.start(request_id, "conversation")
        evidence.begin(request_id, "chat", {"message": "合成原始记录"})
        evidence.finish(request_id, 200, {"reply": "测试回复"})
        metrics.finish(event, "conversation", 200, {}, 1)
    rows, _ = evidence.page(None)
    assert not any(row["request_id"] == "req_0000000000000000" for row in rows)
    report = url(admin, f"/manage/usage/{trial_id}/report.json", headers=headers).json
    assert any(event["request_id"] == "req_0000000000000000" and event["has_original"]
               for event in report["recent"])


def test_plan_window_rejects_out_of_round_confirmation_and_feed_link_keeps_lease(trial_setup, monkeypatch):
    manager = DialogueManager.__new__(DialogueManager)
    manager.slot_store = SlotStore()
    manager.phase = "confirming"
    manager._last_built_json = {"start_time": "2026-12-14T11:00:00"}
    manager._reply_in_english = False
    manager.conversation_history = []
    now = datetime(2026, 12, 14, 2, tzinfo=timezone.utc)
    with trial_schedule_window("2026-12-14T03:00:00+00:00"), evaluate_at(now):
        assert plan_beyond_trial("2026-12-14T10:59:00") is None
        assert plan_beyond_trial("2026-12-14T02:59:01Z") == datetime(2026, 12, 14, 2, 59, tzinfo=timezone.utc)
        assert "为本场到点复检留出时间" in manager._handle_final_publish_confirmation("确认", "test-confirmation")
        assert manager.phase == "confirming"
    late_now = datetime(2026, 12, 14, 2, 59, 30, tzinfo=timezone.utc)
    with trial_schedule_window("2026-12-14T03:00:00+00:00"), evaluate_at(late_now):
        assert plan_beyond_trial("2026-12-14T10:59:25") is None
    assert plan_beyond_trial("2026-12-14T11:00:00") is None

    _, app, _ = trial_setup
    tester, admin = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    entry = claim(tester, open_round(admin, headers)["link"]).json["entry"]
    intent = "TI202612140001"
    monkeypatch.setattr(single_trial, "proxy_to_runtime", lambda *a, **kw: jsonify({
        "code": 200, "events": [{"event_id": 1, "intent_id": intent, "scheduled_for": "2026-12-14T02:00:00Z",
                                 "review_url": "/dashboard?intent_id=" + intent}],
    }))
    feed = url(tester, entry + "api/mcp/execution-review-events").json
    assert feed["events"][0]["review_url"] == entry + "dashboard?intent_id=" + intent


def test_partial_worker_response_returns_json_and_saves_outcome(trial_setup, monkeypatch):
    from http.client import IncompleteRead
    from types import SimpleNamespace
    from unittest.mock import Mock

    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    entry = claim(tester, opened["link"]).json["entry"]
    worker = Mock()
    worker.getresponse.return_value = SimpleNamespace(
        headers={"Content-Type": "application/json"}, status=200,
        read=Mock(side_effect=IncompleteRead(b'{"reply":', 9)),
    )
    monkeypatch.setattr(single_trial, "HTTPConnection", Mock(return_value=worker))
    response = url(tester, entry + "api/chat", method="POST", json={"message": "合成对话"})
    assert response.status_code == 502
    request_id = response.json["request_id"]
    assert response.headers["X-Request-ID"] == request_id
    evidence = TrialEvidence(rounds.root / opened["trial"]["id"]).get(request_id)
    assert evidence["status"] == 502 and evidence["result"]["request_id"] == request_id
    worker.close.assert_called_once()


def test_trial_reports_latest_start_and_updates_after_extension(trial_setup):
    _, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    entry = claim(tester, opened["link"]).json["entry"]

    def latest():
        data = url(tester, entry + "_trial/status").json
        limit = datetime.fromisoformat(data["latest_start_at"])
        assert (datetime.fromisoformat(data["ends_at"]) - limit).total_seconds() == 60
        return limit

    before = latest()
    response = url(admin, "/manage/trial/" + opened["trial"]["id"] + "/extend",
                   method="POST", json={"minutes": 5, "operation_id": "c" * 32,
                                        "expected_ends_at": url(tester, entry + "_trial/status").json["ends_at"]},
                   headers=headers)
    assert response.status_code == 200
    assert (latest() - before).total_seconds() == 300


@pytest.mark.parametrize("archived", [False, True])
def test_late_chat_cannot_reselect_parent_after_history_switch(trial_setup, monkeypatch, archived):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    _, app, _ = trial_setup
    admin, tester, other = (app.test_client() for _ in range(3))
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    other.set_cookie(single_trial.COOKIE, tester.get_cookie(single_trial.COOKIE, path=entry).value, path=entry)
    entered, release = Event(), Event()

    def proxy(runtime, path, *args, **kw):
        if single_trial.request.json.get("message") == "slow":
            entered.set()
            assert release.wait(10)
            if archived:
                return jsonify(session_id="A", newly_archived=True, final_json={"intent_id": "TI2026063001"},
                               ros2_dispatch={"state": "PENDING"})
        return jsonify(session_id="B" if path == "api/history/load" else "A")

    monkeypatch.setattr(single_trial, "proxy_to_runtime", proxy)
    url(tester, entry + "api/chat", method="POST", json={"message": "first"})
    epoch = url(tester, entry + "_trial/status").json["session_epoch"]
    headers = {"X-Trial-Session-Epoch": str(epoch)}
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(url, other, entry + "api/chat", method="POST", headers=headers,
                             json={"session_id": "A", "message": "slow", "expected_slot_version": 0})
        try:
            assert entered.wait(5)
            switched = url(tester, entry + "api/history/load", method="POST", headers=headers,
                           json={"session_id": "A", "history_id": "old.json", "open_separately": True})
        finally:
            release.set()
        result = future.result()
        if archived:
            assert result.status_code == 200 and result.json["selection_changed"]
            assert result.json["newly_archived"] and result.json["ros2_dispatch"]["state"] == "PENDING"
            rid = result.headers["X-Request-ID"]
            directory = trial_setup[0]._latest.directory
            assert TrialEvidence(directory).get(rid)["status"] == 200
            with sqlite3.connect(directory / "usage.sqlite3") as db:
                assert db.execute("SELECT outcome FROM metrics WHERE request_id=?", (rid,)).fetchone() == ("ok",)
        else:
            assert result.status_code == 409
    assert switched.json["session_epoch"] == epoch + 1
    assert url(tester, entry + "_trial/status").json["session_id"] == "B"
    assert url(other, entry + "api/chat", method="POST", headers=headers,
               json={"session_id": "A", "message": "stale"}).status_code == 409
    resumed = url(tester, entry + "api/session/resume", method="POST",
                  headers={"X-Trial-Session-Epoch": str(epoch + 1)}, json={"session_id": "B", "expected_slot_version": 0})
    assert resumed.json["session_id"] == "A" and resumed.json["session_epoch"] == epoch + 2


@pytest.mark.parametrize("archived", [False, True])
def test_expiry_after_worker_reply_keeps_only_committed_order_in_usage(trial_setup, monkeypatch, archived):
    rounds, app, clock = trial_setup
    admin, tester = app.test_client(), app.test_client()
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    trial = rounds._latest

    def proxy(*args, **kwargs):
        clock["tick"] = trial.deadline + 1
        return jsonify(session_id="A", newly_archived=archived,
                       final_json={"intent_id": "TI2026063001"} if archived else None)

    monkeypatch.setattr(single_trial, "proxy_to_runtime", proxy)
    result = url(tester, entry + "api/chat", method="POST", json={"message": "确认发布"})
    assert result.status_code == 410 and b"TI2026063001" not in result.data
    assert trial.session_id is None and trial.status == "expired"
    rid = result.headers["X-Request-ID"]
    assert TrialEvidence(trial.directory).get(rid)["result"]["newly_archived"] is archived
    with sqlite3.connect(trial.directory / "usage.sqlite3") as db:
        rows = db.execute("SELECT outcome,reason,intent_id FROM metrics WHERE request_id=?", (rid,)).fetchall()
    assert rows == ([("ok", "receipt_HTTP_410", "TI2026063001")] if archived else [("blocked", "HTTP_410", None)])


def test_reset_lost_before_proxy_commit_recovers_on_reload(trial_setup, monkeypatch):
    _, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    attempts = []

    def proxy(runtime, path, *args, **kw):
        if path == "api/reset":
            attempts.append(single_trial.request.json)
            if len(attempts) == 1:
                raise single_trial.TrialError("lost after worker commit", 502)
            return jsonify(reset=True, ok=True, session_id="replacement", can_return=True)
        return jsonify(session_id="child")

    monkeypatch.setattr(single_trial, "proxy_to_runtime", proxy)
    url(tester, entry + "api/chat", method="POST", json={"message": "first"})
    payload = {"session_id": "child", "preserve_return": True, "expected_slot_version": 0, "client_reset_id": "a" * 32}
    assert url(tester, entry + "api/reset", method="POST", headers={"X-Trial-Session-Epoch": "0"}, json=payload).status_code == 502
    status = url(tester, entry + "_trial/status").json
    assert status["pending_reset_id"] == payload["client_reset_id"]
    assert url(tester, entry + "api/reset", method="POST", headers={"X-Trial-Session-Epoch": "0"}, json=payload).json["can_return"]
    assert attempts == [payload, payload]
    status = url(tester, entry + "_trial/status").json
    assert status["session_id"] == "replacement" and not status.get("pending_reset_id")


def test_only_original_first_turn_can_retry_without_session_id(trial_setup, monkeypatch):
    _, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    monkeypatch.setattr(single_trial, "proxy_to_runtime", lambda *a, **kw: jsonify(session_id="first"))
    headers = {"X-Trial-Session-Epoch": "0"}
    for turn, expected in (("a", 200), ("a", 200), ("b", 409)):
        response = url(tester, entry + "api/chat", method="POST", headers=headers,
                       json={"session_id": None, "message": "first", "client_turn_id": turn * 32})
        assert response.status_code == expected


def test_first_retry_requires_replay_and_cannot_select_a_different_session(trial_setup, monkeypatch):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    data = dict(session_id=None, message="首条", client_turn_id="a" * 32)
    headers = {"X-Trial-Session-Epoch": "0"}
    seen = []

    def proxy(*args, **kwargs):
        seen.append(getattr(single_trial.g, "replay_only", False))
        return jsonify(session_id="original" if len(seen) == 1 else "wrong")

    monkeypatch.setattr(single_trial, "proxy_to_runtime", proxy)
    assert url(tester, entry + "api/chat", method="POST", headers=headers, json=data).status_code == 200
    assert url(tester, entry + "api/chat", method="POST", headers=headers, json=data).status_code == 409
    assert seen == [False, True]
    assert rounds.session_snapshot(rounds._latest) == ("original", 0, None)


def test_history_save_rejection_releases_only_its_pending_reset(trial_setup, monkeypatch):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    rounds._latest.session_id = "draft"
    monkeypatch.setattr(single_trial, "proxy_to_runtime", lambda *a, **kw:
                        single_trial.make_response(jsonify(error="HistorySavePending"), 503))
    payload = {"session_id": "draft", "preserve_return": True, "expected_slot_version": 0, "client_reset_id": "c" * 32}
    assert url(tester, entry + "api/reset", method="POST", headers={"X-Trial-Session-Epoch": "0"}, json=payload).status_code == 503
    status = url(tester, entry + "_trial/status").json
    assert status["session_id"] == "draft" and status["pending_reset_id"] is None


@pytest.mark.parametrize("restart", [True, False])
def test_failed_end_summary_remains_visible_and_preserves_operator_reason(trial_setup, monkeypatch, restart):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    entry = claim(tester, open_round(admin, headers)["link"]).json["entry"]
    trial = rounds._latest
    body = management_version(admin, headers)
    path = f"/manage/trial/{trial.id}/end"
    report = f"/manage/usage/{trial.id}/report.json"

    def unavailable(*args):
        raise OSError("trial.json temporarily unavailable")

    with monkeypatch.context() as fault:
        fault.setattr(rounds, "_persist", unavailable)
        result = url(admin, path, headers=headers, method="POST", json=body)
        assert result.status_code == 200 and result.json["trial"]["summary_pending"]
        assert not trial.runtime.is_running()
        assert url(tester, entry + "_trial/status").status_code == 410
        summary = url(admin, report, headers=headers).json["trial"]
        assert summary["status"] == "ended" and summary["reason"] == "operator_ended"
        assert summary["summary_pending"]
        assert "待补写" in url(admin, "/manage/usage", headers=headers).get_data(as_text=True)
    if restart:
        TrialRounds(rounds.root, runtime_factory=TestWorker).close()
    else:
        assert url(admin, path, headers=headers, method="POST", json=body).status_code == 200
        open_round(admin, headers)
    stored = json.loads((trial.directory / "trial.json").read_text())
    assert stored["ended_at"] == summary["ended_at"] and stored["reason"] == "operator_ended"
    assert not stored.get("summary_pending")
