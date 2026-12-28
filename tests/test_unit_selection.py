import json

import pytest

from regression.seagent1.device_faults import corrupt_fields
from regression.seagent1.unit_selection_cases import check_state, load_cases, restore_history
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import extraction_result, slot_candidate
from tests.test_trial_intent_decisions import manager


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


@pytest.mark.parametrize("case", load_cases(), ids=lambda c: c["id"])
def test_unit_selection(kb, case):
    dm = manager(kb)
    dm.llm.queue_extraction(extraction_result(slot_candidate("task_type", case["expected"]["task_type"])))
    dm.process(case["setup"])
    check_state(case, dm.task_state, dm.mode, setup=True)
    if case["historical"] is not None:
        restore_history(dm, case)
    if case["fault"]:
        dm.llm.default_extraction = corrupt_fields(extraction_result(), case["fault"])
    before = dm.slot_store.export_snapshot()
    reply = dm.process(case["text"], request_id=case["id"])
    assert "最终校验" not in reply and not dm.final_result and not dm.turn_control_request, reply
    check_state(case, dm.task_state, dm.mode)
    if case["unchanged"]:
        assert dm.slot_store.export_snapshot() == before
    else:
        assert dm.slot_store.version > before["store_version"]
        assert dm.last_turn_result["request_id"] == case["id"]
    copy = manager(kb)
    copy.load_snapshot(json.loads(json.dumps(dm.export_snapshot())), resume_draft=True)
    assert copy.task_state == dm.task_state and copy.mode == dm.mode
    assert copy.slot_store.version == dm.slot_store.version
