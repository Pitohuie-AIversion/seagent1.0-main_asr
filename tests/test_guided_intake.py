"""Business baseline shared by intake prompts and worksheet interactions."""
import pytest

from src.knowledge_retriever import KnowledgeBase
from src.turn_decisions import compatible_units
from src.ui_state_builder import build_frontend_ui_state
from tests.test_trial_intent_decisions import manager


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


@pytest.mark.parametrize("request_text,task,minimum", [
    ("创建采油树控制面板插入，水深300米，机号待定", "tree_valve_operation", 1),
    ("创建管缆巡检，水深300米，机号待定", "pipeline_inspection", 2),
])
def test_collection_baseline(kb, request_text, task, minimum):
    dm = manager(kb)
    assert not dm.task_state.get("task_type_key")
    reply = dm.process(request_text)
    ui = build_frontend_ui_state(dm)
    assert dm.task_state["task_type_key"] == task and "300" in reply
    slots = {slot["key"]: slot for slot in ui["slots"]}
    assert slots["water_depth"]["value"] == 300
    assert slots["start_time"]["status"] == "missing"
    assert not dm.task_state.get("equipment_unit_id")
    options = compatible_units(kb, task, dm.task_state)
    if minimum == 1:
        assert options == ["WROV-250-001"]
    else:
        assert len(options) >= minimum
    version = ui["slot_version"]
    assert dm.last_turn_result
    menu = dm.process("请推荐一台机器人")
    assert all(code in menu for code in options)
    assert build_frontend_ui_state(dm)["slot_version"] == version
    assert not dm.final_result and not dm.turn_control_request


def test_prompt_and_time_help(kb):
    dm = manager(kb)
    reply = dm.process("创建采油树控制面板插入，水深300米，机号待定")
    assert "准备什么时候开始，预计做多久" in reply
    version = dm.slot_store.version
    assert "开始时间和结束时间" in dm.process("作业时段指什么？")
    assert "油田" in dm.process("先不定时间")
    assert "开始时间" in dm.process("还差什么？")
    assert dm.slot_store.version == version
