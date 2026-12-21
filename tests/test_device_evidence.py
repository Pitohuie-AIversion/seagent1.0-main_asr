"""An exact unit is evidence only inside an authorized task update."""
import pytest

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import make_plan, extraction_result, slot_candidate
from tests.run_accumulation_integration_tests import build_pipeline_task, build_burial_task
from tests.test_verified_draft import model


OBS = "OBSROV-75-001"
LIGHT = "LROV-150-002"
HEAVY = "CRAWLER-1600-001"
OBSTYPE = "观察级深海机器人 75HP"
LIGHTTYPE = "轻型工作级深海机器人 150HP"
HEAVYTYPE = "履带式海底重载作业机器人 1600HP"


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def manager(kb, task="管缆巡检", *candidates, route="WRITE"):
    llm = model(extraction_result(slot_candidate("task_type", task)))
    llm.default_plan = make_plan(route)
    llm.default_extraction = extraction_result(*(slot_candidate(k, v) for k, v in candidates))
    return DialogueManager(llm, kb)


@pytest.mark.parametrize("task,unit,variant,tool", [
    ("管缆巡检", OBS, OBSTYPE, "多波束声呐系统"),
    ("管缆埋设", HEAVY, HEAVYTYPE, "TSS管缆跟踪系统"),
], ids=["TS04", "TS24"])
@pytest.mark.parametrize("verb", ["我想做", "请创建", "帮我做", "计划开展"])
@pytest.mark.parametrize("fault", ["omitted", "wrong-unit", "wrong-model", "read", "clarify"])
def test_task_with_device_and_tool(kb, task, unit, variant, tool, verb, fault):
    text = (build_pipeline_task() if unit == OBS else
            build_burial_task(equipment_model=variant, unit_id=unit))
    candidates = {"wrong-unit": [("equipment_unit_id", LIGHT)],
                  "wrong-model": [("equipment_type", LIGHTTYPE)]}.get(fault, [])
    route = fault.upper() if fault in ("read", "clarify") else "WRITE"
    dm = manager(kb, task, *candidates, route=route)
    dm.process(text.replace("我想做", verb), request_id="device-task")
    assert dm.task_state.get("equipment_unit_id") == unit
    assert dm.task_state["equipment_type"] == variant
    assert dm.task_state["task_type"] == task
    assert dm.task_state["payload"] == [tool]
    assert dm.slot_store.version == 1
    assert dm.last_turn_result["request_id"] == "device-task"


@pytest.mark.parametrize("bad", [
    f"设备型号为{LIGHTTYPE}，具体机器人编号为{OBS}",
    f"设备型号为{OBSTYPE}，设备型号为{LIGHTTYPE}，机器人编号{OBS}",
    f"机器人编号{LIGHT}，同时指定{OBS}",
    f"设备型号为观察级深海机器人 777HP，机器人编号{OBS}",
    "机器人编号OBSROV-75-999，携带工具为多波束声呐系统", "机器人编号CRAWLER-1600-001",
    "设备型号为履带式海底重载作业机器人 1600HP",
])
@pytest.mark.parametrize("existing", [False, True])
def test_invalid_selection_is_atomic(kb, bad, existing):
    dm = manager(kb)
    if existing:
        dm.process(f"创建管缆巡检，机器人编号{LIGHT}，水深300米，携带工具为多波束声呐系统")
        assert dm.task_state["equipment_unit_id"] == LIGHT
    before = dm.task_state.copy(), dm.slot_store.version
    prefix = "" if existing else "我想做管缆巡检，"
    reply = dm.process(prefix + bad + "，水深220米")
    assert (dm.task_state, dm.slot_store.version) == before
    assert "已记录" not in reply


@pytest.mark.parametrize("text", [
    f"只查机器人编号{OBS}的状态", f"机器人编号{OBS}是否可用？",
    f"如果用{OBS}，适合这次作业吗？", f"机器人编号{OBS}，先别改",
    f"举例：机器人编号{OBS}", f"机器人编号{OBS}，等我确认再改",
    f"不要换成{OBS}", f"先别用{OBS}", f"请介绍设备编号{OBS}",
    f"请比较设备编号{OBS}和{LIGHT}", f"上次的记录：机器人编号{OBS}",
])
def test_device_reference_does_not_replace_a_selection(kb, text):
    dm = manager(kb)
    dm.process(f"创建管缆巡检，机器人编号{LIGHT}，水深300米")
    before = dm.task_state.copy(), dm.slot_store.version
    dm.llm.default_extraction = extraction_result(slot_candidate("equipment_unit_id", OBS))
    dm.process(text)
    assert (dm.task_state, dm.slot_store.version) == before


@pytest.mark.parametrize("unit", [OBS, OBS.lower(), LIGHT, "LROV-150-001"])
def test_confirmed_number_beats_unrelated_candidate(kb, unit):
    dm = manager(kb, "管缆巡检", ("equipment_unit_id", "WROV-250-001"))
    dm.process(f"我想做管缆巡检，具体机器人编号为{unit}。")
    assert dm.task_state.get("equipment_unit_id") == unit.upper()


