import pytest

from src.knowledge_retriever import KnowledgeBase
from tests.interaction_plan_support import make_plan
from tests.test_explicit_catalogue_options import readonly, tree
from tests.test_trial_intent_decisions import manager


def plan(target, *, reference="explicit", field=None, **kwargs):
    return dict(make_plan("READ", query_intent="TOOL_QUERY", **kwargs),
                read_target=target, read_reference=reference, read_field=field)


@pytest.mark.parametrize("question,target,expected", [
    ("手头能开哪些活儿？", "tasks", "采油树控制面板插入"),
    ("这趟能派哪几台下去？", "robots", "WROV-250-001"),
    ("这次作业地点有得挑吗？", "oilfield_choices", "陵水17-2气田"),
    ("我漏交了哪几项资料？", "missing_fields", "油田"),
])
def test_semantic_object_wins_over_wrong_tool_intent(question, target, expected):
    dm = manager(KnowledgeBase())
    tree(dm)
    dm.llm.default_plan = plan(target)
    reply = readonly(dm, question)
    assert expected in reply and "CTD" not in reply
    if target != "missing_fields":
        assert dm.conversation_history[-1]["option_menu"]["kind"] == target


def test_help_uses_visible_field_after_restore():
    dm = manager(KnowledgeBase())
    tree(dm)
    restored = manager(dm.kb, plan("field_help", reference="current_prompt"))
    restored.load_snapshot(dm.export_snapshot(), resume_draft=True)
    reply = readonly(restored, "能展开说说你要我提供的这项吗？")
    assert "油田" in reply and "CTD" not in reply


def test_device_subject_cannot_be_invented():
    dm = manager(KnowledgeBase(), plan("device_payloads", subject_text="金牛座一号机", subject_type="device"))
    reply = readonly(dm, "能说说它的配置吗？")
    assert "哪款设备" in reply


def test_read_does_not_consume_multitask_order():
    dm = manager(KnowledgeBase())
    dm.process("创建管缆巡检和管缆埋设两个任务")
    choices = dm._job_choices
    assert len(choices) == 2
    dm.llm.default_plan = plan("tasks")
    assert "管缆巡检" in readonly(dm, "手头能开哪些活儿？")
    assert dm._job_choices == choices
    assert "option_menu" not in dm.conversation_history[-1]


def test_source_choice_works_with_legacy_tool_label(monkeypatch):
    dm = manager(KnowledgeBase(), make_plan("READ", query_intent="TOOL_QUERY"))
    calls = []
    def choose(messages, **options):
        calls.append(messages[-1]["content"])
        return dict(target="tasks", reference="explicit", field=None, device=None)
    monkeypatch.setattr(dm.llm, "generate_json", choose)
    reply = readonly(dm, "手头能开哪些活儿？")
    assert "采油树控制面板拔出" in reply and len(calls) == 1


def test_source_failure_cannot_change_a_write_plan(monkeypatch):
    dm = manager(KnowledgeBase())
    def unexpected(*args, **kwargs):
        pytest.fail("a task write reached the read-source resolver")
    monkeypatch.setattr(dm.llm, "generate_json", unexpected)
    dm.process("创建采油树控制面板插入，水深300米")
    assert dm.task_state["water_depth"] == 300


def test_confirmed_schedule_answer_cannot_be_diverted_to_missing_fields():
    dm = manager(KnowledgeBase())
    dm.process("创建管缆埋设任务")
    dm.llm.default_plan = plan("missing_fields")
    dm.process("5小时后开始，预计3小时")
    from datetime import datetime
    start = datetime.fromisoformat(dm.task_state["start_time"])
    end = datetime.fromisoformat(dm.task_state["end_time"])
    assert (end - start).total_seconds() == 10800
    readonly(dm, "如果5小时后开始，预计3小时呢？")


@pytest.mark.parametrize("target,menu", [("tools", True), ("other", False)])
def test_optional_tools_and_saved_inventory_use_distinct_sources(monkeypatch, target, menu):
    dm = manager(KnowledgeBase())
    tree(dm)
    monkeypatch.setattr(dm.llm, "generate_json", lambda *a, **kw: dict(target=target, reference="current_menu"))
    reply = readonly(dm, "这次能额外带哪些工具下去？" if menu else "目前携带哪些工具？")
    if menu:
        assert dm.conversation_history[-1]["option_menu"]["kind"] == "tools"
    else:
        assert "当前携带工具" in reply and "option_menu" not in dm.conversation_history[-1]
