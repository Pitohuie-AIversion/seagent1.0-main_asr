import json
from urllib.parse import urlsplit

from tests.test_single_trial import admin_headers, claim, management_version, open_round, trial_setup, url


def post_case(tester, entry, purpose="synthetic private description"):
    body = {"nonce": "a" * 32, "view": "workspace", "description": purpose}
    response = url(tester, entry + "_trial/feedback", method="POST", data=body)
    assert response.status_code == 201
    repeat = url(tester, entry + "_trial/feedback", method="POST", data=body)
    assert repeat.status_code == 200 and repeat.json == response.json
    return response.json


def test_trial_feedback_reaches_regression_and_public_reply_after_the_round(trial_setup):
    rounds, app, _ = trial_setup
    admin, tester, guest = [app.test_client() for _ in range(3)]
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    trial_id = opened["trial"]["id"]
    entry = claim(tester, opened["link"]).json["entry"]
    posted = post_case(tester, entry)
    detail = f"/manage/feedback/{trial_id}/{posted['id']}"
    receipt = urlsplit(posted["receipt_url"])
    assert receipt.path == "/feedback/receipt"
    assert len(receipt.fragment) == 80

    def follow(action, revision, **fields):
        return url(admin, detail + "/followup", method="POST", headers=headers,
                   json={"action": action, "revision": revision, **fields})

    def public(token=receipt.fragment):
        return url(guest, "/feedback/receipt/status", method="POST", json={"receipt": token})

    assert url(guest, receipt.path).status_code == 200
    assert public().json["stage"] == "待分诊"
    unauthorized = receipt.fragment[:-1] + ("a" if receipt.fragment[-1] != "a" else "b")
    assert public(unauthorized).status_code == 404
    assert public(posted["id"]).status_code == 404
    assert url(guest, "/feedback/receipt/status", method="POST", headers={"Origin": "https://other.example"},
               json={"receipt": receipt.fragment}).status_code == 403
    assert url(guest, detail + "/regression").status_code == 401
    assert url(admin, detail + "/followup", method="POST", headers={"Authorization": headers["Authorization"]},
               json={"action": "triage", "revision": 0}).status_code == 403
    assert follow("close", 0, reply="Too soon").status_code == 409
    assert url(admin, detail + "/status", method="POST", headers=headers,
               json={"status": "resolved"}).status_code == 409

    response = follow("triage", 0, category="defect", priority="high", note="private trace and repro analysis")
    assert response.json["stage"] == "triaged"
    assert follow("triage", 0, category="defect", priority="low", note="stale").status_code == 409
    assert posted["id"] in url(admin, "/manage/feedback?stage=triaged",
                               headers=headers).get_data(as_text=True)
    response = follow("reproduce", 1, reproducibility="stable", steps="提交合成巡检任务并修改水深",
                      expected="草稿保留", actual="草稿被清空")
    assert response.json["stage"] == "reproduced"
    candidate = url(admin, detail + "/regression", headers=headers)
    assert candidate.headers["Content-Disposition"].startswith("attachment")
    assert candidate.json["expected"] == "草稿保留"
    assert b"private" not in candidate.data and receipt.fragment.encode() not in candidate.data

    assert follow("fix", 2, commit="not-a-commit", note="fix").status_code == 400
    assert follow("fix", 2, commit="abcd123", note="first fix").json["stage"] == "fixed"
    assert follow("verify", 3, commit="abcd123", verdict="failed", note="still reproduces").json["stage"] == "reproduced"
    assert follow("fix", 4, commit="abcd456", note="second fix").json["stage"] == "fixed"
    assert follow("verify", 5, commit="abcd456", verdict="passed", note="checked").status_code == 400
    assert follow("verify", 5, commit="abcd456", verdict="passed", regression="tests/test_trial_followup.py",
                  note="passed with mock ROS").json["stage"] == "verified"
    assert public().json["reply"] is None

    assert url(admin, f"/manage/trial/{trial_id}/end", method="POST", headers=headers, json=management_version(admin, headers)).status_code == 200
    second = open_round(admin, headers)
    other_entry = claim(tester, second["link"]).json["entry"]
    other_feedback = post_case(tester, other_entry)
    assert public(urlsplit(other_feedback["receipt_url"]).fragment).json["stage"] == "待分诊"
    assert follow("close", 6, reply="问题已修复并通过回归。").json["stage"] == "closed"
    received = public()
    assert received.headers["Cache-Control"] == "no-store"
    assert received.json["reply"] == "问题已修复并通过回归。"
    assert received.json["stage"] == "已回告"
    assert received.json["replied_at"]
    assert set(received.json) == {"id", "stage", "updated_at", "reply", "replied_at"}
    page = url(admin, detail, headers=headers).get_data(as_text=True)
    assert all(text in page for text in ("abcd123", "abcd456", "still reproduces", "处理记录"))
    assert url(admin, detail + "/regression", headers=headers).json["verification"] == "passed"
    assert follow("reopen", 7, note="new evidence came in").json["stage"] == "open"
    assert public().json["reply"] == "问题已修复并通过回归。"
    assert url(admin, detail + "/regression", headers=headers).status_code == 409
    stored = json.loads((rounds.root / trial_id / "feedback" / posted["id"] / "feedback.json").read_text())
    assert len(stored["workflow"]["events"]) == 8


