"""Deterministic end-to-end dialogue presentation cases with independent oracles."""
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")
ROUTE = ("flag", "score", "analysis", "object", "claim", "code", "timeout", "malformed")
FIELD = ("bare", "percent", "nested", "prose", "action", "forged", "debug", "mixed")
