"""Write authorization follows the user's operation and value across clause boundaries."""

import pytest

from regression.seagent1.test_draft_write_evidence import depth, seed_draft
from regression.seagent1.test_normal_draft_intake import inspection_fields, manager
from tests.interaction_plan_support import make_plan


@pytest.mark.parametrize("numbered", [False, True])
def test_creation_and_depth_are_both_evidence(tmp_path, numbered):
    selection = {"write_segments": [1, 2]} if numbered else {
        "draft_evidence": ["我要的是管缆巡检草稿，水深432米。"]
    }
    plan = dict(make_plan("WRITE"), request_scope="mixed", **selection)
    dm = manager(tmp_path, plans=[plan], extractions=[inspection_fields(), depth(432)])
    reply = dm.process("我要的是管缆巡检草稿，水深432米。会议纪要里的620米旧记录仅供参考。")
    assert dm.task_state.get("task_type_key") == "pipeline_inspection"
    assert dm.task_state.get("water_depth") == 432
    assert "已记录" in reply


def test_english_quote_shape_does_not_invalidate_legacy_evidence(tmp_path):
    plan = dict(
        make_plan("WRITE"), request_scope="mixed",
        draft_evidence=["Change the current draft's water depth to 438 m."],
    )
    dm = manager(tmp_path, plans=[plan], extractions=[{
        "slot_candidates": [{"raw_key": "water_depth", "canonical_key": "water_depth",
                             "raw_value": "438 m", "normalized_value": 438, "confidence": 0.99}],
        "unresolved": [], "list_mutations": [],
    }])
    seed_draft(dm)
    dm.process("Change the current draft’s water depth to 438 m. The example ticket used 620 m in its fictional text.")
    assert dm.task_state.get("water_depth") == 438


def test_example_segment_never_supplies_update(tmp_path):
    plan = dict(make_plan("WRITE"), request_scope="mixed", write_segments=[1, 2])
    dm = manager(tmp_path, plans=[plan], extractions=[depth(620)])
    seed_draft(dm)
    dm.process("把当前草稿水深改成432米。620米是示例值。")
    assert dm.task_state.get("water_depth") == 300
    assert not dm.llm.extract_calls


@pytest.mark.parametrize("with_draft", [False, True])
def test_current_draft_condition_is_evaluated_locally(tmp_path, with_draft):
    dm = manager(tmp_path, plans=[dict(make_plan("WRITE"), write_segments=[1])], extractions=[depth(440)])
    if with_draft:
        seed_draft(dm)
    dm.process("如果有当前草稿，请只改水深为440米；如果没有请告诉我，先不新建。620米是举例。")
    assert dm.task_state.get("water_depth") == (440 if with_draft else None)
    assert bool(dm.llm.extract_calls) == with_draft


def test_read_after_write_answers_from_committed_state(tmp_path):
    plan = dict(
        make_plan("WRITE"), request_scope="mixed", write_segments=[1],
        read_followup={"query_intent": "TASK_STATUS", "subject_type": "task",
                       "relation": "missing_fields", "read_segments": [2]},
    )
    dm = manager(tmp_path, plans=[plan], extractions=[depth(432)])
    seed_draft(dm)
    reply = dm.process("把当前草稿的水深改成432米。顺便查一下还缺哪些字段。")
    assert dm.task_state.get("water_depth") == 432
    assert "待补充" in reply and "432" in reply
    assert reply.count("开始时间") == reply.count("432") == 1
    assert "仍需补充" not in reply and "携带工具" in reply
    assert len(dm.llm.classify_calls) == 1


def test_existing_only_edit_does_not_create_a_new_draft(tmp_path):
    dm = manager(tmp_path, plans=[dict(make_plan("WRITE"), write_segments=[1])],
                 extractions=[inspection_fields(), depth(437)])
    reply = dm.process("请在管缆巡检草稿写入实际水深437米。")
    assert "没有" in reply
    assert dm.task_state.get("task_type_key") is None
    assert not dm.llm.extract_calls


