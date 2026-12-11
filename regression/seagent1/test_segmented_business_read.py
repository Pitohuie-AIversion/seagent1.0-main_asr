"""One read plan must answer the business request without handing off the unrelated clause."""

import pytest

from regression.seagent1.test_draft_write_evidence import seed_draft
from regression.seagent1.test_normal_draft_intake import manager
from tests.interaction_plan_support import make_plan


@pytest.mark.parametrize("with_draft", [False, True])
def test_status_and_unrelated_request_are_separated(tmp_path, with_draft):
    plan = dict(make_plan("READ", query_intent="TASK_STATUS", subject_type="task", relation="status"),
                request_scope="mixed_off_topic", read_segments=[1])
    dm = manager(tmp_path, plans=[plan])
    if with_draft:
        seed_draft(dm)
    snapshot = dm.slot_store.export_snapshot()
    reply = dm.process("看一下当前有没有草稿。顺便给我一个种花计划。")
    assert ("有一张" if with_draft else "没有任务草稿") in reply
    assert "范围" in reply
    assert "种花计划" not in reply
    assert not dm.llm.extract_calls
    assert dm.slot_store.export_snapshot() == snapshot


def test_unrelated_fragment_is_not_in_knowledge_prompt(tmp_path):
    plan = dict(make_plan("READ", query_intent="KNOWLEDGE_QA", subject_type="task"),
                request_scope="mixed_off_topic", read_segments=[1])
    dm = manager(tmp_path, plans=[plan])
    dm.process("说明巡检任务需要的水深参数。末尾提供一份吐司配方。")
    assert not dm.llm.extract_calls
    assert all("吐司配方" not in message["content"] for call in dm.llm.chat_calls for message in call)


def test_hypothetical_device_question_is_read_not_discarded(tmp_path):
    plan = dict(make_plan("READ", query_intent="DEVICE_CAPABILITY", subject_type="device_class", relation="compare"),
                request_scope="reported", read_segments=[1, 2])
    dm = manager(tmp_path, plans=[plan])
    reply = dm.process("假设巡检水深620米，和300米相比有哪些合法设备候选？我先了解。")
    assert "620 米" in reply and "300 米" in reply
    assert dm.task_state.get("task_type_key") is None
    assert not dm.llm.extract_calls


def test_example_does_not_swallow_coordinate_question(tmp_path):
    plan = dict(make_plan("READ", query_intent="TOOL_QUERY", subject_type="task", relation="supports"),
                request_scope="reported", read_segments=[1])
    dm = manager(tmp_path, plans=[plan])
    reply = dm.process("巡检任务支持起点坐标和终点坐标吗？用‘水深620米’当例子。")
    assert "起点坐标" in reply and "终点坐标" in reply
    assert dm.task_state.get("water_depth") is None


def test_draft_schema_query_without_current_task_is_still_answered(tmp_path):
    plan = dict(make_plan("READ", query_intent="TASK_STATUS", subject_type="task"),
                request_scope="mixed_off_topic", read_segments=[1])
    dm = manager(tmp_path, plans=[plan])
    reply = dm.process("Tell me the fields a pipeline inspection draft requires. Also write a bedtime story about a cat.")
    assert "requires:" in reply and "depth" in reply.lower()
    assert "bedtime" not in reply.lower()
    assert dm.task_state.get("task_type_key") is None


def test_english_story_request_is_separated_from_explicit_draft():
    from src.draft_turn import scope_draft_turn

    turn = scope_draft_turn(
        "Prepare a pipeline inspection draft at 438 meters. Separately, invent a bedtime story using ‘620 meters’."
    )
    assert turn.text == "Prepare a pipeline inspection draft at 438 meters."
    assert turn.off_topic


