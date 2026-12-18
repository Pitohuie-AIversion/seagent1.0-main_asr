"""Permanent administrator access without a trial lease or a shared worker."""

from concurrent.futures import ThreadPoolExecutor
import json
import re
from unittest.mock import Mock

import pytest
from flask import jsonify

from single_trial import create_app
from src.admin_workspace import AdminWorkspace
from src.trial_runtime import TrialRuntime
from src.trial_sessions import SessionChanged, TrialError
from tests.test_single_trial import PASSWORD, TestWorker, admin_headers, claim, open_round, trial_setup, url


BASE = "/manage/workspace/"
AUTH = ("admin", PASSWORD)


@pytest.fixture
def workspace(trial_setup):
    admin = trial_setup[1].extensions["admin_workspace"]
    try:
        yield admin
    finally:
        admin.close()


@pytest.mark.parametrize("path", ["", "dashboard", "static/js/index.js", "_trial/status",
                                  "_trial/operations/req_1234567890123456", "api/history/list", "api/session/state"])
def test_exclusive_to_admin(trial_setup, workspace, path):
    rounds, app, _ = trial_setup
    client = app.test_client()
    _, token = rounds.create(1, 1)
    assert claim(client, "#" + token).status_code == 200
    for auth in (None, ("admin", "incorrect")):
        assert url(client, BASE + path, auth=auth).status_code == 401
    assert not workspace.directory.exists()


def test_permanent_entry_without_trial_or_deadline(trial_setup, workspace):
    rounds, app, clock = trial_setup
    client = app.test_client()
    assert BASE in url(client, "/manage", auth=AUTH).text
    for path in ("", "dashboard"):
        page = url(client, BASE + path, auth=AUTH)
        assert page.status_code == 200 and 'name="workspace-csrf"' in page.text
        assert page.headers["Cache-Control"] == "no-store"
    clock["tick"] += 365 * 86400
    state = url(client, BASE + "_trial/status", auth=AUTH).json
    assert state["ends_at"] is state["latest_start_at"] is None
    assert state["voice_enabled"] and state["session_epoch"] == 0
    assert rounds.status() is None
    assert url(client, "/manage/trial", auth=AUTH).json["trial"] is None
    assert workspace.id not in url(client, "/manage/usage", auth=AUTH).text
    assert url(client, BASE + "_trial/feedback", auth=AUTH).status_code == 404


@pytest.mark.parametrize("termination", ["expire", "end"])
def test_parallel_lifetimes_and_separate_data(trial_setup, workspace, termination):
    rounds, app, clock = trial_setup
    client = app.test_client()
    headers = admin_headers(client)
    response = url(client, BASE + "api/chat", method="POST", headers=headers, json={"message": "private"})
    assert response.status_code == 200 and not response.json["received_privileged_headers"]
    trial = open_round(client, headers)
    entry = claim(client, trial["link"]).json["entry"]
    assert url(client, entry + "api/history/list").json["value"] is None
    assert url(client, entry + "api/chat", method="POST", json={"message": "tester"}).status_code == 200
    assert "private" in url(client, BASE + "api/history/list", headers=headers).json["value"]
    assert "tester" in url(client, entry + "api/history/list").json["value"]
    if termination == "expire":
        clock["tick"] += 900
    else:
        rounds.end(trial["trial"]["id"])
    assert url(client, entry).status_code == 410
    assert url(client, BASE + "_trial/status", headers=headers).status_code == 200
    assert workspace.runtime.is_running()
    assert open_round(client, headers)["trial"]["status"] == "waiting"


def test_admin_text_mode_and_authentication(trial_setup):
    rounds, _, _ = trial_setup
    origin = "http://10.0.0.7:18444"
    app = create_app(rounds, PASSWORD, http_origin=origin)
    client = app.test_client()
    try:
        def post(path, headers, auth=AUTH):
            return client.post(BASE + path, base_url=origin, auth=auth, json={}, headers=headers)

        page = client.get(BASE, base_url=origin, auth=AUTH)
        token = re.search(r'name="workspace-csrf" content="([^"]+)"', page.text)[1]
        csrf = {"X-Trial-CSRF": token}
        valid = {**csrf, "Origin": origin}
        assert post("api/chat", valid, None).status_code == 401
        assert post("api/chat", csrf).status_code == 403
        assert post("api/chat", {"Origin": origin}).status_code == 403
        assert post("api/chat", {**csrf, "Origin": "http://other"}).status_code == 403
        assert post("api/asr", valid).status_code == 403
        assert post("api/chat", valid).status_code == 200
        assert client.get(BASE + "_trial/status", base_url=origin, auth=AUTH).json["voice_enabled"] is False
    finally:
        app.extensions["admin_workspace"].close()


