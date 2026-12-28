"""Corrupt only the working copy after normalization, then reload and retry."""
import json
from unittest.mock import patch

import pytest

from regression.seagent1.device_consistency_cases import corrupt, load_cases
from src import decision_trace
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import extraction_result, slot_candidate
from tests.test_trial_intent_decisions import manager


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


@pytest.mark.parametrize("case", load_cases(), ids=lambda c: c["id"])
def test_consistency(case, kb):
    dm = manager(kb)
    messages = [*case["setup"], case["text"]]
    if case["fault"]:
        messages.append(case["text"])
    for n, text in enumerate(messages):
        fault = case["fault"] if n == len(case["setup"]) else ""
        if not dm.task_state.get("task_type_key"):
            dm.llm.queue_extraction(extraction_result(slot_candidate("task_type", case["expected"]["task_type"])))
        dm.llm.default_extraction = extraction_result()
        before = dm.slot_store.export_snapshot()
        normalize = dm._normalize_and_validate_in_transaction

        def apply(slots, *args, **kwargs):
            normalize(slots, *args, **kwargs)
            if fault:
                corrupt(slots, fault)

        request_id = f"{case['id']}-{n}"
        with decision_trace.observe(request_id, dm) as trace:
            with patch.object(dm, "_normalize_and_validate_in_transaction", side_effect=apply) as hook:
                reply = dm.process(text, request_id=request_id)
        assert not dm.final_result and not dm.turn_control_request
        assert not any(t in reply for t in ("Traceback", "QA_INTERNAL", "validation_error", "conflicts with active"))
        if fault:
            hook.assert_called_once()
            assert trace["effective"] == "HOLD" and trace["reason"].startswith("device_")
            receipt = dm.last_turn_result
            assert receipt["request_id"] == request_id and receipt["reply"] == reply
            assert receipt["version_before"] == receipt["version_after"]
            assert receipt["outcome"] == "needs_confirmation" and not receipt["committed"]
            assert "未写入" in reply and "已记录" not in reply and "请" in reply, reply
        if fault or (n == len(messages)-1 and case["unchanged"]):
            assert dm.slot_store.export_snapshot() == before, reply
        if n == len(messages)-1:
            for key, expected in case["expected"].items():
                value = dm.task_state.get(key)
                assert (value or [] if key == "payload" else value) == expected, (key, reply)
            for term in case["mentions"]:
                assert term in reply
        if unit := dm.task_state.get("equipment_unit_id"):
            info = kb._resolve_robot_unit_exact(unit)
            assert dm.task_state["equipment_name"] == info["display_name"]
            assert dm.task_state["equipment_family"] == info["robot"]["family_full_name"]
        restored = manager(kb)
        restored.load_snapshot(json.loads(json.dumps(dm.export_snapshot())), resume_draft=True)
        assert restored.task_state == dm.task_state and restored.slot_store.version == dm.slot_store.version
        dm = restored
