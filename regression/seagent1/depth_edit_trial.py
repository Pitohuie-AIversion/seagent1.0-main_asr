"""Depth-edit matrix and post-extraction fault injection for disposable browser runs."""
from functools import wraps
import json
from pathlib import Path

from depth_edit_cases import DATA, SETUP, generate, proposals


def cases():
    samples = list(map(json.loads, DATA.read_text(encoding="utf-8").splitlines()))
    assert samples == generate()

    def step(text, depth, fault="", review=False):
        return dict(text=text, expected={"water_depth": depth}, fault=fault,
                    review=["water_depth"] if review else [])

    for item in samples:
        steps = [step(SETUP, 300)]
        if item["before"] != 300:
            steps.append(step(f"水深改成{item['before']}米", item["before"]))
        fault = item["id"] if item["fault"] else ""
        steps.append(step(item["text"], item["expected"], fault, item["review"]))
        if item["follow"]:
            steps.append(step(f"水深改为{item['follow']}米", item["follow"]))
        yield dict(id=item["id"], category=item["category"], task="管缆巡检", steps=steps)

    fixtures = Path("tests/fixtures/draft_turns.jsonl")
    for row in map(json.loads, fixtures.read_text(encoding="utf-8").splitlines()):
        if row["id"] in {"DT060", "DT075", "DT077"}:
            history = [*row["prior"], row["expected"]]
            steps = [dict(text=text, expected={k: v for k, v in state.items() if k == "water_depth"},
                          task=state.get("task_type"), review=[], fault="")
                     for text, state in zip(row["messages"], history, strict=True)]
            yield dict(id=row["id"], category=row["group"], task="管缆巡检", steps=steps)


def instrument(client, *, units=False, decisions=False):
    from flask import g, has_request_context, request
    original = client.extract_json
    if decisions:
        from depth_decision_cases import generate as decision_rows, proposals as decision_candidates
        faults = {c["id"]: decision_candidates(c) for c in decision_rows() if c["fault"]}
    elif units:
        from depth_unit_cases import generate as unit_rows, proposal
        faults = {c["id"]: [proposal(c)] for c in unit_rows() if c["inject"]}
    else:
        faults = {c["id"]: proposals(c) for c in generate() if c["fault"]}

    @wraps(original)
    def extract(self, messages, *args, **kwargs):
        calls = getattr(g, "real_calls", 0) if has_request_context() else 0
        result = original(self, messages, *args, **kwargs)
        if not has_request_context() or getattr(g, "real_calls", 0) <= calls:
            return result
        if not isinstance(result, dict) or not isinstance(result.get("slot_candidates"), list):
            return result
        if units or decisions:
            g.depth_proposals = [[c.get("raw_value"), c.get("normalized_value")]
                                 for c in result["slot_candidates"]
                                 if isinstance(c, dict) and c.get("canonical_key") == "water_depth"]
        case_id = request.headers.get("X-Field-Test")
        if case_id not in faults:
            return result
        others = [c for c in result["slot_candidates"] if c.get("canonical_key") != "water_depth"]
        g.field_injected = case_id
        return dict(result, slot_candidates=others + faults[case_id])

    client.extract_json = extract
