"""Only used by the loopback test server, after successful real inference."""
from functools import wraps

from flask import g, has_request_context, request

from regression.seagent1.device_cases import FIELDS, ROUTES
from regression.seagent1.intake_faults import corrupt


def corrupt_fields(result, fault):
    fake = {
        "drop": [],
        "wrong-id": [("equipment_unit_id", "LROV-150-002")],
        "wrong-model": [("equipment_type", "轻型工作级深海机器人 150HP")],
        "wrong-family": [("equipment_family", "轻型工作级深海机器人")],
        "duplicate": [("equipment_unit_id", unit) for unit in ("LROV-150-001", "OBSROV-75-001")],
        "unknown": [("equipment_unit_id", "UNKNOWN-999-999")],
        "mixed": [("equipment_unit_id", "LROV-150-002"), ("equipment_type", "观察级深海机器人 75HP")],
        "spurious-name": [("equipment_name", "QA_INTERNAL")],
    }
    others = [c for c in result.get("slot_candidates") or []
              if isinstance(c, dict) and not str(c.get("canonical_key")).startswith("equipment_")]
    others.extend(dict(raw_key=k, canonical_key=k, raw_value=v, normalized_value=v, confidence=1.0)
                  for k, v in fake[fault])
    return dict(result, slot_candidates=others)


def instrument(client):
    def wrap(method, router):
        @wraps(method)
        def call(self, messages, *args, **kwargs):
            count = getattr(g, "real_calls", 0) if has_request_context() else 0
            result = method(self, messages, *args, **kwargs)
            if not has_request_context() or getattr(g, "real_calls", 0) <= count:
                return result
            fault = request.headers.get("X-Device-Test")
            if router and fault in ROUTES:
                g.device_fault = fault
                return corrupt(fault)
            if (not router and fault in FIELDS and isinstance(result, dict)
                    and "equipment_unit_id" in messages[0]["content"]):
                g.device_fault = fault
                return corrupt_fields(result, fault)
            return result
        return call
    client.classify_interaction = wrap(client.classify_interaction, True)
    client.extract_json = wrap(client.extract_json, False)
