"""Enabled exclusively on the disposable, loopback-only browser test server."""
from copy import deepcopy
from functools import wraps

from flask import g, has_request_context, request


def inject(value, fault):
    """Return None if this response cannot carry a verifiable injection."""
    if not isinstance(value, dict) or not isinstance(value.get("slot_candidates"), list):
        return None
    if not isinstance(value.get("unresolved", []), list) or not all(
        isinstance(c, dict) and isinstance(c.get("canonical_key"), str) and c["canonical_key"].strip()
        for c in value["slot_candidates"]
    ):
        return None
    data = deepcopy(value)
    candidates = data["slot_candidates"]
    key, wrong = {
        "omit": ("wellhead_id", None), "noise": ("cable_type", None),
        "depth_string": ("water_depth", "1.2"), "depth_number": ("water_depth", 1.2),
        "duplicate": ("water_depth", 99), "well": ("wellhead_id", "Z99"),
        "cable": ("cable_type", "电力电缆"), "extra": ("cable_type", "光纤通信缆"),
    }[fault]
    candidates[:] = [c for c in candidates if c["canonical_key"] != key]
    if fault == "omit":
        candidates[:] = [c for c in candidates if c["canonical_key"] != "water_depth"]
    if fault == "noise":
        data.setdefault("unresolved", []).append("0.95")
    if wrong is not None:
        raw = "1.2千米" if key == "water_depth" else wrong
        candidates.append(dict(raw_key=key, canonical_key=key, raw_value=raw,
                               normalized_value=wrong, confidence=1.0))
        if fault == "duplicate":
            candidates.append(dict(candidates[-1], normalized_value=1200))
    return data


def instrument(client):
    """Intercept the parsed extraction, leaving raw model output and parsing intact."""
    original = client.extract_json

    @wraps(original)
    def extract(self, *args, **kwargs):
        before = getattr(g, "real_calls", 0) if has_request_context() else 0
        result = original(self, *args, **kwargs)
        if has_request_context() and (fault := request.headers.get("X-Field-Test")):
            if getattr(g, "real_calls", 0) > before:
                updated = inject(result, fault)
                if updated is not None:
                    g.field_injected = fault
                    return updated
                g.field_skipped = "invalid_candidate_structure"
        return result

    client.extract_json = extract
