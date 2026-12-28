"""Deterministic inputs and independently specified SI expectations."""
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")
KEYS = ("water_depth", "wellhead_id", "cable_type")
