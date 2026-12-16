import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import secrets
from threading import Thread

import pytest

from single_trial import create_app
from src.trial_runtime import lock_trial_root
from src.trial_sessions import TrialError, TrialRounds


ORIGIN = "https://localhost"
PASSWORD = "test-operator-key-only"


class TestWorker:
    __test__ = False

    def __init__(self, directory):
        self.directory = directory
        self.http = None
        self.recovery_token = directory.name

    def start(self):
        worker = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                state = worker.directory / "state"
                value = {
                    "value": state.read_text() if state.exists() else None,
                    "recovery": self.headers.get("X-Dispatch-Recovery-Token") == worker.recovery_token,
                    "received_privileged_headers": any(self.headers.get(name) for name in
                                                       ("Authorization", "Cookie", "X-ROS-Operator-Token")),
                    "path": self.path,
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(value).encode())

            def do_POST(self):
                data = self.rfile.read(int(self.headers["Content-Length"]))
                (worker.directory / "state").write_bytes(data)
                self.do_GET()

            def log_message(self, _format, *_args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.http.server_port
        self.thread = Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def is_running(self):
        return self.http is not None

    def stop(self):
        if self.http:
            self.http.shutdown()
            self.http.server_close()
            self.thread.join()
            self.http = None


@pytest.fixture
def trial_setup(tmp_path):
    now = datetime(2026, 12, 14, 2, tzinfo=timezone.utc)
    clock = {"tick": 0, "wall": now}
    rounds = TrialRounds(tmp_path, runtime_factory=TestWorker, clock=lambda: clock["tick"],
                        wall_clock=lambda: clock["wall"])
    app = create_app(rounds, PASSWORD)
    app.testing = True
    try:
        yield rounds, app, clock
    finally:
        rounds.close()


def url(client, path, **kwargs):
    return client.open(path, base_url=ORIGIN, **kwargs)


def admin_headers(client):
    basic = base64.b64encode(f"admin:{PASSWORD}".encode()).decode()
    headers = {"Authorization": "Basic " + basic}
    page = url(client, "/manage", headers=headers)
    assert page.status_code == 200
    headers["X-Trial-CSRF"] = re.search(rb'name="trial-csrf" content="([^"]+)"', page.data)[1].decode()
    return headers


def management_version(client, headers):
    current = url(client, "/manage/trial", headers=headers).json["trial"]
    return dict(expected_revision=current["revision"], operation_id=secrets.token_hex(16))


def open_round(client, headers):
    response = url(client, "/manage/trial", method="POST", headers=headers,
                   json={"claim_minutes": 2, "duration_minutes": 4})
    assert response.status_code == 201
    return response.get_json()


def claim(client, link):
    return url(client, "/trial/join", method="POST", json={"token": link.split("#", 1)[1]})


def test_admin_auth_origin_and_single_round(trial_setup):
    _, app, _ = trial_setup
    client = app.test_client()
    assert url(client, "/manage").status_code == 401
    headers = admin_headers(client)
    for removed in ("Authorization", "X-Trial-CSRF"):
        bad = {key: value for key, value in headers.items() if key != removed}
        response = url(client, "/manage/trial", method="POST", headers=bad,
                       json={"claim_minutes": 2, "duration_minutes": 4})
        assert response.status_code == (401 if removed == "Authorization" else 403)
    response = url(client, "/manage/trial", method="POST", headers={**headers, "Origin": "https://other.example"},
                   json={"claim_minutes": 2, "duration_minutes": 4})
    assert response.status_code == 403
    invalid = url(client, "/manage/trial", method="POST", headers=headers,
                  json={"claim_minutes": True, "duration_minutes": 4})
    assert invalid.status_code == 400
    current = open_round(client, headers)
    assert url(client, "/manage/trial", headers=headers).get_json() == current
    duplicate = url(client, "/manage/trial", method="POST", headers=headers,
                    json={"claim_minutes": 2, "duration_minutes": 4})
    assert duplicate.status_code == 409
    data = (trial_setup[0].root / current["trial"]["id"] / "trial.json").read_text()
    assert current["link"].split("#", 1)[1] not in data
    assert "waiting" in data


def test_rotation_never_leaks_previous_round_or_operator_headers(trial_setup):
    _, app, _ = trial_setup
    admin, first, second = (app.test_client() for _ in range(3))
    headers = admin_headers(admin)
    old = open_round(admin, headers)
    old_id = old["trial"]["id"]
    reissue = url(admin, f"/manage/trial/{old_id}/reissue", headers=headers, method="POST", json=dict(management_version(admin, headers), claim_minutes=5))
    assert reissue.status_code == 200
    new_link = reissue.get_json()["link"]
    assert claim(first, old["link"]).status_code == 410
    result = claim(first, new_link)
    assert result.status_code == 200 and claim(second, new_link).status_code == 410
    cookie = result.headers["Set-Cookie"]
    entry = result.json["entry"]
    assert all(part in cookie for part in ("HttpOnly", "Secure", "SameSite=Strict", f"Path={entry}"))
    assert url(second, entry).status_code == 410
    assert url(first, entry + "api/example?task=one%20two", method="POST", data="old round").get_json() == {
        "value": "old round", "recovery": False,
        "received_privileged_headers": False, "path": "/api/example?task=one%20two",
    }
    recovered = url(first, entry + "api/mcp/dispatch", headers={
        "Authorization": "Basic forged", "X-ROS-Operator-Token": "must not forward",
    })
    assert recovered.json["recovery"] is True and not recovered.json["received_privileged_headers"]

    assert url(admin, f"/manage/trial/{old_id}/end", headers=headers, method="POST", json=management_version(admin, headers)).status_code == 200
    assert url(first, entry + "_trial/status").status_code == 410
    new = open_round(admin, headers)
    new_entry = claim(first, new["link"]).json["entry"]
    assert new_entry != entry
    assert url(first, entry + "api/example").status_code == 410
    assert url(first, new_entry + "api/example").json["value"] is None
    assert (trial_setup[0].root / old_id / "state").read_text() == "old round"


def test_claim_and_use_deadlines_are_independent_and_extendable(trial_setup):
    rounds, app, clock = trial_setup
    client = app.test_client()
    _, unused_token = rounds.create(1, 4)
    clock["tick"] = 60
    assert claim(client, f"#{unused_token}").status_code == 410
    assert rounds.status()["status"] == "expired"
    active, token = rounds.create(1, 4)
    clock["tick"] = 115
    result = claim(client, f"#{token}")
    entry = result.json["entry"]
    assert url(client, entry + "_trial/status").status_code == 200
    with pytest.raises(TrialError, match="已领取"):
        rounds.reissue(active["id"], 1)
    rounds.extend(active["id"], 2)
    clock["wall"] += timedelta(hours=3)
    clock["tick"] = 474
    assert url(client, entry + "_trial/status").status_code == 200
    clock["tick"] = 475
    assert url(client, entry + "_trial/status").status_code == 410
    assert rounds.status()["status"] == "expired"


def test_simultaneous_claims_give_one_browser_the_lease(trial_setup):
    rounds, _, _ = trial_setup
    _, token = rounds.create(1, 4)

    def try_claim():
        try:
            return rounds.claim(token, secrets.token_urlsafe())
        except TrialError as error:
            assert error.status == 410
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: try_claim(), range(2)))
    assert sum(item is not None for item in claims) == 1


