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


@pytest.mark.parametrize("text", [
    "不用 WROV-250-001，水深改为350米。",
    "水深改为350米，不用 WROV-250-001。",
    "不用机器人编号 WROV-250-001；把水深改为0.35千米。",
    "水深改为三百五十米,不要使用 wrov-250-001。",
    "别选 OBSROV-75-001，水深改为350米。",
    "不再用 WROV-250-001，水深改为350米。",
])
@pytest.mark.parametrize("route", ["WRITE", "READ"])
def test_excluding_unit_only_authorizes_the_independent_depth_edit(drafts, text, route):
    dm = restored(drafts[260])
    before, version = dict(dm.task_state), dm.slot_store.version
    dm.llm.default_plan = make_plan(route)
    # Even with a spurious device candidate and an omitted depth, never select the unit.
    dm.llm.default_extraction = extraction_result(slot_candidate("equipment_unit_id", "WROV-250-001"))
    reply = dm.process(text, request_id="exclusive-depth")
    assert dm.task_state == dict(before, water_depth=350), reply
    assert dm.last_turn_result["committed"] == {"water_depth": 350}
    assert dm.last_turn_result["request_id"] == "exclusive-depth"
    assert dm.slot_store.version == version + 1 and "350" in reply
    assert restored(dm).task_state == dm.task_state and not dm.final_result


@pytest.mark.parametrize("text", [
    "不用 WROV-250-001，水深不用改为350米。",
    "水深改为350米，不用 WROV-250-001，先别改。",
    "如果不用 WROV-250-001，水深改为350米。",
    "不用 WROV-250-001，水深改为350米吗？",
    "不用 WROV-250-001，水深改为350米或400米。",
    "不用 WROV-250-001，水深改为350米，水深改为400米。",
    "不用 WROV-250，水深改为350米。",
    "不用 WROV-250-999，水深改为350米。",
    "不用 WROV-250-001，管缆长度350米。",
    "不用 WROV-250-001。",
])
def test_exclusion_is_not_permission_for_an_ambiguous_edit(drafts, text):
    dm = restored(drafts[260])
    before, version = dict(dm.task_state), dm.slot_store.version
    dm.llm.default_extraction = extraction_result(
        slot_candidate("equipment_unit_id", "WROV-250-001"), slot_candidate("water_depth", 350),
    )
    reply = dm.process(text)
    assert dm.task_state == before and dm.slot_store.version == version, reply
    assert "已记录" not in reply and not dm.final_result


def test_exclusion_does_not_bypass_mismatched_depth_evidence(drafts):
    dm = restored(drafts[260])
    before, version = dict(dm.task_state), dm.slot_store.version
    dm.llm.default_extraction = extraction_result(slot_candidate("water_depth", 530, raw_value="530米"))
    reply = dm.process("不用 WROV-250-001，水深改为350米。")
    # The pending review changes the version, but no parameter is committed.
    assert dm.task_state == before and dm.slot_store.version == version + 1, reply
    assert not dm.last_turn_result.get("committed")
    assert not build_frontend_ui_state(restored(dm))["actions"]["can_publish"]
    assert dm.last_turn_result["field_review"] == ["water_depth"]
    assert "已记录" not in reply


def test_unit_exclusion_in_a_question_does_not_create_a_task(drafts):
    dm = manager(drafts[260].kb, plan=make_plan("READ"))
    dm.process("如果不用 WROV-250-001，水深改为350米合适吗？")
    assert not dm.task_state.get("task_type_key") and not dm.task_state.get("equipment_unit_id")
    assert dm.task_state.get("water_depth") is None and not dm.final_result
