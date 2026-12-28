"""Frozen draft edits. Expected metres are specified independently of the parser."""
import json
import re
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")
SETUP = "建一条管缆巡检草稿，水深300米，机器人编号OBSROV-75-001，携带多波束声呐系统。"


def load_cases():
    return [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]


def proposals(case):
    """Only used by tests, after the real extractor call when running in Chromium."""
    fault = case["fault"]
    if not fault:
        return []
    n = int(re.search(r"改成 (\d+) 米", case["text"])[1])
    correct = (f"{n} 米", n)
    prior = ("300米", 300)
    wrong = ("350米", 350)
    pairs = {"omit": [], "bare": [(str(n), n)], "string": [(f"{n} 米", str(n))],
             "echo": [prior], "echo_and_correct": [prior, correct], "wrong": [wrong],
             "duplicate": [correct, wrong], "length": [("500米", 500)]}[fault]
    return [dict(raw_key="水深", canonical_key="water_depth", raw_value=raw,
                 normalized_value=value, confidence=1.0) for raw, value in pairs]
