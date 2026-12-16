"""Verified draft turns. All LLM replies in these tests are untrusted."""
import json

import pytest

from src.dialogue_manager import DialogueManager
from src.extractor import ParameterExtractor
from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import ScriptedLLM, empty_extraction, extraction_result, make_plan, slot_candidate


def model(*outputs):
    return ScriptedLLM(default_plan=make_plan("WRITE"), extractions=list(outputs),
                       default_extraction=dict(empty_extraction(), time_relation={}),
                       default_reply="成功保存了999米，设备已就位，一切均已完成。")


def mission():
    return slot_candidate("task_type", "管缆巡检", raw_key="作业类型", raw_value="管缆巡检")


@pytest.mark.parametrize("response", [
    mission(), [mission()], {"slot_candidates": mission()}, {"task_type": "管缆巡检"},
    extraction_result(mission()), empty_extraction(),
])
def test_first_turn_from_protocol_variants(response):
    llm = model(response)
    dm = DialogueManager(llm, KnowledgeBase())
    reply = dm.process("创建管缆巡检，水深 300 米", request_id="req_000000000001")
    assert "999" not in reply and "300" in reply
    assert not llm.chat_calls
    assert dm.last_turn_result["committed"]["water_depth"] == 300
    assert dm.last_turn_result["request_id"] == "req_000000000001"
    assert dm.last_turn_result["version_after"] == dm.slot_store.version
    assert dm.last_turn_result["version_before"] < dm.slot_store.version
    assert dm.slot_store.get_task_state()["water_depth"] == 300
    assert dm._last_built_json["water_depth"] == 300
    assert dm.conversation_history[-1]["content"] == reply


@pytest.mark.parametrize("response", [mission(), [mission()], {"slot_candidates": mission()}])
def test_single_candidate_is_not_a_flat_field_map(response):
    result = ParameterExtractor(model(response)).extract_updates(
        "管缆巡检", {}, None, task_type_map={"管缆巡检": "pipeline_inspection"})
    assert result["slot_candidates"][0]["normalized_value"] == "管缆巡检"


def test_receipt_distinguishes_unchanged_and_changed():
    dm = DialogueManager(model(extraction_result(mission())), KnowledgeBase())
    dm.process("创建管缆巡检，水深300米")
    reply = dm.process("把水深改为260米")
    assert "300" in reply and "260" in reply
    prior = json.dumps(dm.last_turn_result)
    reply = dm.process("水深260米")
    assert "未变化" in reply and "已记录" not in reply
    assert dm.last_turn_result["unchanged"] == {"water_depth": 260}
    assert json.loads(prior)["committed"]["water_depth"] == 260


def test_no_candidate_cannot_make_untrusted_claims():
    dm = DialogueManager(model(), KnowledgeBase())
    reply = dm.process("请录入刚才那些内容")
    assert "999" not in reply and "未写入" in reply
    assert not dm.last_turn_result["committed"]
