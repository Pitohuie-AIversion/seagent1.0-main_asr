"""Serve a managed, single-browser SEAgent trial on a dedicated entry point."""

import argparse
from collections import Counter
from contextlib import ExitStack
from functools import partial
import hmac
import json
from http.client import HTTPConnection, HTTPException as UpstreamHTTPError
from ipaddress import ip_address, ip_network
import logging
import os
from pathlib import Path
import re
import secrets
import signal
import ssl
from threading import Event, Lock, Thread
from time import perf_counter
from urllib.parse import quote

from flask import Flask, Response, g, jsonify, make_response, render_template, request, url_for
from werkzeug.exceptions import HTTPException

from src.admin_workspace import AdminWorkspace
from src.history_manager import recover_history
from src.trial_diagnostics import TrialDiagnostics
from src.trial_evidence import ROUTES as EVIDENCE_ROUTES, STORAGE_ERRORS, TRIAL_REQUEST_HEADER, TrialEvidence
from src.trial_feedback import FEEDBACK_ID, TRIAL_ID, TrialFeedback
from src.trial_followup import ACTIONS
from src.trial_feedback_routes import (
    handle_trial_feedback, register_evidence_admin, register_feedback_admin, register_feedback_receipt,
)
from src.trial_metrics import BROWSER_EVENTS, REQUEST_STAGES, TrialMetrics
from src.trial_metrics_routes import register_usage_admin
from src.trial_operations import PENDING_DB, operation_result, record_response, recover_operations
from src.trial_runtime import BROWSER_GENERATION, TrialRuntime, browser_lock, lock_trial_root
from src.trial_schedule import REVIEW_WINDOW, TRIAL_END_HEADER
from src.trial_sessions import TOKEN, SessionChanged, TrialError, TrialRounds


COOKIE = "seagent_trial"
JOIN_COOKIE = "seagent_trial_browser"
TRIAL_COOKIE_MAX_AGE = 48 * 60 * 60
RECOVERY_ROUTES = {
    "api/mcp/dispatch", "api/mcp/execution-review", "api/mcp/execution-review-events",
}
TEMPLATES = Path(__file__).resolve().parent / "frontend" / "trial"
LOGGER = logging.getLogger(__name__)


def request_body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise TrialError("请提交有效的 JSON。", 400)
    return body


def missing_session(runtime, session_id):
    """Under the exclusive selection lock, only a confirmed absence permits detaching."""
    connection = HTTPConnection("127.0.0.1", runtime.port, timeout=4)
    try:
        connection.request("GET", "/api/session/state?restore=1&session_id=" + quote(session_id, safe=""))
        response = connection.getresponse()
        if response.status == 200:
            body = json.loads(response.read())
            if isinstance(body, dict) and body.get("ok") is True and type(body.get("exists")) is bool:
                return not body["exists"]
    except (OSError, UpstreamHTTPError, ValueError):
        pass
    finally:
        connection.close()
    raise TrialError("暂时无法核对原会话，已保留草稿，请重试恢复。", 503)


def proxy_to_runtime(runtime, path, request_id=None, *, capture=False):
    forwarded = {}
    for name in ("Content-Type", "X-Request-ID"):
        if name in request.headers:
            forwarded[name] = request.headers[name]
    if hasattr(g, "browser_generation"):
        forwarded[BROWSER_GENERATION] = str(g.browser_generation)
        forwarded["X-Trial-Session-Epoch"] = str(g.session_epoch)
    if request_id:
        forwarded["X-Request-ID"] = request_id
        if capture:
            forwarded[TRIAL_REQUEST_HEADER] = request_id
    if path == "api/chat":
        if getattr(g, "trial_ends_at", None):
            forwarded[TRIAL_END_HEADER] = g.trial_ends_at
        if getattr(g, "replay_only", False):
            forwarded["X-Trial-Replay-Only"] = "1"
    if path in RECOVERY_ROUTES:
        forwarded["X-Dispatch-Recovery-Token"] = runtime.recovery_token
    # The target address always belongs to the worker started by this supervisor.
    target = "/" + quote(path)
    if request.query_string:
        target += "?" + request.query_string.decode("latin-1")
    connection = HTTPConnection("127.0.0.1", runtime.port, timeout=180)
    try:
        connection.request(request.method, target, body=request.get_data(), headers=forwarded)
        incoming = connection.getresponse()
        headers = {name: incoming.headers[name] for name in
                   ("Content-Type", "X-Request-ID", "Retry-After", "Allow") if name in incoming.headers}
        return Response(incoming.read(), status=incoming.status, headers=headers)
    except (OSError, UpstreamHTTPError, ValueError):
        raise TrialError("试用服务暂不可用，请联系内测负责人。", 502)
    finally:
        connection.close()


