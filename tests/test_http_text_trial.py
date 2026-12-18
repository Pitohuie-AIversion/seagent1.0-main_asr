"""HTTP is an explicit, single-origin, text-only trial mode."""
import re

import pytest

from single_trial import create_app, parse_args
from tests.test_single_trial import PASSWORD, trial_setup


HOST = "192.168.30.12"
BASE = f"http://{HOST}:18444"
HTTP = "--http-text-only"
TLS = ["--tls-cert", "server.pem", "--tls-key", "server.key"]
AUTH = ("admin", PASSWORD)


@pytest.mark.parametrize("options", [
    ["--bind", HOST], [HTTP, *TLS], [HTTP, "--tls-cert", "a"], ["--tls-key", "b"],
    [HTTP, "--bind", "0.0.0.0"], [HTTP, "--bind", "::"], [HTTP, "--bind", "203.0.113.4"],
    [HTTP, "--bind", "localhost"], [HTTP, "--port", "0"], [HTTP, "--port", "65536"],
])
def test_reject_ambiguous_or_unsafe_startup(options):
    with pytest.raises(SystemExit) as error:
        parse_args(["--data-root", "unused", *options])
    assert error.value.code == 2


@pytest.mark.parametrize("options", [
    [], ["--bind", HOST, *TLS], [HTTP, "--bind", HOST, "--port", "18444"],
    [HTTP, "--bind", "10.1.2.3"], [HTTP, "--bind", "172.16.2.3"], [HTTP],
])
def test_supported_startup(options):
    args = parse_args(["--data-root", "unused", *options])
    assert args.http_text_only == (HTTP in options)
    assert bool(args.tls_cert and args.tls_key) == ("--tls-cert" in options)


@pytest.fixture
def http(trial_setup):
    rounds, _, clock = trial_setup
    app = create_app(rounds, PASSWORD, http_origin=BASE)
    app.testing = True
    app.config["SERVER_NAME"] = BASE.split("//")[1]
    return rounds, app.test_client(), clock


def post(client, path, **kwargs):
    return client.post(path, headers={"Origin": BASE, **kwargs.pop("headers", {})}, **kwargs)


def redeem(client, token):
    return post(client, "/trial/join", json={"token": token})


@pytest.fixture
def active(http):
    rounds, client, _ = http
    trial, token = rounds.create(1, 4)
    response = redeem(client, token)
    assert response.status_code == 200
    return response.json["entry"], trial["id"], token, response


@pytest.mark.parametrize("path", ["/manage", "/manage/trial", "/manage/turns", "/manage/usage",
                                  "/manage/feedback", "/manage/operations"])
def test_trial_lease_is_not_admin_access(http, active, path):
    client = http[1]
    assert client.get(path).status_code == 401
    assert client.get(path, auth=("admin", "wrong")).status_code == 401


def test_admin_outlives_lease(http, active):
    rounds, client, _ = http
    rounds.end(active[1])
    assert client.get("/manage", auth=AUTH).status_code == 200
    assert client.get("/manage/usage", auth=AUTH).status_code == 200
    assert client.get(active[0]).status_code == 410


def test_create_requires_csrf_and_disallows_concurrent_round(http):
    _, client, _ = http
    path = "/manage/trial"
    body = dict(claim_minutes=1, duration_minutes=4)
    page = client.get("/manage", auth=AUTH)
    csrf = re.search(rb'name="trial-csrf" content="([^"]+)"', page.data)[1].decode()
    for headers, expected in [({}, 403), ({"X-Trial-CSRF": csrf}, 201), ({"X-Trial-CSRF": csrf}, 409)]:
        assert post(client, path, auth=AUTH, headers=headers, json=body).status_code == expected


@pytest.mark.parametrize("origin", [None, "null", BASE.replace("http:", "https:"), "http://other",
                                    BASE.replace("18444", "18445")])
def test_wrong_origin_cannot_consume_token(http, origin):
    rounds, client, _ = http
    _, token = rounds.create(1, 4)
    headers = {"Origin": origin} if origin else {}
    assert client.post("/trial/join", json={"token": token}, headers=headers).status_code == 403
    assert redeem(client, token).status_code == 200


def test_host_and_origin_cannot_be_swapped_together(http):
    _, client, _ = http
    assert client.post("/trial/join", base_url="http://other", headers={"Origin": "http://other"},
                       json={}).status_code == 403


def test_device_cookie_isolated_and_one_shot(http):
    _, client, _ = http
    path = "/trial/device-check"
    client.set_cookie("seagent_trial_probe", "old", domain=HOST, path=path, secure=True)
    assert not client.get(path + "/status").json["cookie"]
    cookie = client.get(path).headers["Set-Cookie"]
    assert "seagent_trial_probe_http=" in cookie and "Secure" not in cookie
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert client.get(path + "/status").json["cookie"]
    assert not client.get(path + "/status").json["cookie"]


def test_scoped_browser_and_lease_cookies(http, active):
    entry, _, _, response = active
    lease, browser = response.headers.getlist("Set-Cookie")
    assert "seagent_trial_http=" in lease and "Path=" + entry in lease
    assert "seagent_trial_browser_http=" in browser and "Path=/trial/join" in browser
    for cookie in (lease, browser):
        assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Secure" not in cookie
    assert not http[1].get(entry, auth=AUTH).json["received_privileged_headers"]


def test_reopen_and_exclusive_claim(http, active):
    _, client, _ = http
    entry, _, token, _ = active
    assert redeem(client, token).json["entry"] == entry
    assert redeem(client, None).json["entry"] == entry
    guest = client.application.test_client()
    assert redeem(guest, token).status_code == 410
    assert guest.get(entry).status_code == 410


def test_reissue(http):
    rounds, client, _ = http
    trial, old = rounds.create(1, 4)
    _, new = rounds.reissue(trial["id"], 2)
    assert redeem(client, old).status_code == 410
    assert redeem(client, new).status_code == 200


def test_wait_expiry(http):
    rounds, client, clock = http
    _, token = rounds.create(1, 4)
    clock["tick"] = 60
    assert redeem(client, token).status_code == 410


def test_extended_deadline(http, active):
    rounds, client, clock = http
    rounds.extend(active[1], 1)
    clock["tick"] = 299
    assert client.get(active[0]).status_code == 200
    clock["tick"] = 300
    assert client.get(active[0]).status_code == 410


def test_transfer_revokes_old_lease(http, active):
    rounds, client, _ = http
    entry, tid, old, _ = active
    _, recover = rounds.recovery_link(tid)
    other = client.application.test_client()
    assert redeem(other, recover).json["entry"] == entry
    assert client.get(entry).status_code == 410
    assert redeem(client, old).status_code == 410
    assert other.get(entry).status_code == 200


def test_rotation_uses_new_worker(http, active):
    rounds, client, _ = http
    assert post(client, active[0] + "api/example", data="first").status_code == 200
    rounds.end(active[1])
    _, token = rounds.create(1, 4)
    entry = redeem(client, token).json["entry"]
    assert client.get(active[0]).status_code == 410
    assert client.get(entry).json["value"] is None
