"""Frozen route examples. Expected points are stored with the selected inputs."""
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")
START, END = "start_point", "end_point"
ROUTES = ("read", "clarify", "reported", "partial", "control")
FIELDS = ("omit", "swap", "shift", "axis", "half", "duplicate", "invalid", "extra")
UNSAFE = ("write-hold", "write-query", "write-invalid")


def point(lat, lon):
    return {"lat": lat, "lon": lon}
