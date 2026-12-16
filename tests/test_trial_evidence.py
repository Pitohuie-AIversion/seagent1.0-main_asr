from io import BytesIO
from threading import RLock
from types import SimpleNamespace

import single_trial
from src.trial_evidence import TRIAL_REQUEST_HEADER, TrialEvidence
from tests.test_single_trial import admin_headers, claim, management_version, open_round, trial_setup, url


def test_original_text_drafts_and_recording_stay_with_the_round(trial_setup, monkeypatch):
    import web_backend
    from src.slot_store import SlotStore
    from src.trial_operations import operation_result

    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    trial_id = opened["trial"]["id"]
    entry = claim(tester, opened["link"]).json["entry"]
    directory = rounds.root / trial_id
    evidence = TrialEvidence(directory)
    monkeypatch.setenv("SEAGENT_TRIAL_EVIDENCE_DIR", str(directory))
    audio = b"original audio test bytes\x00\xdd"

    def transcribe(path, *, language):
        assert path.read_bytes() == audio
        assert language == "Chinese"
        return {"text": "巡检 原文", "segments": [], "language_hint": "Chinese", "device": "test", "elapsed_ms": 3}

    monkeypatch.setattr(web_backend, "_shared_asr", SimpleNamespace(transcribe_file=transcribe))
    monkeypatch.setattr(web_backend, "normalize_terminology", lambda raw: {
        "corrected_text": "巡检 修正", "normalization_changed": True, "replacements": [], "warnings": [],
    })
    mgr = SimpleNamespace(
        _session_lock=RLock(), slot_store=SlotStore(), task_state={"water_depth": 100}, phase="collecting", mode="normal",
        _last_built_json=None, _last_missing=[], task_id_preview=None,
    )

    def process(message, *, request_id, language):
        assert evidence.get(request_id)["submission"]["message"].strip() == message
        if message == "失败用例":
            raise ValueError("synthetic failure")
        mgr.task_state["water_depth"] = 300
        mgr.slot_store.advance_draft_after(mgr.slot_store.version)
        return "已更新水深至 300 米"

    mgr.process = process
    session_id = "trial-evidence-test"
    rounds._latest.session_id = session_id
    monkeypatch.setitem(web_backend._sessions_manager, session_id, mgr)
    monkeypatch.setattr(web_backend, "build_frontend_ui_state", lambda manager: {"phase": manager.phase})

    def proxy(_runtime, path, request_id, *, capture):
        forwarded = {"X-Request-ID": request_id}
        if capture:
            forwarded[TRIAL_REQUEST_HEADER] = request_id
        return web_backend.app.test_client().open(
            "/" + path, method=single_trial.request.method, data=single_trial.request.get_data(),
            content_type=single_trial.request.content_type, headers=forwarded,
        )

    monkeypatch.setattr(single_trial, "proxy_to_runtime", proxy)
    asr = url(tester, entry + "api/asr", method="POST",
              data={"session_id": session_id, "language": "Chinese", "audio": (BytesIO(audio), "speech.wav")})
    assert asr.status_code == 200
    voice_id = asr.headers["X-Request-ID"]
    voice = evidence.get(voice_id)
    assert voice["result"]["text"] == "巡检 原文"
    assert voice["result"]["corrected_text"] == "巡检 修正"
    assert voice["submission"]["session_id"] == session_id
    assert evidence.audio(voice_id) == audio
    message = "  改成 300 米 <script>原文</script>  "
    chat = url(tester, entry + "api/chat", method="POST", headers={"X-Trial-Session-Epoch": "0"}, json={
        "expected_slot_version": 0,
        "session_id": session_id, "message": message, "language": "zh", "source": "voice",
        "asr_request_id": voice_id, "request_id": "client-supplied-id",
    })
    assert chat.status_code == 200
    chat_id = chat.headers["X-Request-ID"]
    assert chat_id == chat.json["request_id"] != "client-supplied-id"
    receipt = operation_result(directory, chat_id)
    assert receipt["session_id"] == session_id and receipt["slot_version"] == 1
    assert receipt["outcome"] == "ok" and message not in str(receipt)
    record = evidence.get(chat_id)
    assert record["submission"]["message"] == message
    assert record["submission"]["asr_request_id"] == voice_id
    assert record["result"]["reply"] == "已更新水深至 300 米"
    assert record["draft_before"]["state"]["water_depth"] == 100
    assert record["draft_after"]["state"]["water_depth"] == 300
    assert evidence.path.stat().st_mode & 0o777 == 0o600

    failed = url(tester, entry + "api/chat", method="POST",
                 headers={"X-Trial-Session-Epoch": "0"},
                 json={"session_id": session_id, "expected_slot_version": 1, "message": "失败用例", "language": "zh"})
    assert failed.status_code == 400
    failed_record = evidence.get(failed.headers["X-Request-ID"])
    assert failed_record["submission"]["message"] == "失败用例"
    assert failed_record["status"] == 400
    assert failed_record["result"]["error"] == "ValidationError"
    assert failed_record["draft_before"] == failed_record["draft_after"]

    context = {"nonce": "e" * 32, "view": "workspace"}
    assert url(tester, entry + "_trial/feedback/context", method="POST", json=context).status_code == 200
    report = url(tester, entry + "_trial/feedback", method="POST", data={**context, "description": "复核记录"})
    assert report.status_code == 201
    feedback = url(admin, f"/manage/feedback/{trial_id}/{report.json['id']}", headers=headers)
    chat_url = f"/manage/turns/{trial_id}/{chat_id}"
    assert chat_url in feedback.get_data(as_text=True)
    detail = url(admin, chat_url, headers=headers)
    assert "<script>原文</script>" not in detail.get_data(as_text=True)
    assert "&lt;script&gt;原文&lt;/script&gt;" in detail.get_data(as_text=True)
    assert "草稿字段变化 · water_depth" in detail.get_data(as_text=True)
    voice_url = f"/manage/turns/{trial_id}/{voice_id}"
    assert voice_url in detail.get_data(as_text=True)
    assert url(tester, chat_url).status_code == 401
    assert url(tester, voice_url + "/audio").status_code == 401
    download = url(admin, voice_url + "/audio", headers=headers)
    assert download.headers["Content-Disposition"].startswith("attachment")
    assert download.data == audio

    assert url(admin, f"/manage/trial/{trial_id}/end", method="POST", headers=headers, json=management_version(admin, headers)).status_code == 200
    next_round = open_round(admin, headers)
    next_id = next_round["trial"]["id"]
    assert url(admin, f"/manage/turns/{next_id}/{voice_id}/audio", headers=headers).status_code == 404
    assert url(admin, f"/manage/turns/{trial_id}", headers=headers).status_code == 200
    assert url(admin, voice_url + "/audio", headers=headers).data == audio


