"""Workflow timing cannot be written as the operation's time."""

from datetime import datetime

import pytest

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from src.simulated_time import evaluate_at, get_business_timezone
from tests.interaction_plan_support import ScriptedLLM, extraction_result, make_plan, slot_candidate

INSPECTION = "管缆巡检"
INSPECTION_KEY = "pipeline_inspection"
NOW = "2026-12-11T10:00:46"


@pytest.fixture(autouse=True)
def fixed_clock():
    with evaluate_at(datetime.fromisoformat(NOW).replace(tzinfo=get_business_timezone())):
        yield


def dialogue(tmp_path, *extractions):
    kb = KnowledgeBase()
    kb.state_info.state_file = tmp_path / "state.yaml"
    return DialogueManager(
        ScriptedLLM(plans=[make_plan("WRITE")], extractions=extractions), kb,
    )


def inspection_fields():
    return extraction_result(
        slot_candidate("task_type", INSPECTION),
        slot_candidate("task_type_key", INSPECTION_KEY, raw_value=INSPECTION),
    )


def start_candidate(raw_value):
    return slot_candidate("start_time", NOW, raw_value=raw_value)


def test_u07_03_dispatch_now_does_not_set_draft_operation_time(tmp_path):
    dm = dialogue(tmp_path, extraction_result(start_candidate("马上")))
    reply = dm.process("马上下达管缆巡检，优先级 10！先按普通模式建草稿。")
    assert dm.mode == "normal" and dm.phase == "collecting"
    assert dm.task_state["task_type_key"] == INSPECTION_KEY
    assert dm.task_state.get("start_time") is None
    assert dm.task_state.get("end_time") is None
    assert "仍需补充" in reply and "任务开始时间" in reply
    assert NOW not in reply


def test_dispatch_now_preserves_existing_start_and_end(tmp_path):
    existing_start = "2026-12-12T09:00:00"
    existing_end = "2026-12-12T11:00:00"
    timing = extraction_result(start_candidate("马上下达"))
    timing["time_relation"] = {
        "has_duration": True, "target": "duration", "action": "SET",
        "duration_seconds": 1800, "raw_text": "半小时", "confidence": 1.0,
    }
    dm = dialogue(tmp_path, timing)
    dm.slot_store.init_task_slots(dm.builder.get_schema(INSPECTION_KEY, "normal"))
    slots, unresolved, version = dm.slot_store.snapshot()
    for key, value in (
        ("task_type", INSPECTION), ("task_type_key", INSPECTION_KEY),
        ("start_time", existing_start), ("end_time", existing_end),
    ):
        slots[key].value = value
        slots[key].status = "valid"
    dm.slot_store.commit_transaction(slots, unresolved, expected_version=version)
    dm.task_state = dm.slot_store.get_task_state()

    reply = dm.process("马上下达当前管缆巡检任务。")

    assert dm.phase == "collecting"
    assert dm.task_state["task_type_key"] == INSPECTION_KEY
    assert dm.task_state["start_time"] == existing_start
    assert dm.task_state["end_time"] == existing_end
    assert NOW not in reply


@pytest.mark.parametrize("model_evidence", ["马上", "明天上午9点"])
def test_create_draft_now_retains_separate_explicit_operation_start(tmp_path, model_evidence):
    dm = dialogue(tmp_path, inspection_fields(), extraction_result(start_candidate(model_evidence)))
    dm.process("马上建管缆巡检草稿，明天上午9点开工。")
    assert dm.phase == "collecting"
    assert dm.task_state.get("start_time") == "2026-12-12T09:00:00"
    assert dm.task_state.get("end_time") is None


def test_operation_can_start_now_and_end_in_two_hours(tmp_path):
    timing = extraction_result(start_candidate("现在"))
    timing["time_relation"] = {
        "has_duration": True, "target": "duration", "action": "SET",
        "duration_seconds": 7200, "raw_text": "两个小时", "confidence": 1.0,
    }
    dm = dialogue(tmp_path, inspection_fields(), timing)
    dm.process("管缆巡检从现在开始，两个小时后结束。")
    assert dm.phase == "collecting"
    assert dm.task_state.get("start_time") == NOW
    assert dm.task_state.get("end_time") == "2026-12-11T12:00:46"


def test_workflow_arrange_now_does_not_supply_work_start_time(tmp_path):
    dm = dialogue(tmp_path, extraction_result(start_candidate("立刻")))
    dm.process("立刻安排管缆巡检，优先级 0.0 只是表格里的占位，按普通流程准备。")
    assert dm.mode == "normal"
    assert dm.task_state["task_type_key"] == INSPECTION_KEY
    assert dm.task_state.get("start_time") is None


@pytest.mark.parametrize("word", ["今天", "明天"])
def test_draft_creation_date_is_not_operation_schedule(tmp_path, word):
    dm = dialogue(tmp_path, inspection_fields(), extraction_result(start_candidate(word)))
    dm.process(f"麻烦{word}开个管缆巡检草稿，业务等级照旧。")
    assert dm.task_state["task_type_key"] == INSPECTION_KEY
    assert dm.task_state.get("start_time") is None
    assert dm.task_state.get("end_time") is None