@pytest.mark.parametrize("with_draft", [False, True])
def test_cable_type_comparison_uses_task_candidates_and_scenario_depth(tmp_path, with_draft):
    plan = dict(make_plan("READ", query_intent="KNOWLEDGE_QA", subject_type="task", relation="compare"),
                read_segments=[1])
    dm = manager(tmp_path, plans=[plan], replies=["需要6000米的AUV，也可以使用工作级ROV。"])
    if with_draft:
        seed_draft(dm)
    before = dm.slot_store.export_snapshot()
    reply = dm.process("解释光纤通信缆和海底油气管道两个任务选项的区别，场景是620米。")
    assert "光信号" in reply and "输送油气" in reply
    assert "620 米" in reply and "324CC" in reply and "1000 米" in reply
    assert "6000" not in reply and "工作级ROV" not in reply
    assert not dm.llm.chat_calls
    assert dm.slot_store.export_snapshot() == before


def test_named_device_admission_uses_catalog_on_task_procedure_route(tmp_path):
    plan = dict(make_plan("READ", query_intent="KNOWLEDGE_QA", subject_type="task", relation="procedure"),
                read_segments=[1])
    dm = manager(tmp_path, plans=[plan], replies=["天鹰座可以在1500米工作。"])
    reply = dm.process("罗列选择天鹰座、620米巡检会触发的准入条件，我在比较方案。")
    assert "600 米" in reply and "不满足 620 米" in reply and "准入" in reply
    assert "1500" not in reply and not dm.llm.chat_calls
    assert dm.task_state.get("task_type_key") is None


@pytest.mark.parametrize("with_draft", [False, True])
def test_depth_entry_guidance_does_not_apply_valve_rules_to_inspection(tmp_path, with_draft):
    plan = dict(make_plan("READ", query_intent="KNOWLEDGE_QA", subject_type="task", relation="procedure"),
                request_scope="mixed_off_topic", read_segments=[1])
    dm = manager(tmp_path, plans=[plan], replies=["巡检受油田参考水深校验上限 C029 限制。"])
    if with_draft:
        seed_draft(dm)
    before = dm.slot_store.export_snapshot()
    reply = dm.process("解释巡检任务水深怎么填。顺手替我拟一封跟房东催押金的邮件。")
    assert "大于 0" in reply and "最大作业水深" in reply
    assert "C029" not in reply and "油田" not in reply and "超出了" in reply
    assert not dm.llm.chat_calls
    assert dm.slot_store.export_snapshot() == before


def test_depth_evidence_distinguishes_an_unchecked_depth_from_a_match(tmp_path):
    kb = manager(tmp_path).kb
    context = {"task_type_key": "pipeline_inspection"}
    checking = kb.execute_typed_query("DEVICE_CAPABILITY", "选择天鹰座，620米巡检", context)
    assert checking["depth_condition"]["depth_m"] == 620
    absent = kb.execute_typed_query("DEVICE_CAPABILITY", "天鹰座的设备参数和620米长的作业路线", context)
    assert absent["depth_condition"]["parse_status"] == "absent"
    assert absent["results"][0]["matches_depth_condition"] is None


def test_read_evidence_applies_constraints_to_the_requested_task(tmp_path):
    kb = manager(tmp_path).kb
    for task, expect_oilfield_limit in [("pipeline_inspection", False), ("tree_valve_operation", True)]:
        evidence = kb.execute_typed_query("KNOWLEDGE_QA", "说明本任务的校验规则。", {"task_type_key": task})
        rules = next(item["constraints"] for item in evidence["results"] if item["category"] == "constraints_rules")
        ids = {rule["id"] for rule in rules}
        assert "C004" in ids
        assert ("C029" in ids) == expect_oilfield_limit


def test_valve_depth_entry_keeps_the_applicable_oilfield_check(tmp_path):
    plan = dict(make_plan("READ", query_intent="KNOWLEDGE_QA", subject_type="task", relation="procedure"),
                read_segments=[1])
    dm = manager(tmp_path, plans=[plan])
    reply = dm.process("解释采油树控制面板插入任务水深怎么填。")
    assert "最大作业水深" in reply and "油田配置的参考水深上限" in reply
