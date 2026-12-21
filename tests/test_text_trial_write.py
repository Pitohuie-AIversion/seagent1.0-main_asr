"""Regression coverage for the leadership text trial's first draft and edits."""
from unittest.mock import MagicMock

import pytest

from src.dialogue_manager import DialogueManager
from src.extractor import ParameterExtractor
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import ScriptedLLM, empty_extraction, extraction_result, make_plan, slot_candidate


def extract(message, candidates=(), required=True, unresolved=()):
    llm = MagicMock()
    llm.extract_json.return_value = dict(slot_candidates=list(candidates), time_relation={}, unresolved=list(unresolved))
    return ParameterExtractor(llm).extract_updates(
        message, {}, "pipeline_inspection",
        required=[{"key": "water_depth", "type": "number"}] if required else [],
    )


@pytest.mark.parametrize("message, expected", [
    ("创建管缆巡检，水深 300 米", 300), ("水深300米。", 300), ("作业水深为 300.5m", 300.5),
    ("把水深改为260米", 260), ("水深三百米", 300), ("水深300英尺", 91.44), ("水深从300米改成260米", 260),
])
def test_missing_model_candidate(message, expected):
    candidates = extract(message)["slot_candidates"]
    assert len(candidates) == 1
    assert candidates[0]["canonical_key"] == "water_depth"
    assert float(candidates[0]["normalized_value"]) == expected


@pytest.mark.parametrize("message", [
    "水深300米还是400米合适？", "如果水深是300米会怎么样？", "不要把水深改成300米",
    "起点距离300米", "水深大概两三百米", "水深两三百米", "水深300米，水深400米",
    "水深300米，或者400米", "水深300米，可以吗", "比如，水深300米", "水深300英尺左右",
    "水深300米左右", "水深300米到400米", "水深300米，不要修改", "水深300米？",
])
def test_no_inferred_depth(message):
    assert not extract(message)["slot_candidates"]


def test_depth_scope_and_conflicting_model_value():
    assert not extract("水深300米", required=False)["slot_candidates"]
    result = extract("水深300米", [slot_candidate("water_depth", 400)])
    assert not result["slot_candidates"]
    assert any("水深" in reason for reason in result["unresolved"])


def test_first_draft_with_missing_depth_and_structured_diagnostics():
    llm = ScriptedLLM(
        plans=[make_plan("WRITE")],
        extractions=[extraction_result(slot_candidate("task_type", "管缆巡检")),
                     empty_extraction(unresolved=[{"raw_text": "水深 300 米", "reason": "已提取"},
                                                  {"field": "start_time", "reason": "缺少"}])],
        replies=["水深记录为 500 米。请提供开始时间。"],
    )
    dm = DialogueManager(llm, KnowledgeBase())
    result = dm.process("创建管缆巡检，水深 300 米")
    assert dm.slot_store.get_task_state()["water_depth"] == 300
    assert "300" in result
    assert all(term not in result for term in ("500", "raw_text", "start_time", "已提取", "reason"))


@pytest.mark.parametrize("claim", ["水深记录为 300 米。", "本次水深是300米。", "已记下水深三百米。", "Water depth: 300 m."])
def test_partial_commit_has_no_invented_depth(claim):
    reply = DialogueManager._ground_write_reply(
        claim, accepted_updates={"task_type": "管缆巡检"}, unresolved_inputs=[],
        missing_fields=[{"key": "start_time"}, {"key": "end_time"}, {"key": "payload"},
                        {"key": "water_depth", "label": "水深（米）"}],
    )
    assert claim not in reply and "水深" in reply and "start_time" not in reply


def test_mixed_diagnostics_are_localized_and_deduplicated():
    reply = DialogueManager._ground_write_reply(
        "请补充 equipment_unit_id。", accepted_updates={"water_depth": 300},
        unresolved_inputs=[{"raw_text": "水深 300 米", "reason": "已提取"}, {"field": "equipment_unit_id"},
                           '{"field":"equipment_unit_id","reason":"internal"}', "{'field':'start_time','reason':'缺少'}",
                           "开始时间", "水深已记录", "设备型号需要确认", "设备型号需要确认"],
        missing_fields=[{"key": "start_time", "label": "开始时间"}],
    )
    assert all(x not in reply for x in ("raw_text", "field", "reason", "internal", "equipment_unit_id", "已提取", "水深已记录"))
    for label in ("具体机器人编号", "开始时间", "设备型号需要确认"):
        assert reply.count(label) == 1


def test_no_unlabelled_claim_or_diagnostic_after_partial_commit():
    reply = DialogueManager._ground_write_reply(
        "已记下300米。请填写equipment_unit_id。",
        accepted_updates={"task_type": "管缆巡检"}, unresolved_inputs=[
            {"raw_text": "管缆巡检", "reason": "任务类型已确认，无需重复提取"},
            "请填写equipment_unit_id", "水深 300 米已提取",
        ],
        missing_fields=[{"key": "water_depth"}],
    )
    assert "300" not in reply and "equipment_unit_id" not in reply
    assert "具体机器人编号" in reply and "未识别" not in reply


@pytest.mark.parametrize("message", ["水深300米，改成400米", "水深300米，400米", "水深300米，合适吗？"])
def test_multiple_possible_values_are_not_backfilled(message):
    assert not extract(message)["slot_candidates"]
