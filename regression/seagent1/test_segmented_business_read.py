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
