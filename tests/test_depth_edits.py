"""Exercise the real draft transaction with a missing or misleading model answer."""
import json
from collections import Counter

import pytest

from regression.seagent1.depth_edit_cases import DATA, SETUP, generate, proposals
from src import decision_trace
from src.knowledge_retriever import KnowledgeBase
from src.ui_state_builder import build_frontend_ui_state
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_trial_intent_decisions import manager


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


@pytest.fixture(scope="module")
def draft(kb):
    dm = manager(kb, results=[extraction_result(slot_candidate("task_type", "管缆巡检"))])
    dm.process(SETUP)
    assert dm.task_state["water_depth"] == 300 and dm.task_state["equipment_unit_id"] == "OBSROV-75-001"
    return json.dumps(dm.export_snapshot())


def restored(kb, snapshot):
    dm = manager(kb)
    dm.load_snapshot(json.loads(snapshot), resume_draft=True)
    return dm


def test_sample_integrity():
    rows = list(map(json.loads, DATA.read_text(encoding="utf-8").splitlines()))
    assert rows == generate()
    assert len({(c["text"], c["fault"]) for c in rows}) == len(rows) == 240
    assert list(Counter(c["category"] for c in rows).values()) == [30, 40, 50, 30, 30, 40, 20]


@pytest.mark.parametrize("case", generate(), ids=lambda c: c["id"])
def test_depth_edit(case, kb, draft):
    dm = restored(kb, draft)
    if case["before"] != 300:
        dm.process(f"水深改成{case['before']}米")
        dm = restored(kb, json.dumps(dm.export_snapshot()))
    assert dm.task_state["water_depth"] == case["before"]
    prior = dict(dm.task_state)
    version = dm.slot_store.version
    expect_change = case["expected"] != case["before"]
    if case["fault"]:
        candidates = proposals(case)
    elif not expect_change:
        # Even a confident WRITE prediction cannot authorize a forbidden edit.
        candidates = [slot_candidate("water_depth", 341, raw_value="341米")]
    else:
        candidates = []
        dm.llm.default_plan = make_plan(("WRITE", "READ", "CLARIFY")[int(case["id"][2:]) % 3])
    dm.llm.default_extraction = extraction_result(*candidates)
    with decision_trace.observe(case["id"], dm) as trace:
        reply = dm.process(case["text"], request_id=case["id"])
    assert dm.task_state == dict(prior, water_depth=case["expected"]), reply
    assert not dm.final_result and not dm.turn_control_request
    receipt = dm.last_turn_result or {}
    if expect_change:
        assert receipt["committed"] == {"water_depth": case["expected"]}, reply
        assert receipt["request_id"] == case["id"] and dm.slot_store.version == version + 1
        assert "water_depth" in trace["verified"]
    else:
        assert not receipt.get("committed") and "已记录" not in reply, reply
    if case["review"]:
        assert receipt["field_review"] == ["water_depth"] and "重新确认" in reply
    other = restored(kb, json.dumps(dm.export_snapshot()))
    assert other.task_state == dm.task_state and other.slot_store.version == dm.slot_store.version
    if case["review"]:
        assert not build_frontend_ui_state(other)["actions"]["can_publish"]
    if case["follow"]:
        answer = other.process(f"水深改为{case['follow']}米")
        assert other.task_state == dict(prior, water_depth=case["follow"]), answer
        assert not other.last_turn_result.get("field_review")


@pytest.mark.parametrize("suffix", ["先别动", "暂时别改", "暂时不动", "先不要更新", "等我确认", "仅供参考", "可以吗？"])
def test_followup_pause_overrides_extracted_correction(kb, draft, suffix):
    dm = restored(kb, draft)
    dm.llm.default_extraction = extraction_result(slot_candidate("water_depth", 320, raw_value="320米"))
    before = dm.slot_store.version
    reply = dm.process("水深300米说错了，改成320米，" + suffix)
    assert dm.task_state["water_depth"] == 300 and dm.slot_store.version == before, reply
    assert "已记录" not in reply


@pytest.mark.parametrize("text", [
    "水深我刚才报错了，管线长度500米", "水深未确定，间距500米", "水深未填写，航程500米",
    "水深我报错了，管线长度500米，改为320米", "管线长度500米，水深暂不修改",
])
def test_no_depth_from_other_length(kb, draft, text):
    dm = restored(kb, draft)
    dm.llm.default_extraction = extraction_result(slot_candidate("water_depth", 500, raw_value="500米"))
    reply = dm.process(text)
    assert dm.task_state["water_depth"] == 300 and "已记录" not in reply


@pytest.mark.parametrize("text,value,reason", [
    ("水深我说错了，改为320米", None, "omitted"),
    ("水深我说错了，改为320米", 300, "echo"),
    ("水深我说错了，改为320米", 320, "matched"),
    ("水深我说错了，改为320米，管线长度500米", 500, "disagreement"),
])
def test_private_diagnostics_explain_decision(kb, draft, text, value, reason):
    dm = restored(kb, draft)
    if value is not None:
        dm.llm.default_extraction = extraction_result(slot_candidate("water_depth", value, raw_value=f"{value}米"))
    with decision_trace.observe("edit", dm) as trace:
        reply = dm.process(text, request_id="edit")
    assert trace["depth_evidence"] == reason and reason not in reply
    assert text not in json.dumps(trace, ensure_ascii=False)