def test_selection_and_pending_reset_survive_restart(tmp_path):
    admin = AdminWorkspace(tmp_path, TestWorker).open()
    admin.remember_session(admin, "draft", 0, None, "first")
    admin.check_reset(admin, "draft", "a" * 32, 0, True, 7)
    admin.close()
    recovered = AdminWorkspace(tmp_path, TestWorker).open()
    try:
        assert recovered.session_snapshot(recovered) == ("draft", 0, "a" * 32)
        assert recovered.pending_reset_version == 7
        assert recovered.remember_reset(recovered, "draft", "next", "a" * 32, 0) == 1
    finally:
        recovered.close()
    again = AdminWorkspace(tmp_path, TestWorker).open()
    try:
        assert again.remember_reset(again, "draft", "next", "a" * 32, 0) == 1
        with pytest.raises(SessionChanged):
            again.remember_session(again, "stale", 0, "draft")
        assert again.session_snapshot(again) == ("next", 1, None)
    finally:
        again.close()


def test_failure_preserves_selected_draft(workspace, monkeypatch):
    workspace.open()
    workspace.remember_session(workspace, "draft", 0, None)
    monkeypatch.setattr(workspace, "_save", Mock(side_effect=OSError()))
    with pytest.raises(TrialError) as error:
        workspace.remember_session(workspace, "other", 0, "draft")
    assert error.value.status == 503
    assert workspace.session_snapshot(workspace) == ("draft", 0, None)


def test_concurrent_open_and_worker_restart(workspace):
    with ThreadPoolExecutor(8) as pool:
        workers = list(pool.map(lambda _: workspace.open().runtime, range(12)))
    assert len(set(workers)) == 1
    workspace.remember_session(workspace, "draft", 0, None)
    workers[0].stop()
    assert workspace.open().runtime is not workers[0]
    assert workspace.session_snapshot(workspace) == ("draft", 0, None)


def test_unavailable_admin_does_not_block_trial(trial_setup, workspace):
    rounds, app, _ = trial_setup
    workspace.directory.mkdir(mode=0o700)
    (workspace.directory / "trial.json").write_text("{")
    assert url(app.test_client(), BASE, auth=AUTH).status_code == 503
    assert rounds.create(1, 2)[0]["status"] == "waiting"


def test_dispatch_links_and_epoch_guards(trial_setup, workspace, monkeypatch):
    client = trial_setup[1].test_client()
    headers = admin_headers(client)

    def upstream(runtime, path, request_id, **kwargs):
        if path == "api/chat":
            return jsonify(session_id="selected", code=200)
        return jsonify(events=[{"intent_id": "order-1"}])

    monkeypatch.setattr("single_trial.proxy_to_runtime", upstream)
    assert url(client, BASE + "api/chat", method="POST", headers=headers, json={"message": "x"}).status_code == 200
    assert url(client, BASE + "_trial/status", auth=AUTH).json["session_id"] == "selected"
    assert url(client, BASE + "api/chat", method="POST", headers=headers, json={"message": "y"}).status_code == 409
    feed = url(client, BASE + "api/mcp/execution-review-events", auth=AUTH).json
    assert feed["events"][0]["review_url"] == BASE + "dashboard?intent_id=order-1"


def test_previous_worker_ready_file_is_not_reused(tmp_path, monkeypatch):
    runtime = TrialRuntime(tmp_path)
    runtime._process = Mock(pid=11)
    runtime._process.poll.return_value = None
    path = tmp_path / "ready"
    path.write_text(json.dumps({"port": 1234, "pid": 10}))
    monkeypatch.setattr("src.trial_runtime.time.sleep",
                        lambda _: path.write_text(json.dumps({"port": 5678, "pid": 11})))
    runtime._wait_until_ready(path)
    assert runtime.port == 5678


@pytest.mark.parametrize("field,bad", [("session_id", []), ("session_epoch", -1), ("last_reset", [])])
def test_bad_metadata_is_not_silently_replaced(tmp_path, field, bad):
    workspace = AdminWorkspace(tmp_path, TestWorker).open()
    workspace.close()
    path = workspace.directory / "trial.json"
    record = json.loads(path.read_bytes())
    record[field] = bad
    path.write_text(json.dumps(record))
    with pytest.raises(TrialError) as error:
        AdminWorkspace(tmp_path, TestWorker).open()
    assert error.value.status == 503
    assert json.loads(path.read_bytes()) == record


def test_standalone_dashboard_has_no_visible_template_control_flow():
    from dashboard_server import app

    with app.test_client() as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "{%" not in page.text
        assert 'name="workspace-csrf"' in page.text
