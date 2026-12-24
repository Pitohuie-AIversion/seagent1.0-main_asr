"""Business outcomes across Excel rows. Compare the dialogue with catalogue source data."""
from copy import deepcopy
from pathlib import Path
import re

import pytest
import yaml

from src.business_queries import standalone_read_answer
from src.device_authorization import menu_choice, menu
from src.knowledge_retriever import KnowledgeBase
from src.prompts import PUBLIC_IDENTITY_REPLY
from src.publication_review import draft_version
from src.ui_state_builder import build_frontend_ui_state as ui
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_trial_intent_decisions import manager, restored

CONFIG = Path(__file__).resolve().parents[2] / "config"
FLEET = yaml.safe_load((CONFIG / "robot_fleet.yaml").read_text())
FAMILIES = FLEET["robot_families"]
MODELS = FLEET["model_variants"]
UNITS = {unit["unit_id"]: MODELS[unit["variant_id"]] for unit in FLEET["fleet_units"]}
AREAS = yaml.safe_load((CONFIG / "oilfield.yaml").read_text())["oil_fields"]
JOBS = {"管缆巡检": "inspection", "管缆埋设": "cable_burial",
        "采油树控制面板插入": "tree_operation", "采油树控制面板拔出": "tree_operation"}


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


@pytest.fixture(scope="module")
def drafts(kb):
    tasks = {}
    for name in JOBS:
        dm = manager(kb)
        dm.process(f"创建{name}任务，水深300米。")
        assert dm.task_state["task_type"] == name
        tasks[name] = dm
    return tasks


def snapshot(dm):
    return deepcopy((dm.task_state, dm.slot_store.export_snapshot(), dm.phase, draft_version(dm)))


def slot(dm, key):
    return next(row for row in ui(dm)["slots"] if row["key"] == key)


def compatible(name, model):
    return JOBS[name] in FAMILIES[model["family_id"]]["capabilities"]


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("cls", FLEET["robot_classes"])
def test_x01_class_zero_one_many(drafts, job, cls):
    dm = restored(drafts[job])
    label = FLEET["robot_classes"][cls]["full_name"]
    families = [f["full_name"] for f in FAMILIES.values()
                if f["robot_class"] == cls and JOBS[job] in f["capabilities"]]
    before = deepcopy(dm.task_state)
    reply = dm.process("使用" + label)
    if not families:
        assert "不能使用" in reply and "改选" in reply and label in reply
        assert dm.task_state == before
    elif len(families) == 1:
        assert dm.task_state["equipment_family"] == families[0]
    else:
        assert all(x in reply for x in families) and not dm.task_state.get("equipment_family")
    assert not restored(dm).task_state.get("equipment_unit_id")


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("unit", UNITS)
def test_x01_x03_x18_every_unit_with_each_task(drafts, job, unit):
    dm = restored(drafts[job])
    before = deepcopy(dm.task_state)
    model = UNITS[unit]
    reply = dm.process("指定机器人编号" + unit)
    if not compatible(job, model):
        assert "不匹配" in reply and "改选" in reply and dm.task_state == before
        return
    dm = restored(dm)
    assert dm.task_state["equipment_unit_id"] == unit
    assert dm.task_state["equipment_type"] == model["full_name"]
    assert dm.task_state["equipment_family"] == FAMILIES[model["family_id"]]["full_name"]
    card = slot(dm, "payload")
    for group, items in model["hard_params"]["onboard_payloads"].items():
        assert set(card["onboard_payload_groups"].get(group) or []) == set(items or [])
    allowed = {x for items in model["hard_params"]["supported_payloads"].values() for x in items or []}
    assert set(card["allowed_values"]) == allowed
    assert not card["value"]


@pytest.mark.parametrize("job", JOBS)
def test_x12_recommendations_are_exact_and_do_not_select(drafts, job):
    dm = restored(drafts[job])
    before = snapshot(dm)
    reply = dm.process("请推荐一台合适的机器人。")
    expected = {unit for unit, model in UNITS.items() if compatible(job, model)}
    listed = re.findall(r"^\d+\. (\S+)$", reply, re.M)
    assert set(listed) == expected and len(listed) == len(expected), reply
    assert snapshot(dm) == before


@pytest.mark.parametrize("text,rows,options,expected", [
    ("第一台", ["A", "B"], ["B", "A"], "A"), ("第二台", ["A", "B"], ["B"], "B"),
    ("第一台", ["A", "B"], ["B"], None), ("第三台", ["A", "B"], ["A", "B"], None),
    ("第一台", [], ["A"], None), ("第一台", ["A"], [], None),
])
def test_x12_only_visible_and_still_eligible_ordinals(text, rows, options, expected):
    previous = menu(rows) if rows else "凤凰座的最大作业水深为 3000 米。"
    assert menu_choice(text, previous, options)[0] == expected
    assert menu_choice(text, previous + "\n1. A", options)[0] is None


