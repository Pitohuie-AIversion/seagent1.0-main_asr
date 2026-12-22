"""DT077 and TS-29 at the dialogue boundary, with untrusted model candidates."""
import json

import pytest

from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.run_accumulation_integration_tests import build_tree_task
from tests.test_device_evidence import manager, OBS, OBSTYPE, HEAVY
from tests.test_trial_intent_decisions import manager as new_draft


TREE = "采油树控制面板插入"
WORK = "WROV-250-001"
WORK_TYPE = "通用工作级深海机器人 250HP"


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def seeded(kb, depth=290):
    dm = new_draft(kb)
    dm.process(f"创建管缆巡检，水深 {depth} 米")
    assert dm.task_state["water_depth"] == depth
    return dm


def propose(dm, *values):
    dm.llm.default_extraction = extraction_result(*[
        slot_candidate("water_depth", value, raw_value=raw) for value, raw in values
    ])


@pytest.mark.parametrize("plan", ["WRITE", "READ", "CLARIFY"])
@pytest.mark.parametrize("values", [
    [("290", "290米")], [(260, "260米"), ("290", "290米")],
    [(290.0, "290.0 m"), ("260", "260米")], [(290, 290), (290, 290)],
    [], [("260", "260米")],
])
def test_dt077_only_current_depth_can_be_discarded(kb, values, plan):
    dm = seeded(kb)
    before = dm.slot_store.version
    dm.llm.default_plan = make_plan(plan)
    propose(dm, *values)
    reply = dm.process("把水深改为260米", request_id="dt077")
    turn = dm.last_turn_result
    assert turn["committed"] == {"water_depth": 260}, reply
    assert turn["previous"]["water_depth"] == 290
    assert not turn.get("field_review") and turn["request_id"] == "dt077"
    assert "290" in reply and "260" in reply and "未修改" not in reply
    assert dm.slot_store.version == before + 1
    other = new_draft(kb)
    other.load_snapshot(json.loads(json.dumps(dm.export_snapshot())), resume_draft=True)
    assert other.task_state["water_depth"] == 260 and other.slot_store.version == before + 1
    assert not other.final_result


@pytest.mark.parametrize("depth,text,expected", [
    (310, "请将作业水深调整为285.5米。", 285.5),
    (215, "水深设为320m", 320), (300, "把水深改为0.26千米", 260),
    (400, "修改水深为二百六十米", 260), (250, "水深改为1000英尺", 304.8),
])
def test_other_explicit_depth_values(kb, depth, text, expected):
    dm = seeded(kb, depth)
    propose(dm, (depth, f"{depth}米"))
    reply = dm.process(text)
    assert dm.task_state["water_depth"] == pytest.approx(expected), reply


@pytest.mark.parametrize("value,raw", [
    (420, "420米"), (290, "0.29米"), (290, "290千米"), (290, "260米"),
    (260, "290米"), (True, "290米"), ("bad", "290米"),
])
def test_genuine_disagreement_still_needs_confirmation(kb, value, raw):
    dm = seeded(kb)
    propose(dm, (260, "260米"), (290, "290米"), (value, raw))
    reply = dm.process("把水深改为260米")
    assert dm.task_state["water_depth"] == 290
    assert dm.last_turn_result["field_review"] == ["water_depth"], reply
    assert "water_depth" not in dm.last_turn_result["committed"]
    assert "重新确认" in reply
    propose(dm, (290, "290米"))
    dm.process("水深改为260米")
    assert dm.task_state["water_depth"] == 260 and not dm.last_turn_result.get("field_review")


@pytest.mark.parametrize("text", [
    "把水深改为260米，先别改", "把水深改为260米？", "如果把水深改为260米呢？",
    "水深260米或290米", "水深260米，水深290米", "水深260米至290米",
    "不要把水深改为260米", "把水深改为260米，还是290米", "水深260米，水深0.29千米",
])
def test_model_cannot_choose_between_user_values(kb, text):
    dm = seeded(kb)
    propose(dm, (290, "290米"), (260, "260米"))
    dm.process(text)
    assert dm.task_state["water_depth"] == 290
    assert not dm.final_result


@pytest.mark.parametrize("route", ["READ", "CLARIFY", "WRITE"])
@pytest.mark.parametrize("suggestion", [OBS, WORK, HEAVY])
def test_ts29_blocks_wrong_class_and_explains_correction(kb, route, suggestion):
    dm = manager(kb, TREE, ("equipment_unit_id", suggestion), ("payload", ["液压飞线插拔工具"]), route=route)
    before = dm.task_state.copy(), dm.slot_store.version
    reply = dm.process(build_tree_task(equipment_model=OBSTYPE, unit_id=OBS))
    assert (dm.task_state, dm.slot_store.version) == before
    assert "未登记" not in reply and "不匹配" in reply and "通用工作级" in reply, reply
    assert "观察级" in reply and OBS in reply and WORK not in reply
    assert not dm.final_result and not dm.turn_control_request


@pytest.mark.parametrize("instruction", [
    f"改用{OBS}", f"机器人编号{OBS}", f"设备型号为{OBSTYPE}", "设备型号为观察级深海机器人",
])
def test_wrong_device_does_not_replace_current_device(kb, instruction):
    dm = manager(kb, TREE)
    dm.process(build_tree_task())
    assert dm.task_state["equipment_unit_id"] == WORK
    before = dm.task_state.copy(), dm.slot_store.version
    reply = dm.process(instruction)
    assert (dm.task_state, dm.slot_store.version) == before
    assert "通用工作级" in reply and "不匹配" in reply and "未登记" not in reply, reply


def test_unknown_device_has_a_different_recovery_path(kb):
    dm = manager(kb, TREE)
    reply = dm.process(build_tree_task(unit_id="WROV-250-999"))
    assert "未登记" in reply and "不适用" not in reply and "不匹配" not in reply
    assert not dm.task_state.get("equipment_unit_id") and not dm.task_state.get("payload")
    dm.process(build_tree_task())
    assert dm.task_state["equipment_unit_id"] == WORK
    assert dm.task_state["equipment_type"] == WORK_TYPE
    assert dm.task_state["payload"] == ["液压飞线插拔工具"]
