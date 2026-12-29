import pytest

from src import worksheet_options
from src.knowledge_retriever import KnowledgeBase
from src.turn_decisions import compatible_units
from tests.interaction_plan_support import make_plan
from tests.test_explicit_catalogue_options import readonly
from tests.test_trial_intent_decisions import manager


def wrong(subject, label):
    return make_plan("READ", query_intent="TOOL_QUERY", subject_type=subject, subject_text=label)


@pytest.mark.parametrize("query", [pytest.param("可以创建什么水下任务？", id="reported"), "What underwater tasks can I create?"])
def test_task_object_precedes_tool_label(query):
    dm = manager(KnowledgeBase(), wrong("general_concept", "可创建的水下任务类型"))
    readonly(dm, "金牛座一号机的最大作业水深是多少？")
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
    reply = readonly(dm, "有哪些机器人可选？")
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


def test_operator_guided_burial_conversation():
    from datetime import datetime
    from src.simulated_time import evaluate_at

    dm = manager(KnowledgeBase())
    with evaluate_at(datetime(2026, 12, 28, 10)):
        reply = readonly(dm, "能创建什么任务？")
        menu = worksheet_options.visible_menu(dm)
        assert menu["items"] == dm.kb.get_all_task_type_values()
        assert all(name in reply for name in menu["items"]) and "序号" in reply
        reply = dm.process("创建管缆埋设")
        assert "草稿" in reply and "准备什么时候开始" in reply
        assert "管缆埋设机器人" in reply and reply.count("管缆埋设") == 2
        assert not dm.task_state.get("equipment_unit_id")
        reply = dm.process("明天22点开始，预计持续5小时")
        assert dm.task_state["start_time"] == "2026-12-29T22:00:00"
        assert dm.task_state["end_time"] == "2026-12-30T03:00:00"
        assert "5 小时" in reply and "次日" in reply and "水深" in reply
        assert reply.count("22:00") == reply.count("03:00") == 1 and "T22" not in reply
        reply = readonly(dm, "有哪些管缆类型？")
        menu = worksheet_options.visible_menu(dm)
        assert all(name in reply for name in menu["items"]) and "序号" in reply
        dm.process("第二种")
        assert dm.task_state["cable_type"] == menu["items"][1]


def test_operator_labels_a_coordinate_in_the_next_turn():
    dm = manager(KnowledgeBase())
    dm.process("创建管缆埋设")
    before = dm.slot_store.version
    reply = dm.process("纬度：22.5432，经度：114.0578")
    assert all(w in reply for w in ("22.5432", "114.0578", "起点", "终点"))
    assert dm.slot_store.version == before
    resumed = manager(dm.kb)
    resumed.load_snapshot(dm.export_snapshot(), resume_draft=True)
    dm = resumed
    dm.process("终点")
    assert dm.task_state["end_point"] == {"lat": 22.5432, "lon": 114.0578}
    assert not dm.task_state.get("start_point")
    assert dm.slot_store.version == before + 1


@pytest.mark.parametrize("intervening", ["终点？", "有哪些管缆类型？", "水深300米"])
def test_point_confirmation_is_bound_to_its_turn(intervening):
    dm = manager(KnowledgeBase())
    dm.process("创建管缆埋设")
    dm.process("纬度：22.5432，经度：114.0578")
    pending = dm.conversation_history[-1].copy()
    dm.process(intervening)
    if intervening == "水深300米":
        assert dm.task_state["water_depth"] == 300
        # An old history row resurfacing after a draft edit must be harmless.
        dm.conversation_history.append(pending)
    if intervening != "终点？":
        dm.process("起点")
    assert not dm.task_state.get("start_point") and not dm.task_state.get("end_point")


def test_prompted_coordinate_uses_the_named_endpoint():
    dm = manager(KnowledgeBase())
    for message in ("创建管缆埋设任务", "2个小时后开始，持续3小时", "水深300米", "有哪些管缆类型？", "光纤通信缆"):
        dm.process(message)
    assert dm.conversation_history[-1]["option_prompt"]["field"] == "start_point"
    dm.process("纬度：22.5432，经度：114.0578")
    assert dm.task_state["start_point"] == {"lat": 22.5432, "lon": 114.0578}
    assert not dm.task_state.get("end_point")


