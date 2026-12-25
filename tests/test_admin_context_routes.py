import pytest

from src import worksheet_options
from src.knowledge_retriever import KnowledgeBase
from src.turn_decisions import compatible_units
from tests.interaction_plan_support import make_plan
from tests.test_explicit_catalogue_options import readonly
from tests.test_trial_intent_decisions import manager


def wrong(subject, label):
    return make_plan("READ", query_intent="TOOL_QUERY", subject_type=subject, subject_text=label)


@pytest.mark.parametrize("query", ["可以创建什么水下任务？", "能建哪些水下工单？", "可以创建哪几类水下任务？",
                                    "What underwater tasks can I create?"])
def test_task_object_precedes_tool_label(query):
    dm = manager(KnowledgeBase(), wrong("general_concept", "可创建的水下任务类型"))
    readonly(dm, "金牛座一号机的最大作业水深是多少？")
    for _ in range(2):
        reply = readonly(dm, query)
        assert all(n in reply for n in dm.kb.get_all_task_type_values()) and "CTD" not in reply
        assert worksheet_options.visible_menu(dm)["kind"] == "tasks"


def test_coordinate_reply_and_eligible_burial_units():
    dm = manager(KnowledgeBase())
    dm.process("创建管缆埋设任务")
    dm.process("2个小时后开始，持续3小时")
    dm.process("水深300米")
    readonly(dm, "有哪些管缆类型？")
    dm.process("光纤通信缆")
    assert dm.conversation_history[-1]["option_prompt"]["field"] == "start_point"
    dm.llm.default_plan = make_plan("READ", query_intent="GENERAL_CHAT", subject_type="task")
    reply = readonly(dm, "还没确定")
    assert "起点" in reply and "稍后" in reply and "start_point" in dm.deferred_guidance
    assert dm.conversation_history[-1]["option_prompt"]["field"] != "start_point"
    dm.llm.default_plan = wrong("device_class", "管缆埋设机器人")
    expected = compatible_units(dm.kb, "pipeline_burial", dm.task_state)
    for query in ["有哪些机器人可选？", "有哪些机器人可选？", "哪些设备可以选？", "Which robots are available for this job?"]:
        reply = readonly(dm, query)
        assert expected and worksheet_options.visible_menu(dm)["items"] == list(expected)
        assert all(item in reply for item in expected) and "支持加装" not in reply


def test_typed_lookup_rejects_contradictory_object():
    kb = KnowledgeBase()
    for question, subject, label in [("水下任务有啥可建的？", "general_concept", "可创建的水下任务类型"),
                                     ("有哪些机器人可选？", "device_class", "管缆埋设机器人")]:
        result = kb.execute_typed_query("TOOL_QUERY", question, {"subject_type": subject, "subject_text": label})
        assert not result["found"] and result["reason"] == "catalogue_subject_mismatch"
    assert kb.execute_typed_query("TOOL_QUERY", "金牛座有哪些可选工具？", {"subject_type": "device_class"})["found"]


def test_uncertain_without_current_prompt_does_not_guess_a_field():
    dm = manager(KnowledgeBase(), make_plan("READ", query_intent="GENERAL_CHAT", subject_type="task"))
    assert "哪" in readonly(dm, "还没确定")
    assert not dm.deferred_guidance
