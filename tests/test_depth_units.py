"""Check field evidence through real transactions and snapshot reloads."""
import json
from collections import Counter

import pytest

from regression.seagent1.depth_unit_cases import DATA, SETUP, generate, proposal
from src.knowledge_retriever import KnowledgeBase
from src.ui_state_builder import build_frontend_ui_state
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_trial_intent_decisions import manager, restored


@pytest.fixture(scope="module")
def draft():
    dm = manager(KnowledgeBase(), results=[extraction_result(slot_candidate("task_type", "管缆巡检"))])
    dm.process(SETUP)
    assert dm.task_state["water_depth"] == 260
    return dm


def test_frozen_depth_units():
    rows = [json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines()]
    assert rows == generate()
    assert len({row["id"] for row in rows}) == len(rows) == 96
    assert len({(c["text"], c["raw"], c["normalized"]) for c in rows}) == 96
    assert list(Counter(c["category"] for c in rows).values()) == [24] * 4


@pytest.mark.parametrize("case", generate(), ids=lambda c: c["id"])
def test_depth_units(draft, case):
    dm = restored(draft)
    if case["id"] == "DU002":
        dm.llm.default_plan = dict(make_plan("WRITE"), request_scope="mixed", write_segments=[1],
                                   read_followup=dict(query_intent="TASK_STATUS", subject_type="task",
                                                      relation="missing_fields", read_segments=[2]))
    elif case["id"] == "DU003":
        # Same misrouted READ as the historical 441 m regression.
        dm.llm.default_plan = dict(make_plan("READ", query_intent="KNOWLEDGE_QA"), read_segments=[2])
    dm.llm.default_extraction = extraction_result(proposal(case))
    before = dict(dm.task_state)
    version = dm.slot_store.version
    reply = dm.process(case["text"], request_id=case["id"])
    assert dm.task_state == dict(before, water_depth=case["expected"]), reply
    receipt = dm.last_turn_result
    assert receipt["request_id"] == case["id"] and not dm.final_result and not dm.turn_control_request
    other = restored(dm)
    assert other.task_state == dm.task_state and other.slot_store.version == dm.slot_store.version
    if case["review"]:
        assert not receipt["committed"] and "已记录" not in reply
        assert receipt["field_review"] == ["water_depth"] and "重新确认" in reply
        assert not build_frontend_ui_state(other)["actions"]["can_publish"]
    else:
        assert receipt["committed"] == {"water_depth": case["expected"]}, reply
        assert dm.slot_store.version == version + 1
        assert str(case["expected"]) in reply and not receipt.get("field_review")


@pytest.mark.parametrize("text,token,metres", [
    ("请把水深改成 0.3 公里。", "0.3 公里", 300),
    ("请只改水深为一千三百米", "一千三百米", 1300),
    ("水深为1000 ft", "1000 ft", 304.8),
])
def test_original_measurement_offsets(text, token, metres):
    from src.depth_measurement import measurements
    span, = measurements(text)
    assert text[span.start:span.end] == span.raw == token
    assert span.metres == metres


@pytest.mark.parametrize("text", ["-300米", "300mm", "300m/s", "300米每秒", "300米/秒", "A300m", "1.2.3米"])
def test_partial_measurement_is_not_a_depth_token(text):
    from src.depth_measurement import measurements
    assert not list(measurements(text))


@pytest.mark.parametrize("extra,excluded,review", [
    (500, {500}, False), (510, {500}, True), (500, set(), True),
])
def test_only_corroborated_background_echo_can_be_removed(extra, excluded, review):
    from src.key_field_evidence import reconcile
    items = [slot_candidate("water_depth", value, raw_value=f"{value} 米") for value in (420, extra)]
    result, blocked, verified = reconcile("请把当前草稿的水深改成420米。", [{"key": "water_depth"}],
                                          items, strict_scope=True, excluded_depths=excluded)
    assert bool(blocked) == review
    assert verified == ({} if review else {"water_depth": 420})
    assert [c["raw_value"] for c in result] == ([] if review else ["420米"])
