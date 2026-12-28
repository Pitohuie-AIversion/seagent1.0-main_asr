"""Frozen expectations for edits to drafts with and without a selected unit."""
from pathlib import Path
import json

LEVELS = ("equipment_class", "equipment_family", "equipment_type", "equipment_unit_id")


DATA = Path(__file__).with_suffix(".jsonl")


def load_cases():
    return [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]


def restore_history(dm, case):
    """Remove the newer pending marker and retain zero to three catalog ancestors."""
    snapshot = json.loads(json.dumps(dm.export_snapshot()))
    version = dm.slot_store.version
    for key in (*LEVELS[case["historical"]:], "equipment_name"):
        snapshot["slot_store"]["slots"].pop(key, None)
        snapshot["task_state"].pop(key, None)
    dm.load_snapshot(snapshot, resume_draft=True)
    assert dm.slot_store.version == version
    assert sum(bool(dm.task_state.get(k)) for k in LEVELS) == case["historical"]
    assert not dm.task_state.get("equipment_name")
    assert dm.task_state["water_depth"] == case["start"]


def check_state(case, state, mode, setup=False):
    expected = case["expected"]
    if setup:
        expected = dict(expected, water_depth=case["start"], equipment_unit_id=case["initial_unit"],
                        equipment_name=expected["equipment_name"] if case["initial_unit"] else None)
    assert mode == ("normal" if setup else case["mode"]), mode
    for key, value in expected.items():
        assert state.get(key) == value, (key, state.get(key), value)
    assert not state.get("payload")
