"""The model may propose a real device without the user's permission."""
import json

import pytest

from regression.seagent1.device_authorization_cases import load_cases, SECOND, LIGHT
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import extraction_result, slot_candidate
from tests.test_trial_intent_decisions import manager


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def proposal(fault):
    fields = {
        "wrong-id": [("equipment_unit_id", SECOND)],
        "wrong-model": [("equipment_type", LIGHT)],
        "wrong-family": [("equipment_family", "轻型工作级深海机器人")],
        "mixed": [("equipment_type", "观察级深海机器人 75HP"), ("equipment_unit_id", SECOND)],
        "spurious-name": [("equipment_name", "轻型工作级深海机器人150HP-002")],
        "class": [("equipment_class", "AUV")],
        "description": [("rov_description", "天鹰座二号机")],
        "forged": [("equipment_unit_id", SECOND)],
    }
    items = [slot_candidate(key, value) for key, value in fields.get(fault, ())]
    if fault == "forged":
        items[0].update(resolution_method="assistant_recommendation", raw_value="接受推荐")
    return extraction_result(*items)


@pytest.mark.parametrize("case", load_cases(), ids=lambda row: row["id"])
def test_device_authorization(kb, case):
    dm = manager(kb)
    for index, text in enumerate([*case["setup"], case["text"]]):
        final = index == len(case["setup"])
        if not dm.task_state.get("task_type_key"):
            dm.llm.queue_extraction(extraction_result(slot_candidate("task_type", case["expected"]["task_type"])))
        dm.llm.default_extraction = proposal(case["fault"] if final else "")
        before = dm.task_state.copy(), dm.slot_store.version
        reply = dm.process(text, request_id=f"{case['id']}-{index}")
        assert not any(code in reply for code in ("observation_rov", "work_class_rov", "cable_burial_robot"))
        assert "从工作级ROV改为工作级ROV" not in reply
        assert not dm.final_result and not dm.turn_control_request
        if final:
            if case["unchanged"]:
                assert (dm.task_state, dm.slot_store.version) == before, reply
            for key, value in case["expected"].items():
                actual = dm.task_state.get(key)
                assert (actual or [] if key == "payload" else actual) == value, (key, reply)
            for term in case["mentions"]:
                assert term in reply
            unit = dm.task_state.get("equipment_unit_id")
            if unit:
                info = kb._resolve_robot_unit_exact(unit)
                assert dm.task_state["equipment_name"] == info["display_name"]
                assert dm.task_state["equipment_family"] == info["robot"]["family_full_name"]
            elif not case["expected"]["equipment_type"]:
                assert not dm.task_state.get("equipment_family") and not dm.task_state.get("equipment_name")
        restored = manager(kb)
        restored.load_snapshot(json.loads(json.dumps(dm.export_snapshot())), resume_draft=True)
        assert restored.task_state == dm.task_state and restored.slot_store.version == dm.slot_store.version
        dm = restored
