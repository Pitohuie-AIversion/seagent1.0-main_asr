"""End-to-end draft state checks with controlled planner and extraction results."""
from collections import Counter

import pytest

from regression.seagent1.depth_decision_cases import browser_cases, generate, proposals
from src.knowledge_retriever import KnowledgeBase
from src.ui_state_builder import build_frontend_ui_state
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_trial_intent_decisions import manager, restored


@pytest.fixture(scope="module")
def drafts():
    kb = KnowledgeBase()
    result = {}
    for value in (None, 260):
        dm = manager(kb, results=[extraction_result(slot_candidate("task_type", "管缆巡检"))])
        dm.process("创建管缆巡检" + ("，水深260米" if value else ""))
        assert dm.task_state.get("water_depth") == value
        result[value] = dm
    return result


def test_matrix():
    rows = generate()
    assert len(list(browser_cases())) == len({r["id"] for r in rows}) == 180
    assert len({(r["text"], r["before"], r["route"], r["fault"], r["then"]) for r in rows}) == 180
    assert list(Counter(r["category"] for r in rows).values()) == [40, 30, 30, 30, 30, 20]


@pytest.mark.parametrize("case", generate(), ids=lambda c: c["id"])
def test_depth_decision(drafts, case):
    dm = restored(drafts[case["before"]])
    before = dict(dm.task_state)
    version = dm.slot_store.version
    route = case["route"]
    if route in {"partial", "second"}:
        dm.llm.default_plan = dict(make_plan("WRITE"), request_scope="mixed",
                                   write_segments=[1 if route == "partial" else 2])
    elif route:
        dm.llm.default_plan = make_plan(route.upper())
    change = case["expected"] != case["before"]
    value = case["expected"] if change else 300
    candidates = proposals(case) if case["fault"] else [slot_candidate("water_depth", value, raw_value=f"{value}米")]
    dm.llm.default_extraction = extraction_result(*candidates)
    reply = dm.process(case["text"], request_id=case["id"])
    receipt = dm.last_turn_result or {}
    assert dm.task_state == dict(before, water_depth=case["expected"]), reply
    assert not dm.final_result and not dm.turn_control_request
    if change:
        assert receipt["committed"] == {"water_depth": value} and receipt["request_id"] == case["id"]
        assert dm.slot_store.version == version + 1 and str(value) in reply
    else:
        assert not receipt.get("committed") and "已记录" not in reply, reply
    other = restored(dm)
    assert other.task_state == dm.task_state and other.slot_store.version == dm.slot_store.version
    if case["review"]:
        assert receipt["field_review"] == ["water_depth"] and "重新确认" in reply
        assert not build_frontend_ui_state(other)["actions"]["can_publish"]
    if case["then"]:
        answer = other.process(f"水深改为{case['then']}米")
        assert other.task_state == dict(before, water_depth=case["then"]), answer
        assert not other.last_turn_result.get("field_review")


@pytest.mark.parametrize("text", [
    "水深别太大，三百米吧", "深度别太大，300米吧", "水深的话，三百米就行",
])
def test_oral_without_model_corroboration_cannot_change_depth(drafts, text):
    dm = restored(drafts[260])
    reply = dm.process(text)
    assert dm.task_state["water_depth"] == 260 and "已记录" not in reply
    assert "重新确认" in reply and not build_frontend_ui_state(dm)["actions"]["can_publish"]


@pytest.mark.parametrize("text", [
    "深度别太大，管缆长300米", "深度的话。改成300米", "水深，离底高度100米，300米吧",
    "别把深度改成300米", "别把水深改成500米。改成300米", "水深改成300米左右",
    "水深300米，400米", "深度别太大，300米吧，先别改",
])
def test_partial_plan_cannot_authorize_an_unbound_measurement(drafts, text):
    dm = restored(drafts[260])
    dm.llm.default_plan = dict(make_plan("WRITE"), request_scope="mixed", write_segments=[1])
    dm.llm.default_extraction = extraction_result(slot_candidate("water_depth", 300, raw_value="300米"))
    reply = dm.process(text)
    assert dm.task_state["water_depth"] == 260 and "已记录" not in reply