def test_strong_depth_instruction_survives_read_only_plan(tmp_path):
    plan = dict(
        make_plan("READ", query_intent="DEVICE_CAPABILITY", subject_type="device_family", relation="capabilities"),
        request_scope="mixed", read_segments=[2],
    )
    dm = manager(tmp_path, plans=[plan], extractions=[depth(420)],
                 replies=["天鹰座的最大作业水深是 600 米。"])
    seed_draft(dm)
    reply = dm.process("把当前草稿的作业水深改成 420 米。顺便说一下天鹰座最大工作深度是多少？")
    assert dm.task_state.get("water_depth") == 420
    assert "420" in reply and "天鹰座" in reply


def test_segment_selection_cannot_hide_a_conflicting_urgency_instruction(tmp_path):
    plan = dict(make_plan("CONTROL", emergency_action="cancel"), request_scope="mixed", write_segments=[2])
    dm = manager(tmp_path, plans=[plan])
    seed_draft(dm)
    before = dm.slot_store.export_snapshot()
    reply = dm.process("给当前草稿加急，另外取消当前任务。")
    assert "请明确" in reply
    assert dm.slot_store.export_snapshot() == before
    assert dm.phase == "collecting"


def test_continue_collection_is_never_swallowed_by_a_read_projection(tmp_path):
    plan = dict(make_plan("READ", query_intent="KNOWLEDGE_QA"), read_segments=[2])
    dm = manager(tmp_path, plans=[plan])
    reply = dm.process("不是要把这项任务设为紧急，请继续正常收集。")
    assert "没有草稿" in reply and "哪项任务" in reply
    assert dm.task_state.get("task_type_key") is None


@pytest.mark.parametrize("with_draft", [False, True])
def test_current_draft_edit_is_resolved_even_when_routed_as_read(tmp_path, with_draft):
    plan = dict(make_plan("READ", query_intent="KNOWLEDGE_QA"), read_segments=[2])
    dm = manager(tmp_path, plans=[plan], extractions=[depth(441)], replies=[
        "好的，已将当前草稿任务中的作业水深修改为 **620米**，其余字段均保持原值不变。",
    ])
    if with_draft:
        seed_draft(dm)
    reply = dm.process("别把水深设置成620米；把当前草稿的水深改成441米。其余字段保持原值。")
    assert len(dm.llm.classify_calls) == 1
    assert "620" not in reply
    if with_draft:
        assert dm.task_state["water_depth"] == 441
        assert "已记录" in reply and "441" in reply
    else:
        assert dm.task_state.get("task_type_key") is None
        assert not dm.llm.extract_calls
        assert "没有可修改的草稿" in reply and "已将" not in reply


def test_no_current_draft_still_answers_the_independent_read(tmp_path):
    plan = dict(
        make_plan("READ", query_intent="DEVICE_CAPABILITY", subject_type="device_family", relation="capabilities"),
        read_segments=[1, 2],
    )
    dm = manager(tmp_path, plans=[plan])
    reply = dm.process("把当前草稿的水深改成441米。顺便查一下天鹰座能在620米水深作业吗？")
    assert "没有可修改的草稿" in reply
    assert "600 米" in reply and "不满足 620 米" in reply
    assert not dm.llm.extract_calls


def test_read_reply_cannot_claim_draft_writes(tmp_path):
    dm = manager(tmp_path, plans=[make_plan("READ", query_intent="GENERAL_CHAT")], replies=[
        "已将当前草稿的水深改为441米。",
    ])
    reply = dm.process("请介绍一下水下巡检。")
    assert "已将" not in reply
    assert dm.slot_store.version == 0


def test_question_about_a_possible_edit_remains_read_only(tmp_path):
    plan = dict(make_plan("READ", query_intent="KNOWLEDGE_QA"), read_segments=[1])
    dm = manager(tmp_path, plans=[plan], extractions=[depth(620)])
    seed_draft(dm)
    dm.process("把当前草稿的水深改成620米会触发什么校验？")
    assert dm.task_state["water_depth"] == 300
    assert not dm.llm.extract_calls