def test_supervisor_recovery_closes_old_metadata_and_exclusively_locks_root(tmp_path):
    with lock_trial_root(tmp_path / "manager") as root:
        rounds = TrialRounds(root, runtime_factory=TestWorker)
        record, token = rounds.create(1, 1)
        try:
            with pytest.raises(BlockingIOError), lock_trial_root(root):
                pass
            # Recover the record left by an interrupted supervisor.
            recovered = TrialRounds(root, runtime_factory=TestWorker)
            assert recovered.status() is None
            with pytest.raises(TrialError):
                recovered.claim(token, secrets.token_urlsafe())
            summary = json.loads((root / record["id"] / "trial.json").read_text())
            assert summary["status"] == "ended" and summary["reason"] == "supervisor_restarted"
        finally:
            rounds.close()


def test_extension_retries_do_not_add_time_twice(trial_setup):
    rounds, app, _ = trial_setup
    admin = app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    claim(app.test_client(), opened["link"])
    path = "/manage/trial/" + opened["trial"]["id"] + "/extend"
    before = rounds.status()["ends_at"]
    data = dict(minutes=30, expected_ends_at=before, operation_id="a" * 32)
    for _ in range(2):
        response = url(admin, path, method="POST", headers=headers, json=data)
        assert response.status_code == 200
        after = response.json["trial"]["ends_at"]
        assert datetime.fromisoformat(after) - datetime.fromisoformat(before) == timedelta(minutes=30)
    for conflict in ({**data, "minutes": 5}, {**data, "operation_id": "b" * 32}):
        assert url(admin, path, method="POST", headers=headers, json=conflict).status_code == 409
    next_request = {**data, "expected_ends_at": after, "operation_id": "b" * 32}
    assert url(admin, path, method="POST", headers=headers, json=next_request).status_code == 200
    assert url(admin, path, method="POST", headers=headers, json=data).status_code == 409
    assert datetime.fromisoformat(rounds.status()["ends_at"]) - datetime.fromisoformat(before) == timedelta(hours=1)