@pytest.fixture(scope="module")
def equipped(drafts):
    dm = restored(drafts["管缆巡检"])
    dm.process("指定机器人编号OBSROV-75-001")
    dm.process("添加多波束声呐系统")
    assert dm.task_state["payload"] == ["多波束声呐系统"]
    return dm


@pytest.mark.parametrize("text,expected", [
    ("添加多波束声呐系统", "未变化"), ("去掉侧扫声呐系统", "失败"),
    ("把多波束声呐系统换成不明设备", "失败"), ("添加激光标尺和不存在的探头", "失败"),
    ("去掉前视声呐系统", "固有"), ("添加前视声呐系统", "固有"),
])
def test_x02_x18_rejected_or_repeated_changes_preserve_saved_loadout(equipped, text, expected):
    dm = restored(equipped)
    before = snapshot(dm)
    reply = dm.process(text)
    assert expected in reply and snapshot(dm) == before, reply
    assert slot(restored(dm), "payload")["value"] == ["多波束声呐系统"]


def test_x02_x09_x18_add_replace_remove_last_and_restore(equipped):
    dm = restored(equipped)
    for message, items in [
        ("添加激光标尺", ["多波束声呐系统", "激光标尺"]),
        ("把多波束声呐系统换成侧扫声呐系统", ["侧扫声呐系统", "激光标尺"]),
        ("去掉侧扫声呐系统", ["激光标尺"]), ("去掉激光标尺", []),
    ]:
        reply = dm.process(message)
        dm = restored(dm)
        assert sorted(dm.task_state.get("payload") or []) == sorted(items)
        assert sorted(slot(dm, "payload")["value"] or []) == sorted(items)
        if items:
            assert all(x in reply for x in items)
        else:
            assert "当前携带工具：无" in reply
        assert "前视声呐系统" in slot(dm, "payload")["onboard_payload_groups"]["Acoustic_sensor"]


@pytest.mark.parametrize("query", ["凤凰座是什么", "它最大能潜多深？", "你具备什么能力？"])
def test_x20_read_detour_and_refresh_keep_open_selector(equipped, query):
    dm = restored(equipped)
    dm.process("修改携带工具")
    before = snapshot(dm)
    if query.startswith("它"):
        dm.process("凤凰座是什么")
    dm.process(query)
    assert snapshot(dm) == before
    dm = restored(dm)
    assert slot(dm, "payload")["selection_requested"]
    dm.process("确认选择携带工具：多波束声呐系统、激光标尺")
    assert set(slot(dm, "payload")["value"]) == {"多波束声呐系统", "激光标尺"}
    assert not slot(restored(dm), "payload")["selection_requested"]


@pytest.mark.parametrize("route", ["READ", "CLARIFY", "WRITE"])
@pytest.mark.parametrize("message", ["你有哪些功能？", "你好，请问你能帮我做什么？", "你是谁", "系统都支持什么功能", "您可以做什么呢？"])
def test_x06_x16_identity_and_capability_are_read_only(kb, equipped, route, message):
    for dm in (manager(kb), restored(equipped)):
        before = snapshot(dm)
        dm.llm.default_plan = make_plan(route)
        assert dm.process(message) == PUBLIC_IDENTITY_REPLY
        assert snapshot(dm) == before and not dm.turn_control_request
        assert not dm.llm.chat_calls and not dm.llm.extract_calls and len(dm.llm.classify_calls) <= 1
    assert standalone_read_answer(kb, message + "水深改为400米") is None


@pytest.mark.parametrize("text", ["请帮我订酒店", "帮我创建水下摄影任务", "安排一项海底采矿作业", "给我新建海洋测绘任务。"])
@pytest.mark.parametrize("route", ["READ", "WRITE"])
def test_x17_outside_templates_cannot_use_a_model_proposed_task(kb, equipped, text, route):
    for dm in (manager(kb), restored(equipped)):
        before = snapshot(dm)
        dm.llm.default_plan = make_plan(route)
        dm.llm.default_extraction = extraction_result(slot_candidate("task_type", "管缆埋设"))
        reply = dm.process(text)
        assert "水下" in reply and "请描述" in reply and snapshot(dm) == before, reply
        assert not dm.turn_control_request and not dm.final_result


@pytest.mark.parametrize("text,meters", [
    ("水深三百五十米", 350), ("水深改为0.35公里", 350), ("水深改成 350 m", 350),
    ("不要把水深改到500米", 300), ("如果把水深改到500米呢？", 300), ("领导说水深改成500米", 300),
])
def test_x09_x19_depth_source_receipt_and_sidebar(drafts, text, meters):
    dm = restored(drafts["管缆巡检"])
    reply = dm.process(text)
    assert dm.task_state["water_depth"] == meters
    assert slot(restored(dm), "water_depth")["value"] == meters
    assert ("已记录" in reply) == (meters != 300)
    if meters != 300:
        assert str(meters) in reply and dm.last_turn_result["committed"]["water_depth"] == meters


