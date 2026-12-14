"""Advance a trial feedback case and prepare a reviewed regression specification."""

import re

from src.trial_diagnostics import timestamp
from src.trial_sessions import TrialError


STAGES = {
    "open": "待分诊", "triaged": "已分诊", "reproduced": "已记录复现",
    "fixed": "待复测", "verified": "待回告", "closed": "已回告", "legacy_closed": "此前已处理",
}
ACTIONS = {
    "triage": "记录分诊", "reproduce": "记录复现", "fix": "记录修复",
    "verify": "记录复测", "close": "发布回告", "close_without_fix": "回告并结案", "reopen": "重新打开",
}
AVAILABLE = {
    "open": ("triage",),
    "triaged": ("reproduce", "close_without_fix"),
    "reproduced": ("fix", "close_without_fix"),
    "fixed": ("verify",),
    "verified": ("close",),
    "closed": ("reopen",),
    "legacy_closed": ("reopen",),
}
CATEGORIES = {"defect": "功能缺陷", "suggestion": "优化建议", "question": "使用问题"}
PRIORITIES = {"high": "高", "normal": "正常", "low": "低"}
REPRODUCIBILITY = {"stable": "稳定复现", "intermittent": "偶发"}
VERDICTS = {"passed": "通过", "failed": "失败"}
CLOSURES = {
    "duplicate": "重复问题", "unreproduced": "暂未复现", "expected": "符合预期",
    "answered": "已答疑", "deferred": "纳入后续优化",
}
FIELDS = {
    "category": ("分类", CATEGORIES), "priority": ("优先级", PRIORITIES), "note": ("内部记录", None),
    "steps": ("复现步骤", None), "expected": ("期望结果", None), "actual": ("实际结果", None),
    "reproducibility": ("复现情况", REPRODUCIBILITY), "commit": ("Git 提交号", None),
    "verdict": ("复测结果", VERDICTS), "regression": ("回归用例位置或编号", None),
    "resolution": ("结案原因", CLOSURES), "reply": ("发给试用者的回告", None),
}
ACTION_FIELDS = {
    "triage": ("category", "priority", "note"),
    "reproduce": ("reproducibility", "steps", "expected", "actual"),
    "fix": ("commit", "note"),
    "verify": ("verdict", "commit", "regression", "note"),
    "close": ("reply",),
    "close_without_fix": ("resolution", "reply"),
    "reopen": ("note",),
}


def workflow(report):
    existing = report.get("workflow")
    if existing is not None:
        return existing
    stage = "legacy_closed" if report["status"] == "resolved" else "open"
    return {"stage": stage, "revision": 0, "events": []}


def required_text(data, field, limit=2000):
    value = data.get(field)
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise TrialError(f"请填写{FIELDS[field][0]}，最多 {limit} 字。", 400)
    return value.strip()


def choice(data, field):
    value = data.get(field)
    if not isinstance(value, str) or value not in FIELDS[field][1]:
        raise TrialError(f"请选择有效的{FIELDS[field][0]}。", 400)
    return value


def revision_id(data):
    commit = required_text(data, "commit", 40).lower()
    if not re.fullmatch(r"[0-9a-f]{7,40}", commit):
        raise TrialError("请填写 7 至 40 位 Git 提交号。", 400)
    return commit


def advance(report, data):
    current = workflow(report)
    action, version = data.get("action"), data.get("revision")
    if type(version) is not int or version != current["revision"]:
        raise TrialError("反馈已经更新，请刷新后重试。", 409)
    if not isinstance(action, str) or action not in AVAILABLE[current["stage"]]:
        raise TrialError("当前处理阶段不支持该操作。", 409)

    if action == "triage":
        detail = {field: choice(data, field) for field in ("category", "priority")}
        detail["note"] = required_text(data, "note")
        current["triage"], stage = detail, "triaged"
    elif action == "reproduce":
        detail = {field: required_text(data, field) for field in ("steps", "expected", "actual")}
        detail["reproducibility"] = choice(data, "reproducibility")
        current["reproduction"], stage = detail, "reproduced"
    elif action == "fix":
        detail = {"commit": revision_id(data), "note": required_text(data, "note")}
        current.pop("verification", None)
        current["fix"], stage = detail, "fixed"
    elif action == "verify":
        detail = {"verdict": choice(data, "verdict"), "commit": revision_id(data), "note": required_text(data, "note")}
        stable = current["reproduction"]["reproducibility"] == "stable"
        if (stable and detail["verdict"] == "passed") or data.get("regression"):
            detail["regression"] = required_text(data, "regression", 240)
        current["verification"] = detail
        stage = "verified" if detail["verdict"] == "passed" else "reproduced"
        if stage == "reproduced":
            current.pop("fix", None)
    elif action in {"close", "close_without_fix"}:
        detail = {"reply": required_text(data, "reply")}
        if action == "close_without_fix":
            detail["resolution"] = choice(data, "resolution")
        stage = "closed"
    else:
        detail = {"note": required_text(data, "note")}
        for key in ("triage", "reproduction", "fix", "verification"):
            current.pop(key, None)
        stage = "open"

    now = timestamp()
    if stage == "closed":
        current.update(public_reply=detail["reply"], replied_at=now)
    current.update(stage=stage, revision=version + 1)
    current["events"].append({"action": action, "at": now, "details": detail})
    legacy_status = "resolved" if stage == "closed" else ("open" if stage == "open" else "investigating")
    report.update(workflow=current, status=legacy_status, updated_at=now)
    return report


def regression_candidate(report):
    current = workflow(report)
    reproduction = current.get("reproduction")
    if not reproduction or reproduction["reproducibility"] != "stable":
        raise TrialError("记录稳定复现后才可导出回归用例。", 409)
    return {
        "feedback_id": report["id"],
        "steps": reproduction["steps"],
        "expected": reproduction["expected"],
        "observed_before_fix": reproduction["actual"],
        "fix_commit": current.get("fix", {}).get("commit"),
        "tested_commit": current.get("verification", {}).get("commit"),
        "verification": current.get("verification", {}).get("verdict"),
        "regression": current.get("verification", {}).get("regression"),
    }
