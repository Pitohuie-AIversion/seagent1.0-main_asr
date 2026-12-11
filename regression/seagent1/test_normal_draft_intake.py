"""Ordinary draft intake preserves supported task types and grounded receipts."""

import pytest

from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import (
    ScriptedLLM,
    empty_extraction,
    extraction_result,
    make_plan,
    slot_candidate,
)

INSPECTION = "管缆巡检"
INSPECTION_KEY = "pipeline_inspection"
CONTINUE = "我并不是要给这项任务加急，请继续按正常方式收集。"


def manager(tmp_path, **script):
    kb = KnowledgeBase()
    kb.state_info.state_file = tmp_path / "state.yaml"
    return DialogueManager(ScriptedLLM(**script), kb)


def inspection_fields():
    return extraction_result(
        slot_candidate("task_type", INSPECTION),
        slot_candidate("task_type_key", INSPECTION_KEY, raw_value=INSPECTION),
    )


def assert_ordinary_draft(dm, reply):
    assert dm.task_state["task_type_key"] == INSPECTION_KEY
    assert dm.task_state["task_type"] == INSPECTION
    assert dm.slot_store.slots["task_type_key"].status == "valid"
    assert dm.phase == "collecting"
    assert dm.dialogue_mode == "task_collection"
    assert dm.mode == "normal"
    assert dm.task_state.get("start_time") is None
    assert dm.task_state.get("end_time") is None
    assert INSPECTION in reply
    assert "已记录" in reply and "仍需补充" in reply
    assert "已下发" not in reply


@pytest.mark.parametrize("patch_v2", [False, True])
def test_valid_task_type_commits_when_parameter_extraction_is_empty(tmp_path, monkeypatch, patch_v2):
    monkeypatch.setattr("src.dialogue_manager.is_task_patch_v2_enabled", lambda: patch_v2)
    monkeypatch.setattr("src.dialogue_manager.is_normalization_contract_v2_enabled", lambda: patch_v2)
    dm = manager(tmp_path, plans=[make_plan("WRITE")], extractions=[
        inspection_fields(), empty_extraction(),
    ], replies=["管缆巡检草稿已经下发。"])
    reply = dm.process("领导催得很紧急，先帮我把管缆巡检排上，其他参数稍后补。")
    assert_ordinary_draft(dm, reply)
    assert dm.slot_store.version == 1


def test_catalog_recovers_task_type_for_explicit_draft_when_model_omits_candidate(tmp_path):
    dm = manager(tmp_path, plans=[make_plan("WRITE", subject_text=INSPECTION)], extractions=[
        empty_extraction(unresolved=["已识别管缆巡检，但抽取器无法建草稿"]),
        empty_extraction(),
    ], replies=["已下发巡检。"])
    reply = dm.process("汇报临近，帮我把要做的管缆巡检先准备成草稿。")
    assert_ordinary_draft(dm, reply)
    assert "抽取器无法" not in reply


def test_explicit_collection_recovers_read_misroute_without_referring_to_urgency(tmp_path):
    dm = manager(tmp_path, plans=[make_plan("READ", subject_text=INSPECTION)], extractions=[
        empty_extraction(),
        extraction_result(slot_candidate("start_time", "2026-12-11T00:00:00", raw_value="今天")),
    ])
    reply = dm.process("这次管缆巡检不紧急，今天排得上就行，先收集任务参数。")
    assert_ordinary_draft(dm, reply)


@pytest.mark.parametrize("with_draft", [False, True])
def test_continue_collection_asks_for_target_or_preserves_existing_draft(tmp_path, with_draft):
    dm = manager(tmp_path, plans=[make_plan("READ", query_intent="CLARIFICATION")])
    if with_draft:
        dm.slot_store.init_task_slots(dm.builder.get_schema(INSPECTION_KEY, "normal"))
        slots, unresolved, version = dm.slot_store.snapshot()
        for field, value in (("task_type", INSPECTION), ("task_type_key", INSPECTION_KEY), ("water_depth", 300.)):
            slots[field].value = value
            slots[field].status = "valid"
        dm.slot_store.commit_transaction(slots, unresolved, expected_version=version)
        dm.task_state = dm.slot_store.get_task_state()
    snapshot = dm.slot_store.export_snapshot()
    reply = dm.process(CONTINUE)
    assert dm.slot_store.export_snapshot() == snapshot
    assert dm.mode == "normal"
    assert not dm.llm.extract_calls
    if with_draft:
        assert dm.dialogue_mode == "task_collection"
        assert dm.task_state["water_depth"] == 300.
        assert INSPECTION in reply and "仍需补充" in reply
    else:
        assert dm.task_state.get("task_type_key") is None
        assert "当前没有草稿" in reply and "哪项任务" in reply


@pytest.mark.parametrize("message", [
    "我只是转述：先给管缆巡检建草稿。",
    "管缆巡检要先建草稿吗？",
    "如果主管批准，就先建管缆巡检草稿。",
    "先建管缆巡检草稿，等我确认后再做。",
    "不要安排管缆巡检，先收集参数。",
])
def test_read_route_is_not_overridden_without_effective_draft_authorization(tmp_path, message):
    dm = manager(tmp_path, plans=[make_plan("READ", subject_text=INSPECTION)])
    dm.process(message)
    assert dm.task_state.get("task_type_key") is None
    assert not dm.llm.extract_calls


def test_no_committed_task_type_returns_fact_based_receipt(tmp_path):
    dm = manager(tmp_path, plans=[make_plan("WRITE")], extractions=[empty_extraction()],
                 replies=["已锁定管缆巡检并建好了草稿。"])
    reply = dm.process("请开始安排一下。")
    assert dm.task_state.get("task_type_key") is None
    assert "未写入任务状态" in reply
    assert "已锁定" not in reply and "建好了" not in reply
