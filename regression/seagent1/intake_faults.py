"""Only imported by the exported test server. Corrupt a completed router response."""
from functools import wraps

from flask import g, has_request_context, request


def corrupt(fault):
    if fault == "timeout":
        raise TimeoutError("injected router timeout")
    common = dict(schema_version=1, confidence=1.0, reason_code="INJECTED")
    if fault.startswith("hint-"):
        from device_hint_cases import plan
        return dict(common, **plan(fault.removeprefix("hint-")))
    options = {
        "clarify": dict(operation="CLARIFY", clarification_reason="has_task=false"),
        "read": dict(operation="READ", query_intent="KNOWLEDGE_QA"),
        "reported": dict(operation="READ", query_intent="GENERAL_CHAT", request_scope="reported"),
        "second": dict(operation="WRITE", request_scope="mixed", write_segments=[2]),
        "partial": dict(operation="WRITE", request_scope="mixed", write_segments=[1]),
        "control": dict(operation="CONTROL", emergency_action="stop"),
        "invalid": dict(operation="INVALID"),
        "low": dict(operation="WRITE", confidence=0.01),
        "write": dict(operation="WRITE"),
        "project": dict(operation="WRITE", request_scope="mixed", write_segments=[1, 2, 3]),
    }
    return dict(common, **options[fault])


def instrument(client):
    from src.extractor import ParameterExtractor
    resolve = ParameterExtractor.resolve_allowed_candidate

    @wraps(resolve)
    def resolve_candidate(self, raw_value, field_key, *args, **kwargs):
        result = resolve(self, raw_value, field_key, *args, **kwargs)
        if (has_request_context() and field_key == "equipment_type"
                and request.headers.get("X-Intake-Test") in {"hint-ambiguous", "hint-mixed_ambiguous"}):
            g.hint_unresolved = True
            return None
        return result

    ParameterExtractor.resolve_allowed_candidate = resolve_candidate
    classify = client.classify_interaction

    @wraps(classify)
    def routed(self, *args, **kwargs):
        before = getattr(g, "real_calls", 0) if has_request_context() else 0
        result = classify(self, *args, **kwargs)
        if has_request_context() and getattr(g, "real_calls", 0) > before:
            g.real_route = str(result.get("operation", "missing")) if isinstance(result, dict) else "invalid"
            fault = request.headers.get("X-Intake-Test")
            if fault:
                g.intake_injected = fault
                return corrupt(fault)
        return result

    client.classify_interaction = routed
