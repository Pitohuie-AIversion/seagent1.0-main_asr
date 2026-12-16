"""Presentation and read-only projections must not invent draft facts."""
import json
import pytest
from src.dialogue_manager import DialogueManager
from src.knowledge_retriever import KnowledgeBase
from tests.test_verified_draft import model, mission
from tests.interaction_plan_support import extraction_result


@pytest.fixture
def draft():
    dm = DialogueManager(model(extraction_result(mission())), KnowledgeBase())
    dm.process("创建管缆巡检，水深280米")
    return dm


def test_dt075_missing_schema_labels_are_not_attempted_writes(draft):
    missing = draft._last_missing
    items = ["作业机器人系列", "作业设备型号", "任务开始时间", "任务结束时间",
             {"field": "start_time"}, "开始时间", "start_time"]
    reply = draft._receipt_reply("req_dt075", {}, {"task_type":"管缆巡检","water_depth":280}, items, missing)
    assert not draft.last_turn_result["diagnostics"]
    assert draft.last_turn_result["outcome"] == "committed"
    assert "未写入" not in reply and "设备型号" not in reply
    assert reply.count("开始时间") == reply.count("结束时间") == 1
    assert "仍需补充" in reply and "280" in reply


def test_explicit_failed_assignment_keeps_reason_once_and_remains_required(draft):
    draft._turn_evidence = {"start_time"}
    reply = draft._receipt_reply("req_bad", {}, {"water_depth":280},
                                 ["任务开始时间无法解析", "开始时间", {"field":"start_time"}], draft._last_missing)
    assert "无法解析" in reply and reply.count("开始时间")==1
    assert "start_time" in draft.last_turn_result["missing"]
    assert draft.last_turn_result["outcome"] == "partial"
    assert "已收集完成" not in reply


def test_updated_depth_reported_once(draft):
    reply = draft.process("把水深改成260米")
    assert reply.count("260")==1 and reply.count("280")==1
    assert draft.last_turn_result["previous"]["water_depth"] == 280


@pytest.mark.parametrize("claim", [
    "已经帮您把作业水深保存为900米。", "已选设备为天鹰座。", "您之前选择的天鹰座可用。",
    "当前草稿水深为900米。", "水深已设置为900米。", "任务已成功发布。",
    "The selected robot is FAKE-001.", "Your draft has been saved.",
])
def test_read_claim_falls_back_to_real_state(draft,claim):
    before = draft.slot_store.export_snapshot()
    answer = draft._ground_read_reply(claim)
    assert "280" in answer and all(x not in answer for x in ("900","FAKE","天鹰座","已成功发布"))
    assert before == draft.slot_store.export_snapshot()


def test_normal_knowledge_is_retained(draft):
    text = "天鹰座最大作业水深为600米。可在选择设备后核对任务要求。"
    assert draft._ground_read_reply(text)==text


@pytest.mark.parametrize("msg", ["水深先别动", "水深暂时不要改成330米", "先记着水深330米，等我确认后再改",
                                "水深330米仅供参考", "如果改成330米会怎么样？", "水深大概300米左右",
                                "水深介于300米和400米之间", "暂时不用修改水深"])
def test_read_turn_stays_unchanged_after_snapshot(draft,msg):
    before = draft.slot_store.version
    answer = draft.process(msg)
    assert "280" in answer and "未修改" in answer and "已记录" not in answer
    assert draft.last_turn_result is None and draft.slot_store.version == before
    restored = DialogueManager(model(),draft.kb)
    restored.load_snapshot(json.loads(json.dumps(draft.export_snapshot())))
    assert restored.slot_store.get_task_state()["water_depth"]==280
    assert restored.conversation_history[-1]["content"]==answer


@pytest.mark.parametrize("claim", [
    "我已经将水深调整为900米。", "水深已调整为900米。", "任务已创建成功。",
    "已为您选好设备 FAKE-001。", "当前任务使用的是 FAKE-001。",
    "刚才为你把水深改到了900米。", "当前草稿的水深：900米。",
    "我把任务保存好了。", "机器人编号已填写为 FAKE-001。",
])
def test_read_cannot_restate_unsupported_changes(draft, claim):
    answer = draft._ground_read_reply(claim)
    assert "280" in answer and claim not in answer and "900" not in answer and "FAKE" not in answer


def test_task_only_has_one_acknowledgement():
    dm = DialogueManager(model(extraction_result(mission())), KnowledgeBase())
    answer = dm.process("创建管缆巡检")
    assert answer.count("管缆巡检") == 1
    assert "已记录" in answer and "仍需补充" in answer
    assert dm.last_turn_result["committed"]["task_type"] == "管缆巡检"
