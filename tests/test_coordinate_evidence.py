"""The sixth TS-14 turn must survive routing, extraction and a later edit."""
import copy
import pytest

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_verified_draft import model, mission

START = {"lat": 17.6, "lon": 111.0}
END = {"lat": 17.7, "lon": 111.1}
OTHER = {"lat": 18.9, "lon": 112.3}
PAIR = "设置起始点(17.60,111.00)，结束点(17.70,111.10)"


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def draft(kb):
    dm = DialogueManager(model(extraction_result(mission())), kb)
    dm.process("创建管缆巡检，水深300米")
    assert dm.task_state["task_type"] == "管缆巡检"
    return dm


def inject(dm, operation, *fields):
    plan = make_plan(operation if operation not in ("partial", "reported") else "WRITE")
    if operation == "partial":
        plan.update(request_scope="mixed", write_segments=[1])
    if operation == "reported":
        plan.update(request_scope="reported")
    dm.llm.default_plan = plan
    dm.llm.default_extraction = extraction_result(*(slot_candidate(k, v) for k, v in fields))


@pytest.mark.parametrize("route", ["READ", "CLARIFY", "partial", "reported", "WRITE"])
@pytest.mark.parametrize("text", [
    PAIR, "终点（17.7，111.1）；起点（17.6，111）", "起点坐标为17.60,111.00，终点坐标为17.70,111.10",
    "请将起始点改为北纬17.60度，东经111度，结束点改为北纬17.70度，东经111.1度",
    "起始点经度111，纬度17.6；结束点经度111.1，纬度17.7",
    "设置起点(17.6,111)\n终点(17.7,111.1)", "起点(17.6,111)，起点(17.60,111)，终点(17.7,111.1)",
])
def test_explicit_route_survives_bad_plan(kb, route, text):
    dm = draft(kb)
    inject(dm, route, ("start_point", END), ("end_point", START))
    version = dm.slot_store.version
    dm.process(text, request_id="points")
    assert dm.task_state["start_point"] == START and dm.task_state["end_point"] == END
    assert dm.task_state["water_depth"] == 300 and dm.slot_store.version == version + 1
    assert dm.last_turn_result["request_id"] == "points"
    assert dm.last_turn_result["committed"]["start_point"] == START
    assert dm.last_turn_result["committed"]["end_point"] == END


@pytest.mark.parametrize("candidates", [
    [], [("start_point", END)], [("end_point", START)], [("start_point", OTHER), ("end_point", OTHER)],
    [("start_point", "unparseable"), ("end_point", {"lat": 222, "lon": 11})],
    [("start_point", START), ("start_point", END)], [("water_depth", 998)],
    [("oilfield_coordinates", OTHER)], [("end_point", {"lat": 111.1, "lon": 17.7})],
])
def test_faulty_candidates_never_win(kb, candidates):
    dm = draft(kb)
    inject(dm, "WRITE", *candidates)
    reply = dm.process(PAIR)
    assert dm.task_state["start_point"] == START and dm.task_state["end_point"] == END
    assert dm.task_state["water_depth"] == 300
    assert "unparseable" not in reply and "未写入" not in reply
    assert "oilfield_coordinates" not in dm.task_state


@pytest.mark.parametrize("text", [
    "只查起始点(17.60,111.00)，结束点(17.70,111.10)", "如果" + PAIR + "会怎样？",
    PAIR + "，先别改", PAIR + "，等我确认再改", "举例：" + PAIR, "同事说“" + PAIR + "”",
    "起点(17.6,111)，终点(91,111)", "起点(17.6,111)，终点(17.7,181)",
    "起点(17.6,111)，终点(17.7,)", "起点(17.6,111)，终点(17.7)",
    "起点(17.6,111)，终点(-91,111)", "起点(17.6,111)，终点(17.7,-181)",
    "起点(17.6,111)，终点(17.7,111.1)，起始点(17.5,111.2)",
    "设置起始点(111.0,17.6)，结束点(17.7,111.1)", "起点(17.6,111)，终点(NaN,110)",
    "起点(17.6,111)，终点(17.7,111,22)", "起点(17.6,111)，终点(17.7,111.1",
    "起点(17.6,111)，终点(17.7,111.1)可以吗", "不要设置起点(17.6,111)，终点(17.7,111.1)",
])
@pytest.mark.parametrize("existing", [True, False])
def test_atomic_or_readonly(kb, text, existing):
    dm = draft(kb)
    if existing:
        dm.process("起点(18.5,112.1)，终点(18.6,112.2)")
    initial = copy.deepcopy(dm.task_state), dm.slot_store.version
    inject(dm, "WRITE", ("start_point", START), ("end_point", END))
    reply = dm.process(text)
    assert initial == (dm.task_state, dm.slot_store.version)
    assert "已记录" not in reply


