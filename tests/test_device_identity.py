import json

import pytest

from regression.seagent1.device_faults import corrupt_fields
from regression.seagent1.device_identity_cases import check_state, load_cases, restore_history
from src.knowledge_retriever import KnowledgeBase
from src.ui_state_builder import build_frontend_ui_state
from tests.interaction_plan_support import extraction_result, slot_candidate
from tests.test_trial_intent_decisions import manager


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


@pytest.mark.parametrize("case", load_cases(), ids=lambda case: case["id"])
def test_identity(kb, case):
    dm = manager(kb)
    task = extraction_result(slot_candidate("task_type", case["expected"]["task_type"]))
    dm.llm.queue_extraction(corrupt_fields(task, case["fault"]) if case["fault"] else task)
    if case["setup"]:
        dm.process(case["setup"])
        if case["historical"]:
            restore_history(dm, case)
    before = dm.slot_store.export_snapshot()
    reply = dm.process(case["text"], request_id=case["id"])
    assert not dm.final_result and not dm.turn_control_request
    assert case["hint"] in reply and "最终校验" not in reply, reply
    if case["unchanged"]:
        assert dm.slot_store.export_snapshot() == before, reply
    check_state(case, dm.task_state)
    restored = manager(kb)
    restored.load_snapshot(json.loads(json.dumps(dm.export_snapshot())), resume_draft=True)
    if case["historical"]:
        slots = {s["key"]: s for s in build_frontend_ui_state(restored)["slots"]}
        for key, value in (("equipment_type", case["expected"]["equipment_type"]),
                           ("equipment_family", case["expected"]["equipment_type"].rsplit(" ", 1)[0])):
            assert slots[key]["display_value"] == value
            assert slots[key]["value"] == dm.task_state[key]
    assert restored.task_state == dm.task_state and restored.slot_store.version == dm.slot_store.version