def test_recovery_generation_changes_on_reissue_claim_and_expiry(trial_setup):
    rounds, app, clock = trial_setup
    admin = app.test_client()
    headers = admin_headers(admin)
    trial, token = rounds.create(2, 30)
    claim(app.test_client(), "#" + token)
    def generate():
        response = url(admin, "/manage/trial/" + trial["id"] + "/recover", method="POST", json=management_version(admin, headers), headers=headers)
        return response.json
    def status():
        return url(admin, "/manage/trial", headers=headers).json
    first = generate()
    assert first["trial"]["recovery_id"] == status()["trial"]["recovery_id"]
    assert status()["link"] is None
    second = generate()
    assert first["trial"]["recovery_id"] != second["trial"]["recovery_id"]
    assert claim(app.test_client(), second["link"]).status_code == 200
    assert not status()["trial"]["recovery_id"]
    third = generate()
    clock["tick"] += 601
    assert not status()["trial"]["recovery_id"]
    assert claim(app.test_client(), third["link"]).status_code == 410


def test_management_actions_match_displayed_revision_and_retry_link(trial_setup):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    tid = opened["trial"]["id"]

    def action(name, version, key):
        return url(admin, f"/manage/trial/{tid}/{name}", headers=headers, method="POST",
                   json=dict(expected_revision=version, operation_id=key * 32, claim_minutes=5))

    first = opened["trial"]["revision"]
    invite = action("reissue", first, "a").json
    assert action("reissue", first, "a").json == invite
    assert action("reissue", first, "b").status_code == 409
    assert claim(tester, invite["link"]).status_code == 200
    assert action("end", invite["trial"]["revision"], "c").status_code == 409
    active = rounds.status()["revision"]
    recovery = action("recover", active, "d").json
    assert recovery["link"] and action("recover", active, "d").json == recovery
    assert action("recover", active, "e").status_code == 409
    assert claim(app.test_client(), recovery["link"]).status_code == 200
    assert action("recover", active, "d").status_code == 409
    version = rounds.status()["revision"]
    assert action("end", version, "f").status_code == 200
    assert action("end", version, "f").status_code == 200


