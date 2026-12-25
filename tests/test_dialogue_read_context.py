import logging

from src import read_context
from src.knowledge_retriever import KnowledgeBase
from tests.test_explicit_catalogue_options import TASK_MENU, readonly, tree, wrong_plan
from tests.test_trial_intent_decisions import manager


def test_actual_prompt_restore_and_legacy():
    dm = manager(KnowledgeBase())
    dm.process("创建采油树控制面板插入，机号待定")
    assert read_context.capture(dm)["prompt_fields"] == ["start_time", "end_time"]
    other = manager(dm.kb)
    other.load_snapshot(dm.export_snapshot(), resume_draft=True)
    assert read_context.capture(other)["prompt_fields"] == ["start_time", "end_time"]
    prompt = other.conversation_history[-1]["option_prompt"]
    prompt["session"] = "different"
    assert not read_context.capture(other)["prompt_fields"]
    del other.conversation_history[-1]["option_prompt"]
    assert not read_context.capture(other)["prompt_fields"]


def test_menu_snapshot_rejects_other_draft_and_old_version():
    dm = manager(KnowledgeBase())
    tree(dm)
    readonly(dm, "有哪些油田可选？")
    ctx = read_context.capture(dm)
    assert ctx["menu"]["items"] == ["陵水17-2气田"]
    assert ctx["task"] == "tree_valve_operation"
    assert "water_depth" in ctx["filled_fields"]
    dm.conversation_history[-1]["option_menu"]["version"] -= 1
    assert read_context.capture(dm)["menu"] is None


def test_shadow_cannot_execute_its_plan(monkeypatch, caplog):
    dm = manager(KnowledgeBase(), wrong_plan())
    with caplog.at_level(logging.INFO), monkeypatch.context() as env:
        env.setenv("SEAGENT_SHADOW_READ_ROUTER", "1")
        assert "管缆巡检" in readonly(dm, TASK_MENU)
    assert "proposed=TOOL_QUERY observed=tasks" in caplog.text
    assert len(dm.conversation_history) == 2 and not read_context.current()