def test_forbidden_endpoint_pauses_intake_until_corrected():
    dm = manager(KnowledgeBase())
    for message in ("创建管缆埋设", "2个小时后开始，持续3小时", "水深300米", "有哪些管缆类型？",
                    "光纤通信缆", "起点(20.81,115.73)"):
        dm.process(message)
    assert dm.conversation_history[-1]["option_prompt"]["field"] == "end_point"
    reply = dm.process("纬度：22.5432，经度：114.0578")
    lines = [line.strip() for line in reply.splitlines() if line.strip()]
    assert lines == [
        "✅ 已记录：结束点经纬度：北纬 22.5432 度，东经 114.0578 度。",
        "⛔ 硬性违规 [C008] 禁入区约束",
        "您指定的任务位置位于禁入区内，无法在该区域执行水下作业。请修改油田位置或管缆位置至非禁入区域。",
    ]
    assert dm.phase == "blocked_hard" and "option_prompt" not in dm.conversation_history[-1]
    assert dm.task_state["end_point"] == {"lat": 22.5432, "lon": 114.0578}

    resumed = manager(dm.kb)
    resumed.load_snapshot(dm.export_snapshot(), resume_draft=True)
    reply = resumed.process("纬度：22.5433，经度：114.0578")
    assert resumed.phase == "blocked_hard" and "C008" in reply and "机器人系列" not in reply
    assert resumed.task_state["end_point"] == {"lat": 22.5433, "lon": 114.0578}
    assert "option_prompt" not in resumed.conversation_history[-1]
    reply = resumed.process("纬度：20.82，经度：115.74")
    assert resumed.task_state["start_point"] == {"lat": 20.81, "lon": 115.73}
    assert resumed.task_state["end_point"] == {"lat": 20.82, "lon": 115.74}
    assert resumed.phase == "collecting" and "C008" not in reply
    assert "机器人系列" in reply and resumed.conversation_history[-1]["option_prompt"]["field"] == "equipment_family"


def test_robot_list_follows_the_current_equipment_choice():
    dm = manager(KnowledgeBase())
    query = "有哪些机器人？"
    assert "150HP" in readonly(dm, query)
    for message in ("创建管缆埋设", "水深500米", "有哪些系列", "履带式海底重载作业机器人",
                    "确认选择载荷：海床地质探测设备、机械切割开沟模块"):
        dm.process(message)
    assert dm.task_state["equipment_type"] == "履带式海底重载作业机器人 1600HP"
    tools = list(dm.task_state["payload"])
    assert set(tools) == {"海床地质探测设备", "机械切割开沟模块"}
    reply = readonly(dm, query)
    assert worksheet_options.visible_menu(dm)["items"] == ["CRAWLER-1600-001"]
    assert "CRAWLER-1600-001" in reply and "150HP" not in reply
    dm.process("第一个")
    assert dm.task_state["equipment_unit_id"] == "CRAWLER-1600-001"
    assert dm.task_state["payload"] == tools
    assert "150HP" in readonly(dm, "系统有哪些机器人？")


def test_reported_wellhead_options_follow_the_selected_oilfield():
    dm = manager(KnowledgeBase())
    dm.process("创建采油树控制面板插入")
    dm.process("明天15点开始，持续3小时")
    dm.process("水深500米")
    dm.process("油田改为陵水17-2气田")
    assert dm.task_state["oilfield_name"] == "陵水17-2气田"
    assert dm.conversation_history[-1]["option_prompt"]["field"] == "wellhead_id"

    for question in ("有哪些井口可选？", "有哪些井口可以作业？", "有哪些可选项？"):
        dm.llm.default_plan = wrong("device_class", "机器人载荷")
        reply = readonly(dm, question)
        assert "陵水17-2气田" in reply and "井口清单" in reply and "现场" in reply
        assert "CTD" not in reply and "待补充" not in reply
        assert worksheet_options.click_menu(dm) is None
        assert not dm.task_state.get("wellhead_id")

    dm.llm.default_plan = make_plan("WRITE")
    reply = dm.process("1号井口")
    assert dm.task_state["wellhead_id"] == "1号井口"
    menu = worksheet_options.click_menu(dm)
    assert menu["items"] == ["WROV-250-001"]
    assert "只有一台" in reply and menu["items"][0] in reply
    assert "哪台机器人" not in reply and "1号井口" in reply
    assert not dm.task_state.get("equipment_unit_id")
    assert dm.conversation_history[-1]["content"] == reply
    dm.process(menu["items"][0], option_card=menu)
    assert dm.task_state["equipment_unit_id"] == "WROV-250-001"
    assert dm.task_state["wellhead_id"] == "1号井口"
    assert dm.task_state["oilfield_name"] == "陵水17-2气田"

def test_explicit_task_switch_menu_replaces_the_current_draft():
    dm = manager(KnowledgeBase())
    dm.process("创建海底管线巡检任务")

    reply = dm.process("等一下，我想换一个任务。有哪些任务可选？")
    assert "当前是" in reply
    assert all(name in reply for name in dm.kb.get_all_task_type_values())
    assert "机器人可搭载的工具" not in reply

    reply = dm.process("管缆埋设")
    assert dm.task_state["task_type_key"] == "pipeline_burial"
    assert "管缆埋设" in reply
    assert dm.task_state.get("equipment_type") != "观察级深海机器人 75HP"
