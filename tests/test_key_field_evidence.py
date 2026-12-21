"""Replay omissions and corrupted structured outputs at the real WRITE boundary."""
import json
from pathlib import Path

import pytest

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from src.ui_state_builder import build_frontend_ui_state
from tests.interaction_plan_support import extraction_result, slot_candidate
from tests.test_verified_draft import model


@pytest.fixture(scope="module")
def kb():
    return KnowledgeBase()


def create(kb, text, *candidates, task="管缆巡检", diagnostics=()):
    first = extraction_result(slot_candidate("task_type", task))
    fields = extraction_result(*candidates, unresolved=diagnostics)
    dm = DialogueManager(model(first, fields), kb)
    dm.process(f"创建{task}，{text}", request_id="req_fields")
    return dm


TREE = "采油树控制面板插入"


@pytest.mark.parametrize("unit,expected", [
    ("1.2千米", 1200), ("1.2 公里", 1200), ("1.2km", 1200), ("1.2 KM", 1200),
    ("200英尺", 60.96), ("200 ft", 60.96), ("200 feet", 60.96),
    ("300米", 300), ("300 m", 300), ("三百米", 300),
])
def test_empty_model_depth(kb, unit, expected):
    dm = create(kb, "作业水深" + unit)
    assert dm.last_turn_result["committed"]["water_depth"] == pytest.approx(expected)
    assert dm.task_state["water_depth"] == pytest.approx(expected)


@pytest.mark.parametrize("label", ["井口", "井口编号", "井口编号为", "井口编号："])
def test_omitted_well(kb, label):
    dm = create(kb, f"水深1.2千米，{label}B07，具体机器人编号WROV-250-001", task=TREE)
    assert dm.task_state["wellhead_id"] == "B07"
    assert dm.task_state["water_depth"] == 1200


@pytest.mark.parametrize("separator", ["", "为", "是", "：", " ", "设置为"])
def test_catalog_assignment(kb, separator):
    dm = create(kb, "管缆类型" + separator + "海底油气管道，水深323米")
    assert dm.task_state["cable_type"] == "海底油气管道"


@pytest.mark.parametrize("value", [1.2, "1.2", 300, "300", True, float("inf")])
def test_disputed_numeric_types_never_commit(kb, value):
    dm = create(kb, "水深1.2千米，井口编号B07",
                slot_candidate("water_depth", value, raw_value="1.2千米"), task=TREE)
    assert dm.task_state.get("water_depth") is None
    assert dm.task_state["wellhead_id"] == "B07"
    assert "水深" in dm.last_turn_result["reply"]
    assert "water_depth" not in dm.last_turn_result["committed"]


@pytest.mark.parametrize("value", ["1.2千米", "1200米", 1200, "1200", 1200.0])
def test_equivalent_values(kb, value):
    dm = create(kb, "水深1.2千米", slot_candidate("water_depth", value, raw_value="1.2千米"))
    assert dm.task_state["water_depth"] == 1200


@pytest.mark.parametrize("task,key,label,original,bad", [
    (TREE, "wellhead_id", "井口编号", "B07", "B08"),
    ("管缆巡检", "cable_type", "管缆类型", "海底油气管道", "电力电缆"),
])
@pytest.mark.parametrize("forge_raw", [True, False])
def test_wrong_valid_value(kb, task, key, label, original, bad, forge_raw):
    dm = create(kb, label+original, slot_candidate(key, bad, raw_value=bad if forge_raw else original), task=task)
    assert not dm.task_state.get(key)
    assert key not in dm.last_turn_result["committed"]
    assert bad not in dm.last_turn_result["reply"]


@pytest.mark.parametrize("task,key,text,value", [
    (TREE, "wellhead_id", "井口编号B07或B08", "B07"),
    (TREE, "wellhead_id", "井口编号B07，井口编号B08", "B07"),
    ("管缆巡检", "water_depth", "水深1.2千米或900米", 1200),
    ("管缆巡检", "water_depth", "水深300米，水深400米", 300),
    ("管缆巡检", "water_depth", "水深1.2千米，先别改", 1200),
    ("管缆巡检", "cable_type", "管缆类型电力电缆或光纤通信缆", "电力电缆"),
    ("管缆巡检", "cable_type", "不要设置管缆类型为电力电缆", "电力电缆"),
    ("管缆巡检", "cable_type", "管缆类型海底油气管道，管缆类型电力电缆", "电力电缆"),
])
def test_no_ambiguous_or_forbidden_write(kb, task, key, text, value):
    dm = create(kb, text, slot_candidate(key, value), task=task)
    assert not dm.task_state.get(key)


@pytest.mark.parametrize("case", ["T294", "T299"])
def test_time_replay_preserves_cable_even_when_omitted(kb, case):
    from datetime import datetime
    from src.simulated_time import evaluate_at
    path = Path(__file__).parents[1] / "regression/seagent1/time_cases.jsonl"
    row = next(x for x in map(json.loads, path.read_text().splitlines()) if x["id"] == case)
    step = row["steps"][0]
    with evaluate_at(datetime.fromisoformat(row["clock"]+"+08:00")):
        dm = DialogueManager(model(extraction_result(slot_candidate("task_type", "管缆巡检")),
                                   extraction_result(unresolved=["0.95"])), kb)
        reply = dm.process(step["input"])
    assert dm.task_state["cable_type"] == "海底油气管道"
    assert dm.task_state["start_time"].startswith(step["start_time"])
    assert "0.95" not in reply


