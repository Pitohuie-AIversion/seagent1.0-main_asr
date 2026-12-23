"""Read-only catalogue questions must not inherit a draft's admission filter."""
import pytest

from src.knowledge_retriever import KnowledgeBase
from src.prompts import PUBLIC_IDENTITY_REPLY
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_trial_intent_decisions import manager, restored


@pytest.fixture(scope="module")
def drafts():
    kb = KnowledgeBase()
    dm = manager(kb, results=[extraction_result(slot_candidate("task_type", "管缆巡检"))])
    dm.process("创建管缆巡检，水深260米")
    return dm


READ = make_plan("READ", query_intent="KNOWLEDGE_QA", subject_type="device",
                 relation="capabilities", source_policy="project_kb")
PLANS = [READ, make_plan("READ"), make_plan("WRITE"), make_plan("CLARIFY")]


@pytest.mark.parametrize("plan", PLANS)
@pytest.mark.parametrize("active", [False, True])
def test_greeting_and_rating_are_read_only(drafts, plan, active):
    dm = restored(drafts) if active else manager(drafts.kb)
    dm.llm.default_plan = plan
    dm.llm.default_reply = "当前知识库未提供该信息。"
    dm.llm.default_extraction = extraction_result(slot_candidate("water_depth", 3000))
    before = dm.slot_store.export_snapshot(), dict(dm.task_state), dm.phase
    for text in ("你好", "你好", "您好！", "你好，你能做什么？"):
        reply = dm.process(text)
        assert reply == PUBLIC_IDENTITY_REPLY
    reply = dm.process("凤凰座的最大作业水深是多少")
    assert "凤凰座" in reply and "3000 米" in reply and "最大作业水深" in reply, reply
    assert (dm.slot_store.export_snapshot(), dm.task_state, dm.phase) == before
    assert not dm.llm.extract_calls and not dm.final_result and not dm.turn_control_request


@pytest.mark.parametrize("question,answer", [
    ("请问，凤凰座一号机能潜多深？", "3000 米"),
    ("凤凰座600马力最大下潜深度多少米", "3000 米"),
    ("金牛座一号机的最大作业水深是多少？", "500 米"),
    ("我想知道天鹰座的水深上限。", "600 米"),
    ("查一下 SPECIAL-600-001 的最大工作水深", "3000 米"),
])
def test_named_rating_uses_catalogue_not_selected_task(drafts, question, answer):
    dm = restored(drafts)
    dm.llm.default_plan = dict(READ, subject_text="金牛座", read_segments=[1])
    dm.llm.default_reply = "额定水深9999米"
    before = dm.slot_store.export_snapshot()
    reply = dm.process(question)
    assert answer in reply and "9999" not in reply, reply
    assert dm.slot_store.export_snapshot() == before


def test_catalogue_and_admission_are_distinct(drafts):
    kb = drafts.kb
    ctx = {"task_type_key": "pipeline_inspection"}
    result = kb.execute_typed_query("DEVICE_CAPABILITY", "凤凰座的最大作业水深是多少", ctx)
    assert [item["max_depth_m"] for item in result["results"]] == [3000]
    assert not kb.execute_typed_query("DEVICE_CAPABILITY", "凤凰座适合本次管缆巡检吗？", ctx)["found"]
    assert not any(r["variant_id"] == "special_work_class_robot_600hp"
                   for r in kb.get_task_allowed_robot_variants("pipeline_inspection"))


def test_rating_is_not_a_constant_or_a_partial_alias(drafts, monkeypatch):
    dm = restored(drafts)
    dm.llm.default_plan = READ
    catalog = dm.kb.get_all_rovs
    monkeypatch.setattr(dm.kb, "get_all_rovs", lambda: [dict(r, max_depth_m=2345) for r in catalog()])
    assert "2345 米" in dm.process("凤凰座的最大作业水深是多少？")
    assert "请核对" in dm.process("凤凰座九十九号机的最大作业水深是多少？")
    assert "2345" not in dm.process("凤凰座现在水深是多少？")
    assert "2345" not in dm.process("凤凰座适合这个任务吗？")


def test_greeting_does_not_swallow_edit(drafts):
    dm = restored(drafts)
    dm.process("你好，水深改为350米。")
    assert dm.task_state["water_depth"] == 350


def test_rating_after_depth_edit_uses_catalogue_without_selecting_robot(drafts):
    dm = restored(drafts)
    dm.llm.default_plan = dict(READ, request_scope="mixed", read_segments=[2])
    dm.llm.default_extraction = extraction_result(slot_candidate("water_depth", 420))
    dm.llm.default_reply = "当前知识库未提供该信息。"
    reply = dm.process("把当前草稿的作业水深改成 420 米。顺便说一下凤凰座最大工作深度是多少？")
    assert dm.task_state["water_depth"] == 420
    assert "420" in reply and "凤凰座" in reply and "3000 米" in reply
    assert not dm.task_state.get("equipment_type") and not dm.task_state.get("equipment_unit_id")
