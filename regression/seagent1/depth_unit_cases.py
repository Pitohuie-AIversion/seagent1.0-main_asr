"""Frozen inputs and independent oracles for single-clause depth measurements."""
import json
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")
SETUP = "创建管缆巡检，水深260米"


def load_cases():
    return [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]


def proposal(case):
    return dict(raw_key="水深", canonical_key="water_depth", raw_value=case["raw"],
                normalized_value=case["normalized"], confidence=1.0)


def browser_cases():
    rows = [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]

    for case in rows:
        yield dict(id=case["id"], category=case["category"], task="管缆巡检", steps=[
            dict(text=SETUP, expected={"water_depth": 260}, fault="", review=[]),
            dict(text=case["text"], expected={"water_depth": case["expected"]},
                 fault=case["id"] if case["inject"] else "", review=["water_depth"] if case["review"] else []),
        ])
