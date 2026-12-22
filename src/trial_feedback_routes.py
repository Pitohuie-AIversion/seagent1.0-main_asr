"""Expose per-trial feedback and the existing administrator's private inbox."""

import hmac
from io import BytesIO
import json
import logging
from pathlib import Path
import re
import sqlite3

from flask import jsonify, render_template, request, send_file, url_for

from src.trial_evidence import REQUEST_ID, TrialEvidence
from src.trial_feedback import FeedbackChanged, TRIAL_ID, feedback_context
from src.trial_followup import ACTIONS, ACTION_FIELDS, AVAILABLE, FIELDS, PRIORITIES, STAGES, regression_candidate, workflow
from src.trial_operations import operation_commits, operation_result
from src.trial_sessions import TrialError


LOGGER = logging.getLogger(__name__)


def receipt_url(report):
    secret = report.get("receipt_secret")
    if secret:
        receipt = ".".join((report["trial_id"], report["id"], secret))
        return url_for("feedback_receipt", _anchor=receipt)
    return None


def feedback_permission(trial, nonce, view):
    return hmac.digest(trial.feedback_key, f"{nonce}:{view}".encode(), "sha256").hex()


def handle_trial_feedback(path, trial, feedback, diagnostics, *, grace=False):
    if request.method != "POST":
        raise TrialError("请通过反馈表单提交。", 405)
    if path in {"_trial/feedback/context", "_trial/feedback/receipt"}:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise TrialError("反馈上下文无效。", 400)
        nonce, view = feedback_context(body)
        if path == "_trial/feedback/receipt":
            report = feedback.get(trial.id, feedback.feedback_id(trial.id, nonce))
            return jsonify(id=report["id"], status=report["status"], receipt_url=receipt_url(report))
        try:
            diagnostics.capture(trial.id, nonce, view)
        except Exception:
            LOGGER.warning("Failed to capture trial feedback context")
        return jsonify({"code": 200, "submit_token": feedback_permission(trial, nonce, view)})
    if path != "_trial/feedback":
        raise TrialError("未找到该反馈入口。", 404)
    nonce, view = feedback_context(request.form)
    if grace and not hmac.compare_digest(
        request.form.get("submit_token", "").encode(), feedback_permission(trial, nonce, view).encode()
    ):
        raise TrialError("场次已结束，只能提交结束前已打开的反馈。", 410)
    try:
        diagnostic = diagnostics.snapshot(trial.id, trial.directory, nonce, view)
    except Exception:
        LOGGER.warning("Failed to collect trial feedback diagnostics")
        diagnostic = {"view": view, "requests": [], "backend_logs": [], "version": {}, "complete": False}
    try:
        report, created = feedback.submit(
            trial.id, nonce, request.form.get("description", ""),
            [upload for upload in request.files.getlist("screenshots") if upload.filename], diagnostic,
        )
    except FeedbackChanged as error:
        return jsonify(code=409, error="FeedbackChanged", id=error.feedback_id,
                       msg=str(error), can_submit_new=not grace), 409
    result = {"id": report["id"], "status": report["status"]}
    if link := receipt_url(report):
        result["receipt_url"] = link
    return jsonify(result), 201 if created else 200


def register_feedback_receipt(app, feedback):
    @app.get("/feedback/receipt")
    def feedback_receipt():
        return render_template("feedback_receipt.html")

    @app.post("/feedback/receipt/status")
    def feedback_receipt_status():
        request.max_content_length = 4 * 1024
        data = request.get_json(silent=True)
        return jsonify(feedback.public_status(data.get("receipt") if isinstance(data, dict) else None))


