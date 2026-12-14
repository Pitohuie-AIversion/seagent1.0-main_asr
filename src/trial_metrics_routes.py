"""Show authenticated trial usage, failure reasons and readiness evidence."""

import json
import logging
import sqlite3

from flask import jsonify, render_template

from src.dispatch_journal import DispatchJournal
from src.trial_evidence import TrialEvidence
from src.trial_feedback import TRIAL_ID
from src.trial_metrics import OUTCOME_LABELS, STAGE_LABELS, TrialMetrics
from src.trial_sessions import TrialError


LOGGER = logging.getLogger(__name__)
ORIGINAL_REQUESTS = {"conversation", "voice", "intent", "model_call", "collection", "field_commit", "validation",
                     "confirmation", "archive", "automatic_dispatch"}
CHECKS = {
    "workspace_open": "工作台加载",
    "monitor_open": "运行监控加载",
    "conversation": "对话提交",
    "voice": "录音转写",
    "intent": "语义意图",
    "collection": "字段提取",
    "field_commit": "字段提交",
    "validation": "约束校验",
    "confirmation": "确认发布",
    "review": "计划工单复检",
    "feedback": "反馈提交",
}


def readiness(summary, dispatch, original_available):
    by_stage = {row["stage"]: row for row in summary["stages"]}
    checks = [
        {"label": label, "observed": bool(by_stage[key]["outcomes"].get("ok"))}
        for key, label in CHECKS.items()
    ]
    checks.extend([
        {"label": "原始记录入库", "observed": original_available},
        {"label": "正式工单归档", "observed": dispatch["archives"] > 0},
        {"label": "到期提醒生成", "observed": dispatch["reminders"] > 0},
        {"label": "模拟 ROS 回执", "observed": dispatch["states"].get("CONFIRMED", 0) > 0},
    ])
    return checks


def register_usage_admin(app, root):
    def load_report(trial_id):
        if not TRIAL_ID.fullmatch(trial_id):
            raise TrialError("未找到该试用场次。", 404)
        directory = root / trial_id
        try:
            trial = json.loads((directory / "trial.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise TrialError("未找到该试用场次。", 404) from None
        metrics = TrialMetrics(directory)
        evidence = TrialEvidence(directory)
        try:
            summary = metrics.summary()
            dispatch = DispatchJournal(directory / "runtime" / "result" / "task").trial_outcomes()
            recent = metrics.recent()
            originals, _ = evidence.page(None)
        except (OSError, sqlite3.Error, ValueError):
            LOGGER.warning("Could not read trial usage report for %s", trial_id)
            raise TrialError("暂时无法读取试用统计，请检查本场次目录及运行日志。", 503) from None
        original_ids = {item["request_id"] for item in originals}
        for item in recent:
            item["has_original"] = item["stage"] in ORIGINAL_REQUESTS and item["request_id"] in original_ids
        return {
            "trial": trial, "usage_available": metrics.path.is_file(), "summary": summary,
            "dispatch": dispatch, "recent": recent, "checks": readiness(summary, dispatch, bool(originals)),
        }

    @app.get("/manage/usage")
    def usage_rounds():
        trials = []
        for path in root.glob("*/trial.json"):
            if not TRIAL_ID.fullmatch(path.parent.name):
                continue
            try:
                trials.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                LOGGER.warning("Could not read trial summary for %s", path.parent.name)
        trials.sort(key=lambda item: item["created_at"], reverse=True)
        return render_template("trial_usage.html", trials=trials)

    @app.get("/manage/usage/<trial_id>")
    def usage_report(trial_id):
        return render_template("trial_usage.html", report=load_report(trial_id),
                               labels=STAGE_LABELS, outcomes=OUTCOME_LABELS)

    @app.get("/manage/usage/<trial_id>/report.json")
    def usage_export(trial_id):
        return jsonify(load_report(trial_id))
