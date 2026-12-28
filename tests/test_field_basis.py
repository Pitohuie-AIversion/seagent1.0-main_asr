"""Explanations describe committed facts and survive draft restore."""
from src.knowledge_retriever import KnowledgeBase
from src.ui_state_builder import build_frontend_ui_state
from tests.test_trial_intent_decisions import manager


def test_midnight_basis_and_conflicting_manual_end():
    dm = manager(KnowledgeBase())
    dm.process("创建采油树控制面板插入，机号待定")
    reply = dm.process("开始时间改为2027-01-12T23:00，持续2小时")
    slots = {s["key"]: s for s in build_frontend_ui_state(dm)["slots"]}
    record = slots["end_time"]["basis"]
    assert "2 小时" in reply and "次日 01:00" in reply and record["value"].startswith("2027-01-13T01:00")
    other = manager(dm.kb)
    other.load_snapshot(dm.export_snapshot(), resume_draft=True)
    assert {s["key"]: s for s in build_frontend_ui_state(other)["slots"]}["end_time"]["basis"] == record
    dm.process("结束时间改为2027-01-13T02:00")
    original = dm.task_state.copy()
    reply = dm.process("开始时间改为2027-01-13T00:00")
    assert "确认" in reply and dm.task_state["end_time"] == original["end_time"]
    assert dm.task_state["start_time"] == original["start_time"]


def test_unit_and_area_explanations_follow_the_selected_record():
    dm = manager(KnowledgeBase())
    dm.process("创建管缆巡检，机号待定")
    for unit in ("LROV-150-001", "LROV-150-002"):
        reply = dm.process("指定机器人编号 " + unit)
        assert unit in reply
        for key in ("equipment_class", "equipment_family", "equipment_type"):
            assert dm.field_basis[key]["inputs"] == {"equipment_unit_id": unit}
            assert dm.field_basis[key]["value"] == dm.task_state[key]
    dm = manager(dm.kb)
    dm.process("创建采油树控制面板插入任务。")
    dm.process("油田改为流花11-1油田。")
    record = dm.field_basis["oilfield_coordinates"]
    assert record["kind"] == "catalog_point"
    dm.process("实际坐标改为(20.812,115.732)")
    site = dm.field_basis["oilfield_coordinates"]
    assert site["kind"] == "site_point" and site["previous"] == record["value"]
    dm.process("油田改为陵水17-2气田。")
    changed = dm.field_basis["oilfield_coordinates"]
    assert changed["inputs"] == {"oilfield_name": "陵水17-2气田"} and changed["previous"] == site["value"]
    snapshot = dm.export_snapshot()
    del snapshot["field_basis"]
    other = manager(dm.kb)
    other.load_snapshot(snapshot, resume_draft=True)
    assert not other.field_basis


def test_task_only_robot_hierarchy_explains_committed_choices_and_restores():
    from tests.interaction_plan_support import extraction_result, slot_candidate

    task = "采油树控制面板插入"
    dm = manager(KnowledgeBase(), results=[extraction_result(slot_candidate("task_type", task))])
    reply = dm.process("我想创建一个采油树项目")
    ui = {s["key"]: s for s in build_frontend_ui_state(dm)["slots"]}
    for key in ("equipment_class", "equipment_family", "equipment_type"):
        basis = ui[key]["basis"]
        assert basis["kind"] == "unique_robot_option"
        assert basis["inputs"]["task_type_key"] == "tree_valve_operation"
        assert basis["value"] == dm.task_state[key]
        assert dm.task_state[key] in basis["zh"] and basis["zh"] in reply
    assert "采油树操作能力" in reply and "具体机号还需你选择" in reply
    assert not ui["equipment_class"]["required"]
    assert not dm.task_state.get("equipment_unit_id")
    saved = dm.field_basis.copy()
    other = manager(dm.kb)
    other.load_snapshot(dm.export_snapshot(), resume_draft=True)
    assert other.field_basis == saved
    reply = other.process("水深改为500米")
    assert saved["equipment_type"]["zh"] not in reply and other.field_basis == saved
    other.process("指定机器人编号 WROV-250-001")
    assert other.field_basis["equipment_type"]["kind"] == "unit_directory"


def test_multiple_families_only_explain_the_unique_class():
    dm = manager(KnowledgeBase())
    reply = dm.process("创建管缆埋设任务")
    assert "equipment_class" in dm.field_basis
    assert dm.task_state["equipment_class"] in reply
    for key in ("equipment_family", "equipment_type", "equipment_unit_id"):
        assert not dm.task_state.get(key) and key not in dm.field_basis