def record_submission(evidence, request_id, kind):
    # Keep the original bytes available for the existing proxy after parsing.
    body = request.get_data()
    if kind == "asr":
        upload = request.files.get("audio")
        submission = {key: request.form[key] for key in ("language", "session_id") if key in request.form}
        if upload is not None:
            submission["filename"] = upload.filename
        evidence.begin(request_id, kind, submission, upload.read() if upload is not None else None)
        return
    payload = request.get_json(silent=True)
    fields = ("message", "session_id", "source", "language", "asr_request_id", "client_turn_id")
    submission = {key: payload[key] for key in fields if key in payload} if isinstance(payload, dict) else {}
    if payload is None and body:
        submission["unparsed_body"] = body.decode("utf-8", errors="replace")
    evidence.begin(request_id, kind, submission)


def create_app(rounds: TrialRounds, admin_token: str, *, http_origin=None):
    # The default also covers a loopback worker behind a TLS terminator.
    text_only = http_origin is not None
    secure_cookies = not text_only
    suffix = "" if secure_cookies else "_http"
    join_cookie_name = JOIN_COOKIE + suffix
    lease_cookie_name = COOKIE + suffix
    probe_cookie_name = "seagent_trial_probe" + suffix
    app = Flask(__name__, template_folder=str(TEMPLATES), static_folder=None)
    app.jinja_loader.searchpath.append(str(TEMPLATES.parent))
    workspace = AdminWorkspace(rounds.root, rounds.runtime_factory)
    app.extensions["admin_workspace"] = workspace
    app.config["MAX_CONTENT_LENGTH"] = 26 * 1024 * 1024
    csrf = secrets.token_urlsafe(32)
    diagnostics = TrialDiagnostics()
    feedback = TrialFeedback(rounds.root)
    register_feedback_admin(app, feedback, csrf)
    register_feedback_receipt(app, feedback)
    register_evidence_admin(app, rounds.root)
    capture_alerts = Counter()
    capture_lock = Lock()

    def capture_health(trial_id):
        with capture_lock:
            return {key: capture_alerts[trial_id, key] for key in ("input", "outcome")}

    def evidence_fault(trial_id, kind, request_id):
        with capture_lock:
            capture_alerts[trial_id, kind] += 1
        LOGGER.error("Trial evidence missing: round=%s request=%s part=%s", trial_id, request_id, kind)

    def finish_submission(evidence, trial_id, request_id, status, result):
        try:
            evidence.finish(request_id, status, result)
        except STORAGE_ERRORS:
            evidence_fault(trial_id, "outcome", request_id)

    register_usage_admin(app, rounds, capture_health)

    def record_outcome(trace, status, response=None):
        try:
            diagnostics.finish(trace, status, response)
        except Exception:
            LOGGER.warning("Failed to record trial service outcome")

    @app.before_request
    def protect_routes():
        if http_origin and request.host_url.rstrip("/") != http_origin:
            raise TrialError("请使用指定的内网试用地址。", 403)
        if request.path == "/manage" or request.path.startswith("/manage/"):
            auth = request.authorization
            if (not auth or auth.type != "basic" or auth.username != "admin"
                    or not hmac.compare_digest((auth.password or "").encode(), admin_token.encode())):
                return Response("需要内测负责人凭据。", 401, {"WWW-Authenticate": 'Basic realm="SEAgent Trial"'})
            if request.method == "POST" and not hmac.compare_digest(
                request.headers.get("X-Trial-CSRF", "").encode(), csrf.encode()
            ):
                raise TrialError("管理页面已失效，请刷新后重试。", 403)
        if request.method == "POST":
            origin = request.headers.get("Origin")
            if http_origin:
                invalid = origin != http_origin
            else:
                invalid = origin and origin != f"https://{request.host}"
            if invalid:
                raise TrialError("请在试用入口中操作。", 403)

            if request.endpoint in {"feedback_followup", "feedback_status"}:
                tid, fid = request.view_args["trial_id"], request.view_args["feedback_id"]
                if TRIAL_ID.fullmatch(tid) and FEEDBACK_ID.fullmatch(fid) and (rounds.root / tid / "trial.json").is_file():
                    track(rounds.root / tid, "manage/" + request.endpoint, request.endpoint)

    def track(directory, path, stage, operation=None):
        g.trial_request_id = "req_" + secrets.token_hex(8)
        g.operation = (directory, path, stage, operation)

    def lookup(directory, request_id, *, admin=False):
        try:
            item = operation_result(directory, request_id)
        except (OSError, ValueError):
            raise TrialError("暂时无法核对操作结果。", 503) from None
        if not item or (not admin and item["path"].startswith("manage/")):
            raise TrialError("未找到该操作结果。", 404)
        return jsonify(item)

    @app.get("/manage/operations")
    def creation_failure():
        return lookup(rounds.root / "_management", request.args.get("request_id", ""), admin=True)

    @app.get("/manage/operations/<trial_id>/<request_id>")
    def managed_operation(trial_id, request_id):
        if not re.fullmatch(r"[a-f0-9]{16}", trial_id):
            raise TrialError("未找到该场次。", 404)
        return lookup(rounds.root / trial_id, request_id, admin=True)

    @app.get("/manage/operations/<trial_id>")
    def find_operation(trial_id):
        return managed_operation(trial_id, request.args.get("request_id", ""))

    @app.after_request
    def disable_caching(response):
        if getattr(g, "operation", None):
            directory, path, stage, operation = g.operation
            response.headers["X-Request-ID"] = g.trial_request_id
            data = response.get_json(silent=True) if response.is_json else None
            if isinstance(data, dict) and isinstance(data.get("trial"), dict):
                data = data["trial"]
            if stage == "claim" and response.status_code < 400:
                data = g.claim_summary
            if stage in {"feedback_followup", "feedback_status"}:
                data = {**(data or {}), "id": request.view_args["feedback_id"]}
                submitted = request.get_json(silent=True)
                if isinstance(submitted, dict):
                    action = submitted.get("action")
                    if isinstance(action, str) and action in ACTIONS:
                        data["action"] = action
                    if type(submitted.get("revision")) is int:
                        data["expected_revision"] = submitted["revision"]
            if getattr(g, "committed_order", None):
                data = g.committed_order
            record_response(directory, g.trial_request_id, path, stage, response.status_code, data, operation,
                            reset=request.get_json(silent=True) if path == "api/reset" and request.is_json else None)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.errorhandler(TrialError)
    def trial_error(error):
        result = {"code": error.status, "msg": str(error)}
        if isinstance(error, SessionChanged):
            result["error"] = "SessionChanged"
        request_id = getattr(g, "trial_request_id", None)
        if request_id:
            result["request_id"] = request_id
        response = jsonify(result)
        if request_id:
            response.headers["X-Request-ID"] = request_id
        return response, error.status

    def with_link(result):
        trial, token = result
        result = {"trial": trial, "link": f"{url_for('join')}#{token}" if token else None}
        if trial:
            alerts = capture_health(trial["id"])
            if any(alerts.values()):
                result["capture_alerts"] = alerts
        return result

    @app.get("/")
    def closed():
        return render_template("join.html", join=False)

    def join_cookie(response, browser):
        response.set_cookie(join_cookie_name, browser, path=url_for("join"), secure=secure_cookies,
                            httponly=True, samesite="Strict", max_age=TRIAL_COOKIE_MAX_AGE)

    @app.get("/trial/join")
    def join():
        response = make_response(render_template("join.html", join=True, text_only=text_only))
        browser = request.cookies.get(join_cookie_name, "")
        if not TOKEN.fullmatch(browser):
            join_cookie(response, secrets.token_urlsafe(32))
        return response

    @app.post("/trial/join")
    def claim():
        browser = request.cookies.get(join_cookie_name, "")
        if not TOKEN.fullmatch(browser):
            browser = secrets.token_urlsafe(32)
        try:
            trial = rounds.claim(request_body().get("token"), browser,
                                 on_attempt=lambda directory: track(directory, "manage/claim", "claim"))
        except OSError as exc:
            raise TrialError("暂时无法保存领取状态，请在当前浏览器重试。", 503) from exc
        g.claim_summary = trial.summary()
        response = jsonify({"entry": trial.entry, "session_id": trial.session_id})
        response.set_cookie(lease_cookie_name, trial.lease, path=trial.entry, secure=secure_cookies,
                            httponly=True, samesite="Strict", max_age=TRIAL_COOKIE_MAX_AGE)
        join_cookie(response, browser)
        return response

    @app.get("/trial/device-check")
    def device_check():
        response = make_response(render_template("device_check.html", text_only=text_only))
        response.set_cookie(probe_cookie_name, secrets.token_urlsafe(32), path=url_for("device_check"),
                            secure=secure_cookies, httponly=True, samesite="Strict", max_age=300)
        return response

    @app.get("/trial/device-check/status")
    def device_check_status():
        response = jsonify({"cookie": bool(TOKEN.fullmatch(request.cookies.get(probe_cookie_name, "")))})
        response.delete_cookie(probe_cookie_name, path=url_for("device_check"),
                               secure=secure_cookies, httponly=True, samesite="Strict")
        return response

    @app.get("/manage")
    def manage():
        return render_template("manage.html", csrf=csrf)

    @app.route("/manage/trial", methods=["GET", "POST"])
    def manage_trial():
        if request.method == "GET":
            return jsonify(with_link(rounds.management_state()))
        track(rounds.root / "_management", "manage/create", "create")
        body = request_body()
        try:
            result = rounds.create(body.get("claim_minutes"), body.get("duration_minutes"))
        except (OSError, RuntimeError) as error:
            LOGGER.warning("Trial startup failed: %s", error)
            raise TrialError("开启试用失败，请检查已运行的模型服务和试用进程日志。", 503)
        g.operation = (rounds.root / result[0]["id"], "manage/create", "create", None)
        return jsonify(with_link(result)), 201

    @app.post("/manage/trial/<trial_id>/<action>")
    def manage_action(trial_id, action):
        if (action in {"extend", "reissue", "recover", "end"} and TRIAL_ID.fullmatch(trial_id)
                and (rounds.root / trial_id / "trial.json").is_file()):
            track(rounds.root / trial_id, "manage/" + action, action)
        body = request_body()
        if getattr(g, "operation", None):
            g.operation = (*g.operation[:3], body.get("operation_id"))
        try:
            if action in {"extend", "reissue", "recover", "end"} and not body.get("operation_id"):
                raise TrialError("管理操作需要操作编号和所见版本，请刷新后重试。", 400)
            if action == "extend":
                extended = rounds.extend(trial_id, body.get("minutes"), body.get("operation_id"),
                                         body.get("expected_ends_at"))
                return jsonify(with_link((extended, None)))
            return jsonify(with_link(rounds.manage(trial_id, action, body)))
        except OSError as exc:
            raise TrialError("场次状态暂时无法保存，请核对最新状态后重试。", 503) from exc

    @app.route("/manage/workspace/", defaults={"path": ""}, methods=["GET", "POST"])
    @app.route("/manage/workspace/<path:path>", methods=["GET", "POST"])
    def admin_workspace(path):
        if path.startswith("_trial/feedback"):
            raise TrialError("试用反馈仅供限时场次使用。", 404)
        if path in {"", "dashboard"}:
            if request.method not in {"GET", "HEAD"}:
                raise TrialError("请使用工作台页面。", 405)
            workspace.open()
            return render_template("index.html" if not path else "ros2_dashboard.html", workspace_csrf=csrf)
        return serve_workspace(workspace.open(), path, False)

    @app.route("/trial/<trial_id>/proxy/<int:port>/", defaults={"path": ""}, methods=["GET", "POST"])
    @app.route("/trial/<trial_id>/proxy/<int:port>/<path:path>", methods=["GET", "POST"])
    def trial_request(trial_id, port, path):
        lease = request.cookies.get(lease_cookie_name)
        feedback_only = False
        try:
            trial = rounds.authorize(trial_id, port, lease)
        except TrialError:
            grace = rounds.feedback_grace(trial_id, port, lease)
            if path == "_trial/status" and grace:
                return jsonify({"feedback_until": grace[1].isoformat(), "server_now": rounds.wall_clock().isoformat()}), 410
            if path == "_trial/feedback" and request.method == "POST" and grace:
                trial, feedback_only = grace[0], True
            elif request.method == "GET" and path in {"", "dashboard"}:
                return render_template("join.html", join=False), 410
            else:
                raise
        return serve_workspace(trial, path, feedback_only, lease)

    def serve_workspace(trial, path, feedback_only, lease=None):
        if request.method == "POST" and path in {
            "api/chat", "api/history/load", "api/session/resume", "api/reset", "_trial/session/new",
        }:
            with ExitStack() as locks:
                # Returning can orphan an unarchived child. Exclude edits until selection commits.
                selection = request.get_json(silent=True) if path == "_trial/session/new" else None
                returning = path == "api/session/resume" or (
                    isinstance(selection, dict) and selection.get("expected_session_id") is not None
                )
                try:
                    locks.enter_context(browser_lock(trial.directory, transferring=returning))
                except BlockingIOError:
                    track(trial.directory, path, REQUEST_STAGES[path])
                    raise SessionChanged() from None
                # A handoff may have completed between authorization and taking the lock.
                if trial is not workspace:
                    trial = rounds.authorize(trial.id, trial.runtime.port, lease)
                g.browser_generation = trial.browser_generation
                return handle_request(trial, path, feedback_only)
        return handle_request(trial, path, feedback_only)

    def handle_request(trial, path, feedback_only):
        selection = workspace if trial is workspace else rounds
        if text_only and path == "api/asr":
            raise TrialError("本场仅开放文字输入。", 403)
        if path.startswith("_trial/operations/") and request.method == "GET":
            return lookup(trial.directory, path.removeprefix("_trial/operations/"))
        stage = None
        if request.method == "POST":
            stage = "feedback" if path == "_trial/feedback" else REQUEST_STAGES.get(path)
            if stage:
                track(trial.directory, path, stage)
                body = request.get_json(silent=True) if request.is_json else None
                if isinstance(body, dict):
                    operation = body.get("client_turn_id") or body.get("client_reset_id") or body.get("operation_id")
                    g.operation = (trial.directory, path, stage, operation)
        if path == "_trial/status":
            sid, epoch, pending = selection.session_snapshot(trial)
            return jsonify({"ends_at": trial.ends_at.isoformat() if trial.ends_at else None,
                            "server_now": rounds.wall_clock().isoformat(),
                            "latest_start_at": (trial.ends_at - REVIEW_WINDOW).isoformat() if trial.ends_at else None,
                            "session_id": sid, "session_epoch": epoch, "pending_reset_id": pending,
                            "pending_reset_version": trial.pending_reset_version,
                            "voice_enabled": not text_only,
                            "asr_available": not text_only and getattr(trial.runtime, "asr_available", True)})
        if hasattr(g, "browser_generation"):
            g.session_before, epoch, pending = selection.session_snapshot(trial)
            payload = request_body()
            supplied = request.headers.get("X-Trial-Session-Epoch")
            if supplied is None:
                # Permit legacy initial submissions only before any selection or rotation.
                if path != "api/chat" or epoch or g.session_before or payload.get("session_id") is not None:
                    raise SessionChanged()
                supplied = "0"
            if not re.fullmatch(r"[0-9]{1,16}", supplied):
                raise TrialError("会话版本无效。", 400)
            g.session_epoch = int(supplied)
            if path == "_trial/session/new":
                operation = request_body().get("client_reset_id")
                if not isinstance(operation, str) or not re.fullmatch(r"[a-f0-9]{32}", operation):
                    raise TrialError("新会话请求标识无效。", 400)
                expected = request_body().get("expected_session_id")
                if expected is not None and (not isinstance(expected, str) or not expected.strip()):
                    raise TrialError("无效的会话标识。", 400)
                if expected is not None and expected == g.session_before:
                    if pending or g.session_epoch != epoch or not missing_session(trial.runtime, expected):
                        raise SessionChanged()
                epoch = selection.remember_reset(trial, expected, None, operation, g.session_epoch)
                return jsonify(ok=True, reset=True, session_epoch=epoch)
            if path == "api/reset":
                if not isinstance(payload.get("client_reset_id"), str) or not re.fullmatch(
                    r"[a-f0-9]{32}", payload["client_reset_id"]
                ) or type(payload.get("expected_slot_version")) is not int:
                    raise TrialError("重置需要操作编号及所见草稿版本，请刷新核对。", 400)
                selection.check_reset(trial, payload.get("session_id"), payload.get("client_reset_id"),
                                   g.session_epoch, payload.get("preserve_return") is True,
                                   payload.get("expected_slot_version"))
            elif g.session_epoch != epoch or pending:
                raise SessionChanged()
            else:
                source = payload.get("session_id")
                first_retry = (path == "api/chat" and source is None and trial.first_turn_id
                               and payload.get("client_turn_id") == trial.first_turn_id)
                g.replay_only = bool(first_retry and g.session_before)
                if source != g.session_before and not first_retry:
                    raise SessionChanged()
                separate = path == "api/history/load" and payload.get("open_separately") is True
                if source and not separate and type(payload.get("expected_slot_version")) is not int:
                    raise TrialError("操作缺少草稿版本，请刷新核对。", 400)
        if path == "_trial/usage":
            if request.method != "POST":
                raise TrialError("请使用试用页面上报使用情况。", 405)
            event = request_body().get("event")
            if not isinstance(event, str) or event not in BROWSER_EVENTS:
                raise TrialError("不支持的使用事件。", 400)
            if not TrialMetrics(trial.directory).browser(event):
                raise TrialError("使用事件暂时无法保存。", 503)
            return Response(status=204)
        request_id = getattr(g, "trial_request_id", None)
        metrics = TrialMetrics(trial.directory) if stage else None
        started = perf_counter()
        submitted = request.get_json(silent=True) if stage in {"review", "dispatch", "control", "control_review"} else {}
        reference = submitted.get("intent_id") if isinstance(submitted, dict) else None
        event_id = metrics.start(request_id, stage) if metrics else None
        try:
            if path.startswith("_trial/feedback"):
                if stage == "feedback":
                    g.operation = (trial.directory, path, stage, request.form.get("nonce"))
                try:
                    response = make_response(handle_trial_feedback(path, trial, feedback, diagnostics, grace=feedback_only))
                except OSError:
                    LOGGER.exception("Trial feedback storage unavailable")
                    raise TrialError("暂时无法保存或读取反馈，已保留操作编号，请重试。", 503) from None
            else:
                response = forward_trial(trial, path, request_id, selection)
        except (TrialError, HTTPException) as exc:
            status = exc.status if isinstance(exc, TrialError) else exc.code
            if metrics:
                metrics.finish(event_id, stage, status, getattr(g, "committed_order", {}),
                               round((perf_counter() - started) * 1000, 2), reference=reference)
            raise
        if metrics:
            result = response.get_json(silent=True) if response.is_json else {}
            metrics.finish(event_id, stage, response.status_code, result, round((perf_counter() - started) * 1000, 2),
                           reference=reference)
        return response

    def forward_trial(trial, path, request_id, selection):
        g.trial_ends_at = trial.ends_at.isoformat() if trial.ends_at else None
        kind = EVIDENCE_ROUTES.get(path) if request.method == "POST" else None
        evidence = None
        if kind:
            evidence = TrialEvidence(trial.directory)
            try:
                record_submission(evidence, request_id, kind)
            except STORAGE_ERRORS:
                evidence_fault(trial.id, "input", request_id)
        trace = None
        try:
            trace = diagnostics.begin(trial.id, path, request.method, request_id,
                                      workspace_order=request.args.get("view") == "workspace")
        except Exception:
            LOGGER.warning("Failed to record trial service request")
        try:
            response = proxy_to_runtime(trial.runtime, path, request_id or (trace[1] if trace else None),
                                        capture=request_id is not None)
        except TrialError as error:
            record_outcome(trace, error.status)
            if evidence:
                finish_submission(evidence, trial.id, request_id, error.status, {
                    "code": error.status, "msg": str(error), "request_id": request_id,
                })
            raise
        if (path == "api/reset" and response.status_code in (409, 503) and response.is_json
                and response.get_json().get("error") in {"HistorySavePending", "DraftVersionChanged"}):
            selection.reject_reset(trial, request_body().get("client_reset_id"), g.session_epoch)
        record_outcome(trace, response.status_code, response)
        if path == "api/mcp/execution-review-events" and response.status_code == 200 and response.is_json:
            feed = response.get_json()
            for event in feed.get("events", []):
                route = ({"endpoint": "admin_workspace"} if trial is workspace else
                         {"endpoint": "trial_request", "trial_id": trial.id, "port": trial.runtime.port})
                event["review_url"] = url_for(**route, path="dashboard", intent_id=event["intent_id"])
            response.set_data(app.json.dumps(feed))
        if evidence:
            result = response.get_json(silent=True) if response.is_json else response.get_data(as_text=True)
            finish_submission(evidence, trial.id, request_id, response.status_code, result)
        if request_id:
            response.headers["X-Request-ID"] = request_id
        if response.status_code < 400 and request.method == "POST" and path in {"api/chat", "api/history/load", "api/session/resume", "api/reset"}:
            body = response.get_json(silent=True)
            if isinstance(body, dict) and body.get("code", 200) == 200:
                if path == "api/reset" and body.get("reset") is True:
                    replacement = body.get("session_id")
                    payload = request_body()
                    body["session_epoch"] = selection.remember_reset(
                        trial, payload.get("session_id"), replacement if isinstance(replacement, str) else None,
                        payload.get("client_reset_id"), g.session_epoch,
                    )
                    response.set_data(app.json.dumps(body))
                elif isinstance(body.get("session_id"), str):
                    if getattr(g, "replay_only", False) and body["session_id"] != g.session_before:
                        raise SessionChanged()
                    try:
                        body["session_epoch"] = selection.remember_session(
                            trial, body["session_id"], g.session_epoch, g.session_before,
                            request_body().get("client_turn_id") if path == "api/chat" else None,
                        )
                    except SessionChanged:
                        if path != "api/chat" or not (body.get("newly_archived") is True
                                                      or body.get("draft_updated") is True
                                                      or isinstance(body.get("ros2_control"), dict)):
                            raise
                        # The worker committed. Deliver the receipt without reselecting the old session.
                        body["selection_changed"] = True
                    except TrialError as error:
                        # Access can expire between the worker commit and the selection update.
                        # Keep the receipt internal and return the original access error.
                        if error.status == 410 and path == "api/chat" and body.get("newly_archived") is True:
                            g.committed_order = body
                        raise
                    response.set_data(app.json.dumps(body))
        return response

    return app


