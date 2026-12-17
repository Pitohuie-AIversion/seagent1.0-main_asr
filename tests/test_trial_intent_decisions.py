"""Run through the actual dialogue boundary, including misleading planner replies."""
import json

import pytest

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from src.task_request_guard import analyze_task_request
from src.task_urgency import analyze_urgency
from tests.interaction_plan_support import ScriptedLLM, make_plan, empty_extraction, extraction_result, slot_candidate


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def manager(kb, plan=None, results=()):
    llm = ScriptedLLM(default_plan=plan or make_plan("WRITE"), extractions=results,
                      default_extraction=dict(empty_extraction(), time_relation={}))
    return DialogueManager(llm, kb)


def restored(dm):
    other = manager(dm.kb)
    other.load_snapshot(json.loads(json.dumps(dm.export_snapshot())))
    return other


COMPOUND = "帮我在流花油田做个管缆巡检，再帮我去楼下买杯咖啡，另外再安排一个采油树插入到A03井，优先级 7"
HELD = "准备做采油树控制面板插入，机器人先定轻型工作级，具体用一号机还是二号机我还没决定。"


def test_two_jobs_are_not_a_replacement(kb):
    assert analyze_task_request(COMPOUND, kb.get_all_task_type_values()).should_block
    dm = manager(kb)
    answer = dm.process(COMPOUND)
    assert all(t in answer for t in ("咖啡", "管缆巡检", "采油树", "选择"))
    assert not dm.task_state.get("task_type_key")
    assert not dm.turn_control_request


def test_choice_after_restore_cannot_mix_depths(kb):
    dm = manager(kb)
    dm.process("创建管缆巡检，水深220米，另外安排管缆埋设，水深310米")
    assert not dm.task_state.get("task_type_key")
    dm = restored(dm)
    dm.process("第二个")
    assert dm.task_state["task_type_key"] == "pipeline_burial"
    assert dm.task_state["water_depth"] == 310


@pytest.mark.parametrize("message", [
    "紧急！流花油田A03井采油树插入，水深800米，用工作级ROV，船用海洋石油681，工具带齐，开始时间现在，五小时后结束，优先级 0",
    "紧急处理！安排管缆巡检，具体机器人用 OBSROV-75-001，其他参数我稍后补。",
    "Emergency pipeline inspection. Use robot OBSROV-75-001 and tell me what information is still missing.",
    "陵水17-2气田的采油树面板插入要加急安排，先把还缺什么一次列给我。",
    "这单很紧急，先收集采油树控制面板插入任务的资料。",
    "马上下达采油树插入面板任务，优先级 0！",
])
def test_urgent_order_survives_planner_misclassification(kb, message):
    dm = manager(kb, dict(make_plan("READ"), request_scope="off_topic"))
    dm.process(message)
    assert dm.mode == "emergency"
    assert dm.task_state["task_type_key"] == ("tree_valve_operation" if "采油树" in message else "pipeline_inspection")
    assert dm.phase != "done" and not dm.turn_control_request
    if "OBSROV" in message:
        assert dm.task_state["equipment_unit_id"] == "OBSROV-75-001"


def test_hold_beats_projection_and_model_unit(kb):
    plan = dict(make_plan("WRITE"), request_scope="mixed", write_segments=[1, 2])
    task = slot_candidate("task_type", "采油树控制面板插入")
    unit = slot_candidate("equipment_unit_id", "WROV-250-001")
    dm = manager(kb, plan, [extraction_result(task), extraction_result(unit)])
    reply = dm.process(HELD)
    assert dm.task_state["task_type_key"] == "tree_valve_operation"
    assert not dm.task_state.get("equipment_unit_id")
    assert "轻型" in reply and "不" in reply
    dm = restored(dm)
    dm.process("水深改成350米")
    assert not dm.task_state.get("equipment_unit_id")
    dm.process("改用通用工作级，具体机器人用 WROV-250-001")
    assert dm.task_state["equipment_unit_id"] == "WROV-250-001"


@pytest.mark.parametrize("message", [
    "领导说紧急处理！", "如果紧急处理，应该怎么办？", "Emergency pipeline inspection?",
    "紧急停止当前任务", "优先级0是什么意思？", "今天之内得把管缆巡检安排上",
])
def test_questions_reports_and_controls_cannot_expedite(message):
    change = analyze_urgency(message).change
    assert change is None or not change.mode


def test_authorize_unique_unit_after_defer_is_not_an_ordinal(kb):
    dm = manager(kb)
    dm.process("创建采油树控制面板插入，先用通用工作级，机号待定。")
    assert not dm.task_state.get("equipment_unit_id")
    dm = restored(dm)
    dm.process("请帮我选一台合适的机器人")
    assert dm.task_state.get("equipment_unit_id") == "WROV-250-001"
    assert "自动" in dm.conversation_history[-1]["content"]


def test_cannot_pick_first_when_automatic_selection_is_ambiguous(kb):
    dm = manager(kb)
    dm.process("创建管缆巡检，机号待定")
    dm.process("请帮我选一台合适的机器人")
    assert not dm.task_state.get("equipment_unit_id")


def test_mixed_control_is_not_a_new_draft(kb):
    dm = manager(kb)
    dm.process("紧急停止当前任务，同时创建管缆巡检，水深300米")
    assert not dm.turn_control_request and not dm.task_state.get("task_type_key")


def test_choice_does_not_override_a_later_request(kb):
    dm = manager(kb)
    dm.process("创建管缆巡检，水深320米，另外创建管缆埋设，水深410米")
    dm.reset()
    assert "job_choices" not in dm.export_snapshot()


def test_question_does_not_reassign_the_device(kb):
    dm = manager(kb)
    dm.process("创建管缆巡检，机器人用 LROV-150-001")
    assert dm.task_state["equipment_unit_id"] == "LROV-150-001"
    dm.process("只查设备编号 LROV-150-002 最大能下潜多深？")
    assert dm.task_state["equipment_unit_id"] == "LROV-150-001"
