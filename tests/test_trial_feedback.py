import io
import json

from flask import Response
from PIL import Image, PngImagePlugin

from src.trial_diagnostics import TrialDiagnostics
from tests.test_single_trial import admin_headers, claim, management_version, open_round, trial_setup, url


def png():
    stream = io.BytesIO()
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("PrivateNote", "should be removed")
    Image.new("RGB", (7, 5), "blue").save(stream, "PNG", pnginfo=metadata)
    stream.seek(0)
    return stream


def test_frozen_context_only_reads_matching_structured_logs(tmp_path):
    diagnostics = TrialDiagnostics()
    trial_id = "a" * 16
    nonce = "1" * 32
    first = diagnostics.begin(trial_id, "api/chat", "POST")
    diagnostics.begin(trial_id, "api/mcp/dispatch", "GET")
    diagnostics.begin(trial_id, "api/mcp/status", "GET")
    latest_status = diagnostics.begin(trial_id, "api/mcp/status", "GET")
    diagnostics.finish(latest_status, 200, Response(
        '{"mcp_connected":true,"telemetry_fresh":false}', mimetype="application/json"
    ))
    diagnostics.capture(trial_id, "f" * 32, "monitor")
    monitor = diagnostics.snapshot(trial_id, tmp_path, "f" * 32, "monitor")
    assert len(monitor["requests"]) == 2
    assert monitor["requests"][-1]["request_id"] == latest_status[1]
    assert monitor["requests"][-1]["telemetry_fresh"] is False
    diagnostics.capture(trial_id, nonce, "workspace")
    later = diagnostics.begin(trial_id, "api/chat", "POST")
    diagnostics.finish(first, 200, Response('{"ui_state":{"phase":"collecting"}}', mimetype="application/json"))
    diagnostics.capture(trial_id, nonce, "workspace")
    logs = tmp_path / "runtime" / "log"
    logs.mkdir(parents=True)
    entries = [
        {"request_id": first[1], "phase_to": "collecting", "status": 200, "elapsed_ms": 10,
         "prompt": "not retained", "authorization": "not retained", "constraint_ids": ["C032", "not a code"]},
        {"request_id": later[1], "phase_to": "done", "status": 200},
    ]
    (logs / "worker.log").write_text(
        "\n".join(f"INFO backend: api_request {json.dumps(event)}" for event in entries), encoding="utf-8"
    )
    snapshot = diagnostics.snapshot(trial_id, tmp_path, nonce, "workspace")
    assert [item["request_id"] for item in snapshot["requests"]] == [first[1]]
    assert snapshot["requests"][0]["outcome"] == "pending"
    assert snapshot["backend_logs"] == [{
        "request_id": first[1], "phase_to": "collecting", "status": 200, "elapsed_ms": 10,
        "constraint_ids": ["C032"],
    }]
    assert "not retained" not in json.dumps(snapshot)
    assert snapshot["version"]["ros_mode"] == "mock"


def test_monitor_feedback_keeps_failure_and_latest_order_samples(tmp_path):
    diagnostics = TrialDiagnostics()
    trial_id = "a" * 16

    def record(path, method, status, **data):
        key = diagnostics.begin(trial_id, "api/mcp/" + path, method)
        diagnostics.finish(key, status, Response(json.dumps(data), mimetype="application/json"))
        return key[1]

    failed = record("execution-review", "POST", 409, error="ReviewFailed")
    for _ in range(25):
        record("status", "GET", 200, mcp_connected=True)
        latest = record("dispatch", "GET", 200, intent_id="TI1", dispatch_state="DEFERRED")
    other = record("dispatch", "GET", 200, intent_id="TI2", dispatch_state="DEFERRED")
    paused = record("dispatch", "GET", 200, intent_id="TI1", dispatch_state="DEFERRED",
                    execution_control="pause")
    sent = record("dispatch", "GET", 200, intent_id="TI2", dispatch_state="SENT")
    diagnostics.capture(trial_id, "1" * 32, "monitor")
    snapshot = diagnostics.snapshot(trial_id, tmp_path, "1" * 32, "monitor")
    requests = snapshot["requests"]
    assert len(requests) == 6
    assert [r["request_id"] for r in requests if r["path"] != "/api/mcp/status"] == [
        failed, latest, other, paused, sent,
    ]
    assert requests[0]["error_code"] == "ReviewFailed"
    for index in range(55):
        last = record("dispatch", "GET", 200, intent_id=f"T{index}", dispatch_state="SENT")
    diagnostics.capture(trial_id, "2" * 32, "monitor")
    records = diagnostics.snapshot(trial_id, tmp_path, "2" * 32, "monitor")["requests"]
    assert len(records) == 8 and records[0]["request_id"] == failed and records[-1]["request_id"] == last
    assert diagnostics.snapshot(trial_id, tmp_path, "1" * 32, "monitor") == snapshot