def register_feedback_admin(app, feedback, csrf):
    @app.get("/manage/feedback")
    def feedback_list():
        search = request.args.get("q", "").strip().upper()[:30]
        stage = request.args.get("stage", "")
        if stage and stage not in STAGES:
            raise TrialError("请选择有效的反馈阶段。", 400)
        priority = request.args.get("priority", "")
        if priority and priority not in PRIORITIES:
            raise TrialError("请选择有效的反馈优先级。", 400)
        page_size = 50
        reports, unavailable = feedback.list("")
        matches = [item for item in reports
                   if (not search or item["id"] == search)
                   and (not stage or item["stage"] == stage)
                   and (not priority or item["priority"] == priority)]
        pages = max(1, (len(matches) + page_size - 1) // page_size)
        page = min(pages, max(1, request.args.get("page", default=1, type=int)))
        offset = (page - 1) * page_size
        return render_template("feedback_admin.html", reports=matches[offset:offset + page_size],
                               unavailable=unavailable, search=search, total=len(reports), matched=len(matches),
                               pending=sum(item["stage"] == "open" for item in reports),
                               page=page, pages=pages, offset=offset, stages=STAGES, priorities=PRIORITIES,
                               stage_filter=stage, priority_filter=priority)

    @app.get("/manage/feedback/<trial_id>/<feedback_id>")
    def feedback_detail(trial_id, feedback_id):
        try:
            report = feedback.get(trial_id, feedback_id)
        except (OSError, ValueError) as exc:
            if isinstance(exc, TrialError):
                raise
            LOGGER.warning("Unable to read feedback %s", feedback_id)
            raise TrialError("该反馈暂时无法读取。", 503) from exc
        evidence = TrialEvidence(feedback.root / trial_id)
        linked = []
        evidence_unavailable = False
        outcomes = {}
        requests = report["diagnostic"]["requests"]
        proofs, unavailable = operation_commits(feedback.root / trial_id, [
            item["request_id"] for item in requests
            if item["path"] in {"/api/chat", "/api/mcp/execution-review", "/api/mcp/dispatch"}
        ])
        for item in requests:
            request_id = item["request_id"]
            if request_id in proofs and "/" + proofs[request_id]["path"] == item["path"]:
                outcomes[request_id] = proofs[request_id]
            elif request_id in unavailable:
                outcomes[request_id] = {"outcome": "暂时无法核对"}
            elif item.get("outcome") == "pending" or item.get("status") in (502, 504):
                try:
                    receipt = operation_result(feedback.root / trial_id, request_id)
                except (OSError, ValueError):
                    receipt = None
                if receipt and "/" + receipt["path"] == item["path"]:
                    outcomes[request_id] = receipt
            if not evidence_unavailable and item["path"] in {"/api/chat", "/api/asr"}:
                try:
                    if evidence.contains(request_id):
                        linked.append(request_id)
                except (OSError, sqlite3.Error):
                    evidence_unavailable = True
                    LOGGER.warning("Original records unavailable for feedback %s", feedback_id)
        current = workflow(report)
        return render_template("feedback_admin.html", report=report, followup=current, stages=STAGES, actions=ACTIONS,
                               action_fields=ACTION_FIELDS, available=AVAILABLE[current["stage"]], fields=FIELDS,
                               csrf=csrf, progress_url=receipt_url(report),
                               evidence_available=bool(linked) or (not evidence_unavailable and evidence.path.is_file()),
                               evidence_unavailable=evidence_unavailable, linked=linked, outcomes=outcomes)

    @app.get("/manage/feedback/<trial_id>/<feedback_id>/attachments/<int:index>")
    def feedback_attachment(trial_id, feedback_id, index):
        path = feedback.attachment(trial_id, feedback_id, index)
        response = send_file(path, as_attachment=True, mimetype="application/octet-stream")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.post("/manage/feedback/<trial_id>/<feedback_id>/followup")
    def feedback_followup(trial_id, feedback_id):
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise TrialError("请提交有效的处理记录。", 400)
        try:
            updated = feedback.update_followup(trial_id, feedback_id, data)
        except OSError as exc:
            raise TrialError("反馈暂时无法保存，请核对最新处理状态后重试。", 503) from exc
        current = updated["workflow"]
        return jsonify({"id": updated["id"], "stage": current["stage"], "revision": current["revision"]})

    @app.get("/manage/feedback/<trial_id>/<feedback_id>/regression")
    def feedback_regression(trial_id, feedback_id):
        candidate = regression_candidate(feedback.get(trial_id, feedback_id))
        content = (json.dumps(candidate, ensure_ascii=False, indent=2) + "\n").encode()
        response = send_file(BytesIO(content), as_attachment=True, mimetype="application/json",
                             download_name=f"{feedback_id}-regression.json")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.post("/manage/feedback/<trial_id>/<feedback_id>/status")
    def feedback_status(trial_id, feedback_id):
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise TrialError("请提交有效的反馈状态。", 400)
        try:
            report = feedback.set_status(trial_id, feedback_id, data.get("status"))
        except OSError as exc:
            raise TrialError("反馈暂时无法保存，请核对最新处理状态后重试。", 503) from exc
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
            {path.parent.name for name in ("turns.sqlite3", "turns_pending")
             for path in root.glob(f"*/{name}") if TRIAL_ID.fullmatch(path.parent.name)},
            key=lambda trial_id: (root / trial_id).stat().st_mtime,
            reverse=True,
        )
        return render_template("trial_turns.html", trials=trials)

    @app.get("/manage/turns/<trial_id>")
    def evidence_list(trial_id):
        before = request.args.get("before", type=int)
        if before is not None and not 1 <= before < 2 ** 63:
            raise TrialError("列表位置无效。", 400)
        evidence = archive(trial_id)
        primary_unavailable = False
        try:
            records, next_page = evidence.page(before)
        except (OSError, sqlite3.Error):
            LOGGER.warning("Unable to list primary originals for %s", trial_id)
            records, next_page, primary_unavailable = [], None, True
        staged = evidence.staged_originals()
        return render_template("trial_turns.html", trial_id=trial_id, records=records,
                               next_page=next_page, staged=staged, primary_unavailable=primary_unavailable)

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
        # A retry returns the original receipt. Never present it as another decision.
        result = record.get("result")
        receipt = result.get("turn_result") if isinstance(result, dict) and result.get("replayed") else None
        original = receipt.get("request_id") if isinstance(receipt, dict) else None
        if not isinstance(original, str) or not REQUEST_ID.fullmatch(original) or original == request_id:
            original = None
        proofs, unavailable = operation_commits(root / trial_id, [request_id])
        return render_template("trial_turns.html", trial_id=trial_id, record=record, changed_fields=changed_fields,
                               original_request=original,
                               proof=proofs.get(request_id), proof_unavailable=bool(unavailable),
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
