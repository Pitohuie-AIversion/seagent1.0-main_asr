"""Synthetic pending edits. The old value and the proposal must remain distinguishable."""
from pathlib import Path
import json

UNIT = "LROV-150-002"


DATA = Path(__file__).with_suffix(".jsonl")


def load_cases():
    return [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]


def restore_conflict(dm, case):
    snapshot = json.loads(json.dumps(dm.export_snapshot()))
    store = snapshot["slot_store"]
    slot = store["slots"]["payload"]
    assert slot["status"] == "valid" and slot["value"] == case["original"]
    slot.update(status="conflict", candidate_value=case["candidate"], validation_error="候选载荷需要确认")
    snapshot["task_state"].pop("payload", None)
    if case["multi"]:
        store["slots"]["water_depth"].update(status="conflict", candidate_value=800., validation_error="水深待确认")
        snapshot["task_state"].pop("water_depth", None)
    dm.load_snapshot(snapshot, resume_draft=True)
    assert dm.slot_store.version == store["store_version"]


def verify(case, slots, state, reply):
    pending = case["action"] in ("keep", "edit")
    assert state.get("equipment_unit_id") == UNIT
    slot = slots["payload"]
    assert (slot["value"] or []) == case["expected"], slot
    assert slot["candidate_value"] == (case["candidate"] if pending else None)
    assert bool(slot["validation_error"]) == pending
    assert slot["status"] == ("conflict" if pending else "valid" if case["expected"] else "missing")
    assert (state.get("payload") or []) == ([] if pending else case["expected"])
    if case["multi"]:
        depth = slots["water_depth"]
        assert depth["status"] == "conflict" and depth["value"] == 300 and depth["candidate_value"] == 800
    else:
        assert state["water_depth"] == case["depth"]
    if case["action"] in ("cancel", "accept") or case["text"] == "当前有哪些工具？":
        assert all(name in reply for name in case["expected"]), reply
    if case["action"] == "cancel":
        assert "未写入任务状态" in reply and "已记录" not in reply, reply
    assert "QA_INTERNAL" not in reply