def test_workspace_feedback_includes_recovery_and_isolates_order_polling(tmp_path):
    diagnostics = TrialDiagnostics()
    trial_id = "a" * 16
    for path, method, status in [
        ("api/history/preview", "GET", 200), ("api/session/state", "GET", 503),
        ("api/session/resume", "POST", 409),
    ]:
        diagnostics.finish(diagnostics.begin(trial_id, path, method), status)
    for _ in range(20):
        key = diagnostics.begin(trial_id, "api/mcp/dispatch", "GET", workspace_order=True)
        diagnostics.finish(key, 200, Response(
            '{"intent_id":"TI1","dispatch_state":"SCHEDULED","confirmation_token":"private"}',
            mimetype="application/json",
        ))
    for view in ("monitor", "workspace"):
        diagnostics.capture(trial_id, view, view)
    assert not diagnostics.snapshot(trial_id, tmp_path, "monitor", "monitor")["requests"]
    requests = diagnostics.snapshot(trial_id, tmp_path, "workspace", "workspace")["requests"]
    assert [r["path"] for r in requests] == [
        "/api/history/preview", "/api/session/state", "/api/session/resume", "/api/mcp/dispatch",
    ]
    assert "private" not in json.dumps(requests)


def test_feedback_text_image_dedup_status_and_cross_round_access(trial_setup):
    rounds, app, _ = trial_setup
    admin, tester, stranger = [app.test_client() for _ in range(3)]
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    trial_id = opened["trial"]["id"]
    entry = claim(tester, opened["link"]).json["entry"]
    nonce = "b" * 32
    assert url(tester, entry + "api/chat", method="POST", json={"message": "test only"}).status_code == 200
    assert url(tester, entry + "_trial/feedback/context", method="POST",
               json={"nonce": nonce, "view": "workspace"}).status_code == 200
    body = {"nonce": nonce, "view": "workspace", "description": "显示了一条测试提示"}
    bad = url(tester, entry + "_trial/feedback", method="POST",
              data={**body, "screenshots": (io.BytesIO(b"<svg></svg>"), "screen.png")})
    assert bad.status_code == 400
    assert not list((rounds.root / trial_id / "feedback").glob("FB-*"))
    saved = url(tester, entry + "_trial/feedback", method="POST",
                data={**body, "screenshots": (png(), "my-private-file-name.png")})
    assert saved.status_code == 201
    duplicate = url(tester, entry + "_trial/feedback", method="POST",
                    data={**body, "screenshots": (png(), "renamed.png")})
    assert duplicate.status_code == 200 and duplicate.json == saved.json
    feedback_id = saved.json["id"]
    changed = io.BytesIO()
    Image.new("RGB", (7, 5), "red").save(changed, "PNG")
    changed.seek(0)
    for edited in [body, {**body, "description": "补充说明", "screenshots": (png(), "screen.png")},
                   {**body, "screenshots": (changed, "screen.png")}]:
        conflict = url(tester, entry + "_trial/feedback", method="POST", data=edited)
        assert conflict.status_code == 409 and conflict.json["id"] == feedback_id
        assert conflict.json["error"] == "FeedbackChanged" and conflict.json["can_submit_new"]
    assert len(list((rounds.root / trial_id / "feedback").glob("FB-*"))) == 1
    detail = f"/manage/feedback/{trial_id}/{feedback_id}"
    download = detail + "/attachments/1"
    assert url(stranger, download).status_code == url(tester, download).status_code == 401
    assert url(stranger, entry + "_trial/feedback", method="POST", data=body).status_code == 403
    assert url(admin, detail, headers=headers).status_code == 200
    assert feedback_id in url(admin, f"/manage/feedback?q={feedback_id}", headers=headers).get_data(as_text=True)
    attachment = url(admin, download, headers=headers)
    assert attachment.status_code == 200
    assert attachment.headers["Content-Disposition"].startswith("attachment")
    assert "my-private-file-name" not in attachment.headers["Content-Disposition"]
    with Image.open(io.BytesIO(attachment.data)) as image:
        assert image.size == (7, 5) and "PrivateNote" not in image.info

    assert url(tester, entry + "_trial/feedback", method="POST",
               data={**body, "nonce": "c" * 32}).status_code == 201
    assert url(admin, f"/manage/trial/{trial_id}/end", headers=headers, method="POST", json=management_version(admin, headers)).status_code == 200
    assert url(tester, entry + "_trial/feedback", method="POST", data=body).status_code == 410
    next_trial = open_round(admin, headers)
    next_entry = claim(tester, next_trial["link"]).json["entry"]
    assert url(tester, next_entry + "_trial/feedback", method="POST", data=body).json["id"] != feedback_id
    assert url(admin, download, headers=headers).status_code == 200
    updated = url(admin, detail + "/followup", headers=headers, method="POST",
                  json={"action": "triage", "revision": 0, "category": "defect",
                        "priority": "normal", "note": "测试分诊"})
    assert updated.status_code == 200 and updated.json["stage"] == "triaged"
    assert "已分诊" in url(admin, detail, headers=headers).get_data(as_text=True)


