"""A recognized but incompatible robot class needs an actionable explanation."""
from copy import deepcopy

import pytest

from src.knowledge_retriever import KnowledgeBase
from src.publication_review import draft_version
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_trial_intent_decisions import manager, restored


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def inspect_task(kb):
    dm = manager(kb)
    dm.process("创建管缆巡检任务。")
    assert dm.task_state["task_type_key"] == "pipeline_inspection"
    return dm


def check_rejection(dm, message):
    before = deepcopy((dm.task_state, dm.slot_store.export_snapshot(), draft_version(dm), dm.phase))
    reply = dm.process(message)
    assert all(s in reply for s in ("管缆巡检", "工作级ROV", "观察级ROV", "AUV", "轻型工作级深海机器人")), reply
    assert "请说明要修改的参数" not in reply and "已记录" not in reply
    assert before == (dm.task_state, dm.slot_store.export_snapshot(), draft_version(dm), dm.phase)
    assert not dm.turn_control_request and not dm.final_result


def test_screenshot_with_or_without_model_task_extraction(kb):
    for results in ([], [extraction_result(slot_candidate("task_type", "管缆巡检"))]):
        dm = manager(kb, results=results)
        dm.process("创建一个海底管线巡检任务。")
        assert dm.task_state["task_type"] == "管缆巡检"
        check_rejection(dm, "使用工作级ROV")
        dm.process("使用轻型工作级ROV")
        assert dm.task_state["equipment_family"] == "轻型工作级深海机器人"
        assert not dm.task_state.get("equipment_unit_id")


@pytest.mark.parametrize("text", ["使用工作级ROV", "请改用工作级 rov。", "机器人类别为工作级机器人", "工作级"])
@pytest.mark.parametrize("route", ["READ", "WRITE", "CLARIFY"])
def test_disallowed_class_preserves_existing_selection(kb, text, route):
    dm = inspect_task(kb)
    dm.process("指定机器人编号OBSROV-75-001")
    dm = restored(dm)
    dm.llm.default_plan = make_plan(route)
    dm.llm.default_extraction = extraction_result(slot_candidate("equipment_unit_id", "LROV-150-001"))
    check_rejection(dm, text)


def test_class_is_checked_against_the_requested_task(kb):
    dm = manager(kb)
    reply = dm.process("创建管缆巡检，使用工作级ROV。")
    assert "工作级ROV" in reply and "观察级ROV" in reply
    assert dm.task_state["task_type"] == "管缆巡检"
    assert not any(dm.task_state.get(k) for k in ("equipment_family", "equipment_type", "equipment_unit_id"))
    dm = manager(kb)
    dm.process("创建采油树控制面板插入任务。")
    reply = dm.process("使用工作级ROV")
    assert dm.task_state["equipment_family"] == "通用工作级深海机器人", reply


def test_mentions_are_not_selection_attempts(kb):
    dm = inspect_task(kb)
    before = deepcopy(dm.task_state)
    for question in ("工作级ROV是什么？", "不要使用工作级ROV", "如果使用工作级ROV呢？"):
        assert "请改选" not in dm.process(question)
        assert dm.task_state == before
    dm = manager(kb, make_plan("READ"))
    for question in ("不要创建海底管线巡检任务", "如果创建一个海底管线巡检任务，会怎样？"):
        dm.process(question)
        assert not dm.task_state.get("task_type_key")
