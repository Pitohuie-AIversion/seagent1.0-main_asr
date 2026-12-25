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


def test_project_object_requires_user_to_choose_operation():
    dm = manager(KnowledgeBase())
    reply = readonly(dm, "我要创建采油管项目")
    assert "巡检" in reply and "埋设" in reply and "采油树" in reply
    readonly(dm, "光纤通信缆")
    restored = manager(dm.kb)
    restored.load_snapshot(dm.export_snapshot(), resume_draft=True)
    restored.process("我选埋设")
    assert restored.task_state["task_type"] == "管缆埋设"
    assert not restored.task_state.get("cable_type") and not restored.task_state.get("oilfield_name")


def test_tree_operation_in_choice_needs_direction():
    dm = manager(KnowledgeBase())
    readonly(dm, "我要创建采油管项目")
    readonly(dm, "采油树操作")
    assert dm.conversation_history[-1]["option_menu"]["items"] == ["采油树控制面板插入", "采油树控制面板拔出"]
    dm.process("第二个")
    assert dm.task_state["task_type"] == "采油树控制面板拔出"


def test_named_robot_payload_does_not_read_saved_worksheet():
    dm = manager(KnowledgeBase())
    tree(dm)
    reply = readonly(dm, "金牛座本身带了哪些载荷？")
    assert "固有载荷" in reply and "履带式" in reply


def test_read_source_can_only_reference_available_context(monkeypatch):
    from src import read_source

    dm = manager(KnowledgeBase())
    references = []

    def classify(messages, **options):
        references.append(set(options["json_schema"]["properties"]["target"]["enum"]) &
                          {"menu_options", "prompt_options", "prompt_help"})
        return dict(target="tasks", reference="explicit", field=None, device=None)

    monkeypatch.setattr(dm.llm, "generate_json", classify)
    for ctx in ({}, {"menu": {"kind": "tasks"}}, {"prompt_fields": ["oilfield_name"]}):
        assert read_source.resolve(dm.llm, "你这儿能接的水下活都有什么？", ctx)["target"] == "tasks"
    assert references == [set(), {"menu_options"}, {"prompt_options", "prompt_help"}]


def test_site_list_filtered_by_saved_depth_uses_current_worksheet():
    from src.catalogue_options import explicit_options

    dm = manager(KnowledgeBase(), plan("tools"))
    tree(dm)
    reply = readonly(dm, "这趟有哪些油田符合刚才的水深？")
    assert dm.conversation_history[-1]["option_menu"]["kind"] == "oilfield_choices"
    assert "陵水17-2气田" in reply
    assert explicit_options("假如有哪些油田符合刚才的水深？") is None
    assert explicit_options("有哪些油田符合100米水深？") is None


def test_named_cable_purpose_reads_asset_record_even_if_model_suggests_a_list():
    dm = manager(KnowledgeBase())
    dm.process("创建管缆巡检任务，水深260米")
    dm.process("管缆类型为光纤通信缆")
    dm.llm.default_plan = plan("cables")
    assert "传输电力" in readonly(dm, "那电力电缆是做什么用的？")
    assert dm.task_state["cable_type"] == "光纤通信缆"
    assert "option_menu" not in dm.conversation_history[-1]
