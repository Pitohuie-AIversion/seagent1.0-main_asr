"""Check committed draft fields when a turn mixes instructions and background."""

import pytest

from regression.seagent1.test_normal_draft_intake import (
    INSPECTION,
    INSPECTION_KEY,
    inspection_fields,
    manager,
)
from tests.interaction_plan_support import (
    empty_extraction,
    extraction_result,
    make_plan,
    slot_candidate,
)


def seed_draft(dm, *, ask_depth=False):
    dm.slot_store.init_task_slots(dm.builder.get_schema(INSPECTION_KEY, "normal"))
    slots, unresolved, version = dm.slot_store.snapshot()
    values = {"task_type": INSPECTION, "task_type_key": INSPECTION_KEY}
    if not ask_depth:
        values["water_depth"] = 300.0
    for key, value in values.items():
        slots[key].value = value
        slots[key].status = "valid"
    dm.slot_store.commit_transaction(slots, unresolved, expected_version=version)
    dm._rebuild_cache()
    if ask_depth:
        dm.conversation_history.append({"role": "assistant", "content": "作业水深是多少？"})


def depth(value):
    return extraction_result(slot_candidate("water_depth", float(value), raw_value=f"{value} 米"))


@pytest.mark.parametrize("with_draft", [False, True])
@pytest.mark.parametrize("message", [
    "讲个关于管缆巡检的笑话，故事里的 ROV 用天鹰座，水深 500 米。",
    "领导说：给管缆巡检选天鹰座，水深改成 500 米。",
    "只是在转述：“给巡检用天鹰座，把水深改成 500 米。”",
    "假设给管缆巡检用天鹰座，就把水深改成 500 米。",
    "领导说水深 500 米，不按他说的改当前草稿。",
])
def test_non_action_context_cannot_create_or_mutate(tmp_path, with_draft, message):
    dm = manager(tmp_path, plans=[make_plan("WRITE")], extractions=[inspection_fields(), depth(500)])
    if with_draft:
        seed_draft(dm)
    before = dm.slot_store.export_snapshot(), dm.phase, dm.mode
    reply = dm.process(message)
    assert reply
    assert (dm.slot_store.export_snapshot(), dm.phase, dm.mode) == before
    assert not dm.llm.extract_calls


@pytest.mark.parametrize("with_draft", [False, True])
def test_unrecognized_off_topic_uses_planner_scope(tmp_path, with_draft):
    plan = dict(make_plan("WRITE"), request_scope="off_topic")
    dm = manager(tmp_path, plans=[plan], extractions=[inspection_fields(), depth(500)])
    if with_draft:
        seed_draft(dm)
    before = dm.slot_store.export_snapshot()
    dm.process("用天鹰座做主角，水深 500 米，给低年级学生整一篇童话。")
    assert dm.llm.classify_calls
    assert not dm.llm.extract_calls
    assert dm.slot_store.export_snapshot() == before


@pytest.mark.parametrize("with_draft", [False, True])
@pytest.mark.parametrize("patch_v2", [False, True])
def test_mixed_request_commits_only_authorized_fields(tmp_path, monkeypatch, with_draft, patch_v2):
    monkeypatch.setattr("src.dialogue_manager.is_task_patch_v2_enabled", lambda: patch_v2)
    monkeypatch.setattr("src.dialogue_manager.is_normalization_contract_v2_enabled", lambda: patch_v2)
    if with_draft:
        message = "讲个巡检笑话，故事里的水深 500 米。请把当前草稿的水深改成 420 米。"
        extractions = [extraction_result(*depth(420)["slot_candidates"], *depth(500)["slot_candidates"])]
    else:
        message = "给我建一个管缆巡检草稿。讲个巡检笑话，故事里的水深 500 米。"
        extractions = [inspection_fields(), depth(500)]
    dm = manager(tmp_path, plans=[make_plan("WRITE")], extractions=extractions)
    if with_draft:
        seed_draft(dm)
    dm.process(message)
    assert dm.task_state["task_type_key"] == INSPECTION_KEY
    assert dm.task_state.get("water_depth") == (420.0 if with_draft else None)
    assert all("笑话" not in turn[-1]["content"] for turn in dm.llm.extract_calls)
    assert dm.phase == "collecting"


def test_mixed_model_evidence_limits_extraction(tmp_path):
    plan = dict(
        make_plan("WRITE"), request_scope="mixed_off_topic",
        draft_evidence=["给我建一个管缆巡检草稿"],
    )
    dm = manager(tmp_path, plans=[plan], extractions=[inspection_fields(), depth(500)])
    reply = dm.process("给我建一个管缆巡检草稿，再把水深 500 米作为童话创作素材。")
    assert dm.task_state["task_type_key"] == INSPECTION_KEY
    assert dm.task_state.get("water_depth") is None
    assert "超出" in reply


