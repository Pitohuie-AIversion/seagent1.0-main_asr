"""Expose per-trial feedback and the existing administrator's private inbox."""

import logging

from flask import jsonify, render_template, request, send_file

from src.trial_feedback import STATUSES, feedback_context
from src.trial_sessions import TrialError


LOGGER = logging.getLogger(__name__)


def handle_trial_feedback(path, trial, feedback, diagnostics):
    if request.method != "POST":
        raise TrialError("请通过反馈表单提交。", 405)
    if path == "_trial/feedback/context":
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise TrialError("反馈上下文无效。", 400)
        nonce, view = feedback_context(body)
        try:
            diagnostics.capture(trial.id, nonce, view)
        except Exception:
            LOGGER.warning("Failed to capture trial feedback context")
        return jsonify({"code": 200})
    if path != "_trial/feedback":
        raise TrialError("未找到该反馈入口。", 404)
    nonce, view = feedback_context(request.form)
    try:
        diagnostic = diagnostics.snapshot(trial.id, trial.directory, nonce, view)
    except Exception:
        LOGGER.warning("Failed to collect trial feedback diagnostics")
        diagnostic = {"view": view, "requests": [], "backend_logs": [], "version": {}, "complete": False}
    report, created = feedback.submit(
        trial.id, nonce, request.form.get("description", ""),
        [upload for upload in request.files.getlist("screenshots") if upload.filename], diagnostic,
    )
    return jsonify({"id": report["id"], "status": report["status"]}), 201 if created else 200


def register_feedback_admin(app, feedback, csrf):
    @app.get("/manage/feedback")
    def feedback_list():
        search = request.args.get("q", "").strip().upper()[:30]
        return render_template("feedback_admin.html", reports=feedback.list(search), search=search, statuses=STATUSES)

    @app.get("/manage/feedback/<trial_id>/<feedback_id>")
    def feedback_detail(trial_id, feedback_id):
        report = feedback.get(trial_id, feedback_id)
        return render_template("feedback_admin.html", report=report, statuses=STATUSES, csrf=csrf)

    @app.get("/manage/feedback/<trial_id>/<feedback_id>/attachments/<int:index>")
    def feedback_attachment(trial_id, feedback_id, index):
        path = feedback.attachment(trial_id, feedback_id, index)
        response = send_file(path, as_attachment=True, mimetype="application/octet-stream")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.post("/manage/feedback/<trial_id>/<feedback_id>/status")
    def feedback_status(trial_id, feedback_id):
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise TrialError("请提交有效的反馈状态。", 400)
        report = feedback.set_status(trial_id, feedback_id, data.get("status"))
        return jsonify({"id": report["id"], "status": report["status"]})
