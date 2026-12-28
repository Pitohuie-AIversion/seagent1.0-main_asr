import json

import pytest

from regression.seagent1.device_faults import corrupt_fields
from regression.seagent1.payload_conflict_cases import load_cases, restore_conflict, verify
from src.knowledge_retriever import KnowledgeBase
from src.ui_state_builder import build_frontend_ui_state
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_trial_intent_decisions import manager


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


@pytest.mark.parametrize("case", load_cases(), ids=lambda c: c["id"])
def test_conflict(kb, case):
    dm = manager(kb)
    dm.llm.queue_extraction(extraction_result(slot_candidate("task_type", "管缆巡检")))
    dm.process(case["setup"])
    restore_conflict(dm, case)
    before = dm.slot_store.export_snapshot()
    if case["fault"] in ("read", "clarify"):
        dm.llm.queue_plan(make_plan(case["fault"].upper()))
    elif case["fault"]:
        dm.llm.default_extraction = corrupt_fields(extraction_result(), case["fault"])
    reply = dm.process(case["text"], request_id=case["id"])
    assert not dm.final_result and not dm.turn_control_request
    verify(case, dm.slot_store.export_snapshot()["slots"], dm.task_state, reply)
    if case["action"] == "keep":
        assert dm.slot_store.export_snapshot() == before
    else:
        assert dm.slot_store.version == before["store_version"] + 1
        receipt = dm.last_turn_result
        assert receipt["request_id"] == case["id"] and receipt["reply"] == reply
        if case["action"] == "cancel":
            assert receipt["unchanged"]["payload"] == case["original"] and "payload" not in receipt["committed"]
        if case["action"] == "accept":
            assert receipt["committed"]["payload"] == case["candidate"]
            assert receipt["previous"]["payload"] == case["original"]
    copy = manager(kb)
    copy.load_snapshot(json.loads(json.dumps(dm.export_snapshot())), resume_draft=True)
    verify(case, copy.slot_store.export_snapshot()["slots"], copy.task_state, reply)
    assert dm.slot_store.version == copy.slot_store.version


def test_pending_blocks_publish_even_if_phase_is_confirming(kb):
    dm = manager(kb)
    case = load_cases()[0]
    dm.process(case["setup"])
    restore_conflict(dm, case)
    dm.phase = "confirming"
    actions = build_frontend_ui_state(dm)["actions"]
    assert not actions["can_publish"] and not actions["can_confirm"]
    before = dm.slot_store.export_snapshot()
    assert "工具" in dm.process("确认发布")
    assert dm.slot_store.export_snapshot() == before and not dm.final_result


@pytest.mark.parametrize("text", [
    "请先不要确认载荷变更", "先别取消这次工具修改", "能否取消携带工具的修改？",
    "先不确认本次载荷变更", "取消载荷修改了吗？", "确认这个修改",
    "如果确认工具修改会怎样？", "请再确认一下是否取消载荷修改",
])
def test_no_authorization_from_negations_and_questions(kb, text):
    dm = manager(kb)
    case = load_cases()[0]
    dm.process(case["setup"])
    restore_conflict(dm, case)
    before = dm.slot_store.export_snapshot()
    dm.process(text)
    assert dm.slot_store.export_snapshot() == before


@pytest.mark.parametrize("message", ["取消载荷修改", "确认工具修改", "清空携带工具", "水深改为330米"])
def test_wrong_final_list_rolls_back_and_allows_retry(kb, message, monkeypatch):
    dm = manager(kb)
    case = load_cases()[0]
    dm.process(case["setup"])
    restore_conflict(dm, case)
    before = dm.slot_store.export_snapshot()
    normalize = dm._normalize_and_validate_in_transaction

    def tamper(slots, *args, **kwargs):
        normalize(slots, *args, **kwargs)
        slots["payload"].value = ["侧扫声呐系统"]

    with monkeypatch.context() as mp:
        mp.setattr(dm, "_normalize_and_validate_in_transaction", tamper)
        reply = dm.process(message, request_id="fault")
    assert "本轮未写入" in reply and "原携带工具：多波束声呐系统" in reply
    assert dm.slot_store.export_snapshot() == before
    assert "最终校验" not in dm.process(message, request_id="retry")
    assert dm.slot_store.version == before["store_version"] + 1


def test_unresolved_proposal_is_not_silently_accepted_by_a_device_change(kb):
    dm = manager(kb)
    case = load_cases()[0]
    dm.process(case["setup"])
    restore_conflict(dm, case)
    before = dm.slot_store.export_snapshot()
    dm.process("改用天鹰座一号机")
    assert dm.slot_store.export_snapshot() == before