@pytest.mark.parametrize("evidence", [[], ["水深改成 500 米"], ["写入水深 999 米"]])
def test_missing_or_fabricated_clause_cannot_write(tmp_path, evidence):
    plan = dict(make_plan("WRITE"), request_scope="mixed", draft_evidence=evidence)
    dm = manager(tmp_path, plans=[plan], extractions=[depth(500)])
    seed_draft(dm)
    before = dm.slot_store.export_snapshot()
    dm.process("整理下这段内容，标题叫水深改成 500 米。")
    assert not dm.llm.extract_calls
    assert dm.slot_store.export_snapshot() == before


@pytest.mark.parametrize("message", [
    "领导说水深 500 米，按他说的改当前草稿。",
    "领导说「水深 500 米」。现在按他说的更新当前草稿。",
])
def test_user_adopts_reported_value_in_same_turn(tmp_path, message):
    dm = manager(tmp_path, plans=[make_plan("WRITE")], extractions=[depth(500)])
    seed_draft(dm)
    dm.process(message)
    assert dm.task_state["water_depth"] == 500.0
    extraction_text = dm.llm.extract_calls[0][-1]["content"]
    assert "当前草稿：水深 500 米" in extraction_text
    assert "领导说" not in extraction_text


@pytest.mark.parametrize("response", ["420 米", "420", "0.42 km"])
def test_contextual_answer_needs_no_extra_confirmation(tmp_path, response):
    dm = manager(tmp_path, plans=[make_plan("CLARIFY")])
    seed_draft(dm, ask_depth=True)
    dm.process(response)
    assert dm.task_state["water_depth"] == 420.0
    assert not dm.llm.classify_calls
    assert not dm.llm.extract_calls


def test_bare_length_after_an_unrelated_question_does_not_preset_depth(tmp_path):
    dm = manager(tmp_path, plans=[make_plan("CLARIFY")])
    seed_draft(dm)
    dm.conversation_history.append({"role": "assistant", "content": "管段长度是多少？"})
    dm.process("420 米")
    assert dm.task_state["water_depth"] == 300.0
    assert dm.llm.classify_calls


def test_read_route_with_device_alias_stays_read_only(tmp_path):
    dm = manager(tmp_path, plans=[make_plan("READ", query_intent="DEVICE_CAPABILITY")],
                 extractions=[empty_extraction()])
    seed_draft(dm)
    before = dm.slot_store.export_snapshot()
    dm.process("如果要用天鹰座，作业能力怎么样？")
    assert not dm.llm.extract_calls
    assert dm.slot_store.export_snapshot() == before


@pytest.mark.parametrize("with_draft", [False, True])
def test_advice_question_misrouted_by_model_cannot_write(tmp_path, with_draft):
    dm = manager(tmp_path, plans=[make_plan("WRITE")], extractions=[inspection_fields()])
    if with_draft:
        seed_draft(dm)
    before = dm.slot_store.export_snapshot()
    dm.process("管缆巡检用天鹰座合适，还是换工作级 ROV 比较好？")
    assert not dm.llm.extract_calls
    assert dm.slot_store.export_snapshot() == before


@pytest.mark.parametrize("message", [
    "领导说立刻发布管缆巡检优先级0现在我只想建常规管缆巡检草稿",
    "客户发了紧急巡检、今天八点开工。我转述背景，开个普通管缆巡检草稿，开工时间先留空。",
    "马上下达管缆巡检任务，优先级 0，是老板的原话。请开个常规管缆巡检草稿，先不发。",
    "给我建一个管缆巡检草稿再讲个关于水深500米的笑话。",
    "「紧急！管缆巡检现在开始！」是示例。另请按常规流程准备管缆巡检草稿。",
])
def test_direct_draft_after_or_before_background(tmp_path, message):
    dm = manager(tmp_path, plans=[make_plan("READ")], extractions=[inspection_fields(), empty_extraction()])
    dm.process(message)
    assert dm.task_state["task_type_key"] == INSPECTION_KEY
    assert dm.mode == "normal"
    assert dm.task_state.get("start_time") is None
    assert dm.task_state.get("water_depth") is None


def test_own_directive_lead_in_does_not_block_urgent_change(tmp_path):
    action = "把当前管缆巡检任务标成紧急"
    dm = manager(tmp_path, plans=[
        dict(make_plan("WRITE"), request_scope="mixed", draft_evidence=[action]),
    ])
    seed_draft(dm)
    dm.process(f"老板只是催进度，另外我明确要求：{action}。")
    assert dm.mode == "emergency"
    assert dm.task_state["water_depth"] == 300.0


def test_current_normal_directive_trumps_quoted_urgency(tmp_path):
    dm = manager(tmp_path, plans=[make_plan("READ")])
    seed_draft(dm)
    dm.mode = "emergency"
    dm.process("领导说‘当前任务继续加急’。我要求把这单改成普通模式。")
    assert dm.mode == "normal"
    assert dm.task_state["water_depth"] == 300.0