def test_conflict_survives_restore_and_unrelated_edit_until_verified(kb):
    dm = create(kb, "水深300米")
    restored = DialogueManager(model(extraction_result(slot_candidate("water_depth", 42))), kb)
    restored.load_snapshot(dm.export_snapshot())
    restored.process("把水深改为1.2千米")
    assert restored.task_state["water_depth"] == 300
    assert "water_depth" not in restored.last_turn_result["committed"]
    other = DialogueManager(model(), kb)
    other.load_snapshot(restored.export_snapshot())
    other.process("管缆类型电力电缆")
    assert other.task_state["water_depth"] == 300
    assert not build_frontend_ui_state(other)["actions"]["can_publish"]
    assert other.last_turn_result["field_review"] == ["water_depth"]
    other.process("水深改为1200米")
    assert other.task_state["water_depth"] == 1200
    assert not other.last_turn_result.get("field_review")


@pytest.mark.parametrize("task,key,value", [
    ("管缆巡检", "water_depth", 250), ("管缆巡检", "cable_type", "电力电缆"),
    (TREE, "wellhead_id", "B07"),
])
def test_no_value_in_robot_id_is_permission_to_invent_fields(kb, task, key, value):
    dm = create(kb, "具体机器人编号WROV-250-001", slot_candidate(key, value), task=task)
    assert not dm.task_state.get(key)


@pytest.mark.parametrize("key,text,value", [
    ("water_depth", "水深为300米还是400米", 300),
    ("water_depth", "如果明天作业，水深1.2千米", 1200),
    ("water_depth", "水深300米，先不要改", 300),
    ("water_depth", "水深不超过300米", 300),
    ("cable_type", "管缆类型为电力电缆，先别改", "电力电缆"),
    ("cable_type", "管缆类型不是电力电缆", "电力电缆"),
    ("cable_type", "管缆类型为电力电缆，还是光纤通信缆", "电力电缆"),
])
def test_untrusted_model_cannot_bypass_restrictions(kb, key, text, value):
    dm = create(kb, text, slot_candidate(key, value))
    assert not dm.task_state.get(key)


def test_duplicate_proposals_checked_before_last_value_wins(kb):
    dm = create(kb, "井口编号B07", slot_candidate("wellhead_id", "B08"),
                slot_candidate("wellhead_id", "B07"), task=TREE)
    assert not dm.task_state.get("wellhead_id")
    assert dm.last_turn_result["field_review"] == ["wellhead_id"]


def test_frozen_browser_matrix():
    from regression.seagent1.key_field_cases import DATA, generate
    samples = list(map(json.loads, DATA.read_text(encoding="utf-8").splitlines()))
    assert samples == generate()
    assert len(samples) == len({s["id"] for s in samples}) == 420
    assert len({tuple(t["text"] for t in s["steps"]) for s in samples}) == len(samples)
    assert sum(bool(t["fault"]) for s in samples for t in s["steps"]) == 40


@pytest.mark.parametrize("key,text,bad,field_type", [
    ("wellhead_id", "井口编号D04", "Z99", "raw"),
    ("cable_type", "管缆类型海底油气管道", "电力电缆", "string"),
])
def test_forged_raw_value_not_treated_as_omission_under_strict_scope(key, text, bad, field_type):
    from src.extractor import ParameterExtractor
    ex = ParameterExtractor(model(extraction_result(slot_candidate(key, bad))))
    field = dict(key=key, type=field_type)
    if key == "cable_type":
        field["allowed_values"] = ["海底油气管道", "电力电缆"]
    output = ex.extract_updates(text, {}, "tree_valve_operation" if key == "wellhead_id" else "pipeline_inspection",
                                required=[field], restrict_to_message=True)
    assert output["field_review"] == [key]
    assert not output["slot_candidates"]


@pytest.mark.parametrize("text", ["管道长度300米", "起点距离300米", "行进距离1.2千米", "距海底100米"])
def test_distance_is_not_depth_even_if_model_claims_it(kb, text):
    dm = create(kb, text, slot_candidate("water_depth", 300, raw_value="300米"))
    assert not dm.task_state.get("water_depth")


def test_genuine_publish_guard_on_otherwise_complete_draft(tmp_path):
    from datetime import datetime
    from src.simulated_time import evaluate_at
    from tests.test_slot_consistency import seed_complete_valid_pipeline_task
    store = KnowledgeBase()
    llm = model(extraction_result(slot_candidate("water_depth", "1.2", raw_value="1.2千米")))
    with evaluate_at(datetime.fromisoformat("2026-12-17T19:34:30+08:00")):
        dm = DialogueManager(llm, store)
        seed_complete_valid_pipeline_task(dm, store)
        previous = dm.slot_store.get_task_state()["water_depth"]
        dm.process("水深改为1.2千米")
        assert dm.task_state["water_depth"] == previous
        assert dm.last_turn_result["field_review"] == ["water_depth"]
        other = DialogueManager(model(), store)
        other.load_snapshot(dm.export_snapshot())
        other.refresh_external_state_constraints()
        assert not build_frontend_ui_state(other)["actions"]["can_publish"]
        other.process("确认发布")
        assert not other.final_result
        other.process("水深改为310米")
        assert other.task_state["water_depth"] == 310
        assert not other.last_turn_result.get("field_review")
        assert other.phase == "confirming"


@pytest.mark.parametrize("text", ["水深还没想好", "水深稍后提供", "水深不变", "水深参考原值", "水深不填，机号WROV-250-001"])
def test_field_label_is_not_a_depth_value(kb, text):
    dm = create(kb, text, slot_candidate("water_depth", 250))
    assert not dm.task_state.get("water_depth")


def test_no_invented_depth_when_task_alone_requested(kb):
    dm = DialogueManager(model(extraction_result(slot_candidate("task_type", "管缆巡检")),
                               extraction_result(slot_candidate("water_depth", 300))), kb)
    dm.process("创建一个管缆巡检任务")
    assert not dm.task_state.get("water_depth")
    assert "water_depth" not in dm.last_turn_result["committed"]
