"""A planner can propose an operation, but cannot discard an explicit draft edit."""
import copy

import pytest

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_verified_draft import model

PIPE = "管缆巡检"
TREE = "采油树控制面板插入"
CABLE = "海底油气管道"
UNIT = "OBSROV-75-001"
TOOL = "多波束声呐系统"
PAIR = "设置起始点(17.6,111)，结束点(17.7,111.1)"
POINTS = {"start_point": {"lat": 17.6, "lon": 111}, "end_point": {"lat": 17.7, "lon": 111.1}}


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def existing(kb, task=PIPE, extra=""):
    llm = model(extraction_result(slot_candidate("task_type", task)))
    dm = DialogueManager(llm, kb)
    dm.process("创建" + task + "，水深300米" + extra)
    assert dm.task_state["task_type"] == task
    return dm


def inject(dm, plan, *fields):
    dm.llm.default_plan = plan
    dm.llm.default_extraction = extraction_result(*(slot_candidate(k, v) for k, v in fields))


PLANS = [
    make_plan("READ"), make_plan("CLARIFY"), make_plan("CONTROL", emergency_action="stop"),
    dict(make_plan("READ"), request_scope="reported"), dict(make_plan("WRITE"), request_scope="off_topic"),
    dict(make_plan("WRITE"), request_scope="mixed", write_segments=[1]),
    {"operation": "invalid"}, None,
]


@pytest.mark.parametrize("plan", PLANS, ids=["read", "clarify", "control", "reported", "offtopic", "partial", "invalid", "empty"])
@pytest.mark.parametrize("task,text,want", [
    (PIPE, "水深210米", {"water_depth": 210}),
    (PIPE, "管缆类型为海底油气管道", {"cable_type": CABLE}),
    (PIPE, "管道类型：电力电缆", {"cable_type": "电力电缆"}),
    (TREE, "井口编号为B07", {"wellhead_id": "B07"}),
    (PIPE, "水深改为320米，管缆类型电力电缆", {"water_depth": 320, "cable_type": "电力电缆"}),
    (TREE, "井口编号B08；水深1.2千米", {"wellhead_id": "B08", "water_depth": 1200}),
    (PIPE, PAIR, POINTS),
    (PIPE, "管缆类型为海底油气管道，" + PAIR, dict(POINTS, cable_type=CABLE)),
    (PIPE, "具体机器人编号为" + UNIT, {"equipment_unit_id": UNIT}),
    (PIPE, "设备编号" + UNIT + "，携带工具为" + TOOL, {"equipment_unit_id": UNIT, "payload": [TOOL]}),
    (PIPE, "开始时间2030-10-10T10:00:00，结束时间2030-10-10T12:00:00",
     {"start_time": "2030-10-10T10:00:00", "end_time": "2030-10-10T12:00:00"}),
])
def test_clear_draft_instruction_outweighs_wrong_plan(kb, plan, task, text, want):
    dm = existing(kb, task)
    inject(dm, plan)
    version = dm.slot_store.version
    reply = dm.process(text, request_id="params")
    assert {k: dm.task_state.get(k) for k in want} == want, reply
    assert dm.slot_store.version == version + 1
    assert dm.last_turn_result["request_id"] == "params"
    assert dm.last_turn_result["reply"] == reply
    assert dm.mode == "normal" and dm.phase == "collecting"


@pytest.mark.parametrize("pause", ["先别改", "暂缓修改", "等我确认再改", "先不要保存", "可以吗？"])
@pytest.mark.parametrize("text", ["管缆类型改为电力电缆", "水深改为200米", PAIR, "设备编号" + UNIT,
                                   "开始时间2030-10-10T10:00:00", "携带工具为" + TOOL])
def test_qualifier_cannot_be_discarded_by_wrong_projection(kb, text, pause):
    dm = existing(kb, extra="，设备编号LROV-150-001")
    before = copy.deepcopy(dm.task_state), dm.slot_store.version
    inject(dm, dict(make_plan("WRITE"), request_scope="mixed", write_segments=[1]),
           ("cable_type", "电力电缆"), ("water_depth", 200))
    reply = dm.process(text + "，" + pause)
    assert (dm.task_state, dm.slot_store.version) == before, reply
    assert "已记录" not in reply