@pytest.mark.parametrize("area", AREAS, ids=lambda area: area["id"])
def test_x03_x14_all_field_centres_and_aliases(drafts, area):
    dm = restored(drafts["采油树控制面板拔出"])
    for alias in set(area["aliases"] + [area["name"]]):
        match = dm.oilfield_linker.explicit_area(f"油田名称为{alias}。")
        assert match == {"oilfield_name": area["name"]}, alias
    dm.process("油田名称为" + area["name"] + "。")
    state = restored(dm).task_state
    assert state["oilfield_name"] == area["name"] and state["oilfield_entity_id"] == area["id"]
    for axis in ("lat", "lon"):
        assert state["oilfield_coordinates"][axis] == pytest.approx(sum(area[axis + "_range"]) / 2)


def test_x14_custom_then_alias_replaces_coordinates_not_depth(drafts):
    dm = restored(drafts["采油树控制面板插入"])
    dm.process("海域改为试验海域，油田经纬度为(17.89,111.45)。")
    dm = restored(dm)
    assert dm.task_state["oilfield_coordinates"] == {"lat": 17.89, "lon": 111.45}
    dm.process("油田名称为LH11-1。")
    assert dm.task_state["oilfield_coordinates"] == {"lat": 20.815, "lon": 115.735}
    assert dm.task_state["oilfield_entity_id"] == "liuhua_11_1"
    assert dm.task_state["water_depth"] == 300


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("model", MODELS.values(), ids=MODELS.keys())
def test_x01_family_and_model_never_imply_a_unit(drafts, job, model):
    family = FAMILIES[model["family_id"]]["full_name"]
    for label in (family, model["full_name"]):
        dm = restored(drafts[job])
        before = deepcopy(dm.task_state)
        reply = dm.process("使用" + label)
        if compatible(job, model):
            assert dm.task_state.get("equipment_family") == family, reply
            assert dm.task_state.get("equipment_type") == model["full_name"], reply
        else:
            assert dm.task_state == before and "已记录" not in reply, reply
            assert "改选" in reply or "不支持" in reply or "不匹配" in reply, reply
        assert not dm.task_state.get("equipment_unit_id")


def test_x12_x20_query_does_not_reactivate_menu_or_closed_card(equipped):
    dm = restored(equipped)
    dm.process("修改携带工具")
    dm.process("水深改成350米")
    dm.process("凤凰座是什么")
    assert not slot(dm, "payload")["selection_requested"]
    before = snapshot(dm)
    reply = dm.process("第一台")
    assert "明确指定" in reply and snapshot(dm) == before


def test_x17_x19_mixed_non_task_preserves_explicit_supported_request(kb):
    dm = manager(kb)
    reply = dm.process("请帮我订酒店，另外创建管缆巡检任务，水深三百米。")
    assert "支持范围" in reply
    assert dm.task_state.get("task_type") == "管缆巡检" and dm.task_state.get("water_depth") == 300, reply
    assert "酒店" not in str(dm.task_state) and not dm.turn_control_request


@pytest.mark.parametrize("job,family,unit", [
    ("采油树控制面板插入", None, "WROV-250-001"),
    ("采油树控制面板拔出", None, "WROV-250-001"),
    ("管缆巡检", "观察级深海机器人", "OBSROV-75-001"),
    ("管缆巡检", "轻型工作级深海机器人", "LROV-150-002"),
    ("管缆埋设", "特种工作级深海机器人", "SPECIAL-600-001"),
])
def test_x01_x09_x13_no_telemetry_before_explicit_unit(kb, job, family, unit, monkeypatch):
    reads = []
    fetch = kb.get_unit_state_snapshot
    monkeypatch.setattr(kb, "get_unit_state_snapshot", lambda uid: reads.append(uid) or fetch(uid))
    dm = manager(kb)
    dm.process(f"创建{job}任务")
    if family:
        dm.process("使用" + family)
    assert dm.task_state.get("equipment_type") and not dm.task_state.get("equipment_unit_id")
    for message in ("水深改为300米", "确认发布"):
        dm.process(message)
        dm = restored(dm)
        state = ui(dm)
        assert state["constraint_state"]["source"] != "stale_validation_result"
        assert not state["constraint_state"]["state_snapshot"] and not state["actions"]["can_publish"]
    assert not reads
    dm.process("指定机器人编号" + unit)
    assert dm.task_state["equipment_unit_id"] == unit and set(reads) == {unit}
    assert ui(dm)["constraint_state"]["state_snapshot"]["unit_id"] == unit
