"""Inject a single route or field fault only after a real model response."""
from functools import wraps

from flask import g, has_request_context, request

from coordinate_cases import START, END, ROUTES, FIELDS, UNSAFE, point
from intake_faults import corrupt


def corrupt_fields(result, fault):
    x, y = point(18.2, 112.3), point(18.4, 112.5)
    a, b = g.expected_points
    fake = {
        "omit": [], "swap": [(START, b), (END, a)], "shift": [(START, x), (END, y)],
        "axis": [(START, point(a["lon"], a["lat"])), (END, point(b["lon"], b["lat"]))],
        "half": [(END, b)], "duplicate": [(START, a), (START, x), (END, b)],
        "invalid": [(START, "QA_INTERNAL"), (END, point(99, 190))],
        "extra": [(START, a), (END, b), ("water_depth", 999), ("oilfield_coordinates", x)],
    }
    candidates = [c for c in result.get("slot_candidates") or []
                  if isinstance(c, dict) and c.get("canonical_key") not in (START, END)]
    candidates.extend(dict(raw_key=k, canonical_key=k, raw_value=v, normalized_value=v, confidence=1.0)
                      for k, v in fake[fault])
    return dict(result, slot_candidates=candidates)


def instrument(client):
    def wrap(method, router):
        @wraps(method)
        def call(self, messages, *args, **kwargs):
            count = getattr(g, "real_calls", 0) if has_request_context() else 0
            result = method(self, messages, *args, **kwargs)
            if not has_request_context() or getattr(g, "real_calls", 0) <= count:
                return result
            fault = request.headers.get("X-Point-Test")
            if router and fault in ROUTES + UNSAFE:
                g.point_fault = fault
                return corrupt("write" if fault in UNSAFE else fault)
            if (not router and fault in FIELDS and isinstance(result, dict)
                    and "start_point" in messages[0]["content"]):
                import re
                pairs = re.findall(r"\(([\d.]+),([\d.]+)\)", request.get_json()["message"])
                g.expected_points = [point(float(x), float(y)) for x, y in pairs]
                g.point_fault = fault
                return corrupt_fields(result, fault)
            return result
        return call
    client.classify_interaction = wrap(client.classify_interaction, True)
    client.extract_json = wrap(client.extract_json, False)