def test_recovery_waits_for_admitted_write_and_keeps_link(trial_setup, monkeypatch):
    from threading import Event
    from flask import jsonify
    import single_trial

    rounds, app, _ = trial_setup
    admin, old, new = (app.test_client() for _ in range(3))
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    entry = claim(old, opened["link"]).json["entry"]
    tid = opened["trial"]["id"]
    link = url(admin, f"/manage/trial/{tid}/recover", headers=headers, method="POST", json=management_version(admin, headers)).json["link"]
    entered, release = Event(), Event()

    def slow(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return jsonify(session_id="saved")

    monkeypatch.setattr(single_trial, "proxy_to_runtime", slow)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(url, old, entry + "api/chat", method="POST", json={"message": "edit"})
        try:
            assert entered.wait(5)
            assert claim(new, link).status_code == 409
            assert rounds.status()["status"] == "active"
        finally:
            release.set()
        result = pending.result()
    assert result.status_code == 200
    assert claim(new, link).json["session_id"] == "saved"
    rid = result.headers["X-Request-ID"]
    assert url(new, entry + "_trial/operations/" + rid).json["outcome"] == "ok"
    assert url(old, entry + "api/chat", method="POST", json={"message": "late"}).status_code == 403


def test_management_receipts_across_storage_errors_and_claim_retry(trial_setup, monkeypatch):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)

    def receipt(reply, tid=None):
        rid = reply.headers["X-Request-ID"]
        path = f"/manage/operations/{tid}/{rid}" if tid else f"/manage/operations?request_id={rid}"
        assert url(tester, path).status_code == 401
        item = url(admin, path, headers=headers)
        assert item.status_code == 200 and item.json["http_status"] == reply.status_code
        if reply.status_code >= 400:
            assert reply.is_json and reply.json["request_id"] == rid
        return item.json

    def create():
        return url(admin, "/manage/trial", headers=headers, method="POST",
                   json=dict(claim_minutes=2, duration_minutes=4))

    def unavailable(*args):
        raise OSError("private path")

    with monkeypatch.context() as fault:
        fault.setattr(rounds, "_persist", unavailable)
        assert receipt(create())["outcome"] == "error"
    opened = create()
    tid = opened.json["trial"]["id"]
    assert receipt(opened, tid)["claim_expires_at"] == opened.json["trial"]["claim_expires_at"]
    assert receipt(create())["outcome"] == "blocked"

    def action(name, payload):
        return url(admin, f"/manage/trial/{tid}/{name}", method="POST", headers=headers, json=payload)

    reissue = dict(expected_revision=0, operation_id="a" * 32, claim_minutes=5)
    with monkeypatch.context() as fault:
        fault.setattr(rounds, "_persist", unavailable)
        failed = action("reissue", reissue)
        assert failed.status_code == 503 and receipt(failed, tid)["outcome"] == "error"
    link = action("reissue", reissue).json["link"]
    with monkeypatch.context() as fault:
        fault.setattr(rounds, "_persist", unavailable)
        rejected = claim(tester, link)
        assert rejected.status_code == 503 and receipt(rejected, tid)["outcome"] == "error"
    accepted = claim(tester, link)
    proof = receipt(accepted, tid)
    assert proof["status"] == "active" and link.split("#")[1] not in str(proof)
    assert url(tester, accepted.json["entry"] + "_trial/operations/" + proof["request_id"]).status_code == 404
    data = dict(expected_ends_at=rounds.status()["ends_at"], operation_id="b" * 32, minutes=10)
    with monkeypatch.context() as fault:
        fault.setattr(rounds, "_persist", unavailable)
        failed = action("extend", data)
        assert failed.status_code == 503 and receipt(failed, tid)["outcome"] == "error"
    extended = action("extend", data)
    deadline = extended.json["trial"]["ends_at"]
    assert action("extend", data).json["trial"]["ends_at"] == deadline
    assert action("extend", dict(data, expected_ends_at=deadline, operation_id="c" * 32)).status_code == 200
    rounds.end(tid)
    assert receipt(extended, tid)["ends_at"] == deadline


def test_unguarded_actions_cannot_change_a_trial(trial_setup):
    rounds, app, _ = trial_setup
    admin, tester = app.test_client(), app.test_client()
    headers = admin_headers(admin)
    opened = open_round(admin, headers)
    path = "/manage/trial/" + opened["trial"]["id"] + "/"

    def rejected(action, **data):
        before = rounds.status()
        response = url(admin, path + action, method="POST", headers=headers, json=data)
        assert response.status_code == 400 and response.headers["X-Request-ID"]
        assert rounds.status() == before

    rejected("reissue", claim_minutes=2)
    claim(tester, opened["link"])
    rejected("extend", minutes=10)
    rejected("recover")
    assert url(admin, path + "extend", method="POST", headers=headers,
               json=dict(minutes=5, expected_ends_at=rounds.status()["ends_at"], operation_id="c" * 32)).status_code == 200
    rejected("end")