def watch_expiry(rounds, stop):
    while not stop.wait(1):
        try:
            rounds.status()
        except (OSError, RuntimeError):
            LOGGER.exception("Could not close an expired trial")


def watch_rounds(rounds, stop):
    next_recovery = 0
    while not stop.wait(1):
        now = perf_counter()
        if now >= next_recovery:
            next_recovery = now + 5
            for pending in rounds.root.glob("*/" + PENDING_DB):
                if stop.is_set():
                    return
                try:
                    recover_operations(pending.parent)
                except STORAGE_ERRORS:
                    LOGGER.warning("Operation receipt recovery deferred for %s", pending.parent.name)
            for pending in rounds.root.glob("*/turns_pending"):
                if stop.is_set():
                    return
                try:
                    TrialEvidence(pending.parent).recover()
                except STORAGE_ERRORS:
                    LOGGER.warning("Trial evidence recovery could not scan round %s", pending.parent.name)

            for pending in rounds.root.glob("*/history_pending"):
                if stop.is_set():
                    return
                try:
                    recover_history(pending.parent)
                except STORAGE_ERRORS:
                    LOGGER.warning("Trial history recovery could not scan round %s", pending.parent.name)
            for pending in rounds.root.glob("*/usage_pending"):
                if stop.is_set():
                    return
                try:
                    TrialMetrics(pending.parent).recover()
                except STORAGE_ERRORS:
                    LOGGER.warning("Trial usage recovery could not scan round %s", pending.parent.name)


