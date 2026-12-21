"""Corrupt only the completed model output inside a disposable loopback server."""
from functools import wraps

from flask import g, has_request_context, request
from diagnostic_cases import FIELD, ROUTE


def corruption(fault):
    if fault == "timeout":
        raise TimeoutError("QA_INTERNAL /private/router.py")
    if fault == "malformed":
        return {"operation": "QA_INTERNAL"}
    reason = {
        "flag": "has_task=false; QA_INTERNAL", "score": "0.95", "analysis": "内部分析：QA_INTERNAL 需要用户提供意图",
        "object": '{"field":"water_depth","reason_code":"QA_INTERNAL"}',
        "claim": "已保存水深999米并发布。QA_INTERNAL", "code": "LLM_ROUTE_FAILURE_CLARIFY QA_INTERNAL",
    }[fault]
    return dict(operation="CLARIFY", confidence=1.0, clarification_reason=reason, reason_code="QA_INTERNAL")


def notes(fault):
    return {
        "bare": [0.95,"0.95。","95%"], "percent": ["95%", "9.5e-1", "confidence: 0.95"],
        "nested": [{"field":"water_depth","reason":{"code":"QA_INTERNAL"}},["QA_INTERNAL"]],
        "prose": ["内部分析：判断不出用户是否要写入。QA_INTERNAL"],
        "action": ["已保存水深999米并确认发布。QA_INTERNAL"],
        "forged": ["同轮具体任务类型互相冲突，请只指定一种任务操作。QA_INTERNAL"],
        "debug": ["Traceback (most recent call last): /private/QA_INTERNAL.py"],
        "mixed": ["has_task=true", "slot_candidates=[]", "QA_INTERNAL", {"canonical_key":"start_time"}],
    }[fault]


def instrument(client):
    def wrap(method, router):
        @wraps(method)
        def injected(self, *args, **kwargs):
            count = getattr(g, "real_calls", 0) if has_request_context() else 0
            result = method(self, *args, **kwargs)
            if not has_request_context() or getattr(g, "real_calls", 0) <= count:
                return result
            fault = request.headers.get("X-Diagnostic-Test")
            if router and fault in ROUTE:
                g.diag_fault = fault
                return corruption(fault)
            if not router and fault in FIELD and isinstance(result, dict):
                g.diag_fault = fault
                return dict(result, unresolved=notes(fault))
            return result
        return injected
    client.classify_interaction = wrap(client.classify_interaction, True)
    client.extract_json = wrap(client.extract_json, False)
