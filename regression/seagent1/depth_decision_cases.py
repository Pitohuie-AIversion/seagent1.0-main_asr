"""Independent expectations for depth attribution, projection and conflict recovery."""
import json
from pathlib import Path

DATA = Path(__file__).with_suffix(".jsonl")


def load_cases():
    return [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]


def proposals(row):
    m = row["then"] or row["expected"]
    good, prior, wrong = (f"{m} 米", m), ("260米", 260), ("510米", 510)
    variants = {
        "omit": [], "echo": [prior], "echo_correct": [prior, good], "string": [(f"{m}米", str(m))],
        "bare": [(str(m), m)], "wrong": [wrong], "duplicate": [good, wrong],
        "unit": [(f"{m}英尺", m)], "number": [(f"{m}米", m + 5)], "raw_conflict": [("510米", m)],
    }
    return [dict(canonical_key="water_depth", raw_key="水深", raw_value=raw,
                 normalized_value=value, confidence=1.0) for raw, value in variants[row["fault"]]]


def steps(row):
    def step(text, expected, *, route="", fault="", review=False):
        return dict(text=text, expected={} if expected is None else {"water_depth": expected},
                    route=route, fault=fault, review=["water_depth"] if review else [])

    setup = "创建管缆巡检" + (f"，水深{row['before']}米" if row["before"] else "")
    yield step(setup, row["before"])
    yield step(row["text"], row["expected"], route=row["route"],
               fault=row["id"] if row["fault"] else "", review=row["review"])
    if row["then"]:
        yield step(f"水深改为{row['then']}米", row["then"])


def browser_cases():
    rows = [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]

    for row in rows:
        yield dict(id=row["id"], category=row["category"], task="管缆巡检", steps=list(steps(row)))