def test_records_input_before_proxy_failure_and_does_not_depend_on_feedback(trial_setup, monkeypatch):
    from src.trial_sessions import TrialError

    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    trial_id = opened["trial"]["id"]
    entry = claim(tester, opened["link"]).json["entry"]
    evidence = TrialEvidence(rounds.root / trial_id)
    requests = []

    def fail_proxy(_runtime, _path, request_id, *, capture):
        requests.append(request_id)
        record = evidence.get(request_id)
        assert capture and record["submission"]["message"] == "网关失败时也保留原句"
        assert record["status"] is None
        raise TrialError("测试后台不可用", 502)

    monkeypatch.setattr(single_trial, "proxy_to_runtime", fail_proxy)
    assert url(tester, entry + "api/chat", method="POST", json={"message": "网关失败时也保留原句"}).status_code == 502
    assert evidence.get(requests[0])["status"] == 502
    assert requests[0] in url(admin, f"/manage/turns/{trial_id}", headers=headers).get_data(as_text=True)
    assert not (rounds.root / trial_id / "feedback").exists()


def test_locked_evidence_spends_only_one_timeout_and_recovers_all(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing
    from unittest.mock import patch

    evidence = TrialEvidence(tmp_path)
    with patch.object(evidence, "_write", side_effect=sqlite3.OperationalError("offline")):
        for i in range(12):
            rid = f"req_{i:016x}"
            evidence.begin(rid, "chat", {"message": "test"})
            evidence.finish(rid, 200, {"ok": True})
    with closing(evidence.connect()) as lock, patch.object(evidence, "connect", wraps=evidence.connect) as calls:
        lock.execute("BEGIN EXCLUSIVE")
        evidence.recover()
        assert calls.call_count == 1 and len(evidence.pending_requests()) == 12
    evidence.recover()
    assert len(evidence.pending_requests()) == 2
    evidence.recover()
    assert not evidence.pending_requests() and len(evidence.page(None)[0]) == 12