def shutdown_on_sigterm(_signal, _frame):
    raise SystemExit(0)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", default=18892, type=int)
    parser.add_argument("--tls-cert", type=Path)
    parser.add_argument("--tls-key", type=Path)
    parser.add_argument("--http-text-only", action="store_true",
                        help="仅在指定内网 IPv4 地址上提供无加密文字试用，禁用语音输入")
    args = parser.parse_args(argv)
    try:
        address = ip_address(args.bind)
    except ValueError:
        parser.error("请提供明确的监听 IP 地址。")
    if bool(args.tls_cert) != bool(args.tls_key):
        parser.error("TLS 证书和私钥必须同时提供。")
    if args.http_text_only:
        if args.tls_cert:
            parser.error("HTTP 文字模式不能同时配置 TLS 证书。")
        if not any(address in ip_network(net) for net in
                   ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")):
            parser.error("HTTP 文字模式仅允许绑定指定内网或回环 IPv4 地址。")
        if not 1 <= args.port <= 65535:
            parser.error("HTTP 文字模式必须指定有效端口。")
    elif not address.is_loopback and not args.tls_cert:
        parser.error("对内网开放时请配置 TLS，或显式指定 --http-text-only。")
    return args


def main():
    args = parse_args()
    admin = os.environ.get("SEAGENT_TRIAL_ADMIN_TOKEN", "")
    if len(admin) < 16:
        parser.error("请通过 SEAGENT_TRIAL_ADMIN_TOKEN 提供独立管理凭据，至少 16 字符。")
    http_origin = None
    if args.http_text_only:
        http_origin = f"http://{args.bind}" + (f":{args.port}" if args.port != 80 else "")
        LOGGER.warning("已启用未加密 HTTP 文字试用，请仅在受信内网使用独立管理凭据。")
    ssl_context = None
    if args.tls_cert:
        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
        ssl_context.load_cert_chain(args.tls_cert, args.tls_key)
    logging.basicConfig(level=logging.INFO)
    signal.signal(signal.SIGTERM, shutdown_on_sigterm)
    with lock_trial_root(args.data_root) as root:
        rounds = TrialRounds(root, runtime_factory=partial(TrialRuntime, text_only=args.http_text_only))
        stop = Event()
        expiry = Thread(target=watch_expiry, args=(rounds, stop), name="trial-expiry", daemon=True)
        app = create_app(rounds, admin, http_origin=http_origin)
        expiry.start()
        watcher = Thread(target=watch_rounds, args=(rounds, stop), name="trial-recovery", daemon=True)
        watcher.start()
        try:
            app.run(host=args.bind, port=args.port, ssl_context=ssl_context, threaded=True)
        finally:
            stop.set()
            expiry.join()
            watcher.join()
            try:
                rounds.close()
            finally:
                app.extensions["admin_workspace"].close()


if __name__ == "__main__":
    main()
