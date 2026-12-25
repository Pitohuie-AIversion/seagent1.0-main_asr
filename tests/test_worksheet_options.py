import pytest

from src import worksheet_options
from src.knowledge_retriever import KnowledgeBase
from tests.test_explicit_catalogue_options import SITE_MENU, TASK_MENU, readonly, tree
from tests.test_trial_intent_decisions import manager


@pytest.fixture
def dm():
    return manager(KnowledgeBase())


def test_prompt_restore_and_choose_site(dm):
    tree(dm)
    assert dm.conversation_history[-1]["option_prompt"]["field"] == "oilfield_name"
    assert "1. 陵水17-2气田" in readonly(dm, "有哪些可选？")
    menu = worksheet_options.visible_menu(dm)
    restored = manager(dm.kb)
    restored.load_snapshot(dm.export_snapshot(), resume_draft=True)
    assert worksheet_options.visible_menu(restored) == menu
    restored.process("第一个")
    assert restored.task_state.get("oilfield_name") == "陵水17-2气田"
    assert not restored.final_result


def test_switch_object_and_schema(dm):
    tree(dm)
    readonly(dm, SITE_MENU)
    assert "WROV-250-001" in readonly(dm, "那机器人呢？")
    readonly(dm, "那工具呢？")
    assert worksheet_options.visible_menu(dm)["kind"] == "tools"


def test_stale_or_withdrawn_name_and_invalid_ordinal(dm, monkeypatch):
    tree(dm)
    readonly(dm, SITE_MENU)
    assert "重新选择" in readonly(dm, "第九个")
    menu = worksheet_options.visible_menu(dm)
    menu["version"] -= 1
    assert "重新选择" in readonly(dm, "陵水17-2气田")
    monkeypatch.setitem(dm.kb.environment, "oil_fields", [])
    assert "重新选择" in readonly(dm, "第一个")
    assert not worksheet_options.visible_menu(dm)


def test_unknown_and_catalogue_cannot_authorize_selection(dm):
    assert "哪一类" in readonly(dm, "有哪些可选？")
    assert not worksheet_options.visible_menu(dm)
    readonly(dm, "系统一共收录了哪些油田？")
    assert not worksheet_options.visible_menu(dm)
    readonly(dm, "第一个")
    readonly(dm, TASK_MENU)
    menu = worksheet_options.visible_menu(dm)
    assert menu["items"] == dm.kb.get_all_task_type_values()
    dm.process("1")
    assert dm.task_state.get("task_type") == menu["items"][0]


@pytest.mark.parametrize("message", ["把水深改为500米，再列可选油田", "Change the depth to 500 m, then list available oilfields"])
def test_mixed_updates_then_reads(dm, message):
    tree(dm, depth=300)
    before = dict(dm.task_state)
    reply = dm.process(message)
    assert dm.task_state == dict(before, water_depth=500)
    assert "陵水17-2气田" in reply and "文昌16-2油田" not in reply
    assert worksheet_options.visible_menu(dm)["items"] == ["陵水17-2气田"]
    assert not dm.final_result and not dm.turn_control_request


@pytest.mark.parametrize("lead,hypothetical", [("如果水深500米", True), ("If the depth is 500 m", True),
                                               ("领导说把水深改为500米", False), ("先不要把水深改为500米", False)])
def test_unadopted_depth_is_read_only(dm, lead, hypothetical):
    tree(dm, depth=300)
    reply = readonly(dm, lead + "，有哪些油田可选？")
    assert "陵水17-2气田" in reply
    assert ("流花11-1油田" in reply) != hypothetical
    assert bool(worksheet_options.visible_menu(dm)) != hypothetical


def test_ordinal_after_intervening_edit_reopens_current_list(dm):
    tree(dm, depth=330)
    assert "1. 流花11-1油田" in readonly(dm, SITE_MENU)
    dm.process("水深改为500米")
    reply = readonly(dm, "第一个")
    assert "重新选择" in reply and "1. 陵水17-2气田" in reply
    assert not dm.task_state.get("oilfield_name")
    assert worksheet_options.visible_menu(dm)["items"] == ["陵水17-2气田"]
