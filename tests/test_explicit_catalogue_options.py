"""18666 administrator replay: a tool route must never supply task or site options."""
import pytest

from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import extraction_result, make_plan, slot_candidate
from tests.test_trial_intent_decisions import manager

RATING = "金牛座一号机的最大作业水深是多少？"
TASK_MENU = "我想创建一个任务，有哪些任务可以创建？"
CREATE = "我想创建一个采油树项目"
DETAILS = "2个小时后开始，持续5小时，深度500米"
SITE_MENU = "有哪些油田可选？"


def wrong_plan(site=False):
    return make_plan("READ", query_intent="TOOL_QUERY",
                     subject_type="environment" if site else "system_rule",
                     subject_text="油田名称" if site else "可创建的任务类型")


def readonly(dm, question):
    before = dm.slot_store.export_snapshot(), dm.task_state.copy(), dm.slot_store.version
    reply = dm.process(question)
    assert (dm.slot_store.export_snapshot(), dm.task_state, dm.slot_store.version) == before
    assert not dm.turn_control_request and not dm.final_result
    return reply


def tree(dm, depth=500):
    dm.llm.default_plan = make_plan("WRITE")
    dm.llm.queue_extraction(extraction_result(slot_candidate("task_type", "采油树控制面板插入")))
    dm.process(CREATE)
    dm.process(DETAILS if depth == 500 else f"水深改为{depth}米")
    assert dm.task_state["water_depth"] == depth


@pytest.mark.parametrize("previous_robot_question", [False, True])
def test_administrator_sequence(previous_robot_question):
    dm = manager(KnowledgeBase(), wrong_plan())
    if previous_robot_question:
        assert "500" in readonly(dm, RATING)
    tasks = readonly(dm, TASK_MENU)
    assert dm.dialogue_mode == "task_collection"
    tree(dm)
    dm.llm.default_plan = wrong_plan(site=True)
    sites = readonly(dm, SITE_MENU)
    assert dm.dialogue_mode == "task_collection"
    for name in dm.kb.get_all_task_type_values():
        assert name in tasks
    assert "工具" not in tasks
    assert "陵水17-2气田" in sites and "500" in sites
    assert "流花11-1油田" not in sites and "机械臂" not in sites


@pytest.mark.parametrize("question", [SITE_MENU, "这张工单可以选择哪些油田？"])
def test_oilfield_menu_in_existing_order(question):
    dm = manager(KnowledgeBase())
    tree(dm)
    dm.llm.default_plan = wrong_plan(site=True)
    sites = readonly(dm, question)
    assert "陵水17-2气田" in sites and "水深" in sites
    assert "流花11-1油田" not in sites and "载荷" not in sites


@pytest.mark.parametrize("question,site", [(TASK_MENU, False), (SITE_MENU, True)])
def test_conflicting_tool_label_at_retrieval_boundary(question, site):
    dm = manager(KnowledgeBase(), wrong_plan(site))
    route = dm.intent_router.route(question, [], {}, phase=dm.phase)
    assert route.query_intent == "TOOL_QUERY"
    reply = dm._handle_knowledge_query(question, route)
    assert ("陵水17-2气田" if site else "管缆巡检") in reply
    assert "侧扫声呐" not in reply


@pytest.mark.parametrize("question,scope", [
    ("系统一共收录了哪些油田？", "all"),
    ("List all oilfields in the catalogue", "all"),
    ("列出本单所有可选油田", "draft"),
    ("Which oilfields can I choose for this order?", "draft"),
])
def test_scope_and_inclusive_depth_limit(question, scope):
    dm = manager(KnowledgeBase())
    tree(dm, depth=330)
    reply = readonly(dm, question)
    assert "陵水17-2气田" in reply and "流花11-1油田" in reply
    assert ("陆丰14-8油田" in reply) == (scope == "all")
    assert ("文昌16-2油田" in reply) == (scope == "all")


def test_missing_depth_no_results_and_unavailable_directory(monkeypatch):
    dm = manager(KnowledgeBase())
    assert "作业水深" in readonly(dm, SITE_MENU)
    tree(dm, depth=2000)
    assert "没有登记油气田满足" in readonly(dm, SITE_MENU)
    monkeypatch.setitem(dm.kb.environment, "oil_fields", [])
    assert "没有登记条目" in readonly(dm, SITE_MENU)
    monkeypatch.delitem(dm.kb.environment, "oil_fields")
    assert "重试" in readonly(dm, SITE_MENU)


def test_use_current_task_values_and_disambiguate_catalogue_conflict(monkeypatch):
    dm = manager(KnowledgeBase(), wrong_plan())
    monkeypatch.setattr(dm.kb, "get_all_task_type_values", lambda: ["目录测试任务"])
    reply = readonly(dm, "当前支持哪些任务类型？")
    assert "目录测试任务" in reply and "管缆巡检" not in reply
    context = dict(subject_type="environment", subject_text="油田名称")
    evidence = dm.kb.execute_typed_query("TOOL_QUERY", "油田备选有啥？", context)
    assert not evidence["found"] and evidence["reason"] == "catalogue_subject_mismatch"
    assert dm.kb.execute_typed_query("TOOL_QUERY", "这台设备有哪些可携带的工具？", context)["found"]


@pytest.mark.parametrize("question", [
    "有哪些可选？", "有哪些油田适合水下机器人作业？", "流花油田有哪些风险？",
    "不要列出油田", "领导问有哪些任务可以创建？", "如果水深500米，有哪些油田可选？",
    "先把水深改为500米，再列出可选油田", "有哪些机器人能用？", "有哪些工具可选？",
])
def test_other_turns_keep_their_existing_routing(question):
    from src.catalogue_options import explicit_options
    assert explicit_options(question) is None
