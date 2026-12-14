"""Expose per-trial feedback and the existing administrator's private inbox."""

from io import BytesIO
import logging
from pathlib import Path
import re

from flask import jsonify, render_template, request, send_file

from src.trial_evidence import TrialEvidence
from src.trial_feedback import STATUSES, TRIAL_ID, feedback_context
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
        evidence = TrialEvidence(feedback.root / trial_id)
        linked = []
        for item in report["diagnostic"]["requests"]:
            request_id = item["request_id"]
            if item["path"] in {"/api/chat", "/api/asr"} and evidence.contains(request_id):
                linked.append(request_id)
        return render_template("feedback_admin.html", report=report, statuses=STATUSES, csrf=csrf,
                               evidence_available=evidence.path.is_file(), linked=linked)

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


def register_evidence_admin(app, root):
    def archive(trial_id):
        if not TRIAL_ID.fullmatch(trial_id) or not (root / trial_id / "trial.json").is_file():
            raise TrialError("未找到该试用场次。", 404)
        return TrialEvidence(root / trial_id)

    def original_record(trial_id, request_id):
        evidence = archive(trial_id)
        record = evidence.get(request_id)
        if record is None:
            raise TrialError("该请求暂无原始记录。", 404)
        return evidence, record

    @app.get("/manage/turns")
    def evidence_rounds():
        trials = sorted(
            (path.parent.name for path in root.glob("*/turns.sqlite3")
             if TRIAL_ID.fullmatch(path.parent.name)),
            key=lambda trial_id: (root / trial_id / "turns.sqlite3").stat().st_mtime,
            reverse=True,
        )
        return render_template("trial_turns.html", trials=trials)

    @app.get("/manage/turns/<trial_id>")
    def evidence_list(trial_id):
        before = request.args.get("before", type=int)
        if before is not None and not 1 <= before < 2 ** 63:
            raise TrialError("列表位置无效。", 400)
        records, next_page = archive(trial_id).page(before)
        return render_template("trial_turns.html", trial_id=trial_id, records=records, next_page=next_page)

    @app.get("/manage/turns/<trial_id>/<request_id>")
    def evidence_detail(trial_id, request_id):
        evidence, record = original_record(trial_id, request_id)
        asr_request = record["submission"].get("asr_request_id")
        voice = evidence.get(asr_request) if isinstance(asr_request, str) else None
        before, after = record["draft_before"], record["draft_after"]
        changed_fields = []
        if before is not None and after is not None:
            previous, current = before["state"], after["state"]
            changed_fields = [
                field for field in sorted(previous.keys() | current.keys())
                if field not in previous or field not in current or previous[field] != current[field]
            ]
        return render_template("trial_turns.html", trial_id=trial_id, record=record, changed_fields=changed_fields,
                               voice=voice if voice and voice["kind"] == "asr" else None)

    @app.get("/manage/turns/<trial_id>/<request_id>/audio")
    def evidence_audio(trial_id, request_id):
        evidence, record = original_record(trial_id, request_id)
        content = evidence.audio(request_id)
        if content is None:
            raise TrialError("该请求暂无录音。", 404)
        suffix = Path(record["submission"].get("filename") or "").suffix.lower()
        extension = suffix if re.fullmatch(r"\.[a-z0-9]{1,8}", suffix) else ".bin"
        response = send_file(BytesIO(content), as_attachment=True, mimetype="application/octet-stream",
                             download_name=request_id + extension)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
