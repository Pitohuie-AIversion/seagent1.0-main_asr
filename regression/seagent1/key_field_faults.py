"""Enabled exclusively on the disposable, loopback-only browser test server."""
import json


def inject(value, fault):
    data = json.loads(value)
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
    return json.dumps(data, ensure_ascii=False)