@pytest.mark.parametrize("route", ["READ", "WRITE", "CLARIFY"])
@pytest.mark.parametrize("key,alias", [("start_point","起点"), ("end_point","终点")])
def test_single_edit_preserves_other_point(kb, route, key, alias):
    dm = draft(kb)
    dm.process(PAIR)
    inject(dm, route, ("start_point", OTHER), ("end_point", OTHER))
    dm.process(f"{alias}改为(18.9,112.3)")
    assert dm.task_state["start_point"] == (OTHER if key == "start_point" else START)
    assert dm.task_state["end_point"] == (OTHER if key == "end_point" else END)


def test_bare_pair_requires_unique_missing_field(kb):
    dm = draft(kb)
    version = dm.slot_store.version
    dm.process("(17.6,111)")
    assert dm.slot_store.version == version and not dm.task_state.get("start_point")
    dm.process("起点(17.6,111)")
    inject(dm, "READ")
    dm.process("(17.7,111.1)")
    assert dm.task_state["start_point"] == START and dm.task_state["end_point"] == END


def test_mixed_task_uses_user_points(kb):
    dm = DialogueManager(model(extraction_result(mission())), kb)
    inject(dm, "WRITE", ("start_point", OTHER), ("end_point", OTHER))
    dm.process("创建管缆巡检，" + PAIR + "，水深300米")
    assert dm.task_state["start_point"] == START and dm.task_state["end_point"] == END
    assert dm.task_state["water_depth"] == 300


@pytest.mark.parametrize("text", [
    "设置起点(17.6,111)，终点(17.7,111.1)，暂时不要保存",
    "设置起点(17.6,111)，终点(17.7,111.1)，稍后再改",
    "上次的记录：设置起点(17.6,111)，终点(17.7,111.1)",
    "设置起点(17.6,111)，终点(17.7,111.1)，水深改为240米，先不要修改",
    "起点(17.6,111)，终点(17.7,111.1)，终点(17.9,112.1)",
    "起点(17.6,111)，终点(17.7,111.1)，起点(18,112)",
    "设置起点(17.6,111)，终点(17.7,111.1)，等领导批准后再修改",
])
def test_contested_literal_does_not_partially_commit(kb, text):
    dm = draft(kb)
    before = dm.task_state.copy(), dm.slot_store.version
    inject(dm, "WRITE", ("start_point", OTHER), ("end_point", OTHER))
    dm.process(text)
    assert (dm.task_state, dm.slot_store.version) == before


@pytest.mark.parametrize("text", ["水深改为260米", "管缆类型为电力电缆", "优先级7", "水深100米，优先级为5"])
def test_unrelated_edit_never_invents_points(kb, text):
    dm = draft(kb)
    inject(dm, "WRITE", ("start_point", OTHER), ("end_point", OTHER))
    dm.process(text)
    assert not dm.task_state.get("start_point") and not dm.task_state.get("end_point")


@pytest.mark.parametrize("text", ["水深300米，优先级7", "管缆位置(17.6,111)", "油田坐标(17.6,111)",
                                  "上次的记录：起点(17.6,111)", "起点(99,111)，终点(17.7,111.1)"])
def test_route_parser_never_promotes_unverified_updates(text):
    from src.coord_parser import parse_coordinate_updates
    assert parse_coordinate_updates(text, {"start_point", "end_point"},
                                    proposed_updates={"start_point": OTHER}) == {}