def test_model_only_does_not_invent_one_of_two_units(kb):
    dm = manager(kb, "管缆巡检", ("equipment_unit_id", LIGHT))
    dm.process("我想做管缆巡检，设备型号为" + LIGHTTYPE)
    assert dm.task_state.get("equipment_type") == LIGHTTYPE
    assert not dm.task_state.get("equipment_unit_id")


def test_incompatible_tool_does_not_commit_the_new_unit(kb):
    dm = manager(kb)
    dm.process(f"创建管缆巡检，机器人编号{LIGHT}，携带工具为五自由度机械臂")
    assert dm.task_state.get("equipment_unit_id") == LIGHT
    before = dm.task_state.copy(), dm.slot_store.version
    dm.process(f"机器人编号换为{OBS}，携带工具为五自由度机械臂")
    assert (dm.task_state, dm.slot_store.version) == before


def test_unknown_unit_never_substitutes_a_model_selection(kb):
    dm = manager(kb, "管缆巡检", ("equipment_unit_id", OBS))
    reply = dm.process("创建管缆巡检，设备编号 OBSROV-75-999，不要自动换成其他机器")
    assert dm.task_state.get("task_type") == "管缆巡检"
    assert not dm.task_state.get("equipment_unit_id") and "未登记" in reply
    assert not dm.task_state.get("equipment_type")
    dm.process(f"机器人编号{OBS}")
    assert dm.task_state["equipment_unit_id"] == OBS
    before = dm.task_state.copy(), dm.slot_store.version
    dm.process("机号OBSROV-75-998，水深222米")
    assert (dm.task_state, dm.slot_store.version) == before


@pytest.mark.parametrize("selector", [f"机号 {OBS}", f"型号为{OBSTYPE} 机号{OBS}", f"设备编号{OBS}"])
@pytest.mark.parametrize("route", ["READ", "CLARIFY", "WRITE"])
def test_explicit_task_with_short_device_label(kb, selector, route):
    dm = manager(kb, "管缆巡检", ("equipment_unit_id", LIGHT), route=route)
    dm.process(f"我想做管缆巡检，{selector}")
    assert dm.task_state["equipment_unit_id"] == OBS
    assert dm.task_state["equipment_type"] == OBSTYPE


def test_frozen_device_matrix():
    import json
    from collections import Counter
    from regression.seagent1.device_cases import DATA, FIELDS, ROUTES, generate

    cases = list(map(json.loads, DATA.read_text(encoding="utf-8").splitlines()))
    assert cases == generate()
    assert len({case["id"] for case in cases}) == 360
    assert Counter(case["fault"] for case in cases) == {"": 240, **dict.fromkeys(ROUTES + FIELDS, 10)}


@pytest.mark.parametrize("pause", ["先别改", "等我确认再改", "暂缓修改", "先不改"])
@pytest.mark.parametrize("route", ["READ", "WRITE", "CLARIFY"])
def test_explicit_device_pause_acknowledges_unchanged_draft(kb, pause, route):
    dm = manager(kb)
    dm.process(f"创建管缆巡检，设备编号{LIGHT}，水深300米")
    before = dm.task_state.copy(), dm.slot_store.version
    dm.llm.default_plan = make_plan(route)
    dm.llm.default_extraction = extraction_result(slot_candidate("equipment_unit_id", OBS))
    reply = dm.process(f"机器人编号{OBS}，{pause}。")
    assert (dm.task_state, dm.slot_store.version) == before
    assert "未修改草稿" in reply and "查询" not in reply
    assert dm.conversation_history[-1]["content"] == reply


@pytest.mark.parametrize("key,value", [
    ("equipment_type", LIGHTTYPE), ("equipment_family", "轻型工作级深海机器人"),
    ("equipment_type", OBSTYPE), ("equipment_model", OBSTYPE),
])
def test_superseded_equipment_candidate_cannot_leave_a_warning(kb, key, value):
    dm = manager(kb, "管缆埋设", (key, value))
    reply = dm.process(build_burial_task(equipment_model=HEAVYTYPE, unit_id=HEAVY))
    assert dm.task_state["equipment_unit_id"] == HEAVY
    assert dm.task_state["equipment_type"] == HEAVYTYPE
    assert value not in reply and "无法唯一匹配" not in reply
    assert value not in str(dm.slot_store.snapshot()[1])
    assert dm.last_turn_result["reply"] == reply


def test_device_reconciliation_preserves_unrelated_resolution_issues(kb):
    dm = manager(kb, "管缆埋设", ("equipment_type", OBSTYPE), ("cable_type", "未登记的管缆"))
    reply = dm.process(f"创建管缆埋设，设备编号{HEAVY}，管缆类型为未登记的管缆")
    assert dm.task_state["equipment_unit_id"] == HEAVY
    assert OBSTYPE not in reply
    assert "管缆类型" in reply and "未写入" in reply
