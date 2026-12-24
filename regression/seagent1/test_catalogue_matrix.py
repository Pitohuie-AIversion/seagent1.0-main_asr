"""Cross-product tests use the configured fleet as the oracle, not the query implementation."""
from pathlib import Path

import pytest
import yaml

from src.knowledge_retriever import KnowledgeBase
from src.knowledge_query_service import catalogue_answer, read_turn
from src.query_context import Scope
from tests.test_trial_intent_decisions import manager


ROOT = Path(__file__).resolve().parents[2]
FLEET = yaml.safe_load((ROOT / "config/robot_fleet.yaml").read_text(encoding="utf-8"))
VARIANTS = FLEET["model_variants"]
FIELDS = yaml.safe_load((ROOT / "config/oilfield.yaml").read_text(encoding="utf-8"))["oil_fields"]


def examples():
    for item in VARIANTS.values():
        family = FLEET["robot_families"][item["family_id"]]
        for alias in (item["full_name"], family["full_name"], item["aliases"][0]):
            yield alias, item
    for unit in FLEET["fleet_units"]:
        for alias in (unit["unit_id"], unit["aliases"][-1]):
            yield alias, VARIANTS[unit["variant_id"]]


DEVICES = list(examples())
PHASES = ("collecting", "confirming", "blocked_soft", "blocked_hard", "done", "rejected")


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


@pytest.mark.parametrize("alias,robot", DEVICES)
@pytest.mark.parametrize("form,property_name", [
    ("{}是什么？", "identity"), ("介绍一下{}", "identity"), ("请问，{}属于哪个系列？", "identity"),
    ("{}是做什么的？", "identity"), ("{}的最大作业水深是多少？", "max_depth_m"),
    ("{}最深能潜多深", "max_depth_m"), ("{}的尺寸是多少？", "dimensions"),
    ("{}的功率是多少？", "power_hp"), ("{}有多重？", "weight_in_air_kg"),
    ("{}能带哪些工具？", "payload"), ("{}有哪些载荷", "payload"), ("{}的固有载荷是什么？", "payload"),
])
def test_project_facts(kb, alias, robot, form, property_name):
    message = form.format(alias)
    turn = read_turn(kb, message, selected="OBSROV-75-001", task_key="pipeline_inspection")
    assert turn and not turn.edit and len(turn.queries) == 1
    query, = turn.queries
    assert query.scope == Scope.CATALOG
    result = catalogue_answer(kb, query)
    assert robot["full_name"] in result
    if property_name == "payload":
        for field in ("onboard_payloads", "supported_payloads"):
            values = robot["hard_params"].get(field) or {}
            for group in values.values():
                for value in group or []:
                    assert value in result
    elif property_name != "identity":
        value = robot["hard_params"].get(property_name)
        if value not in (None, "", "不适用"):
            assert str(value) in result
        else:
            assert "未记录" in result


@pytest.mark.parametrize("name,field", [(name, f) for f in FIELDS for name in (f["name"], f["aliases"][1], f["id"])])
@pytest.mark.parametrize("form", ["{}在哪里？", "{}的经纬度是多少？", "{}水深多少米？", "介绍一下{}", "{}的坐标"])
def test_location_catalogue(kb, name, field, form):
    query, = read_turn(kb, form.format(name), task_key="pipeline_inspection").queries
    reply = catalogue_answer(kb, query)
    assert field["name"] in reply
    assert all(str(v) in reply for v in field["lat_range"] + field["lon_range"])


@pytest.mark.parametrize("alias,robot", DEVICES)
@pytest.mark.parametrize("phase", PHASES)
def test_same_identity_despite_phase(kb, alias, robot, phase):
    dm = manager(kb)
    dm.phase = phase
    dm.task_state.update(task_type_key="pipeline_inspection", equipment_unit_id="OBSROV-75-001")
    before = dm.export_snapshot()
    answer = dm.process(f"请问{alias}是什么机器人？")
    after = dm.export_snapshot()
    assert robot["full_name"] in answer
    assert not dm.llm.extract_calls and not dm.turn_control_request
    for key in ("slot_store", "phase", "mode", "task_state", "control_state", "last_control_request"):
        assert before[key] == after[key]


@pytest.mark.parametrize("alias,robot", DEVICES)
@pytest.mark.parametrize("follow", ["它属于哪个系列？", "它有哪些载荷？", "这台机器人能潜多深？"])
def test_pronoun_after_another_device(kb, alias, robot, follow):
    dm = manager(kb)
    dm.process("凤凰座是什么")
    dm.process("介绍一下" + alias)
    result = dm.process(follow)
    assert robot["full_name"] in result and not dm.llm.extract_calls


@pytest.mark.parametrize("alias,robot", DEVICES)
@pytest.mark.parametrize("form", ["把机器人换成{}", "选用{}", "如果用{}，可以吗？", "不要选{}",
                                  "如果水深改为320米，{}是什么？", "水深改为350米，先别改，{}是什么？"])
def test_no_read_grammar_consumes_a_task_instruction(kb, alias, robot, form):
    assert read_turn(kb, form.format(alias)) is None
