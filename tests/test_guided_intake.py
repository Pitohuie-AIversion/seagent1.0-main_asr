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


def test_field_guidance_follows_draft_and_recovers(kb):
    dm = manager(kb)
    dm.process("创建采油树控制面板插入，机号待定")

    def slots(manager):
        return {s["key"]: s for s in build_frontend_ui_state(manager)["slots"]}

    assert slots(dm)["start_time"]["guidance"]["kind"] == "start"
    before = dm.slot_store.version
    dm.process("稍后填写水深")
    restored = manager(kb)
    restored.load_snapshot(dm.export_snapshot(), resume_draft=True)
    depth = slots(restored)["water_depth"]
    assert depth["status"] == "missing" and depth["guidance"]["deferred"]
    assert restored.slot_store.version == before
    restored.process("把水深改为315米")
    assert slots(restored)["water_depth"]["value"] == 315
    assert "water_depth" not in restored.deferred_guidance
    restored.phase = "done"
    assert not any("guidance" in s for s in slots(restored).values())


def test_help_and_legacy_draft(kb):
    dm = manager(kb)
    dm.process("创建采油树控制面板插入，机号待定")
    before = dm.slot_store.version
    assert "实际水深" in dm.process("水深指什么？")
    assert dm.slot_store.version == before
    legacy = dm.export_snapshot()
    legacy.pop("deferred_guidance", None)
    dm.process("稍后填写水深")
    dm.load_snapshot(legacy, resume_draft=True)
    assert not dm.deferred_guidance
    dm.process("稍后填写水深")
    assert dm.deferred_guidance
    dm.reset()
    assert not dm.deferred_guidance