@pytest.mark.parametrize("text", ["管缆类型为电力电缆", "水深210米", "井口编号B07", PAIR, "设备编号" + UNIT])
def test_parameters_do_not_authorize_a_new_task(kb, text):
    dm = DialogueManager(model(), kb)
    inject(dm, make_plan("READ"))
    dm.process(text)
    assert not dm.task_state.get("task_type_key")


def test_planner_override_does_not_bypass_value_conflict(kb):
    dm = existing(kb)
    inject(dm, make_plan("READ"), ("cable_type", "电力电缆"))
    dm.process("管缆类型为海底油气管道")
    assert not dm.task_state.get("cable_type")
    assert "cable_type" not in dm.last_turn_result["committed"]
    assert "管缆类型" in dm.last_turn_result["reply"]


@pytest.mark.parametrize("phrase", ["管缆类型为海底油气管道", "井口编号B07", "水深210米"])
def test_quoted_or_hypothetical_parameters_are_not_commands(kb, phrase):
    dm = existing(kb, TREE if "井口" in phrase else PIPE)
    before = dm.task_state.copy(), dm.slot_store.version
    inject(dm, make_plan("WRITE"))
    for text in ("如果" + phrase + "可以吗？", "同事说“" + phrase + "”", "举例：" + phrase):
        dm.process(text)
        assert (dm.task_state, dm.slot_store.version) == before


@pytest.mark.parametrize("text", ["请把井口编号改为B07", "修改井口编号为B07", "请将井口设为B07"])
def test_request_prefix_is_not_an_oilfield_name(kb, text):
    dm = existing(kb, TREE)
    inject(dm, make_plan("READ"))
    dm.process(text)
    assert dm.task_state.get("wellhead_id") == "B07"


@pytest.mark.parametrize("text", [
    "水深210米", "管缆类型为电力电缆", "具体机器人编号为OBSROV-75-001",
    "携带工具为多波束声呐系统", "开始时间2030-10-10T10:00:00", PAIR,
])
def test_parameter_turn_cannot_invent_another_task_or_side_effect(kb, text):
    dm = existing(kb, extra="，设备编号LROV-150-001")
    inject(dm, make_plan("WRITE"), ("task_type", TREE), ("task_type_key", "xmas_tree_insertion"),
           ("equipment_unit_id", "LROV-150-002"))
    dm.process(text)
    assert dm.task_state["task_type"] == PIPE and dm.mode == "normal"
    if "机器人编号" not in text:
        assert dm.task_state["equipment_unit_id"] == "LROV-150-001"
    else:
        assert dm.task_state["equipment_unit_id"] == UNIT
    if "工具" in text:
        assert dm.task_state["payload"] == [TOOL]


@pytest.mark.parametrize("phase", ["confirming", "blocked_hard", "blocked_soft"])
def test_active_draft_allows_explicit_correction(kb, phase):
    dm = existing(kb)
    dm.phase = phase
    inject(dm, make_plan("READ"))
    dm.process("管缆类型为电力电缆")
    assert dm.task_state.get("cable_type") == "电力电缆"


@pytest.mark.parametrize("text", ["管缆类型为电力电缆", "水深改为220米，管缆类型为电力电缆"])
def test_complete_assignment_survives_route_timeout(kb, text):
    dm = existing(kb)
    def fail(*args, **kwargs):
        raise TimeoutError("private router error")
    dm.llm.classify_interaction = fail
    reply = dm.process(text)
    assert "private router" not in reply
    assert dm.task_state.get("cable_type") == "电力电缆"


@pytest.mark.parametrize("text", ["设备型号为轻型工作级深海机器人 150HP", "机器人型号：轻型工作级深海机器人 150HP"])
def test_model_selection_does_not_select_unit_or_switch_task(kb, text):
    dm = existing(kb)
    inject(dm, make_plan("WRITE"), ("task_type", TREE), ("equipment_unit_id", "LROV-150-002"))
    dm.process(text)
    assert dm.task_state.get("equipment_type") == "轻型工作级深海机器人 150HP"
    assert dm.task_state["task_type"] == PIPE
    assert not dm.task_state.get("equipment_unit_id")


@pytest.mark.parametrize("suffix", ["先不提交", "不要执行", "设备稍后再选"])
def test_independent_hold_does_not_cancel_requested_edit(kb, suffix):
    dm = existing(kb)
    inject(dm, make_plan("READ"))
    dm.process("管缆类型改为电力电缆，" + suffix)
    assert dm.task_state.get("cable_type") == "电力电缆"
    assert dm.phase == "collecting"