def test_legacy_cases_keep_history_and_use_close_without_inventing_a_fix(trial_setup):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    trial_id = opened["trial"]["id"]
    entry = claim(tester, opened["link"]).json["entry"]
    posted = post_case(tester, entry)
    path = rounds.root / trial_id / "feedback" / posted["id"] / "feedback.json"
    legacy = json.loads(path.read_text())
    del legacy["workflow"]
    del legacy["receipt_secret"]
    legacy["status"] = "resolved"
    path.write_text(json.dumps(legacy))
    detail = f"/manage/feedback/{trial_id}/{posted['id']}"
    assert "此前已处理" in url(admin, detail, headers=headers).get_data(as_text=True)
    assert url(admin, detail + "/followup", method="POST", headers=headers,
               json={"action": "reopen", "revision": 0, "note": "重新核查旧反馈"}).json["stage"] == "open"
    assert url(admin, detail + "/followup", method="POST", headers=headers, json={
        "action": "triage", "revision": 1, "category": "question", "priority": "normal", "note": "已有说明",
    }).json["stage"] == "triaged"
    assert url(admin, detail + "/followup", method="POST", headers=headers, json={
        "action": "close_without_fix", "revision": 2, "resolution": "answered", "reply": "已说明使用步骤。",
    }).json["stage"] == "closed"
    assert url(admin, detail + "/regression", headers=headers).status_code == 409


def test_evidence_lock_preserves_feedback_detail_and_triage(trial_setup):
    import sqlite3
    from src.trial_evidence import TrialEvidence

    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    entry = claim(tester, open_round(admin, headers)["link"]).json["entry"]
    trial = rounds._latest
    rid = url(tester, entry + "api/chat", method="POST", json={"message": "test"}).headers["X-Request-ID"]
    assert url(tester, entry + "_trial/feedback/context", method="POST",
               json=dict(nonce="a" * 32, view="workspace")).status_code == 200
    feedback = post_case(tester, entry, "feedback remains available")
    path = f"/manage/feedback/{trial.id}/{feedback['id']}"
    with sqlite3.connect(TrialEvidence(trial.directory).path) as db:
        db.execute("BEGIN EXCLUSIVE")
        page = url(admin, path, headers=headers)
        assert page.status_code == 200 and "feedback remains available" in page.text
        assert "关联原始记录暂时无法读取" in page.text
        result = url(admin, path + "/followup", method="POST", headers=headers,
                     json=dict(action="triage", revision=0, priority="normal", category="defect", note="test"))
        assert result.json["revision"] == 1
    restored = url(admin, path, headers=headers)
    assert f"/manage/turns/{trial.id}/{rid}" in restored.text and "关联原始记录暂时无法读取" not in restored.text
    assert url(tester, path).status_code == 401
