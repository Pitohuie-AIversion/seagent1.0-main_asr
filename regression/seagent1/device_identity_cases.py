"""Frozen, registry-independent expectations for typed device identity."""
from pathlib import Path
import json


# Family ID, variant ID, family alias and physical display name.


DATA = Path(__file__).with_suffix(".jsonl")


def load_cases():
    return [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]


def restore_history(dm, case):
    """Exercise the actual snapshot loader before an unrelated edit."""
    snapshot = json.loads(json.dumps(dm.export_snapshot()))
    version = dm.slot_store.version
    for key, value in case["historical"].items():
        slot = snapshot["slot_store"]["slots"][key]
        assert slot["status"] == "valid"
        slot.update(value=value, raw_value=value)
        snapshot["task_state"][key] = value
    dm.load_snapshot(snapshot, resume_draft=True)
    assert dm.slot_store.version == version
    check_state(case, dm.task_state, before_edit=True)


def check_state(case, state, *, before_edit=False):
    for key, expected in case["expected"].items():
        if before_edit and key == "water_depth":
            assert state.get(key) is None
            continue
        actual = state.get(key)
        if key == "equipment_type" and case["historical"]:
            assert actual in (expected, case["historical"].get(key, expected)), (key, actual, expected)
        else:
            assert (actual or [] if key == "payload" else actual) == expected, (key, actual, expected)