def test_feedback_changes_during_grace_do_not_create_new_submission(trial_setup):
    _, app, clock = trial_setup
    admin, tester = app.test_client(), app.test_client()
    entry = claim(tester, open_round(admin, admin_headers(admin))["link"]).json["entry"]
    payload = {"nonce": "e" * 32, "view": "workspace", "description": "original"}
    prepared = url(tester, entry + "_trial/feedback/context", method="POST", json=payload)
    payload["submit_token"] = prepared.json["submit_token"]
    saved = url(tester, entry + "_trial/feedback", method="POST", data=payload)
    assert saved.status_code == 201
    clock["tick"] = 240
    retry = url(tester, entry + "_trial/feedback", method="POST", data=payload)
    assert retry.status_code == 200 and retry.json == saved.json
    changed = url(tester, entry + "_trial/feedback", method="POST", data={**payload, "description": "edited"})
    assert changed.status_code == 409 and not changed.json["can_submit_new"]
    assert changed.json["id"] == saved.json["id"]


def test_feedback_still_works_when_diagnostics_fail(trial_setup, monkeypatch):
    from src.trial_diagnostics import TrialDiagnostics

    def fail(*_args):
        raise OSError("test diagnostic failure")

    for operation in ("begin", "capture", "snapshot"):
        monkeypatch.setattr(TrialDiagnostics, operation, fail)
    _, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    entry = claim(tester, opened["link"]).json["entry"]
    assert url(tester, entry + "api/chat", method="POST", json={"message": "test only"}).status_code == 200
    data = {"nonce": "d" * 32, "view": "monitor"}
    assert url(tester, entry + "_trial/feedback/context", method="POST", json=data).status_code == 200
    report = url(tester, entry + "_trial/feedback", method="POST", data={**data, "description": "文字反馈"})
    assert report.status_code == 201
    detail = f"/manage/feedback/{opened['trial']['id']}/{report.json['id']}"
    assert "暂无可关联的近期请求" in url(admin, detail, headers=headers).get_data(as_text=True)


def test_feedback_inbox_isolates_a_damaged_report(trial_setup):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    entry = claim(tester, opened["link"]).json["entry"]
    trial_id = opened["trial"]["id"]
    ids = []
    for nonce in ("a" * 32, "b" * 32):
        submitted = url(tester, entry + "_trial/feedback", method="POST", data={
            "nonce": nonce, "view": "workspace", "description": "合成试用反馈",
        })
        assert submitted.status_code == 201
        ids.append(submitted.json["id"])
    damaged = rounds.root / trial_id / "feedback" / ids[0] / "feedback.json"
    damaged.write_text("{", encoding="utf-8")
    inbox = url(admin, "/manage/feedback", headers=headers)
    assert inbox.status_code == 200
    assert "有 1 条反馈暂时无法读取" in inbox.get_data(as_text=True)
    assert ids[1] in inbox.get_data(as_text=True)
    assert url(admin, f"/manage/feedback/{trial_id}/{ids[0]}", headers=headers).status_code == 503


def test_feedback_pagination_filtering_and_open_counts(trial_setup, monkeypatch):
    from src.trial_feedback import TrialFeedback

    rounds, app, _ = trial_setup
    admin = app.test_client()
    headers = admin_headers(admin)
    trial_id = open_round(admin, headers)["trial"]["id"]
    store = TrialFeedback(rounds.root)
    ids = []
    for index in range(52):
        monkeypatch.setattr("src.trial_feedback.timestamp", lambda: f"2026-12-01T00:00:{index:02d}Z")
        report, _ = store.submit(trial_id, f"{index:032x}", "分页测试", [], {})
        ids.append(report["id"])
    store.update_followup(trial_id, ids[1], {
        "action": "triage", "revision": 0, "priority": "high", "category": "defect", "note": "test",
    })

    def listing(filters):
        return url(admin, "/manage/feedback?" + filters, headers=headers).get_data(as_text=True)

    first = listing("stage=open")
    assert "共 52 条" in first and "待分诊 51 条" in first
    assert "符合条件 51 条" in first and "下一页" in first and ids[0] not in first
    second = listing("stage=open&page=2")
    assert ids[0] in second and ids[1] not in second and ids[51] not in second
    assert "上一页" in second and "下一页" not in second and "stage=open" in second
    high = listing("priority=high")
    assert ids[1] in high and ids[0] not in high and "符合条件 1 条" in high
    assert ids[0] in listing("q=" + ids[0])
    assert url(admin, "/manage/feedback?priority=unknown", headers=headers).status_code == 400