@pytest.mark.parametrize("lat,lon", [(90,180),(-90,-180),(0,0),(-23.5,111.76),(17.8,-99.6)])
def test_exact_geo_boundaries_and_signs(kb, lat, lon):
    dm = draft(kb)
    inject(dm, "READ")
    dm.process(f"设置起点({lat},{lon})")
    assert dm.task_state["start_point"] == {"lat": lat, "lon": lon}
    assert not dm.task_state.get("end_point")


@pytest.mark.parametrize("text", [
    "起点改为(18.9,112.3)，终点不变",
    "终点保持不变，起点改为(18.9,112.3)",
    "设置起始点(18.9,112.3)，结束点沿用原值",
])
def test_explicit_unchanged_endpoint_is_preserved(kb, text):
    dm = draft(kb)
    dm.process(PAIR)
    inject(dm, "READ", ("end_point", OTHER))
    dm.process(text)
    assert dm.task_state["start_point"] == OTHER and dm.task_state["end_point"] == END


@pytest.mark.parametrize("text", [
    "起点(17.6,111)，终点(17.7,111.1)，起点不变",
    "起点不变，起点(17.6,111)，终点(17.7,111.1)",
    "起点(17.6,111)，终点(17.7,111.1)，起点(91,111)",
])
def test_no_silent_replacement_with_competing_labels(kb, text):
    dm = draft(kb)
    version = dm.slot_store.version
    dm.process(text)
    assert dm.slot_store.version == version


def test_frozen_coordinate_cases():
    import json
    from collections import Counter
    from regression.seagent1.coordinate_cases import DATA, FIELDS, ROUTES, UNSAFE, generate

    cases = list(map(json.loads, DATA.read_text(encoding="utf-8").splitlines()))
    assert cases == generate() and len({r["id"] for r in cases}) == 500
    assert Counter(r["fault"] for r in cases) == {"": 340, **dict.fromkeys(FIELDS + ROUTES + UNSAFE, 10)}


@pytest.mark.parametrize("text", ["起止坐标为(17.6,111)，(17.7,111.1)", "从(17.6,111)到(17.7,111.1)",
                                  "起止点分别是(17.6,111)和(17.7,111.1)"])
def test_ordered_route_pair(kb, text):
    dm = draft(kb)
    inject(dm, "READ")
    dm.process(text)
    assert dm.task_state["start_point"] == START and dm.task_state["end_point"] == END


@pytest.mark.parametrize("text", ["起点待定", "终点稍后再填", "起点和终点还没决定"])
def test_delayed_points_do_not_accept_a_model_guess(kb, text):
    dm = draft(kb)
    inject(dm, "WRITE", ("start_point", START), ("end_point", END))
    before = dm.task_state.copy(), dm.slot_store.version
    dm.process(text)
    assert (dm.task_state, dm.slot_store.version) == before


@pytest.mark.parametrize("route", ["READ", "WRITE", "CLARIFY"])
@pytest.mark.parametrize("prefix,suffix", [("如果", "可以吗？"), ("请问", "合理吗？"), ("", "能否作业？")])
def test_hypothetical_coordinates_never_certify_feasibility(kb, route, prefix, suffix):
    dm = draft(kb)
    inject(dm, route, ("start_point", START), ("end_point", END))
    before = dm.task_state.copy(), dm.slot_store.version
    reply = dm.process(prefix + PAIR + suffix)
    assert (dm.task_state, dm.slot_store.version) == before
    assert "未修改" in reply and "未进行" in reply and "作业" in reply
    assert "完全合规" not in reply and "完全可行" not in reply
    assert dm.conversation_history[-1]["content"] == reply


@pytest.mark.parametrize("question", ["如果起点(91,111)，终点(17,112)可以吗？", "请问终点(17,181)合理吗？"])
def test_invalid_hypothetical_does_not_pass_range_check(kb, question):
    dm = draft(kb)
    inject(dm, "READ")
    before = dm.task_state.copy(), dm.slot_store.version
    reply = dm.process(question)
    assert (dm.task_state, dm.slot_store.version) == before
    assert "未修改" in reply and "核对" in reply and "未进行" in reply
